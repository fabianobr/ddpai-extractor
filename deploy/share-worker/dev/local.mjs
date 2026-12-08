// Local harness for the share Worker. Node only, never deployed.
//
//   node deploy/share-worker/dev/local.mjs [--shell DIR] [--staging DIR] [--porta 8767] [--logado]
//
// Runs the real src/worker.js behind a plain HTTP server on 127.0.0.1. ASSETS reads the shell
// directory and BUCKET reads the staging directory (streams and byte slices, never whole
// files). With --logado it behaves like a visitor that passed Cloudflare Access: a key pair is
// generated at start, the JWKS URL of the fake team domain is answered locally and every /p/
// request gets a freshly signed Cf-Access-Jwt-Assertion, so the real verification code runs.

import { createServer } from 'node:http';
import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import { Readable } from 'node:stream';
import { randomBytes } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import worker from '../src/worker.js';

const REPO = fileURLToPath(new URL('../../../', import.meta.url));
const TEAM = 'dev.cloudflareaccess.com';
const CERTS_URL = `https://${TEAM}/cdn-cgi/access/certs`;
const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.ico': 'image/x-icon',
  '.png': 'image/png',
};
const SHELL_NAME_RE = /^[A-Za-z0-9._-]+$/;
const OBJECT_KEY_RE = /^[ap]\/(?:v\/)?[A-Za-z0-9_.-]+$/;
const SKIPPED_HEADERS = new Set(['connection', 'keep-alive', 'transfer-encoding', 'upgrade']);

function parseArgs(argv) {
  const opts = {
    shell: path.join(REPO, 'working_data', 'share', 'shell'),
    staging: path.join(REPO, 'working_data', 'share', 'staging'),
    porta: 8767,
    logado: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--logado') opts.logado = true;
    else if (arg === '--shell') opts.shell = path.resolve(argv[++i]);
    else if (arg === '--staging') opts.staging = path.resolve(argv[++i]);
    else if (arg === '--porta') opts.porta = Number(argv[++i]);
    else throw new Error(`argumento desconhecido: ${arg}`);
  }
  if (!Number.isInteger(opts.porta) || opts.porta < 1 || opts.porta > 65535) {
    throw new Error('--porta inválida');
  }
  return opts;
}

function fileBody(file, range) {
  const options = range ? { start: range.offset, end: range.offset + range.length - 1 } : {};
  return Readable.toWeb(createReadStream(file, options));
}

function makeAssets(shellDir) {
  return {
    async fetch(request) {
      const name = new URL(request.url).pathname.slice(1);
      if (!SHELL_NAME_RE.test(name) || name === '.' || name === '..') {
        return new Response('Not found', { status: 404 });
      }
      const file = path.join(shellDir, name);
      try {
        const info = await stat(file);
        if (!info.isFile()) throw new Error('not a file');
        return new Response(request.method === 'HEAD' ? null : fileBody(file), {
          status: 200,
          headers: {
            'Content-Type': CONTENT_TYPES[path.extname(name)] || 'application/octet-stream',
            'Content-Length': String(info.size),
          },
        });
      } catch (err) {
        return new Response('Not found', { status: 404 });
      }
    },
  };
}

function makeBucket(stagingDir) {
  async function locate(key) {
    if (!OBJECT_KEY_RE.test(key)) return null;
    const file = path.join(stagingDir, key);
    try {
      const info = await stat(file);
      return info.isFile() ? { file, info } : null;
    } catch (err) {
      return null;
    }
  }
  return {
    async head(key) {
      const found = await locate(key);
      if (!found) return null;
      return { size: found.info.size, httpEtag: `"${found.info.size}-${Math.floor(found.info.mtimeMs)}"` };
    },
    async get(key, options = {}) {
      const found = await locate(key);
      if (!found) return null;
      const { info, file } = found;
      return {
        size: info.size,
        httpEtag: `"${info.size}-${Math.floor(info.mtimeMs)}"`,
        body: fileBody(file, options.range),
      };
    },
  };
}

