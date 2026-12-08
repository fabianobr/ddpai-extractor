import { test, beforeEach, before } from 'node:test';
import assert from 'node:assert/strict';
import { configOk, verifyAccess, _resetJwksCache } from '../src/access.js';
import { makeKeyPair, signJwt, b64url } from './jwt-helpers.js';

const TEAM = 'example.cloudflareaccess.com';
const AUD = 'a'.repeat(64);
const ENV = { ACCESS_TEAM_DOMAIN: TEAM, ACCESS_AUD: AUD };
const NOW = 1_800_000_000_000;
const URL_ = 'https://viagens.example.com/p/index.json';

let main;
let other;

before(async () => {
  main = await makeKeyPair('k1');
  other = await makeKeyPair('k1'); // same kid, different key
});

beforeEach(() => _resetJwksCache());

function payload(overrides = {}, now = NOW) {
  return {
    iss: 'https://' + TEAM,
    aud: [AUD],
    exp: now / 1000 + 600,
    nbf: now / 1000 - 10,
    email: 'amigo@example.com',
    ...overrides,
  };
}

function req(token) {
  const headers = token === undefined ? {} : { 'Cf-Access-Jwt-Assertion': token };
  return new Request(URL_, { headers });
}

function jwks(keys = [main.jwk]) {
  const f = async () => {
    f.calls += 1;
    return { keys };
  };
  f.calls = 0;
  return f;
}

async function run(token, { env = ENV, now = NOW, fetchJwks = jwks() } = {}) {
  const result = await verifyAccess(req(token), env, { now, fetchJwks });
  return { result, fetchJwks };
}

async function good(overrides, key = main, header = { alg: 'RS256', kid: 'k1', typ: 'JWT' }) {
  return signJwt(key.privateKey, header, payload(overrides));
}

test('configOk accepts valid settings only', () => {
  assert.equal(configOk(ENV), true);
  assert.equal(configOk({ ACCESS_TEAM_DOMAIN: TEAM, ACCESS_AUD: 'AUD_PLACEHOLDER' }), false);
  assert.equal(configOk({ ACCESS_TEAM_DOMAIN: 'example.com', ACCESS_AUD: AUD }), false);
  assert.equal(configOk({ ACCESS_AUD: AUD }), false);
  assert.equal(configOk({ ACCESS_TEAM_DOMAIN: TEAM }), false);
  assert.equal(configOk({ ACCESS_TEAM_DOMAIN: TEAM, ACCESS_AUD: 'A'.repeat(64) }), false);
  assert.equal(configOk({ ACCESS_TEAM_DOMAIN: 'x.cloudflareaccess.com.evil.com', ACCESS_AUD: AUD }), false);
  assert.equal(configOk({ ACCESS_TEAM_DOMAIN: TEAM, ACCESS_AUD: AUD + '\n' }), false);
  assert.equal(configOk({ ACCESS_TEAM_DOMAIN: 5, ACCESS_AUD: AUD }), false);
  assert.equal(configOk(undefined), false);
  assert.equal(configOk(null), false);
});

test('a valid token is accepted with its email', async () => {
  const { result } = await run(await good());
  assert.deepEqual(result, { ok: true, email: 'amigo@example.com' });
});

test('aud as a plain string is accepted', async () => {
  const { result } = await run(await good({ aud: AUD }));
  assert.equal(result.ok, true);
});

test('email is null when the payload has none', async () => {
  const { result } = await run(await good({ email: undefined }));
  assert.deepEqual(result, { ok: true, email: null });
});

test('no header is missing', async () => {
  const { result } = await run(undefined);
  assert.deepEqual(result, { ok: false, reason: 'missing' });
  assert.deepEqual((await run('')).result, { ok: false, reason: 'missing' });
});

test('garbage is malformed', async () => {
  assert.deepEqual((await run('abc')).result, { ok: false, reason: 'malformed' });
  assert.deepEqual((await run('a.b.c')).result, { ok: false, reason: 'malformed' });
  assert.deepEqual((await run('!!!.@@@.###')).result, { ok: false, reason: 'malformed' });
});

