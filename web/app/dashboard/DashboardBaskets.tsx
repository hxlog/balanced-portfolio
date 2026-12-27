"use client";

/**
 * Dashboard 的「一篮子资产」视图：
 * - 我的方案优先，示例置尾，统一卡片网格，不再分拆成两块；
 * - 卡片真实展示前 5 权重 + 其他环形图、净值缩略线、年化/回撤/夏普/近一年/今年；
 * - 缺失或旧历史保持「— / 暂无」，不用 0 或等权回填；
 * - 保留查看/编辑、复制、管理员重算、删除等权限动作。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Copy, Loader2, RefreshCw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { useAuth } from "@/lib/auth";
import {
  basketErrorMessage,
  copyBasket,
  deleteBasket,
  listBaskets,
  recomputeBasket,
} from "@/lib/basket-api";
import {
  DEMO_BASKET_SECTION_HINT,
  basketAccess,
  basketCopyGuard,
  basketOpenLabel,
  basketUpdatedDate,
  basketViewerFromAuth,
  isDemoBasket,
  splitBasketBoard,
  type BasketAccess,
  type BasketViewer,
} from "@/lib/basket-demo";
import { basketMethodLabel, type BasketRecord } from "@/lib/basket-types";
import {
  formatPct,
  formatRatio,
  formatSignedPct,
} from "@/lib/basket-format";
import {
  computePortfolioPreview,
  type PortfolioPreview,
} from "@/lib/portfolio-preview";
import { SkeletonBlock } from "./DashboardSkeleton";

const REQUEST_TIMEOUT_MS = 12_000;
// 分类序列色（chart-theme palette 前 5 色，与 globals.css --chart-1..5 同值）；
// 不用 --up/--down 语义色，避免把权重分类误读为涨跌方向。
const WEIGHT_COLORS = [
  "var(--chart-1)",
  "var(--chart-2)",
  "var(--chart-3)",
  "var(--chart-4)",
  "var(--chart-5)",
];
const OTHER_COLOR = "var(--weak-foreground)";

function withTimeout<T>(promise: Promise<T>): Promise<T> {
  return Promise.race([
    promise,
    new Promise<never>((_, reject) =>
      setTimeout(() => reject(new Error("请求超时，请重试")), REQUEST_TIMEOUT_MS),
    ),
  ]);
}

function DemoBadge() {
  return (
    <Badge
      variant="outline"
      className="shrink-0 border-primary/35 bg-primary/5 px-1.5 text-[10px] font-normal text-primary"
    >
      示例 · 只读 · 可复制
    </Badge>
  );
}

function WeightDonut({ preview }: { preview: PortfolioPreview }) {
  const slices = preview.weightSlices;
  const total = preview.weightTotal;
  if (!slices.length || total == null || !(total > 0)) {
    return (
      <div className="flex h-[84px] w-[84px] shrink-0 items-center justify-center rounded-full border border-dashed border-border text-[11px] text-muted-foreground">
        暂无
      </div>
    );
  }

  const radius = 17;
  const circumference = 2 * Math.PI * radius;
  let offset = 0;
  const ariaLabel = `当前权重分布：${slices
    .map((slice) => `${slice.label} ${formatPct(slice.weight, 1)}`)
    .join("，")}`;

  return (
    <svg
      viewBox="0 0 48 48"
      className="h-[84px] w-[84px] shrink-0"
      role="img"
      aria-label={ariaLabel}
    >
      <circle
        cx="24"
        cy="24"
        r={radius}
        fill="none"
        stroke="var(--muted)"
        strokeWidth="6"
      />
      {slices.map((slice, index) => {
        const length = (slice.weight / total) * circumference;
        const dash =
          slices.length > 1 ? Math.max(0.5, length - 0.9) : length;
        const circle = (
          <circle
            key={slice.key}
            cx="24"
            cy="24"
            r={radius}
            fill="none"
            strokeWidth="6"
            strokeDasharray={`${dash} ${Math.max(0, circumference - dash)}`}
            strokeDashoffset={-offset}
            transform="rotate(-90 24 24)"
            style={{
              stroke: slice.isRest
                ? OTHER_COLOR
                : WEIGHT_COLORS[index % WEIGHT_COLORS.length],
            }}
          />
        );
        offset += length;
        return circle;
      })}
      <text
        x="24"
        y="23"
        textAnchor="middle"
        style={{
          fill: "var(--foreground)",
          fontSize: 7,
          fontWeight: 700,
        }}
      >
        {formatPct(total, 0)}
      </text>
      <text
        x="24"
        y="30"
        textAnchor="middle"
        style={{ fill: "var(--muted-foreground)", fontSize: 3.6 }}
      >
        权重合计
      </text>
    </svg>
  );
}

function WeightList({ preview }: { preview: PortfolioPreview }) {
  if (preview.topWeights.length === 0) {
    return <p className="text-xs text-muted-foreground">暂无权重</p>;
  }
  const title =
    (preview.weightCount ?? preview.weights.length) > 5 ? "前5大权重" : "当前权重";

  return (
    <div className="min-w-0 text-left">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-2 border-b border-border pb-1 text-[11px] text-muted-foreground">
        <span>{title}</span>
        <span>权重</span>
      </div>
      <ul className="mt-1.5 space-y-1">
        {preview.topWeights.map((weight, index) => (
          <li
            key={weight.key}
            className="grid grid-cols-[10px_minmax(0,1fr)_auto] items-center gap-2 text-[12px]"
          >
            <span
              className="h-2 w-2 rounded-full"
              style={{
                backgroundColor:
                  WEIGHT_COLORS[index % WEIGHT_COLORS.length],
              }}
              aria-hidden="true"
            />
            <span className="truncate text-foreground" title={weight.label}>
              {weight.label}
            </span>
            <span className="font-mono tabular-nums text-muted-foreground">
              {formatPct(weight.weight, 1)}
            </span>
          </li>
        ))}
        {preview.restWeight != null && preview.restWeight > 0 ? (
          <li className="grid grid-cols-[10px_minmax(0,1fr)_auto] items-center gap-2 text-[12px] text-muted-foreground">
            <span
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: OTHER_COLOR }}
              aria-hidden="true"
            />
            <span>其他</span>
            <span className="font-mono tabular-nums">
              {formatPct(preview.restWeight, 1)}
            </span>
          </li>
        ) : null}
      </ul>
    </div>
  );
}

function NavSparkline({ nav }: { nav: PortfolioPreview["nav"] }) {
  if (nav.length < 2) {
    return (
      <div className="flex h-10 items-center text-xs text-muted-foreground">
        {nav.length === 1 ? "净值记录不足" : "暂无净值"}
      </div>
    );
  }

  const values = nav.map((point) => point.nav);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const isFlat = max === min;
  const points = nav
    .map((point, index) => {
      const x = (index / (nav.length - 1)) * 132;
      const y = isFlat
        ? 18
        : 34 - ((point.nav - min) / span) * 32;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const firstDate = nav[0].date;
  const lastDate = nav[nav.length - 1].date;

  return (
    <div className="min-w-0">
      <svg
        viewBox="0 0 132 36"
        className="h-10 w-full"
        preserveAspectRatio="none"
        role="img"
        aria-label={`净值走势 ${firstDate} 至 ${lastDate}`}
      >
        <polyline
          points={points}
          fill="none"
          stroke="var(--primary)"
          strokeWidth="1.6"
          vectorEffect="non-scaling-stroke"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
      <div className="mt-1 flex items-baseline justify-between gap-2 text-[11px] text-muted-foreground tabular-nums">
        <span className="truncate">{firstDate}</span>
        <span className="truncate text-right">{lastDate}</span>
      </div>
    </div>
  );
}

function MetricCell({
  label,
  value,
  kind,
}: {
  label: string;
  value: number | null;
  kind: "signedPct" | "pct" | "ratio";
}) {
  const text =
    value == null
      ? "—"
      : kind === "ratio"
        ? formatRatio(value, 2)
        : kind === "signedPct"
          ? formatSignedPct(value, 1)
          : formatPct(value, 1);
  const tone =
    value == null
      ? "text-muted-foreground"
      : kind === "ratio"
        ? value < 0
          ? "text-down"
          : "text-foreground"
        : value > 0
          ? "text-up"
          : value < 0
            ? "text-down"
            : "text-foreground";

  return (
    <div className="min-w-0 text-left">
      <dt className="whitespace-nowrap text-[11px] text-muted-foreground">
        {label}
      </dt>
      <dd
        className={`mt-0.5 font-mono text-[13px] font-semibold tabular-nums ${tone}`}
        title={value == null ? "暂无可用数据" : undefined}
      >
        {text}
      </dd>
    </div>
  );
}

function BasketCard({
  record,
  access,
  busyId,
  onCopy,
  onDelete,
  onRecompute,
}: {
  record: BasketRecord;
  access: BasketAccess;
  busyId: number | null;
  onCopy: (record: BasketRecord) => void;
  onDelete: (record: BasketRecord) => void;
  onRecompute: (record: BasketRecord) => void;
}) {
  const preview = useMemo(
    () => computePortfolioPreview(record.latest_result),
    [record.latest_result],
  );
  const isDemo = isDemoBasket(record);
  const busy = busyId === record.basket_id;
  const titleId = `basket-${record.basket_id}-title`;

  return (
    <article
      aria-labelledby={titleId}
      className="flex min-w-0 flex-col rounded-xl border border-border bg-card p-5 text-left"
    >
      <header className="flex items-start justify-between gap-3">
        <div className="min-w-0 text-left">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <h2
              id={titleId}
              className="truncate text-[15px] font-semibold tracking-tight text-foreground"
            >
              {record.name}
            </h2>
            {isDemo ? <DemoBadge /> : null}
          </div>
          <p className="mt-1 text-[11px] text-muted-foreground tabular-nums">
            {basketMethodLabel(record.method)} · {record.assets.length} 项资产 ·
            更新 {basketUpdatedDate(record)}
          </p>
        </div>
        <span className="shrink-0 rounded-full border border-border px-2 py-0.5 text-[10px] text-muted-foreground tabular-nums">
          #{record.basket_id}
        </span>
      </header>

      <div className="mt-4 grid grid-cols-[84px_minmax(0,1fr)] items-center gap-4">
        <WeightDonut preview={preview} />
        <WeightList preview={preview} />
      </div>

      <div className="mt-4 rounded-xl border border-border/80 bg-bg-subtle/70 px-3 py-2.5">
        <NavSparkline nav={preview.nav} />
      </div>

      <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3">
        <MetricCell
          label="年化收益"
          value={preview.metrics.cagr}
          kind="signedPct"
        />
        <MetricCell
          label="最大回撤"
          value={preview.metrics.maxDrawdown}
          kind="pct"
        />
        <MetricCell
          label="夏普"
          value={preview.metrics.sharpe}
          kind="ratio"
        />
        <MetricCell
          label="近一年"
          value={preview.metrics.trailingYear}
          kind="signedPct"
        />
        <MetricCell
          label="今年以来"
          value={preview.metrics.ytd}
          kind="signedPct"
        />
      </dl>

      <div className="mt-auto flex flex-wrap items-center gap-2 pt-5">
        <Button asChild size="sm" className="h-8 rounded-lg px-3 text-xs">
          <Link
            href={"/builder?mode=basket&basket=" + record.basket_id}
            prefetch={!access.readOnly}
          >
            {basketOpenLabel(access)}
          </Link>
        </Button>
        <Button
          variant="outline"
          size="sm"
          className="h-8 rounded-lg px-3 text-xs"
          onClick={() => onCopy(record)}
          disabled={busy}
          title={
            access.canCopy ? "复制为自己的篮子" : "登录后可复制示例篮子"
          }
        >
          <Copy className="mr-1 h-3.5 w-3.5" /> 复制
        </Button>
        {access.isDemo && access.canEdit ? (
          <Button
            variant="outline"
            size="sm"
            className="h-8 rounded-lg px-3 text-xs"
            onClick={() => onRecompute(record)}
            disabled={busy}
            title="服务端按当前参数重算示例篮子的最新结果"
          >
            {busy ? (
              <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin motion-reduce:animate-none" />
            ) : (
              <RefreshCw className="mr-1 h-3.5 w-3.5" />
            )}
            重算
          </Button>
        ) : null}
        {access.canDelete ? (
          <Button
            variant="ghost"
            size="sm"
            className="h-8 rounded-lg px-3 text-xs text-destructive hover:text-destructive"
            onClick={() => onDelete(record)}
            disabled={busy}
          >
            <Trash2 className="mr-1 h-3.5 w-3.5" /> 删除
          </Button>
        ) : null}
      </div>
    </article>
  );
}

function BasketsGridSkeleton() {
  return (
    <div
      className="space-y-5"
      role="status"
      aria-label="正在加载篮子方案"
      aria-busy="true"
    >
      <div className="space-y-2 border-b border-border pb-4">
        <SkeletonBlock className="h-6 w-36" />
        <SkeletonBlock className="h-3 w-72 max-w-full" />
      </div>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 2xl:grid-cols-3">
        {Array.from({ length: 6 }).map((_, index) => (
          <div
            key={index}
            className="space-y-4 rounded-xl border border-border bg-card p-5"
          >
            <div className="flex justify-between gap-3">
              <SkeletonBlock className="h-4 w-32" />
              <SkeletonBlock className="h-5 w-10 rounded-full" />
            </div>
            <div className="grid grid-cols-[84px_minmax(0,1fr)] items-center gap-4">
              <SkeletonBlock className="h-[84px] w-[84px] rounded-full" />
              <div className="space-y-2">
                <SkeletonBlock className="h-3 w-20" />
                <SkeletonBlock className="h-3 w-full" />
                <SkeletonBlock className="h-3 w-4/5" />
              </div>
            </div>
            <SkeletonBlock className="h-16 w-full rounded-xl" />
            <div className="grid grid-cols-3 gap-3">
              {Array.from({ length: 5 }).map((_, metricIndex) => (
                <SkeletonBlock
                  key={metricIndex}
                  className="h-10 w-full"
                />
              ))}
            </div>
            <div className="flex gap-2">
              <SkeletonBlock className="h-8 w-14" />
              <SkeletonBlock className="h-8 w-14" />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function DashboardBaskets() {
  const router = useRouter();
  const { userId, isSuperAdmin, ready } = useAuth();
  const viewer: BasketViewer = useMemo(
    () => basketViewerFromAuth({ userId, isSuperAdmin }),
    [userId, isSuperAdmin],
  );

  const [records, setRecords] = useState<BasketRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<BasketRecord | null>(null);
  const [deleting, setDeleting] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const rows = await withTimeout(listBaskets<BasketRecord>());
      setRecords(Array.isArray(rows) ? rows : []);
    } catch (err) {
      setError(basketErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  const loadedForUserRef = useRef<number | null | undefined>(undefined);
  useEffect(() => {
    if (!ready) return;
    if (loadedForUserRef.current === userId) return;
    loadedForUserRef.current = userId;
    void load();
  }, [ready, userId, load]);

  const board = useMemo(
    () => splitBasketBoard(records, viewer),
    [records, viewer],
  );
  const orderedRecords = useMemo(
    () => [...board.mine, ...board.demos],
    [board],
  );

  const requireLogin = useCallback((action: string) => {
    toast.error("请先登录后" + action, {
      description: "登录后可复制示例为自己的篮子，并保存编辑。",
    });
  }, []);

  const onCopy = useCallback(
    async (record: BasketRecord) => {
      const guard = basketCopyGuard(viewer);
      if (!guard.allowed) {
        requireLogin("复制示例篮子");
        return;
      }
      setBusyId(record.basket_id);
      try {
        const created = await copyBasket(record.basket_id);
        toast.success("已复制为自己的篮子", {
          description: "可以在构建器里修改并保存。",
        });
        router.push("/builder?mode=basket&basket=" + created.basket_id);
      } catch (err) {
        toast.error(basketErrorMessage(err));
      } finally {
        setBusyId(null);
      }
    },
    [requireLogin, router, viewer],
  );

  const onDelete = useCallback(
    async (record: BasketRecord) => {
      if (!basketAccess(record, viewer).canDelete) return;
      setBusyId(record.basket_id);
      setDeleting(true);
      try {
        await deleteBasket(record.basket_id);
        toast.success("已删除");
        setDeleteTarget(null);
        await load();
      } catch (err) {
        toast.error(basketErrorMessage(err));
      } finally {
        setDeleting(false);
        setBusyId(null);
      }
    },
    [load, viewer],
  );

  const onRecompute = useCallback(
    async (record: BasketRecord) => {
      setBusyId(record.basket_id);
      try {
        await recomputeBasket(record.basket_id);
        toast.success("已重算示例篮子", {
          description: "列表里的指标已更新为服务端最新结果。",
        });
        await load();
      } catch (err) {
        toast.error(basketErrorMessage(err));
      } finally {
        setBusyId(null);
      }
    },
    [load],
  );

  if (loading) return <BasketsGridSkeleton />;

  if (error) {
    return (
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive">
        <span className="min-w-0 break-words">加载篮子失败：{error}</span>
        <Button
          variant="outline"
          size="sm"
          className="h-8 rounded-lg text-xs"
          onClick={() => void load()}
        >
          重试
        </Button>
      </div>
    );
  }

  const total = orderedRecords.length;
  const loginHint = !viewer.userId ? (
    <p className="text-xs text-muted-foreground">
      游客视图：示例篮子可查看；
      <span className="text-foreground">复制 / 保存需先登录</span>。
    </p>
  ) : board.mine.length === 0 ? (
    <p className="text-xs text-muted-foreground">
      还没有自己的篮子。前往{" "}
      <Link
        className="text-primary underline underline-offset-2"
        href="/builder?mode=basket"
      >
        新建篮子
      </Link>
      ，或复制示例开始。
    </p>
  ) : null;

  return (
    <>
      <div
        id="baskets"
        className="mb-5 scroll-mt-24 border-b border-border pb-4 text-left"
      >
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-[22px] font-semibold tracking-tight text-foreground">
                一篮子资产
              </h1>
              <Badge
                variant="secondary"
                className="font-normal tabular-nums"
              >
                {total} 个
              </Badge>
            </div>
            <p className="mt-1 text-xs text-muted-foreground">
              我的方案优先 · 示例置尾 · 单层配置
            </p>
          </div>
          {viewer.isSuperAdmin ? (
            <span className="text-[11px] text-muted-foreground">
              管理员可重算 / 删除示例
            </span>
          ) : null}
        </div>
        {loginHint ? <div className="mt-3">{loginHint}</div> : null}
      </div>

      {total === 0 ? (
        <div className="rounded-xl border border-dashed border-border bg-card px-5 py-10 text-left text-sm text-muted-foreground">
          暂无篮子方案。
          {viewer.userId ? (
            <>
              前往{" "}
              <Link
                className="text-primary underline underline-offset-2"
                href="/builder?mode=basket"
              >
                新建篮子
              </Link>{" "}
              保存第一份方案。
            </>
          ) : (
            "登录后可保存自己的篮子；示例发布后会显示在这里。"
          )}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 2xl:grid-cols-3">
          {orderedRecords.map((record) => (
            <BasketCard
              key={record.basket_id}
              record={record}
              access={basketAccess(record, viewer)}
              busyId={busyId}
              onCopy={onCopy}
              onDelete={setDeleteTarget}
              onRecompute={onRecompute}
            />
          ))}
        </div>
      )}

      <p
        id="baskets-guide"
        className="mt-6 scroll-mt-24 border-t border-border pt-4 text-[11px] leading-relaxed text-muted-foreground"
      >
        {DEMO_BASKET_SECTION_HINT}。自己的方案可打开编辑或删除；示例可复制后编辑，管理员可重算或维护。
      </p>

      <AlertDialog
        open={deleteTarget != null}
        onOpenChange={(open) => {
          if (!open && !deleting) setDeleteTarget(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除篮子？</AlertDialogTitle>
            <AlertDialogDescription>
              确定删除篮子「{deleteTarget?.name ?? ""}」？该操作不可撤销。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              disabled={deleting}
              onClick={(event) => {
                event.preventDefault();
                if (deleteTarget) void onDelete(deleteTarget);
              }}
            >
              {deleting ? "删除中…" : "确认删除"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
