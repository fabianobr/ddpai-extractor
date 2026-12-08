import unittest
import urllib.error
import urllib.request

from src.sharing import check

HOST = 'share.example.net'
BASE = 'https://' + HOST
SID_A = 'A' * 22
SID_P = 'P' * 22
OTHER = 'O' * 22
RANGE = {'Range': 'bytes=0-1'}

PUBLISHED = {
    'a/{}.json'.format(SID_A): 'd1',
    'a/v/{}_front.mp4'.format(SID_A): 'd2',
    'p/{}.json'.format(SID_P): 'd3',
    'p/v/{}_rear.mp4'.format(SID_P): 'd4',
    'p/index.json': 'd5',
}

GOOD_HEADERS = {
    'content-security-policy': "default-src 'self'; frame-ancestors 'none'",
    'x-robots-tag': 'noindex, nofollow',
    'strict-transport-security': 'max-age=31536000',
    'x-content-type-options': 'nosniff',
}
SHARE_CONFIG_BODY = b'window.SHARE_CONFIG = {"mode": "share"};\n'
LOGIN = (302, {'location': 'https://team.cloudflareaccess.com/cdn-cgi/access/login/share.example.net?x=1'})


def good_responses():
    return {
        (BASE + '/', ()): (200, dict(GOOD_HEADERS)),
        (BASE + '/share-config.js', ()): (200, {}, SHARE_CONFIG_BODY),
        (BASE + '/robots.txt', ()): (200, {}),
        (BASE + '/nao-existe', ()): (404, {}),
        (BASE + '/p/index.json', ()): LOGIN,
        (BASE + '/p/entrar?volta=', ()): LOGIN,
        (BASE + '/p/{}.json'.format(SID_P), ()): LOGIN,
        (BASE + '/p/v/{}_rear.mp4'.format(SID_P), tuple(RANGE.items())): LOGIN,
        (BASE + '/a/{}.json'.format(SID_A), ()): (200, {}),
        (BASE + '/a/v/{}_front.mp4'.format(SID_A), tuple(RANGE.items())):
            (206, {'content-range': 'bytes 0-1/1000'}),
    }


class FakeFetch:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        value = self.responses[(url, tuple(sorted(headers.items())))]
        if isinstance(value, Exception):
            raise value
        status, response_headers = value[0], value[1]
        body = value[2] if len(value) > 2 else b''
        return status, response_headers, body


def run(responses, published=None, expired_keys=frozenset(), expected_expiry=None):
    fetch = FakeFetch(responses)
    kwargs = {} if expected_expiry is None else {'expected_expiry': expected_expiry}
    results = check.run_checks(HOST, PUBLISHED if published is None else published, fetch,
                               expired_keys=expired_keys, **kwargs)
    return results, fetch


