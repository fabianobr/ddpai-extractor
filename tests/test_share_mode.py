import re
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

    def test_escape(self):
        r = run_group('escape'); self.assertEqual(r.returncode, 0, r.stderr)

    def test_initial(self):
        r = run_group('initial'); self.assertEqual(r.returncode, 0, r.stderr)

    def test_local_share_config_is_null(self):
        lines = (ROOT / 'web' / 'share-config.js').read_text(encoding='utf-8').splitlines()
        code = ''.join(line.strip() for line in lines if not line.strip().startswith('//'))
        self.assertEqual(code, 'window.SHARE_CONFIG = null;')


INDEX_HTML = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')


class TestShareModeHtml(unittest.TestCase):
    def test_share_scripts_load_before_app(self):
        sync = INDEX_HTML.index('<script src="video-sync.js"></script>')
        config = INDEX_HTML.index('<script src="share-config.js"></script>')
        mode = INDEX_HTML.index('<script src="share-mode.js"></script>')
        app = INDEX_HTML.index("<script>\n'use strict';")
        self.assertTrue(sync < config < mode < app)

    def test_login_and_missing_states_markup(self):
        for ident, h1, p in (
            ('login-state', 'Viagens compartilhadas',
             'Para ver as viagens compartilhadas com você, entre com o seu e-mail ou com a sua conta Google.'),
            ('missing-state', 'Este link não está mais disponível',
             'A viagem pode ter sido retirada do compartilhamento ou o link mudou. Peça um link novo a quem compartilhou.'),
        ):
            m = re.search(r'<main id="%s" class="wrap" hidden>(.*?)</main>' % ident, INDEX_HTML, re.S)
            self.assertIsNotNone(m, ident)
            self.assertIn('>%s</h1>' % h1, m.group(1))
            self.assertIn('<p>%s</p>' % p, m.group(1))
        self.assertIn('<a class="btn primary" id="login-link"', INDEX_HTML)
        self.assertIn('>Entrar</a>', INDEX_HTML)

    def test_share_empty_and_fatal_texts_present(self):
        self.assertIn('Nenhuma viagem compartilhada ainda', INDEX_HTML)
        self.assertIn('Tente recarregar a página.', INDEX_HTML)
        self.assertIn('Não foi possível abrir as viagens', INDEX_HTML)

    def test_videos_go_through_asset_url(self):
        self.assertNotIn("'../' + trip[", INDEX_HTML)
        self.assertIn('ShareMode.assetUrl(', INDEX_HTML)

    def test_picker_escapes_data_in_inner_html(self):
        start = INDEX_HTML.index('function renderTripPicker()')
        picker = INDEX_HTML[start:INDEX_HTML.index('function initialTripIndex', start)]
        self.assertNotIn('${ShareMode.displayTitle(', picker)
        self.assertNotIn('${TripModel.tripTitle(', picker)
        self.assertIn('ShareMode.escapeHtml(ShareMode.displayTitle(', picker)
        self.assertIn('ShareMode.escapeHtml(span)', picker)
        self.assertIn('ShareMode.escapeHtml(quality.label)', picker)

    def test_head_has_noindex_meta(self):
        head = INDEX_HTML[:INDEX_HTML.index('</head>')]
        self.assertIn('<meta name="robots" content="noindex, nofollow">', head)

    def test_leaflet_tags_have_sri(self):
        js = re.search(r'<script src="https://cdnjs\.cloudflare\.com/ajax/libs/leaflet/1\.9\.4/leaflet\.min\.js"([^>]*)></script>', INDEX_HTML)
        self.assertIsNotNone(js)
        self.assertIn('integrity="sha512-puJW3E/qXDqYp9IfhAI54BJEaWIfloJ7JWs7OeD5i6ruC9JZL1gERT1wjtwXFlh7CjE7ZJ+/vcRZRkIYIb6p4g=="', js.group(1))
        self.assertIn('crossorigin="anonymous"', js.group(1))
        css = re.search(r'<link [^>]*leaflet\.min\.css"([^>]*)>', INDEX_HTML)
        self.assertIsNotNone(css)
        self.assertIn('integrity="sha512-h9FcoyWjHcOcmEVkxOfTLnmZFWIH0iZhZT1H2TbOq55xssQGEJHEaIm+PgoUaZbRvQTNTluNOEfb1ZRy6D3BOw=="', css.group(1))
        self.assertIn('crossorigin="anonymous"', css.group(1))

    def test_share_hashchange_registered_before_boot_returns(self):
        body = INDEX_HTML[INDEX_HTML.index('async function init()'):]
        body = body[:body.index('\ninit();')]
        start = body.index("addEventListener('hashchange'")
        for needle in ('showLoginState(', 'showMissingState(', 'return;'):
            self.assertLess(start, body.index(needle), needle)
        handler = body[start:body.index('\n    });', start)]
        self.assertIn('location.reload()', handler)
        self.assertIn('SHARED', body[max(0, start - 60):start])

    def test_fetch_uses_manual_redirect(self):
        self.assertIn("redirect: 'manual'", INDEX_HTML)

    def test_share_mode_hides_local_only_details(self):
        self.assertIn('const SHARED = ', INDEX_HTML)
        self.assertIn("'../data/trips.json'", INDEX_HTML)   # local mode keeps its source


if __name__ == '__main__':
    unittest.main()
