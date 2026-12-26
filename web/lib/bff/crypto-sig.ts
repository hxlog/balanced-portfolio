/**
 * Web-Crypto HMAC-SHA256 签名工具（同时兼容 Next.js proxy.ts 与 Node.js Route Handlers）。
 *
 * 用于签发与校验防 F12 反爬 `bp_bff_sig` Cookie 以及 GitHub OAuth state/session Cookie。
 */

export const BFF_SIG_COOKIE = "bp_bff_sig";
export const BFF_SIG_TTL_SEC = 2 * 60 * 60; // 2 hours
export const BFF_SIG_REFRESH_AFTER_SEC = 15 * 60; // refresh if older than 15 minutes

const encoder = new TextEncoder();

function signingSecret(): string {
  const s =
    process.env.BP_BFF_SECRET?.trim() ||
    process.env.BP_JWT_SECRET?.trim() ||
    "";
  if (s) return s;
  if (process.env.NODE_ENV === "production") {
    throw new Error("BP_BFF_SECRET or BP_JWT_SECRET must be set in production");
  }
  return "dev-bp-bff-signing-key-not-for-production-use";
}

function toHex(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let out = "";
  for (let i = 0; i < bytes.length; i += 1) {
    out += bytes[i]!.toString(16).padStart(2, "0");
  }
  return out;
}

function timingSafeEqualHex(a: string, b: string): boolean {
  if (a.length !== b.length || a.length === 0) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

async function hmacHex(payload: string, domain: string): Promise<string> {
  const keyData = encoder.encode(`${domain}:${signingSecret()}`);
  const key = await globalThis.crypto.subtle.importKey(
    "raw",
    keyData,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sig = await globalThis.crypto.subtle.sign("HMAC", key, encoder.encode(payload));
  return toHex(sig);
}

export function randomHex(byteLength = 12): string {
  const arr = new Uint8Array(byteLength);
  globalThis.crypto.getRandomValues(arr);
  return toHex(arr.buffer);
}

export async function signBffCookie(nowSec = Math.floor(Date.now() / 1000)): Promise<string> {
  const nonce = randomHex(12);
  const body = `${nowSec}.${nonce}`;
  const sig = await hmacHex(body, "bp-bff-sig:v1");
  return `${body}.${sig}`;
}

export interface BffSigVerifyResult {
  valid: boolean;
  issuedAtSec: number;
  nonce: string;
  needsRefresh: boolean;
}

export async function verifyBffCookie(
  rawCookie: string | undefined | null,
  nowSec = Math.floor(Date.now() / 1000),
): Promise<BffSigVerifyResult> {
  if (!rawCookie) {
    return { valid: false, issuedAtSec: 0, nonce: "", needsRefresh: true };
  }
  const parts = rawCookie.trim().split(".");
  if (parts.length !== 3) {
    return { valid: false, issuedAtSec: 0, nonce: "", needsRefresh: true };
  }
  const [tsRaw, nonce, sig] = parts;
  const issuedAtSec = Number(tsRaw);
  if (!Number.isInteger(issuedAtSec) || issuedAtSec <= 0 || !nonce || !sig) {
    return { valid: false, issuedAtSec: 0, nonce: "", needsRefresh: true };
  }
  if (issuedAtSec > nowSec + 60) {
    return { valid: false, issuedAtSec: 0, nonce: "", needsRefresh: true };
  }
  const age = nowSec - issuedAtSec;
  if (age > BFF_SIG_TTL_SEC) {
    return { valid: false, issuedAtSec, nonce, needsRefresh: true };
  }
  const expected = await hmacHex(`${tsRaw}.${nonce}`, "bp-bff-sig:v1");
  if (!timingSafeEqualHex(sig, expected)) {
    return { valid: false, issuedAtSec: 0, nonce: "", needsRefresh: true };
  }
  return {
    valid: true,
    issuedAtSec,
    nonce,
    needsRefresh: age >= BFF_SIG_REFRESH_AFTER_SEC,
  };
}

export async function signPayloadToken(
  payloadObj: Record<string, unknown>,
  domain: string,
): Promise<string> {
  const jsonStr = JSON.stringify(payloadObj);
  const b64 = Buffer.from(jsonStr, "utf8").toString("base64url");
  const sig = await hmacHex(b64, domain);
  return `${b64}.${sig}`;
}

export async function verifyPayloadToken<T extends Record<string, unknown>>(
  raw: string | undefined | null,
  domain: string,
): Promise<T | null> {
  if (!raw) return null;
  const dot = raw.lastIndexOf(".");
  if (dot <= 0) return null;
  const b64 = raw.slice(0, dot);
  const sig = raw.slice(dot + 1);
  const expected = await hmacHex(b64, domain);
  if (!timingSafeEqualHex(sig, expected)) return null;
  try {
    const parsed = JSON.parse(Buffer.from(b64, "base64url").toString("utf8")) as T;
    if (!parsed || typeof parsed !== "object") return null;
    if (typeof parsed.exp === "number" && Math.floor(Date.now() / 1000) > parsed.exp) {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}
