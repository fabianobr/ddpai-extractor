"""Local preview server that imitates the routes of the future share Worker.

Only an allowlist of routes is ever mapped to a file; every other path answers 404 and no
directory listing is produced. Nothing here is meant to be exposed beyond 127.0.0.1.
"""
import http.server
import os
import re
import socketserver
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote

from src.processing.http_server import RangeHandler
from src.sharing.shell import SHELL_FILES

# Object keys of a share tree (no leading slash); the same rule the frontend applies.
KEY_RE = re.compile(r'[ap]/(?:v/[A-Za-z0-9_-]{22}_(?:front|rear)\.mp4|[A-Za-z0-9_-]{22}\.json)')
VOLTA_RE = re.compile(r'[ap]-[A-Za-z0-9_-]{22}')
SHELL_NAMES = frozenset(SHELL_FILES) | {'share-config.js'}


class _ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


ThreadingHTTPServer = getattr(http.server, 'ThreadingHTTPServer', _ThreadingServer)


def make_handler(shell_dir: Path, staging_dir: Path, logged_in: bool):
    shell_dir = Path(shell_dir)
    staging_dir = Path(staging_dir)

    class PreviewHandler(RangeHandler):
        def end_headers(self):
            self.send_header('X-Robots-Tag', 'noindex, nofollow')
            self.send_header('Cache-Control', 'no-store')
            super().end_headers()

        def translate_path(self, path):
            # send_head (RangeHandler) maps self.path through here; return the file already chosen.
            return self._target

        def send_head(self):
            self.byte_range = None
            raw_path, _, raw_query = self.path.partition('?')
            raw_path = raw_path.partition('#')[0]
            path = unquote(raw_path)

            if path == '/p/entrar':
                if not logged_in:
                    self.send_error(403)
                    return None
                volta = (parse_qs(raw_query).get('volta') or [''])[0]
                self.send_response(302)
                self.send_header('Location', '/#' + volta if VOLTA_RE.fullmatch(volta) else '/')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return None

            if path.startswith('/p/') and not logged_in:
                self.send_error(403)
                return None

            target = self._route(path)
            if target is None or not os.path.isfile(str(target)):
                self.send_error(404)
                return None
            self._target = str(target)
            return super().send_head()

        def _route(self, path: str) -> Optional[Path]:
            if path == '/':
                return shell_dir / 'index.html'
            name = path[1:]
            if name in SHELL_NAMES:
                return shell_dir / name
            if path.startswith('/a/') or path.startswith('/p/'):
                key = path[1:]
                if KEY_RE.fullmatch(key) or key == 'p/index.json':
                    return staging_dir / key
            return None

    return PreviewHandler


def serve(shell_dir: Path, staging_dir: Path, port: int, logged_in: bool) -> None:
    server = ThreadingHTTPServer(('127.0.0.1', port), make_handler(shell_dir, staging_dir, logged_in))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
