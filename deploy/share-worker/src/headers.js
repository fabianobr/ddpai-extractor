// Security headers and Content-Security-Policy for every Worker response.
// Workers/web globals only (no Node APIs).

export const SECURITY_HEADERS = {
  'X-Robots-Tag': 'noindex, nofollow',
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
  'Strict-Transport-Security': 'max-age=31536000',
  'Permissions-Policy':
    'accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(), payment=(), usb=()',
};

// inlineHashes: ["'sha256-<base64>'", ...], one per inline <script> of index.html.
export function buildCsp(inlineHashes) {
  const inline = inlineHashes.length ? ` ${inlineHashes.join(' ')}` : '';
  return (
    "default-src 'none'; " +
    `script-src 'self' https://cdnjs.cloudflare.com${inline}; ` +
    "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://fonts.googleapis.com; " +
    'font-src https://fonts.gstatic.com; ' +
    "img-src 'self' data: https://*.tile.openstreetmap.org https://cdnjs.cloudflare.com; " +
    "media-src 'self'; connect-src 'self'; manifest-src 'self'; " +
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
  );
}

function toBase64(bytes) {
  let bin = '';
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}

// CSP tokens for every <script> without a src attribute, in document order.
export async function inlineScriptHashes(html) {
  const re = /<script(\s[^>]*)?>([\s\S]*?)<\/script>/gi;
  const encoder = new TextEncoder();
  const hashes = [];
  for (const match of html.matchAll(re)) {
    if (/\bsrc\s*=/i.test(match[1] || '')) continue;
    const digest = await crypto.subtle.digest('SHA-256', encoder.encode(match[2]));
    hashes.push(`'sha256-${toBase64(new Uint8Array(digest))}'`);
  }
  return hashes;
}

// New Response with the same status, statusText, body (stream, not read) and
// headers, plus the security headers, the CSP and, when given, Cache-Control.
export function withSecurityHeaders(response, { csp, cacheControl } = {}) {
  const out = new Response(response.body, response);
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
    out.headers.set(name, value);
  }
  const policy = typeof csp === 'string' && csp !== '' ? csp : buildCsp([]);
  out.headers.set('Content-Security-Policy', policy);
  if (cacheControl) out.headers.set('Cache-Control', cacheControl);
  return out;
}
