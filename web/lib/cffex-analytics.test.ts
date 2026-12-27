import { describe, expect, it } from "vitest";
import {
  buildCffexAnalytics,
  computeAnnualizedPct,
  computeBasis,
  computeDaysToExpiry,
  computePremiumPct,
  computeRollCost,
  computeStats,
  downsampleSeries,
  resolveExpiryDate,
  selectAuthoritativeIndexRows,
  selectFourContracts,
  thirdFridayIso,
  type ContractDailyRow,
  type IndexDailyRow,
  type OfficialCalendar,
  type SeriesPoint,
} from "./cffex-analytics";

function contract(input: {
  tradeDate: string;
  symbol: string;
  close: number;
}): ContractDailyRow {
  return {
    tradeDate: input.tradeDate,
    symbol: input.symbol,
    variety: input.symbol.slice(0, 2) as ContractDailyRow["variety"],
    open: null,
    high: null,
    low: null,
    close: input.close,
    settle: null,
    volume: null,
    openInterest: null,
    preSettle: null,
    turnover: null,
  };
}

function indexRow(
  tradeDate: string,
  symbol: string,
  close: number,
  source = "csindex_perf",
): IndexDailyRow {
  return { tradeDate, symbol, close, source };
}

function sessionCalendar(
  sessions: string[],
  minDate = sessions[0] ?? null,
  maxDate = sessions[sessions.length - 1] ?? null,
): OfficialCalendar {
  return { sessions: new Set(sessions), minDate, maxDate };
}

const EMPTY_CALENDAR: OfficialCalendar = {
  sessions: new Set<string>(),
  minDate: null,
  maxDate: null,
};

describe("expiry and calendar guards", () => {
  it("computes the third Friday", () => {
    expect(thirdFridayIso(2027, 3)).toBe("2027-03-19");
    expect(thirdFridayIso(2026, 6)).toBe("2026-06-19");
  });

  it("rolls a holiday expiry to the next verified official session", () => {
    const calendar = sessionCalendar(
      ["2026-06-18", "2026-06-22", "2026-06-23"],
      "2026-06-01",
      "2026-06-30",
    );
    expect(resolveExpiryDate("IF2606", calendar)).toBe("2026-06-22");
    expect(computeDaysToExpiry("2026-06-18", "2026-06-22")).toBe(4);
  });

  it("returns null when calendar is missing", () => {
    expect(resolveExpiryDate("IF2606", EMPTY_CALENDAR)).toBeNull();
    expect(computeAnnualizedPct(2, null)).toBeNull();
  });

  it("guards future / uncovered and expired dates", () => {
    const calendar = sessionCalendar(["2027-03-19"], "2027-03-01", "2027-03-31");
    expect(resolveExpiryDate("IF2703", calendar)).toBe("2027-03-19");
    expect(resolveExpiryDate("IF2706", calendar)).toBeNull();

    expect(computeDaysToExpiry("2027-03-20", "2027-03-19")).toBeNull();
    expect(computeDaysToExpiry("2027-03-19", "2027-03-19")).toBe(0);
    expect(computeAnnualizedPct(1.5, 0)).toBeNull();
    expect(computeAnnualizedPct(1.5, null)).toBeNull();
    expect(computeAnnualizedPct(1.5, 30)).toBeCloseTo((1.5 * 365) / 30);
  });
});

describe("basis, premium and roll cost", () => {
  it("computes S-F basis (positive = discount) and F/S premium rate (positive = premium)", () => {
    // 期货 4100 / 现货 4000：升水 2.5% ⇒ 基差 = 现货 − 期货 = −100
    expect(computeBasis(4000, 4100)).toBe(-100);
    expect(computePremiumPct(4100, 4000)).toBeCloseTo(2.5, 12);
    // 期货 3900 / 现货 4000：贴水 −2.5% ⇒ 基差 = +100
    expect(computeBasis(4000, 3900)).toBe(100);
    expect(computePremiumPct(3900, 4000)).toBeCloseTo(-2.5, 12);
    expect(computeBasis(null, 4000)).toBeNull();
    expect(computePremiumPct(4000, 0)).toBeNull();
  });

  it("computes long and short roll cost in points and percent", () => {
    const result = computeRollCost(4000, 4050, 4000);
    expect(result.longCostPoints).toBe(50);
    expect(result.shortCostPoints).toBe(-50);
    expect(result.longCostPct).toBeCloseTo(1.25);
    expect(result.shortCostPct).toBeCloseTo(-1.25);

    const noSpot = computeRollCost(4000, 4050, null);
    expect(noSpot.longCostPoints).toBe(50);
    expect(noSpot.shortCostPoints).toBe(-50);
    expect(noSpot.longCostPct).toBeNull();
    expect(noSpot.shortCostPct).toBeNull();

    const missing = computeRollCost(null, 4050, 4000);
    expect(missing.longCostPoints).toBeNull();
  });
});

