import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_group(group):
    return subprocess.run(['node', 'tests/share_mode_cases.js', group], cwd=str(ROOT),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


@unittest.skipUnless(shutil.which('node'), 'Node.js necessário para testar web/share-mode.js')
class TestShareMode(unittest.TestCase):
    def test_hash(self):
        r = run_group('hash'); self.assertEqual(r.returncode, 0, r.stderr)

    def test_urls(self):
        r = run_group('urls'); self.assertEqual(r.returncode, 0, r.stderr)

    def test_boot(self):
        r = run_group('boot'); self.assertEqual(r.returncode, 0, r.stderr)

    def test_outcome(self):
        r = run_group('outcome'); self.assertEqual(r.returncode, 0, r.stderr)

    def test_titles(self):
        r = run_group('titles'); self.assertEqual(r.returncode, 0, r.stderr)

    def test_local_share_config_is_null(self):
        lines = (ROOT / 'web' / 'share-config.js').read_text(encoding='utf-8').splitlines()
        code = ''.join(line.strip() for line in lines if not line.strip().startswith('//'))
        self.assertEqual(code, 'window.SHARE_CONFIG = null;')


if __name__ == '__main__':
    unittest.main()
