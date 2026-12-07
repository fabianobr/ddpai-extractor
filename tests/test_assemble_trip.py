"""assemble_trip(): the per-trip body of build_database.main(), reusable by other GPS sources.

Synthetic data only; ffmpeg/ffprobe are mocked.
"""
import io
import json
import os
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from src.extraction import build_database as bd

TRIP_ID = '20260101100000'


def nmea_for_trip(seconds=60):
    """RMC+GGA sentences moving ~15 m/s along the equator, altitude 25 m."""
    lines = []
    for i in range(seconds):
        stamp = '1000%02d' % i if i < 60 else '1001%02d' % (i - 60)
        lon = '000%07.4f' % (i * 0.0081)
        lines.append('$GPRMC,%s.00,A,0000.0000,N,%s,E,29.2,90.0,010126,,,A*00' % (stamp, lon))
        lines.append('$GPGGA,%s.00,0000.0000,N,%s,E,1,08,0.9,25.0,M,0.0,M,,*00' % (stamp, lon))
    return '\n'.join(lines) + '\n'


def write_tar(path, member_name, content):
    with tarfile.open(str(path), 'w:') as archive:
        data = content.encode()
        info = tarfile.TarInfo(member_name)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))


def make_points(count=60, altitude=25.0, segment=True):
    start = datetime(2026, 1, 1, 10, 0, 0)
    points = []
    for i in range(count):
        point = {'lat': 0.0, 'lon': i * 0.000135, 'speed_kmh': 54.0, 'altitude': altitude,
                 'heading': 90.0, 'timestamp': start + timedelta(seconds=i)}
        if segment:
            point['camera_segment'] = TRIP_ID
        points.append(point)
    return points


def fake_merge(video_list, output_path, camera_type='Rear', debug_log=None, use_stream_copy=True):
    Path(output_path).write_bytes(b'x')
    return True, ['merged ' + camera_type]


class TestMainOutputUnchanged(unittest.TestCase):
    def test_main_output_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tar_dir, rear_dir, front_dir = root / 'tar', root / 'rear', root / 'front'
            for directory in (tar_dir, rear_dir, front_dir):
                directory.mkdir()
            write_tar(tar_dir / (TRIP_ID + '_0060.git'), TRIP_ID + '_0060_A.gpx', nmea_for_trip())
            (front_dir / (TRIP_ID + '_0060.mp4')).write_bytes(b'')
            (rear_dir / (TRIP_ID + '_0060_A.mp4')).write_bytes(b'')
            output_json = root / 'data' / 'trips.json'
            patches = dict(WORKING_DIR=str(tar_dir), VIDEO_DIR_REAR=str(rear_dir),
                           VIDEO_DIR_FRONT=str(front_dir), OUTPUT_DIR=str(root),
                           MERGED_VIDEO_DIR=str(root / 'merged_videos'), OUTPUT_JSON=str(output_json))
            (root / 'merged_videos').mkdir()
            with mock.patch.multiple(bd, **patches), \
                    mock.patch.object(bd, 'merge_videos', side_effect=fake_merge), \
                    mock.patch.object(bd, 'extract_video_duration', return_value=60.0), \
                    mock.patch('sys.stdout', new_callable=io.StringIO):
                result = bd.main()
            self.assertEqual(result, 0)
            trips = json.loads(output_json.read_text())['trips']
            report = (root / 'data' / 'merge_report.txt').read_text()
        self.assertEqual(len(trips), 1)
        trip = trips[0]
        self.assertEqual(trip['id'], TRIP_ID)
        self.assertEqual(trip['video_status'], 'ok')
        self.assertEqual(trip['video_rear'], 'merged_videos/%s_rear.mp4' % TRIP_ID)
        self.assertEqual(trip['gps_points_count'], 60)
        self.assertIn(trip['video_sync']['status'], ('ok', 'partial'))
        self.assertIn('TRIP: ' + TRIP_ID, report)


