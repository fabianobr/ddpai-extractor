"""build_from_trajectory.build(): trips from 205trajectory tracks. Synthetic data only; ffmpeg mocked."""
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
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

    def run_build(self, tar_dir=None, offset='10800', duration=600.0, merge=fake_merge):
        env = mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': offset})
        with env, \
                mock.patch.object(bd, 'merge_videos', side_effect=merge), \
                mock.patch.object(bd, 'extract_video_duration', return_value=duration), \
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


class TestVideoCoverage(BuildFromTrajectoryCase):
    def test_cameras_with_uneven_footage_are_merged_in_full(self):
        self.add_moving_trajectory()
        for minute in range(10):                      # rear 10:00-10:09, front 10:05-10:09
            (self.rear / ('2026010110%02d00_0060_A.mp4' % minute)).write_bytes(b'')
        for minute in range(5, 10):
            (self.front / ('2026010110%02d00_0060.mp4' % minute)).write_bytes(b'')
        merged = {}

        def recording_merge(video_list, output_path, camera_type='Rear', debug_log=None, use_stream_copy=True):
            merged[camera_type] = [os.path.basename(path) for path in video_list]
            return fake_merge(video_list, output_path, camera_type)

        self.assertEqual(self.run_build(duration=60.0, merge=recording_merge), 0)
        self.assertEqual(len(merged['Rear']), 10)
        self.assertEqual(merged['Front'][0], '20260101100500_0060.mp4')
        self.assertEqual(len(merged['Front']), 5)
        trip = self.trips()[0]
        self.assertEqual(trip['video_status'], 'ok')
        self.assertTrue(trip['video_rear'] and trip['video_front'])
        sync = trip['video_sync']
        self.assertTrue(all(value is not None for value in sync['rear']))
        self.assertIsNone(sync['front'][0])          # front has no footage for the first minutes
        self.assertIsNotNone(sync['front'][-1])
        self.assertEqual(sync['status'], 'partial')

    def test_single_camera_with_footage_is_merged(self):
        self.add_moving_trajectory()
        self.add_videos(rear=False)
        self.assertEqual(self.run_build(), 0)
        trip = self.trips()[0]
        self.assertEqual(trip['video_status'], 'no_rear')
        self.assertIsNone(trip['video_rear'])
        self.assertEqual(trip['video_front'], 'merged_videos/%s_front.mp4' % TRIP_ID)
        self.assertTrue((self.out / 'merged_videos' / (TRIP_ID + '_front.mp4')).exists())
        self.assertFalse((self.out / 'merged_videos' / (TRIP_ID + '_rear.mp4')).exists())
        self.assertEqual(trip['video_sync']['status'], 'ok')
        self.assertEqual(len(trip['video_sync']['front']), len(trip['points']))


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


class TestNmeaWholeArchives(BuildFromTrajectoryCase):
    def test_archives_touching_the_trip_are_passed_whole(self):
        # Clipping an archive at the margin would make its first fixes look late (bad calibration).
        self.add_moving_trajectory()
        tar_dir = Path(self._tmp.name) / 'tar'
        tar_dir.mkdir()
        near = TRIP_ID + '_0600.git'
        away = '20260101100500_0060.git'  # inside the camera window, but its fixes are hours away
        for name in (near, away):
            (tar_dir / name).write_bytes(b'')
        early = {'timestamp': START_UTC - timedelta(minutes=10), 'lat': 0.0, 'lon': 0.0, 'speed_kmh': 50.0}
        inside = {'timestamp': START_UTC, 'lat': 0.0, 'lon': 0.0, 'speed_kmh': 50.0}
        far = {'timestamp': START_UTC + timedelta(hours=5), 'lat': 0.0, 'lon': 0.0, 'speed_kmh': 50.0}
        seen = {}

        def fake_extract(path, errors=None):
            return [early, inside] if os.path.basename(path) == near else [far]

        def fake_check(points, nmea_points, default_offset_s):
            seen['nmea'] = nmea_points
            return {'offset_s': 10800.0, 'offset_spread_s': 0.0, 'offset_typical_spread_s': 0.0,
                    'offset_outlier_segments': 0, 'offset_samples': 1, 'confidence': 'high',
                    'clock_check': 'nmea', 'clock_check_delta_s': 0.0}

        with mock.patch.object(bt.bd, 'extract_gps_from_tar', side_effect=fake_extract), \
                mock.patch.object(bt, 'check_clock', side_effect=fake_check):
            self.assertEqual(self.run_build(str(tar_dir)), 0)
        self.assertEqual(seen['nmea'], [early, inside])


