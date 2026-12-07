"""Video-first trajectory import: footage outside trips becomes stop / video-without-GPS entries.

Synthetic data only; ffmpeg/ffprobe are mocked.
"""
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
from src.extraction import trajectory as tj
from src.processing import trip_import
from tests.trajectory_fixtures import write_trajectory

OFFSET = '10800'                         # camera clock = UTC-3
UTC = datetime(2026, 1, 1, 13, 0, 0)     # camera 10:00:00
TRIP_ID = '20260101100000'
ORPHAN_ID = '20260101101020'
STOP_ID = '20260101101200'


def fake_merge(video_list, output_path, camera_type='Rear', debug_log=None, use_stream_copy=True):
    Path(output_path).write_bytes(b'x')
    return True, ['merged ' + camera_type]


class Card:
    """A trip (camera 10:00-10:09:59), footage with no GPS (10:10:20, 40 s), a stop with footage
    (10:12-10:13:59), a stop without footage (10:40) and a far video of another day."""

    def __init__(self, root):
        root = Path(root)
        self.traj, self.rear, self.front = root / 'traj', root / 'rear', root / 'front'
        for folder in (self.traj, self.rear, self.front):
            folder.mkdir(parents=True)
        write_trajectory(self.traj, 'move', UTC, 600)
        write_trajectory(self.traj, 'stop', UTC + timedelta(minutes=12), 120, step_deg=0.0, speed=0.0)
        write_trajectory(self.traj, 'quiet', UTC + timedelta(minutes=40), 60, step_deg=0.0, speed=0.0)
        for name in ('20260101100000_0600', '20260101101020_0040', '20260101101200_0060',
                     '20260101101300_0060', '20260103100000_0060'):
            self.video(name)

    def video(self, name):
        (self.front / (name + '.mp4')).write_bytes(b'')
        (self.rear / (name + '_A.mp4')).write_bytes(b'')


class StopsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.card = Card(self._tmp.name)
        env = mock.patch.dict(os.environ, {'DDPAI_CAMERA_UTC_OFFSET_S': OFFSET})
        env.start()
        self.addCleanup(env.stop)

    def entries(self):
        return tj.plan_entries(tj.load_trajectories(str(self.card.traj)), str(self.card.rear), str(self.card.front))


