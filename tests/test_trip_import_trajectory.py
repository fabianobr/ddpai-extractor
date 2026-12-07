"""trip_import: choosing between the camera trajectory tracks and the NMEA archives."""
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from src.processing import trip_import
from src.processing.trip_import import (
    choose_source, discover_trajectory_trips, find_disks, import_trips, warn_unreadable_trajectories)
from tests.trajectory_fixtures import write_trajectory


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)


class TestChooseSource(TempCase):
    def disk(self, *folders):
        for folder in folders:
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        return self.root

    def test_choose_source_auto_prefers_trajectory(self):
        disk = self.disk('DCIM/205trajectory', 'DCIM/203gps/tar')
        self.assertEqual(choose_source(disk, 'auto'), 'trajeto')

    def test_choose_source_auto_falls_back_to_gps(self):
        disk = self.disk('DCIM/203gps/tar')
        self.assertEqual(choose_source(disk, 'auto'), 'gps')

    def test_choose_source_explicit_missing_raises(self):
        disk = self.disk('DCIM/203gps/tar')
        with self.assertRaises(ValueError):
            choose_source(disk, 'trajeto')
        with self.assertRaises(ValueError):
            choose_source(self.root / 'outro', 'gps')

    def test_choose_source_explicit_present(self):
        disk = self.disk('DCIM/205trajectory', 'DCIM/203gps/tar')
        self.assertEqual(choose_source(disk, 'gps'), 'gps')
        self.assertEqual(choose_source(disk, 'trajeto'), 'trajeto')

    def test_find_disks_accepts_trajectory_only_card(self):
        card = self.root / 'card'
        (card / 'DCIM/205trajectory').mkdir(parents=True)
        other = self.root / 'other'
        other.mkdir()

        def fake_glob(pattern):
            return [str(card), str(other)] if pattern == '/media/*/*' else []

        with patch('src.processing.trip_import.glob.glob', side_effect=fake_glob):
            self.assertEqual(find_disks(), [card])


class TestDiscoverTrajectoryTrips(TempCase):
    def test_discover_trips_by_local_day_including_midnight_crossing(self):
        zone = timezone(timedelta(hours=-3))
        # 02:50-03:20 UTC on day D+1 = 23:50 (D) - 00:20 (D+1) local
        folder = write_trajectory(self.root, 'night', datetime(2026, 11, 22, 2, 50), 1800)
        write_trajectory(self.root, 'later', datetime(2026, 11, 23, 14, 0), 600)
        for day, expected in ((date(2026, 11, 21), [folder]), (date(2026, 11, 22), [folder]),
                              (date(2026, 11, 20), [])):
            trips, unreadable = discover_trajectory_trips(str(self.root), day, zone)
            self.assertEqual([[t.folder for t in trip] for trip in trips],
                             [[f] for f in expected], day)
            self.assertEqual(unreadable, [])

    def test_unreadable_segment_is_reported_and_does_not_stop(self):
        zone = timezone.utc
        write_trajectory(self.root, 'good', datetime(2026, 11, 21, 12, 0), 600)
        bad = self.root / 'bad'
        bad.mkdir()
        (bad / 'seg_000000.geojson.gz').write_bytes(b'not gzip')
        trips, unreadable = discover_trajectory_trips(str(self.root), date(2026, 11, 21), zone)
        self.assertEqual(len(trips), 1)
        self.assertEqual(unreadable, [str(bad / 'seg_000000.geojson.gz')])

    def test_warning_names_each_segment(self):
        import io
        out = io.StringIO()
        warn_unreadable_trajectories(['/x/seg_000000.geojson.gz', '/x/seg_000000.geojson.gz'], out=out)
        self.assertIn('/x/seg_000000.geojson.gz', out.getvalue())
        self.assertEqual(out.getvalue().count('/x/seg_000000.geojson.gz'), 1)
        self.assertIn('AVISO', out.getvalue())
        silent = io.StringIO()
        warn_unreadable_trajectories([], out=silent)
        self.assertEqual(silent.getvalue(), '')