class TestAssembleTrip(unittest.TestCase):
    def assemble(self, points, rear=(), front=(), calibration=None):
        with tempfile.TemporaryDirectory() as folder:
            merge_info = []
            rear_paths = [os.path.join(folder, name) for name in rear]
            front_paths = [os.path.join(folder, name) for name in front]
            with mock.patch.object(bd, 'merge_videos', side_effect=fake_merge), \
                    mock.patch.object(bd, 'extract_video_duration', return_value=60.0), \
                    mock.patch('sys.stdout', new_callable=io.StringIO):
                trip = bd.assemble_trip(TRIP_ID, points, rear_paths, front_paths, folder,
                                        merge_info, calibration=calibration)
            self.assertTrue(trip is None or isinstance(trip, dict))
            return trip, merge_info

    def test_assemble_trip_without_videos(self):
        trip, merge_info = self.assemble(make_points())
        self.assertEqual(trip['video_status'], 'no_videos')
        self.assertIsNone(trip['video_rear'])
        self.assertIsNone(trip['video_front'])
        self.assertEqual(merge_info, [])

    def test_assemble_trip_only_front(self):
        trip, merge_info = self.assemble(make_points(), front=[TRIP_ID + '_0060.mp4'])
        self.assertEqual(trip['video_status'], 'no_rear')
        self.assertEqual(merge_info, [])

    def test_assemble_trip_merges_pairs_and_marks_report(self):
        trip, merge_info = self.assemble(make_points(), rear=[TRIP_ID + '_0060_A.mp4'],
                                         front=[TRIP_ID + '_0060.mp4'])
        self.assertEqual(trip['video_status'], 'ok')
        self.assertEqual(trip['video_rear'], 'merged_videos/%s_rear.mp4' % TRIP_ID)
        self.assertEqual(trip['video_front'], 'merged_videos/%s_front.mp4' % TRIP_ID)
        self.assertEqual(trip['video_duration_s'], 60.0)
        self.assertEqual(merge_info[0], bd.report_trip_marker(TRIP_ID))
        self.assertEqual(merge_info[1:], ['merged Rear', 'merged Front'])

    def test_assemble_trip_truncates_to_min_pairs(self):
        trip, _ = self.assemble(make_points(), rear=['20260101100000_a.mp4', '20260101100100_a.mp4'],
                                front=['20260101100000_b.mp4'])
        self.assertEqual(trip['video_status'], 'ok_with_extras')

    def test_assemble_trip_uses_calibration(self):
        calibration = {'offset_s': 0.0, 'offset_spread_s': 0.0, 'offset_typical_spread_s': 0.0,
                       'offset_outlier_segments': 0, 'offset_samples': 3, 'confidence': 'medium'}
        trip, _ = self.assemble(make_points(segment=False), rear=[TRIP_ID + '_0060_A.mp4'],
                                front=[TRIP_ID + '_0060.mp4'], calibration=calibration)
        self.assertEqual(trip['video_sync']['confidence'], 'medium')

    CALIBRATION = {'offset_s': 0.0, 'offset_spread_s': 0.0, 'offset_typical_spread_s': 0.0,
                   'offset_outlier_segments': 0, 'offset_samples': 3, 'confidence': 'medium'}

    def test_calibrated_trip_merges_the_only_camera_with_files(self):
        trip, merge_info = self.assemble(make_points(segment=False), front=[TRIP_ID + '_0060.mp4'],
                                         calibration=self.CALIBRATION)
        self.assertEqual(trip['video_status'], 'no_rear')
        self.assertIsNone(trip['video_rear'])
        self.assertEqual(trip['video_front'], 'merged_videos/%s_front.mp4' % TRIP_ID)
        self.assertEqual(merge_info, [bd.report_trip_marker(TRIP_ID), 'merged Front'])
        self.assertEqual(trip['video_sync']['status'], 'ok')

    def test_calibrated_front_only_trip_reports_its_video_duration(self):
        trip, _ = self.assemble(make_points(segment=False), front=[TRIP_ID + '_0060.mp4'],
                                calibration=self.CALIBRATION)
        self.assertEqual(trip['video_duration_s'], 60.0)
        self.assertNotEqual(trip['video_duration_status'], 'no_video')

    def test_calibrated_single_camera_log_does_not_say_cannot_merge(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(bd, 'merge_videos', side_effect=fake_merge), \
                mock.patch.object(bd, 'extract_video_duration', return_value=60.0), \
                mock.patch('sys.stdout', new_callable=io.StringIO) as stdout:
            bd.assemble_trip(TRIP_ID, make_points(segment=False), [],
                             [os.path.join(folder, TRIP_ID + '_0060.mp4')], folder, [],
                             calibration=self.CALIBRATION)
        self.assertNotIn('Cannot merge', stdout.getvalue())

    def test_calibrated_trip_merges_only_rear(self):
        trip, merge_info = self.assemble(make_points(segment=False), rear=[TRIP_ID + '_0060_A.mp4'],
                                         calibration=self.CALIBRATION)
        self.assertEqual(trip['video_status'], 'no_front')
        self.assertEqual(trip['video_rear'], 'merged_videos/%s_rear.mp4' % TRIP_ID)
        self.assertIsNone(trip['video_front'])
        self.assertEqual(merge_info, [bd.report_trip_marker(TRIP_ID), 'merged Rear'])

    def test_calibrated_trip_single_camera_merge_failure(self):
        with mock.patch.object(bd, 'merge_videos', return_value=(False, ['boom'])), \
                mock.patch.object(bd, 'extract_video_duration', return_value=60.0), \
                mock.patch('sys.stdout', new_callable=io.StringIO):
            trip = bd.assemble_trip(TRIP_ID, make_points(segment=False), [], ['/x/%s_0060.mp4' % TRIP_ID],
                                    tempfile.gettempdir(), [], calibration=self.CALIBRATION)
        self.assertEqual(trip['video_status'], 'merge_failed_front')
        self.assertIsNone(trip['video_front'])

    def test_calibrated_trip_does_not_truncate_to_min(self):
        merged = {}

        def recording_merge(video_list, output_path, camera_type='Rear', debug_log=None, use_stream_copy=True):
            merged[camera_type] = list(video_list)
            return fake_merge(video_list, output_path, camera_type)

        with mock.patch.object(bd, 'merge_videos', side_effect=recording_merge), \
                mock.patch.object(bd, 'extract_video_duration', return_value=60.0), \
                mock.patch('sys.stdout', new_callable=io.StringIO):
            trip = bd.assemble_trip(TRIP_ID, make_points(segment=False),
                                    ['/x/20260101100000_a.mp4', '/x/20260101100100_a.mp4'],
                                    ['/x/20260101100100_b.mp4'], tempfile.gettempdir(), [],
                                    calibration=self.CALIBRATION)
        self.assertEqual(len(merged['Rear']), 2)
        self.assertEqual(len(merged['Front']), 1)
        self.assertEqual(trip['video_status'], 'ok')

    def test_nmea_trip_still_ignores_single_camera_and_truncates(self):
        trip, merge_info = self.assemble(make_points(), front=[TRIP_ID + '_0060.mp4'])
        self.assertIsNone(trip['video_front'])
        self.assertEqual(merge_info, [])

    def test_assemble_trip_rejects_gps_without_altitude(self):
        trip, merge_info = self.assemble(make_points(altitude=0))
        self.assertIsNone(trip)
        self.assertEqual(merge_info, [])


if __name__ == '__main__':
    unittest.main()