class TestPlanEntries(StopsCase):
    def test_kinds_ids_and_order(self):
        self.assertEqual([(e.kind, e.id) for e in self.entries()],
                         [('trip', TRIP_ID), ('video', ORPHAN_ID), ('stop', STOP_ID)])

    def test_each_video_goes_to_one_entry(self):
        by_id = {e.id: e for e in self.entries()}
        names = lambda paths: [os.path.basename(p) for p in paths]
        self.assertEqual(names(by_id[TRIP_ID].front), ['20260101100000_0600.mp4'])
        self.assertEqual(names(by_id[ORPHAN_ID].front), ['20260101101020_0040.mp4'])
        self.assertEqual(names(by_id[STOP_ID].front), ['20260101101200_0060.mp4', '20260101101300_0060.mp4'])
        self.assertEqual(names(by_id[STOP_ID].rear), ['20260101101200_0060_A.mp4', '20260101101300_0060_A.mp4'])

    def test_video_entry_sits_still_at_the_nearest_trajectory_point(self):
        orphan = {e.id: e for e in self.entries()}[ORPHAN_ID]
        trip_last = tj.read_trajectory(str(self.card.traj / 'move'))[-1]
        self.assertEqual(len(orphan.points), 41)  # 1 Hz from 10:10:20 to 10:11:00
        self.assertEqual(orphan.points[0]['timestamp'], UTC + timedelta(minutes=10, seconds=20))
        self.assertEqual({(p['lat'], p['lon']) for p in orphan.points}, {(trip_last['lat'], trip_last['lon'])})
        self.assertEqual({p['speed_kmh'] for p in orphan.points}, {0.0})

    def test_stop_points_cover_every_second_of_its_videos(self):
        # The camera records before the GPS has a fix: those seconds must still be reachable.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for sub in ('traj', 'rear', 'front'):
                (root / sub).mkdir()
            write_trajectory(root / 'traj', 's', UTC + timedelta(seconds=30), 20, step_deg=0.0, speed=0.0, alt=7.0)
            (root / 'front' / '20260101100000_0060.mp4').write_bytes(b'')
            entries = tj.plan_entries(tj.load_trajectories(str(root / 'traj')), str(root / 'rear'), str(root / 'front'))
        stop = entries[0]
        self.assertEqual(stop.kind, 'stop')
        self.assertEqual(stop.id, '20260101100030')  # the id still comes from the first real point
        stamps = [p['timestamp'] for p in stop.points]
        self.assertEqual(stamps[0], UTC)
        self.assertEqual(stamps[-1], UTC + timedelta(seconds=60))
        self.assertEqual(stamps, sorted(set(stamps)))
        self.assertEqual(len(stop.points), 61)
        estimated = [p for p in stop.points if p.get('estimated')]
        self.assertEqual(len(estimated), 41)  # 0..29 s before the fix and 50..60 s after it
        self.assertEqual({(p['lat'], p['lon'], p['altitude'], p['speed_kmh']) for p in estimated}, {(0.0, 0.0, 7.0, 0.0)})

    def test_video_entry_offset_is_taken_at_its_utc_time(self):
        # camera_offset_s expects UTC: evaluated at the camera time it would pick the other side
        # of a time-zone change (here: 7200 s before 12:00 UTC, 10800 s after).
        offset = lambda t: 7200.0 if t < datetime(2026, 1, 1, 12, 0) else 10800.0
        with mock.patch.object(tj, 'camera_offset_s', side_effect=offset):
            orphan = {e.id: e for e in self.entries()}[ORPHAN_ID]
        self.assertEqual(orphan.points[0]['timestamp'], UTC + timedelta(minutes=10, seconds=20))

    def test_far_videos_and_stops_without_footage_are_left_out(self):
        ids = [e.id for e in self.entries()]
        self.assertNotIn('20260103100000', ids)
        self.assertNotIn('20260101104000', ids)

    def test_parked_piece_inside_a_trip_window_is_not_a_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for sub in ('traj', 'rear', 'front'):
                (root / sub).mkdir()
            write_trajectory(root / 'traj', 'a', UTC, 300)
            write_trajectory(root / 'traj', 'p', UTC + timedelta(minutes=5, seconds=30), 60, step_deg=0.0, speed=0.0)
            write_trajectory(root / 'traj', 'b', UTC + timedelta(minutes=7), 300)
            (root / 'front' / '20260101100500_0060.mp4').write_bytes(b'')
            entries = tj.plan_entries(tj.load_trajectories(str(root / 'traj')), str(root / 'rear'), str(root / 'front'))
        self.assertEqual([e.kind for e in entries], ['trip'])
        self.assertEqual([os.path.basename(p) for p in entries[0].front], ['20260101100500_0060.mp4'])


