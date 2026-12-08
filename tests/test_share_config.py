import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from src.sharing import config
from src.sharing.config import ConfigError, load_config, render_wrangler

VALID = {
    'hostname': 'share.example.net',
    'account_id': '0' * 32,
    'bucket': 'trips-bucket',
    'rclone_remote': 'r2share',
    'access_team_domain': 'team.cloudflareaccess.com',
    'access_aud': 'a' * 64,
}


class LoadConfigTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / 'config.json'

    def write(self, **changes):
        data = dict(VALID)
        data.update(changes)
        for key in [k for k, v in data.items() if v is None]:
            del data[key]
        self.path.write_text(json.dumps(data), encoding='utf-8')

    def test_load_config_valid(self):
        self.write()
        expected = dict(VALID)
        expected['worker_name'] = 'viagens-share'
        self.assertEqual(load_config(self.path), expected)

    def test_load_config_custom_worker_name(self):
        self.write(worker_name='meu-worker')
        self.assertEqual(load_config(self.path)['worker_name'], 'meu-worker')

    def test_load_config_missing_file(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config(self.path)
        self.assertIn('config.json', str(ctx.exception))
        self.assertIn('docs/SHARING.md', str(ctx.exception))

    def test_load_config_not_json(self):
        self.path.write_text('{nope', encoding='utf-8')
        with self.assertRaises(ConfigError):
            load_config(self.path)

    def test_load_config_not_an_object(self):
        self.path.write_text('[]', encoding='utf-8')
        with self.assertRaises(ConfigError):
            load_config(self.path)

    def test_load_config_missing_key(self):
        for key in VALID:
            with self.subTest(key=key):
                self.write(**{key: None})
                with self.assertRaises(ConfigError) as ctx:
                    load_config(self.path)
                self.assertIn(key, str(ctx.exception))

    def test_load_config_bad_value(self):
        bad = {
            'hostname': 'bad host',
            'account_id': 'xyz',
            'bucket': 'Bucket_With_Caps',
            'rclone_remote': 'r2:share',
            'access_team_domain': 'team.example.com',
            'access_aud': 'short',
            'worker_name': 'Bad Name',
        }
        for key, value in bad.items():
            with self.subTest(key=key):
                self.write(**{key: value})
                with self.assertRaises(ConfigError) as ctx:
                    load_config(self.path)
                self.assertIn(key, str(ctx.exception))

    def test_load_config_non_string_value(self):
        self.write(bucket=123)
        with self.assertRaises(ConfigError) as ctx:
            load_config(self.path)
        self.assertIn('bucket', str(ctx.exception))

    def test_load_config_rejects_placeholders(self):
        placeholders = {
            'hostname': 'viagens.example.com',
            'access_team_domain': 'example.cloudflareaccess.com',
            'access_aud': 'AUD_PLACEHOLDER',
        }
        for key, value in placeholders.items():
            with self.subTest(key=key):
                self.write(**{key: value})
                with self.assertRaises(ConfigError) as ctx:
                    load_config(self.path)
                message = str(ctx.exception)
                self.assertIn(key, message)
                self.assertTrue('exemplo' in message or 'placeholder' in message)


class RenderWranglerTest(unittest.TestCase):
    def setUp(self):
        self.template = config.TEMPLATE_PATH.read_text(encoding='utf-8')
        self.cfg = dict(VALID)
        self.cfg['worker_name'] = 'viagens-share'

    def test_render_replaces_every_placeholder(self):
        text = render_wrangler(self.template, self.cfg, '../../x/shell')
        for expected in (
            'pattern = "share.example.net"',
            'bucket_name = "trips-bucket"',
            'ACCESS_TEAM_DOMAIN = "team.cloudflareaccess.com"',
            'ACCESS_AUD = "{}"'.format('a' * 64),
            'account_id = "{}"'.format('0' * 32),
            'name = "viagens-share"',
            'directory = "../../x/shell"',
            'workers_dev = false',
            'preview_urls = false',
        ):
            self.assertIn(expected, text)
        for gone in ('viagens.example.com', 'example.cloudflareaccess.com', 'AUD_PLACEHOLDER'):
            self.assertNotIn(gone, text)

    def test_render_uses_custom_worker_name(self):
        self.cfg['worker_name'] = 'meu-worker'
        text = render_wrangler(self.template, self.cfg, 'shell')
        self.assertIn('name = "meu-worker"\naccount_id = "{}"'.format('0' * 32), text)

    def test_render_fails_when_template_drifted(self):
        drifted = '\n'.join(l for l in self.template.splitlines() if not l.startswith('ACCESS_AUD'))
        with self.assertRaises(ConfigError):
            render_wrangler(drifted, self.cfg, 'shell')

    def test_render_fails_when_line_duplicated(self):
        with self.assertRaises(ConfigError):
            render_wrangler(self.template + '\nACCESS_AUD = "AUD_PLACEHOLDER"\n', self.cfg, 'shell')

    def test_render_rejects_unsafe_assets_dir(self):
        for bad in ('a"b', 'a\\b'):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    render_wrangler(self.template, self.cfg, bad)

    def test_rendered_path_is_gitignored(self):
        if shutil.which('git') is None:
            self.skipTest('git ausente')
        rel = config.RENDERED_PATH.relative_to(config.ROOT)
        result = subprocess.call(['git', 'check-ignore', '-q', str(rel)], cwd=str(config.ROOT))
        self.assertEqual(result, 0)


if __name__ == '__main__':
    unittest.main()
