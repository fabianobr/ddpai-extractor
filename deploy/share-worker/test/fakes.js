// Test doubles for the R2 bucket and the ASSETS binding.

export class FakeBucket {
  // metadata: optional { key: { name: value } } returned as customMetadata by head().
  constructor(objects, metadata = {}) {
    this.objects = objects;
    this.metadata = metadata;
    this.calls = [];
  }

  async head(key) {
    this.calls.push(['head', key]);
    const data = this.objects[key];
    if (!data) return null;
    return { size: data.byteLength, httpEtag: `"etag-${key}"`, customMetadata: this.metadata[key] ?? {} };
  }

  async get(key, opts = {}) {
    this.calls.push(['get', key]);
    const data = this.objects[key];
    if (!data) return null;
    const size = data.byteLength;
    let body = data;
    if (opts.range) {
      const { offset, length } = opts.range;
      body = data.slice(offset, offset + length);
    }
    return { size, httpEtag: `"etag-${key}"`, body };
  }
}

export function fakeAssets(files) {
  return {
    async fetch(request) {
      const path = new URL(request.url).pathname;
      if (Object.prototype.hasOwnProperty.call(files, path)) {
        return new Response(files[path], {
          status: 200,
          headers: { 'Content-Type': 'text/plain; charset=utf-8' },
        });
      }
      return new Response('Not found', { status: 404 });
    },
  };
}