test('wrong number of parts is malformed', async () => {
  const t = await good();
  assert.deepEqual((await run(t + '.AAAA')).result, { ok: false, reason: 'malformed' });
  assert.deepEqual((await run(t.split('.').slice(0, 2).join('.'))).result, { ok: false, reason: 'malformed' });
});

test('alg none with an empty signature is rejected as alg', async () => {
  const enc = (o) => b64url(new TextEncoder().encode(JSON.stringify(o)));
  const t = `${enc({ alg: 'none', kid: 'k1' })}.${enc(payload())}.`;
  const { result, fetchJwks } = await run(t);
  assert.deepEqual(result, { ok: false, reason: 'alg' });
  assert.equal(fetchJwks.calls, 0);
});

test('alg none without kid is still alg', async () => {
  const enc = (o) => b64url(new TextEncoder().encode(JSON.stringify(o)));
  const t = `${enc({ alg: 'none' })}.${enc(payload())}.`;
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'alg' });
});

test('alg HS256 is rejected as alg', async () => {
  const t = await good({}, main, { alg: 'HS256', kid: 'k1' });
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'alg' });
});

test('alg is case sensitive', async () => {
  const t = await good({}, main, { alg: 'rs256', kid: 'k1' });
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'alg' });
});

test('RS256 with an empty signature is malformed', async () => {
  const t = (await good()).split('.').slice(0, 2).join('.') + '.';
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'malformed' });
});

test('non-object header or payload is malformed', async () => {
  for (const h of ['[]', '"x"', 'null', '5', 'not json']) {
    const t = await signJwt(main.privateKey, h, payload());
    assert.deepEqual((await run(t)).result, { ok: false, reason: 'malformed' }, h);
  }
  for (const p of ['[]', '"x"', 'null', '5', 'not json']) {
    const t = await signJwt(main.privateKey, { alg: 'RS256', kid: 'k1' }, p);
    assert.deepEqual((await run(t)).result, { ok: false, reason: 'malformed' }, p);
  }
});

test('missing kid or non-string alg is malformed', async () => {
  let t = await signJwt(main.privateKey, { alg: 'RS256' }, payload());
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'malformed' });
  t = await signJwt(main.privateKey, { alg: 'RS256', kid: 7 }, payload());
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'malformed' });
  t = await signJwt(main.privateKey, { alg: 5, kid: 'k1' }, payload());
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'malformed' });
  t = await signJwt(main.privateKey, { kid: 'k1' }, payload());
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'malformed' });
});

test('unknown kid is rejected and refetches at most once per 60 s', async () => {
  const t = await signJwt(main.privateKey, { alg: 'RS256', kid: 'nope' }, payload());
  const fetchJwks = jwks();
  const go = async (now) =>
    (await verifyAccess(req(t), ENV, { now, fetchJwks })).reason;
  assert.equal(await go(NOW), 'kid');
  assert.equal(fetchJwks.calls, 1);
  assert.equal(await go(NOW + 10_000), 'kid');
  assert.equal(fetchJwks.calls, 1);
  assert.equal(await go(NOW + 59_000), 'kid');
  assert.equal(fetchJwks.calls, 1);
  assert.equal(await go(NOW + 61_000), 'kid');
  assert.equal(fetchJwks.calls, 2);
});

test('a key rotated in is found by the unknown-kid refetch', async () => {
  const rotated = await makeKeyPair('k2');
  const keys = [main.jwk];
  const fetchJwks = async () => {
    fetchJwks.calls += 1;
    return { keys: [...keys] };
  };
  fetchJwks.calls = 0;
  const first = await verifyAccess(req(await good()), ENV, { now: NOW, fetchJwks });
  assert.equal(first.ok, true);
  keys.push(rotated.jwk);
  const t = await signJwt(rotated.privateKey, { alg: 'RS256', kid: 'k2' }, payload({}, NOW + 120_000));
  const second = await verifyAccess(req(t), ENV, { now: NOW + 120_000, fetchJwks });
  assert.equal(second.ok, true);
  assert.equal(fetchJwks.calls, 2);
});

