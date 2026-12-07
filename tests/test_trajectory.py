"""Reading and grouping the camera's 205trajectory tracks (synthetic data only)."""
import math
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from src.extraction import trajectory as tj
from tests.trajectory_fixtures import write_segment, write_trajectory

T0 = datetime(2026, 1, 1, 13, 0, 0)


class ReadTrajectoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def test_reads_points_in_builder_format(self):
        folder = write_trajectory(self.root, 'a', T0, 3, step_deg=0.001, speed=50.0, alt=10.0)
        points = tj.read_trajectory(folder)
        self.assertEqual(len(points), 3)
        self.assertEqual(set(points[0]), {'lat', 'lon', 'speed_kmh', 'altitude', 'heading', 'timestamp'})
        self.assertEqual(points[0]['speed_kmh'], 50.0)
        self.assertEqual(points[0]['altitude'], 10.0)
        self.assertEqual(points[0]['heading'], 90.0)
        self.assertEqual(points[0]['timestamp'], T0)
        self.assertEqual(points[2]['timestamp'], T0 + timedelta(seconds=2))
        self.assertEqual((points[2]['lat'], points[2]['lon']), (0.002, 0.0))

    def test_lat_lon_not_swapped(self):
        folder = os.path.join(self.root, 'a')
        os.makedirs(folder)
        write_segment(folder, 0, [0, 1000], [[10.5, -3.25, 7.0], [10.5, -3.25, 7.0]],
                      [1.0, 1.0], [0.0, 0.0], [1.0, 1.0], [9, 9])
        point = tj.read_trajectory(folder)[0]
        self.assertEqual((point['lat'], point['lon']), (-3.25, 10.5))

    def test_drops_invalid_fixes(self):
        folder = write_trajectory(self.root, 'a', T0, 5,
                                  hdop=[1.0, 99.9, 1.0, 1.0, 1.0],
                                  sat=[10, 10, 0, 10, 10])
        stamps = [p['timestamp'] for p in tj.read_trajectory(folder)]
        self.assertEqual(stamps, [T0, T0 + timedelta(seconds=3), T0 + timedelta(seconds=4)])

    def test_skips_points_with_null_or_non_numeric_fields(self):
        folder = os.path.join(self.root, 'a')
        os.makedirs(folder)
        base = int(T0.replace(tzinfo=timezone.utc).timestamp() * 1000)
        write_segment(folder, 0, [base, base + 1000, base + 2000, base + 3000, None],
                      [[0.0, 0.0, 5.0], [None, 0.001, 5.0], [0.0, None, 5.0], [0.0, 0.003, 5.0],
                       [0.0, 0.004, 5.0]],
                      [1.0] * 5, [0.0] * 5, [1.0] * 5, [9] * 5)
        points = tj.read_trajectory(folder)
        self.assertEqual([p['timestamp'] for p in points],
                         [T0, T0 + timedelta(seconds=3)])

    def test_bad_auxiliary_values_drop_nothing_but_the_bad_value(self):
        # One odd hdop/course/speed value or a short sat array must not cost the whole segment.
        folder = os.path.join(self.root, 'a')
        os.makedirs(folder)
        base = int(T0.replace(tzinfo=timezone.utc).timestamp() * 1000)
        write_segment(folder, 0, [base + i * 1000 for i in range(4)],
                      [[0.0, 0.001 * i, 5.0] for i in range(4)],
                      [10.0, None, 'x', 10.0], [90.0, '', 90.0, 90.0], [1.0, 'x', 1.0, 1.0], [9, 9, 9])
        points = tj.read_trajectory(folder)
        self.assertEqual(len(points), 4)
        self.assertEqual([p['speed_kmh'] for p in points], [10.0, 0.0, 0.0, 10.0])
        self.assertEqual([p['heading'] for p in points], [90.0, 0.0, 90.0, 90.0])

    def test_point_with_short_coordinates_is_skipped(self):
        folder = os.path.join(self.root, 'a')
        os.makedirs(folder)
        write_segment(folder, 0, [0, 1000, 2000], [[0.0, 0.0, 5.0], [0.0], [0.0, 0.002, 5.0]],
                      [1.0] * 3, [0.0] * 3, [1.0] * 3, [9] * 3)
        self.assertEqual(len(tj.read_trajectory(folder)), 2)

    def test_null_altitude_keeps_the_point_with_zero_altitude(self):
        folder = os.path.join(self.root, 'a')
        os.makedirs(folder)
        write_segment(folder, 0, [0, 1000], [[0.0, 0.0, None], [0.0, 0.001]],
                      [1.0, 1.0], [0.0, 0.0], [1.0, 1.0], [9, 9])
        points = tj.read_trajectory(folder)
        self.assertEqual([p['altitude'] for p in points], [0.0, 0.0])

    def test_multi_segment_dedup_and_sort(self):
        folder = write_trajectory(self.root, 'a', T0, 1200, segment_size=600)
        # A third file repeating the boundary timestamp (last point of segment 0).
        boundary = T0 + timedelta(seconds=599)
        write_segment(folder, 2, [int(boundary.replace(tzinfo=timezone.utc).timestamp() * 1000)],
                      [[0.0, 0.1198, 10.0]], [50.0], [90.0], [1.0], [10])
        points = tj.read_trajectory(folder)
        stamps = [p['timestamp'] for p in points]
        self.assertEqual(len(points), 1200)
        self.assertEqual(len(set(stamps)), 1200)
        self.assertEqual(stamps, sorted(stamps))

    def test_corrupt_segment_is_reported(self):
        folder = write_trajectory(self.root, 'a', T0, 1200, segment_size=600)
        bad = os.path.join(folder, 'seg_000001.geojson.gz')
        Path(bad).write_bytes(b'not a gzip file')
        errors = []
        with self.assertLogs(tj.logger, level='WARNING'):
            points = tj.read_trajectory(folder, errors=errors)
        self.assertEqual(len(points), 600)
        self.assertEqual([path for path, _ in errors], [bad])
        self.assertIsInstance(errors[0][1], Exception)

    def test_corrupt_segment_without_errors_list_does_not_raise(self):
        folder = write_trajectory(self.root, 'a', T0, 10)
        Path(folder, 'seg_000000.geojson.gz').write_bytes(b'garbage')
        with self.assertLogs(tj.logger, level='WARNING'):
            self.assertEqual(tj.read_trajectory(folder), [])


