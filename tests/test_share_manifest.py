import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.sharing.manifest import (
    EXPIRES_RE,
    KEEP,
    ManifestError,
    add_entry,
    empty_manifest,
    expiry_from,
    find_entry,
    is_expired,
    load_manifest,
    parse_validity,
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

    def test_update_entry_new_link_rotates_only_the_share_id(self):
        for visibility, expires in (('open', '2026-12-09T15:00:00Z'), ('private', None)):
            m = empty_manifest()
            add_entry(m, TRIP, visibility, ['front'], title='T', expires_at=expires)
            before = dict(m['entries'][0])
            entry = update_entry(m, TRIP, new_link=True)
            self.assertNotEqual(entry['share_id'], before['share_id'])
            self.assertEqual(entry['visibility'], before['visibility'])
            self.assertEqual(entry['cameras'], before['cameras'])
            self.assertEqual(entry['title'], before['title'])
            self.assertEqual(entry.get('expires_at'), before.get('expires_at'))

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



NOW = datetime(2026, 12, 8, 15, 0, 0, tzinfo=timezone.utc)
STAMP = '2026-12-09T15:00:00Z'


class TestShareExpiry(unittest.TestCase):
    def write(self, entry):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'manifest.json'
        path.write_text(json.dumps({'version': 1, 'entries': [entry], 'published': {}}), encoding='utf-8')
        return path

    def entry(self, **extra):
        base = {'trip_id': '1', 'share_id': SID_A, 'visibility': 'open', 'cameras': ['front'], 'title': None}
        base.update(extra)
        return base

    def test_parse_validity(self):
        self.assertEqual(parse_validity('12h'), timedelta(hours=12))
        self.assertEqual(parse_validity('3d'), timedelta(days=3))
        self.assertEqual(parse_validity('1d'), timedelta(days=1))
        self.assertIsNone(parse_validity('sempre'))
        for bad in ('0d', '1w', '', '1000h', '-1d', 'd', '1.5d', ' 1d', 'SEMPRE'):
            with self.assertRaises(ManifestError) as ctx:
                parse_validity(bad)
            self.assertEqual(str(ctx.exception), 'Validade inválida: use por exemplo 12h, 1d, 3d ou sempre')

    def test_expiry_from(self):
        self.assertEqual(expiry_from(timedelta(days=1), NOW), STAMP)
        self.assertEqual(expiry_from(timedelta(hours=12), NOW), '2026-12-09T03:00:00Z')
        self.assertIsNone(expiry_from(None, NOW))
        self.assertRegex(STAMP, EXPIRES_RE.pattern)

    def test_expiry_from_converts_to_utc(self):
        local = NOW.astimezone(timezone(timedelta(hours=-3)))
        self.assertEqual(expiry_from(timedelta(days=1), local), STAMP)

    def test_is_expired_boundary_and_missing(self):
        self.assertFalse(is_expired({'visibility': 'open'}, NOW))
        entry = {'expires_at': '2026-12-08T15:00:00Z'}
        self.assertTrue(is_expired(entry, NOW))
        self.assertFalse(is_expired(entry, NOW - timedelta(seconds=1)))
        self.assertTrue(is_expired(entry, NOW + timedelta(seconds=1)))

    def test_add_entry_stores_expiry_for_open_only(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'open', ['front'], expires_at=STAMP)
        self.assertEqual(e['expires_at'], STAMP)
        m2 = empty_manifest()
        e2 = add_entry(m2, TRIP, 'open', ['front'])
        self.assertNotIn('expires_at', e2)
        with self.assertRaises(ManifestError) as ctx:
            add_entry(empty_manifest(), TRIP, 'private', ['front'], expires_at=STAMP)
        self.assertEqual(str(ctx.exception), 'A validade só vale para entradas abertas')

    def test_add_entry_rejects_malformed_expiry(self):
        for bad in ('amanhã', '2026-13-45T99:99:99Z', '\u0662\u0660\u0662\u0666-12-09T15:00:00Z'):
            with self.assertRaises(ManifestError):
                add_entry(empty_manifest(), TRIP, 'open', ['front'], expires_at=bad)

    def test_update_entry_rejects_impossible_expiry(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'open', ['front'], expires_at=STAMP)
        with self.assertRaises(ManifestError):
            update_entry(m, TRIP, expires_at='2026-13-45T99:99:99Z')
        self.assertEqual(e['expires_at'], STAMP)

    def test_validity_and_expiry_patterns_are_ascii_only(self):
        self.assertIsNone(EXPIRES_RE.fullmatch('\u0662\u0660\u0662\u0666-12-09T15:00:00Z'))
        with self.assertRaises(ManifestError):
            parse_validity('\u0663d')

    def test_update_entry_sets_clears_and_keeps_expiry(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'open', ['front'], expires_at=STAMP)
        sid = e['share_id']
        update_entry(m, TRIP, title='x')
        self.assertEqual(e['expires_at'], STAMP)
        update_entry(m, TRIP, expires_at='2026-12-20T00:00:00Z')
        self.assertEqual(e['expires_at'], '2026-12-20T00:00:00Z')
        update_entry(m, TRIP, expires_at=None)
        self.assertNotIn('expires_at', e)
        self.assertEqual(e['share_id'], sid)

    def test_update_entry_default_keeps_expiry(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'open', ['front'], expires_at=STAMP)
        update_entry(m, TRIP, cameras=['front'])
        update_entry(m, TRIP, expires_at=KEEP)
        self.assertEqual(e['expires_at'], STAMP)

    def test_update_entry_private_clears_and_rejects_expiry(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'open', ['front'], expires_at=STAMP)
        update_entry(m, TRIP, visibility='private')
        self.assertNotIn('expires_at', e)
        with self.assertRaises(ManifestError) as ctx:
            update_entry(m, TRIP, expires_at=STAMP)
        self.assertEqual(str(ctx.exception), 'A validade só vale para entradas abertas')
        self.assertNotIn('expires_at', e)
        # private -> open with a new expiry in the same call is fine
        update_entry(m, TRIP, visibility='open', expires_at=STAMP)
        self.assertEqual(e['expires_at'], STAMP)

    def test_update_entry_failed_validation_leaves_entry_untouched(self):
        m = empty_manifest()
        e = add_entry(m, TRIP, 'private', ['front'], title='a')
        before = dict(e)
        with self.assertRaises(ManifestError):
            update_entry(m, TRIP, title='b', expires_at=STAMP)
        self.assertEqual(e, before)

    def test_load_accepts_old_manifest_and_valid_expiry(self):
        self.assertNotIn('expires_at', load_manifest(self.write(self.entry()))['entries'][0])
        loaded = load_manifest(self.write(self.entry(expires_at=STAMP)))
        self.assertEqual(loaded['entries'][0]['expires_at'], STAMP)

    def test_load_rejects_invalid_or_private_expiry(self):
        for bad in (self.entry(expires_at='2026-12-09'), self.entry(expires_at=5),
                    self.entry(expires_at=None), self.entry(expires_at='2026-12-09T15:00:00+00:00'),
                    self.entry(visibility='private', expires_at=STAMP),
                    self.entry(expires_at='2026-13-45T99:99:99Z'),
                    self.entry(expires_at='2026-02-30T10:00:00Z'),
                    self.entry(expires_at='\u0662\u0660\u0662\u0666-12-09T15:00:00Z')):
            with self.assertRaises(ManifestError) as ctx:
                load_manifest(self.write(bad))
            self.assertIn('validade inválida', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