NMEA_LAG_S = 49  # the same place shows up this many seconds later in the NMEA track


def nmea_like_trajectory(count=600, camera_offset_s=10849):
    """NMEA points on the path of ``write_trajectory`` (+NMEA_LAG_S late); segment names follow the camera clock."""
    points = []
    for i in range(count):
        minute_start = START_UTC + timedelta(seconds=NMEA_LAG_S + (i // 60) * 60)
        points.append({'lat': round(i * 0.0002, 6), 'lon': 0.0, 'speed_kmh': 50.0, 'altitude': 10.0,
                       'heading': 90.0, 'timestamp': START_UTC + timedelta(seconds=i + NMEA_LAG_S),
                       'camera_segment': (minute_start - timedelta(seconds=camera_offset_s)).strftime('%Y%m%d%H%M%S')})
    return points


class TestWrongDefaultOffset(BuildFromTrajectoryCase):
    """Host zone differs from the camera zone: the default offset (0) is wrong, the data used 10800."""

    def setUp(self):
        super().setUp()
        self.add_moving_trajectory()
        self.add_videos()
        self.tar_dir = Path(self._tmp.name) / 'tar'
        self.tar_dir.mkdir()
        for name in ('20260101100049_0600.git',      # camera 10:00:49: ~3 h away from the default window
                     '20260101000000_0600.git',      # 10 h earlier: inside +-1 day, outside the GPS window
                     '20251225100000_0600.git'):     # days earlier: never read
            (self.tar_dir / name).write_bytes(b'')
        self.read = []

    def fake_extract(self, path, errors=None):
        self.read.append(os.path.basename(path))
        return nmea_like_trajectory()

    def test_measures_the_real_offset_and_picks_the_right_videos(self):
        with mock.patch.object(bt.bd, 'extract_gps_from_tar', side_effect=self.fake_extract):
            self.assertEqual(self.run_build(str(self.tar_dir), offset='0'), 0)
        trip = self.trips()[0]
        sync = trip['video_sync']
        self.assertEqual(sync['clock_check'], 'nmea')
        self.assertEqual(sync['confidence'], 'low')
        self.assertEqual(sync['clock_offset_s'], 10800)
        self.assertEqual(sync['clock_check_delta_s'], 10800)
        self.assertIn('AVISO', self.output)
        self.assertIn('DDPAI_CAMERA_UTC_OFFSET_S', self.output)
        self.assertEqual(trip['id'], '20260101130000')  # the id keeps the default offset (spec)
        self.assertEqual(trip['video_status'], 'ok')
        self.assertNotIn('20251225100000_0600.git', self.read)

    def test_correct_default_offset_reads_only_overlapping_archives(self):
        with mock.patch.object(bt.bd, 'extract_gps_from_tar', side_effect=self.fake_extract):
            self.assertEqual(self.run_build(str(self.tar_dir), offset='10800'), 0)
        self.assertEqual(self.trips()[0]['video_sync']['clock_check'], 'nmea')
        self.assertEqual(self.trips()[0]['video_sync']['clock_check_delta_s'], 0)
        self.assertEqual(sorted(set(self.read)), ['20260101100049_0600.git'])


class TestMessagesAndOffsetErrors(BuildFromTrajectoryCase):
    def test_messages_are_portuguese_with_diacritics(self):
        self.add_moving_trajectory()
        broken = self.traj / 'broken'
        broken.mkdir()
        (broken / 'seg_000000.geojson.gz').write_bytes(b'not gzip')
        with self.assertLogs('src.extraction.trajectory', 'WARNING'):
            self.run_build()
        self.assertIn('Lendo trajetórias', self.output)
        self.assertIn('AVISO: segmentos de trajetória ilegíveis', self.output)
        self.assertIn('relógio', self.output)

    def test_invalid_offset_env_prints_error_and_returns_2(self):
        self.add_moving_trajectory()
        with mock.patch('sys.stderr', new_callable=io.StringIO) as stderr:
            result = self.run_build(offset='abc')
        self.assertEqual(result, 2)
        self.assertIn('DDPAI_CAMERA_UTC_OFFSET_S', stderr.getvalue())
        self.assertIn('ERRO', stderr.getvalue())

    def test_main_returns_2_on_invalid_offset_env(self):
        self.add_moving_trajectory()
        env = mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': 'abc'})
        with env, mock.patch('sys.stdout', new_callable=io.StringIO), \
                mock.patch('sys.stderr', new_callable=io.StringIO) as stderr:
            result = bt.main([str(self.traj), '-', str(self.rear), str(self.front), str(self.out)])
        self.assertEqual(result, 2)
        self.assertIn('ERRO', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
