"use client";

/**
 * /index-valuation 的日频 MVI 面板（mvi_daily_v2）。
 *
 * - 仅展示 bp_mvi_published 已发布的数据（由服务端经 published-mvi 门禁校验后传入）；
 *   未通过样本外检验 / 未发布时只显示研究状态说明，绝不显示分数，也不回退旧周频。
 * - 内容：当前分数 + regime、估值分/风险分分位条、机会公式说明、分块样本外 IC 表
 *   （估值分 / 风险分 / 风险→最大回撤 / MVI 总分）、稳定性与 PIT 口径披露；
 *   「打开图表」复用 MviOverlayModal（MVI × 指数点位双轴）。
 * - 颜色全部来自 chart-theme。
 */
import { useState, type ReactNode } from "react";
import { useTheme } from "next-themes";
import { LineChart as LineChartIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { EChart } from "@/components/EChart";
import { getChartTheme } from "@/lib/chart-theme";
import { buildMviTrendOption } from "@/lib/valuation-chart-model";
import { fetchMvi } from "@/lib/valuation-snapshot";
import type { MviInfo, MviValidation } from "@/lib/valuation-types";
import { MviOverlayModal } from "./mvi-overlay-modal";

function num(value: number | null | undefined, digits = 3): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}

function signed(value: number | null | undefined, digits = 3): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const text = Math.abs(value).toFixed(digits);
  return (value < 0 ? "−" : "+") + text;
}

function pct(value: number | null | undefined, digits = 1): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return (value * 100).toFixed(digits) + "%";
}

function clampScore(value: number | null | undefined): number {
  if (value == null || !Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

function regimeTone(regime: string): string {
  if (regime === "高机会" || regime === "机会偏高") {
    return "border-success/30 bg-success/10 text-success";
  }
  if (regime === "低机会" || regime === "机会偏低") {
    return "border-destructive/30 bg-destructive/10 text-destructive";
  }
  return "border-border bg-muted text-muted-foreground";
}

/** 分位条：0–100 的数值位置 + 端点语义。 */
function ScoreBar({
  value,
  leftLabel,
  rightLabel,
}: {
  value: number | null | undefined;
  leftLabel: string;
  rightLabel: string;
}) {
  const pctValue = clampScore(value);
  return (
    <div>
      <div className="relative mt-1.5 h-1.5 rounded-full bg-muted">
        <div
          className="absolute inset-y-0 left-0 rounded-full bg-primary"
          style={{ width: `${pctValue}%` }}
        />
        <span
          className="absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border border-background bg-foreground"
          style={{ left: `${pctValue}%` }}
          aria-hidden="true"
        />
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-muted-foreground">
        <span>{leftLabel}</span>
        <span>{rightLabel}</span>
      </div>
    </div>
  );
}

function Verdict({ ok }: { ok: boolean | null }) {
  if (ok == null) {
    return <span className="text-xs text-muted-foreground">—</span>;
  }
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium",
        ok
          ? "border-success/30 bg-success/10 text-success"
          : "border-destructive/30 bg-destructive/10 text-destructive",
      )}
    >
      {ok ? "通过" : "未通过"}
    </span>
  );
}

/** 按 mvi_daily_v2 冻结门禁判定的行级结果；字段缺失（旧证据）返回 null。 */
function verdicts(v: MviValidation) {
  const val = v.val_rank_ic;
  const risk = v.risk_rank_ic;
  const mdd = v.risk_mdd_rank_ic;
  const mviIc = v.mvi_rank_ic ?? v.rank_ic;
  const mviIcir = v.mvi_icir ?? v.icir;
  const p = v.p_value;
  return {
    val: val == null ? null : val <= -0.25,
    risk: risk == null ? null : risk <= -0.15,
    mdd: mdd == null ? null : mdd >= 0.2,
    mvi:
      mviIc == null || mviIcir == null || p == null
        ? null
        : mviIc >= 0.35 && mviIcir >= 0.7 && p < 0.01,
  };
}

