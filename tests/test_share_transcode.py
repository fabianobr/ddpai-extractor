import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.extraction.build_database import OUTPUT_HEIGHT, VIDEO_CRF, VIDEO_PRESET
from src.sharing import transcode
from src.sharing.transcode import (
    TranscodeError,
    cache_key,
    ensure_transcoded,
    probe_duration,
    transcode_command,
)


def contains_run(cmd, seq):
    """True when seq appears as consecutive items in cmd."""
    n = len(seq)
    return any(cmd[i:i + n] == seq for i in range(len(cmd) - n + 1))


def silent(_msg):
    pass


class FakeResult(object):
    def __init__(self, returncode, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def writing_runner(payload=b'video', returncode=0):
    """Fake ffmpeg: writes bytes to the output path (cmd[-1]) and returns returncode."""
    def runner(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(payload)
        return FakeResult(returncode)
    return runner


def fake_probe(src, src_duration, out_duration):
    """Fake ffprobe: the source path gets src_duration, any other path (the output) out_duration."""
    def probe(path, runner=None):
        return src_duration if Path(path) == src else out_duration
    return probe


class TestShareTranscode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = self.root / 'source.mp4'
        self.src.write_bytes(b'original footage')
        self.cache = self.root / 'cache'
        self.cache.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_command_has_required_settings(self):
        cmd = transcode_command(Path('in.mp4'), Path('out.part'))
        self.assertEqual(cmd[0], 'ffmpeg')
        for flag in (['-c:v', 'libx264'], ['-crf', str(VIDEO_CRF)], ['-preset', VIDEO_PRESET],
                     ['-vf', 'scale=-2:{}:out_range=tv'.format(OUTPUT_HEIGHT)], ['-pix_fmt', 'yuv420p'],
                     ['-color_range', 'tv'], ['-loglevel', 'error'],
                     ['-bsf:v', 'h264_metadata=video_full_range_flag=0'],
                     ['-movflags', '+faststart'], ['-f', 'mp4'], ['-map', '0:v:0']):
            self.assertTrue(contains_run(cmd, flag), flag)
        for flag in ('-nostdin', '-hide_banner', '-nostats'):
            self.assertIn(flag, cmd)
        # input-side global options must come before -i
        for flag in ('-nostdin', '-hide_banner', '-nostats', '-loglevel'):
            self.assertLess(cmd.index(flag), cmd.index('-i'), flag)
        self.assertIn('-an', cmd)
        self.assertNotIn('-c:a', cmd)
        self.assertEqual(cmd[-1], 'out.part')

    def test_command_caps_bitrate_after_crf(self):
        cmd = transcode_command(Path('in.mp4'), Path('out.part'))
        self.assertTrue(contains_run(cmd, ['-maxrate', '2500k']))
        self.assertTrue(contains_run(cmd, ['-bufsize', '5000k']))
        crf_at = cmd.index('-crf')
        self.assertLess(crf_at, cmd.index('-maxrate'))
        self.assertLess(crf_at, cmd.index('-bufsize'))

    def test_transcode_version_invalidates_old_cache_entries(self):
        self.assertGreaterEqual(transcode.TRANSCODE_VERSION, 2)

    def test_transcode_version_is_3_for_bitrate_cap(self):
        self.assertEqual(transcode.TRANSCODE_VERSION, 3)

    def test_cache_key_changes_with_maxrate(self):
        before = cache_key(self.src)
        with mock.patch.object(transcode, 'MAXRATE', '4000k'):
            self.assertNotEqual(cache_key(self.src), before)

    def test_cache_key_is_stable_for_same_file(self):
        self.assertEqual(cache_key(self.src), cache_key(self.src))
        self.assertRegex(cache_key(self.src), r'^[0-9a-f]{32}$')

    def test_cache_key_changes_with_mtime(self):
        before = cache_key(self.src)
        st = os.stat(str(self.src))
        os.utime(str(self.src), ns=(st.st_atime_ns, st.st_mtime_ns + 5000000000))
        self.assertNotEqual(cache_key(self.src), before)

    def test_cache_hit_skips_ffmpeg(self):
        key = cache_key(self.src)
        cached = self.cache / '{}.mp4'.format(key)
        cached.write_bytes(b'already done')
        runner = mock.Mock()
        path, got_key = ensure_transcoded(self.src, self.cache, runner=runner,
                                          probe=fake_probe(self.src, 120.0, 120.0), notify=silent)
        self.assertEqual(path, cached)
        self.assertEqual(got_key, key)
        runner.assert_not_called()

    def test_success_renames_part_into_cache(self):
        probe = fake_probe(self.src, 120.0, 120.4)
        path, key = ensure_transcoded(self.src, self.cache, runner=writing_runner(),
                                      probe=probe, notify=silent)
        self.assertEqual(path, self.cache / '{}.mp4'.format(key))
        self.assertTrue(path.exists())
        self.assertEqual(path.read_bytes(), b'video')
        self.assertEqual([p.name for p in self.cache.iterdir() if p.name.endswith('.part')], [])

    def test_failed_run_leaves_no_cache_file(self):
        with self.assertRaises(TranscodeError):
            ensure_transcoded(self.src, self.cache, runner=writing_runner(returncode=1),
                              probe=fake_probe(self.src, 120.0, 120.0), notify=silent)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_keyboard_interrupt_removes_part_and_reraises(self):
        def interrupted(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b'partial')
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            ensure_transcoded(self.src, self.cache, runner=interrupted,
                              probe=fake_probe(self.src, 120.0, 120.0), notify=silent)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_short_output_is_rejected(self):
        with self.assertRaises(TranscodeError) as ctx:
            ensure_transcoded(self.src, self.cache, runner=writing_runner(),
                              probe=fake_probe(self.src, 120.0, 100.0), notify=silent)
        message = str(ctx.exception)
        self.assertIn('120', message)
        self.assertIn('100', message)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_nan_duration_is_rejected_and_leaves_no_cache_file(self):
        for out_duration in (float('nan'), float('inf'), 0.0, -3.0):
            with self.assertRaises(TranscodeError, msg=repr(out_duration)):
                ensure_transcoded(self.src, self.cache, runner=writing_runner(),
                                  probe=fake_probe(self.src, 120.0, out_duration), notify=silent)
            self.assertEqual(list(self.cache.iterdir()), [])
        with self.assertRaises(TranscodeError):
            ensure_transcoded(self.src, self.cache, runner=writing_runner(),
                              probe=fake_probe(self.src, float('nan'), 120.0), notify=silent)
        self.assertEqual(list(self.cache.iterdir()), [])


class TestProbeDuration(unittest.TestCase):
    def probe(self, stdout, returncode=0, stderr=''):
        def runner(cmd, **kwargs):
            return FakeResult(returncode, stdout=stdout, stderr=stderr)
        return probe_duration(Path('x.mp4'), runner=runner)

    def test_parses_a_valid_duration(self):
        self.assertAlmostEqual(self.probe('12.345\n'), 12.345)

    def test_unparseable_or_non_finite_output_raises_transcode_error(self):
        for text in ('N/A\n', '', '\n', 'nan\n', 'inf\n', '-inf\n', '0\n', '-1.5\n', 'abc'):
            with self.assertRaises(TranscodeError, msg=repr(text)) as ctx:
                self.probe(text)
            self.assertIn('x.mp4', str(ctx.exception))

    def test_nonzero_return_code_raises_transcode_error(self):
        with self.assertRaises(TranscodeError):
            self.probe('', returncode=1, stderr='boom')


if __name__ == '__main__':
    unittest.main()
