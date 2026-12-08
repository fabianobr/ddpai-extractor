import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseRange, contentTypeFor, objectResponse } from '../src/ranges.js';
import { FakeBucket } from './fakes.js';

const KEY = 'a/v/' + 'A'.repeat(22) + '_front.mp4';
const CC = 'public, max-age=300';

function makeObject(size) {
  const data = new Uint8Array(size);
  for (let i = 0; i < size; i++) data[i] = i % 251;
  return data;
}

function req(range, method = 'GET') {
  const headers = range === undefined ? {} : { Range: range };
  return new Request('https://viagens.example.com' + '/a/v/x', { method, headers });
}

test('parseRange on a 1000-byte object', () => {
  const cases = [
    ['bytes=0-99', { offset: 0, length: 100 }],
    ['bytes=0-0', { offset: 0, length: 1 }],
    ['bytes=990-', { offset: 990, length: 10 }],
    ['bytes=-1', { offset: 999, length: 1 }],
    ['bytes=-5000', { offset: 0, length: 1000 }],
    ['bytes=900-5000', { offset: 900, length: 100 }],
    ['bytes=1000-', 'unsatisfiable'],
    ['bytes=-0', 'unsatisfiable'],
    ['bytes=5-2', null],
    ['bytes=0-1,4-5', null],
    ['bytes=-', null],
    ['items=0-1', null],
    [undefined, null],
  ];
  for (const [header, expected] of cases) {
    assert.deepEqual(parseRange(header, 1000), expected, `header ${header}`);
  }
});

test('parseRange on an empty object', () => {
  assert.equal(parseRange('bytes=0-', 0), 'unsatisfiable');
});

test('contentTypeFor uses the extension', () => {
  assert.equal(contentTypeFor('p/abc.json'), 'application/json; charset=utf-8');
  assert.equal(contentTypeFor(KEY), 'video/mp4');
  assert.equal(contentTypeFor('a/x.bin'), 'application/octet-stream');
});

test('objectResponse with a range gives 206 and the slice', async () => {
  const bucket = new FakeBucket({ [KEY]: makeObject(1000) });
  const res = await objectResponse(bucket, KEY, req('bytes=0-99'), CC);
  assert.equal(res.status, 206);
  assert.equal(res.headers.get('Content-Range'), 'bytes 0-99/1000');
  assert.equal(res.headers.get('Content-Length'), '100');
  assert.equal(res.headers.get('Accept-Ranges'), 'bytes');
  assert.equal(res.headers.get('Content-Type'), 'video/mp4');
  assert.equal(res.headers.get('ETag'), `"etag-${KEY}"`);
  assert.equal(res.headers.get('Cache-Control'), CC);
  const body = new Uint8Array(await res.arrayBuffer());
  assert.equal(body.byteLength, 100);
  assert.deepEqual(body, makeObject(1000).slice(0, 100));
});

test('objectResponse without Range gives 200 and the whole object', async () => {
  const bucket = new FakeBucket({ [KEY]: makeObject(1000) });
  const res = await objectResponse(bucket, KEY, req(undefined), CC);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Content-Length'), '1000');
  assert.equal(res.headers.get('Content-Range'), null);
  assert.equal((await res.arrayBuffer()).byteLength, 1000);
});

test('objectResponse with an unsatisfiable range gives 416 and never gets', async () => {
  const bucket = new FakeBucket({ [KEY]: makeObject(1000) });
  const res = await objectResponse(bucket, KEY, req('bytes=2000-'), CC);
  assert.equal(res.status, 416);
  assert.equal(res.headers.get('Content-Range'), 'bytes */1000');
  assert.equal(res.headers.get('Cache-Control'), CC);
  assert.equal(await res.text(), '');
  assert.equal(bucket.calls.some(([m]) => m === 'get'), false);
});

test('objectResponse HEAD with a range gives 206 headers and no body', async () => {
  const bucket = new FakeBucket({ [KEY]: makeObject(1000) });
  const res = await objectResponse(bucket, KEY, req('bytes=0-99', 'HEAD'), CC);
  assert.equal(res.status, 206);
  assert.equal(res.headers.get('Content-Range'), 'bytes 0-99/1000');
  assert.equal(res.headers.get('Content-Length'), '100');
  assert.equal(res.body, null);
  assert.equal(bucket.calls.some(([m]) => m === 'get'), false);
});

test('objectResponse returns null for a missing key', async () => {
  const bucket = new FakeBucket({});
  assert.equal(await objectResponse(bucket, KEY, req(undefined), CC), null);
});

test('objectResponse sets the JSON content type from the extension', async () => {
  const key = 'p/' + 'B'.repeat(22) + '.json';
  const bucket = new FakeBucket({ [key]: new TextEncoder().encode('{}') });
  const res = await objectResponse(bucket, key, req(undefined), CC);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Content-Type'), 'application/json; charset=utf-8');
});

function reqIfRange(ifRange) {
  return new Request('https://viagens.example.com/a/v/x', {
    headers: { Range: 'bytes=0-99', 'If-Range': ifRange },
  });
}

test('If-Range equal to the ETag keeps the 206', async () => {
  const bucket = new FakeBucket({ [KEY]: makeObject(1000) });
  const res = await objectResponse(bucket, KEY, reqIfRange(`"etag-${KEY}"`), CC);
  assert.equal(res.status, 206);
  assert.equal(res.headers.get('Content-Range'), 'bytes 0-99/1000');
});

test('If-Range with another ETag serves the whole object (200)', async () => {
  const bucket = new FakeBucket({ [KEY]: makeObject(1000) });
  const res = await objectResponse(bucket, KEY, reqIfRange('"etag-other"'), CC);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Content-Length'), '1000');
  assert.equal(res.headers.get('Content-Range'), null);
  assert.equal((await res.arrayBuffer()).byteLength, 1000);
});

test('If-Range with a date serves 200', async () => {
  const bucket = new FakeBucket({ [KEY]: makeObject(1000) });
  const res = await objectResponse(bucket, KEY, reqIfRange('Wed, 21 Oct 2026 07:28:00 GMT'), CC);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('Content-Range'), null);
});