function Row({
  label,
  ic,
  icir,
  verdict,
  extra,
}: {
  label: string;
  ic: ReactNode;
  icir: ReactNode;
  verdict: ReactNode;
  extra?: ReactNode;
}) {
  return (
    <tr className="border-b border-border/60 last:border-b-0">
      <td className="py-2 pr-3 text-left text-[13px] text-foreground">{label}</td>
      <td className="py-2 px-2 text-right font-mono text-[13px] tabular-nums">{ic}</td>
      <td className="py-2 px-2 text-right font-mono text-[13px] tabular-nums">{icir}</td>
      <td className="py-2 pl-2 text-right">
        <div className="flex items-center justify-end gap-1.5">
          {extra}
          {verdict}
        </div>
      </td>
    </tr>
  );
}

export function MviPanel({
  mvi,
  status = "unpublished",
}: {
  mvi: MviInfo | null;
  /** ok=已发布；unpublished=发布视图为空（门禁未通过/未发布）；unavailable=读取失败，不代表检验结论。 */
  status?: "ok" | "unpublished" | "unavailable";
}) {
  const { resolvedTheme } = useTheme();
  const theme = getChartTheme(resolvedTheme === "dark");
  const [overlayOpen, setOverlayOpen] = useState(false);
  const [liveMvi, setLiveMvi] = useState<MviInfo | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [retryFailed, setRetryFailed] = useState(false);

  const activeMvi = liveMvi ?? mvi;
  const effectiveStatus = liveMvi?.latest ? "ok" : status;
  const latest = activeMvi?.latest ?? null;
  const retry = async () => {
    setRetrying(true);
    setRetryFailed(false);
    try {
      const fetched = await fetchMvi("5y");
      if (fetched?.latest) {
        setLiveMvi(fetched);
      } else {
        setRetryFailed(true);
      }
    } catch {
      setRetryFailed(true);
    } finally {
      setRetrying(false);
    }
  };

  if (!activeMvi || !latest) {
    const unavailable = effectiveStatus === "unavailable";
    return (
      <section
        className="rounded-xl border border-border bg-card p-4 sm:p-5"
        aria-labelledby="mvi-heading"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id="mvi-heading" className="text-base font-medium tracking-tight">
              日频 MVI · 市场机会指数
            </h2>
            <p className="mt-1 text-xs text-muted-foreground">
              {unavailable
                ? "数据暂不可用 · 读取已发布 MVI 失败（不代表样本外检验结论）"
                : "研究阶段 · 尚未通过样本外检验，暂无已发布分数"}
            </p>
          </div>
          <span className="rounded-full border border-border bg-muted px-2.5 py-0.5 text-xs text-muted-foreground">
            {unavailable ? "暂不可用" : "未发布"}
          </span>
        </div>
        {unavailable ? (
          <div className="mt-3 rounded-lg border border-dashed border-border bg-muted/20 px-4 py-5 text-xs leading-relaxed text-muted-foreground">
            <p>
              无法从已发布视图读取 MVI 数据（服务暂时不可用、超时或响应异常）。这不代表
              MVI 未通过样本外检验；接口恢复后将照常展示已发布分数。
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                className="h-8 text-xs"
                onClick={() => void retry()}
                disabled={retrying}
              >
                {retrying ? "重试中…" : "重试"}
              </Button>
              {retryFailed ? (
                <span className="text-[11px] text-muted-foreground">
                  重试仍未取得已发布数据；请稍后再试。
                </span>
              ) : null}
            </div>
          </div>
        ) : (
          <div className="mt-3 rounded-lg border border-dashed border-border bg-muted/20 px-4 py-5 text-xs leading-relaxed text-muted-foreground">
            日频 MVI（mvi_daily_v2）须同时通过估值分、风险分与总分的分块 IC/ICIR、t 检验、
            bootstrap、早/近段稳定性与覆盖率门禁（阈值写死在代码与测试中）后，才会写入
            bp_mvi_published 并在此展示。未达标时不显示分数，也不读取或回退旧周频口径。
          </div>
        )}
      </section>
    );
  }

  const v = activeMvi.validation;
  const versions = verdicts(v);
  const valWeight = v.weights?.mvi_valuation_weight;
  const riskWeight = v.weights?.mvi_risk_weight;
  const wVal = valWeight != null ? valWeight.toFixed(2) : "0.70";
  const wRisk = riskWeight != null ? riskWeight.toFixed(2) : "0.30";
  const trendPoints = activeMvi.history ?? [];
  const trendOption = buildMviTrendOption(trendPoints, theme);
  const early = v.stability?.early;
  const recent = v.stability?.recent;

  return (
    <section
      className="rounded-xl border border-border bg-card p-4 sm:p-5"
      aria-labelledby="mvi-heading"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="mvi-heading" className="text-base font-medium tracking-tight">
            日频 MVI · 市场机会指数
          </h2>
          <p className="mt-1 text-xs text-muted-foreground">
            0 = 机会差，100 = 机会好 · 越高代表未来 {v.horizon_days} 个交易日机会越强
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full border border-primary/30 bg-primary/5 px-2.5 py-0.5 text-xs text-primary">
            已发布 · {latest.method_version}
          </span>
          <Button
            variant="outline"
            size="sm"
            className="h-8 gap-1 text-xs"
            onClick={() => setOverlayOpen(true)}
          >
            <LineChartIcon className="size-3.5" />
            打开图表
          </Button>
        </div>
      </div>

      <div className="mt-4 grid grid-cols-1 gap-5 lg:grid-cols-[290px_minmax(0,1fr)]">
        {/* 左：当前分数与分项 */}
        <div className="min-w-0">
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-[34px] font-semibold leading-none tracking-tight tabular-nums">
              {latest.mvi.toFixed(1)}
            </span>
            <span
              className={cn(
                "rounded-full border px-2 py-0.5 text-xs font-medium",
                regimeTone(latest.regime),
              )}
            >
              {latest.regime || "—"}
            </span>
          </div>
          <div className="mt-1.5 font-mono text-xs tabular-nums text-muted-foreground">
            {latest.as_of} · {latest.method_version}
          </div>

          <div className="mt-4 space-y-3">
            <div>
              <div className="flex items-baseline justify-between text-xs">
                <span className="font-medium text-foreground">估值分</span>
                <span className="font-mono tabular-nums text-foreground">
                  {num(latest.valuation_score, 1)}
                </span>
              </div>
              <ScoreBar
                value={latest.valuation_score}
                leftLabel="0 便宜"
                rightLabel="100 昂贵"
              />
            </div>
            <div>
              <div className="flex items-baseline justify-between text-xs">
                <span className="font-medium text-foreground">风险分</span>
                <span className="font-mono tabular-nums text-foreground">
                  {num(latest.risk_score, 1)}
                </span>
              </div>
              <ScoreBar
                value={latest.risk_score}
                leftLabel="0 冷清"
                rightLabel="100 过热"
              />
            </div>
          </div>

          <p className="mt-3 text-xs leading-relaxed text-muted-foreground">
            机会 MVI = {wVal} × (100 − 估值分) + {wRisk} × (100 − 风险分)。
            估值分是 4 只宽基 PE(TTM) 756 日滚动分位的均值；风险分是 250 日乖离率分位与
            120 日涨幅分位的等权合成。估值越贵、情绪越过热，机会分越低。
          </p>

          <div className="mt-4">
            <div className="mb-1 flex items-center justify-between text-xs text-muted-foreground">
              <span>日频走势</span>
              <span className="font-mono tabular-nums">{trendPoints.length} 点</span>
            </div>
            <EChart option={trendOption} style={{ height: 88, width: "100%" }} />
          </div>
        </div>

        {/* 右：样本外检验证据（IC 表） */}
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">样本外检验 · IC 表</span>
            <span>{v.blocks ?? "—"} 个标签成熟年块</span>
            <span>n = {v.n}</span>
            <span>基准 {v.benchmark}</span>
            <span>远期窗口 {v.horizon_days} 交易日</span>
          </div>

          <div className="mt-2 overflow-x-auto">
            <table className="w-full min-w-[420px] border-collapse">
              <thead>
                <tr className="border-b border-border">
                  <th className="py-1.5 pr-3 text-left text-[11px] font-medium text-muted-foreground">
                    检验（purged 年块均值）
                  </th>
                  <th className="py-1.5 px-2 text-right text-[11px] font-medium text-muted-foreground">
                    分块 IC
                  </th>
                  <th className="py-1.5 px-2 text-right text-[11px] font-medium text-muted-foreground">
                    ICIR
                  </th>
                  <th className="py-1.5 pl-2 text-right text-[11px] font-medium text-muted-foreground">
                    判定
                  </th>
                </tr>
              </thead>
              <tbody>
                <Row
                  label="估值分 → 未来 252 日收益"
                  ic={signed(v.val_rank_ic)}
                  icir={signed(v.val_icir, 2)}
                  verdict={<Verdict ok={versions.val} />}
                />
                <Row
                  label="风险分 → 未来 252 日收益"
                  ic={signed(v.risk_rank_ic)}
                  icir={signed(v.risk_icir, 2)}
                  verdict={<Verdict ok={versions.risk} />}
                />
                <Row
                  label="风险分 → 未来最大回撤"
                  ic={signed(v.risk_mdd_rank_ic)}
                  icir="—"
                  verdict={<Verdict ok={versions.mdd} />}
                />
                <Row
                  label="MVI 总分 → 未来 252 日收益"
                  ic={signed(v.mvi_rank_ic ?? v.rank_ic)}
                  icir={signed(v.mvi_icir ?? v.icir, 2)}
                  verdict={<Verdict ok={versions.mvi} />}
                  extra={
                    v.p_value != null ? (
                      <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                        p = {v.p_value.toFixed(4)}
                      </span>
                    ) : null
                  }
                />
              </tbody>
            </table>
          </div>

          <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-xs sm:grid-cols-4">
            <div>
              <dt className="text-muted-foreground">块符号一致性</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-foreground">
                {pct(v.block_sign_consistency)}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">t 统计量</dt>
              <dd className="mt-0.5 font-mono tabular-nums text-foreground">
                {num(v.mvi_t_stat, 2)}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">
                早段 MVI IC{v.stability?.split_year != null ? `（<${v.stability.split_year}）` : ""}
              </dt>
              <dd className="mt-0.5 font-mono tabular-nums text-foreground">
                {signed(early?.mvi_mean_ic)}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">
                近段 MVI IC{v.stability?.split_year != null ? `（≥${v.stability.split_year}）` : ""}
              </dt>
              <dd className="mt-0.5 font-mono tabular-nums text-foreground">
                {signed(recent?.mvi_mean_ic)}
              </dd>
            </div>
          </dl>

          <p className="mt-3 text-[11.5px] leading-relaxed text-muted-foreground">
            门禁阈值、purged 年块（按标签成熟年）、bootstrap 与早/近段稳定性检验写死在
            bp_api/quant/mvi_daily_v2.py 与测试中；达标后由 auto_gate:{latest.method_version}
            自动写入 bp_mvi_publication，公开读取只走 bp_mvi_published 视图。
            PIT 口径：{v.pit_basis ?? "—"}
            {v.pit_complete === false ? "（非 point-in-time 完整历史）" : "（PIT 完整）"}
            {v.lookahead_free === true ? " · lookahead_free=true" : ""}。
            {v.retrospective === true ? " 该指数标记为 retrospective，不参与门禁通过。" : ""}
          </p>
        </div>
      </div>

      <MviOverlayModal open={overlayOpen} onOpenChange={setOverlayOpen} mvi={activeMvi} />
    </section>
  );
}
