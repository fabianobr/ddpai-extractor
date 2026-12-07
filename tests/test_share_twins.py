"""Pins the Worker and the local preview as twins (same routes, same patterns).

Reads the JS sources as text, so Node is not needed.
"""
import re
import unittest
from pathlib import Path

from src.sharing import preview
from src.sharing.shell import SHELL_FILES

REPO = Path(__file__).resolve().parent.parent
WORKER_JS = REPO / 'deploy' / 'share-worker' / 'src' / 'worker.js'
SHARE_MODE_JS = REPO / 'web' / 'share-mode.js'


def js_regex(source, name):
    """Source of the JS regex literal assigned to `name`, without slashes and ^/$ anchors."""
    match = re.search(r'\b' + re.escape(name) + r'\s*=\s*/(.+)/[a-z]*\s*;', source)
    if match is None:
        raise AssertionError('regex %s not found' % name)
    pattern = match.group(1).replace('\\/', '/')
    if pattern.startswith('^'):
        pattern = pattern[1:]
    if pattern.endswith('$'):
        pattern = pattern[:-1]
    return pattern


class ShareTwinsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker = WORKER_JS.read_text(encoding='utf-8')
        cls.share_mode = SHARE_MODE_JS.read_text(encoding='utf-8')

    def test_key_pattern_is_the_same_everywhere(self):
        python = preview.KEY_RE.pattern
        self.assertEqual(js_regex(self.worker, 'KEY_RE'), python)
        self.assertEqual(js_regex(self.share_mode, 'SHARE_KEY'), python)

    def test_volta_pattern_is_the_same_in_worker_and_preview(self):
        self.assertEqual(js_regex(self.worker, 'VOLTA_RE'), preview.VOLTA_RE.pattern)

    def test_worker_shell_allowlist_is_shell_files_plus_share_config(self):
        match = re.search(r'SHELL_PATHS\s*=\s*new Set\(\[(.*?)\]\)', self.worker, re.S)
        self.assertIsNotNone(match, 'SHELL_PATHS not found')
        worker_paths = set(re.findall(r"'/([^']+)'", match.group(1)))
        self.assertEqual(worker_paths, set(SHELL_FILES) | {'share-config.js'})
        self.assertEqual(preview.SHELL_NAMES, frozenset(worker_paths))


if __name__ == '__main__':
    unittest.main()
