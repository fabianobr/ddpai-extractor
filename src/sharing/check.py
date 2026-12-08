"""Live checks of the published site (`share conferir`): security headers, private objects
blocked without login, open objects reachable. Plain GET requests, no credentials."""
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Tuple

TIMEOUT_S = 15
MAX_BODY = 64 * 1024
USER_AGENT = 'ddpai-share-check'
RANGE_HEADERS = {'Range': 'bytes=0-1'}
LOGIN_STATUSES = (302, 303, 401, 403)
ACCESS_HOST_SUFFIX = '.cloudflareaccess.com'
ACCESS_PATH_PART = '/cdn-cgi/access/'

Fetch = Callable[[str, Dict[str, str]], Tuple[int, Dict[str, str]]]
Result = Tuple[bool, str, str]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: a redirect is itself the answer being checked."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_fetch(url: str, headers: Dict[str, str]) -> Tuple[int, Dict[str, str]]:
    request_headers = {'User-Agent': USER_AGENT}
    request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers, method='GET')
    opener = urllib.request.build_opener(NoRedirect())
    try:
        response = opener.open(request, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}
    with response:
        response.read(MAX_BODY)
        return response.status, {k.lower(): v for k, v in response.headers.items()}


def _redirect_goes_to_login(location: str) -> bool:
    parsed = urllib.parse.urlparse(location)
    host = (parsed.hostname or '').lower()
    return host.endswith(ACCESS_HOST_SUFFIX) or ACCESS_PATH_PART in parsed.path


def _blocked_without_login(status: int, headers: Dict[str, str]) -> Tuple[bool, str]:
    if status not in LOGIN_STATUSES:
        return False, 'esperado 302, 303, 401 ou 403, veio {}'.format(status)
    if status in (302, 303):
        location = headers.get('location')
        if not location:
            return False, 'redirecionamento {} sem cabeçalho location'.format(status)
        if not _redirect_goes_to_login(location):
            return False, 'redirecionou para {}, não para o login'.format(location)
    return True, ''


def _expect_status(expected: int):
    def evaluate(status: int, headers: Dict[str, str]) -> Tuple[bool, str]:
        if status != expected:
            return False, 'esperado {}, veio {}'.format(expected, status)
        return True, ''
    return evaluate


def _home(status: int, headers: Dict[str, str]) -> Tuple[bool, str]:
    if status != 200:
        return False, 'esperado 200, veio {}'.format(status)
    missing = []
    if "frame-ancestors 'none'" not in headers.get('content-security-policy', ''):
        missing.append("content-security-policy sem frame-ancestors 'none'")
    if 'noindex' not in headers.get('x-robots-tag', ''):
        missing.append('x-robots-tag sem noindex')
    if 'strict-transport-security' not in headers:
        missing.append('strict-transport-security ausente')
    if headers.get('x-content-type-options') != 'nosniff':
        missing.append('x-content-type-options diferente de nosniff')
    if missing:
        return False, '; '.join(missing)
    return True, ''


def _open_video(status: int, headers: Dict[str, str]) -> Tuple[bool, str]:
    if status != 206:
        return False, 'esperado 206 com Range, veio {}'.format(status)
    if not headers.get('content-range', '').startswith('bytes 0-1/'):
        return False, 'content-range inesperado: {!r}'.format(headers.get('content-range'))
    return True, ''


def run_checks(hostname: str, published: Dict[str, str], fetch: Fetch) -> List[Result]:
    base = 'https://' + hostname
    plan = [
        ('página inicial com cabeçalhos de segurança', '/', {}, _home),
        ('/robots.txt responde 200', '/robots.txt', {}, _expect_status(200)),
        ('caminho inexistente responde 404', '/nao-existe', {}, _expect_status(404)),
        ('/p/index.json exige login', '/p/index.json', {}, _blocked_without_login),
        ('/p/entrar sem login não libera o acesso', '/p/entrar?volta=', {}, _blocked_without_login),
    ]
    for key in sorted(published):
        if key.startswith('p/') and key != 'p/index.json':
            is_video = key.endswith('.mp4')
            plan.append(('{} (privado) exige login'.format(key), '/' + key,
                         RANGE_HEADERS if is_video else {}, _blocked_without_login))
    for key in sorted(published):
        if key.startswith('a/v/') and key.endswith('.mp4'):
            plan.append(('{} (aberto) aceita Range'.format(key), '/' + key, RANGE_HEADERS, _open_video))
        elif key.startswith('a/') and key.endswith('.json'):
            plan.append(('{} (aberto) acessível'.format(key), '/' + key, {}, _expect_status(200)))

    results = []  # type: List[Result]
    for description, path, headers, evaluate in plan:
        try:
            status, response_headers = fetch(base + path, dict(headers))
        except Exception as exc:
            results.append((False, description, str(exc)))
            continue
        ok, detail = evaluate(status, response_headers)
        results.append((ok, description, detail))
    return results
