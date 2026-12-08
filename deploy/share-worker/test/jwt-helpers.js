// Test helpers: RSA key pairs and compact JWS signing (synthetic keys only).

const ALG = { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' };

export function b64url(bytes) {
  return Buffer.from(bytes).toString('base64url');
}

export async function makeKeyPair(kid) {
  const pair = await crypto.subtle.generateKey(
    { ...ALG, modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]) },
    true,
    ['sign', 'verify'],
  );
  const pub = await crypto.subtle.exportKey('jwk', pair.publicKey);
  return {
    privateKey: pair.privateKey,
    jwk: { kty: pub.kty, n: pub.n, e: pub.e, kid, alg: 'RS256', use: 'sig' },
  };
}

// header/payload: objects (JSON-encoded) or strings (used verbatim).
export async function signJwt(privateKey, header, payload) {
  const enc = new TextEncoder();
  const part = (v) => b64url(enc.encode(typeof v === 'string' ? v : JSON.stringify(v)));
  const signingInput = `${part(header)}.${part(payload)}`;
  const sig = await crypto.subtle.sign(ALG, privateKey, enc.encode(signingInput));
  return `${signingInput}.${b64url(new Uint8Array(sig))}`;
}
