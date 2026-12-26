/**
 * 分布式/内存双模限流与并发控制（零外部 npm 依赖）。
 *
 * - 若配置 `REDIS_URL` 且可达，使用最小 RESP2 TCP 客户端执行原子 INCR + EXPIRE / DECR；
 * - 若未配置或连接不可达，自动降级为进程内滑动窗口与并发槽位，绝不阻断业务与单测。
 */

import net from "node:net";
import tls from "node:tls";

export interface RateLimitResult {
  allowed: boolean;
  limit: number;
  remaining: number;
  resetAtSec: number;
  retryAfterSec: number;
}

export interface ConcurrencySlot {
  acquired: boolean;
  current: number;
  release: () => Promise<void>;
}

const memWindows = new Map<string, number[]>();
const memConcurrency = new Map<string, number>();

export function resetMemoryRateLimiters(): void {
  memWindows.clear();
  memConcurrency.clear();
}

export function shanghaiDateString(now = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const year = parts.find((p) => p.type === "year")?.value ?? "1970";
  const month = parts.find((p) => p.type === "month")?.value ?? "01";
  const day = parts.find((p) => p.type === "day")?.value ?? "01";
  return `${year}-${month}-${day}`;
}

export function shanghaiMidnightResetEpochSec(now = new Date()): number {
  const dateStr = shanghaiDateString(now);
  const todayUtcMidnight = Date.parse(`${dateStr}T00:00:00+08:00`);
  const nextMidnightMs = todayUtcMidnight + 24 * 60 * 60 * 1000;
  return Math.ceil(nextMidnightMs / 1000);
}

export function rateLimitHeaders(result: RateLimitResult): Record<string, string> {
  const headers: Record<string, string> = {
    "X-RateLimit-Limit": String(result.limit),
    "X-RateLimit-Remaining": String(Math.max(0, result.remaining)),
    "X-RateLimit-Reset": String(result.resetAtSec),
  };
  if (!result.allowed && result.retryAfterSec > 0) {
    headers["Retry-After"] = String(result.retryAfterSec);
  }
  return headers;
}

// ---------------------------------------------------------------------------
// Minimal RESP2 client (single command / short pipeline with 800ms timeout)
// ---------------------------------------------------------------------------
function encodeRespCommand(args: Array<string | number>): string {
  let out = `*${args.length}\r\n`;
  for (const arg of args) {
    const str = String(arg);
    const bytes = Buffer.byteLength(str, "utf8");
    out += `$${bytes}\r\n${str}\r\n`;
  }
  return out;
}

async function execRedisPipeline(
  commands: Array<Array<string | number>>,
): Promise<Array<number | string | null> | null> {
  const rawUrl = process.env.REDIS_URL?.trim();
  if (!rawUrl) return null;

  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return null;
  }

  const useTls = parsed.protocol === "rediss:";
  const host = parsed.hostname || "127.0.0.1";
  const port = Number(parsed.port || (useTls ? 6380 : 6379));
  const password = parsed.password ? decodeURIComponent(parsed.password) : "";
  const dbIndex =
    parsed.pathname && parsed.pathname.length > 1
      ? Number(parsed.pathname.slice(1))
      : 0;

  const preamble: Array<Array<string | number>> = [];
  if (password) preamble.push(["AUTH", password]);
  if (Number.isInteger(dbIndex) && dbIndex > 0) preamble.push(["SELECT", dbIndex]);
  const allCmds = [...preamble, ...commands];

  return await new Promise((resolve) => {
    let settled = false;
    const finish = (val: Array<number | string | null> | null) => {
      if (settled) return;
      settled = true;
      socket.destroy();
      resolve(val);
    };

    const socket = useTls
      ? tls.connect({ host, port, servername: host })
      : net.connect({ host, port });

    socket.setTimeout(800);
    let buf = Buffer.alloc(0);
    const results: Array<number | string | null> = [];
    let offset = 0;

    const tryParse = () => {
      while (results.length < allCmds.length) {
        const lineEnd = buf.indexOf("\r\n", offset);
        if (lineEnd === -1) return false;
        const prefix = String.fromCharCode(buf[offset]);
        const line = buf.subarray(offset + 1, lineEnd).toString("utf8");
        if (prefix === ":") {
          results.push(Number(line));
          offset = lineEnd + 2;
        } else if (prefix === "+") {
          results.push(line);
          offset = lineEnd + 2;
        } else if (prefix === "-") {
          return finish(null), true;
        } else if (prefix === "$") {
          const len = Number(line);
          if (len === -1) {
            results.push(null);
            offset = lineEnd + 2;
          } else {
            const endPos = lineEnd + 2 + len + 2;
            if (buf.length < endPos) return false;
            results.push(buf.subarray(lineEnd + 2, lineEnd + 2 + len).toString("utf8"));
            offset = endPos;
          }
        } else {
          return finish(null), true;
        }
      }
      finish(results.slice(preamble.length));
      return true;
    };

    socket.on("connect", () => {
      const payload = allCmds.map(encodeRespCommand).join("");
      socket.write(payload);
    });
    socket.on("data", (chunk: Buffer) => {
      buf = Buffer.concat([buf, chunk]);
      tryParse();
    });
    socket.on("timeout", () => finish(null));
    socket.on("error", () => finish(null));
  });
}

