// PhonePC Remote rendezvous: where a PC leaves its current address for its saved phones.
//
// The PC program gets a new internet address whenever its tunnel restarts. It writes that address,
// encrypted with a key only the PC and one saved phone know, into that phone's slot. The phone
// reads the slot when the addresses it remembers no longer answer. This Worker sees neither the
// address nor the key: it stores and returns opaque text.
//
//   GET /v1/<slot>                      -> 200 text, or 404
//   PUT /v1/<slot>  X-Write-Key: <key>  -> 204   (slot = first 32 hex digits of SHA-256(key))
//
// Bindings: SLOTS (KV namespace)

const PATH = /^\/v1\/([0-9a-f]{32})$/;
const WRITE_KEY = /^[0-9a-f]{64}$/;
const VALUE = /^1\.[A-Za-z0-9_-]{64,1024}$/;
const MAX_BODY_BYTES = 1100;
const KEEP_SECONDS = 60 * 60 * 24 * 30;   // a PC that is in use writes again long before that
const HEADERS = {
  'Access-Control-Allow-Origin': '*',
  'Cache-Control': 'no-store',
  'Content-Type': 'text/plain; charset=utf-8',
  'X-Content-Type-Options': 'nosniff',
};

function reply(status, text = '') {
  return new Response(status === 204 ? null : text, { status, headers: HEADERS });
}

async function sha256Hex(text) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const match = PATH.exec(url.pathname);
    if (!match) {
      return url.pathname === '/' ? reply(200, 'PhonePC Remote rendezvous') : reply(404, 'not found');
    }
    const slot = match[1];

    if (request.method === 'GET') {
      // 30 is the shortest time KV lets a location keep an answer
      const value = await env.SLOTS.get(slot, { cacheTtl: 30 });
      return value ? reply(200, value) : reply(404, 'empty');
    }

    if (request.method === 'PUT') {
      const writeKey = request.headers.get('X-Write-Key') || '';
      if (!WRITE_KEY.test(writeKey) || (await sha256Hex(writeKey)).slice(0, 32) !== slot) {
        return reply(403, 'wrong write key');
      }
      const length = Number(request.headers.get('Content-Length'));
      if (!(length > 0 && length <= MAX_BODY_BYTES)) return reply(413, 'too large');
      const value = await request.text();
      if (!VALUE.test(value)) return reply(400, 'bad value');
      try {
        await env.SLOTS.put(slot, value, { expirationTtl: KEEP_SECONDS });
      } catch (e) {
        return reply(503, 'storage busy');   // the PC tries again later
      }
      return reply(204);
    }

    if (request.method === 'OPTIONS') {
      return new Response(null, {
        status: 204,
        headers: { ...HEADERS, 'Access-Control-Allow-Methods': 'GET', 'Access-Control-Max-Age': '86400' },
      });
    }
    return reply(405, 'method not allowed');
  },
};