class LoadTrajectoriesTests(unittest.TestCase):
    def test_load_skips_state_and_empty(self):
        with tempfile.TemporaryDirectory() as root:
            write_trajectory(root, 'later', T0 + timedelta(hours=1), 5)
            write_trajectory(root, 'earlier', T0, 5)
            os.makedirs(os.path.join(root, '.state'))
            Path(root, '.state', 'x.state').write_text('whatever')
            os.makedirs(os.path.join(root, 'empty'))
            Path(root, 'stray.txt').write_text('not a folder')
            loaded = tj.load_trajectories(root)
        self.assertEqual([os.path.basename(t.folder) for t in loaded], ['earlier', 'later'])

    def test_load_reports_unreadable_files(self):
        with tempfile.TemporaryDirectory() as root:
            write_trajectory(root, 'ok', T0, 5)
            folder = write_trajectory(root, 'broken', T0 + timedelta(hours=1), 5)
            Path(folder, 'seg_000000.geojson.gz').write_bytes(b'garbage')
            errors = []
            with self.assertLogs(tj.logger, level='WARNING'):
                loaded = tj.load_trajectories(root, errors=errors)
        self.assertEqual([os.path.basename(t.folder) for t in loaded], ['ok'])
        self.assertEqual(len(errors), 1)


class GroupTrajectoriesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def _load(self):
        return tj.load_trajectories(self.root)

    def test_groups_merge_small_gaps_and_drop_parked(self):
        a_end = T0 + timedelta(seconds=600)
        c_start = a_end + timedelta(minutes=5)
        c_end = c_start + timedelta(seconds=600)
        d_start = c_end + timedelta(minutes=40)
        write_trajectory(self.root, 'a', T0, 600)
        write_trajectory(self.root, 'b', a_end + timedelta(seconds=30), 180, step_deg=0.0, speed=0.0)
        write_trajectory(self.root, 'c', c_start, 600)
        write_trajectory(self.root, 'd', d_start, 600)
        groups = tj.group_trajectories(self._load())
        self.assertEqual([[os.path.basename(t.folder) for t in g] for g in groups],
                         [['a', 'c'], ['d']])

    def test_drops_trips_under_2km(self):
        # 70 s * ~22 m = ~1.5 km: moving (not parked) but below MIN_TRAJECTORY_TRIP_KM.
        write_trajectory(self.root, 'short', T0, 70)
        self.assertEqual(tj.group_trajectories(self._load()), [])

    def test_trip_points_merged_sorted_deduplicated(self):
        write_trajectory(self.root, 'a', T0, 600)
        write_trajectory(self.root, 'c', T0 + timedelta(seconds=900), 600)
        # Overlapping piece repeating a's last timestamps must not duplicate points.
        write_trajectory(self.root, 'dup', T0 + timedelta(seconds=590), 20)
        group = tj.group_trajectories(self._load())[0]
        points = tj.trip_points(list(reversed(group)))
        stamps = [p['timestamp'] for p in points]
        self.assertEqual(stamps, sorted(set(stamps)))
        self.assertEqual(stamps[0], T0)


