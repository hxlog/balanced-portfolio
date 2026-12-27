/** 门户各页共享的纯格式化函数（无 React / 浏览器依赖）。 */

export function asFiniteNumber(value: unknown): number | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "string" && value.trim() === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

function fixedNumber(value: number, digits: number): string {
  const text = value.toFixed(digits);
  return Number(text) === 0 ? (0).toFixed(digits) : text;
}

export function formatNumber(value: unknown, digits = 2): string {
  const n = asFiniteNumber(value);
  if (n === null) return "—";
  const safeDigits = Math.max(0, Math.min(6, Math.trunc(digits)));
  const text = fixedNumber(n, safeDigits);
  const [whole, fraction] = text.split(".");
  const signedWhole = whole.startsWith("-") ? whole.slice(1) : whole;
  const grouped = signedWhole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${whole.startsWith("-") ? "-" : ""}${grouped}${fraction !== undefined ? `.${fraction}` : ""}`;
}

export function formatSignedNumber(value: unknown, digits = 2): string {
  const n = asFiniteNumber(value);
  if (n === null) return "—";
  const text = formatNumber(n, digits);
  return n > 0 && Number(text.replace(/,/g, "")) !== 0 ? `+${text}` : text;
}

export function formatPercent(value: unknown, digits = 2): string {
  const n = asFiniteNumber(value);
  if (n === null) return "—";
  return `${formatNumber(n, digits)}%`;
}

export function formatSignedPercent(value: unknown, digits = 2): string {
  const n = asFiniteNumber(value);
  if (n === null) return "—";
  return `${formatSignedNumber(n, digits)}%`;
}

/** 将 ISO 时间按北京时间（UTC+8）显示为 YYYY-MM-DD HH:mm。 */
export function formatBeijingDateTime(value: unknown): string {
  if (typeof value !== "string" || !value.trim()) return "—";
  const ms = Date.parse(value);
  if (!Number.isFinite(ms)) return value;
  const bj = new Date(ms + 8 * 3600_000);
  return bj.toISOString().slice(0, 16).replace("T", " ");
}

export function formatDate(value: unknown): string {
  if (typeof value !== "string" || !value.trim()) return "—";
  return /^\d{4}-\d{2}-\d{2}/.test(value) ? value.slice(0, 10) : value;
}

/** 美元金额紧凑显示：$1.23B / $12.3M。 */
export function formatUsdCompact(value: unknown): string {
  const n = asFiniteNumber(value);
  if (n === null) return "—";
  const abs = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (abs >= 1e12) return `${sign}$${(abs / 1e12).toFixed(2)}T`;
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
  return `${sign}$${abs.toFixed(2)}`;
}

/** 与指数估值看板 zoneOfMvi 同一阈值：MVI 越高，机会假设越强。 */
export function mviZoneLabel(value: unknown): string {
  const n = asFiniteNumber(value);
  if (n === null) return "—";
  if (n < 20) return "机会很弱";
  if (n < 40) return "机会偏弱";
  if (n < 60) return "中性";
  if (n < 80) return "机会较强";
  return "机会很强";
}

export type StatusTone = "success" | "warning" | "danger" | "neutral";

export const STATUS_TONE_CLASS: Record<StatusTone, string> = {
  success: "border-success/30 bg-success/10 text-success",
  warning: "border-warning/30 bg-warning/10 text-warning",
  danger: "border-destructive/30 bg-destructive/10 text-destructive",
  neutral: "border-border bg-muted/40 text-muted-foreground",
};

const STATUS_MAP: Record<string, { label: string; tone: StatusTone }> = {
  ok: { label: "正常", tone: "success" },
  fresh: { label: "正常", tone: "success" },
  current: { label: "正常", tone: "success" },
  pass: { label: "通过", tone: "success" },
  passed: { label: "通过", tone: "success" },
  lagging: { label: "滞后", tone: "warning" },
  stale: { label: "过期", tone: "warning" },
  skipped: { label: "跳过", tone: "warning" },
  partial: { label: "部分可用", tone: "warning" },
  warn: { label: "关注", tone: "warning" },
  warning: { label: "关注", tone: "warning" },
  missing: { label: "缺失", tone: "danger" },
  unavailable: { label: "不可用", tone: "danger" },
  error: { label: "异常", tone: "danger" },
  fail: { label: "未通过", tone: "danger" },
  failed: { label: "未通过", tone: "danger" },
};

export function statusDisplay(status: unknown): { label: string; tone: StatusTone } {
  const raw = typeof status === "string" ? status.trim() : "";
  if (!raw) return { label: "未知", tone: "neutral" };
  return STATUS_MAP[raw.toLowerCase()] ?? { label: raw, tone: "neutral" };
}

const SEVERITY_MAP: Record<string, { label: string; tone: StatusTone }> = {
  critical: { label: "严重", tone: "danger" },
  high: { label: "高", tone: "danger" },
  error: { label: "高", tone: "danger" },
  medium: { label: "中", tone: "warning" },
  warn: { label: "中", tone: "warning" },
  warning: { label: "中", tone: "warning" },
  low: { label: "低", tone: "neutral" },
  info: { label: "提示", tone: "neutral" },
};

export function severityDisplay(severity: unknown): { label: string; tone: StatusTone } {
  const raw = typeof severity === "string" ? severity.trim() : "";
  if (!raw) return { label: "未分级", tone: "neutral" };
  return SEVERITY_MAP[raw.toLowerCase()] ?? { label: raw, tone: "neutral" };
}
