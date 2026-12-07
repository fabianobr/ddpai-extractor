import json
import re
import tempfile
import unittest
from pathlib import Path

from src.sharing.manifest import (
    ManifestError,
    add_entry,
    empty_manifest,
    find_entry,
    load_manifest,
    new_share_id,
    remove_entry,
    save_manifest,
    update_entry,
)

TRIP = {'id': '20261201080000', 'video_front': 'merged_videos/x_front.mp4', 'video_rear': None}


class TestShareManifest(unittest.TestCase):
    def test_share_id_is_22_char_base64url_and_unique(self):
        ids = {new_share_id() for _ in range(200)}
        self.assertEqual(len(ids), 200)
        for sid in ids:
            self.assertRegex(sid, r'^[A-Za-z0-9_-]{22}$')

    def test_add_entry_records_choice(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'private', ['front'], title='Serra')
        self.assertEqual(e['trip_id'], '20261201080000')
        self.assertEqual((e['visibility'], e['cameras'], e['title']), ('private', ['front'], 'Serra'))
        self.assertIs(find_entry(m, '20261201080000'), e)

    def test_add_rejects_duplicate_unknown_visibility_and_camera_without_video(self):
        m = empty_manifest()
        add_entry(m, TRIP, 'open', ['front'])
        with self.assertRaises(ManifestError):
            add_entry(m, TRIP, 'open', ['front'])
        m2 = empty_manifest()
        with self.assertRaises(ManifestError):
            add_entry(m2, TRIP, 'public', ['front'])
        with self.assertRaises(ManifestError):
            add_entry(m2, TRIP, 'open', ['rear'])  # no rear video
        with self.assertRaises(ManifestError):
            add_entry(m2, TRIP, 'open', ['side'])

    def test_empty_cameras_list_is_valid(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'open', [])
        self.assertEqual(e['cameras'], [])

    def test_visibility_change_issues_new_share_id(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'private', ['front'])
        old = e['share_id']
        update_entry(m, TRIP, cameras=[])
        self.assertEqual(e['share_id'], old)  # other changes keep the id
        update_entry(m, TRIP, visibility='open')
        self.assertNotEqual(e['share_id'], old)

    def test_remove_and_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sub' / 'manifest.json'  # parent dirs are created
            m = empty_manifest()
            add_entry(m, TRIP, 'open', ['front'], title='Serra')
            save_manifest(path, m)
            self.assertEqual(load_manifest(path), m)
            self.assertEqual(list(path.parent.iterdir()), [path])  # no temp file left behind

            loaded = load_manifest(path)
            remove_entry(loaded, '20261201080000')
            self.assertIsNone(find_entry(loaded, '20261201080000'))
            with self.assertRaises(ManifestError):
                remove_entry(loaded, '20261201080000')

    def test_missing_file_loads_empty_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load_manifest(Path(tmp) / 'nope.json'), empty_manifest())

    def test_invalid_manifest_is_rejected_not_overwritten(self):
        bad_contents = [
            '{"version": 1, "entries": [{"trip_id": "1", "share_id": "x", "visibility": "public", "cameras": []}], "published": {}}',
            'not json',
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            for text in bad_contents:
                path.write_text(text, encoding='utf-8')
                before = path.read_bytes()
                with self.assertRaises(ManifestError) as ctx:
                    load_manifest(path)
                self.assertIn(str(path), str(ctx.exception))
                self.assertEqual(path.read_bytes(), before)

    def test_load_validates_structure(self):
        base = {'version': 1, 'entries': [], 'published': {}}
        entry = {'trip_id': '1', 'share_id': 'abc', 'visibility': 'open', 'cameras': ['front'], 'title': None}
        cases = [
            dict(base, version=2),
            dict(base, entries='nope'),
            dict(base, entries=['not a dict']),
            dict(base, entries=[dict(entry, cameras='front')]),
            dict(base, entries=[{k: v for k, v in entry.items() if k != 'title'}]),
            dict(base, entries=[dict(entry, cameras=['side'])]),
            dict(base, entries=[entry, dict(entry, trip_id='2')]),  # duplicate share_id
            dict(base, entries=[entry, dict(entry, share_id='other')]),  # duplicate trip_id
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            for data in cases:
                path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ManifestError):
                    load_manifest(path)


if __name__ == '__main__':
    unittest.main()