// ---------------------------------------------------------------------------
// Sliding-window / fixed-window rate limiter
// ---------------------------------------------------------------------------
export async function checkSlidingWindowLimit(
  key: string,
  limit: number,
  windowSec = 60,
): Promise<RateLimitResult> {
  const safeLimit = Math.max(1, Math.floor(limit));
  const safeWin = Math.max(1, Math.floor(windowSec));
  const nowMs = Date.now();
  const nowSec = Math.floor(nowMs / 1000);
  const bucket = Math.floor(nowSec / safeWin);
  const resetAtSec = (bucket + 1) * safeWin;
  const retryAfterSec = Math.max(1, resetAtSec - nowSec);

  const redisKey = `bp:rl:${key}:${bucket}`;
  const redisRes = await execRedisPipeline([
    ["INCR", redisKey],
    ["EXPIRE", redisKey, safeWin + 5],
  ]);

  if (redisRes && typeof redisRes[0] === "number") {
    const count = redisRes[0];
    const allowed = count <= safeLimit;
    return {
      allowed,
      limit: safeLimit,
      remaining: Math.max(0, safeLimit - count),
      resetAtSec,
      retryAfterSec: allowed ? 0 : retryAfterSec,
    };
  }

  // Fallback: true sliding window in memory
  const cutoff = nowMs - safeWin * 1000;
  const hits = (memWindows.get(key) ?? []).filter((ts) => ts > cutoff);
  if (hits.length >= safeLimit) {
    memWindows.set(key, hits);
    const oldestMs = hits[0] ?? nowMs;
    const memResetSec = Math.ceil((oldestMs + safeWin * 1000) / 1000);
    return {
      allowed: false,
      limit: safeLimit,
      remaining: 0,
      resetAtSec: memResetSec,
      retryAfterSec: Math.max(1, Math.ceil((oldestMs + safeWin * 1000 - nowMs) / 1000)),
    };
  }
  hits.push(nowMs);
  memWindows.set(key, hits);
  return {
    allowed: true,
    limit: safeLimit,
    remaining: Math.max(0, safeLimit - hits.length),
    resetAtSec: Math.ceil((nowMs + safeWin * 1000) / 1000),
    retryAfterSec: 0,
  };
}

// ---------------------------------------------------------------------------
// Concurrency limiter (max N in-flight per subject)
// ---------------------------------------------------------------------------
export async function acquireConcurrencySlot(
  key: string,
  maxConcurrent: number,
  ttlSec = 30,
): Promise<ConcurrencySlot> {
  const cap = Math.max(1, Math.floor(maxConcurrent));
  const redisKey = `bp:conc:${key}`;
  const incRes = await execRedisPipeline([
    ["INCR", redisKey],
    ["EXPIRE", redisKey, ttlSec],
  ]);

  if (incRes && typeof incRes[0] === "number") {
    const count = incRes[0];
    if (count > cap) {
      await execRedisPipeline([["DECR", redisKey]]);
      return { acquired: false, current: count - 1, release: async () => undefined };
    }
    let released = false;
    return {
      acquired: true,
      current: count,
      release: async () => {
        if (released) return;
        released = true;
        await execRedisPipeline([["DECR", redisKey]]);
      },
    };
  }

  const current = memConcurrency.get(key) ?? 0;
  if (current >= cap) {
    return { acquired: false, current, release: async () => undefined };
  }
  memConcurrency.set(key, current + 1);
  let released = false;
  return {
    acquired: true,
    current: current + 1,
    release: async () => {
      if (released) return;
      released = true;
      const cur = memConcurrency.get(key) ?? 0;
      if (cur <= 1) memConcurrency.delete(key);
      else memConcurrency.set(key, cur - 1);
    },
  };
}

export async function checkRedisDailyQuota(
  subjectKey: string,
  dailyQuota: number,
): Promise<{ used: number; allowed: boolean } | null> {
  const dateStr = shanghaiDateString();
  const redisKey = `bp:quota:${subjectKey}:${dateStr}`;
  const res = await execRedisPipeline([
    ["INCR", redisKey],
    ["EXPIRE", redisKey, 36 * 3600],
  ]);
  if (!res || typeof res[0] !== "number") return null;
  const used = res[0];
  if (used > dailyQuota) {
    await execRedisPipeline([["DECR", redisKey]]);
    return { used: dailyQuota, allowed: false };
  }
  return { used, allowed: true };
}