class TestImportTrajectory(TempCase):
    def run_import(self, paths, **kwargs):
        calls = []
        seen = {}

        def runner(cmd, cwd=None, env=None):
            calls.append(cmd)
            traj = Path(cmd[3])
            seen['links'] = {p.name: os.path.realpath(str(p)) for p in traj.iterdir()}
            seen['islink'] = all(p.is_symlink() for p in traj.iterdir())
            out = Path(cmd[7])
            (out / 'data').mkdir(parents=True, exist_ok=True)
            (out / 'data/trips.json').write_text(json.dumps(
                {'generated_at': 'new', 'trips': [{'id': '20261121090000', 'points': []}]}))
            (out / 'data/merge_report.txt').write_text('TRIP: 20261121090000\n')
            return 0

        kwargs.setdefault('notify', lambda message: None)
        result = import_trips([str(p) for p in paths], '/rear', '/front', root=self.root / 'repo',
                              runner=runner, source='trajeto', **kwargs)
        return result, calls, seen

    def setUp(self):
        super().setUp()
        (self.root / 'repo/data').mkdir(parents=True)
        self.traj = self.root / 'traj'
        self.traj.mkdir()
        self.folders = [write_trajectory(self.traj, name, datetime(2026, 11, 21, 12, 0), 10)
                        for name in ('aaaa', 'bbbb')]

    def test_import_trajectory_runs_trajectory_builder(self):
        result, calls, seen = self.run_import(self.folders, nmea_dir='/disk/DCIM/203gps/tar')
        self.assertEqual(result, 0)
        cmd = calls[0]
        self.assertEqual(cmd[1:3], ['-m', 'src.extraction.build_from_trajectory'])
        self.assertEqual(cmd[0], trip_import.sys.executable)
        self.assertEqual(cmd[4:7], ['/disk/DCIM/203gps/tar', '/rear', '/front'])
        self.assertTrue(seen['islink'])
        self.assertEqual(seen['links'], {os.path.basename(f): os.path.realpath(f) for f in self.folders})
        index = json.loads((self.root / 'repo/data/trips.json').read_text())
        self.assertEqual([t['id'] for t in index['trips']], ['20261121090000'])

    def test_missing_nmea_dir_passes_dash(self):
        _, calls, _ = self.run_import(self.folders)
        self.assertEqual(calls[0][4], '-')


