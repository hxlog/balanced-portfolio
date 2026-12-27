import { extractApiError } from "./api-error";

const STATUS_FALLBACK: Record<number, string> = {
  400: "请求参数不完整，请调整筛选条件后重试",
  401: "需要登录后才能访问",
  403: "页面安全校验已失效，请刷新页面后重试",
  404: "数据接口不存在",
  429: "请求过于频繁，请稍后再试",
  502: "数据服务暂时不可用，请稍后重试",
};

export function fallbackForStatus(status: number): string {
  return STATUS_FALLBACK[status] ?? "数据暂时无法获取，请稍后重试";
}

/** 统一请求站内 BFF JSON：同源 Cookie 自动携带，非 2xx 抛出可展示消息。 */
export async function fetchBffJson<T = unknown>(
  path: string,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(path, {
    cache: "no-store",
    headers: { Accept: "application/json" },
    credentials: "same-origin",
    signal,
  });
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    throw new Error(extractApiError(payload, fallbackForStatus(response.status)));
  }
  return payload as T;
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError"
    || (typeof error === "object" && error !== null && (error as { name?: unknown }).name === "AbortError");
}
