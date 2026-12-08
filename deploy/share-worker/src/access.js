// Cloudflare Access JWT verification for the share Worker.
//
// Only the Cf-Access-Jwt-Assertion header is read (never cookies). Fails
// closed: a missing or invalid configuration, an unknown key, a bad claim or
// any unexpected error means "not authorised". verifyAccess never throws.
//
// Workers/web globals only (crypto.subtle, TextDecoder, atob, fetch).

const TEAM_RE = /^[a-z0-9-]+\.cloudflareaccess\.com$/;
const AUD_RE = /^[0-9a-f]{64}$/;
const HEADER_NAME = 'Cf-Access-Jwt-Assertion';
const MAX_TOKEN_LENGTH = 16384;
const CLOCK_SKEW_S = 30;
const JWKS_TTL_MS = 60 * 60 * 1000;
const JWKS_REFETCH_MIN_MS = 60 * 1000;
const JWKS_STALE_MAX_MS = 24 * 60 * 60 * 1000;
const JWKS_FETCH_TIMEOUT_MS = 5000;
const VERIFY_ALG = { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' };

export function configOk(env) {
  if (!env || typeof env !== 'object') return false;
  const { ACCESS_TEAM_DOMAIN: team, ACCESS_AUD: aud } = env;
  return (
    typeof team === 'string' && TEAM_RE.test(team) &&
    typeof aud === 'string' && AUD_RE.test(aud)
  );
}

// ---- JWKS cache (per isolate) ----------------------------------------------

let cache = null; // {url, keys, fetchedAt, attemptedAt, imported: Map<kid, CryptoKey>}
let inflight = null; // {url, promise}

export function _resetJwksCache() {
  cache = null;
  inflight = null;
}

class JwksError extends Error {}

async function defaultFetchJwks(url) {
  // Looked up at call time so that a harness can stub globalThis.fetch.
  // The timeout makes a hanging certs endpoint fail closed (reason 'jwks').
  const res = await globalThis.fetch(url, { signal: AbortSignal.timeout(JWKS_FETCH_TIMEOUT_MS) });
  if (!res.ok) throw new Error(`JWKS HTTP ${res.status}`);
  return res.json();
}

async function loadJwks(url, now, fetchJwks) {
  if (inflight && inflight.url === url) return inflight.promise;
  const promise = (async () => {
    try {
      const doc = await fetchJwks(url);
      if (!doc || typeof doc !== 'object' || !Array.isArray(doc.keys)) {
        throw new Error('JWKS without keys');
      }
      cache = { url, keys: doc.keys, fetchedAt: now, attemptedAt: now, imported: new Map() };
      return cache;
    } catch (err) {
      throw new JwksError('jwks fetch failed');
    }
  })();
  const entry = { url, promise };
  inflight = entry;
  try {
    return await promise;
  } finally {
    if (inflight === entry) inflight = null;
  }
}

function usableKey(jwk, kid) {
  return (
    jwk && typeof jwk === 'object' &&
    jwk.kid === kid &&
    jwk.kty === 'RSA' &&
    typeof jwk.n === 'string' && typeof jwk.e === 'string' &&
    (jwk.alg === undefined || jwk.alg === 'RS256') &&
    (jwk.use === undefined || jwk.use === 'sig')
  );
}

async function findKey(url, kid, now, fetchJwks) {
  // Only keys cached for this same certs URL may be reused as stale.
  const cached = cache && cache.url === url ? cache : null;
  let state = cached;
  if (!cached) {
    state = await loadJwks(url, now, fetchJwks);
  } else if (now - cached.fetchedAt > JWKS_TTL_MS) {
    // TTL expired. During an outage `attemptedAt` limits refetches to one per
    // 60 s; the cached keys keep working for up to 24 h after the last success.
    const usable = now - cached.fetchedAt <= JWKS_STALE_MAX_MS;
    if (now - cached.attemptedAt < JWKS_REFETCH_MIN_MS) {
      if (!usable) throw new JwksError('jwks too old');
    } else {
      cached.attemptedAt = now;
      try {
        state = await loadJwks(url, now, fetchJwks);
      } catch (err) {
        if (!usable) throw err;
      }
    }
  }
  let jwk = state.keys.find((k) => usableKey(k, kid));
  if (!jwk && now - state.attemptedAt >= JWKS_REFETCH_MIN_MS) {
    // Unknown kid: at most one refetch per 60 s. A failed refetch keeps the
    // current keys but still counts as the attempt.
    const stale = state;
    stale.attemptedAt = now;
    try {
      state = await loadJwks(url, now, fetchJwks);
    } catch (err) {
      state = stale;
    }
    jwk = state.keys.find((k) => usableKey(k, kid));
  }
  if (!jwk) return null;
  let key = state.imported.get(kid);
  if (!key) {
    try {
      key = await crypto.subtle.importKey(
        'jwk',
        { kty: 'RSA', n: jwk.n, e: jwk.e, alg: 'RS256', ext: true },
        VERIFY_ALG,
        false,
        ['verify'],
      );
    } catch (err) {
      throw new JwksError('unusable key');
    }
    state.imported.set(kid, key);
  }
  return key;
}

// ---- Decoding --------------------------------------------------------------

const B64URL_RE = /^[A-Za-z0-9_-]*$/;

function b64urlDecode(text) {
  if (typeof text !== 'string' || !B64URL_RE.test(text) || text.length % 4 === 1) return null;
  const std = text.replace(/-/g, '+').replace(/_/g, '/');
  const padded = std + '='.repeat((4 - (std.length % 4)) % 4);
  let bin;
  try {
    bin = atob(padded);
  } catch (err) {
    return null;
  }
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

function parseJsonObject(text) {
  const bytes = b64urlDecode(text);
  if (!bytes || bytes.length === 0) return null;
  let value;
  try {
    value = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
  } catch (err) {
    return null;
  }
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null;
  return value;
}

const fail = (reason) => ({ ok: false, reason });

// ---- Verification ----------------------------------------------------------

export async function verifyAccess(request, env, opts = {}) {
  try {
    if (!configOk(env)) return fail('config');

    const token = request.headers.get(HEADER_NAME);
    if (!token) return fail('missing');
    if (token.length > MAX_TOKEN_LENGTH) return fail('malformed');
    const parts = token.split('.');
    if (parts.length !== 3) return fail('malformed');
    const [headerB64, payloadB64, sigB64] = parts;

    const header = parseJsonObject(headerB64);
    if (!header) return fail('malformed');
    if (typeof header.alg !== 'string') return fail('malformed');
    if (header.alg !== 'RS256') return fail('alg');
    if (typeof header.kid !== 'string' || header.kid === '') return fail('malformed');
    const sig = b64urlDecode(sigB64);
    if (!sig || sig.length === 0) return fail('malformed');

    const team = env.ACCESS_TEAM_DOMAIN;
    const now = typeof opts.now === 'number' ? opts.now : Date.now();
    const fetchJwks = opts.fetchJwks || defaultFetchJwks;
    let key;
    try {
      key = await findKey(`https://${team}/cdn-cgi/access/certs`, header.kid, now, fetchJwks);
    } catch (err) {
      return fail('jwks');
    }
    if (!key) return fail('kid');

    const signed = new TextEncoder().encode(`${headerB64}.${payloadB64}`);
    const valid = await crypto.subtle.verify(VERIFY_ALG, key, sig, signed);
    if (!valid) return fail('signature');

    const payload = parseJsonObject(payloadB64);
    if (!payload) return fail('malformed');

    if (payload.iss !== `https://${team}`) return fail('iss');
    const aud = payload.aud;
    const audOk = typeof aud === 'string'
      ? aud === env.ACCESS_AUD
      : Array.isArray(aud) && aud.includes(env.ACCESS_AUD);
    if (!audOk) return fail('aud');

    const nowS = now / 1000;
    if (typeof payload.exp !== 'number' || !Number.isFinite(payload.exp)) return fail('malformed');
    if (!(payload.exp > nowS - CLOCK_SKEW_S)) return fail('expired');
    if (payload.nbf !== undefined) {
      if (typeof payload.nbf !== 'number' || !Number.isFinite(payload.nbf)) return fail('malformed');
      if (!(payload.nbf <= nowS + CLOCK_SKEW_S)) return fail('nbf');
    }

    return { ok: true, email: typeof payload.email === 'string' ? payload.email : null };
  } catch (err) {
    return fail('malformed');
  }
}
