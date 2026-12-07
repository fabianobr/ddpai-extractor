"""Importing a day must merge into the existing index, not replace it."""
import io
import json
import os
import re
import tarfile
import tempfile
import unittest
from datetime import date, timedelta, timezone
from pathlib import Path

from src.processing import trip_import
from src.processing.trip_import import (
    IndexUnreadable, import_trips, load_index, merge_index, merge_reports)


def trip(trip_id, **extra):
    data = {'id': trip_id, 'label': trip_id, 'points': [[0, 0, 0, 0, 0, 0]], 'video_rear': 'merged_videos/%s_rear.mp4' % trip_id}
    data.update(extra)
    return data


def sections(trip_id, with_marker, count=2):
    lines = []
    if with_marker:
        lines.append('TRIP: ' + trip_id)
    for camera in ('Rear', 'Front'):
        lines += ['', '=' * 80, '{} CAMERA - Merging {} videos:'.format(camera.upper(), count), '=' * 80]
        for n in range(count):
            lines += ['  {}. {}_{:02d}_{}.mp4'.format(n + 1, trip_id, n, camera[0]), '     Size: 1.0 MB | Duration: ? s']
        lines += ['', 'Total Videos: {} files'.format(count), 'Total Size: 2.0 MB']
    return lines


def report(*trip_ids, with_marker=True):
    lines = ['VIDEO MERGE DEBUG REPORT', '=' * 80, 'Generated: now', '=' * 80]
    for trip_id in trip_ids:
        lines += sections(trip_id, with_marker)
    return '\n'.join(lines)


def refresh_view(text):
    """What tools/refresh_video_sync.py sees: (camera, source names) per section, in order."""
    found = re.findall(r'(REAR|FRONT) CAMERA - Merging (\d+) videos:(.*?)Total Videos:', text, re.S)
    return [(kind, re.findall(r'^\s*\d+\. ([^\n]+\.mp4)$', body, re.M)) for kind, _, body in found]


class TestMergeIndex(unittest.TestCase):
    def test_keeps_old_trips_adds_new_in_chronological_order(self):
        old = {'generated_at': 'old', 'sync_refreshed_at': 'T', 'extra': 1, 'trips': [trip('20261121090410'), trip('20261121201845')]}
        new = {'generated_at': 'new', 'trips': [trip('20261121141815')]}
        merged = merge_index(old, new)
        self.assertEqual([t['id'] for t in merged['trips']], ['20261121090410', '20261121141815', '20261121201845'])
        self.assertEqual(merged['sync_refreshed_at'], 'T')
        self.assertEqual(merged['extra'], 1)
        self.assertEqual(merged['generated_at'], 'new')

    def test_reimported_trip_replaces_without_duplicate(self):
        old = {'trips': [trip('20261121090410', label='old'), trip('20261122090000')]}
        new = {'trips': [trip('20261121090410', label='new')]}
        merged = merge_index(old, new)
        self.assertEqual([(t['id'], t['label']) for t in merged['trips']], [('20261121090410', 'new'), ('20261122090000', '20261122090000')])

    def test_no_old_index_returns_new(self):
        new = {'generated_at': 'n', 'trips': [trip('b'), trip('a')]}
        self.assertEqual([t['id'] for t in merge_index(None, new)['trips']], ['a', 'b'])


class TestLoadIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'trips.json'

    def test_missing_is_none(self):
        self.assertIsNone(load_index(self.path))

    def test_valid(self):
        self.path.write_text(json.dumps({'trips': []}))
        self.assertEqual(load_index(self.path), {'trips': []})

    def test_corrupt_or_wrong_shape_raises(self):
        for content in ('{"trips": [', '[]', '{"trips": 3}', ''):
            self.path.write_text(content)
            with self.assertRaises(IndexUnreadable, msg=content):
                load_index(self.path)


