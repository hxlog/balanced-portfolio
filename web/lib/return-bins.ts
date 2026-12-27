/**
 * 日收益率直方图的共享分箱、归一化与格式化纯函数。
 *
 * 单位与 `/api/valuation/[code]/benchmark-stats` 保持一致：
 * `histogram[].bin` 为日收益率百分数点（1.25 即 1.25%），`count` 为观测日数。
 * 本模块不改变端点单位，不补 0、不裁剪两侧尾部，也不为缺失分箱虚构观测。
 */

const MAX_GENERATED_BINS = 512;
const BIN_PRECISION = 12;
const EPS = 1e-9;

export interface ParsedHistogramBin {
  bin: number;
  count: number;
}

export interface ParsedHistogram {
  bins: ParsedHistogramBin[];
  total: number;
  invalidEntries: number;
}

export interface ReturnDistributionBin {
  /** 共享分箱中心，端点原始单位（百分数点）。 */
  bin: number;
  /** 由共享等距分箱推断的上下界；单箱/非等距时为 null。 */
  lower: number | null;
  upper: number | null;
  /** 横轴短标签，例如 -1.5%。 */
  label: string;
  /** tooltip 区间标签。 */
  rangeLabel: string;
  indexCount: number | null;
  indexPct: number | null;
  benchmarkCount: number | null;
  benchmarkPct: number | null;
}

export type BenchmarkStatus = "included" | "missing" | "invalid" | "misaligned";

export interface ReturnDistribution {
  bins: ReturnDistributionBin[];
  totalIndex: number;
  totalBenchmark: number;
  hasIndex: boolean;
  hasBenchmark: boolean;
  benchmarkStatus: BenchmarkStatus;
  /** 共享分箱步长（百分数点）；无法推断时为 null。 */
  step: number | null;
  invalidIndex: number;
  invalidBenchmark: number;
}

