"""Live checks of the published site (`share conferir`): security headers, private objects
blocked without login, open objects reachable. Plain GET requests, no credentials."""
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

TIMEOUT_S = 15
MAX_BODY = 64 * 1024
USER_AGENT = 'ddpai-share-check'
RANGE_HEADERS = {'Range': 'bytes=0-1'}
LOGIN_REDIRECT_STATUSES = (302, 303)
ACCESS_HOST_SUFFIX = '.cloudflareaccess.com'
ACCESS_PATH_PART = '/cdn-cgi/access/'
SHARE_MODE_MARKER = '"mode": "share"'
EXPIRY_HEADER = 'x-link-expires-at'

Fetch = Callable[[str, Dict[str, str]], Tuple[int, Dict[str, str], bytes]]
Result = Tuple[bool, str, str]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: a redirect is itself the answer being checked."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_fetch(url: str, headers: Dict[str, str]) -> Tuple[int, Dict[str, str], bytes]:
    """GET without following redirects; returns (status, lower-cased headers, first 64 KiB of the body)."""
    request_headers = {'User-Agent': USER_AGENT}
    request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers, method='GET')
    opener = urllib.request.build_opener(NoRedirect())
    try:
        response = opener.open(request, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, b''
        finally:
            exc.close()
    with response:
        body = response.read(MAX_BODY)
        return response.status, {k.lower(): v for k, v in response.headers.items()}, body


def _redirect_goes_to_login(location: str, hostname: str) -> bool:
    """The Access login host, or the checked site itself serving the Access path."""
    parsed = urllib.parse.urlparse(location)
    host = (parsed.hostname or '').lower()
    if host.endswith(ACCESS_HOST_SUFFIX):
        return True
    same_origin = host in ('', hostname.lower())
    return same_origin and ACCESS_PATH_PART in parsed.path


def _blocked_without_login(status: int, headers: Dict[str, str], body: bytes,
                           hostname: str) -> Tuple[bool, str]:
    """Only the Access login redirect counts: the Worker's own 401/403 means no Access app covers /p."""
    if status in (401, 403):
        return False, ('veio {} do Worker, não o login do Cloudflare Access: '
                       'o aplicativo Access não cobre /p'.format(status))
    if status not in LOGIN_REDIRECT_STATUSES:
        return False, 'esperado 302 ou 303 para o login do Access, veio {}'.format(status)
    location = headers.get('location')
    if not location:
        return False, 'redirecionamento {} sem cabeçalho location'.format(status)
    if not _redirect_goes_to_login(location, hostname):
        return False, 'redirecionou para {}, não para o login'.format(location)
    return True, ''


def _expect_status(expected: int):
    def evaluate(status: int, headers: Dict[str, str], body: bytes, hostname: str) -> Tuple[bool, str]:
        if status != expected:
            return False, 'esperado {}, veio {}'.format(expected, status)
        return True, ''
    return evaluate


def _share_config(status: int, headers: Dict[str, str], body: bytes, hostname: str) -> Tuple[bool, str]:
    if status != 200:
        return False, 'esperado 200, veio {}'.format(status)
    if SHARE_MODE_MARKER not in body.decode('utf-8', 'replace'):
        return False, 'o conteúdo não define o modo de compartilhamento ({})'.format(SHARE_MODE_MARKER)
    return True, ''


def _home(status: int, headers: Dict[str, str], body: bytes, hostname: str) -> Tuple[bool, str]:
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


def _expired_blocked(status: int, headers: Dict[str, str], body: bytes, hostname: str) -> Tuple[bool, str]:
    if status not in (404, 410):
        return False, 'esperado 410 (ou 404), veio {}: o link expirado ainda responde'.format(status)
    return True, ''


def _open_video(status: int, headers: Dict[str, str], body: bytes, hostname: str) -> Tuple[bool, str]:
    if status != 206:
        return False, 'esperado 206 com Range, veio {}'.format(status)
    if not headers.get('content-range', '').startswith('bytes 0-1/'):
        return False, 'content-range inesperado: {!r}'.format(headers.get('content-range'))
    return True, ''


def _open_json_with_expiry(expected: Optional[str]):
    """200 and the X-Link-Expires-At header equal to the manifest's expiry (None = no header at all)."""
    def evaluate(status: int, headers: Dict[str, str], body: bytes, hostname: str) -> Tuple[bool, str]:
        if status != 200:
            return False, 'esperado 200, veio {}'.format(status)
        site = next((v for k, v in headers.items() if k.lower() == EXPIRY_HEADER), None)
        if site != expected:
            return False, 'validade no site difere do manifesto (site: {}, manifesto: {})'.format(
                site if site is not None else 'ausente', expected if expected is not None else 'sem prazo')
        return True, ''
    return evaluate


def run_checks(hostname: str, published: Dict[str, str], fetch: Fetch,
               expired_keys: FrozenSet[str] = frozenset(),
               expected_expiry: Optional[Dict[str, Optional[str]]] = None) -> List[Result]:
    base = 'https://' + hostname
    expected_expiry = expected_expiry or {}
    plan = [
        ('página inicial com cabeçalhos de segurança', '/', {}, _home),
        ('/share-config.js ativa o modo de compartilhamento', '/share-config.js', {}, _share_config),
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
        if key.startswith('a/') and key in expired_keys:
            is_video = key.endswith('.mp4')
            plan.append(('{} (aberto, expirado) bloqueado'.format(key), '/' + key,
                         RANGE_HEADERS if is_video else {}, _expired_blocked))
        elif key.startswith('a/v/') and key.endswith('.mp4'):
            plan.append(('{} (aberto) aceita Range'.format(key), '/' + key, RANGE_HEADERS, _open_video))
        elif key.startswith('a/') and key.endswith('.json'):
            evaluate = _open_json_with_expiry(expected_expiry[key]) if key in expected_expiry else _expect_status(200)
            plan.append(('{} (aberto) acessível'.format(key), '/' + key, {}, evaluate))

    results = []  # type: List[Result]
    for description, path, headers, evaluate in plan:
        try:
            status, response_headers, body = fetch(base + path, dict(headers))
        except Exception as exc:
            results.append((False, description, str(exc) or type(exc).__name__))
            continue
        ok, detail = evaluate(status, response_headers, body, hostname)
        results.append((ok, description, detail))
    return results