class TestMergeReports(unittest.TestCase):
    def test_marked_old_and_new_are_ordered_like_the_index(self):
        merged = merge_reports(report('A', 'C'), ['A', 'C'], report('B'), ['B'], ['A', 'B', 'C'])
        kinds = refresh_view(merged)
        self.assertEqual([k for k, _ in kinds], ['REAR', 'FRONT'] * 3)
        self.assertEqual([names[0][0] for _, names in kinds], ['A', 'A', 'B', 'B', 'C', 'C'])

    def test_legacy_report_without_markers_is_mapped_by_index_order(self):
        merged = merge_reports(report('A', 'C', with_marker=False), ['A', 'C'], report('B'), ['B'], ['A', 'B', 'C'])
        self.assertEqual([names[0][0] for _, names in refresh_view(merged)], ['A', 'A', 'B', 'B', 'C', 'C'])
        self.assertEqual(merged.count('TRIP: '), 3)

    def test_replaced_trip_uses_new_sections_once(self):
        new = report('A').replace('A_00_R', 'A_NEW_R')
        merged = merge_reports(report('A', 'B'), ['A', 'B'], new, ['A'], ['A', 'B'])
        view = refresh_view(merged)
        self.assertEqual(len(view), 4)
        self.assertIn('A_NEW_R.mp4', view[0][1])

    def test_report_without_sections_merges_with_marked_old(self):
        # A trip without video writes a header-only report: no TRIP marker and no sections.
        merged = merge_reports(report('A', 'B'), ['A', 'B'], report(), ['C'], ['A', 'B', 'C'])
        self.assertIsNotNone(merged)
        self.assertTrue(merged.startswith(report()))
        self.assertLess(merged.index('TRIP: A'), merged.index('TRIP: B'))
        self.assertEqual(merged.count('TRIP: '), 2)
        self.assertEqual([names[0][0] for _, names in refresh_view(merged)], ['A', 'A', 'B', 'B'])

    def test_header_only_old_report_is_refused_when_old_trips_have_video(self):
        self.assertIsNone(merge_reports(report(), ['A'], report('B'), ['B'], ['A', 'B'], old_video_ids=['A']))

    def test_header_only_old_report_merges_when_old_trips_have_no_video(self):
        merged = merge_reports(report(), ['A'], report('B'), ['B'], ['A', 'B'], old_video_ids=[])
        self.assertEqual([names[0][0] for _, names in refresh_view(merged)], ['B', 'B'])

    def test_unmappable_legacy_report_returns_none(self):
        # 3 sections for 2 trips and no markers: cannot tell which belongs to whom.
        text = report('A', with_marker=False) + '\n' + '\n'.join(sections('B', False)[:6])
        self.assertIsNone(merge_reports(text, ['A', 'B'], report('C'), ['C'], ['A', 'B', 'C']))


class FakeBuild:
    """Stands in for build.sh: writes a fresh index/report holding only the requested trips."""

    def __init__(self, trip_ids, rc=0):
        self.trip_ids, self.rc, self.calls = trip_ids, rc, []

    def __call__(self, cmd, cwd=None, env=None):
        self.calls.append(cmd)
        out = Path(cmd[4])
        (out / 'data').mkdir(parents=True, exist_ok=True)
        if self.rc == 0:
            (out / 'data/trips.json').write_text(json.dumps({'generated_at': 'new', 'trips': [trip(i) for i in self.trip_ids]}))
            (out / 'data/merge_report.txt').write_text(report(*self.trip_ids))
            for i in self.trip_ids:  # videos are written through the merged_videos link
                (out / 'merged_videos' / (i + '_rear.mp4')).write_bytes(b'v')
        return self.rc


class TimedBuild(FakeBuild):
    """Like FakeBuild, but every trip carries a start_timestamp and duration (UTC, minutes)."""

    def __init__(self, timed, rc=0):
        super().__init__([entry[0] for entry in timed], rc)
        self.timed = timed

    def __call__(self, cmd, cwd=None, env=None):
        self.calls.append(cmd)
        out = Path(cmd[4])
        (out / 'data').mkdir(parents=True, exist_ok=True)
        # An optional 4th item holds extra trip fields (e.g. video_rear=None for a trip without video).
        trips = [trip(entry[0], start_timestamp=entry[1], duration_min=entry[2], **(entry[3] if len(entry) > 3 else {}))
                 for entry in self.timed]
        with_video = [t['id'] for t in trips if t.get('video_rear')]
        (out / 'data/trips.json').write_text(json.dumps({'generated_at': 'new', 'trips': trips}))
        (out / 'data/merge_report.txt').write_text(report(*with_video))
        for i in with_video:
            (out / 'merged_videos' / (i + '_rear.mp4')).write_bytes(b'v')
        return 0


