import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from src.sharing.manifest import add_entry, empty_manifest, remove_entry, update_entry
from src.sharing.stage import (
    FREE_TIER_BYTES,
    StagingError,
    build_staging,
    format_plan,
    plan_publish,
    resolve_entries,
)

NOTES_TEXT = 'NOTA-INTERNA-CORROMPIDO'


def make_trip(trip_id, cameras=('front', 'rear')):
    trip = {
        'id': trip_id,
        'label': 'Viagem de teste',
        'date': '2026-12-01',
        'duration_min': 10.0,
        'distance_km': 5.0,
        'max_speed': 80.0,
        'avg_speed': 40.0,
        'points': [{'lat': -10.5, 'lon': -20.5, 'alt': 1.0, 'speed': 10.0}],
        'video_front': None,
        'video_rear': None,
        'video_status': 'ok',
        'video_notes': [NOTES_TEXT],
        'idle_segments': [],
        'video_duration_s': 600.0,
        'start_timestamp': '2026-12-01T08:00:00',
    }
    for camera in cameras:
        trip['video_' + camera] = 'merged_videos/{}_{}.mp4'.format(trip_id, camera)
    return trip


def write_videos(root, trip):
    for camera in ('front', 'rear'):
        rel = trip.get('video_' + camera)
        if rel:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fake-video-' + camera.encode('ascii') * 10)


def fake_transcoder(src, cache_dir):
    cache_dir.mkdir(parents=True, exist_ok=True)
    dst = cache_dir / (src.stem + '.mp4')
    shutil.copyfile(str(src), str(dst))
    return dst, 'k-' + src.stem


class StageTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.root = base / 'repo'
        self.root.mkdir()
        self.staging = base / 'out' / 'staging'
        self.cache = base / 'cache'


class ResolveEntriesTest(unittest.TestCase):
    def test_missing_trip_lists_all_ids(self):
        manifest = empty_manifest()
        trips = [make_trip('1'), make_trip('2'), make_trip('3')]
        for trip in trips:
            add_entry(manifest, trip, 'open', ['front'])
        with self.assertRaises(StagingError) as ctx:
            resolve_entries(manifest, [trips[1]])
        message = str(ctx.exception)
        self.assertIn('1', message)
        self.assertIn('3', message)

    def test_pairs_follow_manifest_order(self):
        manifest = empty_manifest()
        trips = [make_trip('1'), make_trip('2')]
        add_entry(manifest, trips[1], 'open', ['front'])
        add_entry(manifest, trips[0], 'private', ['front'])
        pairs = resolve_entries(manifest, trips)
        self.assertEqual([t['id'] for t, _ in pairs], ['2', '1'])
        self.assertEqual([e['trip_id'] for _, e in pairs], ['2', '1'])