class TestMainTrajectory(TempCase):
    def make_disk(self, with_gps=False, rear=True):
        disk = self.root / 'disk'
        write_trajectory(disk / 'DCIM/205trajectory', 'abcd', datetime(2026, 11, 21, 12, 0), 1200)
        (disk / 'DCIM/200video/rear').mkdir(parents=True)
        front = disk / 'DCIM/200video/front'
        front.mkdir(parents=True)
        # camera clock = UTC-3 (offset 10800 s): the trip starts 09:00 camera time
        (front / '20261121085900_0120_F.mp4').write_bytes(b'v')
        if rear:
            (disk / 'DCIM/200video/rear/20261121085900_0120_R.mp4').write_bytes(b'v')
        if with_gps:
            (disk / 'DCIM/203gps/tar').mkdir(parents=True)
        return disk

    def run_main(self, disk, *extra, day='2026-11-21'):
        import io
        from contextlib import redirect_stdout
        argv = ['trip_import', '--disco', str(disk), '--data', day, '--todas'] + list(extra)
        out = io.StringIO()
        with patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': '10800'}), \
                patch('sys.argv', argv), patch.object(trip_import, 'import_trips', return_value=0) as imp, \
                redirect_stdout(out):
            with patch.object(trip_import.traj, 'camera_offset_s', side_effect=lambda t: 10800.0):
                rc = trip_import.main()
        return rc, out.getvalue(), imp

    def test_listing_and_import_call(self):
        disk = self.make_disk(with_gps=True)
        rc, text, imp = self.run_main(disk)
        self.assertEqual(rc, 0)
        self.assertRegex(text, r'  1\. \d\d/\d\d \d\d:\d\d → \d\d/\d\d \d\d:\d\d \| \d+\.\d km \| com vídeo')
        args, kwargs = imp.call_args
        self.assertEqual(args[0], [str(disk / 'DCIM/205trajectory/abcd')])
        self.assertEqual(kwargs['source'], 'trajeto')
        self.assertEqual(kwargs['nmea_dir'], disk / 'DCIM/203gps/tar')

    def test_without_gps_folder_nmea_dir_is_none(self):
        rc, text, imp = self.run_main(self.make_disk())
        self.assertIsNone(imp.call_args[1]['nmea_dir'])

    def test_trajectory_only_disk_is_complete(self):
        # no DCIM/203gps/tar: must not be rejected as incomplete
        rc, text, imp = self.run_main(self.make_disk(), '--fonte', 'trajeto')
        self.assertEqual(rc, 0)

    def test_sem_video_when_no_camera_has_footage(self):
        disk = self.make_disk()
        for folder in ('front', 'rear'):
            for f in (disk / 'DCIM/200video' / folder).iterdir():
                f.unlink()
        rc, text, imp = self.run_main(disk)
        self.assertIn('| sem vídeo', text)

    def test_listing_window_uses_one_offset_like_the_builder(self):
        disk = self.make_disk()
        group = trip_import.traj.group_trajectories(
            trip_import.traj.load_trajectories(str(disk / 'DCIM/205trajectory')))[0]
        with patch.object(trip_import.traj, 'camera_offset_s', return_value=10800.0) as offset:
            label = trip_import.trajectory_video_label(group, disk / 'DCIM/200video/rear',
                                                       disk / 'DCIM/200video/front')
        self.assertEqual(label, 'com vídeo')
        self.assertEqual(offset.call_count, 1)

    def test_listing_says_only_front_when_rear_has_no_footage(self):
        rc, text, imp = self.run_main(self.make_disk(rear=False))
        self.assertIn('| só dianteira', text)
        self.assertNotIn('com vídeo', text)

    def test_listing_says_only_rear_when_front_has_no_footage(self):
        disk = self.make_disk()
        for f in (disk / 'DCIM/200video/front').iterdir():
            f.unlink()
        rc, text, imp = self.run_main(disk)
        self.assertIn('| só traseira', text)

    def test_hint_to_try_gps_when_auto_found_no_trajectory_trip(self):
        disk = self.make_disk(with_gps=True)
        rc, text, imp = self.run_main(disk, day='2026-11-10')
        self.assertEqual(rc, 1)
        self.assertIn('--fonte gps', text)
        imp.assert_not_called()

    def test_no_hint_when_source_was_explicit(self):
        disk = self.make_disk(with_gps=True)
        rc, text, _ = self.run_main(disk, '--fonte', 'trajeto', day='2026-11-10')
        self.assertEqual(rc, 1)
        self.assertNotIn('--fonte gps', text)

    def test_no_hint_when_the_disk_has_no_gps_folder(self):
        rc, text, _ = self.run_main(self.make_disk(), day='2026-11-10')
        self.assertEqual(rc, 1)
        self.assertNotIn('--fonte gps', text)

    def test_invalid_camera_offset_env_is_a_clear_error(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        disk = self.make_disk(with_gps=True)
        argv = ['trip_import', '--disco', str(disk), '--data', '2026-11-21', '--todas']
        err = io.StringIO()
        with patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': 'abc'}), patch('sys.argv', argv), \
                patch.object(trip_import, 'import_trips', return_value=0) as imp, \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = trip_import.main()
        self.assertEqual(rc, 2)
        self.assertIn('DDPAI_CAMERA_UTC_OFFSET_S', err.getvalue())
        self.assertIn('ERRO', err.getvalue())
        imp.assert_not_called()


if __name__ == '__main__':
    unittest.main()