class TestImportOverlap(unittest.TestCase):
    """A day imported from NMEA and again from trajectories gets different ids for the same drive."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'data').mkdir()
        self.tar = self.root / 'src' / '20261121090410_0060.git'
        self.tar.parent.mkdir()
        self.tar.write_bytes(b'x')
        self.messages = []

    def run_import(self, timed):
        runner = TimedBuild(timed)
        result = import_trips([str(self.tar)], '/rear', '/front', root=self.root, runner=runner,
                              notify=self.messages.append)
        self.assertEqual(result, 0)

    def index(self):
        return json.loads((self.root / 'data/trips.json').read_text())['trips']

    def test_overlapping_old_trip_with_other_id_is_replaced_and_reported(self):
        self.run_import([('OLD', '2026-11-21T12:00:00', 30.0), ('KEEP', '2026-11-21T20:00:00', 10.0)])
        self.messages.clear()
        self.run_import([('NEW', '2026-11-21T12:05:00', 28.0)])
        self.assertEqual([t['id'] for t in self.index()], ['KEEP', 'NEW'])
        text = '\n'.join(self.messages)
        self.assertIn('AVISO', text)
        self.assertIn('OLD', text)
        self.assertIn('merged_videos/OLD_rear.mp4', text)
        self.assertNotIn('KEEP', text)
        self.assertTrue((self.root / 'merged_videos' / 'OLD_rear.mp4').exists())  # videos are never deleted
        view = refresh_view((self.root / 'data/merge_report.txt').read_text())
        self.assertEqual(sorted(names[0][:4] for _, names in view), ['KEEP', 'KEEP', 'NEW_', 'NEW_'])

    def test_adjacent_and_distant_trips_are_kept(self):
        self.run_import([('A', '2026-11-21T12:00:00', 30.0), ('B', '2026-11-21T15:00:00', 10.0)])
        self.messages.clear()
        self.run_import([('N', '2026-11-21T12:30:00', 20.0)])   # starts exactly when A ends
        self.assertEqual([t['id'] for t in self.index()], ['A', 'B', 'N'])
        self.assertFalse([m for m in self.messages if 'substitu' in m.lower()], self.messages)

    def test_old_trip_without_start_timestamp_is_never_removed(self):
        self.run_import([('OLD', '2026-11-21T12:00:00', 30.0)])
        path = self.root / 'data/trips.json'
        data = json.loads(path.read_text())
        del data['trips'][0]['start_timestamp']
        path.write_text(json.dumps(data))
        self.run_import([('NEW', '2026-11-21T12:05:00', 28.0)])
        self.assertEqual([t['id'] for t in self.index()], ['NEW', 'OLD'])

    def test_same_id_is_replaced_without_a_notice(self):
        self.run_import([('A', '2026-11-21T12:00:00', 30.0)])
        self.messages.clear()
        self.run_import([('A', '2026-11-21T12:00:00', 31.0)])
        self.assertEqual([(t['id'], t['duration_min']) for t in self.index()], [('A', 31.0)])
        self.assertFalse([m for m in self.messages if 'substitu' in m.lower()], self.messages)

    def test_old_trip_with_video_is_kept_over_a_new_copy_without_video(self):
        # Re-importing a day after the footage was overwritten must not drop the trip that has video.
        self.run_import([('OLD', '2026-11-21T12:00:00', 30.0)])
        self.messages.clear()
        self.run_import([('NEW', '2026-11-21T12:05:00', 28.0, {'video_rear': None})])
        self.assertEqual([t['id'] for t in self.index()], ['OLD'])
        text = '\n'.join(self.messages)
        self.assertIn('AVISO', text)
        self.assertIn('NEW', text)
        self.assertIn('OLD', text)
        view = refresh_view((self.root / 'data/merge_report.txt').read_text())
        self.assertEqual([names[0][:3] for _, names in view], ['OLD', 'OLD'])

    def test_old_trip_without_video_is_replaced_by_a_new_copy_with_video(self):
        self.run_import([('OLD', '2026-11-21T12:00:00', 30.0, {'video_rear': None})])
        self.run_import([('NEW', '2026-11-21T12:05:00', 28.0)])
        self.assertEqual([t['id'] for t in self.index()], ['NEW'])

    def test_header_only_old_report_with_video_trips_is_reported(self):
        self.run_import([('OLD', '2026-11-21T12:00:00', 30.0)])
        (self.root / 'data/merge_report.txt').write_text(report())
        self.messages.clear()
        self.run_import([('LATER', '2026-11-21T20:00:00', 10.0)])
        self.assertIn('relatório de junção anterior', '\n'.join(self.messages))

    def test_old_trip_stays_when_one_overlapping_new_copy_has_less_video(self):
        # A (rear only) overlaps B (no video) and C (both cameras): replacing A would drop
        # A's footage for B's period, so A stays, B is rejected and C comes in.
        self.run_import([('A', '2026-11-21T10:00:00', 60.0)])
        self.messages.clear()
        self.run_import([('B', '2026-11-21T10:00:00', 20.0, {'video_rear': None}),
                         ('C', '2026-11-21T10:30:00', 20.0, {'video_front': 'merged_videos/C_front.mp4'})])
        self.assertEqual([t['id'] for t in self.index()], ['A', 'C'])
        text = '\n'.join(self.messages)
        self.assertIn('B', text)
        self.assertNotIn('substituída', text)

    def test_same_id_reimport_without_video_keeps_the_entry_with_video(self):
        self.run_import([('A', '2026-11-21T10:00:00', 30.0)])
        self.messages.clear()
        self.run_import([('A', '2026-11-21T10:00:00', 30.0, {'video_rear': None})])
        self.assertEqual([t['video_rear'] for t in self.index()], ['merged_videos/A_rear.mp4'])
        self.assertIn('AVISO', '\n'.join(self.messages))
        view = refresh_view((self.root / 'data/merge_report.txt').read_text())
        self.assertEqual([names[0][:1] for _, names in view], ['A', 'A'])

    def test_same_id_reimport_with_fewer_cameras_reports_the_video_left_on_disk(self):
        self.run_import([('A', '2026-11-21T10:00:00', 30.0, {'video_front': 'merged_videos/A_front.mp4'})])
        self.messages.clear()
        self.run_import([('A', '2026-11-21T10:00:00', 30.0)])
        self.assertIsNone(self.index()[0].get('video_front'))
        self.assertIn('merged_videos/A_front.mp4', '\n'.join(self.messages))

    def test_rejected_trip_videos_are_reported_as_left_on_disk(self):
        self.run_import([('OLD', '2026-11-21T12:00:00', 30.0, {'video_front': 'merged_videos/OLD_front.mp4'})])
        self.messages.clear()
        self.run_import([('NEW', '2026-11-21T12:05:00', 28.0)])
        self.assertEqual([t['id'] for t in self.index()], ['OLD'])
        text = '\n'.join(self.messages)
        self.assertIn('merged_videos/NEW_rear.mp4', text)
        self.assertIn('disco', text)

    def test_timestamps_with_milliseconds_are_understood(self):
        self.run_import([('OLD', '2026-11-21T12:00:00.250000', 30.0)])
        self.run_import([('NEW', '2026-11-21T12:10:00.5', 5.0)])
        self.assertEqual([t['id'] for t in self.index()], ['NEW'])


class TestImportTrips(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'data').mkdir()
        self.tar = self.root / 'src' / '20261121090410_0060.git'
        self.tar.parent.mkdir()
        self.tar.write_bytes(b'x')

    def run_import(self, ids, rc=0, runner=None, **kwargs):
        runner = runner or FakeBuild(ids, rc)
        kwargs.setdefault('notify', lambda message: None)
        result = import_trips([str(self.tar)], '/rear', '/front', root=self.root, runner=runner, **kwargs)
        return result, runner

    def index_ids(self):
        return [t['id'] for t in json.loads((self.root / 'data/trips.json').read_text())['trips']]

    def test_day_a_then_day_b_keeps_both(self):
        self.assertEqual(self.run_import(['A1', 'A2'])[0], 0)
        self.assertEqual(self.run_import(['B1'])[0], 0)
        self.assertEqual(self.index_ids(), ['A1', 'A2', 'B1'])
        view = refresh_view((self.root / 'data/merge_report.txt').read_text())
        self.assertEqual([names[0][:2] for _, names in view], ['A1', 'A1', 'A2', 'A2', 'B1', 'B1'])

    def test_reimport_replaces_without_duplicates(self):
        self.run_import(['A1', 'B1'])
        self.run_import(['A1'])
        self.assertEqual(self.index_ids(), ['A1', 'B1'])
        self.assertEqual(len(refresh_view((self.root / 'data/merge_report.txt').read_text())), 4)

    def test_missing_index_works_and_real_output_dir_is_not_the_temp_one(self):
        result, runner = self.run_import(['A1'])
        self.assertEqual(result, 0)
        self.assertEqual(self.index_ids(), ['A1'])
        self.assertNotEqual(Path(runner.calls[0][4]), self.root)

    def test_sync_refreshed_at_survives(self):
        self.run_import(['A1'])
        path = self.root / 'data/trips.json'
        data = json.loads(path.read_text())
        data['sync_refreshed_at'] = 'T'
        path.write_text(json.dumps(data))
        self.run_import(['B1'])
        self.assertEqual(json.loads(path.read_text())['sync_refreshed_at'], 'T')

    def test_backup_of_previous_index_is_kept(self):
        self.run_import(['A1'])
        self.run_import(['B1'])
        backups = list((self.root / 'working_data/backups').glob('trips-*.json'))
        self.assertEqual(len(backups), 1)
        self.assertEqual([t['id'] for t in json.loads(backups[0].read_text())['trips']], ['A1'])

    def test_corrupt_index_is_not_overwritten_and_build_is_not_run(self):
        path = self.root / 'data/trips.json'
        path.write_text('{"trips": [')
        result, runner = self.run_import(['B1'])
        self.assertNotEqual(result, 0)
        self.assertEqual(runner.calls, [])
        self.assertEqual(path.read_text(), '{"trips": [')

    def test_corrupt_index_can_be_replaced_explicitly_after_preserving_a_copy(self):
        path = self.root / 'data/trips.json'
        path.write_text('{"trips": [')
        result, _ = self.run_import(['B1'], replace_unreadable_index=True)
        self.assertEqual(result, 0)
        self.assertEqual(self.index_ids(), ['B1'])
        saved = list((self.root / 'working_data/backups').glob('trips-*.json'))
        self.assertEqual([p.read_text() for p in saved], ['{"trips": ['])

    def test_failed_build_leaves_index_and_report_untouched(self):
        self.run_import(['A1'])
        before = [(self.root / 'data' / n).read_text() for n in ('trips.json', 'merge_report.txt')]
        result, _ = self.run_import(['B1'], rc=1)
        self.assertEqual(result, 1)
        self.assertEqual(before, [(self.root / 'data' / n).read_text() for n in ('trips.json', 'merge_report.txt')])

    def test_import_of_trip_without_video_keeps_old_report_sections(self):
        self.run_import(['A1'])

        class NoVideoBuild(FakeBuild):
            def __call__(self, cmd, cwd=None, env=None):
                out = Path(cmd[4])
                (out / 'data').mkdir(parents=True, exist_ok=True)
                (out / 'data/trips.json').write_text(json.dumps({'trips': [trip('B1', video_rear=None)]}))
                (out / 'data/merge_report.txt').write_text(report())
                return 0

        messages = []
        result, _ = self.run_import(['B1'], runner=NoVideoBuild(['B1']), notify=messages.append)
        self.assertEqual(result, 0)
        self.assertEqual(self.index_ids(), ['A1', 'B1'])
        self.assertFalse([m for m in messages if 'relat' in m.lower()], messages)
        view = refresh_view((self.root / 'data/merge_report.txt').read_text())
        self.assertEqual([names[0][:2] for _, names in view], ['A1', 'A1'])

    def test_unmappable_old_report_warns_but_index_is_merged(self):
        self.run_import(['A1'])
        # Truncated legacy report: one REAR section for A1, no marker, cannot be tied to the trip.
        (self.root / 'data/merge_report.txt').write_text('VIDEO MERGE DEBUG REPORT\n' + '\n'.join(sections('A1', False)[:6]))
        messages = []
        result, _ = self.run_import(['B1'], notify=messages.append)
        self.assertEqual(result, 0)
        self.assertEqual(self.index_ids(), ['A1', 'B1'])
        self.assertTrue(any('relat' in m.lower() for m in messages), messages)
        self.assertTrue(list((self.root / 'working_data/backups').glob('merge_report-*.txt')))