const b64url = (bytes) => Buffer.from(bytes).toString('base64url');

async function makeLogin(aud) {
  const alg = { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' };
  const pair = await crypto.subtle.generateKey(
    { ...alg, modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]) },
    true,
    ['sign', 'verify'],
  );
  const pub = await crypto.subtle.exportKey('jwk', pair.publicKey);
  const jwk = { kty: pub.kty, n: pub.n, e: pub.e, kid: 'dev', alg: 'RS256', use: 'sig' };

  // Only the certs URL of the fake team is answered here; anything else goes to the real fetch.
  const realFetch = globalThis.fetch;
  globalThis.fetch = (input, init) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (url === CERTS_URL) return Promise.resolve(Response.json({ keys: [jwk] }));
    return realFetch(input, init);
  };

  const enc = new TextEncoder();
  return async function signToken() {
    const now = Math.floor(Date.now() / 1000);
    const part = (value) => b64url(enc.encode(JSON.stringify(value)));
    const input = `${part({ alg: 'RS256', kid: 'dev', typ: 'JWT' })}.${part({
      iss: `https://${TEAM}`,
      aud: [aud],
      exp: now + 600,
      nbf: now - 10,
      email: 'amigo@example.com',
    })}`;
    const sig = await crypto.subtle.sign(alg, pair.privateKey, enc.encode(input));
    return `${input}.${b64url(new Uint8Array(sig))}`;
  };
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const aud = randomBytes(32).toString('hex');
  const signToken = opts.logado ? await makeLogin(aud) : null;
  const env = {
    ASSETS: makeAssets(opts.shell),
    BUCKET: makeBucket(opts.staging),
    ACCESS_TEAM_DOMAIN: TEAM,
    ACCESS_AUD: aud,
  };
  const origin = `http://127.0.0.1:${opts.porta}`;
  // Only these Host values are served: with --logado the harness signs tokens, so a page on
  // another origin that rebinds its DNS to 127.0.0.1 must not be able to use it.
  const allowedHosts = new Set([`127.0.0.1:${opts.porta}`, `localhost:${opts.porta}`]);

  const server = createServer(async (req, res) => {
    try {
      if (!allowedHosts.has(req.headers.host)) {
        res.writeHead(421, { 'Content-Type': 'text/plain; charset=utf-8' });
        res.end('Host não permitido.');
        return;
      }
      // Concatenation, not new URL(req.url, origin): a request line like //a/x is a path here,
      // as it is in production, not a protocol-relative URL.
      const url = new URL(origin + req.url);
      const headers = new Headers();
      for (const [name, value] of Object.entries(req.headers)) {
        if (SKIPPED_HEADERS.has(name)) continue;
        headers.set(name, Array.isArray(value) ? value.join(', ') : value);
      }
      headers.delete('cf-access-jwt-assertion'); // the harness decides who is "logged in"
      if (signToken && url.pathname.startsWith('/p/')) {
        headers.set('Cf-Access-Jwt-Assertion', await signToken());
      }
      const response = await worker.fetch(new Request(url, { method: req.method, headers }), env, {});
      res.writeHead(response.status, [...response.headers]);
      if (!response.body) {
        res.end();
        return;
      }
      const stream = Readable.fromWeb(response.body);
      res.on('close', () => stream.destroy());
      stream.on('error', () => res.destroy());
      stream.pipe(res);
    } catch (err) {
      console.error(err);
      if (!res.headersSent) res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Erro interno.');
    }
  });

  const stop = () => server.close(() => process.exit(0));
  process.on('SIGINT', stop);
  process.on('SIGTERM', stop);

  server.listen(opts.porta, '127.0.0.1', () => {
    console.log(`Worker local em ${origin}/ (Ctrl+C para parar)`);
    if (!opts.logado) console.log('Simulando visitante sem login.');
  });
}

main().catch((err) => {
  console.error(err.message);
  process.exit(2);
});
