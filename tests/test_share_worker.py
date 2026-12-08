import os
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORKER = REPO / 'deploy' / 'share-worker'
TEST_DIR = WORKER / 'test'


def node_major():
    if shutil.which('node') is None:
        return None
    try:
        out = subprocess.run(
            ['node', '-p', "process.versions.node.split('.')[0]"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
        )
    except OSError:
        return None
    if out.returncode != 0:
        return None
    try:
        return int(out.stdout.strip())
    except ValueError:
        return None


NODE_MAJOR = node_major()


@unittest.skipIf(NODE_MAJOR is None or NODE_MAJOR < 20,
                 'node >= 20 is required for the share worker tests')
class TestShareWorker(unittest.TestCase):
    def test_worker_node_suite(self):
        # Node 20+ takes explicit files; a directory argument is not accepted on Node 22.
        files = sorted(str(TEST_DIR / name) for name in os.listdir(str(TEST_DIR))
                       if name.endswith('.test.js'))
        result = subprocess.run(
            ['node', '--test'] + files,
            cwd=str(REPO), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        self.assertEqual(
            result.returncode, 0,
            'node --test failed\n--- stdout ---\n{}\n--- stderr ---\n{}'.format(
                result.stdout, result.stderr))


if __name__ == '__main__':
    unittest.main()
