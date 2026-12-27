import assert from "node:assert/strict";
import { test } from "vitest";
import {
  buildReturnDistribution,
  formatPercentagePoint,
  formatSharePercent,
  parseReturnHistogram,
} from "./return-bins";

function approx(actual: number | null, expected: number, epsilon = 1e-9) {
  assert.notEqual(actual, null);
  assert.ok(
    actual != null && Math.abs(actual - expected) <= epsilon,
    `expected ${expected}, got ${actual}`,
  );
}

function sumPct(values: Array<number | null>): number {
  return values.reduce<number>((sum, value) => sum + (value ?? 0), 0);
}

test("parseReturnHistogram ignores malformed entries and merges duplicate bins", () => {
  const parsed = parseReturnHistogram([
    { bin: -1, count: 2 },
    { bin: 0, count: 3 },
    { bin: 0, count: 1 },
    { bin: Number.NaN, count: 10 },
    { bin: 1, count: Number.POSITIVE_INFINITY },
    { bin: 2, count: -1 },
    { bin: 3, count: 1.5 },
    null,
    { bin: "4", count: 1 },
  ]);

  assert.deepEqual(parsed.bins, [
    { bin: -1, count: 2 },
    { bin: 0, count: 4 },
  ]);
  assert.equal(parsed.total, 6);
  assert.equal(parsed.invalidEntries, 6);
});

test("parseReturnHistogram handles missing and non-array input", () => {
  assert.deepEqual(parseReturnHistogram(undefined), {
    bins: [],
    total: 0,
    invalidEntries: 0,
  });
  assert.deepEqual(parseReturnHistogram({ bin: 0, count: 1 }), {
    bins: [],
    total: 0,
    invalidEntries: 1,
  });
  assert.equal(parseReturnHistogram([]).total, 0);
});

test("normalizes both distributions on shared bins and preserves valid zero counts", () => {
  const dist = buildReturnDistribution(
    [
      { bin: -1, count: 1 },
      { bin: 0, count: 2 },
      { bin: 1, count: 1 },
    ],
    [
      { bin: -1, count: 3 },
      { bin: 0, count: 1 },
      { bin: 1, count: 0 },
    ],
  );

  assert.equal(dist.hasIndex, true);
  assert.equal(dist.hasBenchmark, true);
  assert.equal(dist.benchmarkStatus, "included");
  assert.equal(dist.step, 1);
  assert.deepEqual(
    dist.bins.map((item) => item.label),
    ["-1.0%", "0.0%", "1.0%"],
  );
  assert.equal(dist.bins[0].rangeLabel, "-1.5% ~ -0.5%");

  approx(dist.bins[0].indexPct, 25);
  approx(dist.bins[1].indexPct, 50);
  approx(dist.bins[2].indexPct, 25);
  approx(dist.bins[0].benchmarkPct, 75);
  approx(dist.bins[1].benchmarkPct, 25);

  assert.equal(dist.bins[2].benchmarkCount, 0);
  approx(dist.bins[2].benchmarkPct, 0);

  approx(sumPct(dist.bins.map((item) => item.indexPct)), 100);
  approx(sumPct(dist.bins.map((item) => item.benchmarkPct)), 100);
});

test("normalizes benchmark independently when sample counts differ", () => {
  const dist = buildReturnDistribution(
    [
      { bin: 0, count: 1 },
      { bin: 1, count: 1 },
    ],
    [
      { bin: 0, count: 1 },
      { bin: 1, count: 3 },
    ],
  );

  approx(dist.bins[0].indexPct, 50);
  approx(dist.bins[1].indexPct, 50);
  approx(dist.bins[0].benchmarkPct, 25);
  approx(dist.bins[1].benchmarkPct, 75);
  assert.equal(dist.totalIndex, 2);
  assert.equal(dist.totalBenchmark, 4);
});

test("aligns shifted tails on shared bins without inventing missing observations", () => {
  const dist = buildReturnDistribution(
    [
      { bin: 0, count: 1 },
      { bin: 1, count: 2 },
      { bin: 2, count: 1 },
    ],
    [
      { bin: 1, count: 2 },
      { bin: 2, count: 1 },
      { bin: 3, count: 1 },
    ],
  );

  assert.deepEqual(
    dist.bins.map((item) => item.bin),
    [0, 1, 2, 3],
  );
  assert.equal(dist.bins[0].indexCount, 1);
  assert.equal(dist.bins[0].benchmarkCount, null);
  assert.equal(dist.bins[0].benchmarkPct, null);

  assert.equal(dist.bins[3].indexCount, null);
  assert.equal(dist.bins[3].indexPct, null);
  assert.equal(dist.bins[3].benchmarkCount, 1);
  approx(dist.bins[3].benchmarkPct, 25);
});

