"""build_from_trajectory.build(): trips from 205trajectory tracks. Synthetic data only; ffmpeg mocked."""
import io
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from src.extraction import build_database as bd
from src.extraction import build_from_trajectory as bt
from tests.trajectory_fixtures import write_trajectory

TRIP_ID = '20260101100000'
START_UTC = datetime(2026, 1, 1, 13, 0, 0)  # camera 10:00 with a 10800 s offset


def fake_merge(video_list, output_path, camera_type='Rear', debug_log=None, use_stream_copy=True):
    Path(output_path).write_bytes(b'x')
    return True, ['merged ' + camera_type]


class BuildFromTrajectoryCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.traj, self.rear, self.front, self.out = (root / n for n in ('traj', 'rear', 'front', 'out'))
        for directory in (self.traj, self.rear, self.front, self.out):
            directory.mkdir()

    def run_build(self, tar_dir=None):
        env = mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': '10800'})
        with env, \
                mock.patch.object(bd, 'merge_videos', side_effect=fake_merge), \
                mock.patch.object(bd, 'extract_video_duration', return_value=600.0), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as stdout:
            result = bt.build(str(self.traj), tar_dir, str(self.rear), str(self.front), str(self.out))
        self.output = stdout.getvalue()
        return result

    def trips(self):
        return json.loads((self.out / 'data' / 'trips.json').read_text())['trips']

    def add_moving_trajectory(self):
        write_trajectory(self.traj, 'moving', START_UTC, 600)

    def add_videos(self, rear=True, front=True):
        if front:
            (self.front / (TRIP_ID + '_0600.mp4')).write_bytes(b'')
        if rear:
            (self.rear / (TRIP_ID + '_0600_A.mp4')).write_bytes(b'')


class TestBuild(BuildFromTrajectoryCase):
    def test_builds_trip_with_videos(self):
        self.add_moving_trajectory()
        self.add_videos()
        self.assertEqual(self.run_build(), 0)
        trips = self.trips()
        self.assertEqual(len(trips), 1)
        trip = trips[0]
        self.assertEqual(trip['id'], TRIP_ID)
        self.assertEqual(trip['video_status'], 'ok')
        self.assertEqual(trip['video_sync']['clock_source'], 'trajectory')
        self.assertEqual(trip['video_sync']['clock_check'], 'none')
        self.assertEqual(trip['video_sync']['confidence'], 'medium')
        self.assertTrue((self.out / 'merged_videos' / (TRIP_ID + '_rear.mp4')).exists())
        report = (self.out / 'data' / 'merge_report.txt').read_text()
        self.assertIn('TRIP: ' + TRIP_ID, report)
        self.assertIn(TRIP_ID, self.output)

    def test_trip_without_any_video(self):
        self.add_moving_trajectory()
        self.assertEqual(self.run_build(), 0)
        trip = self.trips()[0]
        self.assertEqual(trip['video_status'], 'no_videos')
        self.assertIsNone(trip['video_rear'])
        self.assertEqual(trip['video_sync']['status'], 'unavailable')

    def test_only_front_videos(self):
        self.add_moving_trajectory()
        self.add_videos(rear=False)
        self.assertEqual(self.run_build(), 0)
        self.assertEqual(self.trips()[0]['video_status'], 'no_rear')

    def test_videos_outside_window_are_ignored(self):
        self.add_moving_trajectory()
        (self.front / '20260101110000_0600.mp4').write_bytes(b'')
        self.assertEqual(self.run_build(), 0)
        self.assertEqual(self.trips()[0]['video_status'], 'no_videos')

    def test_no_trips_returns_1(self):
        write_trajectory(self.traj, 'parked', START_UTC, 600, step_deg=0.0, speed=0.0)
        self.assertEqual(self.run_build(), 1)
        self.assertFalse((self.out / 'data' / 'trips.json').exists())

    def test_unreadable_segment_warns_and_continues(self):
        self.add_moving_trajectory()
        broken = self.traj / 'broken'
        broken.mkdir()
        (broken / 'seg_000000.geojson.gz').write_bytes(b'not gzip')
        with self.assertLogs('src.extraction.trajectory', 'WARNING'):
            self.assertEqual(self.run_build(), 0)
        self.assertEqual(len(self.trips()), 1)
        self.assertIn('seg_000000.geojson.gz', self.output)


class TestNmeaClockCheck(BuildFromTrajectoryCase):
    def test_only_overlapping_archives_feed_the_clock_check(self):
        self.add_moving_trajectory()
        tar_dir = Path(self._tmp.name) / 'tar'
        tar_dir.mkdir()
        for name in (TRIP_ID + '_0600.git', '20260101120000_0600.git'):
            (tar_dir / name).write_bytes(b'')
        read, seen = [], {}
        nmea = [{'timestamp': START_UTC, 'lat': 0.0, 'lon': 0.0, 'speed_kmh': 50.0}]

        def fake_extract(path, errors=None):
            read.append(os.path.basename(path))
            return list(nmea)

        def fake_check(points, nmea_points, default_offset_s):
            seen.update(nmea=nmea_points, offset=default_offset_s)
            return {'offset_s': 10805.0, 'offset_spread_s': 0.0, 'offset_typical_spread_s': 0.0,
                    'offset_outlier_segments': 0, 'offset_samples': 1, 'confidence': 'high',
                    'clock_check': 'nmea', 'clock_check_delta_s': 5.0}

        with mock.patch.object(bt.bd, 'extract_gps_from_tar', side_effect=fake_extract), \
                mock.patch.object(bt, 'check_clock', side_effect=fake_check):
            self.assertEqual(self.run_build(str(tar_dir)), 0)
        self.assertEqual(read, [TRIP_ID + '_0600.git'])
        self.assertEqual(seen['nmea'], nmea)
        self.assertEqual(seen['offset'], 10800.0)
        sync = self.trips()[0]['video_sync']
        self.assertEqual(sync['clock_check'], 'nmea')
        self.assertEqual(sync['confidence'], 'high')
        self.assertEqual(sync['clock_offset_s'], 10805.0)


if __name__ == '__main__':
    unittest.main()
