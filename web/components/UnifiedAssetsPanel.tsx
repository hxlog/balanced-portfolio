"use client";

import { useCallback, useEffect, useState } from "react";
import { Search } from "lucide-react";
import { getToken } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/empty-state";
import { cn } from "@/lib/utils";

interface AssetRow {
  type: string;
  type_label: string;
  code: string;
  name: string;
  market: string;
  category: string;
  last_date: string | null;
  adjust_available: boolean;
  adjustments: Array<{ value: string; label: string }>;
}

const TYPE_FILTERS = [
  { value: "", label: "全部" },
  { value: "stock", label: "股票" },
  { value: "index", label: "指数" },
  { value: "fund", label: "基金" },
  { value: "etf", label: "ETF" },
];

const ADJUST_OPTIONS = [
  { value: "bfq", label: "不复权" },
  { value: "hfq", label: "后复权" },
];

export function UnifiedAssetsPanel({ className }: { className?: string }) {
  const [q, setQ] = useState("");
  const [type, setType] = useState("");
  const [adjust, setAdjust] = useState("bfq");
  const [rows, setRows] = useState<AssetRow[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const PAGE_SIZE = 30;

  const load = useCallback(async (nextOffset: number) => {
    setLoading(true);
    setError(null);
    const params = new URLSearchParams();
    if (q.trim()) params.set("q", q.trim());
    if (type) params.set("type", type);
    params.set("adjust", adjust);
    params.set("limit", String(PAGE_SIZE));
    params.set("offset", String(nextOffset));
    try {
      const token = getToken();
      const response = await fetch("/api/assets/unified?" + params.toString(), {
        headers: token ? { Authorization: `Bearer ${token}` } : undefined,
      });
      if (!response.ok) throw new Error("请求失败");
      const payload = await response.json();
      setRows((payload?.data ?? []) as AssetRow[]);
      setTotal(Number(payload?.meta?.total ?? 0));
    } catch {
      setError("资产池数据获取失败，请稍后重试");
    } finally {
      setLoading(false);
    }
  }, [q, type, adjust]);

  useEffect(() => {
    const keyword = q.trim();
    const searchable = keyword.length >= 2 || Boolean(type);
    if (!searchable) {
      setRows([]);
      setTotal(0);
      setError(null);
      setLoading(false);
      return;
    }
    const timer = setTimeout(() => void load(offset), 300);
    return () => clearTimeout(timer);
  }, [load, offset, q, type]);

  return (
    <div className={className}>
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[240px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={q}
            onChange={(event) => setQ(event.target.value)}
            placeholder="搜索代码 / 名称（如 600519、沪深300、红利）"
            aria-label="搜索资产代码或名称"
            className="pl-8"
          />
        </div>
        <select
          value={adjust}
          onChange={(event) => setAdjust(event.target.value)}
          aria-label="复权口径"
          className="h-9 rounded-md border border-border bg-background px-2 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {ADJUST_OPTIONS.map((item) => (
            <option key={item.value} value={item.value}>
              {item.label}
            </option>
          ))}
        </select>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-1.5">
        {TYPE_FILTERS.map((item) => (
          <button
            key={item.value || "all"}
            type="button"
            aria-pressed={type === item.value}
            onClick={() => { setType(item.value); setOffset(0); }}
            className={cn(
              "rounded-full border px-3 py-1 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
              type === item.value ? "border-foreground bg-foreground text-background" : "border-border text-muted-foreground hover:bg-muted",
            )}
          >
            {item.label}
          </button>
        ))}
        {total > 0 ? (
          <span className="ml-auto text-xs text-muted-foreground">共 {total} 项</span>
        ) : null}
      </div>

      {!q.trim() && !type ? (
        <div className="mt-6 flex flex-col items-center gap-2 rounded-xl border border-dashed border-border px-4 py-10 text-center">
          <Search className="size-5 text-muted-foreground" />
          <p className="text-sm font-medium">搜索资产池</p>
          <p className="text-xs text-muted-foreground">输入至少 2 个字符的代码或名称，或选择资产类别。</p>
        </div>
      ) : error ? (
        <p className="mt-4 text-sm text-destructive">{error}</p>
      ) : (
        <div className="mt-3 overflow-x-auto rounded-xl border border-border">
          <table className="w-full min-w-[900px] border-collapse text-sm">
            <thead>
              <tr className="border-b border-border bg-muted/40 text-[11px] text-muted-foreground">
                <th className="px-3 py-2 text-left font-medium">类型</th>
                <th className="px-3 py-2 text-left font-medium">代码</th>
                <th className="px-3 py-2 text-left font-medium">名称</th>
                <th className="px-3 py-2 text-left font-medium">市场</th>
                <th className="px-3 py-2 text-left font-medium">分类</th>
                <th className="px-3 py-2 text-right font-medium">最新行情</th>
                <th className="px-3 py-2 text-left font-medium">复权口径</th>
                <th className="px-3 py-2 text-left font-medium">状态</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                Array.from({ length: 6 }).map((_, rowIndex) => (
                  <tr key={`sk-${rowIndex}`} className="border-b border-border/50">
                    {Array.from({ length: 8 }).map((__, colIndex) => (
                      <td key={colIndex} className="px-3 py-2.5">
                        <Skeleton className={colIndex === 2 ? "h-4 w-32" : colIndex === 1 ? "h-4 w-14" : "h-4 w-16"} />
                      </td>
                    ))}
                  </tr>
                ))
              ) : rows.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-3">
                    <EmptyState
                      compact
                      icon={Search}
                      title="没有匹配的资产"
                      description="试试调整关键词或类型筛选。"
                    />
                  </td>
                </tr>
              ) : (
                rows.map((row) => (
                  <tr key={row.type + ":" + row.code} className="border-b border-border/50 last:border-0 hover:bg-muted/40">
                    <td className="px-3 py-2 text-xs text-muted-foreground">{row.type_label}</td>
                    <td className="px-3 py-2 font-mono text-xs">{row.code}</td>
                    <td className="px-3 py-2 text-sm">{row.name}</td>
                    <td className="px-3 py-2 text-xs text-muted-foreground">{row.market || "—"}</td>
                    <td className="px-3 py-2 text-xs text-muted-foreground">{row.category || "—"}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs tabular-nums">{row.last_date ?? "—"}</td>
                    <td className="px-3 py-2 text-xs text-muted-foreground">
                      {row.adjustments.map((item) => item.label).join(" / ")}
                    </td>
                    <td className="px-3 py-2 text-xs">
                      {row.last_date ? (
                        <span className="text-success">可取数</span>
                      ) : row.type === "stock" ? (
                        <span className="text-warning">待回填</span>
                      ) : (
                        <span className="text-muted-foreground">待接入</span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {total > PAGE_SIZE ? (
        <div className="mt-3 flex items-center justify-center gap-3 text-xs">
          <button
            type="button"
            disabled={offset === 0}
            onClick={() => setOffset((value) => Math.max(0, value - PAGE_SIZE))}
            className="rounded-md border border-border px-3 py-1.5 text-muted-foreground disabled:opacity-40"
          >
            上一页
          </button>
          <span className="tabular-nums text-muted-foreground">
            {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} / {total}
          </span>
          <button
            type="button"
            disabled={offset + PAGE_SIZE >= total}
            onClick={() => setOffset((value) => value + PAGE_SIZE)}
            className="rounded-md border border-border px-3 py-1.5 text-muted-foreground disabled:opacity-40"
          >
            下一页
          </button>
        </div>
      ) : null}
    </div>
  );
}