class TestBuildStops(StopsCase):
    def build(self, ids=None):
        out = Path(self._tmp.name) / 'out'
        out.mkdir(exist_ok=True)
        merged = []

        def recording_merge(video_list, output_path, camera_type='Rear', debug_log=None, use_stream_copy=True):
            merged.extend(os.path.basename(v) for v in video_list)
            return fake_merge(video_list, output_path, camera_type)

        with mock.patch.object(bd, 'merge_videos', side_effect=recording_merge), \
                mock.patch.object(bd, 'extract_video_duration', return_value=60.0), \
                mock.patch('sys.stdout', new_callable=io.StringIO):
            rc = bt.build(str(self.card.traj), None, str(self.card.rear), str(self.card.front), str(out), ids=ids)
        self.assertEqual(rc, 0)
        return json.loads((out / 'data/trips.json').read_text())['trips'], merged

    def test_stop_and_video_entries_are_built_with_their_footage(self):
        trips, merged = self.build()
        by_id = {t['id']: t for t in trips}
        self.assertEqual([t['id'] for t in trips], [TRIP_ID, ORPHAN_ID, STOP_ID])
        self.assertEqual([by_id[i]['kind'] for i in (TRIP_ID, ORPHAN_ID, STOP_ID)], ['trip', 'video', 'stop'])
        stop = by_id[STOP_ID]
        self.assertEqual(stop['video_status'], 'ok')
        self.assertEqual(stop['video_front'], 'merged_videos/%s_front.mp4' % STOP_ID)
        self.assertEqual(stop['video_sync']['clock_check'], 'none')
        self.assertEqual(stop['video_sync']['clock_source'], 'trajectory')
        self.assertEqual(by_id[ORPHAN_ID]['position_source'], 'estimated')
        self.assertEqual(by_id[ORPHAN_ID]['video_status'], 'ok')
        self.assertEqual(stop['position_source'], 'partly_estimated')
        self.assertGreater(stop['estimated_points'], 0)
        self.assertEqual(sorted(merged).count('20260101100000_0600.mp4'), 1)  # never merged twice

    def test_measured_clock_does_not_give_a_trip_videos_of_other_entries(self):
        def measured(points, nmea_points, default_offset_s):
            return {'offset_s': default_offset_s - 30, 'offset_spread_s': 0.0, 'offset_typical_spread_s': 0.0,
                    'offset_outlier_segments': 0, 'offset_samples': 1, 'confidence': 'high',
                    'clock_check': 'nmea', 'clock_check_delta_s': -30.0}
        with mock.patch.object(bt, 'check_clock', side_effect=measured):
            trips, merged = self.build()
        self.assertEqual(merged.count('20260101101020_0040.mp4'), 1)  # trip window now reaches it

    def test_ids_limit_what_is_assembled(self):
        trips, merged = self.build(ids=[STOP_ID])
        self.assertEqual([t['id'] for t in trips], [STOP_ID])
        self.assertEqual(sorted(merged), ['20260101101200_0060.mp4', '20260101101200_0060_A.mp4',
                                          '20260101101300_0060.mp4', '20260101101300_0060_A.mp4'])

    def test_main_accepts_ids_option(self):
        out = Path(self._tmp.name) / 'out2'
        out.mkdir()
        with mock.patch.object(bt, 'build', return_value=0) as build:
            rc = bt.main([str(self.card.traj), '-', str(self.card.rear), str(self.card.front), str(out),
                          '--ids', STOP_ID + ',' + ORPHAN_ID])
        self.assertEqual(rc, 0)
        self.assertEqual(build.call_args[1]['ids'], [STOP_ID, ORPHAN_ID])


