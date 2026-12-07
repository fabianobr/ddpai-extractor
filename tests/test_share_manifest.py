import json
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

SID_A = 'AAAAAAAAAAAAAAAAAAAAAA'
SID_B = 'BBBBBBBBBBBBBBBBBBBBBB'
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

    def test_add_entry_rejects_empty_cameras(self):
        m = empty_manifest()
        with self.assertRaises(ManifestError):
            add_entry(m, TRIP, 'open', [])
        self.assertEqual(m['entries'], [])

    def test_update_entry_rejects_empty_cameras_and_keeps_them(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'private', ['front'])
        with self.assertRaises(ManifestError):
            update_entry(m, TRIP, cameras=[])
        self.assertEqual(e['cameras'], ['front'])

    def test_load_rejects_entry_without_camera(self):
        entry = {'trip_id': '1', 'share_id': SID_A, 'visibility': 'open', 'cameras': [], 'title': None}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            path.write_text(json.dumps({'version': 1, 'entries': [entry], 'published': {}}), encoding='utf-8')
            with self.assertRaises(ManifestError) as ctx:
                load_manifest(path)
            self.assertIn(f'Erro ao ler manifesto em {path}: entrada sem câmera', str(ctx.exception))

    def test_visibility_change_issues_new_share_id(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'private', ['front'])
        old = e['share_id']
        update_entry(m, TRIP, cameras=['front'])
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
            '{"version": 1, "entries": [{"trip_id": "1", "share_id": "x", "visibility": "public", "cameras": ["front"]}], "published": {}}',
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
        entry = {'trip_id': '1', 'share_id': SID_A, 'visibility': 'open', 'cameras': ['front'], 'title': None}
        cases = [
            dict(base, version=2),
            dict(base, entries='nope'),
            dict(base, entries=['not a dict']),
            dict(base, entries=[dict(entry, cameras='front')]),
            dict(base, entries=[{k: v for k, v in entry.items() if k != 'title'}]),
            dict(base, entries=[dict(entry, cameras=['side'])]),
            dict(base, entries=[entry, dict(entry, trip_id='2')]),  # duplicate share_id
            dict(base, entries=[entry, dict(entry, share_id=SID_B)]),  # duplicate trip_id
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            for data in cases:
                path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ManifestError):
                    load_manifest(path)

    def write_and_load(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            path.write_text(json.dumps(data), encoding='utf-8')
            return load_manifest(path), path

    def test_missing_entries_and_published_default_to_empty(self):
        manifest, _ = self.write_and_load({'version': 1})
        self.assertEqual(manifest['entries'], [])
        self.assertEqual(manifest['published'], {})
        self.assertEqual(find_entry(manifest, 'x'), None)

    def test_published_missing_defaults_but_entries_kept(self):
        entry = {'trip_id': '1', 'share_id': SID_A, 'visibility': 'open', 'cameras': ['front'], 'title': None}
        manifest, _ = self.write_and_load({'version': 1, 'entries': [entry]})
        self.assertEqual(manifest['entries'], [entry])
        self.assertEqual(manifest['published'], {})

    def test_invalid_entries_and_published_types_are_rejected(self):
        cases = [
            {'version': 1, 'entries': {}},
            {'version': 1, 'entries': None},
            {'version': 1, 'published': []},
            {'version': 1, 'published': None},
            {'version': 1, 'published': {'a/x.json': 3}},
            {'version': 1, 'published': {'a/x.json': None}},
            {'version': 1, 'published': 'x'},
        ]
        for data in cases:
            with self.assertRaises(ManifestError, msg=repr(data)) as ctx:
                self.write_and_load(data)
            self.assertIn('manifest.json', str(ctx.exception))

    def test_trip_id_must_be_a_string(self):
        for bad in (1, None, ['1'], {'a': 1}):
            entry = {'trip_id': bad, 'share_id': SID_A, 'visibility': 'open', 'cameras': ['front'], 'title': None}
            with self.assertRaises(ManifestError, msg=repr(bad)) as ctx:
                self.write_and_load({'version': 1, 'entries': [entry]})
            self.assertIn('manifest.json', str(ctx.exception))

    def test_share_id_must_match_the_22_char_pattern(self):
        bad_ids = ['../x', 'abc', SID_A + 'A', SID_A[:-1], 'AAAA/AAAAAAAAAAAAAAAAA', 'AAAAAAAA.AAAAAAAAAAAAA',
                   'AAAAAAAAAAAAAAAAAAAAA\n', '../' + 'A' * 19, 7, None]
        for bad in bad_ids:
            entry = {'trip_id': '1', 'share_id': bad, 'visibility': 'open', 'cameras': ['front'], 'title': None}
            with self.assertRaises(ManifestError, msg=repr(bad)) as ctx:
                self.write_and_load({'version': 1, 'entries': [entry]})
            self.assertIn('manifest.json', str(ctx.exception))

    def test_generated_share_ids_pass_validation(self):
        m = empty_manifest()
        add_entry(m, TRIP, 'open', ['front'])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            save_manifest(path, m)
            self.assertEqual(load_manifest(path), m)


if __name__ == '__main__':
    unittest.main()
