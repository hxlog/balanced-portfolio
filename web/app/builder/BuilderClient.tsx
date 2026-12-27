"use client";

import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Check, ChevronRight, Plus, X, Lock } from "lucide-react";
import {
  api, Asset, Quadrant, QUADRANT_LABELS, METHOD_OPTIONS, BENCHMARK_OPTIONS,
  CreatePortfolioInput, DEFAULT_BENCHMARK_KEY, DEFAULT_MAX_WEIGHT_PCT,
  DEFAULT_DESCRIPTION, ASSET_CATEGORY_OPTIONS, ASSET_CATEGORY_LABELS, ADJUST_LABEL,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { defaultRiskFreePctFromSettings } from "@/lib/basket-load";
import {
  NO_DATA_LABEL, RANGE_TONE_CLASS, formatRangeCN, rangeTone,
} from "@/lib/asset-range";
import { useIsMobile } from "@/components/ui/use-mobile";
import { ConfirmRecomputeDialog } from "@/components/ConfirmRecomputeDialog";
import { BacktestProgressDialog } from "@/components/BacktestProgressDialog";
import { CreateAssetDialog } from "@/components/CreateAssetDialog";
import { ChangeDiffDialog, type AssetDiff, type CoverageNotice, type DiffRow } from "@/components/ChangeDiffDialog";
import { BasketBuilder } from "./BasketBuilder";
import { BuilderFormSkeleton, BuilderPageSkeleton } from "./BuilderSkeleton";
import { PageModeHeader } from "./PageModeHeader";

const QUADRANT_ORDER: Quadrant[] = ["overheat", "stagflation", "recovery", "recession"];
const QUADRANT_COLOR: Record<Quadrant, string> = {
  overheat: "text-warning",        // 过热=通胀上行, 琥珀
  stagflation: "text-destructive", // 滞胀=最差象限, 红
  recovery: "text-success",        // 复苏, 绿
  recession: "text-weak",          // 衰退, 灰
};
// 象限中文短名(QUADRANT_LABELS 带括号说明, diff 摘要用短名)
const QUADRANT_SHORT: Record<Quadrant, string> = {
  overheat: "过热", stagflation: "滞胀", recovery: "复苏", recession: "衰退",
};
// 步骤条手机端短标签(375 宽下单行放不下完整标题)
const STEP_SHORT: Record<number, string> = { 1: "四象限", 2: "方法", 3: "参数" };

// diff 弹窗用的格式化工具与方法/基准名称映射
const fmtRatePct = (v: number) => `${+(v * 100).toFixed(2)}%`;      // 0.0005 → 0.05%
const fmtBandPct = (v: number) => `${+v.toFixed(2)}%`;               // band 已是百分数
const METHOD_NAME = Object.fromEntries(METHOD_OPTIONS.map((m) => [m.value, m.title]));
const BENCH_NAME = Object.fromEntries(BENCHMARK_OPTIONS.map((b) => [b.key, b.name]));

// 编辑预填完成时锁定的原始表单快照, 用于 diff 展示
interface OrigSnapshot {
  name: string; description: string; method: string; benchmarkKey: string;
  ratio: string; lookback: number; band: number; maxWeightPct: number;
  riskFreePct: number; feePct: number; slippagePct: number; stampDutyPct: number;
  startDate: string | null;
  assets: { key: string; label: string; quadrant: Quadrant }[];
}

type Selected = Record<Quadrant, Asset[]>;
const emptySelection: Selected = { overheat: [], stagflation: [], recovery: [], recession: [] };

// 推荐 ETF 分组(需求11): 按金融最佳实践分四类, 命中资产池(且未停用)即展示, 点击多选。
//
// 选品口径: 每个指数恰好一只**场内 ETF**(剔除 LOF / 场外基金), 取「成立最久(可用行情行数最多)
// → 规模 → 流动性(成交额)」综合最优者。symbol 即场内代码, 与资产池 `{symbol}@etf_em` 一一对应;
// 若某 symbol 未入池或被停用, 该条会在推荐侧栏显示为不可用(见下方 recommended 派生), 不做跨口径硬凑。
const RECOMMENDED_GROUPS: { label: string; symbols: string[] }[] = [
  { label: "国内宽基", symbols: ["588080", "159915", "510300", "510050"] },
  // 红利类: 央企红利 / 标普港股通低波红利 / 标普中国A股大盘红利低波50 / 中证红利 / 富时自由现金流聚焦
  { label: "红利类", symbols: ["561580", "513630", "515450", "515180", "159399"] },
  { label: "固收类", symbols: ["511260", "511520", "511360", "511090"] },
  { label: "海外投资", symbols: ["513500", "513100", "513520", "159920"] },
];

function keyOf(a: Asset | { symbol: string; source: string }) {
  return `${a.symbol}@${a.source}`;
}

/** 回测默认起始日: 今天往前 3 年。 */
function defaultStartDate(): string {
  const d = new Date();
  d.setFullYear(d.getFullYear() - 3);
  return d.toISOString().slice(0, 10);
}

/**
 * 新建方案的表单默认值 —— useState 初始化与「无 id 模式」的重置共用这一份。
 *
 * 两处各写一份字面量是**单向、静默**的漂移源: 改了声明处的默认值而漏改重置, 新建方案
 * 会打开在一个文件已不认为是默认的值上, `backtestSig` 随即报出用户从未做过的变更。
 * (`startDate` 例外 —— 它依赖「今天」, 由 `defaultStartDate()` 在两处调用同一函数求值。)
 */
const FORM_DEFAULTS = {
  portfolioName: "我的组合",
  portfolioDescription: DEFAULT_DESCRIPTION,
  method: METHOD_OPTIONS[0].value,
  ratio: "sharpe" as const,
  lookback: 156,
  benchmarkKey: DEFAULT_BENCHMARK_KEY,
  band: 5,
  maxWeightPct: DEFAULT_MAX_WEIGHT_PCT,
  // 默认无风险利率 1.50%（与 bp_admin_settings.default_risk_free_rate 缺省一致）；
  // 挂载后会读取 /api/bff/settings（超管可改）覆盖此回退值。
  riskFreePct: 1.5,
  feePct: 0.015,
  slippagePct: 0.015,
  stampDutyPct: 0.05,
};

export default function BuilderClient({
  initialAssets = [],
}: {
  initialAssets?: Asset[];
}) {
  return (
    <Suspense fallback={<BuilderPageSkeleton />}>
      <BuilderModeGate initialAssets={initialAssets} />
    </Suspense>
  );
}

/**
 * 顶层模式分流: `?mode=basket` 渲染独立的单层篮子构建器;
 * 其余情况走原有四象限路径, 不改动其状态与提交逻辑。
 */
function BuilderModeGate({ initialAssets = [] }: { initialAssets?: Asset[] }) {
  const searchParams = useSearchParams();
  const isBasket = searchParams.get("mode") === "basket";
  return isBasket ? (
    <BasketBuilder initialAssets={initialAssets} />
  ) : (
    <BuilderKeyed initialAssets={initialAssets} />
  );
}

/** 中转层: 在 Suspense 内读取 searchParams, 把「编辑 / 复制 / 新建」编码成 key,
 *  使同一路由切换 searchParams 时强制重建 BuilderInner(React 会复用同位置的实例)。 */
function BuilderKeyed({ initialAssets = [] }: { initialAssets?: Asset[] }) {
  const searchParams = useSearchParams();
  const idParam = searchParams.get("id");
  const copyParam = searchParams.get("copy");
  const modeKey = idParam ? `edit:${idParam}` : copyParam ? `copy:${copyParam}` : "new";
  return <BuilderInner key={modeKey} initialAssets={initialAssets} />;
}

function BuilderInner({ initialAssets = [] }: { initialAssets?: Asset[] }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const editIdParam = searchParams.get("id");
  const copyIdParam = searchParams.get("copy");
  const editId = editIdParam ? Number(editIdParam) : null;
  const copyId = copyIdParam ? Number(copyIdParam) : null;
  const isEditMode = editId != null && !Number.isNaN(editId);
  const isCopyMode = !isEditMode && copyId != null && !Number.isNaN(copyId);
  // 复制模式: 预填源组合参数, 但走 createPortfolio 建新组合。
  const sourceId = isEditMode ? editId : isCopyMode ? copyId : null;

  const [step, setStep] = useState(1);
  const [assets, setAssets] = useState<Asset[]>(initialAssets);
  const [selected, setSelected] = useState<Selected>(emptySelection);
  const { isWhitelisted, ready } = useAuth();
  /** 用户是否手动改过无风险利率；改过则不被 /api/bff/settings 返回值覆盖。 */
  const riskFreeTouchedRef = useRef(false);
  const [portfolioName, setPortfolioName] = useState(FORM_DEFAULTS.portfolioName);
  const [portfolioDescription, setPortfolioDescription] = useState(FORM_DEFAULTS.portfolioDescription);
  const [method, setMethod] = useState(FORM_DEFAULTS.method);
  const [ratio, setRatio] = useState<"sharpe" | "sortino">(FORM_DEFAULTS.ratio);
  const [lookback, setLookback] = useState(FORM_DEFAULTS.lookback);
  const [benchmarkKey, setBenchmarkKey] = useState(FORM_DEFAULTS.benchmarkKey);
  const [band, setBand] = useState(FORM_DEFAULTS.band);
  const [maxWeightPct, setMaxWeightPct] = useState(FORM_DEFAULTS.maxWeightPct);
  const [riskFreePct, setRiskFreePct] = useState(FORM_DEFAULTS.riskFreePct);
  const [feePct, setFeePct] = useState(FORM_DEFAULTS.feePct);
  const [slippagePct, setSlippagePct] = useState(FORM_DEFAULTS.slippagePct);
  const [stampDutyPct, setStampDutyPct] = useState(FORM_DEFAULTS.stampDutyPct);
  const [startDate, setStartDate] = useState(defaultStartDate);
  const [loadingEdit, setLoadingEdit] = useState(isEditMode || isCopyMode);
  const [error, setError] = useState<string | null>(null);
  const [origSig, setOrigSig] = useState<string | null>(null);
  const origSnapRef = useRef<OrigSnapshot | null>(null);
  const [diffOpen, setDiffOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [savingMeta, setSavingMeta] = useState(false);
  const [progressOpen, setProgressOpen] = useState(false);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [resultPid, setResultPid] = useState<number | null>(null);

  // 新建方案：默认无风险利率取公开设置 /api/bff/settings（bp_admin_settings，缺省 1.50%）；
  // 编辑/复制模式由组合自身参数覆盖，不读取默认值。
  useEffect(() => {
    if (isEditMode || isCopyMode) return;
    const controller = new AbortController();
    void (async () => {
      try {
        const res = await fetch("/api/bff/settings", {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!res.ok) return;
        const payload: unknown = await res.json();
        const pct = defaultRiskFreePctFromSettings(payload);
        if (pct == null || controller.signal.aborted || riskFreeTouchedRef.current) return;
        setRiskFreePct(pct);
      } catch {
        /* 读取失败保留 1.50% 回退值 */
      }
    })();
    return () => controller.abort();
  }, [isEditMode, isCopyMode]);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    setLoadingEdit(isEditMode || isCopyMode);

    (async () => {
      try {
        const catalog =
          initialAssets.length > 0
            ? initialAssets
            : (await api.getAssets()).assets;
        if (cancelled) return;
        if (initialAssets.length === 0) setAssets(catalog);
        const catalogMap = new Map(catalog.map((a) => [keyOf(a), a]));

        if (sourceId != null) {
          const p = await api.getPortfolio(sourceId);
          if (cancelled) return;
          setPortfolioName(isCopyMode ? `${p.name} 副本` : p.name);
          setPortfolioDescription(p.description || DEFAULT_DESCRIPTION);
          setMethod(p.method);
          setRatio(p.ratio as "sharpe" | "sortino");
          setLookback(p.lookback_days ?? 156);
          setBenchmarkKey(p.benchmark_key || DEFAULT_BENCHMARK_KEY);
          setBand(+((p.rebalance_band ?? 0.05) * 100).toFixed(2));
          setMaxWeightPct(
            p.max_weight != null ? +(p.max_weight * 100).toFixed(2) : DEFAULT_MAX_WEIGHT_PCT
          );
          setRiskFreePct(+((p.risk_free_rate ?? 0) * 100).toFixed(4));
          setFeePct(+((p.fee_rate ?? 0) * 100).toFixed(4));
          setSlippagePct(+((p.slippage_rate ?? 0) * 100).toFixed(4));
          setStampDutyPct(+((p.stamp_duty_rate ?? 0) * 100).toFixed(4));
          setStartDate(p.start_date.slice(0, 10));

          const sel: Selected = { overheat: [], stagflation: [], recovery: [], recession: [] };
          for (const row of p.assets || []) {
            const q = row.quadrant as Quadrant;
            if (!QUADRANT_ORDER.includes(q)) continue;
            const a =
              catalogMap.get(keyOf(row)) ||
              ({ symbol: row.symbol, source: row.source, name: row.display_name || row.symbol } as Asset);
            if (!sel[q].some((x) => keyOf(x) === keyOf(a))) {
              sel[q].push(a);
            }
          }
          setSelected(sel);
        } else {
          // 新建/复制进入无 id 模式时必须回到空白态。整站跨路由导航本会重新挂载,
          // 但同路由 searchParams 变化不会 —— 两道保险避免残留上一个组合的配置。
          setStep(1);
          setSelected(emptySelection);
          setPortfolioName(FORM_DEFAULTS.portfolioName);
          setPortfolioDescription(FORM_DEFAULTS.portfolioDescription);
          setMethod(FORM_DEFAULTS.method);
          setRatio(FORM_DEFAULTS.ratio);
          setLookback(FORM_DEFAULTS.lookback);
          setBenchmarkKey(FORM_DEFAULTS.benchmarkKey);
          setBand(FORM_DEFAULTS.band);
          setMaxWeightPct(FORM_DEFAULTS.maxWeightPct);
          // 不复位 riskFreePct：保持 useState 初值 / 已读取的 /api/bff/settings 默认值（管理员可配），
          // 避免异步 getAssets 返回时把 settings 已应用的默认利率覆盖回硬编码值。
          setFeePct(FORM_DEFAULTS.feePct);
          setSlippagePct(FORM_DEFAULTS.slippagePct);
          setStampDutyPct(FORM_DEFAULTS.stampDutyPct);
          setStartDate(defaultStartDate());
          setOrigSig(null);
          origSnapRef.current = null;
        }
      } catch (e) {
        if (!cancelled) setError(String(e));
      } finally {
        if (!cancelled) setLoadingEdit(false);
      }
    })();

    return () => { cancelled = true; };
  }, [sourceId, isEditMode, isCopyMode]);

  const totalPlacements = useMemo(
    () => QUADRANT_ORDER.reduce((n, q) => n + selected[q].length, 0),
    [selected]
  );
  const uniqueCount = useMemo(() => {
    const s = new Set<string>();
    QUADRANT_ORDER.forEach((q) => selected[q].forEach((a) => s.add(keyOf(a))));
    return s.size;
  }, [selected]);

  const addAssets = (q: Quadrant, list: Asset[]) => {
    if (list.length === 0) return;
    setSelected((s) => {
      const existing = new Set(s[q].map(keyOf));
      const toAdd = list.filter((a) => !existing.has(keyOf(a)));
      return toAdd.length ? { ...s, [q]: [...s[q], ...toAdd] } : s;
    });
  };
  const removeAsset = (q: Quadrant, k: string) =>
    setSelected((s) => ({ ...s, [q]: s[q].filter((a) => keyOf(a) !== k) }));

  const steps = [
    { id: 1, title: "四象限选品" },
    { id: 2, title: "优化方法" },
    { id: 3, title: "回测参数" },
  ];

  // 回测相关参数签名(不含 name/description); 用于判断编辑是否需要重算
  const backtestSig = useMemo(() => {
    const assetSig = QUADRANT_ORDER.flatMap((q) =>
      selected[q].map((a) => `${a.symbol}@${a.source}#${q}`)
    ).sort().join(",");
    return JSON.stringify({
      method, ratio, lookback, startDate, benchmarkKey,
      maxWeightPct, band, riskFreePct, feePct, slippagePct, stampDutyPct, assetSig,
    });
  }, [method, ratio, lookback, startDate, benchmarkKey, maxWeightPct, band, riskFreePct, feePct, slippagePct, stampDutyPct, selected]);

  // 编辑数据加载完成后, 锁定初始回测签名与原始表单快照(用于变更检测与 diff 展示);
  // 复制模式不锁定(总是新建)。
  useEffect(() => {
    if (isEditMode && !isCopyMode && !loadingEdit && origSig === null) {
      setOrigSig(backtestSig);
      origSnapRef.current = {
        name: portfolioName,
        description: portfolioDescription,
        method,
        benchmarkKey,
        ratio,
        lookback,
        band,
        maxWeightPct,
        riskFreePct,
        feePct,
        slippagePct,
        stampDutyPct,
        startDate,
        assets: QUADRANT_ORDER.flatMap((q) =>
          selected[q].map((a) => ({
            key: keyOf(a),          // symbol@source (不变)
            label: a.name || a.symbol,
            quadrant: q,            // 存象限 key(overheat/...), 显示层再转 QUADRANT_SHORT
          }))
        ),
      };
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isEditMode, isCopyMode, loadingEdit, origSig, backtestSig]);

  const buildPayload = (): CreatePortfolioInput => ({
    name: portfolioName,
    description: portfolioDescription.trim() || DEFAULT_DESCRIPTION,
    method,
    ratio,
    lookback_days: lookback,
    start_date: startDate,
    benchmark_key: benchmarkKey,
    max_weight: maxWeightPct / 100,
    rebalance_band: Math.round(band * 100) / 10000,
    risk_free_rate: riskFreePct / 100,
    fee_rate: feePct / 100,
    slippage_rate: slippagePct / 100,
    stamp_duty_rate: stampDutyPct / 100,
    assets: QUADRANT_ORDER.flatMap((q) =>
      selected[q].map((a) => ({
        symbol: a.symbol,
        source: a.source,
        quadrant: q,
        display_name: a.name || a.symbol,
      }))
    ),
  });

  // 仅元数据保存也走全量 payload(后端 PATCH /meta 接受完整 UpdatePortfolioIn,
  // 只落定义不触发回测)。由 ChangeDiffDialog 的「仅保存」触发。
  const handleMetaSave = async () => {
    if (editId == null) return;
    setError(null);
    setSavingMeta(true);
    try {
      const res = await api.updatePortfolioMeta(editId, buildPayload());
      setDiffOpen(false);
      toast.success(
        res.params_stale
          ? "已保存。回测参数有变更，结果将在重算后生效。"
          : "已保存。",
      );
      router.push(`/dashboard?id=${editId}`);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      toast.error(msg);
      setDiffOpen(false);
    } finally {
      setSavingMeta(false);
    }
  };

  // 需重算: 校验后打开确认框; skipConfirm 用于 ChangeDiffDialog 已承担确认职责的场景
  const handleSubmitClick = (skipConfirm = false) => {
    setError(null);
    if (ratio === "sharpe" && (riskFreePct === null || Number.isNaN(riskFreePct))) {
      setError("选择夏普比率时必须填写无风险利率");
      return;
    }
    if (skipConfirm) {
      startBacktest();
      return;
    }
    setConfirmOpen(true);
  };

  // 确认后提交并进入进度弹窗
  const startBacktest = async () => {
    setSubmitting(true);
    try {
      const payload = buildPayload();
      const { portfolio_id, task_id } = isEditMode && !isCopyMode && editId != null
        ? await api.updatePortfolio(editId, payload)
        : await api.createPortfolio(payload);
      setConfirmOpen(false);
      setResultPid(portfolio_id);
      if (task_id) {
        setTaskId(task_id);
        setProgressOpen(true);
      } else {
        await api.waitForPortfolio(portfolio_id);
        router.push(`/dashboard?id=${portfolio_id}`);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setSubmitting(false);
    }
  };

  // 编辑模式: 计算相对原始快照的变更清单(供 ChangeDiffDialog 展示与底栏按钮判定)
  const diffs = useMemo(() => {
    const o = origSnapRef.current;
    if (!o) return { rows: [], assetDiff: null, hasBacktestChange: false };
    const rows: DiffRow[] = [];
    const add = (label: string, b: string | number, a: string | number) => {
      if (String(b) !== String(a)) rows.push({ label, before: String(b), after: String(a) });
    };
    add("组合名称", o.name, portfolioName);
    add("组合描述", o.description || "—", portfolioDescription || "—");
    add("默认优化方法", METHOD_NAME[o.method] ?? o.method, METHOD_NAME[method] ?? method);
    add("对比基准", BENCH_NAME[o.benchmarkKey] ?? o.benchmarkKey, BENCH_NAME[benchmarkKey] ?? benchmarkKey);
    add("回看窗口", `${o.lookback} 天`, `${lookback} 天`);
    if (o.startDate || startDate) add("起始日期", o.startDate ?? "自动", startDate ?? "自动");
    add("单资产上限", `${+o.maxWeightPct.toFixed(2)}%`, `${+maxWeightPct.toFixed(2)}%`);
    add("再平衡偏离带", fmtBandPct(o.band), fmtBandPct(band));
    add("无风险利率", fmtRatePct(o.riskFreePct / 100), fmtRatePct(riskFreePct / 100));
    add("佣金费率", fmtRatePct(o.feePct / 100), fmtRatePct(feePct / 100));
    add("滑点", fmtRatePct(o.slippagePct / 100), fmtRatePct(slippagePct / 100));
    add("印花税（卖出）", fmtRatePct(o.stampDutyPct / 100), fmtRatePct(stampDutyPct / 100));
    // 资产构成: placement(symbol@source@quadrant) 级对比; 同 symbol 的 移除+新增 配对为「象限调整」
    const cur = QUADRANT_ORDER.flatMap((q) =>
      selected[q].map((a) => ({ sym: keyOf(a), label: a.name || a.symbol, quadrant: q })));
    const pkey = (p: { sym: string; quadrant: string }) => `${p.sym}@${p.quadrant}`;
    const oSet = new Set(o.assets.map((a) => `${a.key}@${a.quadrant}`));
    const cSet = new Set(cur.map(pkey));
    const addedP = cur.filter((p) => !oSet.has(pkey(p)));
    const removedP = o.assets
      .filter((a) => !cSet.has(`${a.key}@${a.quadrant}`))
      .map((a) => ({ sym: a.key, label: a.label, quadrant: a.quadrant }));
    // 同 symbol 配对 → moved; 剩余落 added/removed
    const remBySym = new Map<string, typeof removedP>();
    for (const r of removedP) {
      const arr = remBySym.get(r.sym) ?? [];
      arr.push(r);
      remBySym.set(r.sym, arr);
    }
    const moved: AssetDiff["moved"] = [];
    const added: AssetDiff["added"] = [];
    for (const a of addedP) {
      const bucket = remBySym.get(a.sym);
      if (bucket && bucket.length > 0) {
        const r = bucket.shift()!;
        moved.push({ label: a.label, from: QUADRANT_SHORT[r.quadrant], to: QUADRANT_SHORT[a.quadrant] });
      } else {
        added.push({ label: a.label, quadrant: QUADRANT_SHORT[a.quadrant] });
      }
    }
    const removed = [...remBySym.values()].flat()
      .map((r) => ({ label: r.label, quadrant: QUADRANT_SHORT[r.quadrant] }));
    const assetDiff: AssetDiff | null =
      added.length || removed.length || moved.length ? { added, removed, moved } : null;
    const metaOnlyLabels = new Set(["组合名称", "组合描述", "默认优化方法", "对比基准"]);
    const hasBacktestChange = rows.some((r) => !metaOnlyLabels.has(r.label)) || assetDiff != null;
    return { rows, assetDiff, hasBacktestChange };
    // origSnapRef 为 ref 不参与依赖; 其余为全部参与对比的表单状态
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [portfolioName, portfolioDescription, method, benchmarkKey, lookback, startDate, maxWeightPct, band, riskFreePct, feePct, slippagePct, stampDutyPct, selected]);

  // 变更对话框的「行情覆盖提示」(DDL 50): 仅当弹窗打开时打一次 preview 请求。
  // 不挂在 diffs 的 useMemo 上 —— 那会让每次改权重/参数都发一次网络请求(输一个数字一次),
  // 而用户此刻还没打算保存。也不复用 diffs.assetDiff 反查资产: 它的 label 已经丢了 symbol/source。
  const [coverageNotices, setCoverageNotices] = useState<CoverageNotice[]>([]);
  useEffect(() => {
    if (!diffOpen) return;
    const picked = QUADRANT_ORDER.flatMap((q) => selected[q]);
    if (picked.length === 0) {
      setCoverageNotices([]);
      return;
    }
    let cancelled = false;
    api.previewCoverage({
      assets: picked.map((a) => ({ symbol: a.symbol, source: a.source })),
      start_date: startDate,
      lookback_days: lookback,
    }).then((res) => {
      if (cancelled) return;
      const byKey = new Map(assets.map((a) => [keyOf(a), a]));
      const notices: CoverageNotice[] = [];
      for (const c of res.assets) {
        const k = `${c.symbol}@${c.source}`;
        const a = byKey.get(k);
        const tone = rangeTone({
          firstDate: c.first_date,
          lastDate: c.last_date,
          isLagging: a ? (a.is_lagging ?? a.is_stale) : undefined,
          coveredAtStart: c.covered_at_start,
        });
        if (tone === "none") continue;   // 正常标的列出来只会稀释风险信息
        notices.push({
          key: k,
          label: a?.name ? `${a.name}（${a.symbol}）` : c.symbol,
          range: formatRangeCN(c.first_date, c.last_date),
          tone,
          note:
            tone === "nodata"
              ? "暂无行情数据，不参与回测"
              : tone === "lagging"
                ? (a?.lag_trading_days != null ? `滞后 ${a.lag_trading_days} 个交易日` : "行情滞后")
                : "回测开始日期未覆盖该标的",
        });
      }
      setCoverageNotices(notices);
    }).catch(() => {
      // 预览失败(离线/未登录)时静默降级: 弹窗不渲染该区块, 不阻断保存流程。
      if (!cancelled) setCoverageNotices([]);
    });
    return () => { cancelled = true; };
  }, [diffOpen, selected, startDate, lookback, assets]);

  // 不因登录态接口慢而阻断页面渲染：未登录时按钮操作会提示登录。
  // 但「需要登录」门禁必须等 auth 恢复完成（ready）再判断：否则刷新时
  // isWhitelisted 初值 false 会短暂误报登录提示——从 basket 模式切回四象限时，
  // 用户看到的就是这个误报。等待期间用同壳 + 表单骨架，避免整页空白/闪跳。
  if (!ready) {
    return (
      <div className="flex-1 bg-bg-subtle/30 pb-20 sm:pb-24">
        <div className="border-b border-border bg-background px-4 py-3 sm:px-6 md:py-6">
          <div className="mx-auto max-w-5xl">
            <PageModeHeader mode="quadrant" basePath="/builder" />
          </div>
        </div>
        <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6" aria-busy="true">
          <BuilderFormSkeleton />
        </div>
      </div>
    );
  }

  if (!isWhitelisted) {
    return (
      <div className="p-6">
        <div className="mx-auto mb-8 w-full max-w-5xl">
          <PageModeHeader mode="quadrant" basePath="/builder" />
        </div>
        <div className="max-w-md mx-auto p-12 text-center space-y-4">
          <Lock className="w-10 h-10 mx-auto text-muted-foreground" />
          <h1 className="text-xl font-semibold">需要登录</h1>
          <p className="text-sm text-muted-foreground">
            仅白名单用户可{isEditMode ? "编辑" : "新建"}组合。请在右上角登录后重试。
          </p>
          <Button variant="outline" onClick={() => router.push("/dashboard")}>返回 Dashboard</Button>
        </div>
      </div>
    );
  }

  if (loadingEdit) {
    // 局部表单骨架替代整页「正在加载组合配置...」，保持标题/步骤条壳可见。
    return (
      <div className="flex-1 bg-bg-subtle/30 pb-20 sm:pb-24">
        <div className="border-b border-border bg-background px-4 py-3 sm:px-6 md:py-6">
          <div className="mx-auto max-w-5xl">
            <PageModeHeader mode="quadrant" basePath="/builder" />
            <h1 className="mb-2 mt-5 text-center text-2xl font-semibold">
              {isEditMode ? "编辑投资组合" : isCopyMode ? "复制投资组合" : "新增投资组合"}
            </h1>
          </div>
        </div>
        <BuilderFormSkeleton />
      </div>
    );
  }

  return (
    <div className="flex-1 bg-bg-subtle/30 pb-20 sm:pb-24">
      <div className="bg-background border-b border-border py-3 md:py-6 lg:py-8 xl:py-10 px-4 sm:px-6 top-14 sm:top-16 z-40">
        <div className="max-w-5xl mx-auto">
          <div className="mb-5">
            <PageModeHeader mode="quadrant" basePath="/builder" />
          </div>
          <h1 className="text-2xl font-semibold mb-8 text-center">
            {isEditMode ? "编辑投资组合" : isCopyMode ? "复制投资组合" : "新增投资组合"}
          </h1>
          <div className="flex items-center justify-between sm:justify-center sm:gap-16 relative">
            <div className="absolute left-0 top-1/2 -translate-y-1/2 w-full h-px bg-border -z-10" />
            {steps.map((s) => {
              const isActive = s.id === step;
              const isPast = s.id < step;
              return (
                <div key={s.id} className="flex items-center gap-1.5 sm:gap-2 bg-background px-2 sm:px-4">
                  <div className={`w-6 h-6 sm:w-8 sm:h-8 rounded-full flex items-center justify-center text-xs sm:text-sm font-medium border-2 transition-colors shrink-0 ${
                    isActive ? "border-primary bg-primary text-primary-foreground"
                      : isPast ? "border-primary text-primary"
                      : "border-border text-muted-foreground bg-card"
                  }`}>
                    {isPast ? <Check className="w-3.5 h-3.5 sm:w-4 sm:h-4" /> : s.id}
                  </div>
                  <span className={`text-xs sm:text-sm font-medium whitespace-nowrap ${isActive || isPast ? "text-foreground" : "text-muted-foreground"}`}>
                    <span className="sm:hidden">{STEP_SHORT[s.id]}</span>
                    <span className="hidden sm:inline">{s.title}</span>
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      <div className="max-w-7xl mx-auto p-6 mt-8">
        {error && (
          <div className="mb-6 bg-destructive/10 border border-destructive/30 text-destructive text-sm p-4 rounded-lg">
            {error}
          </div>
        )}

        {step === 1 && (
          <div className="space-y-6">
            <div className="text-center mb-8">
              <h2 className="text-xl font-medium py-2"><b>配置</b>你的四象限矩阵</h2>
              <p className="text-muted-foreground mt-2">
                从资产库中选择标的放入对应的宏观环境象限中。同一品种可配置在多个象限, 回测时权重会自动加权整合。
                已配置 {totalPlacements} 项 · {uniqueCount} 个品种。
              </p>
            </div>
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              {QUADRANT_ORDER.map((q) => (
                <Card key={q} className="flex flex-col">
                  <CardContent className="p-3 sm:p-4 flex-1 flex flex-col">
                    <div className="flex justify-between items-center gap-1 mb-2">
                      <div className={`text-xs sm:text-sm font-medium ${QUADRANT_COLOR[q]}`}>
                        <span className="lg:hidden">{QUADRANT_SHORT[q]}</span>
                        <span className="hidden lg:inline">{QUADRANT_LABELS[q]}</span>
                      </div>
                      <Badge variant="secondary" className="shrink-0">已选 {selected[q].length}</Badge>
                    </div>
                    <div className={`flex flex-wrap gap-1.5 flex-1 mt-2 ${selected[q].length === 0 ? "items-center content-center" : "content-start"}`}>
                      {selected[q].map((a) => (
                        /* 手机端象限卡片只有 ~150px 宽(内容区 ~126px), 而 Badge 基类是 whitespace-nowrap。
                           长名标的(如「摩根标普港股通低波红利指数（摩根ETF）」, 225px)会撑破卡片,
                           再被 html/body 的 overflow-x: clip 裁掉——无法横滚到, 连删除用的 X 一起消失。
                           修法沿用 shadcn 的 flex-truncate 范式:
                             · 徽章自身 `max-w-full` —— 上限 = 卡片内容宽, 故宽窄屏都不会溢出容器;
                             · 名称 span `min-w-0 truncate` —— min-w-0 提供收缩许可, truncate 提供 overflow:hidden
                               (即自动最小尺寸归零), 长名在卡内截断;
                             · X `shrink-0` —— 永不被压缩, 任何宽度下都点得到。
                           不用固定 `max-w-[9rem]`(144px)一类的写死上限: 桌面端 chip 区有 169px,
                           144px 会在宽屏也绑死并白白截断更多长名。
                           实测(30 个 chip, 组合 20): 无 max-w-full 时 375 下徽章右边到 456(视口 375)、
                           3 个 X 不可达; 加上后 375 溢出元素 0 / X 不可达 0 / bodyScrollW 360=视口,
                           长名 22 个按需截断; 1440 溢出元素 0、截断降到 8 个(即无写死上限时宽屏收益即此)。 */
                        <Badge key={keyOf(a)} variant="outline" className="pr-1 text-xs bg-card border-border text-foreground max-w-full">
                          <span className="block min-w-0 truncate">{a.name || a.symbol}</span>
                          <X className="w-3 h-3 ml-1 shrink-0 text-muted-foreground cursor-pointer hover:text-foreground"
                            onClick={() => removeAsset(q, keyOf(a))} />
                        </Badge>
                      ))}
                      {selected[q].length === 0 && (
                        <p className="text-xs text-muted-foreground w-full text-center py-12">该象限为空。</p>
                      )}
                    </div>
                    <AssetPicker
                      assets={assets}
                      usedInQuadrant={selected[q].map(keyOf)}
                      onPickMany={(list) => addAssets(q, list)}
                      onAssetCreated={(a) => {
                        // 新建的资产立刻进本地清单, 并直接选入当前象限 —— 用户刚为这个标的
                        // 走完了一遍新增流程, 再让他回到列表里手动找一遍是多余的。
                        setAssets((prev) => (prev.some((x) => keyOf(x) === keyOf(a)) ? prev : [...prev, a]));
                        addAssets(q, [a]);
                      }}
                      quadrantLabel={QUADRANT_LABELS[q]}
                    />
                  </CardContent>
                </Card>
              ))}
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="space-y-6">
            <div className="text-center mb-8">
              <h2 className="text-xl font-medium">选择默认的优化方法</h2>
              <p className="text-muted-foreground mt-2">不同的最优化目标会产生不同的权重分配方案。</p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 py-1">
              {METHOD_OPTIONS.map((m) => {
                const active = m.value === method;
                return (
                  <Card key={m.value} onClick={() => setMethod(m.value)}
                    className={`cursor-pointer transition-all ${active ? "border-primary ring-1 ring-primary/20 bg-primary/5" : "hover:border-primary/50"}`}>
                    <CardContent className="p-4 flex items-start gap-3">
                      <div className={`mt-1 w-5 h-5 rounded-full border flex items-center justify-center shrink-0 ${active ? "border-primary text-primary" : "border-border"}`}>
                        {active && <div className="w-2.5 h-2.5 rounded-full bg-primary" />}
                      </div>
                      <div>
                        <h3 className={`font-medium mb-1 ${active ? "text-primary" : ""}`}>{m.title}</h3>
                        <p className="text-xs text-muted-foreground leading-snug">{m.desc}</p>
                      </div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
            <div className="mt-5 pt-5 border-t border-border">
              <h3 className="font-medium mb-4">附属参数</h3>
              
              {/* 修改了这里的 className */}
              <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 p-4 bg-card border border-border rounded-lg">
                
                <div>
                  <div className="font-medium text-sm mb-1">优化指标</div>
                  <div className="text-sm text-muted-foreground">选择最大化夏普比率还是 Sortino 比率</div>
                </div>
                
                {/* 建议此处也可加上 w-full md:w-auto，避免手机端按钮太窄 */}
                <div className="bg-bg-subtle p-1 rounded-md flex border border-border w-full md:w-auto">
                  {(["sharpe", "sortino"] as const).map((r) => (
                    <div key={r} onClick={() => setRatio(r)}
                      /* 建议加上 flex-1 text-center，让手机端两个按钮平分宽度，点击区域更大 */
                      className={`flex-1 text-center px-4 py-1.5 text-sm font-medium rounded cursor-pointer whitespace-nowrap ${ratio === r ? "bg-background border border-border" : "text-muted-foreground"}`}>
                      {r === "sharpe" ? "夏普比率" : "Sortino 比率"}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        )}

        {step === 3 && (
          <div className="space-y-6">
            <div className="text-center mb-8">
              <h2 className="text-xl font-medium">回测与计算参数</h2>
              <p className="text-muted-foreground mt-2">调整风险因子的计算窗口与回测起止时间。</p>
            </div>
            <Card>
              <CardContent className="p-5 sm:p-6 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-6 gap-y-8">
                <div className="space-y-1.5">
                  <label className="block text-sm font-medium">组合名称</label>
                  <Input value={portfolioName} onChange={(e) => setPortfolioName(e.target.value)} className="w-full" />
                </div>
                <div className="space-y-1.5">
                  <label className="block text-sm font-medium">组合描述</label>
                  <Input value={portfolioDescription} onChange={(e) => setPortfolioDescription(e.target.value)}
                    placeholder={DEFAULT_DESCRIPTION} className="w-full" />
                  <p className="text-xs text-muted-foreground">展示于 Dashboard 标题下方, 默认「组合描述」。</p>
                </div>
                <div className="space-y-1.5">
                  <label className="block text-sm font-medium">回溯天数 (风险因子窗口)</label>
                  <div className="flex items-center gap-4">
                    <Input type="number" value={lookback} onChange={(e) => setLookback(Number(e.target.value))}
                      className="w-full font-mono" />
                    <span className="text-sm text-muted-foreground whitespace-nowrap">个交易日</span>
                  </div>
                  <p className="text-xs text-muted-foreground">用过去 N 个交易日的日收益率方差作为风险因子进行计算。</p>
                </div>
                <div className="space-y-1.5">
                  <label className="block text-sm font-medium">回测开始日期</label>
                  <Input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} className="w-full" />
                  <p className="text-xs text-muted-foreground">受限于个别指数的成立时间，实际可回测日期可能晚于设定日期。</p>
                </div>
                <div className="space-y-1.5">
                  <label className="block text-sm font-medium">对比基准</label>
                  <select value={benchmarkKey} onChange={(e) => setBenchmarkKey(e.target.value)}
                    className="w-full bg-input-background border border-border rounded-md px-3 py-2 text-foreground focus:outline-none focus:ring-2 focus:ring-primary/50">
                    {BENCHMARK_OPTIONS.map((b) => <option key={b.key} value={b.key}>{b.name}</option>)}
                  </select>
                  <p className="text-xs text-muted-foreground">净值对比所用基准</p>
                </div>
                <div className="space-y-1.5">
                  <label className="block text-sm font-medium">单资产最大权重</label>
                  <div className="flex items-center gap-4">
                    <Input type="number" step="0.01" min={1} max={100} value={maxWeightPct}
                      onChange={(e) => setMaxWeightPct(Number(e.target.value))} className="w-full font-mono" />
                    <span className="text-sm text-muted-foreground">%</span>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    优化器硬约束上限, 默认 33.33%。需满足「独立品种数 × 上限 ≥ 100%」。
                  </p>
                </div>
                <div className="space-y-1.5">
                  <label className="block text-sm font-medium">再平衡偏离带</label>
                  <div className="flex items-center gap-4">
                    <Input type="number" step="0.5" value={band} onChange={(e) => setBand(Number(e.target.value))}
                      className="w-full font-mono" />
                    <span className="text-sm text-muted-foreground">%</span>
                  </div>
                  <p className="text-xs text-muted-foreground">任一品种实际权重偏离当日最优目标超过该百分点时触发整体再平衡。默认 5。</p>
                </div>
                <div className="sm:col-span-2 lg:col-span-3 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-x-6 gap-y-5">
                  <div className="space-y-1.5">
                    <label className="block text-sm font-medium">
                      无风险利率 {ratio === "sharpe" && <span className="text-destructive">*</span>}
                    </label>
                    <div className="flex items-center gap-3">
                      <Input
                        type="number"
                        step="0.01"
                        value={riskFreePct}
                        onChange={(e) => {
                          riskFreeTouchedRef.current = true;
                          setRiskFreePct(Number(e.target.value));
                        }}
                        className="w-full font-mono"
                      />
                      <span className="text-sm text-muted-foreground">%</span>
                    </div>
                    <p className="text-xs text-muted-foreground">夏普比率口径必填；按年化利率输入。</p>
                  </div>
                  <div className="space-y-1.5">
                    <label className="block text-sm font-medium">手续费</label>
                    <div className="flex items-center gap-3">
                      <Input
                        type="number"
                        step="0.001"
                        value={feePct}
                        onChange={(e) => setFeePct(Number(e.target.value))}
                        className="w-full font-mono"
                      />
                      <span className="text-sm text-muted-foreground">%</span>
                    </div>
                    <p className="text-xs text-muted-foreground">买卖双边计费，调仓日按换手额扣除。</p>
                  </div>
                  <div className="space-y-1.5">
                    <label className="block text-sm font-medium">滑点</label>
                    <div className="flex items-center gap-3">
                      <Input
                        type="number"
                        step="0.001"
                        value={slippagePct}
                        onChange={(e) => setSlippagePct(Number(e.target.value))}
                        className="w-full font-mono"
                      />
                      <span className="text-sm text-muted-foreground">%</span>
                    </div>
                    <p className="text-xs text-muted-foreground">买卖双边均缴，模拟价差与成交冲击。</p>
                  </div>
                  <div className="space-y-1.5">
                    <label className="block text-sm font-medium">印花税（卖出）</label>
                    <div className="flex items-center gap-3">
                      <Input
                        type="number"
                        step="0.001"
                        value={stampDutyPct}
                        onChange={(e) => setStampDutyPct(Number(e.target.value))}
                        className="w-full font-mono"
                      />
                      <span className="text-sm text-muted-foreground">%</span>
                    </div>
                    <p className="text-xs text-muted-foreground">仅卖出方缴纳，A股默认 0.05%。</p>
                  </div>
                </div>
              </CardContent>
            </Card>

          </div>
        )}
      </div>

      <ConfirmRecomputeDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        onConfirm={startBacktest}
        title={isEditMode ? "确认保存并重算" : "确认生成组合"}
        confirmLabel={isEditMode ? "保存并重算" : "生成组合"}
        busy={submitting}
      />
      <ChangeDiffDialog
        open={diffOpen}
        onOpenChange={setDiffOpen}
        diffs={diffs.rows}
        assetDiff={diffs.assetDiff}
        coverage={coverageNotices}
        canRecompute={diffs.hasBacktestChange}
        busy={savingMeta || submitting}
        onMetaSave={handleMetaSave}
        onRecompute={() => {
          setDiffOpen(false);
          handleSubmitClick(true);
        }}
      />
      <BacktestProgressDialog
        taskId={taskId}
        portfolioId={resultPid}
        open={progressOpen}
        title={isEditMode ? "正在保存并重算" : "正在生成组合"}
        onOpenChange={(v) => {
          setProgressOpen(v);
          if (!v && resultPid) router.push(`/dashboard?id=${resultPid}`);
        }}
        onDone={(id) => router.push(`/dashboard?id=${id ?? resultPid ?? ""}`)}
      />

      <div className="fixed bottom-0 left-0 w-full bg-background border-t border-border p-4 z-40">
        <div className="max-w-5xl mx-auto flex items-center justify-between gap-2">
          <Button variant="ghost" className="flex-1 sm:flex-none" onClick={() => setStep((s) => Math.max(1, s - 1))} disabled={step === 1 || submitting || savingMeta}>
            上一步
          </Button>
          {step < 3 ? (
            <Button className="flex-1 sm:flex-none" onClick={() => setStep((s) => Math.min(3, s + 1))} disabled={step === 1 && uniqueCount === 0}>
              下一步 <ChevronRight className="w-4 h-4 ml-1" />
            </Button>
          ) : isWhitelisted ? (
            isEditMode && !isCopyMode ? (
              (diffs.rows.length === 0 && diffs.assetDiff === null) ? (
                <div className="flex items-center gap-3">
                  <span className="text-xs text-muted-foreground">无待保存变更</span>
                  <Button variant="outline" disabled>保存</Button>
                  <Button disabled>保存并重算</Button>
                </div>
              ) : (
                <div className="flex items-center gap-3">
                  <Button
                    variant="outline"
                    className="flex-1 sm:flex-none"
                    onClick={() => setDiffOpen(true)}
                    disabled={savingMeta || submitting || uniqueCount === 0}
                  >
                    {savingMeta ? "保存中..." : "保存"}
                  </Button>
                  <Button
                    className="flex-1 sm:flex-none"
                    onClick={() => setDiffOpen(true)}
                    disabled={savingMeta || submitting || uniqueCount === 0}
                  >
                    保存并重算
                  </Button>
                </div>
              )
            ) : (
              <Button className="flex-1 sm:flex-none" onClick={() => handleSubmitClick(false)} disabled={submitting || uniqueCount === 0}>
                生成组合
              </Button>
            )
          ) : (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Lock className="w-4 h-4" /> 仅白名单用户可{isEditMode ? "编辑" : "创建"}组合，请在右上角登录
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function AssetPicker({
  assets, usedInQuadrant, onPickMany, onAssetCreated, quadrantLabel,
}: {
  assets: Asset[];
  usedInQuadrant: string[];
  onPickMany: (list: Asset[]) => void;
  /** 在「无可选资产」处新建标的后回调(由 BuilderInner 加入本地清单并选入象限)。 */
  onAssetCreated: (asset: Asset) => void;
  quadrantLabel: string;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [category, setCategory] = useState<string>("all");
  const [vendor, setVendor] = useState<string>("all");
  const [pending, setPending] = useState<Set<string>>(new Set());
  // 手机端单栏: 375 宽下左右双栏会各剩一半, 列表与推荐互相挤压, 故按模式切换。
  const isMobile = useIsMobile();
  const [pane, setPane] = useState<"list" | "recommended">("list");
  // 待确认的非 CNY 批次: null=无弹窗; 确认后整批(含 CNY 项)一起添加, 取消则整批不添加。
  const [pendingNonCny, setPendingNonCny] = useState<Asset[] | null>(null);
  // 「新增投资品」对话框。canManageAssets 才可用(后端 require_asset_editor 同口径)。
  const { canManageAssets } = useAuth();
  const [createOpen, setCreateOpen] = useState(false);
  const usedSet = useMemo(() => new Set(usedInQuadrant), [usedInQuadrant]);
  const vendors = useMemo(
    () => Array.from(new Set(assets.map((a) => a.vendor).filter(Boolean))) as string[],
    [assets],
  );

  const filtered = useMemo(() => {
    const list = assets.filter(
      (a) =>
        !usedSet.has(keyOf(a)) &&
        (category === "all" || a.category === category) &&
        (vendor === "all" || a.vendor === vendor) &&
        (q === "" || (a.name || "").includes(q) || a.symbol.toLowerCase().includes(q.toLowerCase()))
    );
    // 排序优先级: **先按维度分层, 层内再比下一维度**(字典序, 不是加权和)。
    //   第 1 层 滞后 —— 沉到最底, 这是首要的可用性排序: 数据不新鲜的标的再"好"也没法用。
    //        含两种情形: (a) is_lagging(落后 >= 2 个交易日, 字段在旧后端缺失时回退 is_stale);
    //        (b) **从未有过清洗数据**(last_clean_date 为空, 如无汇率标的的越南胡志明) ——
    //        这种标的 lag_trading_days 为 null 因而不带 is_lagging, 但它同样不可用, 必须沉底。
    //   第 2 层 币种 非 CNY —— 跨市场交易日历 + 汇率折算引入额外口径差异, 排在 CNY 之后。
    //   第 3 层 复权 hfq 场内 ETF(后复权, 含分红再投) 优先; 其余(指数、商品、债券等)在后
    //        —— 只在「后复权 ETF」与「其他一切」之间分层, 不额外发明其它次序。
    // 用元组比较而非加权和: 加权和(fx=100 压过 lagging=10)会让「滞后的 CNY 标的」
    // 排在「新鲜的美元标的」之前, 与「滞后沉底」的字面要求相反(实测 14 处倒挂)。
    const rank = (a: Asset): [number, number, number] => [
      (a.is_lagging ?? a.is_stale) || !a.last_clean_date ? 1 : 0,
      (a.currency ?? "CNY") !== "CNY" ? 1 : 0,
      a.logical_source === "etf" && a.adjust === "hfq" ? 0 : 1,
    ];
    const cmp = (a: Asset, b: Asset): number => {
      const ra = rank(a), rb = rank(b);
      return ra[0] - rb[0] || ra[1] - rb[1] || ra[2] - rb[2];
    };
    return list.slice().sort(cmp);
  }, [assets, usedSet, category, vendor, q]);

  // 推荐分组: 保留已选条目(置灰标记)与空分组 —— 否则用户把某组标的选进象限后,
  // 该条目乃至整组会从侧栏消失, 表现为「资产库缺了这个标的」。
  const recommended = RECOMMENDED_GROUPS.map((g) => ({
    ...g,
    assets: assets
      .filter((a) => g.symbols.includes(a.symbol))
      .map((a) => ({ asset: a, picked: usedSet.has(keyOf(a)) })),
  }));

  const toggleRecommended = (group: (typeof recommended)[number]) => {
    const ks = group.assets.filter((x) => !x.picked).map((x) => keyOf(x.asset));
    if (ks.length === 0) return;
    setPending((prev) => {
      const next = new Set(prev);
      const allChecked = ks.every((k) => next.has(k));
      ks.forEach((k) => (allChecked ? next.delete(k) : next.add(k)));
      return next;
    });
  };

  const toggle = (a: Asset) => {
    const k = keyOf(a);
    setPending((prev) => {
      const next = new Set(prev);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  };

  // 整批生效并关闭 picker(沿用原有收尾逻辑)
  const proceedPick = (list: Asset[]) => {
    onPickMany(list);
    setPending(new Set());
    setQ("");
    setOpen(false);
  };

  // 确认添加: 批次中含非 CNY 资产时先弹 AlertDialog 二次确认(整批确认/整批取消), 纯 CNY 直接生效。
  const confirm = () => {
    const picked = assets.filter((a) => pending.has(keyOf(a)));
    const fx = picked.filter((a) => (a.currency ?? "CNY") !== "CNY");
    if (fx.length > 0) {
      setPendingNonCny(picked);   // 弹确认, 确认后 proceedPick(整批)
      return;
    }
    proceedPick(picked);
  };

  const handleOpenChange = (v: boolean) => {
    setOpen(v);
    if (!v) {
      setPending(new Set());
      setQ("");
      setCategory("all");
      setVendor("all");
      setPendingNonCny(null);   // 防御: picker 关闭即丢弃待确认的非 CNY 批次, 避免孤儿确认弹窗
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" className="w-full mt-3 border-dashed text-muted-foreground">
          <Plus className="w-4 h-4 mr-1" /> 添加资产
        </Button>
      </DialogTrigger>
      {/* 6xl 而非 4xl: 资产行新增了固定 200px 的「行情日期区间」列(右对齐、不折行),
          4xl(896px) 下名称列被压到 ~90px, 实测 280 行里 186 行名称被省略号截断
          (加列之前只有 1 行)。宽到 6xl 后名称列回到 ~450px, 截断消失; 窄视口下
          `w-[calc(100vw-2rem)]` 仍然优先, 不会溢出。 */}
      <DialogContent className="w-[calc(100vw-2rem)] sm:max-w-6xl max-h-[85vh] flex flex-col gap-3 overflow-hidden">
        <DialogHeader className="shrink-0">
          <DialogTitle>添加资产到「{quadrantLabel}」</DialogTitle>
        </DialogHeader>
        {isMobile && (
          <div className="shrink-0 grid grid-cols-2 gap-1 rounded-md bg-muted p-1 text-sm">
            <button
              type="button"
              onClick={() => setPane("list")}
              className={`rounded px-3 py-1.5 ${pane === "list" ? "bg-background font-medium shadow-sm" : "text-muted-foreground"}`}
            >
              全部资产
            </button>
            <button
              type="button"
              onClick={() => setPane("recommended")}
              className={`rounded px-3 py-1.5 ${pane === "recommended" ? "bg-background font-medium shadow-sm" : "text-muted-foreground"}`}
            >
              推荐 ETF
            </button>
          </div>
        )}
        <div className="flex-1 min-h-0 flex flex-col md:grid md:grid-cols-[minmax(0,1fr)_260px] gap-4">
          {/* 左: 搜索 + 勾选明细 */}
          {/* display 类互斥而非叠加: 常驻 `flex` + 条件 `hidden` 不会被 twMerge 去重(不同冲突组),
              能否隐藏取决于 Tailwind 把 `hidden` 排在 `flex` 之后 —— 今天成立, 但改 utility 或对该元素
              用 cn() 都会静默改变结果。这里只 emit 一个 display 类, 不存在竞争。 */}
          <div className={`min-w-0 min-h-0 ${isMobile && pane !== "list" ? "hidden" : "flex flex-col"}`}>
            <div className="grid grid-cols-2 gap-2 mb-3">
              <Input
                placeholder="搜索名称或代码..."
                value={q}
                onChange={(e) => setQ(e.target.value)}
                className="col-span-2"
              />
              <Select value={vendor} onValueChange={setVendor}>
                <SelectTrigger className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">全部数据源</SelectItem>
                  {vendors.map((v) => (
                    <SelectItem key={v} value={v}>{v}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select value={category} onValueChange={setCategory}>
                <SelectTrigger className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">全部类别</SelectItem>
                  {ASSET_CATEGORY_OPTIONS.map((c) => (
                    <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex-1 min-h-0 overflow-auto space-y-1 pr-1">
              {filtered.map((a) => {
                const k = keyOf(a);
                const checked = pending.has(k);
                return (
                  <div
                    key={k}
                    role="button"
                    tabIndex={0}
                    onClick={() => toggle(a)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        toggle(a);
                      }
                    }}
                    className={`w-full text-left px-3 py-2 rounded-md hover:bg-accent flex items-center gap-3 cursor-pointer ${checked ? "bg-accent/60" : ""}`}
                  >
                    <div
                      className={`size-4 shrink-0 rounded-[4px] border flex items-center justify-center ${
                        checked ? "bg-primary border-primary text-primary-foreground" : "border-border bg-input-background"
                      }`}
                    >
                      {checked && <Check className="w-3 h-3" />}
                    </div>
                    <span className="text-sm flex-1 min-w-0 truncate">{a.name || a.symbol}</span>
                    {(a.currency ?? "CNY") !== "CNY" && (
                      <Badge variant="outline" className="text-xs px-1 py-0 text-muted-foreground shrink-0">{a.currency}</Badge>
                    )}
                    {/* 行情日期区间(取代原「滞后 N 日」徽章): 显示清洗后行情的「起始日 - 截止日」,
                        滞后=红字, 无清洗数据=「暂无行情数据」灰字, 正常=灰字。
                        判据与文案统一在 lib/asset-range.ts(三处 UI 共用, 不各写一份)。
                        窄屏(手机)隐藏: 一行已容不下「币种 + 区间 + ETF 徽章 + 代码」,
                        强行挤会把代码挤没 —— 保留原有窄屏布局。 */}
                    {(() => {
                      const tone = rangeTone({
                        firstDate: a.first_clean_date,
                        lastDate: a.last_clean_date,
                        isLagging: a.is_lagging ?? a.is_stale,
                      });
                      const text = formatRangeCN(a.first_clean_date, a.last_clean_date);
                      return (
                        <span
                          title={text ?? NO_DATA_LABEL}
                          className={`hidden sm:inline-block w-[12.5rem] shrink-0 text-right text-xs tabular-nums whitespace-nowrap ${RANGE_TONE_CLASS[tone]}`}
                        >
                          {text ?? NO_DATA_LABEL}
                        </span>
                      );
                    })()}
                    {a.logical_source === "etf" ? (
                      <Badge variant="secondary" className="font-normal px-1.5 text-xs">ETF{typeof a.adjust === "string" && a.adjust ? ` · ${ADJUST_LABEL[a.adjust] ?? a.adjust}` : ""}</Badge>
                    ) : a.logical_source === "cn_index" ? (
                      <Badge variant="secondary" className="font-normal px-1.5 text-xs">指数</Badge>
                    ) : a.vendor ? (
                      <Badge variant="secondary" className="font-normal px-1.5 text-xs">{a.vendor}</Badge>
                    ) : null}
                    <span className="text-xs text-muted-foreground font-mono">
                      {a.symbol}
                      {a.adjust && a.logical_source !== "etf" ? ` · ${ADJUST_LABEL[a.adjust] ?? a.adjust}` : ""}
                      {a.category ? ` · ${ASSET_CATEGORY_LABELS[a.category] ?? a.category}` : ""}
                    </span>
                  </div>
                );
              })}
              {/* 空态分三种: 搜索无果 / 筛掉 / 真没东西。只有「搜索无果」才给新增入口 ——
                  前两者是用户在筛选, 冒出一个"新建"按钮只会误导。 */}
              {filtered.length === 0 && (
                q.trim() !== "" ? (
                  <div className="px-3 py-6 text-center space-y-2">
                    <p className="text-sm text-muted-foreground">
                      库中找不到「{q.trim()}」对应的标的
                    </p>
                    {canManageAssets ? (
                      <>
                        <Button
                          variant="outline"
                          size="sm"
                          className="border-dashed"
                          onClick={() => setCreateOpen(true)}
                        >
                          <Plus className="w-4 h-4 mr-1" /> 新增该标的
                        </Button>
                        <p className="text-xs text-muted-foreground">
                          填写数据源与代码, 保存后系统自动拉取并清洗历史行情。
                        </p>
                      </>
                    ) : (
                      <p className="text-xs text-muted-foreground">
                        新增标的需要资产编辑权限，请联系管理员。
                      </p>
                    )}
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground px-3 py-4">无可选资产</p>
                )
              )}
            </div>
          </div>

          {/* 右: 推荐 ETF */}
          {/* 同左列: display 互斥, 不依赖产物顺序 */}
          <div className={`min-w-0 min-h-0 md:border-l md:border-border md:pl-4 ${isMobile && pane !== "recommended" ? "hidden" : "flex flex-col"}`}>
            <div className="shrink-0 text-xs font-medium text-muted-foreground uppercase tracking-wide mb-2">推荐 ETF（点击整组多选）</div>
            {recommended.some((g) => g.assets.length > 0) ? (
              <div className="flex-1 min-h-0 overflow-auto space-y-3 pr-1">
                {recommended.map((g) => {
                  const ks = g.assets.filter((x) => !x.picked).map((x) => keyOf(x.asset));
                  const allChecked = ks.length > 0 && ks.every((k) => pending.has(k));
                  return (
                    <div key={g.label}>
                      <Badge
                        variant={allChecked ? "default" : "secondary"}
                        className="font-normal cursor-pointer select-none mb-1.5"
                        onClick={() => toggleRecommended(g)}
                      >
                        {g.label}（{g.assets.length}）
                      </Badge>
                      <div className="flex flex-col gap-1">
                        {g.assets.length === 0 ? (
                          <p className="text-xs text-muted-foreground">该组标的暂不可用</p>
                        ) : g.assets.every((x) => x.picked) ? (
                          <p className="text-xs text-muted-foreground">该组已全部选入该象限</p>
                        ) : null}
                        {g.assets.map(({ asset: a, picked }) => (
                          <button
                            key={keyOf(a)}
                            type="button"
                            disabled={picked}
                            title={picked ? "已选入该象限，请从象限卡片移除" : `${a.name} (${a.symbol})`}
                            onClick={() => !picked && toggle(a)}
                            className={`text-left flex items-center gap-1.5 text-xs px-2 py-1 rounded border select-none ${
                              picked
                                ? "border-border text-muted-foreground opacity-40 cursor-not-allowed"
                                : "cursor-pointer hover:border-primary/40"
                            } ${
                              pending.has(keyOf(a))
                                ? "border-primary text-primary bg-primary/10"
                                : picked
                                  ? ""
                                  : "border-border text-muted-foreground"
                            }`}
                          >
                            <span className="size-3 shrink-0 rounded-[3px] border flex items-center justify-center">
                              {pending.has(keyOf(a)) && <Check className="w-2.5 h-2.5" />}
                            </span>
                            <span className="font-medium truncate">{a.name || a.symbol}</span>
                            <span className="font-mono opacity-70 shrink-0">({a.symbol})</span>
                            {picked && (
                              <span className="ml-auto text-xs text-muted-foreground shrink-0">已选</span>
                            )}
                          </button>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">暂无推荐资产</p>
            )}
          </div>
        </div>
        {/* 基座 DialogFooter 带 `sm:justify-end`; 无前缀的 `justify-between` 与它**不会**被 twMerge 去重
            (跨 variant 不去重), 两者并存时 `sm:` 块在 ≥640px 胜出 → 页脚会丢掉 space-between。
            必须写成 `sm:justify-between` 才能覆盖基座。 */}
        <DialogFooter className="shrink-0 border-t border-border pt-3 flex-row sm:justify-between items-center gap-2">
          <span className="text-xs text-muted-foreground">已选 {pending.size} 项</span>
          <div className="flex gap-2">
            <Button variant="ghost" onClick={() => handleOpenChange(false)}>取消</Button>
            <Button onClick={confirm} disabled={pending.size === 0}>确认添加</Button>
          </div>
        </DialogFooter>
      </DialogContent>
      {/* 新增投资品: 与 /admin/assets 的新增表单同口径(共享 @/lib/asset-form + 同一端点)。
          用组件里的 state 控制开合, 不用 DialogTrigger —— 入口在空态里, 不在页脚。
          新建成功后直接关闭本 picker: 该资产已被选入象限, 让用户看到 chip 落位。 */}
      <CreateAssetDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        defaultQuery={q}
        onCreated={(a) => {
          onAssetCreated(a);
          handleOpenChange(false);
        }}
      />

      {/* 非 CNY 资产二次确认: 已按每日汇率折算为 CNY, 但仍提示跨市场交易日历差异 */}
      <AlertDialog open={pendingNonCny != null} onOpenChange={(v) => { if (!v) setPendingNonCny(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>包含外币计价资产</AlertDialogTitle>
            <AlertDialogDescription asChild>
              <div className="space-y-2">
                <p>
                  以下资产以<strong>外币计价</strong>（非人民币）：
                </p>
                <ul className="text-sm list-disc pl-4">
                  {(pendingNonCny ?? []).filter((a) => (a.currency ?? "CNY") !== "CNY").map((a) => (
                    <li key={`${a.symbol}@${a.source}`}>{a.name || a.symbol}（{a.currency}）</li>
                  ))}
                </ul>
                <p>
                  系统会按<strong>每日汇率</strong>把它们的价格折算成人民币后再回测，
                  <strong>汇率变动已计入</strong>收益。需要注意两点：
                </p>
                <ul className="text-sm list-disc pl-4">
                  <li>这些市场的交易日历与 A 股不同，休市日按清洗规则线性插值，插值价 ≠ 可成交价；</li>
                  <li>汇率缺失日不会用相邻日填充，当日该资产不产生净值点。</li>
                </ul>
                <p>确定继续添加吗？</p>
              </div>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction onClick={() => { const l = pendingNonCny!; setPendingNonCny(null); proceedPick(l); }}>
              仍要添加
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Dialog>
  );
}