test('same kid signed by another key is a signature failure', async () => {
  const { result } = await run(await good({}, other));
  assert.deepEqual(result, { ok: false, reason: 'signature' });
});

test('a non-RSA key with the right kid is not usable', async () => {
  const ec = { kty: 'EC', crv: 'P-256', x: 'AAAA', y: 'AAAA', kid: 'k1', alg: 'ES256' };
  const { result } = await run(await good(), { fetchJwks: jwks([ec]) });
  assert.deepEqual(result, { ok: false, reason: 'kid' });
});

test('a JWKS key declaring another alg is not used', async () => {
  const weird = { ...main.jwk, alg: 'RS512' };
  const { result } = await run(await good(), { fetchJwks: jwks([weird]) });
  assert.deepEqual(result, { ok: false, reason: 'kid' });
});

test('wrong iss is rejected', async () => {
  const { result } = await run(await good({ iss: 'https://other.cloudflareaccess.com' }));
  assert.deepEqual(result, { ok: false, reason: 'iss' });
  assert.deepEqual((await run(await good({ iss: undefined }))).result, { ok: false, reason: 'iss' });
});

test('wrong aud is rejected', async () => {
  const { result } = await run(await good({ aud: ['b'.repeat(64)] }));
  assert.deepEqual(result, { ok: false, reason: 'aud' });
  assert.deepEqual((await run(await good({ aud: undefined }))).result, { ok: false, reason: 'aud' });
  assert.deepEqual((await run(await good({ aud: 5 }))).result, { ok: false, reason: 'aud' });
});

test('exp has a 30 s tolerance', async () => {
  const expired = await good({ exp: NOW / 1000 - 31 });
  assert.deepEqual((await run(expired)).result, { ok: false, reason: 'expired' });
  const grace = await good({ exp: NOW / 1000 - 29 });
  assert.equal((await run(grace)).result.ok, true);
});

test('missing or non-numeric exp is rejected', async () => {
  assert.equal((await run(await good({ exp: undefined }))).result.ok, false);
  assert.equal((await run(await good({ exp: '9999999999' }))).result.ok, false);
});

test('nbf in the future beyond 30 s is rejected', async () => {
  const t = await good({ nbf: NOW / 1000 + 31 });
  assert.deepEqual((await run(t)).result, { ok: false, reason: 'nbf' });
  assert.equal((await run(await good({ nbf: NOW / 1000 + 29 }))).result.ok, true);
  assert.equal((await run(await good({ nbf: undefined }))).result.ok, true);
});

test('a tampered payload fails the signature', async () => {
  const [h, p, s] = (await good()).split('.');
  const i = Math.floor(p.length / 2);
  const swapped = p[i] === 'A' ? 'B' : 'A';
  const tampered = `${h}.${p.slice(0, i)}${swapped}${p.slice(i + 1)}.${s}`;
  const { result } = await run(tampered);
  assert.equal(result.ok, false);
  assert.ok(['signature', 'malformed'].includes(result.reason));
  // a tamper that still decodes: swap the email for another valid payload
  const forged = JSON.stringify(payload({ email: 'intruso@example.com' }));
  const p2 = b64url(new TextEncoder().encode(forged));
  assert.deepEqual((await run(`${h}.${p2}.${s}`)).result, { ok: false, reason: 'signature' });
});

test('fetchJwks throwing gives jwks', async () => {
  const fetchJwks = async () => {
    throw new Error('boom');
  };
  const { result } = await run(await good(), { fetchJwks });
  assert.deepEqual(result, { ok: false, reason: 'jwks' });
});

test('a JWKS without keys gives jwks', async () => {
  const { result } = await run(await good(), { fetchJwks: async () => ({ nope: 1 }) });
  assert.deepEqual(result, { ok: false, reason: 'jwks' });
});

