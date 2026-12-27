import { cacheLife, cacheTag } from "next/cache";
import { pool } from "@/lib/db";
import {
  ALLOWED_INDEX_SOURCES,
  INDEX_SYMBOL_BY_VARIETY,
  VARIETIES,
  addDaysIso,
  buildCffexAnalytics,
  type CffexDashboardData,
  type ContractDailyRow,
  type IndexDailyRow,
  type OfficialCalendar,
  type Variety,
} from "@/lib/cffex-analytics";

const VARIETY_LIST: string[] = [...VARIETIES];
const INDEX_SYMBOL_LIST: string[] = Object.values(INDEX_SYMBOL_BY_VARIETY);
const INDEX_SOURCE_LIST: string[] = [...ALLOWED_INDEX_SOURCES];

const FUTURES_DATASET = "cffex_futures";
const FUTURES_SOURCE = "cffex";
const INDEX_DATASET = "index_quote";

const HISTORY_LOOKBACK_DAYS = 365 * 5 + 60;
const CALENDAR_FORWARD_DAYS = 550;

const EMPTY_CALENDAR: OfficialCalendar = {
  sessions: new Set<string>(),
  minDate: null,
  maxDate: null,
};

interface ContractDbRow {
  trade_date: string;
  symbol: string;
  variety: string;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number | null;
  settle: number | null;
  volume: number | null;
  open_interest: number | null;
  pre_settle: number | null;
  turnover: number | null;
}

interface IndexDbRow {
  trade_date: string;
  symbol: string;
  close: number | null;
  source: string;
}

function toIsoDate(value: string | Date | null | undefined): string | null {
  if (value == null) return null;
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value.toISOString().slice(0, 10);
  }
  const match = /^(\d{4}-\d{2}-\d{2})/.exec(value.trim());
  return match ? match[1] ?? null : null;
}