class RunChecksTest(unittest.TestCase):
    def test_all_ok(self):
        results, fetch = run(good_responses())
        self.assertEqual(len(results), 10)
        self.assertTrue(all(ok for ok, _, _ in results), results)
        self.assertEqual(len(fetch.calls), 10)
        for url, headers in fetch.calls:
            self.assertTrue(url.startswith(BASE))
            self.assertIn(headers, ({}, RANGE))

    def test_expired_open_keys_must_answer_410_or_404(self):
        expired = frozenset(['a/{}.json'.format(SID_A), 'a/v/{}_front.mp4'.format(SID_A)])
        json_url = (BASE + '/a/{}.json'.format(SID_A), ())
        video_url = (BASE + '/a/v/{}_front.mp4'.format(SID_A), tuple(RANGE.items()))
        for json_status, video_status in ((410, 410), (404, 410), (410, 404)):
            responses = good_responses()
            responses[json_url] = (json_status, {})
            responses[video_url] = (video_status, {})
            results, _ = run(responses, expired_keys=expired)
            self.assertTrue(all(ok for ok, _, _ in results), results)
            labels = [d for _, d, _ in results]
            self.assertIn('a/{}.json (aberto, expirado) bloqueado'.format(SID_A), labels)
            self.assertIn('a/v/{}_front.mp4 (aberto, expirado) bloqueado'.format(SID_A), labels)
            self.assertNotIn('a/{}.json (aberto) acessível'.format(SID_A), labels)

    def test_expired_open_key_still_served_is_failure(self):
        expired = frozenset(['a/{}.json'.format(SID_A)])
        results, _ = run(good_responses(), expired_keys=expired)  # json still answers 200
        failed = [r for r in results if not r[0]]
        self.assertEqual(len(failed), 1)
        self.assertIn('expirado', failed[0][1])
        self.assertIn('200', failed[0][2])

    def test_expired_keys_do_not_change_other_checks(self):
        results, _ = run(good_responses(), expired_keys=frozenset(['a/{}.json'.format(OTHER)]))
        self.assertEqual(len(results), 10)
        self.assertTrue(all(ok for ok, _, _ in results), results)

    def test_expiry_header_must_match_the_manifest(self):
        key = 'a/{}.json'.format(SID_A)
        stamp = '2026-12-09T15:00:00Z'
        url = BASE + '/' + key
        for header, ok in ((stamp, True), (None, False), ('2030-01-01T00:00:00Z', False)):
            responses = good_responses()
            responses[(url, ())] = (200, {} if header is None else {'X-Link-Expires-At': header})
            results, _ = run(responses, expected_expiry={key: stamp})
            by_desc = {d: (o, det) for o, d, det in results}
            passed, detail = by_desc['{} (aberto) acessível'.format(key)]
            self.assertEqual(passed, ok, header)
            if not ok:
                self.assertIn('validade no site difere do manifesto (site: {}, manifesto: {})'.format(
                    header or 'ausente', stamp), detail)

    def test_open_entry_without_expiry_must_not_carry_the_header(self):
        key = 'a/{}.json'.format(SID_A)
        url = BASE + '/' + key
        responses = good_responses()
        results, _ = run(responses, expected_expiry={key: None})
        self.assertTrue(all(ok for ok, _, _ in results), results)
        responses[(url, ())] = (200, {'x-link-expires-at': '2026-12-09T15:00:00Z'})
        results, _ = run(responses, expected_expiry={key: None})
        failed = [(d, det) for ok, d, det in results if not ok]
        self.assertEqual(len(failed), 1)
        self.assertIn('site: 2026-12-09T15:00:00Z, manifesto: sem prazo', failed[0][1])

    def test_keys_absent_from_expected_expiry_are_not_checked(self):
        key = 'a/{}.json'.format(SID_A)
        responses = good_responses()
        responses[(BASE + '/' + key, ())] = (200, {'X-Link-Expires-At': 'anything'})
        results, _ = run(responses, expected_expiry={})
        self.assertTrue(all(ok for ok, _, _ in results), results)
        results, _ = run(responses)
        self.assertTrue(all(ok for ok, _, _ in results), results)

    def test_expired_key_is_not_subject_to_the_expiry_header_check(self):
        key = 'a/{}.json'.format(SID_A)
        responses = good_responses()
        responses[(BASE + '/' + key, ())] = (410, {})
        results, _ = run(responses, expired_keys=frozenset([key]), expected_expiry={key: '2026-12-09T15:00:00Z'})
        self.assertTrue(all(ok for ok, _, _ in results), results)

    def test_order_of_checks(self):
        _, fetch = run(good_responses())
        urls = [u[len(BASE):] for u, _ in fetch.calls]
        self.assertEqual(urls[:6], ['/', '/share-config.js', '/robots.txt', '/nao-existe', '/p/index.json',
                                    '/p/entrar?volta='])

    def test_private_200_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/p/v/{}_rear.mp4'.format(SID_P), tuple(RANGE.items()))] = (200, {})
        results, _ = run(responses)
        failed = [r for r in results if not r[0]]
        self.assertEqual(len(failed), 1)
        self.assertIn('200', failed[0][2])

    def test_worker_403_on_private_means_access_missing(self):
        for status in (401, 403):
            responses = good_responses()
            responses[(BASE + '/p/index.json', ())] = (status, {})
            results, _ = run(responses)
            failed = [r for r in results if not r[0]]
            self.assertEqual(len(failed), 1, status)
            self.assertIn('/p/index.json', failed[0][1])
            self.assertIn(str(status), failed[0][2])
            self.assertIn('Worker', failed[0][2])
            self.assertIn('Access', failed[0][2])

    def test_worker_403_on_private_key_and_entrar_is_failure(self):
        for url, headers in ((BASE + '/p/{}.json'.format(SID_P), ()),
                             (BASE + '/p/v/{}_rear.mp4'.format(SID_P), tuple(RANGE.items())),
                             (BASE + '/p/entrar?volta=', ())):
            responses = good_responses()
            responses[(url, headers)] = (403, {})
            results, _ = run(responses)
            failed = [r for r in results if not r[0]]
            self.assertEqual(len(failed), 1, url)
            self.assertIn('Access', failed[0][2])

    def test_redirect_elsewhere_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (302, {'location': 'https://evil.example/'})
        results, _ = run(responses)
        failed = [r for r in results if not r[0]]
        self.assertEqual(len(failed), 1)
        self.assertIn('evil.example', failed[0][2])

    def test_redirect_without_location_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (302, {})
        results, _ = run(responses)
        self.assertEqual(len([r for r in results if not r[0]]), 1)

    def test_redirect_to_access_path_is_ok(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (303, {'location': '/cdn-cgi/access/login/x'})
        results, _ = run(responses)
        self.assertTrue(all(ok for ok, _, _ in results), results)

    def test_redirect_to_foreign_host_with_access_path_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (302, {'location': 'https://evil.example/cdn-cgi/access/login'})
        results, _ = run(responses)
        failed = [r for r in results if not r[0]]
        self.assertEqual(len(failed), 1)
        self.assertIn('evil.example', failed[0][2])

    def test_redirect_to_lookalike_access_host_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (302, {'location': 'https://evilcloudflareaccess.com/x'})
        results, _ = run(responses)
        self.assertEqual(len([r for r in results if not r[0]]), 1)

    def test_redirect_relative_access_path_is_ok(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (302, {'location': '/cdn-cgi/access/login?x'})
        results, _ = run(responses)
        self.assertTrue(all(ok for ok, _, _ in results), results)

    def test_redirect_same_host_access_path_is_ok(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (302, {'location': BASE + '/cdn-cgi/access/login'})
        results, _ = run(responses)
        self.assertTrue(all(ok for ok, _, _ in results), results)

    def test_redirect_relative_other_path_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/p/index.json', ())] = (302, {'location': '/outro'})
        results, _ = run(responses)
        self.assertEqual(len([r for r in results if not r[0]]), 1)

    def test_error_without_message_reports_exception_type(self):
        responses = good_responses()
        responses[(BASE + '/robots.txt', ())] = TimeoutError()
        results, _ = run(responses)
        failed = [r for r in results if not r[0]]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0][2], 'TimeoutError')

    def test_share_config_not_share_mode_is_failure(self):
        for status, body in ((200, b'window.SHARE_CONFIG = null;'), (404, SHARE_CONFIG_BODY)):
            responses = good_responses()
            responses[(BASE + '/share-config.js', ())] = (status, {}, body)
            results, _ = run(responses)
            failed = [r for r in results if not r[0]]
            self.assertEqual(len(failed), 1, (status, body))
            self.assertIn('share-config', failed[0][1])

    def test_network_error_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/robots.txt', ())] = urllib.error.URLError('sem rede')
        results, _ = run(responses)
        failed = [r for r in results if not r[0]]
        self.assertEqual(len(failed), 1)
        self.assertIn('robots', failed[0][1])
        self.assertIn('sem rede', failed[0][2])

    def test_missing_security_header_is_failure(self):
        for header in GOOD_HEADERS:
            responses = good_responses()
            headers = dict(GOOD_HEADERS)
            del headers[header]
            responses[(BASE + '/', ())] = (200, headers)
            results, _ = run(responses)
            failed = [r for r in results if not r[0]]
            self.assertEqual(len(failed), 1, header)
            self.assertIn(header, failed[0][2])

    def test_wrong_header_value_is_failure(self):
        responses = good_responses()
        headers = dict(GOOD_HEADERS, **{'x-content-type-options': 'sniff'})
        responses[(BASE + '/', ())] = (200, headers)
        results, _ = run(responses)
        self.assertEqual(len([r for r in results if not r[0]]), 1)

    def test_open_video_without_range_support_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/a/v/{}_front.mp4'.format(SID_A), tuple(RANGE.items()))] = (
            200, {'content-range': 'bytes 0-1/1000'})
        results, _ = run(responses)
        failed = [r for r in results if not r[0]]
        self.assertEqual(len(failed), 1)
        self.assertIn('200', failed[0][2])

    def test_open_video_bad_content_range_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/a/v/{}_front.mp4'.format(SID_A), tuple(RANGE.items()))] = (
            206, {'content-range': 'bytes 5-9/1000'})
        results, _ = run(responses)
        self.assertEqual(len([r for r in results if not r[0]]), 1)

    def test_open_json_not_200_is_failure(self):
        responses = good_responses()
        responses[(BASE + '/a/{}.json'.format(SID_A), ())] = (404, {})
        results, _ = run(responses)
        self.assertEqual(len([r for r in results if not r[0]]), 1)

    def test_nothing_published_only_runs_base_checks(self):
        results, _ = run(good_responses(), published={})
        self.assertEqual(len(results), 6)