class BuildStagingTest(StageTestBase):
    def _fixture(self):
        manifest = empty_manifest()
        trip_a = make_trip('20261201080000', cameras=('front',))
        trip_b = make_trip('20261202090000')
        for trip in (trip_a, trip_b):
            write_videos(self.root, trip)
        entry_a = add_entry(manifest, trip_a, 'open', ['front'])
        entry_b = add_entry(manifest, trip_b, 'private', ['front', 'rear'])
        return manifest, [(trip_a, entry_a), (trip_b, entry_b)]

    def test_desired_json_of_an_entry_with_expiry_carries_it(self):
        stamp = '2026-12-09T15:00:00Z'
        manifest = empty_manifest()
        trip_a = make_trip('x1', cameras=('front',))
        trip_b = make_trip('x2', cameras=('front',))
        trip_c = make_trip('x3', cameras=('front',))
        for trip in (trip_a, trip_b, trip_c):
            write_videos(self.root, trip)
        entry_a = add_entry(manifest, trip_a, 'open', ['front'], expires_at=stamp)
        entry_b = add_entry(manifest, trip_b, 'open', ['front'])
        entry_c = add_entry(manifest, trip_c, 'private', ['front'])
        desired = build_staging([(trip_a, entry_a), (trip_b, entry_b), (trip_c, entry_c)],
                                self.root, self.staging, self.cache, fake_transcoder)
        for key, obj in desired.items():
            if key == 'a/{}.json'.format(entry_a['share_id']):
                self.assertEqual(obj['expires_at'], stamp)
            else:
                self.assertNotIn('expires_at', obj, key)
        body = json.loads((self.staging / 'a' / (entry_a['share_id'] + '.json')).read_text(encoding='utf-8'))
        self.assertEqual(body['expires_at'], stamp)

    def test_extending_the_expiry_changes_the_json_digest_only(self):
        manifest = empty_manifest()
        trip = make_trip('x1', cameras=('front',))
        write_videos(self.root, trip)
        entry = add_entry(manifest, trip, 'open', ['front'], expires_at='2026-12-09T15:00:00Z')
        first = build_staging([(trip, entry)], self.root, self.staging, self.cache, fake_transcoder)
        update_entry(manifest, trip, expires_at='2026-12-12T15:00:00Z')
        second = build_staging([(trip, entry)], self.root, self.staging, self.cache, fake_transcoder)
        plan = plan_publish(second, {k: v['digest'] for k, v in first.items()})
        self.assertEqual(plan['upload'], ['a/{}.json'.format(entry['share_id'])])

    def test_missing_video_fails_before_transcoding(self):
        transcoder = Mock()
        trip1 = make_trip('x1', cameras=('front',))
        trip2 = make_trip('x2', cameras=('front',))
        write_videos(self.root, trip1)  # x2's file is never written
        manifest = empty_manifest()
        pairs = [
            (trip1, add_entry(manifest, trip1, 'open', ['front'])),
            (trip2, add_entry(manifest, trip2, 'open', ['front'])),
        ]
        with self.assertRaises(StagingError) as ctx:
            build_staging(pairs, self.root, self.staging, self.cache, transcoder)
        transcoder.assert_not_called()
        self.assertIn('x2_front.mp4', str(ctx.exception))
        self.assertFalse(self.staging.exists())

    def test_camera_dropped_from_index_fails_before_transcoding(self):
        transcoder = Mock()
        trip = make_trip('x1')
        write_videos(self.root, trip)
        manifest = empty_manifest()
        entry = add_entry(manifest, trip, 'open', ['front', 'rear'])
        trip['video_rear'] = None  # trip re-imported without the rear video
        with self.assertRaises(StagingError) as ctx:
            build_staging([(trip, entry)], self.root, self.staging, self.cache, transcoder)
        transcoder.assert_not_called()
        self.assertIn('x1', str(ctx.exception))
        self.assertIn('rear', str(ctx.exception))
        self.assertFalse(self.staging.exists())

    def test_transcoder_called_positionally(self):
        trip = make_trip('x1', cameras=('front',))
        write_videos(self.root, trip)
        manifest = empty_manifest()
        entry = add_entry(manifest, trip, 'open', ['front'])
        transcoder = Mock(side_effect=fake_transcoder)
        build_staging([(trip, entry)], self.root, self.staging, self.cache, transcoder)
        transcoder.assert_called_once_with(self.root / trip['video_front'], self.cache)

    def test_staging_layout_and_digests(self):
        _, pairs = self._fixture()
        OPEN = pairs[0][1]['share_id']
        PRIV = pairs[1][1]['share_id']
        desired = build_staging(pairs, self.root, self.staging, self.cache, fake_transcoder)
        self.assertEqual(set(desired), {
            'a/{}.json'.format(OPEN), 'a/v/{}_front.mp4'.format(OPEN),
            'p/{}.json'.format(PRIV), 'p/v/{}_front.mp4'.format(PRIV),
            'p/v/{}_rear.mp4'.format(PRIV), 'p/index.json'})
        for key, obj in desired.items():
            self.assertTrue((self.staging / key).is_file())
            self.assertEqual(obj['size'], (self.staging / key).stat().st_size)
            self.assertEqual(obj['path'], str(self.staging / key))
        self.assertEqual(desired['a/v/{}_front.mp4'.format(OPEN)]['digest'], 'k-20261201080000_front')
        self.assertEqual(len(desired['a/{}.json'.format(OPEN)]['digest']), 64)
        self.assertEqual(len(desired['p/index.json']['digest']), 64)
        index = json.loads((self.staging / 'p' / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual({item['id'] for item in index['trips']}, {OPEN, PRIV})

    def test_videos_are_hard_links_into_cache(self):
        _, pairs = self._fixture()
        OPEN = pairs[0][1]['share_id']
        build_staging(pairs, self.root, self.staging, self.cache, fake_transcoder)
        linked = self.staging / 'a' / 'v' / (OPEN + '_front.mp4')
        cached = self.cache / '20261201080000_front.mp4'
        self.assertTrue(linked.samefile(str(cached)))

    def test_private_ids_never_under_open_prefix(self):
        _, pairs = self._fixture()
        PRIV = pairs[1][1]['share_id']
        desired = build_staging(pairs, self.root, self.staging, self.cache, fake_transcoder)
        for key in desired:
            if PRIV in key:
                self.assertTrue(key.startswith('p/'), key)
        forbidden = [PRIV, '20261201080000', '20261202090000', 'merged_videos', NOTES_TEXT]
        files = [p for p in (self.staging / 'a').rglob('*') if p.is_file()]
        self.assertEqual(len(files), 2)
        for path in files:
            content = path.read_bytes().decode('utf-8', 'replace')
            for needle in forbidden:
                self.assertNotIn(needle, content, '{} leaks in {}'.format(needle, path.name))

    def test_rebuild_removes_stale_files(self):
        manifest, pairs = self._fixture()
        PRIV = pairs[1][1]['share_id']
        build_staging(pairs, self.root, self.staging, self.cache, fake_transcoder)
        self.assertTrue((self.staging / 'p' / (PRIV + '.json')).is_file())
        remove_entry(manifest, pairs[1][0]['id'])
        desired = build_staging(pairs[:1], self.root, self.staging, self.cache, fake_transcoder)
        self.assertFalse((self.staging / 'p' / (PRIV + '.json')).exists())
        self.assertFalse((self.staging / 'p' / 'v').exists())
        on_disk = {str(p.relative_to(self.staging)) for p in self.staging.rglob('*') if p.is_file()}
        self.assertEqual(on_disk, set(desired))
        self.assertFalse(self.staging.with_name('staging.tmp').exists())

    def test_empty_selection_still_writes_empty_private_index(self):
        desired = build_staging([], self.root, self.staging, self.cache, fake_transcoder)
        self.assertEqual(set(desired), {'p/index.json'})
        index = json.loads((self.staging / 'p' / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual(index['trips'], [])

    def test_transcode_failure_leaves_previous_staging_intact(self):
        _, pairs = self._fixture()
        build_staging(pairs, self.root, self.staging, self.cache, fake_transcoder)
        before = {str(p.relative_to(self.staging)) for p in self.staging.rglob('*') if p.is_file()}
        boom = Mock(side_effect=RuntimeError('ffmpeg falhou'))
        with self.assertRaises(RuntimeError):
            build_staging(pairs, self.root, self.staging, self.cache, boom)
        after = {str(p.relative_to(self.staging)) for p in self.staging.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_refuses_staging_dir_that_contains_root_or_cache(self):
        with self.assertRaises(StagingError):
            build_staging([], self.root, self.root, self.cache, fake_transcoder)
        with self.assertRaises(StagingError):
            build_staging([], self.root, self.cache.parent, self.cache, fake_transcoder)
        self.assertTrue(self.root.exists())


class PlanPublishTest(StageTestBase):
    def test_plan_publish(self):
        desired = {
            'a/x.json': {'digest': 'd1', 'size': 1, 'path': 'p1'},
            'p/y.json': {'digest': 'd2', 'size': 1, 'path': 'p2'},
            'p/index.json': {'digest': 'd3', 'size': 1, 'path': 'p3'},
        }
        plan = plan_publish(desired, {'a/x.json': 'd1', 'p/y.json': 'old', 'p/gone.json': 'd9'})
        self.assertEqual(plan, {
            'upload': ['p/index.json', 'p/y.json'],
            'delete': ['p/gone.json'],
            'unchanged': ['a/x.json'],
        })

    def test_visibility_change_deletes_old_keys(self):
        manifest = empty_manifest()
        trip = make_trip('20261201080000')
        write_videos(self.root, trip)
        entry = add_entry(manifest, trip, 'private', ['front', 'rear'])
        old_sid = entry['share_id']
        first = build_staging(resolve_entries(manifest, [trip]), self.root, self.staging, self.cache, fake_transcoder)
        published = {key: obj['digest'] for key, obj in first.items()}

        update_entry(manifest, trip, visibility='open')
        self.assertNotEqual(manifest['entries'][0]['share_id'], old_sid)
        desired = build_staging(resolve_entries(manifest, [trip]), self.root, self.staging, self.cache, fake_transcoder)
        plan = plan_publish(desired, published)

        old_keys = [k for k in published if old_sid in k]
        self.assertEqual(len(old_keys), 3)
        for key in old_keys:
            self.assertIn(key, plan['delete'])
        for key in plan['upload']:
            if key.startswith('a/'):
                self.assertNotIn(old_sid, key)
        self.assertTrue(any(k.startswith('a/') for k in plan['upload']))


class FormatPlanTest(unittest.TestCase):
    def _text(self, total):
        desired = {
            'a/x.json': {'digest': 'd1', 'size': total - 100, 'path': 'p1'},
            'p/y.json': {'digest': 'd2', 'size': 100, 'path': 'p2'},
        }
        plan = {'upload': ['p/y.json'], 'delete': ['p/gone.json'], 'unchanged': ['a/x.json']}
        return format_plan(plan, desired)

    def test_format_plan_warns_over_free_tier(self):
        self.assertIn('acima dos 10 GB gratuitos', self._text(11 * 10**9))
        self.assertNotIn('acima dos 10 GB gratuitos', self._text(1 * 10**9))

    def test_format_plan_lists_sections(self):
        text = self._text(1 * 10**9)
        self.assertIn('Enviar', text)
        self.assertIn('Apagar', text)
        self.assertIn('Sem mudança', text)
        self.assertIn('p/gone.json', text)

    def test_free_tier_constant(self):
        self.assertEqual(FREE_TIER_BYTES, 10 * 10**9)


if __name__ == '__main__':
    unittest.main()
