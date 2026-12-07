import http.client
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from src.sharing import preview
from src.sharing.shell import SHARE_CONFIG_JS, SHELL_FILES, build_shell

SID = 'AbCdEfGhIjKlMnOpQrStUv'
SID2 = 'ZyXwVuTsRqPoNmLkJiHgFe'
HEADERS = {'x-robots-tag': 'noindex, nofollow', 'cache-control': 'no-store'}


def quiet_handler(shell_dir, staging_dir, logged_in):
    handler = preview.make_handler(shell_dir, staging_dir, logged_in)

    class Quiet(handler):
        def log_message(self, format, *args):
            pass

    return Quiet


class ShellTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.web = self.base / 'web'
        self.web.mkdir()
        for name in SHELL_FILES:
            (self.web / name).write_bytes(b'dummy ' + name.encode('ascii'))
        (self.web / 'share-config.js').write_text('window.SHARE_CONFIG = null;\n')

    def test_build_shell_copies_allowlist_and_writes_config(self):
        shell = self.base / 'shell'
        shell.mkdir()
        (shell / 'stale.txt').write_text('old')
        build_shell(self.web, shell)
        self.assertEqual(sorted(p.name for p in shell.iterdir()), sorted(SHELL_FILES + ('share-config.js',)))
        self.assertEqual((shell / 'share-config.js').read_text(), SHARE_CONFIG_JS)
        self.assertEqual((shell / 'index.html').read_bytes(), b'dummy index.html')

    def test_build_shell_missing_file_raises(self):
        (self.web / 'video-sync.js').unlink()
        with self.assertRaises(FileNotFoundError) as ctx:
            build_shell(self.web, self.base / 'shell')
        self.assertIn('video-sync.js', str(ctx.exception))


class PreviewServerTest(unittest.TestCase):
    logged_in = True
    entrar_status = 302

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        web = base / 'web'
        web.mkdir()
        for name in SHELL_FILES:
            (web / name).write_bytes(b'dummy ' + name.encode('ascii'))
        self.shell = base / 'shell'
        build_shell(web, self.shell)
        self.staging = base / 'staging'
        (self.staging / 'a' / 'v').mkdir(parents=True)
        (self.staging / 'p').mkdir()
        (self.staging / 'a' / (SID + '.json')).write_text('{"open": true}')
        (self.staging / 'a' / 'v' / (SID + '_front.mp4')).write_bytes(bytes(range(250)) * 4)
        (self.staging / 'p' / 'index.json').write_text('{"items": []}')
        (self.staging / 'p' / (SID2 + '.json')).write_text('{"private": true}')
        (base / 'manifest.json').write_text('{"secret": true}')
        self.start_server(self.logged_in)

    def start_server(self, logged_in):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), quiet_handler(self.shell, self.staging, logged_in))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()

    def get(self, path, headers=None, method='GET'):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1], timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
        finally:
            conn.close()

    def test_root_serves_index(self):
        status, _, body = self.get('/')
        self.assertEqual(status, 200)
        self.assertEqual(body, b'dummy index.html')
        status, _, body = self.get('/share-mode.js?x=1')
        self.assertEqual((status, body), (200, b'dummy share-mode.js'))
        status, _, body = self.get('/share-config.js')
        self.assertEqual((status, body), (200, SHARE_CONFIG_JS.encode('ascii')))

    def test_open_json_and_range(self):
        status, _, body = self.get('/a/{}.json'.format(SID))
        self.assertEqual((status, body), (200, b'{"open": true}'))
        video = '/a/v/{}_front.mp4'.format(SID)
        status, headers, body = self.get(video, {'Range': 'bytes=0-99'})
        self.assertEqual(status, 206)
        self.assertEqual(headers['content-range'], 'bytes 0-99/1000')
        self.assertEqual(len(body), 100)
        status, _, body = self.get(video, method='HEAD')
        self.assertEqual((status, body), (200, b''))

    def test_private_served_when_logged_in(self):
        self.assertEqual(self.get('/p/index.json')[::2], (200, b'{"items": []}'))
        self.assertEqual(self.get('/p/{}.json'.format(SID2))[::2], (200, b'{"private": true}'))

    def test_login_redirect_keeps_valid_volta_only(self):
        status, headers, _ = self.get('/p/entrar?volta=p-' + SID)
        self.assertEqual((status, headers['location']), (302, '/#p-' + SID))
        status, headers, _ = self.get('/p/entrar?volta=https://evil')
        self.assertEqual((status, headers['location']), (302, '/'))
        status, headers, _ = self.get('/p/entrar')
        self.assertEqual((status, headers['location']), (302, '/'))
        status, headers, _ = self.get('/p/entrar?volta=p-' + SID + 'x')
        self.assertEqual(headers['location'], '/')

    def test_rejects_traversal_and_unknown_paths(self):
        for path in (
            '/a/../manifest.json',
            '/a/%2e%2e/manifest.json',
            '/a/%2E%2E%2Fmanifest.json',
            '/manifest.json',
            '/web/index.html',
            '/a/',
            '/a/v/',
            '/a',
            '/share-config.js.bak',
            '/a/v/{}_front.mp4/..'.format(SID),
            '/a/{}.json/'.format(SID),
            '/a/v/{}_rear.mp4'.format(SID),
            '/a/index.json',
            '//etc/passwd',
        ):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)

    def test_only_get_and_head(self):
        self.assertEqual(self.get('/', method='POST')[0], 501)

    def test_headers_present(self):
        for path, expected in (
            ('/', 200),
            ('/a/v/{}_front.mp4'.format(SID), 206),
            ('/a/nada.json', 404),
            ('/p/entrar', self.entrar_status),
        ):
            headers = {'Range': 'bytes=0-9'} if expected == 206 else None
            status, resp, _ = self.get(path, headers)
            with self.subTest(path=path):
                self.assertEqual(status, expected)
                for key, value in HEADERS.items():
                    self.assertEqual(resp.get(key), value)


class PreviewNoLoginTest(PreviewServerTest):
    logged_in = False
    entrar_status = 403

    def test_private_needs_login(self):
        for path in ('/p/index.json', '/p/{}.json'.format(SID2), '/p/entrar', '/p/entrar?volta=p-' + SID):
            with self.subTest(path=path):
                status, resp, _ = self.get(path)
                self.assertEqual(status, 403)
                for key, value in HEADERS.items():
                    self.assertEqual(resp.get(key), value)

    def test_open_still_served(self):
        self.assertEqual(self.get('/a/{}.json'.format(SID))[0], 200)

    # Tests that need a session do not apply to the visitor without login.
    test_private_served_when_logged_in = None
    test_login_redirect_keeps_valid_volta_only = None


if __name__ == '__main__':
    unittest.main()