interface BinGrid {
  centers: number[];
  step: number | null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function normalizeBin(value: number): number {
  const normalized = Number(value.toPrecision(BIN_PRECISION));
  return Object.is(normalized, -0) ? 0 : normalized;
}

function nearlyEqual(a: number, b: number, tolerance = EPS): boolean {
  return Math.abs(a - b) <= tolerance * Math.max(1, Math.abs(a), Math.abs(b));
}

/** 相对容差，用于分箱步长倍数校验。 */
function isNearlyInteger(value: number, tolerance = 1e-6): boolean {
  if (!Number.isFinite(value)) return false;
  const nearest = Math.round(value);
  return Math.abs(value - nearest) <= tolerance * Math.max(1, Math.abs(value));
}

/** 绝对容差，用于小数位推断。 */
function isWholeNumber(value: number, tolerance = 1e-6): boolean {
  return Number.isFinite(value) && Math.abs(value - Math.round(value)) <= tolerance;
}

function uniqueSorted(values: readonly number[]): number[] {
  const sorted = [...values].sort((a, b) => a - b);
  const result: number[] = [];
  for (const value of sorted) {
    const previous = result[result.length - 1];
    if (previous === undefined || !nearlyEqual(previous, value, 1e-10)) {
      result.push(value);
    }
  }
  return result;
}

function decimalsFor(values: readonly number[]): number {
  const samples = values.filter((value) => Number.isFinite(value));
  if (samples.length === 0) return 1;

  for (let digits = 0; digits <= 4; digits += 1) {
    const scale = 10 ** digits;
    if (samples.every((value) => isWholeNumber(value * scale))) {
      return Math.max(1, digits);
    }
  }
  return 4;
}

function trimTrailingZeros(text: string): string {
  return text.includes(".") ? text.replace(/\.?0+$/, "") : text;
}

/** 将百分数点格式化为带 % 的标签，避免出现 "-0.00%"。 */
export function formatPercentagePoint(value: number, digits = 2): string {
  if (!Number.isFinite(value)) return "—";
  const safeDigits = Math.max(0, Math.min(6, Math.trunc(digits)));
  const rounded = Number(value.toFixed(safeDigits));
  const normalized = Object.is(rounded, -0) ? 0 : rounded;
  return `${normalized.toFixed(safeDigits)}%`;
}

/** 格式化归一化密度（%），小尾部保留足够精度，不显示成假 0。 */
export function formatSharePercent(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  if (value === 0) return "0%";

  const abs = Math.abs(value);
  const digits = abs >= 10 ? 1 : abs >= 1 ? 2 : abs >= 0.01 ? 3 : 4;
  const rounded = Number(value.toFixed(digits));
  if (rounded === 0) {
    if (value > 0) {
      return `<${trimTrailingZeros((10 ** -digits).toFixed(digits))}%`;
    }
    return "0%";
  }
  return `${trimTrailingZeros(value.toFixed(digits))}%`;
}

/** 解析直方图；非法项计入 invalidEntries，重复 bin 合并计数。 */
export function parseReturnHistogram(input: unknown): ParsedHistogram {
  if (input == null) {
    return { bins: [], total: 0, invalidEntries: 0 };
  }
  if (!Array.isArray(input)) {
    return { bins: [], total: 0, invalidEntries: 1 };
  }

  const counts = new Map<number, number>();
  let invalidEntries = 0;

  for (const item of input) {
    if (!isRecord(item)) {
      invalidEntries += 1;
      continue;
    }

    const rawBin = item.bin;
    const rawCount = item.count;
    if (
      typeof rawBin !== "number" ||
      !Number.isFinite(rawBin) ||
      typeof rawCount !== "number" ||
      !Number.isSafeInteger(rawCount) ||
      rawCount < 0
    ) {
      invalidEntries += 1;
      continue;
    }

    const bin = normalizeBin(rawBin);
    const previous = counts.get(bin) ?? 0;
    const merged = previous + rawCount;
    if (!Number.isSafeInteger(merged)) {
      invalidEntries += 1;
      continue;
    }
    counts.set(bin, merged);
  }

  const bins: ParsedHistogramBin[] = [...counts.entries()]
    .map(([bin, count]) => ({ bin, count }))
    .sort((a, b) => a.bin - b.bin);
  const total = bins.reduce((sum, item) => sum + item.count, 0);

  return { bins, total, invalidEntries };
}

/** 推断等距分箱步长；非等距或单箱返回 null。 */
export function inferBinStep(centers: readonly number[]): number | null {
  const normalized = centers
    .filter((center) => Number.isFinite(center))
    .map((center) => normalizeBin(center));
  const sorted = uniqueSorted(normalized);
  if (sorted.length < 2) return null;

  const diffs: number[] = [];
  let step = Number.POSITIVE_INFINITY;

  for (let index = 1; index < sorted.length; index += 1) {
    const diff = sorted[index] - sorted[index - 1];
    if (diff > 0) {
      diffs.push(diff);
      if (diff < step) step = diff;
    }
  }

  if (!Number.isFinite(step) || step <= 0) return null;
  if (!diffs.every((diff) => isNearlyInteger(diff / step))) return null;
  return normalizeBin(step);
}

function gridForCenters(centers: readonly number[], step: number | null): BinGrid {
  const sorted = uniqueSorted(centers.map((center) => normalizeBin(center)));
  if (sorted.length === 0) return { centers: [], step: null };
  if (step == null || !Number.isFinite(step) || step <= 0) {
    return { centers: sorted, step: null };
  }

  const origin = sorted[0];
  const span = (sorted[sorted.length - 1] - origin) / step;
  if (!Number.isFinite(span) || span < 0) {
    return { centers: sorted, step: null };
  }

  const maxK = Math.round(span);
  if (maxK > MAX_GENERATED_BINS - 1) {
    return { centers: sorted, step };
  }

  const centersOnGrid: number[] = [];
  for (let k = 0; k <= maxK; k += 1) {
    centersOnGrid.push(normalizeBin(origin + k * step));
  }
  return { centers: centersOnGrid, step };
}

function alignBins(
  indexBins: readonly ParsedHistogramBin[],
  benchmarkBins: readonly ParsedHistogramBin[],
): BinGrid | null {
  const indexCenters = uniqueSorted(indexBins.map((item) => item.bin));
  const benchmarkCenters = uniqueSorted(benchmarkBins.map((item) => item.bin));
  if (indexCenters.length === 0 || benchmarkCenters.length === 0) return null;

  const indexStep = inferBinStep(indexCenters);
  const benchmarkStep = inferBinStep(benchmarkCenters);

  if (
    indexStep != null &&
    benchmarkStep != null &&
    !nearlyEqual(indexStep, benchmarkStep, 1e-6)
  ) {
    return null;
  }

  const step = indexStep ?? benchmarkStep;
  if (step == null) {
    if (indexCenters.length !== benchmarkCenters.length) return null;
    for (let i = 0; i < indexCenters.length; i += 1) {
      if (!nearlyEqual(indexCenters[i], benchmarkCenters[i], 1e-10)) {
        return null;
      }
    }
    return { centers: indexCenters, step: null };
  }

  const allCenters = uniqueSorted([...indexCenters, ...benchmarkCenters]);
  const origin = allCenters[0];

  for (const center of allCenters) {
    if (!isNearlyInteger((center - origin) / step)) return null;
  }

  const maxK = Math.round((allCenters[allCenters.length - 1] - origin) / step);
  if (!Number.isFinite(maxK) || maxK < 0 || maxK > MAX_GENERATED_BINS - 1) {
    return null;
  }

  const centers: number[] = [];
  for (let k = 0; k <= maxK; k += 1) {
    centers.push(normalizeBin(origin + k * step));
  }
  return { centers, step };
}

function sharePercent(count: number | null, total: number): number | null {
  if (count == null || !Number.isFinite(total) || total <= 0) return null;
  const pct = (count / total) * 100;
  return Number.isFinite(pct) ? pct : null;
}

/**
 * 将指数与基准直方图对齐到同一组共享分箱，并按各自有效样本归一化为密度（%）。
 * 分箱不一致时不强行叠加基准，而是仅保留指数并返回 misaligned。
 */
export function buildReturnDistribution(
  histogram: unknown,
  benchmarkHistogram?: unknown,
): ReturnDistribution {
  const index = parseReturnHistogram(histogram);
  const benchmark = parseReturnHistogram(benchmarkHistogram);

  const invalidIndex = index.invalidEntries;
  const invalidBenchmark = benchmark.invalidEntries;
  const totalIndex = index.total;
  const totalBenchmark = benchmark.total;

  const base = {
    totalIndex,
    totalBenchmark,
    invalidIndex,
    invalidBenchmark,
  } as const;

  if (totalIndex <= 0) {
    return {
      ...base,
      bins: [],
      hasIndex: false,
      hasBenchmark: false,
      benchmarkStatus: "missing",
      step: null,
    };
  }

  const indexCenters = index.bins.map((item) => item.bin);
  const indexStep = inferBinStep(indexCenters);

  let benchmarkStatus: BenchmarkStatus =
    invalidBenchmark > 0 ? "invalid" : "missing";
  let grid = gridForCenters(indexCenters, indexStep);
  let includeBenchmark = false;

  const benchmarkHasUsableData =
    totalBenchmark > 0 && benchmark.bins.length > 0;

  if (benchmarkHasUsableData) {
    const aligned = alignBins(index.bins, benchmark.bins);
    if (aligned) {
      grid = aligned;
      includeBenchmark = true;
      benchmarkStatus = "included";
    } else {
      benchmarkStatus = "misaligned";
    }
  }

  const centers = grid.centers;
  const step = grid.step;
  const indexCountMap = new Map(
    index.bins.map((item) => [item.bin, item.count] as const),
  );
  const benchmarkCountMap = includeBenchmark
    ? new Map(benchmark.bins.map((item) => [item.bin, item.count] as const))
    : null;

  const lowers: number[] = [];
  const uppers: number[] = [];
  if (step != null) {
    for (const center of centers) {
      lowers.push(normalizeBin(center - step / 2));
      uppers.push(normalizeBin(center + step / 2));
    }
  }

  const axisDigits = decimalsFor(step != null ? [...centers, step] : centers);
  const edgeDigits = decimalsFor([...lowers, ...uppers]);

  const bins: ReturnDistributionBin[] = centers.map((center) => {
    const indexCount = indexCountMap.get(center) ?? null;
    const benchmarkCount = benchmarkCountMap?.get(center) ?? null;
    const indexPct = sharePercent(indexCount, totalIndex);
    const benchmarkPct = includeBenchmark
      ? sharePercent(benchmarkCount, totalBenchmark)
      : null;

    const lower = step != null ? normalizeBin(center - step / 2) : null;
    const upper = step != null ? normalizeBin(center + step / 2) : null;
    const label = formatPercentagePoint(center, axisDigits);
    const rangeLabel =
      lower != null && upper != null
        ? `${formatPercentagePoint(lower, edgeDigits)} ~ ${formatPercentagePoint(upper, edgeDigits)}`
        : `中心 ${label}`;

    return {
      bin: center,
      lower,
      upper,
      label,
      rangeLabel,
      indexCount,
      indexPct,
      benchmarkCount: includeBenchmark ? benchmarkCount : null,
      benchmarkPct,
    };
  });

  return {
    ...base,
    bins,
    hasIndex: true,
    hasBenchmark: includeBenchmark,
    benchmarkStatus,
    step,
  };
}
