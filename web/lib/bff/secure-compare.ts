import { timingSafeEqual } from "node:crypto";

/**
 * 常量时间字符串比较（长度不同直接返回 false）。
 * 用于内部令牌 / 回调签名比对，避免 `===` 的时序侧信道。
 */
export function secureCompare(
  provided: string | null | undefined,
  expected: string,
): boolean {
  if (!provided) return false;
  const a = Buffer.from(provided, "utf8");
  const b = Buffer.from(expected, "utf8");
  if (a.length !== b.length) return false;
  return timingSafeEqual(a, b);
}