class TestImportStops(StopsCase):
    def test_listing_shows_stops_and_video_entries_and_passes_ids(self):
        disk = Path(self._tmp.name) / 'disk'
        (disk / 'DCIM/200video').mkdir(parents=True)
        os.rename(str(self.card.traj), str(disk / 'DCIM/205trajectory'))
        os.rename(str(self.card.rear), str(disk / 'DCIM/200video/rear'))
        os.rename(str(self.card.front), str(disk / 'DCIM/200video/front'))
        argv = ['trip_import', '--disco', str(disk), '--data', '2026-01-01', '--todas']
        out = io.StringIO()
        with mock.patch('sys.argv', argv), mock.patch.object(trip_import, 'import_trips', return_value=0) as imp, \
                mock.patch.object(trip_import.traj, 'camera_offset_s', side_effect=lambda t: 10800.0), \
                mock.patch('sys.stdout', out):
            rc = trip_import.main()
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn('parada', text)
        self.assertIn('vídeo sem GPS', text)
        args, kwargs = imp.call_args
        self.assertEqual(sorted(os.path.basename(p) for p in args[0]), ['move', 'quiet', 'stop'])
        self.assertEqual(kwargs['ids'], [TRIP_ID, ORPHAN_ID, STOP_ID])

    def test_import_passes_ids_to_the_builder(self):
        root = Path(self._tmp.name) / 'repo'
        (root / 'data').mkdir(parents=True)
        calls = []

        def runner(cmd, cwd=None, env=None):
            calls.append(cmd)
            out = Path(cmd[7])
            (out / 'data/trips.json').write_text(json.dumps({'generated_at': 'x', 'trips': [{'id': STOP_ID}]}))
            return 0

        rc = trip_import.import_trips([str(self.card.traj / 'stop')], '/rear', '/front', root=root, runner=runner,
                                      notify=lambda m: None, source='trajeto', ids=[STOP_ID, ORPHAN_ID])
        self.assertEqual(rc, 0)
        self.assertEqual(calls[0][8:], ['--ids', STOP_ID + ',' + ORPHAN_ID])

    def test_entry_whose_id_belongs_to_another_kind_in_the_index_is_not_built(self):
        # Building it would overwrite that entry's merged videos (same file names).
        disk = Path(self._tmp.name) / 'disk'
        (disk / 'DCIM/200video').mkdir(parents=True)
        os.rename(str(self.card.traj), str(disk / 'DCIM/205trajectory'))
        os.rename(str(self.card.rear), str(disk / 'DCIM/200video/rear'))
        os.rename(str(self.card.front), str(disk / 'DCIM/200video/front'))
        repo = Path(self._tmp.name) / 'repo'
        (repo / 'data').mkdir(parents=True)
        (repo / 'data/trips.json').write_text(json.dumps({'trips': [{'id': ORPHAN_ID, 'video_rear': 'x'}]}))
        argv = ['trip_import', '--disco', str(disk), '--data', '2026-01-01', '--todas']
        out = io.StringIO()
        with mock.patch('sys.argv', argv), mock.patch.object(trip_import, 'ROOT', repo), \
                mock.patch.object(trip_import, 'import_trips', return_value=0) as imp, \
                mock.patch.object(trip_import.traj, 'camera_offset_s', side_effect=lambda t: 10800.0), \
                mock.patch('sys.stdout', out):
            self.assertEqual(trip_import.main(), 0)
        self.assertEqual(imp.call_args[1]['ids'], [TRIP_ID, STOP_ID])
        self.assertIn(ORPHAN_ID, out.getvalue())
        self.assertIn('AVISO', out.getvalue())

    def test_progress_message_counts_selected_entries(self):
        root = Path(self._tmp.name) / 'repo2'
        (root / 'data').mkdir(parents=True)
        messages = []

        def runner(cmd, cwd=None, env=None):
            (Path(cmd[7]) / 'data/trips.json').write_text(json.dumps({'generated_at': 'x', 'trips': [{'id': STOP_ID}]}))
            return 0

        trip_import.import_trips([str(self.card.traj / n) for n in ('move', 'stop', 'quiet')], '/rear', '/front',
                                 root=root, runner=runner, notify=messages.append, source='trajeto', ids=[STOP_ID])
        self.assertIn('1 entrada(s)', '\n'.join(messages))

    def test_stops_never_replace_or_get_replaced_as_duplicates(self):
        old = {'trips': [{'id': 'OLD', 'start_timestamp': '2026-01-01T13:00:00', 'duration_min': 30.0,
                          'video_rear': 'a', 'video_front': 'b'}]}
        new = {'trips': [{'id': 'S', 'kind': 'stop', 'start_timestamp': '2026-01-01T13:05:00', 'duration_min': 2.0,
                          'video_rear': 'c', 'video_front': 'd'}]}
        self.assertEqual(trip_import.resolve_overlaps(old, new), ([], []))
        self.assertEqual(trip_import.resolve_overlaps(new, dict(old, trips=[dict(old['trips'][0], id='T')])), ([], []))


    def test_reimported_footage_entry_with_another_id_replaces_the_old_one(self):
        # A 'video' entry's id is its first file, which changes once the camera overwrites it.
        old = {'trips': [{'id': 'V1', 'kind': 'video', 'start_timestamp': '2026-01-01T13:00:00', 'duration_min': 3.0,
                          'video_rear': 'a', 'video_front': 'b'}]}
        new = {'trips': [{'id': 'V2', 'kind': 'video', 'start_timestamp': '2026-01-01T13:01:00', 'duration_min': 2.0,
                          'video_rear': 'c', 'video_front': 'd'}]}
        superseded, rejected = trip_import.resolve_overlaps(old, new)
        self.assertEqual([t['id'] for t in superseded], ['V1'])
        self.assertEqual(rejected, [])

if __name__ == '__main__':
    unittest.main()
