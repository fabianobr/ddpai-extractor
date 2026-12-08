"""Local sharing configuration (hostname, Cloudflare ids, rclone remote) and wrangler.toml rendering.

The configuration lives in the gitignored ``working_data/share/config.json``; nothing from it is
ever written to a tracked file. The rendered ``wrangler.toml`` is gitignored as well.
"""
import json
import re
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = ROOT / 'deploy' / 'share-worker' / 'wrangler.template.toml'
RENDERED_PATH = ROOT / 'deploy' / 'share-worker' / 'wrangler.toml'

DEFAULT_WORKER_NAME = 'viagens-share'

REQUIRED_KEYS = ('hostname', 'account_id', 'bucket', 'rclone_remote', 'access_team_domain', 'access_aud')

_LABEL = r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?'
PATTERNS = {
    'hostname': re.compile(_LABEL + r'(?:\.' + _LABEL + r')+'),
    'account_id': re.compile(r'[0-9a-f]{32}'),
    'bucket': re.compile(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]'),
    'rclone_remote': re.compile(r'[A-Za-z0-9_-]+'),
    # Same as TEAM_RE / AUD_RE in deploy/share-worker/src/access.js.
    'access_team_domain': re.compile(r'[a-z0-9-]+\.cloudflareaccess\.com'),
    'access_aud': re.compile(r'[0-9a-f]{64}'),
    'worker_name': re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'),
}

PLACEHOLDERS = ('viagens.example.com', 'example.cloudflareaccess.com', 'AUD_PLACEHOLDER')

HEADER = '# Gerado por "share implantar" a partir de wrangler.template.toml. Não versionar.\n'


class ConfigError(Exception):
    """The local configuration or the wrangler template is unusable."""


def load_config(path: Path) -> Dict[str, str]:
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ConfigError('Configuração não encontrada em {}. Veja docs/SHARING.md (seção Configuração).'.format(path))
    except (OSError, ValueError) as exc:
        raise ConfigError('Não foi possível ler a configuração {}: {}'.format(path, exc))
    if not isinstance(raw, dict):
        raise ConfigError('Configuração {}: esperado um objeto JSON.'.format(path))

    result = {}  # type: Dict[str, str]
    for key in REQUIRED_KEYS + ('worker_name',):
        if key not in raw or raw[key] is None:
            if key == 'worker_name':
                result[key] = DEFAULT_WORKER_NAME
                continue
            raise ConfigError('Configuração {}: falta a chave "{}".'.format(path, key))
        value = raw[key]
        if isinstance(value, str) and value in PLACEHOLDERS:
            raise ConfigError(
                'Configuração {}: "{}" ainda tem o valor de exemplo (placeholder); informe o valor real.'.format(
                    path, key))
        if not isinstance(value, str) or not PATTERNS[key].fullmatch(value):
            raise ConfigError('Configuração {}: valor inválido em "{}".'.format(path, key))
        result[key] = value
    return result


def _replace_once(text: str, old: str, new: str) -> str:
    """Replace the whole line `old` (it must occur exactly once; a substring of another line does not count)."""
    lines = text.split('\n')
    hits = [i for i, line in enumerate(lines) if line == old]
    if len(hits) != 1:
        raise ConfigError('Modelo wrangler.template.toml mudou: linha esperada não encontrada exatamente '
                          'uma vez: {}'.format(old))
    lines[hits[0]] = new
    return '\n'.join(lines)


def render_wrangler(template: str, config: Dict[str, str], assets_dir: str) -> str:
    if '"' in assets_dir or '\\' in assets_dir or '\n' in assets_dir:
        raise ConfigError('Caminho da pasta do app não pode conter aspas, barra invertida ou quebra de linha.')
    worker_name = config.get('worker_name', DEFAULT_WORKER_NAME)
    text = template
    text = _replace_once(text, 'name = "viagens-share"',
                         'name = "{}"\naccount_id = "{}"'.format(worker_name, config['account_id']))
    text = _replace_once(text, 'routes = [{ pattern = "viagens.example.com", custom_domain = true }]',
                         'routes = [{{ pattern = "{}", custom_domain = true }}]'.format(config['hostname']))
    text = _replace_once(text, 'directory = "../../working_data/share/shell"',
                         'directory = "{}"'.format(assets_dir))
    text = _replace_once(text, 'bucket_name = "viagens-share"', 'bucket_name = "{}"'.format(config['bucket']))
    text = _replace_once(text, 'ACCESS_TEAM_DOMAIN = "example.cloudflareaccess.com"',
                         'ACCESS_TEAM_DOMAIN = "{}"'.format(config['access_team_domain']))
    text = _replace_once(text, 'ACCESS_AUD = "AUD_PLACEHOLDER"', 'ACCESS_AUD = "{}"'.format(config['access_aud']))
    for placeholder in PLACEHOLDERS:
        if placeholder in text:
            raise ConfigError('Modelo wrangler.template.toml mudou: o valor de exemplo {} '
                              'continua no arquivo gerado.'.format(placeholder))
    return HEADER + text
