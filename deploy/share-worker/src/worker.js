// Share Worker: serves the published app shell (ASSETS) and the shared objects (R2).
//
// Same routes as src/sharing/preview.py. Routes match the raw pathname of
// new URL(request.url) with no percent-decoding, so an encoded character can
// never match the allowlist. Workers/web globals only (no Node APIs).
//
//   /a/<key>   open objects, no auth; 410 once the entry's `expires-at` metadata
//              (on a/<sid>.json, also governing its videos) has passed or is malformed;
//              valid expiry is echoed in the X-Link-Expires-At response header
//   /p/<key>   private objects, only after verifyAccess (fails closed)
//   /p/entrar  login landing, 302 back to the app after verifyAccess
//
// Every response goes through withSecurityHeaders, errors included.

import { objectResponse } from './ranges.js';
import { configOk, verifyAccess, _resetJwksCache } from './access.js';
import { buildCsp, inlineScriptHashes, withSecurityHeaders } from './headers.js';

export const KEY_RE = /^[ap]\/(?:v\/[A-Za-z0-9_-]{22}_(?:front|rear)\.mp4|[A-Za-z0-9_-]{22}\.json)$/;
export const VOLTA_RE = /^[ap]-[A-Za-z0-9_-]{22}$/;

const SHELL_PATHS = new Set([
  '/index.html', '/trip-model.js', '/video-sync.js', '/share-mode.js',
  '/share-config.js', '/favicon.ico', '/favicon.png',
]);

const CACHE_SHELL = 'no-cache';
const OPEN_MAX_AGE_S = 300;
const CACHE_PRIVATE = 'private, no-store';
const CACHE_NONE = 'no-store';

// Same shape the publisher writes (YYYY-MM-DDTHH:MM:SSZ, UTC); anything else fails closed.
const EXPIRES_AT_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;

const EXPIRY_HEADER = 'X-Link-Expires-At';

const TEXT_HEADERS = { 'Content-Type': 'text/plain; charset=utf-8' };

// Inline <script> hashes of the served index.html, per isolate. Only a
// successful computation is cached.
let cachedHashes = null;

export function _resetCaches() {
  cachedHashes = null;
  _resetJwksCache();
}

// Never throws: on failure the CSP simply has no inline tokens (inline scripts
// are blocked) and the failure is logged.
async function currentCsp(env, request) {
  if (cachedHashes) return buildCsp(cachedHashes);
  try {
    const res = await env.ASSETS.fetch(new Request(new URL('/index.html', request.url)));
    if (!res.ok) throw new Error(`index.html: HTTP ${res.status}`);
    cachedHashes = await inlineScriptHashes(await res.text());
    return buildCsp(cachedHashes);
  } catch (err) {
    console.error('share-worker: could not compute the CSP inline hashes', err);
    return buildCsp([]);
  }
}

function text(status, body, request, headers = {}) {
  return new Response(request.method === 'HEAD' ? null : body, {
    status,
    headers: { ...TEXT_HEADERS, ...headers },
  });
}

// Seconds an open entry stays valid: Infinity without expiry metadata, <= 0
// when expired or when the value is malformed.
function secondsLeft(customMetadata) {
  const raw = customMetadata?.['expires-at'];
  if (raw === undefined) return Infinity;
  if (!EXPIRES_AT_RE.test(raw)) return 0;
  const expiresMs = Date.parse(raw);
  if (Number.isNaN(expiresMs)) return 0;
  // Date.parse rolls impossible dates over (Feb 30, T24:00:00Z); only a value
  // that survives the round-trip is a real instant.
  if (new Date(expiresMs).toISOString().replace('.000Z', 'Z') !== raw) return 0;
  return Math.floor((expiresMs - Date.now()) / 1000);
}