class NoRedirectHandlerTest(unittest.TestCase):
    def test_no_redirect_following(self):
        handler = check.NoRedirect()
        req = urllib.request.Request(BASE + '/')
        self.assertIsNone(handler.redirect_request(req, None, 302, 'Found', {}, 'https://elsewhere.example/'))

    def test_http_fetch_uses_no_redirect_opener(self):
        built = []
        closed = []

        class FakeOpener:
            def open(self, req, timeout=None):
                error = urllib.error.HTTPError(req.full_url, 302, 'Found', {'Location': '/x', 'X-A': 'B'}, None)
                closed.append(error)
                error.close = lambda: closed.append('closed')
                raise error

        def fake_build(*handlers):
            built.extend(handlers)
            return FakeOpener()

        original = check.urllib.request.build_opener
        check.urllib.request.build_opener = fake_build
        try:
            status, headers, body = check.http_fetch(BASE + '/', {})
        finally:
            check.urllib.request.build_opener = original
        self.assertEqual(status, 302)
        self.assertEqual(body, b'')
        self.assertIn('closed', closed)
        self.assertEqual(headers['location'], '/x')
        self.assertEqual(headers['x-a'], 'B')
        self.assertTrue(any(isinstance(h, check.NoRedirect) for h in built))


if __name__ == '__main__':
    unittest.main()