test("misaligned benchmark bins are not silently overlaid", () => {
  const dist = buildReturnDistribution(
    [
      { bin: 0, count: 1 },
      { bin: 1, count: 1 },
      { bin: 2, count: 1 },
    ],
    [
      { bin: 0.5, count: 1 },
      { bin: 1.5, count: 1 },
      { bin: 2.5, count: 1 },
    ],
  );

  assert.equal(dist.hasBenchmark, false);
  assert.equal(dist.benchmarkStatus, "misaligned");
  assert.deepEqual(
    dist.bins.map((item) => item.bin),
    [0, 1, 2],
  );
  assert.ok(
    dist.bins.every(
      (item) => item.benchmarkCount === null && item.benchmarkPct === null,
    ),
  );
});

test("handles a constant single-bin distribution", () => {
  const dist = buildReturnDistribution([{ bin: 0.5, count: 10 }]);

  assert.equal(dist.step, null);
  assert.equal(dist.bins.length, 1);
  assert.equal(dist.hasBenchmark, false);
  assert.equal(dist.benchmarkStatus, "missing");
  assert.equal(dist.bins[0].label, "0.5%");
  assert.equal(dist.bins[0].rangeLabel, "中心 0.5%");
  assert.equal(dist.bins[0].lower, null);
  assert.equal(dist.bins[0].upper, null);
  assert.equal(dist.bins[0].indexCount, 10);
  approx(dist.bins[0].indexPct, 100);
});

test("keeps extreme skew tails and surfaces malformed entries", () => {
  const dist = buildReturnDistribution([
    { bin: -4, count: 1 },
    { bin: -2, count: 0 },
    { bin: 0, count: 98 },
    { bin: 2, count: 0 },
    { bin: 4, count: 1 },
    { bin: Number.NaN, count: 1 },
  ]);

  assert.equal(dist.invalidIndex, 1);
  assert.equal(dist.invalidBenchmark, 0);
  assert.equal(dist.bins.length, 5);
  assert.equal(dist.bins[0].bin, -4);
  assert.equal(dist.bins[4].bin, 4);
  assert.equal(dist.bins[1].indexCount, 0);
  assert.equal(dist.bins[1].indexPct, 0);
  approx(dist.bins[2].indexPct, 98);
  approx(sumPct(dist.bins.map((item) => item.indexPct)), 100);
});

test("distinguishes missing benchmark bins from malformed benchmark data", () => {
  const withInvalidEntry = buildReturnDistribution(
    [
      { bin: 0, count: 1 },
      { bin: 1, count: 1 },
    ],
    [
      { bin: 0, count: 1 },
      { bin: 1, count: -3 },
    ],
  );

  assert.equal(withInvalidEntry.benchmarkStatus, "included");
  assert.equal(withInvalidEntry.invalidBenchmark, 1);
  assert.equal(withInvalidEntry.bins[0].benchmarkCount, 1);
  approx(withInvalidEntry.bins[0].benchmarkPct, 100);
  assert.equal(withInvalidEntry.bins[1].benchmarkCount, null);
  assert.equal(withInvalidEntry.bins[1].benchmarkPct, null);

  const allInvalid = buildReturnDistribution(
    [{ bin: 0, count: 1 }],
    [{ bin: 0, count: Number.NaN }],
  );

  assert.equal(allInvalid.hasBenchmark, false);
  assert.equal(allInvalid.benchmarkStatus, "invalid");
  assert.equal(allInvalid.invalidBenchmark, 1);
  assert.equal(allInvalid.bins[0].benchmarkCount, null);
  assert.equal(allInvalid.bins[0].benchmarkPct, null);
});

test("returns no chart data when the selected histogram has no observations", () => {
  const dist = buildReturnDistribution(
    [{ bin: 0, count: 0 }],
    [{ bin: 0, count: 10 }],
  );

  assert.equal(dist.hasIndex, false);
  assert.equal(dist.bins.length, 0);
  assert.equal(dist.totalIndex, 0);
  assert.equal(dist.totalBenchmark, 10);
  assert.equal(buildReturnDistribution(null).bins.length, 0);
});

test("formats percentage-point labels and normalized shares without fake zero", () => {
  assert.equal(formatPercentagePoint(-0.001, 2), "0.00%");
  assert.equal(formatPercentagePoint(1.25, 2), "1.25%");
  assert.equal(formatPercentagePoint(Number.NaN), "—");

  assert.equal(formatSharePercent(0), "0%");
  assert.equal(formatSharePercent(0.4), "0.4%");
  assert.equal(formatSharePercent(0.004), "0.004%");
  assert.equal(formatSharePercent(100), "100%");
  assert.equal(formatSharePercent(null), "—");
});