async function route(request, env, pathname) {
  const isPrivate = pathname.startsWith('/p/');
  const errorCache = isPrivate ? CACHE_PRIVATE : CACHE_NONE;

  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return {
      response: text(405, 'Método não permitido.', request, { Allow: 'GET, HEAD' }),
      cacheControl: errorCache,
    };
  }

  const notFound = () => ({
    response: text(404, 'Não encontrado.', request),
    cacheControl: errorCache,
  });

  if (pathname === '/robots.txt') {
    return {
      response: text(200, 'User-agent: *\nDisallow: /\n', request),
      cacheControl: CACHE_SHELL,
    };
  }

  if (pathname === '/' || SHELL_PATHS.has(pathname)) {
    const assetRequest = pathname === '/'
      ? new Request(new URL('/index.html', request.url), { method: request.method })
      : request;
    const asset = await env.ASSETS.fetch(assetRequest);
    if (!asset.ok) return notFound(); // the binding lacks an allowlisted file: uniform 404
    // HEAD never carries a body, whatever the binding returned.
    const response = request.method === 'HEAD' ? new Response(null, asset) : asset;
    return { response, cacheControl: CACHE_SHELL };
  }

  if (pathname.startsWith('/a/')) {
    const key = pathname.slice(1);
    if (!KEY_RE.test(key)) return notFound();

    // The entry document carries the expiry for itself and for its videos
    // (a/v/<sid>_front|rear.mp4 share the sid and carry no metadata).
    const sid = key.startsWith('a/v/') ? key.slice(4, 26) : key.slice(2, 24);
    const entry = await env.BUCKET.head(`a/${sid}.json`);
    if (!entry) return notFound();
    const left = secondsLeft(entry.customMetadata);
    if (left <= 0) {
      return {
        response: text(410, 'Este link expirou.', request),
        cacheControl: CACHE_NONE,
      };
    }

    const cacheOpen = `public, max-age=${Math.min(OPEN_MAX_AGE_S, left)}`;
    const served = await objectResponse(env.BUCKET, key, request, cacheOpen);
    if (!served) return notFound();
    // The publisher check (`share conferir`) reads the expiry back from this
    // header; only success responses of an entry that has a valid expiry carry it.
    const expiresAt = entry.customMetadata?.['expires-at'];
    let response = served;
    if (expiresAt !== undefined && served.status < 400) {
      response = new Response(served.body, served);
      response.headers.set(EXPIRY_HEADER, expiresAt);
    }
    return { response, cacheControl: served.status === 416 ? CACHE_NONE : cacheOpen };
  }

  if (isPrivate) {
    // Fails closed: nothing below runs, and the bucket is never touched, unless
    // the Access token is valid for this Worker's configuration.
    if (!configOk(env)) return deny(request);
    const access = await verifyAccess(request, env);
    if (!access.ok) return deny(request);

    if (pathname === '/p/entrar') {
      const volta = new URL(request.url).searchParams.get('volta');
      const target = volta !== null && VOLTA_RE.test(volta) ? `/#${volta}` : '/';
      return {
        response: new Response(null, { status: 302, headers: { Location: target } }),
        cacheControl: CACHE_PRIVATE,
      };
    }

    const key = pathname.slice(1);
    if (key !== 'p/index.json' && !KEY_RE.test(key)) return notFound();
    const response = await objectResponse(env.BUCKET, key, request, CACHE_PRIVATE);
    if (!response) return notFound();
    return { response, cacheControl: CACHE_PRIVATE };
  }

  return notFound();
}

function deny(request) {
  return {
    response: text(403, 'Acesso negado.', request),
    cacheControl: CACHE_PRIVATE,
  };
}

export default {
  async fetch(request, env, ctx) {
    let csp = buildCsp([]);
    try {
      csp = await currentCsp(env, request);
      const { response, cacheControl } = await route(request, env, new URL(request.url).pathname);
      return withSecurityHeaders(response, { csp, cacheControl });
    } catch (err) {
      console.error('share-worker: unexpected error', err);
      return withSecurityHeaders(
        new Response('Erro interno.', { status: 500, headers: TEXT_HEADERS }),
        { csp, cacheControl: CACHE_NONE },
      );
    }
  },
};
