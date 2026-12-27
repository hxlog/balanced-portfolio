"use client";

/**
 * 公共「资产池」检索面板（/assets，只读）。
 *
 * - 懒加载：打开页面不发起任何请求；只有输入 ≥2 个字符的关键字，或选择
 *   资产类别 / 市场筛选后才查询（BFF `/api/bff/assets/search` → FastAPI
 *   `/api/assets/unified` 同口径守卫：q ≥ 2 或显式过滤，limit ≤ 30）。
 * - 分页每次 30 条；失败给出可重试的错误态；不展示任何连接/账户信息。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { RotateCcw, Search } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

interface AssetRow {
  type: string;
  code: string;
  name: string;
  market: string;
  category: string;
  last_date: string | null;
  adjust_available?: boolean;
  adjustments?: Array<{ value: string; label: string }>;
}

const PAGE_SIZE = 30;

const TYPE_FILTERS = [
  { value: "", label: "全部" },
  { value: "stock", label: "股票" },
  { value: "index", label: "指数" },
  { value: "fund", label: "基金" },
  { value: "etf", label: "ETF" },
];

const MARKET_OPTIONS = [
  { value: "", label: "全部市场" },
  { value: "SH", label: "上交所 SH" },
  { value: "SZ", label: "深交所 SZ" },
  { value: "BJ", label: "北交所 BJ" },
  { value: "HK", label: "港交所 HK" },
  { value: "US", label: "美股 US" },
  { value: "CSI", label: "中证 CSI" },
  { value: "CNI", label: "国证 CNI" },
  { value: "CN", label: "场外基金/ETF CN" },
  { value: "GLOBAL", label: "海外/全球" },
];

const TYPE_LABEL: Record<string, string> = {
  stock: "股票",
  index: "指数",
  fund: "基金",
  etf: "ETF",
};

const ADJUST_OPTIONS = [
  { value: "bfq", label: "不复权 bfq" },
  { value: "hfq", label: "后复权 hfq" },
];

export function PublicAssetsPanel() {
  const [q, setQ] = useState("");
  const [type, setType] = useState("");
  const [market, setMarket] = useState("");
  const [adjust, setAdjust] = useState("bfq");
  const [offset, setOffset] = useState(0);
  const [rows, setRows] = useState<AssetRow[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retryTick, setRetryTick] = useState(0);
  const requestRef = useRef(0);

  const keyword = q.trim();
  const searchable = keyword.length >= 2 || Boolean(type) || Boolean(market);

  const load = useCallback(async () => {
    const params = new URLSearchParams();
    if (keyword.length >= 2) params.set("q", keyword);
    if (type) params.set("category", type);
    if (market) params.set("market", market);
    params.set("adjust", adjust);
    params.set("limit", String(PAGE_SIZE));
    params.set("offset", String(offset));

    const ticket = ++requestRef.current;
    setLoading(true);
    setError(null);
    try {
      const response = await fetch("/api/bff/assets/search?" + params.toString(), {
        cache: "no-store",
      });
      if (!response.ok) throw new Error("assets " + response.status);
      const payload = (await response.json()) as {
        data?: AssetRow[];
        meta?: { total?: number };
      };
      if (ticket !== requestRef.current) return;
      setRows(Array.isArray(payload.data) ? payload.data : []);
      setTotal(Number(payload.meta?.total ?? 0));
    } catch {
      if (ticket !== requestRef.current) return;
      setRows([]);
      setTotal(0);
      setError("资产池检索暂时不可用，请稍后重试。");
    } finally {
      if (ticket === requestRef.current) setLoading(false);
    }
  }, [adjust, keyword, market, offset, type]);

  useEffect(() => {
    if (!searchable) {
      requestRef.current += 1;
      setRows([]);
      setTotal(0);
      setError(null);
      setLoading(false);
      return;
    }
    const timer = setTimeout(() => void load(), 250);
    return () => clearTimeout(timer);
  }, [load, retryTick, searchable]);

  const changeQuery = (next: () => void) => {
    setOffset(0);
    next();
  };

  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(total, offset + rows.length);

  return (
    <div>
      <div className="rounded-xl border border-border bg-card p-4 sm:p-5">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[240px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={q}
              onChange={(event) => changeQuery(() => setQ(event.target.value))}
              placeholder="搜索代码 / 名称（如 600519、沪深300、红利），至少 2 个字符"
              aria-label="搜索资产代码或名称"
              className="pl-8"
            />
          </div>
          <select
            value={market}
            onChange={(event) => changeQuery(() => setMarket(event.target.value))}
            aria-label="市场筛选"
            className="h-9 rounded-md border border-border bg-background px-2 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {MARKET_OPTIONS.map((item) => (
              <option key={item.value || "all"} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
          <select
            value={adjust}
            onChange={(event) => changeQuery(() => setAdjust(event.target.value))}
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
              onClick={() => changeQuery(() => setType(item.value))}
              className={cn(
                "rounded-full border px-3 py-1 text-xs transition-colors",
                type === item.value
                  ? "border-primary/40 bg-primary/10 font-medium text-primary"
                  : "border-border text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {item.label}
            </button>
          ))}
          <span className="ml-auto text-xs tabular-nums text-muted-foreground">
            {searchable && !loading && !error ? "共 " + total + " 条" : ""}
          </span>
        </div>
      </div>

      <div className="mt-4">
        {!searchable ? (
          <EmptyState
            icon={Search}
            title="输入关键字或选择筛选条件开始检索"
            description="本页按需查询，不会在打开时预加载全量资产；输入至少 2 个字符或选择类别 / 市场后返回分页结果。"
          />
        ) : error ? (
          <div className="rounded-xl border border-border bg-card p-6 text-center">
            <p className="text-sm text-muted-foreground">{error}</p>
            <Button
              variant="outline"
              size="sm"
              className="mt-3 h-8 text-xs"
              onClick={() => setRetryTick((tick) => tick + 1)}
            >
              <RotateCcw className="mr-1 size-3" />
              重试
            </Button>
          </div>
        ) : loading && rows.length === 0 ? (
          <div className="overflow-hidden rounded-xl border border-border bg-card" aria-busy="true">
            <div className="space-y-0">
              {Array.from({ length: 8 }).map((_, index) => (
                <div key={index} className="flex items-center gap-4 border-b border-border/50 px-4 py-3 last:border-0">
                  <Skeleton className="h-4 w-12" />
                  <Skeleton className="h-4 w-20" />
                  <Skeleton className="h-4 flex-1" />
                  <Skeleton className="h-4 w-16" />
                </div>
              ))}
            </div>
          </div>
        ) : rows.length === 0 ? (
          <EmptyState
            title="没有匹配的资产"
            description="尝试更换关键字，或放宽类别 / 市场筛选。"
          />
        ) : (
          <div className="overflow-hidden rounded-xl border border-border bg-card">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[680px] border-collapse text-sm">
                <thead>
                  <tr className="border-b border-border text-xs text-muted-foreground">
                    <th className="px-4 py-2.5 text-left font-medium">名称</th>
                    <th className="px-3 py-2.5 text-left font-medium">代码</th>
                    <th className="px-3 py-2.5 text-left font-medium">类型</th>
                    <th className="px-3 py-2.5 text-left font-medium">市场</th>
                    <th className="px-3 py-2.5 text-left font-medium">分类</th>
                    <th className="px-3 py-2.5 text-right font-medium">最新行情</th>
                    <th className="px-4 py-2.5 text-right font-medium">复权</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr
                      key={row.type + ":" + row.code}
                      className="border-b border-border/50 last:border-0 hover:bg-muted/40"
                    >
                      <td className="px-4 py-2.5">
                        <span className="font-medium">
                          {row.type === "index" ? (
                            <Link
                              href={"/index-valuation/" + encodeURIComponent(row.code)}
                              className="hover:text-primary"
                            >
                              {row.name}
                            </Link>
                          ) : (
                            row.name
                          )}
                        </span>
                      </td>
                      <td className="px-3 py-2.5 font-mono text-xs tabular-nums">{row.code}</td>
                      <td className="px-3 py-2.5">
                        <Badge variant="outline" className="text-[11px] font-normal">
                          {TYPE_LABEL[row.type] ?? row.type}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 text-xs text-muted-foreground">{row.market || "—"}</td>
                      <td className="px-3 py-2.5 text-xs text-muted-foreground">{row.category || "—"}</td>
                      <td className="px-3 py-2.5 text-right font-mono text-xs tabular-nums">
                        {row.last_date ?? "—"}
                      </td>
                      <td className="px-4 py-2.5 text-right text-xs text-muted-foreground">
                        {row.type === "stock"
                          ? row.adjust_available
                            ? "bfq / hfq"
                            : "bfq"
                          : "bfq"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
              <span className="tabular-nums">
                {from}–{to} / 共 {total} 条
              </span>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  className="h-7 text-xs"
                  disabled={offset <= 0 || loading}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                >
                  上一页
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  className="h-7 text-xs"
                  disabled={offset + rows.length >= total || loading}
                  onClick={() => setOffset(offset + PAGE_SIZE)}
                >
                  下一页
                </Button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
