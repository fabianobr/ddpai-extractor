import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

import {
  SECURITY_HEADERS,
  buildCsp,
  inlineScriptHashes,
  withSecurityHeaders,
} from '../src/headers.js';

const sha = (text) => `'sha256-${createHash('sha256').update(text, 'utf8').digest('base64')}'`;

test('buildCsp inserts the inline hashes into the exact policy', () => {
  const expected =
    "default-src 'none'; script-src 'self' https://cdnjs.cloudflare.com 'sha256-AAA=' 'sha256-BBB='; " +
    "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://fonts.googleapis.com; " +
    'font-src https://fonts.gstatic.com; ' +
    "img-src 'self' data: https://*.tile.openstreetmap.org https://cdnjs.cloudflare.com; " +
    "media-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; " +
    "frame-ancestors 'none'; object-src 'none'";
  assert.equal(buildCsp(["'sha256-AAA='", "'sha256-BBB='"]), expected);
});

test('buildCsp with no hashes has no stray token or space', () => {
  const csp = buildCsp([]);
  assert.ok(csp.includes("script-src 'self' https://cdnjs.cloudflare.com;"), csp);
  assert.ok(!csp.includes('  '));
});

test('inlineScriptHashes hashes only scripts without src, in order', async () => {
  const html =
    '<script src="x.js"></script><script>a()</script><script type="module">\nb();\n</script>';
  assert.deepEqual(await inlineScriptHashes(html), [sha('a()'), sha('\nb();\n')]);
});

test('inlineScriptHashes hashes UTF-8 bytes', async () => {
  assert.deepEqual(await inlineScriptHashes('<script>"é→"</script>'), [sha('"é→"')]);
});

test('inlineScriptHashes on the real web/index.html matches an independent count', async () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const html = readFileSync(resolve(here, '../../../web/index.html'), 'utf8');
  const tags = html.match(/<script\b[^>]*>/gi) || [];
  const inline = tags.filter((t) => !/\bsrc\s*=/i.test(t)).length;
  assert.equal(inline, 2);
  const hashes = await inlineScriptHashes(html);
  assert.equal(hashes.length, inline);
  for (const h of hashes) assert.match(h, /^'sha256-[A-Za-z0-9+/]{43}='$/);
});

test('withSecurityHeaders keeps status, body and headers and replaces Cache-Control', async () => {
  const original = new Response('partial', {
    status: 206,
    statusText: 'Partial Content',
    headers: {
      'Content-Range': 'bytes 0-6/100',
      ETag: '"abc"',
      'Cache-Control': 'max-age=999',
    },
  });
  const out = withSecurityHeaders(original, {
    csp: buildCsp([]),
    cacheControl: 'private, no-store',
  });
  assert.equal(out.status, 206);
  assert.equal(out.statusText, 'Partial Content');
  assert.equal(await out.text(), 'partial');
  assert.equal(out.headers.get('Content-Range'), 'bytes 0-6/100');
  assert.equal(out.headers.get('ETag'), '"abc"');
  assert.equal(out.headers.get('Cache-Control'), 'private, no-store');
  assert.equal(out.headers.get('Content-Security-Policy'), buildCsp([]));
  for (const [k, v] of Object.entries(SECURITY_HEADERS)) {
    assert.equal(out.headers.get(k), v, k);
  }
  assert.ok(!('Content-Security-Policy' in SECURITY_HEADERS));
});

test('withSecurityHeaders leaves Cache-Control alone when not given', () => {
  const out = withSecurityHeaders(
    new Response('x', { headers: { 'Cache-Control': 'no-cache' } }),
    { csp: buildCsp([]) },
  );
  assert.equal(out.headers.get('Cache-Control'), 'no-cache');
});

test('withSecurityHeaders works for a 302 and for null-body responses', () => {
  const redirect = new Response(null, { status: 302, headers: { Location: '/#a-x' } });
  const r = withSecurityHeaders(redirect, { csp: buildCsp([]), cacheControl: 'private, no-store' });
  assert.equal(r.status, 302);
  assert.equal(r.headers.get('Location'), '/#a-x');
  assert.equal(r.headers.get('X-Frame-Options'), 'DENY');

  const unsatisfiable = new Response(null, {
    status: 416,
    headers: { 'Content-Range': 'bytes */10' },
  });
  const u = withSecurityHeaders(unsatisfiable, { csp: buildCsp([]), cacheControl: 'no-store' });
  assert.equal(u.status, 416);
  assert.equal(u.body, null);
  assert.equal(u.headers.get('Content-Range'), 'bytes */10');
  assert.equal(u.headers.get('Cache-Control'), 'no-store');
});

test('withSecurityHeaders does not read the body stream', () => {
  const stream = new ReadableStream({ start(c) { c.enqueue(new Uint8Array([1])); c.close(); } });
  const original = new Response(stream);
  const out = withSecurityHeaders(original, { csp: buildCsp([]) });
  assert.equal(original.bodyUsed, false);
  assert.ok(out.body);
});

test('withSecurityHeaders without a usable csp falls back to the no-inline policy', () => {
  for (const options of [undefined, {}, { csp: undefined }, { csp: '' }, { csp: null }, { csp: 42 }]) {
    const out = withSecurityHeaders(new Response('x'), options);
    const csp = out.headers.get('Content-Security-Policy');
    assert.equal(csp, buildCsp([]), JSON.stringify(options));
    assert.ok(!csp.includes('undefined'));
  }
});