describe("contract selection and index authority", () => {
  it("selects four actual contracts in maturity order without faking missing ones", () => {
    const rows = ["IF2703", "IF2704", "IF2706", "IF2709"].map((symbol, index) =>
      contract({ tradeDate: "2027-03-01", symbol, close: 4000 + index }),
    );
    const selected = selectFourContracts(rows);
    expect(selected.map((row) => row.symbol)).toEqual([
      "IF2703",
      "IF2704",
      "IF2706",
      "IF2709",
    ]);
    expect(selected.map((row) => row.slot)).toEqual(["当月", "次月", "当季", "次季"]);

    const three = selectFourContracts(rows.slice(0, 3));
    expect(three).toHaveLength(3);
    expect(three.map((row) => row.slot)).toEqual(["当月", "次月", "当季"]);
  });

  it("keeps one authoritative index source per day and excludes xueqiu", () => {
    const chosen = selectAuthoritativeIndexRows([
      indexRow("2026-01-05", "000300", 4000, "cn_index_xueqiu"),
      indexRow("2026-01-05", "000300", 4010, "cn_index_sina"),
      indexRow("2026-01-05", "000300", 4020, "csindex_perf"),
    ]);
    expect(chosen).toHaveLength(1);
    expect(chosen[0]?.source).toBe("csindex_perf");
    expect(chosen[0]?.close).toBe(4020);
  });
});

describe("statistics and downsampling", () => {
  it("keeps signed distribution percentiles and descriptive stats", () => {
    const stat = computeStats([-2, -1, 0, 1, 2]);
    expect(stat.count).toBe(5);
    expect(stat.p10).toBeCloseTo(-1.6);
    expect(stat.p30).toBeCloseTo(-0.8);
    expect(stat.p50).toBeCloseTo(0);
    expect(stat.p70).toBeCloseTo(0.8);
    expect(stat.p90).toBeCloseTo(1.6);
    expect(stat.mean).toBeCloseTo(0);
    expect(stat.std).toBeCloseTo(Math.sqrt(2));
    expect(stat.positiveCount).toBe(2);
    expect(stat.negativeCount).toBe(2);
    expect(stat.latest).toBe(2);
    expect(stat.latestPercentile).toBeCloseTo(100);

    const missing = computeStats([null, undefined]);
    expect(missing.count).toBe(0);
    expect(missing.p50).toBeNull();
  });

  it("downsamples monthly by taking the last observation in each bucket", () => {
    const points: SeriesPoint[] = [
      "2026-01-05",
      "2026-01-12",
      "2026-01-19",
      "2026-02-02",
    ].map((date, index) => ({
      date,
      basis: index,
      premium: index,
      ann: index,
      rollLongPct: index,
      rollLongPoints: index,
      indexClose: 4000,
      nearSymbol: "IF2601",
      farSymbol: "IF2602",
    }));
    const monthly = downsampleSeries(points, "monthly");
    expect(monthly.map((point) => point.date)).toEqual(["2026-01-19", "2026-02-02"]);
  });
});

describe("analytics assembly guards", () => {
  it("does not mix different trading dates", () => {
    const futures = [
      contract({ tradeDate: "2026-01-05", symbol: "IF2703", close: 4000 }),
      contract({ tradeDate: "2026-01-05", symbol: "IF2704", close: 4010 }),
    ];
    const indices = [indexRow("2026-01-04", "000300", 3900)];
    const data = buildCffexAnalytics({ futures, indices, calendar: EMPTY_CALENDAR });
    const snapshot = data.snapshots.find((item) => item.variety === "IF");

    expect(snapshot?.tradeDate).toBe("2026-01-05");
    expect(snapshot?.futuresDate).toBe("2026-01-05");
    expect(snapshot?.indexDate).toBeNull();
    expect(snapshot?.indexClose).toBeNull();
    expect(snapshot?.contracts[0]?.basis).toBeNull();
    expect(snapshot?.contracts[0]?.premiumPct).toBeNull();
    expect(snapshot?.rolls[0]?.longCostPoints).toBe(10);
    expect(snapshot?.rolls[0]?.longCostPct).toBeNull();
    expect(data.history.IF.ranges["1Y"].points).toHaveLength(0);
  });

  it("computes same-day basis, ACT365 annualized and history stats", () => {
    const futures = [
      contract({ tradeDate: "2026-01-05", symbol: "IF2603", close: 4040 }),
      contract({ tradeDate: "2026-01-05", symbol: "IF2604", close: 4050 }),
    ];
    const indices = [indexRow("2026-01-05", "000300", 4000, "csindex_perf")];
    const calendar = sessionCalendar(["2026-03-20"], "2026-03-01", "2026-03-31");
    const data = buildCffexAnalytics({ futures, indices, calendar });
    const snapshot = data.snapshots.find((item) => item.variety === "IF");

    expect(snapshot?.indexDate).toBe("2026-01-05");
    // close 4040 vs spot 4000 → 基差（S − F）= −40
    expect(snapshot?.contracts[0]?.basis).toBe(-40);
    expect(snapshot?.contracts[0]?.premiumPct).toBeCloseTo(1);
    expect(snapshot?.contracts[0]?.daysToExpiry).toBe(74);
    expect(snapshot?.contracts[0]?.annPremiumPct).toBeCloseTo(365 / 74);
    expect(snapshot?.rolls[0]?.longCostPoints).toBe(10);
    expect(snapshot?.rolls[0]?.longCostPct).toBeCloseTo(0.25);

    const history = data.history.IF;
    expect(history.ranges["1Y"].points).toHaveLength(1);
    expect(history.stats["1Y"].basis.count).toBe(1);
    expect(history.stats["1Y"].ann.count).toBe(1);
    expect(history.stats["1Y"].rollLong.count).toBe(1);
  });
});