class ClockTests(unittest.TestCase):
    def test_trip_id_uses_camera_clock(self):
        points = [{'timestamp': datetime(2026, 1, 1, 13, 0, 5)}]
        with mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': '10800'}):
            self.assertEqual(tj.trip_id(points), '20260101100005')

    def test_camera_offset_env_override(self):
        with mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': '-3600'}):
            self.assertEqual(tj.camera_offset_s(T0), -3600.0)

    def test_camera_offset_defaults_to_minus_local_zone(self):
        env = {k: v for k, v in os.environ.items() if k != 'DDPAI_CAMERA_UTC_OFFSET_S'}
        previous_tz = os.environ.get('TZ')
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.dict(os.environ, {'TZ': 'America/Sao_Paulo'}):
            time.tzset()
            try:
                self.assertEqual(tj.camera_offset_s(datetime(2026, 1, 1, 13, 0, 0)), 10800.0)
            finally:
                os.environ.pop('TZ', None)
                if previous_tz is not None:
                    os.environ['TZ'] = previous_tz
                time.tzset()

    def test_camera_offset_is_never_negative_zero_on_a_utc_host(self):
        env = {k: v for k, v in os.environ.items() if k != 'DDPAI_CAMERA_UTC_OFFSET_S'}
        previous_tz = os.environ.get('TZ')
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.dict(os.environ, {'TZ': 'UTC'}):
            time.tzset()
            try:
                offset = tj.camera_offset_s(datetime(2026, 1, 1, 13, 0, 0))
            finally:
                os.environ.pop('TZ', None)
                if previous_tz is not None:
                    os.environ['TZ'] = previous_tz
                time.tzset()
        self.assertEqual(offset, 0.0)
        self.assertEqual(math.copysign(1.0, offset), 1.0)

    def test_invalid_camera_offset_env_is_a_clear_error(self):
        for bad in ('abc', '3h', 'nan', 'inf'):
            with self.subTest(value=bad), mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': bad}):
                with self.assertRaises(tj.CameraOffsetError) as caught:
                    tj.camera_offset_s(T0)
                message = str(caught.exception)
                self.assertIn('DDPAI_CAMERA_UTC_OFFSET_S', message)
                self.assertIn(bad, message)
                self.assertIn('segundos', message)

    def test_negative_zero_env_is_normalised(self):
        with mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': '-0'}):
            self.assertEqual(math.copysign(1.0, tj.camera_offset_s(T0)), 1.0)


class SelectVideosTests(unittest.TestCase):
    def test_select_videos_overlap(self):
        with tempfile.TemporaryDirectory() as front, tempfile.TemporaryDirectory() as rear:
            for name in ('20260101095930_0060.mp4', '20260101100000_0060.mp4',
                         '20260101101100_0060.mp4', 'junk.mp4', 'notes.txt'):
                Path(front, name).write_bytes(b'')
            Path(rear, '20260101100000_0060_A.mp4').write_bytes(b'')
            found = tj.select_videos(front, datetime(2026, 1, 1, 10, 0, 0), datetime(2026, 1, 1, 10, 10, 0))
            self.assertEqual([os.path.basename(p) for p in found],
                             ['20260101095930_0060.mp4', '20260101100000_0060.mp4'])
            rear_found = tj.select_videos(rear, datetime(2026, 1, 1, 10, 0, 0), datetime(2026, 1, 1, 10, 10, 0))
            self.assertEqual([os.path.basename(p) for p in rear_found], ['20260101100000_0060_A.mp4'])

    def test_video_ending_exactly_at_window_start_is_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '20260101095900_0060.mp4').write_bytes(b'')
            self.assertEqual(tj.select_videos(folder, datetime(2026, 1, 1, 10, 0, 0),
                                              datetime(2026, 1, 1, 10, 5, 0)), [])


if __name__ == '__main__':
    unittest.main()
