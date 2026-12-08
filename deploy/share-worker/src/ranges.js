// Range parsing and R2 object responses. Mirrors
// src/processing/http_server.py parse_byte_range.

const RANGE_RE = /^bytes=([0-9]*)-([0-9]*)$/;

// Returns null (ignore the header, serve 200), {offset, length}, or 'unsatisfiable'.
export function parseRange(header, size) {
  if (header === undefined || header === null) return null;
  const match = RANGE_RE.exec(String(header).trim());
  if (!match) return null;
  const first = match[1];
  const last = match[2];
  if (first === '' && last === '') return null;
  if (first === '') {
    const suffix = Number(last);
    if (suffix <= 0 || !size) return 'unsatisfiable';
    const length = Math.min(suffix, size);
    return { offset: size - length, length };
  }
  const start = Number(first);
  if (last !== '' && Number(last) < start) return null;
  if (start >= size) return 'unsatisfiable';
  const end = last !== '' ? Math.min(Number(last), size - 1) : size - 1;
  return { offset: start, length: end - start + 1 };
}

export function contentTypeFor(key) {
  if (key.endsWith('.json')) return 'application/json; charset=utf-8';
  if (key.endsWith('.mp4')) return 'video/mp4';
  return 'application/octet-stream';
}

// Returns a Response for the R2 object at `key`, or null when it does not exist.
export async function objectResponse(bucket, key, request, cacheControl) {
  // head + get per ranged request is deliberate: R2 class B reads are free up
  // to 10 M/month and one shared trip view is a few hundred requests.
  const head = await bucket.head(key);
  if (!head) return null;
  const size = head.size;
  const headers = {
    'Content-Type': contentTypeFor(key),
    'Accept-Ranges': 'bytes',
    ETag: head.httpEtag,
    'Cache-Control': cacheControl,
  };
  // If-Range: only a strong ETag match keeps the partial response; a date or
  // another ETag means the client's copy may be stale, so serve the whole object.
  const ifRange = request.headers.get('If-Range');
  const rangeHeader = ifRange !== null && ifRange !== head.httpEtag ? null : request.headers.get('Range');
  const range = parseRange(rangeHeader, size);
  const isHead = request.method === 'HEAD';

  if (range === 'unsatisfiable') {
    return new Response(null, {
      status: 416,
      headers: { ...headers, 'Content-Range': `bytes */${size}` },
    });
  }

  if (range) {
    const headersOut = {
      ...headers,
      'Content-Range': `bytes ${range.offset}-${range.offset + range.length - 1}/${size}`,
      'Content-Length': String(range.length),
    };
    if (isHead) return new Response(null, { status: 206, headers: headersOut });
    const obj = await bucket.get(key, { range });
    if (!obj) return null;
    return new Response(obj.body, { status: 206, headers: headersOut });
  }

  const headersOut = { ...headers, 'Content-Length': String(size) };
  if (isHead) return new Response(null, { status: 200, headers: headersOut });
  const obj = await bucket.get(key);
  if (!obj) return null;
  return new Response(obj.body, { status: 200, headers: headersOut });
}