test('bad config gives config without fetching', async () => {
  const token = await good();
  for (const env of [
    { ACCESS_TEAM_DOMAIN: TEAM, ACCESS_AUD: 'AUD_PLACEHOLDER' },
    { ACCESS_TEAM_DOMAIN: 'example.com', ACCESS_AUD: AUD },
    { ACCESS_AUD: AUD },
    {},
  ]) {
    const { result, fetchJwks } = await run(token, { env });
    assert.deepEqual(result, { ok: false, reason: 'config' });
    assert.equal(fetchJwks.calls, 0);
  }
});

test('missing header with bad config is still config', async () => {
  const { result } = await run(undefined, { env: {} });
  assert.deepEqual(result, { ok: false, reason: 'config' });
});

test('JWKS is cached for one hour', async () => {
  const fetchJwks = jwks();
  const go = async (now) =>
    verifyAccess(req(await signJwt(main.privateKey, { alg: 'RS256', kid: 'k1' }, payload({}, now))), ENV, {
      now,
      fetchJwks,
    });
  assert.equal((await go(NOW)).ok, true);
  assert.equal((await go(NOW + 1000)).ok, true);
  assert.equal(fetchJwks.calls, 1);
  assert.equal((await go(NOW + 3_600_000)).ok, true);
  assert.equal(fetchJwks.calls, 1);
  assert.equal((await go(NOW + 3_601_000)).ok, true);
  assert.equal(fetchJwks.calls, 2);
});

test('the default fetch uses globalThis.fetch looked up at call time', async () => {
  const original = globalThis.fetch;
  const seen = [];
  globalThis.fetch = async (url) => {
    seen.push(String(url));
    return new Response(JSON.stringify({ keys: [main.jwk] }), { status: 200 });
  };
  try {
    const result = await verifyAccess(req(await good()), ENV, { now: NOW });
    assert.equal(result.ok, true);
    assert.deepEqual(seen, [`https://${TEAM}/cdn-cgi/access/certs`]);
  } finally {
    globalThis.fetch = original;
  }
});

test('the default fetch failing gives jwks', async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () => new Response('nope', { status: 500 });
  try {
    const result = await verifyAccess(req(await good()), ENV, { now: NOW });
    assert.deepEqual(result, { ok: false, reason: 'jwks' });
  } finally {
    globalThis.fetch = original;
  }
});

test('verifyAccess never throws', async () => {
  const result = await verifyAccess({ headers: null }, ENV, { now: NOW, fetchJwks: jwks() });
  assert.equal(result.ok, false);
  const r2 = await verifyAccess(undefined, ENV, {});
  assert.equal(r2.ok, false);
});

test('the default JWKS fetch has a timeout and a hang fails closed as jwks', async () => {
  const realFetch = globalThis.fetch;
  let seenSignal;
  globalThis.fetch = (url, init = {}) => {
    seenSignal = init.signal;
    return new Promise((resolve, reject) => {
      if (!init.signal) return; // would hang forever without a timeout
      init.signal.addEventListener('abort', () => reject(init.signal.reason));
    });
  };
  try {
    const keepAlive = setInterval(() => {}, 10); // AbortSignal.timeout timers are unref'd in Node
    const originalTimeout = AbortSignal.timeout;
    AbortSignal.timeout = (ms) => originalTimeout.call(AbortSignal, Math.min(ms, 50));
    try {
      const result = await verifyAccess(req(await good()), ENV, { now: NOW });
      assert.deepEqual(result, { ok: false, reason: 'jwks' });
    } finally {
      AbortSignal.timeout = originalTimeout;
      clearInterval(keepAlive);
    }
    assert.ok(seenSignal instanceof AbortSignal);
  } finally {
    globalThis.fetch = realFetch;
  }
});

// ---- stale JWKS during an outage -------------------------------------------

