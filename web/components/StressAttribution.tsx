"use client";

import { useEffect, useId, useMemo, useState } from "react";
import { cn } from "@/lib/utils";
import {
  extractStressWindows,
  stressWindowTotals,
  type StressWindow,
} from "@/lib/portfolio-preview";

function fmtPp(value: number): string {
  const rounded = Math.abs(value) < 0.005 ? 0 : value;
  return `${rounded > 0 ? "+" : ""}${rounded.toFixed(2)} pp`;
}

function toneText(value: number): string {
  return value > 0 ? "text-up" : value < 0 ? "text-down" : "text-foreground";
}

function SummaryCell({
  label,
  raw,
}: {
  label: string;
  raw: number;
}) {
  return (
    <div className="min-w-0 rounded-xl border border-border bg-bg-subtle/60 px-3.5 py-3">
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd
        className={cn(
          "mt-1 font-mono text-sm font-semibold tabular-nums",
          toneText(raw),
        )}
      >
        {fmtPp(raw)}
      </dd>
    </div>
  );
}

/**
 * Reusable historical stress attribution.
 *
 * Expects backend-precomputed `stress_windows` with signed percentage-point
 * decompositions. This component only formats the actual values and checks net
 * reconciliation; it never rescales contributions or backfills missing data.
 */
export function StressAttribution({
  metrics,
  windows,
  nameMap,
  className,
}: {
  /** Object containing `stress_windows` or `portfolio.stress_windows`. */
  metrics?: unknown;
  /** Already-extracted windows; takes precedence over `metrics`. */
  windows?: StressWindow[];
  nameMap?: Record<string, string>;
  className?: string;
}) {
  const selectId = useId();
  const list = useMemo(
    () => windows ?? extractStressWindows(metrics),
    [windows, metrics],
  );
  const [selectedIndex, setSelectedIndex] = useState(0);

  useEffect(() => {
    if (list.length === 0) {
      if (selectedIndex !== 0) setSelectedIndex(0);
      return;
    }
    if (selectedIndex >= list.length) setSelectedIndex(0);
  }, [list.length, selectedIndex]);

  const selected =
    list[Math.min(selectedIndex, Math.max(0, list.length - 1))] ?? null;
  const totals = useMemo(
    () => (selected ? stressWindowTotals(selected) : null),
    [selected],
  );

  if (list.length === 0 || !selected || !totals) return null;

  const reconciled = Math.abs(totals.difference) < 0.005;
  const maxAbs = Math.max(
    1e-9,
    ...selected.contributions.map((c) => Math.abs(c.contribution_pct)),
  );

  return (
    <section
      className={cn(
        "min-w-0 rounded-xl border border-border bg-card p-5 text-left sm:p-6",
        className,
      )}
      aria-label="历史压力归因"
    >
      <div className="flex flex-col gap-4 border-b border-border pb-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h2 className="text-base font-semibold tracking-tight text-foreground">
            历史压力归因
          </h2>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
            按保存时持仓与费用口径拆解；数值为百分点，正向抵消项保留实际符号。
          </p>
        </div>
        <div className="flex shrink-0 flex-col items-start gap-1">
          <label
            htmlFor={selectId}
            className="text-[11px] text-muted-foreground"
          >
            压力情景
          </label>
          <select
            id={selectId}
            value={selectedIndex}
            onChange={(event) => setSelectedIndex(Number(event.target.value))}
            className="h-9 min-w-[13rem] max-w-full rounded-lg border border-border bg-background px-3 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {list.map((window, index) => (
              <option key={`${window.label}-${window.start_date}-${index}`} value={index}>
                {window.label} · {window.start_date}—{window.end_date}
              </option>
            ))}
          </select>
        </div>
      </div>

      <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <SummaryCell label="区间收益" raw={selected.return_pct} />
        <SummaryCell label="资产贡献合计" raw={totals.assetSum} />
        <SummaryCell label="交易成本" raw={selected.fee_pct} />
        <SummaryCell label="残差" raw={selected.residual_pct} />
      </dl>

      <div className="mt-3 rounded-xl border border-border bg-bg-subtle/60 px-3.5 py-3 text-xs leading-relaxed text-muted-foreground tabular-nums">
        <span className="font-medium text-foreground">净额核对：</span>
        资产 {fmtPp(totals.assetSum)} + 成本 {fmtPp(selected.fee_pct)} + 残差{" "}
        {fmtPp(selected.residual_pct)} = {fmtPp(totals.net)}；区间收益{" "}
        {fmtPp(selected.return_pct)}
        <span
          className={cn(
            "ml-2 font-medium",
            reconciled ? "text-up" : "text-down",
          )}
        >
          {reconciled
            ? "核对一致"
            : `差额 ${fmtPp(totals.difference)}`}
        </span>
      </div>

      {totals.positiveSum > 0 && selected.return_pct < 0 ? (
        <p className="mt-2 text-xs text-muted-foreground">
          正向抵消合计{" "}
          <span className="font-mono tabular-nums text-up">
            {fmtPp(totals.positiveSum)}
          </span>
          ，已计入资产贡献，未做缩放。
        </p>
      ) : null}

      <div className="mt-5 space-y-2.5">
        <div className="flex items-baseline justify-between gap-3 text-xs text-muted-foreground">
          <span>逐项贡献（百分点）</span>
          <span className="font-mono tabular-nums">
            合计 {fmtPp(totals.assetSum)}
          </span>
        </div>

        {selected.contributions.length === 0 ? (
          <p className="rounded-xl border border-dashed border-border px-3.5 py-4 text-xs text-muted-foreground">
            该窗口暂无逐项贡献。
          </p>
        ) : (
          <ul className="space-y-3">
            {selected.contributions.map((contribution, index) => {
              const value = contribution.contribution_pct;
              const label =
                nameMap?.[contribution.symbol] ?? contribution.symbol;
              const width = `${Math.min(
                50,
                (Math.abs(value) / maxAbs) * 50,
              )}%`;
              return (
                <li
                  key={`${contribution.symbol}-${index}`}
                  className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5"
                >
                  <span
                    className="truncate text-xs text-foreground"
                    title={label}
                  >
                    {label}
                  </span>
                  <span
                    className={cn(
                      "font-mono text-xs font-medium tabular-nums",
                      toneText(value),
                    )}
                  >
                    {fmtPp(value)}
                  </span>
                  <div
                    className="relative col-span-2 h-2 rounded-full bg-muted"
                    aria-hidden="true"
                  >
                    <span className="absolute left-1/2 top-0 h-full w-px bg-border" />
                    {value > 0 ? (
                      <span
                        className="absolute left-1/2 top-0 h-full rounded-r-full bg-up"
                        style={{ width }}
                      />
                    ) : value < 0 ? (
                      <span
                        className="absolute right-1/2 top-0 h-full rounded-l-full bg-down"
                        style={{ width }}
                      />
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </section>
  );
}