function toNullableNumber(value: unknown): number | null {
  if (value == null) return null;
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

async function hasTableColumns(table: string, columns: readonly string[]): Promise<boolean> {
  const result = await pool.query<{ column_name: string }>(
    `SELECT column_name
     FROM information_schema.columns
     WHERE table_schema = $1
       AND table_name = $2
       AND column_name = ANY($3::text[])`,
    ["public", table, [...columns]],
  );
  const existing = new Set(result.rows.map((row) => row.column_name));
  return columns.every((column) => existing.has(column));
}

/**
 * 来源政策（默认拒绝，与 ddl/90 / web/lib/macro-data.ts / duo-history.ts 同口径）：
 * 只有 `allow_web = true` 且 `reviewed_at IS NOT NULL` 的 (dataset, source) 才允许公开读取；
 * 政策表缺失、无记录或未审阅一律拒绝（fail-closed），不回退静态白名单。
 */
async function resolveReadModelPolicy(): Promise<{
  futuresAllowed: boolean;
  indexSources: string[];
}> {
  const policyReady = await hasTableColumns("bp_source_policy", [
    "dataset",
    "source",
    "allow_web",
    "reviewed_at",
  ]);
  if (!policyReady) {
    return { futuresAllowed: false, indexSources: [] };
  }

  const result = await pool.query<{
    dataset: string;
    source: string;
    allow_web: boolean;
    reviewed_at: Date | string | null;
  }>(
    `SELECT dataset, source, allow_web, reviewed_at
     FROM public.bp_source_policy
     WHERE (dataset = $1 AND source = $2)
        OR (dataset = $3 AND source = ANY($4::text[]))`,
    [FUTURES_DATASET, FUTURES_SOURCE, INDEX_DATASET, INDEX_SOURCE_LIST],
  );

  const allowed = (row: { allow_web: boolean; reviewed_at: Date | string | null }) =>
    row.allow_web === true && row.reviewed_at != null;
  const cffexRow = result.rows.find(
    (row) => row.dataset === FUTURES_DATASET && row.source === FUTURES_SOURCE,
  );
  const indexRows = result.rows.filter((row) => row.dataset === INDEX_DATASET);
  const futuresAllowed = cffexRow ? allowed(cffexRow) : false;

  const indexSources = Array.from(
    new Set(
      indexRows
        .filter(allowed)
        .map((row) => row.source)
        .filter((source) => INDEX_SOURCE_LIST.includes(source)),
    ),
  );

  return { futuresAllowed, indexSources };
}

async function loadOfficialCalendar(
  startDate: string,
  endDate: string,
): Promise<OfficialCalendar> {
  const ready = await hasTableColumns("bp_trading_calendar", [
    "market",
    "cal_date",
    "is_trading",
    "confidence",
  ]);
  if (!ready) return EMPTY_CALENDAR;

  const result = await pool.query<{ cal_date: string; is_trading: boolean }>(
    `SELECT cal_date::text AS cal_date, is_trading
     FROM public.bp_trading_calendar
     WHERE market = $1
       AND confidence = $2
       AND cal_date BETWEEN $3::date AND $4::date
     ORDER BY cal_date`,
    ["CN", "official", startDate, endDate],
  );

  if (result.rows.length === 0) return EMPTY_CALENDAR;

  const sessions = new Set<string>();
  let minDate: string | null = null;
  let maxDate: string | null = null;

  for (const row of result.rows) {
    const date = toIsoDate(row.cal_date);
    if (!date) continue;
    if (minDate == null || date < minDate) minDate = date;
    if (maxDate == null || date > maxDate) maxDate = date;
    if (row.is_trading === true) sessions.add(date);
  }

  return { sessions, minDate, maxDate };
}

/**
 * 2019 年前可选回退：仅使用 CFFEX 合约表实际出现过的交易日，
 * 且不能晚于期货最新日（不猜未来、不猜周末）。
 */
async function mergePre2019Sessions(
  calendar: OfficialCalendar,
  latestFutures: string,
): Promise<OfficialCalendar> {
  const result = await pool.query<{ trade_date: string }>(
    `SELECT DISTINCT trade_date::text AS trade_date
     FROM public.bp_cffex_contract_daily
     WHERE variety = ANY($1::text[])
       AND trade_date < DATE '2019-01-01'
       AND trade_date <= $2::date
     ORDER BY trade_date`,
    [VARIETY_LIST, latestFutures],
  );

  const sessions = new Set(calendar.sessions);
  let minDate = calendar.minDate;
  let maxDate = calendar.maxDate;

  for (const row of result.rows) {
    const date = toIsoDate(row.trade_date);
    if (!date) continue;
    sessions.add(date);
    if (minDate == null || date < minDate) minDate = date;
    if (maxDate == null || date > maxDate) maxDate = date;
  }

  return { sessions, minDate, maxDate };
}

/**
 * 公开、有界、安全的 CFFEX 直接读模型。
 * 缓存仅应用于本函数；动态请求由页面 Suspense 内的 connection() 触发。
 */
export async function getCffexDashboard(): Promise<CffexDashboardData> {
  "use cache";
  cacheLife({ stale: 300, revalidate: 300, expire: 3600 });
  cacheTag("cffex-dashboard");

  const policy = await resolveReadModelPolicy();
  if (!policy.futuresAllowed) {
    return buildCffexAnalytics({
      futures: [],
      indices: [],
      calendar: EMPTY_CALENDAR,
    });
  }

  const latestResult = await pool.query<{ max_date: string | null }>(
    `SELECT MAX(trade_date)::text AS max_date
     FROM public.bp_cffex_contract_daily
     WHERE variety = ANY($1::text[])`,
    [VARIETY_LIST],
  );

  const latestFutures = toIsoDate(latestResult.rows[0]?.max_date ?? null);
  if (!latestFutures) {
    return buildCffexAnalytics({
      futures: [],
      indices: [],
      calendar: EMPTY_CALENDAR,
    });
  }

  const historyStart = addDaysIso(latestFutures, -HISTORY_LOOKBACK_DAYS);
  const calendarEnd = addDaysIso(latestFutures, CALENDAR_FORWARD_DAYS);

  const futuresResult = await pool.query<ContractDbRow>(
    `SELECT trade_date::text AS trade_date,
            symbol,
            variety,
            open::float8 AS open,
            high::float8 AS high,
            low::float8 AS low,
            close::float8 AS close,
            settle::float8 AS settle,
            volume::float8 AS volume,
            open_interest::float8 AS open_interest,
            pre_settle::float8 AS pre_settle,
            turnover::float8 AS turnover
     FROM public.bp_cffex_contract_daily
     WHERE variety = ANY($1::text[])
       AND trade_date BETWEEN $2::date AND $3::date
     ORDER BY trade_date, variety, symbol`,
    [VARIETY_LIST, historyStart, latestFutures],
  );

  const futures: ContractDailyRow[] = [];
  for (const row of futuresResult.rows) {
    const tradeDate = toIsoDate(row.trade_date);
    if (!tradeDate) continue;
    const variety = row.variety as Variety;
    if (!VARIETIES.includes(variety)) continue;
    const close = toNullableNumber(row.close);
    if (close == null || close <= 0) continue;
    const symbol = row.symbol.trim().toUpperCase();
    if (!symbol) continue;

    futures.push({
      tradeDate,
      symbol,
      variety,
      open: toNullableNumber(row.open),
      high: toNullableNumber(row.high),
      low: toNullableNumber(row.low),
      close,
      settle: toNullableNumber(row.settle),
      volume: toNullableNumber(row.volume),
      openInterest: toNullableNumber(row.open_interest),
      preSettle: toNullableNumber(row.pre_settle),
      turnover: toNullableNumber(row.turnover),
    });
  }

  const indices: IndexDailyRow[] = [];
  if (policy.indexSources.length > 0) {
    const indexResult = await pool.query<IndexDbRow>(
      `SELECT DISTINCT ON (symbol, trade_date)
              trade_date::text AS trade_date,
              symbol,
              close::float8 AS close,
              source
       FROM public.bp_index_quote_daily
       WHERE symbol = ANY($1::text[])
         AND adjust = 'bfq'
         AND source = ANY($2::text[])
         AND trade_date BETWEEN $3::date AND $4::date
       ORDER BY symbol,
                trade_date,
                CASE source
                  WHEN 'csindex_perf' THEN 0
                  WHEN 'cn_index_sina' THEN 1
                  ELSE 2
                END`,
      [INDEX_SYMBOL_LIST, policy.indexSources, historyStart, latestFutures],
    );

    for (const row of indexResult.rows) {
      const tradeDate = toIsoDate(row.trade_date);
      const close = toNullableNumber(row.close);
      const symbol = row.symbol.trim();
      const source = row.source.trim();
      if (!tradeDate || close == null || close <= 0 || !symbol || !source) continue;
      indices.push({ tradeDate, symbol, close, source });
    }
  }

  let calendar = await loadOfficialCalendar(historyStart, calendarEnd);
  if (historyStart < "2019-01-01") {
    calendar = await mergePre2019Sessions(calendar, latestFutures);
  }

  return buildCffexAnalytics({ futures, indices, calendar });
}