function flaky() {
  const f = async () => {
    f.calls += 1;
    if (f.down) throw new Error('certs endpoint down');
    return { keys: [main.jwk] };
  };
  f.calls = 0;
  f.down = false;
  return f;
}

async function verifyAt(fetchJwks, now, kid = 'k1') {
  const t = await signJwt(main.privateKey, { alg: 'RS256', kid }, payload({}, now));
  return verifyAccess(req(t), ENV, { now, fetchJwks });
}

test('stale keys are reused when the refresh fails', async () => {
  const fetchJwks = flaky();
  assert.equal((await verifyAt(fetchJwks, NOW)).ok, true);
  fetchJwks.down = true;
  const result = await verifyAt(fetchJwks, NOW + 61 * 60_000);
  assert.deepEqual(result, { ok: true, email: 'amigo@example.com' });
  assert.equal(fetchJwks.calls, 2);
});

test('stale keys expire after 24 h', async () => {
  const fetchJwks = flaky();
  assert.equal((await verifyAt(fetchJwks, NOW)).ok, true);
  fetchJwks.down = true;
  assert.equal((await verifyAt(fetchJwks, NOW + 23 * 3_600_000)).ok, true);
  const result = await verifyAt(fetchJwks, NOW + 25 * 3_600_000);
  assert.deepEqual(result, { ok: false, reason: 'jwks' });
});

test('keys older than 24 h inside the 60 s attempt gate fail closed without refetching', async () => {
  const fetchJwks = flaky();
  assert.equal((await verifyAt(fetchJwks, NOW)).ok, true);
  assert.equal(fetchJwks.calls, 1);
  fetchJwks.down = true;
  const t0 = NOW + 25 * 3_600_000;
  assert.deepEqual(await verifyAt(fetchJwks, t0), { ok: false, reason: 'jwks' });
  assert.equal(fetchJwks.calls, 2);
  assert.deepEqual(await verifyAt(fetchJwks, t0 + 10_000), { ok: false, reason: 'jwks' });
  assert.equal(fetchJwks.calls, 2);
});

test('a failing refresh is retried at most once per 60 s', async () => {
  const fetchJwks = flaky();
  assert.equal((await verifyAt(fetchJwks, NOW)).ok, true);
  fetchJwks.down = true;
  const t0 = NOW + 61 * 60_000;
  assert.equal((await verifyAt(fetchJwks, t0)).ok, true);
  assert.equal(fetchJwks.calls, 2);
  assert.equal((await verifyAt(fetchJwks, t0 + 10_000)).ok, true);
  assert.equal(fetchJwks.calls, 2);
  assert.equal((await verifyAt(fetchJwks, t0 + 61_000)).ok, true);
  assert.equal(fetchJwks.calls, 3);
});

test('an unknown kid during an outage is rate limited with the same attempt clock', async () => {
  const fetchJwks = flaky();
  assert.equal((await verifyAt(fetchJwks, NOW)).ok, true);
  fetchJwks.down = true;
  const t0 = NOW + 61 * 60_000;
  assert.equal((await verifyAt(fetchJwks, t0)).ok, true); // TTL refresh attempt fails
  assert.equal((await verifyAt(fetchJwks, t0 + 5_000, 'nope')).reason, 'kid');
  assert.equal(fetchJwks.calls, 2);
});

test('stale keys cached for another certs URL are not reused', async () => {
  const fetchJwks = flaky();
  assert.equal((await verifyAt(fetchJwks, NOW)).ok, true);
  fetchJwks.down = true;
  const t = await signJwt(main.privateKey, { alg: 'RS256', kid: 'k1' }, payload({}, NOW + 61 * 60_000));
  const otherEnv = { ACCESS_TEAM_DOMAIN: 'outra.cloudflareaccess.com', ACCESS_AUD: AUD };
  const result = await verifyAccess(req(t), otherEnv, { now: NOW + 61 * 60_000, fetchJwks });
  assert.deepEqual(result, { ok: false, reason: 'jwks' });
});
