// Share Worker: serves the published app shell (ASSETS) and the shared objects (R2).
//
// Same routes as src/sharing/preview.py. Routes match the raw pathname of
// new URL(request.url) with no percent-decoding, so an encoded character can
// never match the allowlist. Workers/web globals only (no Node APIs).
//
//   /a/<key>   open objects, no auth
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
const CACHE_OPEN = 'public, max-age=300';
const CACHE_PRIVATE = 'private, no-store';
const CACHE_NONE = 'no-store';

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
    const response = await objectResponse(env.BUCKET, key, request, CACHE_OPEN);
    if (!response) return notFound();
    return { response, cacheControl: response.status === 416 ? CACHE_NONE : CACHE_OPEN };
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
