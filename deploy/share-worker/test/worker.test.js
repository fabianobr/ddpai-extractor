import { test, before, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import worker, { KEY_RE, VOLTA_RE, _resetCaches } from '../src/worker.js';
import { SECURITY_HEADERS } from '../src/headers.js';
import { FakeBucket, fakeAssets } from './fakes.js';
import { makeKeyPair, signJwt } from './jwt-helpers.js';

const HOST = 'https://viagens.example.com';
const TEAM = 'example.cloudflareaccess.com';
const AUD = 'a'.repeat(64);
const OTHER_AUD = 'b'.repeat(64);
const CERTS_URL = `https://${TEAM}/cdn-cgi/access/certs`;
const SID = 'abcdefghijklmnopqrstuv'; // 22 chars
const SID2 = 'ABCDEFGHIJKLMNOPQRSTUV';
const NOW_S = () => Math.floor(Date.now() / 1000);

const INDEX_HTML =
  '<html><head><script src="x.js"></script><script>var a = 1;</script></head>' +
  '<body><script type="module">var b = 2;</script></body></html>';

const enc = (s) => new TextEncoder().encode(s);
const mp4 = new Uint8Array(1000).map((_, i) => i % 251);

let keys;
let realFetch;

before(async () => {
  keys = await makeKeyPair('k1');
});

beforeEach(() => {
  _resetCaches();
  realFetch = globalThis.fetch;
  globalThis.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input.url ?? String(input);
    if (url === CERTS_URL) return Response.json({ keys: [keys.jwk] });
    throw new Error(`unexpected fetch ${url}`);
  };
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

function makeEnv(overrides = {}) {
  const bucket = new FakeBucket({
    [`a/${SID}.json`]: enc('{"open":true}'),
    [`a/v/${SID}_front.mp4`]: mp4,
    'p/index.json': enc('{"entries":[]}'),
    [`p/${SID2}.json`]: enc('{"private":true}'),
  });
  const assets = fakeAssets({
    '/index.html': INDEX_HTML,
    '/trip-model.js': '//tm',
    '/video-sync.js': '//vs',
    '/share-mode.js': '//sm',
    '/share-config.js': 'window.SHARE_CONFIG = {"mode": "share"};',
    '/favicon.ico': 'ico',
    '/favicon.png': 'png',
  });
  return {
    ACCESS_TEAM_DOMAIN: TEAM,
    ACCESS_AUD: AUD,
    BUCKET: bucket,
    ASSETS: assets,
    ...overrides,
  };
}

async function token({ aud = [AUD], key = keys, kid = 'k1', iss = `https://${TEAM}`, exp } = {}) {
  return signJwt(key.privateKey, { alg: 'RS256', kid, typ: 'JWT' }, {
    iss,
    aud,
    exp: exp ?? NOW_S() + 600,
    nbf: NOW_S() - 10,
    email: 'amigo@example.com',
  });
}

async function call(path, { env, method = 'GET', headers = {}, jwt } = {}) {
  const h = { ...headers };
  if (jwt) h['Cf-Access-Jwt-Assertion'] = jwt;
  const request = new Request(HOST + path, { method, headers: h, redirect: 'manual' });
  const response = await worker.fetch(request, env || makeEnv(), {});
  for (const name of Object.keys(SECURITY_HEADERS)) {
    assert.equal(response.headers.get(name), SECURITY_HEADERS[name], `${path}: ${name}`);
  }
  const csp = response.headers.get('Content-Security-Policy');
  assert.ok(csp && csp.startsWith("default-src 'none'"), `${path}: CSP`);
  assert.ok(!csp.includes('undefined'), `${path}: CSP undefined`);
  return response;
}

test('KEY_RE and VOLTA_RE follow the contract', () => {
  assert.ok(KEY_RE.test(`a/${SID}.json`));
  assert.ok(KEY_RE.test(`p/v/${SID}_rear.mp4`));
  assert.ok(!KEY_RE.test(`x/${SID}.json`));
  assert.ok(!KEY_RE.test(`a/${SID}.json\n`));
  assert.ok(!KEY_RE.test('p/index.json')); // literal handled separately
  assert.ok(VOLTA_RE.test(`p-${SID}`));
  assert.ok(!VOLTA_RE.test(`p-${SID}x`));
});

test('GET / serves the index with a CSP carrying one hash per inline script', async () => {
  const res = await call('/');
  assert.equal(res.status, 200);
  assert.equal(await res.text(), INDEX_HTML);
  assert.equal(res.headers.get('Cache-Control'), 'no-cache');
  const csp = res.headers.get('Content-Security-Policy');
  assert.equal((csp.match(/'sha256-/g) || []).length, 2);
});

test('shell assets are served with no-cache', async () => {
  for (const path of ['/index.html', '/share-mode.js', '/share-config.js', '/trip-model.js',
    '/video-sync.js', '/favicon.ico', '/favicon.png']) {
    const res = await call(path);
    assert.equal(res.status, 200, path);
    assert.equal(res.headers.get('Cache-Control'), 'no-cache', path);
  }
});

test('HEAD on a shell asset has no body', async () => {
  const res = await call('/share-mode.js', { method: 'HEAD' });
  assert.equal(res.status, 200);
  assert.equal(await res.text(), '');
});

test('paths outside the allowlist are 404 with no-store', async () => {
  const paths = [
    '/web/index.html', '/manifest.json', '/a/', '/a/v/', `/A/${SID}.json`,
    '/a/%2e%2e/x', '/a/..%2fx', `//a/${SID}.json`, `/a/${SID}.json/`, '/a', '/index.html/',
    `/a/%41${SID.slice(1)}.json`, `/a/${SID}.JSON`,
  ];
  for (const path of paths) {
    const res = await call(path);
    assert.equal(res.status, 404, path);
    assert.equal(res.headers.get('Cache-Control'), 'no-store', path);
    assert.equal(await res.text(), 'Não encontrado.', path);
    assert.match(res.headers.get('Content-Type'), /^text\/plain; charset=utf-8$/, path);
  }
});

test('a missing object is 404', async () => {
  const res = await call(`/a/${SID2}.json`);
  assert.equal(res.status, 404);
  assert.equal(res.headers.get('Cache-Control'), 'no-store');
});

test('/p/../a/<SID>.json is normalised by URL to the open object', async () => {
  const env = makeEnv();
  const res = await call(`/p/../a/${SID}.json`, { env });
  // new URL() resolves the dot segments to /a/<SID>.json, so this is an ordinary open request
  // and it never reaches a p/ key (and never skips the /p/ auth for one).
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Cache-Control'), 'public, max-age=300');
  assert.deepEqual(env.BUCKET.calls.map((c) => c[1]).filter((k) => k.startsWith('p/')), []);
  const enc2 = await call(`/p/..%2fa/${SID}.json`, { env });
  assert.equal(enc2.status, 403);
  assert.deepEqual(env.BUCKET.calls.map((c) => c[1]).filter((k) => k.startsWith('p/')), []);
});

test('an open object ignores the query string and uses public cache and JSON type', async () => {
  const res = await call(`/a/${SID}.json?x=1`);
  assert.equal(res.status, 200);
  assert.equal(await res.text(), '{"open":true}');
  assert.equal(res.headers.get('Cache-Control'), 'public, max-age=300');
  assert.equal(res.headers.get('Content-Type'), 'application/json; charset=utf-8');
  assert.equal(res.headers.get('Accept-Ranges'), 'bytes');
});

test('HEAD on an open object has no body and the same headers', async () => {
  const res = await call(`/a/${SID}.json`, { method: 'HEAD' });
  assert.equal(res.status, 200);
  assert.equal(await res.text(), '');
  assert.equal(res.headers.get('Content-Length'), '13');
});

test('a Range on an open mp4 gives 206', async () => {
  const res = await call(`/a/v/${SID}_front.mp4`, { headers: { Range: 'bytes=10-19' } });
  assert.equal(res.status, 206);
  assert.equal(res.headers.get('Content-Range'), 'bytes 10-19/1000');
  assert.equal(res.headers.get('Content-Type'), 'video/mp4');
  assert.deepEqual(new Uint8Array(await res.arrayBuffer()), mp4.slice(10, 20));
});

test('an unsatisfiable Range on an open object is 416 with no-store', async () => {
  const res = await call(`/a/v/${SID}_front.mp4`, { headers: { Range: 'bytes=5000-' } });
  assert.equal(res.status, 416);
  assert.equal(res.headers.get('Content-Range'), 'bytes */1000');
  assert.equal(res.headers.get('Cache-Control'), 'no-store');
});

function setExpiry(env, value) {
  env.BUCKET.metadata[`a/${SID}.json`] = { 'expires-at': value };
}

function isoIn(seconds) {
  return new Date(Date.now() + seconds * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

const OPEN_TARGETS = [
  ['json', `/a/${SID}.json`],
  ['video', `/a/v/${SID}_front.mp4`],
];

test('open objects without expires-at metadata are served with the usual cache', async () => {
  for (const [kind, path] of OPEN_TARGETS) {
    for (const method of ['GET', 'HEAD']) {
      const res = await call(path, { method });
      assert.equal(res.status, 200, `${kind} ${method}`);
      assert.equal(res.headers.get('Cache-Control'), 'public, max-age=300', `${kind} ${method}`);
    }
  }
});

test('a future expires-at caps the cache at the seconds left', async () => {
  for (const [kind, path] of OPEN_TARGETS) {
    for (const method of ['GET', 'HEAD']) {
      const env = makeEnv();
      setExpiry(env, isoIn(100));
      const res = await call(path, { env, method });
      assert.equal(res.status, 200, `${kind} ${method}`);
      const match = /^public, max-age=(\d+)$/.exec(res.headers.get('Cache-Control'));
      assert.ok(match, `${kind} ${method}: ${res.headers.get('Cache-Control')}`);
      assert.ok(Number(match[1]) >= 98 && Number(match[1]) <= 100, `${kind} ${method}: ${match[1]}`);
    }
  }
});

test('a far-future expires-at never raises the cache above 300 s', async () => {
  const env = makeEnv();
  setExpiry(env, isoIn(86400));
  const res = await call(`/a/${SID}.json`, { env });
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Cache-Control'), 'public, max-age=300');
});

test('Range on a video before expiry is 206 with the capped cache', async () => {
  const env = makeEnv();
  setExpiry(env, isoIn(100));
  const res = await call(`/a/v/${SID}_front.mp4`, { env, headers: { Range: 'bytes=10-19' } });
  assert.equal(res.status, 206);
  assert.match(res.headers.get('Cache-Control'), /^public, max-age=(9[89]|100)$/);
  assert.deepEqual(new Uint8Array(await res.arrayBuffer()), mp4.slice(10, 20));
});

test('a valid future expires-at is echoed in X-Link-Expires-At on every success response', async () => {
  const when = isoIn(3600);
  for (const [kind, path] of OPEN_TARGETS) {
    for (const method of ['GET', 'HEAD']) {
      for (const headers of [{}, { Range: 'bytes=0-9' }]) {
        const env = makeEnv();
        setExpiry(env, when);
        const res = await call(path, { env, method, headers });
        const label = `${kind} ${method} ${JSON.stringify(headers)}`;
        assert.ok(res.status === 200 || res.status === 206, `${label}: ${res.status}`);
        assert.equal(res.headers.get('X-Link-Expires-At'), when, label);
      }
    }
  }
});

test('no X-Link-Expires-At without expiry metadata, nor on errors', async () => {
  for (const [kind, path] of OPEN_TARGETS) {
    const res = await call(path);
    assert.equal(res.status, 200, kind);
    assert.ok(!res.headers.has('X-Link-Expires-At'), kind);
  }
  const expired = makeEnv();
  setExpiry(expired, isoIn(-10));
  assert.ok(!(await call(`/a/${SID}.json`, { env: expired })).headers.has('X-Link-Expires-At'));
  const env = makeEnv();
  setExpiry(env, isoIn(3600));
  const unsatisfiable = await call(`/a/v/${SID}_front.mp4`, { env, headers: { Range: 'bytes=5000-' } });
  assert.equal(unsatisfiable.status, 416);
  assert.ok(!unsatisfiable.headers.has('X-Link-Expires-At'));
});

test('an expired link answers 410 for json and video, GET and HEAD, with or without Range', async () => {
  for (const when of [isoIn(-100), isoIn(-1), '2020-01-01T00:00:00Z']) {
    for (const [kind, path] of OPEN_TARGETS) {
      for (const method of ['GET', 'HEAD']) {
        for (const headers of [{}, { Range: 'bytes=0-9' }]) {
          const env = makeEnv();
          setExpiry(env, when);
          const res = await call(path, { env, method, headers });
          const label = `${when} ${kind} ${method} ${JSON.stringify(headers)}`;
          assert.equal(res.status, 410, label);
          assert.equal(await res.text(), method === 'HEAD' ? '' : 'Este link expirou.', label);
          assert.equal(res.headers.get('Cache-Control'), 'no-store', label);
          assert.equal(res.headers.get('Content-Type'), 'text/plain; charset=utf-8', label);
        }
      }
    }
  }
});

test('expires-at equal to now is already expired', async (t) => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-12-09T10:00:00Z') });
  const env = makeEnv();
  setExpiry(env, '2026-12-09T10:00:00Z');
  const res = await call(`/a/${SID}.json`, { env });
  assert.equal(res.status, 410);
  setExpiry(env, '2026-12-09T10:00:01Z');
  const ok = await call(`/a/${SID}.json`, { env });
  assert.equal(ok.status, 200);
  assert.equal(ok.headers.get('Cache-Control'), 'public, max-age=1');
});

test('a malformed expires-at fails closed with 410', async () => {
  for (const bad of ['2026-12-09', 'amanhã', '', '2026-12-09T10:00:00', '2099-12-09T10:00:00+00:00',
    '2099-12-09T10:00:00.000Z', '2099-13-45T10:00:00Z', ' 2099-12-09T10:00:00Z',
    '2099-02-30T00:00:00Z', '2099-12-09T24:00:00Z', '2099-04-31T10:00:00Z']) {
    for (const [kind, path] of OPEN_TARGETS) {
      const env = makeEnv();
      setExpiry(env, bad);
      const res = await call(path, { env });
      assert.equal(res.status, 410, `${JSON.stringify(bad)} ${kind}`);
      assert.equal(await res.text(), 'Este link expirou.');
      assert.equal(res.headers.get('Cache-Control'), 'no-store');
    }
  }
});

test('the expiry gate precedes conditional and range handling', async () => {
  const cases = [
    ['If-None-Match', { 'If-None-Match': `"etag-a/${SID}.json"` }],
    ['If-Range', { 'If-Range': `"etag-a/v/${SID}_front.mp4"`, Range: 'bytes=0-9' }],
    ['unsatisfiable Range', { Range: 'bytes=999999999-' }],
  ];
  for (const [label, headers] of cases) {
    for (const [kind, path] of OPEN_TARGETS) {
      const env = makeEnv();
      setExpiry(env, isoIn(-10));
      const res = await call(path, { env, headers });
      assert.equal(res.status, 410, `${label} ${kind}`);
      assert.equal(await res.text(), 'Este link expirou.', `${label} ${kind}`);
      assert.equal(res.headers.get('Cache-Control'), 'no-store', `${label} ${kind}`);
      assert.ok(!res.headers.has('Content-Range'), `${label} ${kind}`);
    }
  }
});

test('a video whose entry document is missing is 404', async () => {
  const env = makeEnv();
  delete env.BUCKET.objects[`a/${SID}.json`];
  for (const method of ['GET', 'HEAD']) {
    const res = await call(`/a/v/${SID}_front.mp4`, { env, method });
    assert.equal(res.status, 404, method);
    assert.equal(res.headers.get('Cache-Control'), 'no-store');
  }
});

test('private objects ignore expires-at metadata', async () => {
  const env = makeEnv();
  env.BUCKET.metadata[`p/${SID2}.json`] = { 'expires-at': '2020-01-01T00:00:00Z' };
  const res = await call(`/p/${SID2}.json`, { env, jwt: await token() });
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Cache-Control'), 'private, no-store');
});

test('other methods are 405 with Allow', async () => {
  for (const method of ['POST', 'PUT', 'DELETE']) {
    const res = await call('/', { method });
    assert.equal(res.status, 405, method);
    assert.equal(res.headers.get('Allow'), 'GET, HEAD');
    assert.equal(res.headers.get('Cache-Control'), 'no-store');
    assert.equal(await res.text(), 'Método não permitido.');
  }
});

test('OPTIONS is 405 with Allow: GET, HEAD', async () => {
  for (const path of ['/', `/a/${SID}.json`, '/p/index.json']) {
    const env = makeEnv();
    const res = await call(path, { env, method: 'OPTIONS' });
    assert.equal(res.status, 405, path);
    assert.equal(res.headers.get('Allow'), 'GET, HEAD', path);
    assert.deepEqual(env.BUCKET.calls, [], path);
  }
});

test('HEAD /p/index.json without a token is 403 and never touches the bucket', async () => {
  const env = makeEnv();
  const res = await call('/p/index.json', { env, method: 'HEAD' });
  assert.equal(res.status, 403);
  assert.equal(res.headers.get('Cache-Control'), 'private, no-store');
  assert.deepEqual(env.BUCKET.calls, []);
});

test('/robots.txt is generated by the Worker', async () => {
  const res = await call('/robots.txt');
  assert.equal(res.status, 200);
  assert.equal(await res.text(), 'User-agent: *\nDisallow: /\n');
  assert.equal(res.headers.get('Content-Type'), 'text/plain; charset=utf-8');
  assert.equal(res.headers.get('Cache-Control'), 'no-cache');
});

test('/p/ without a token is 403 and never touches the bucket', async () => {
  for (const path of ['/p/index.json', `/p/${SID2}.json`, '/p/entrar', '/p/', '/p/nada']) {
    const env = makeEnv();
    const res = await call(path, { env });
    assert.equal(res.status, 403, path);
    assert.equal(res.headers.get('Cache-Control'), 'private, no-store', path);
    assert.equal(await res.text(), 'Acesso negado.', path);
    assert.deepEqual(env.BUCKET.calls, [], path);
  }
});

test('/p/ with a forged or invalid token is 403 and never touches the bucket', async () => {
  const other = await makeKeyPair('k1');
  const bad = [
    await token({ key: other }),
    await token({ aud: [OTHER_AUD] }),
    await token({ iss: 'https://evil.cloudflareaccess.com' }),
    await token({ exp: NOW_S() - 3600 }),
    await token({ kid: 'unknown' }),
    'not.a.jwt',
    'abc',
  ];
  for (const jwt of bad) {
    const env = makeEnv();
    const res = await call('/p/index.json', { env, jwt });
    assert.equal(res.status, 403);
    assert.deepEqual(env.BUCKET.calls, []);
  }
});

test('/p/index.json with a valid token is 200 private', async () => {
  const env = makeEnv();
  const res = await call('/p/index.json', { env, jwt: await token() });
  assert.equal(res.status, 200);
  assert.equal(await res.text(), '{"entries":[]}');
  assert.equal(res.headers.get('Cache-Control'), 'private, no-store');
  assert.equal(res.headers.get('Content-Type'), 'application/json; charset=utf-8');
});

test('/p/<SID>.json with a valid token is 200; other keys under /p/ are 404 private', async () => {
  const env = makeEnv();
  const jwt = await token();
  const ok = await call(`/p/${SID2}.json`, { env, jwt });
  assert.equal(ok.status, 200);
  const missing = await call(`/p/${SID}.json`, { env, jwt });
  assert.equal(missing.status, 404);
  assert.equal(missing.headers.get('Cache-Control'), 'private, no-store');
  const bad = await call('/p/outro.json', { env, jwt });
  assert.equal(bad.status, 404);
  assert.equal(bad.headers.get('Cache-Control'), 'private, no-store');
});

test('a private mp4 Range with a valid token is 206 and private', async () => {
  const env = makeEnv();
  env.BUCKET.objects[`p/v/${SID2}_rear.mp4`] = mp4;
  const res = await call(`/p/v/${SID2}_rear.mp4`, {
    env, jwt: await token(), headers: { Range: 'bytes=0-9' },
  });
  assert.equal(res.status, 206);
  assert.equal(res.headers.get('Cache-Control'), 'private, no-store');
});

test('a token for another aud on /p/<SID>.json is 403', async () => {
  const env = makeEnv();
  const res = await call(`/p/${SID2}.json`, { env, jwt: await token({ aud: [OTHER_AUD] }) });
  assert.equal(res.status, 403);
  assert.deepEqual(env.BUCKET.calls, []);
});

test('with placeholder or missing Access settings every /p/ route is 403', async () => {
  const jwt = await token();
  const envs = [
    { ACCESS_AUD: 'AUD_PLACEHOLDER' },
    { ACCESS_TEAM_DOMAIN: 'example.com' },
    { ACCESS_AUD: undefined },
    { ACCESS_TEAM_DOMAIN: undefined },
  ];
  for (const overrides of envs) {
    for (const path of ['/p/index.json', '/p/entrar', `/p/entrar?volta=p-${SID}`, `/p/${SID2}.json`]) {
      const env = makeEnv(overrides);
      const res = await call(path, { env, jwt });
      assert.equal(res.status, 403, path);
      assert.equal(res.headers.get('Cache-Control'), 'private, no-store', path);
      assert.deepEqual(env.BUCKET.calls, [], path);
    }
  }
});

test('/p/entrar redirects to a validated fragment', async () => {
  const jwt = await token();
  const ok = await call(`/p/entrar?volta=p-${SID}`, { jwt });
  assert.equal(ok.status, 302);
  assert.equal(ok.headers.get('Location'), `/#p-${SID}`);
  assert.equal(ok.headers.get('Cache-Control'), 'private, no-store');

  const open = await call(`/p/entrar?volta=a-${SID}`, { jwt });
  assert.equal(open.headers.get('Location'), `/#a-${SID}`);

  for (const q of ['?volta=https://evil', `?volta=p-${SID}x`, '?volta=', '', `?volta=p-${SID}%0d%0aX:y`,
    `?volta=x-${SID}`, `?outro=p-${SID}`]) {
    const res = await call(`/p/entrar${q}`, { jwt });
    assert.equal(res.status, 302, q);
    assert.equal(res.headers.get('Location'), '/', q);
  }
});

test('/p/entrar without a token is 403', async () => {
  const res = await call(`/p/entrar?volta=p-${SID}`);
  assert.equal(res.status, 403);
  assert.equal(res.headers.get('Location'), null);
});

test('an unexpected error becomes a 500 with security headers and no-store', async (t) => {
  const spy = t.mock.method(console, 'error', () => {});
  const env = makeEnv();
  env.BUCKET.head = async () => {
    throw new Error('boom');
  };
  const res = await call(`/a/${SID}.json`, { env });
  assert.equal(res.status, 500);
  assert.equal(await res.text(), 'Erro interno.');
  assert.equal(res.headers.get('Content-Type'), 'text/plain; charset=utf-8');
  assert.equal(res.headers.get('Cache-Control'), 'no-store');
  assert.ok(spy.mock.callCount() >= 1);
});

test('when the index cannot be read the CSP has no inline tokens and is not cached', async (t) => {
  const spy = t.mock.method(console, 'error', () => {});
  const env = makeEnv({ ASSETS: fakeAssets({}) });
  const res = await call('/robots.txt', { env });
  assert.equal(res.status, 200);
  assert.ok(!res.headers.get('Content-Security-Policy').includes("'sha256-"));
  assert.ok(spy.mock.callCount() >= 1);

  // Assets back: the failure was not cached, so the hashes show up now.
  const again = await call('/robots.txt', { env: makeEnv() });
  assert.equal((again.headers.get('Content-Security-Policy').match(/'sha256-/g) || []).length, 2);
});

test('the inline hashes are computed once per isolate', async () => {
  let fetches = 0;
  const env = makeEnv();
  const inner = env.ASSETS;
  env.ASSETS = {
    async fetch(request) {
      if (new URL(request.url).pathname === '/index.html') fetches += 1;
      return inner.fetch(request);
    },
  };
  await call('/robots.txt', { env });
  await call('/robots.txt', { env });
  await call(`/a/${SID}.json`, { env });
  assert.equal(fetches, 1);
});

test('a shell path the ASSETS binding does not have is the uniform 404', async () => {
  const env = makeEnv({
    ASSETS: fakeAssets({
      '/index.html': INDEX_HTML,
      '/trip-model.js': '//tm',
      '/video-sync.js': '//vs',
      '/share-mode.js': '//sm',
      '/share-config.js': 'window.SHARE_CONFIG = {"mode": "share"};',
      '/favicon.ico': 'ico',
    }),
  });
  for (const method of ['GET', 'HEAD']) {
    const res = await call('/favicon.png', { env, method });
    assert.equal(res.status, 404);
    assert.equal(res.headers.get('Cache-Control'), 'no-store');
    assert.equal(res.headers.get('Content-Type'), 'text/plain; charset=utf-8');
    assert.equal(await res.text(), method === 'HEAD' ? '' : 'Não encontrado.');
  }
});
