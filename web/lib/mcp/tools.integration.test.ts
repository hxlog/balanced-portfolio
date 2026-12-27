import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Client } from "pg";
import { executeMcpTool, MCP_TOOL_DEFINITIONS } from "./tools";

const h = vi.hoisted(() => ({
  calls: [] as Array<{ text: string; values: unknown[] }>,
  errors: [] as Array<{ text: string; error: unknown }>,
  queryFn: null as null | ((text: string, values?: unknown[]) => Promise<{ rows?: unknown[] }>),
}));

vi.mock("@/lib/db", () => ({
  pool: {
    query: (text: string, values?: unknown[]) => {
      const fn = h.queryFn;
      if (!fn) return Promise.reject(new Error("pinned PG test client is not initialized"));
      const args = values ?? [];
      h.calls.push({ text, values: args });
      return fn(text, args).catch((error: unknown) => {
        h.errors.push({ text, error });
        throw error;
      });
    },
  },
}));

const RUN = process.env.BP_TOOLS_INTEGRATION === "1";
const FIXTURE_START = "2024-01-01";
const FIXTURE_END = "2024-12-31";
const FIXTURE_REVIEWED_AT = "2024-01-01T00:00:00Z";
const FIXTURE_MACRO_AS_OF = "2024-12-31T23:59:59Z";
const FIXTURE_NOTE = "bp_tools_integration_test_fixture";

const ALLOWED_DATABASES = new Set(["bp_next_x", "bp_next"]);
const LOOPBACK_HOSTS = new Set([
  "localhost",
  "127.0.0.1",
  "::1",
  "[::1]",
  "::ffff:127.0.0.1",
]);
const POLICY_SQL_RE = /public\.bp_source_policy/i;

const ALLOWED_FIXTURES: ReadonlyArray<{ dataset: string; source: string }> = [
  { dataset: "stock_master", source: "bp_stock_master" },
  { dataset: "stock_quote", source: "tencent_qt" },
  { dataset: "stock_quote", source: "sina_kline" },
  { dataset: "stock_quote", source: "tencent_kline" },
  { dataset: "stock_quote", source: "em_kline" },
  { dataset: "stock_quote", source: "em_kline:anchored" },
  { dataset: "stock_quote", source: "sina_hk_kline" },
  { dataset: "stock_quote", source: "tencent_hk_kline" },
  { dataset: "stock_quote", source: "tencent_hk_kline:ratio" },
  { dataset: "stock_quote", source: "sina_hk_kline:anchored" },
  { dataset: "etf_master", source: "sina_fund_list" },
  { dataset: "etf_quote", source: "tencent_qt" },
  { dataset: "etf_quote", source: "tencent_etf_kline" },
  { dataset: "etf_quote", source: "sina_etf_kline" },
  { dataset: "etf_quote", source: "sina_etf_kline:factor" },
  { dataset: "etf_quote", source: "tencent_etf_kline:ratio" },
  { dataset: "etf_quote", source: "em_kline" },
  { dataset: "fund_master", source: "bp_fund_master" },
  { dataset: "fund_nav", source: "em_rankhandler" },
  { dataset: "fund_nav", source: "em_lsjz" },
  { dataset: "fund_nav", source: "em_pingzhongdata" },
  { dataset: "fund_performance", source: "bp_fund_performance" },
  { dataset: "fund_tracking", source: "csindex_perf" },
  { dataset: "index_master", source: "bp_index_master" },
  { dataset: "index_quote", source: "csindex_perf" },
  { dataset: "index_quote", source: "cni_index" },
  { dataset: "index_quote", source: "cn_index_em" },
  { dataset: "index_quote", source: "cn_index_sina" },
  { dataset: "index_quote", source: "cn_index_tx" },
  { dataset: "index_valuation", source: "pingan_index" },
  { dataset: "index_valuation", source: "csindex_value" },
  { dataset: "index_valuation", source: "csindex_perf" },
  { dataset: "cffex_futures", source: "cffex" },
  { dataset: "cffex_basis", source: "cffex" },
  { dataset: "macro_rates", source: "treasury" },
  { dataset: "macro_rates", source: "real" },
  { dataset: "macro_rates", source: "cn" },
  { dataset: "macro_rates", source: "cn2" },
  { dataset: "macro_rates", source: "gz" },
  { dataset: "macro_rates", source: "sofr" },
  { dataset: "macro_rates", source: "liquidity" },
  { dataset: "macro_rates", source: "derived" },
  { dataset: "mvi_published", source: "bp_mvi_published" },
];

let client: Client | null = null;
let txOpen = false;
let guarded = false;
let savepointSeq = 0;

function requireClient(): Client {
  if (!client) throw new Error("pinned PG test client is not connected");
  return client;
}

function resetCaptured(): void {
  h.calls.length = 0;
  h.errors.length = 0;
}

function describeSqlError(error: unknown, text: string): string {
  const e = error as { code?: unknown; message?: unknown; detail?: unknown };
  const code = typeof e.code === "string" ? e.code : "SQL_ERROR";
  const message = typeof e.message === "string" ? e.message : String(error);
  const detail = typeof e.detail === "string" ? ` (${e.detail})` : "";
  return `${code}: ${message}${detail} :: ${text.replace(/\s+/g, " ").slice(0, 400)}`;
}

function assertNoRecordedSqlErrors(): void {
  if (h.errors.length === 0) return;
  throw new Error(
    `PostgreSQL raised errors that tools.ts swallowed: ${h.errors
      .map((entry) => describeSqlError(entry.error, entry.text))
      .join(" || ")}`,
  );
}

function assertToolSqlReachedData(toolName: string, dataSql: RegExp): void {
  expect(
    h.calls.some((call) => POLICY_SQL_RE.test(call.text)),
    `${toolName} must execute the real bp_source_policy check`,
  ).toBe(true);
  expect(
    h.calls.some((call) => dataSql.test(call.text)),
    `${toolName} must execute real SQL matching ${dataSql}`,
  ).toBe(true);
}

function assertOnlyPolicyQueries(): void {
  const nonPolicy = h.calls.find((call) => !POLICY_SQL_RE.test(call.text));
  expect(
    nonPolicy,
    `denied call must not execute data SQL: ${nonPolicy?.text ?? ""}`,
  ).toBeUndefined();
}

function validateLocalDatabaseUrl(raw: string): { connectionString: string; port: number } {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error("PostgreSQL connection URL is not valid");
  }
  if (url.protocol !== "postgres:" && url.protocol !== "postgresql:") {
    throw new Error("PostgreSQL connection URL must use postgres:// or postgresql://");
  }
  const host = url.hostname.toLowerCase();
  if (!LOOPBACK_HOSTS.has(host)) {
    throw new Error(`Refusing tools integration tests on non-loopback URL host: ${host || "<empty>"}`);
  }
  const port = Number(url.port || "5432");
  if (!Number.isInteger(port) || port <= 0 || port > 65535) {
    throw new Error("PostgreSQL connection URL must include a valid port");
  }
  return { connectionString: raw, port };
}

async function upsertPolicy(
  dataset: string,
  source: string,
  allowMcp: boolean,
  reviewedAt: string | null,
): Promise<void> {
  const c = requireClient();
  await c.query(
    `INSERT INTO public.bp_source_policy (dataset, source, allow_mcp, reviewed_at, notes)
     VALUES ($1, $2, $3, $4::timestamptz, $5)
     ON CONFLICT (dataset, source) DO UPDATE
     SET allow_mcp = EXCLUDED.allow_mcp,
         reviewed_at = EXCLUDED.reviewed_at,
         notes = EXCLUDED.notes`,
    [dataset, source, allowMcp, reviewedAt, FIXTURE_NOTE],
  );
}

async function disableDatasetPolicy(dataset: string): Promise<void> {
  const c = requireClient();
  await c.query(
    `UPDATE public.bp_source_policy
     SET allow_mcp = false, reviewed_at = NULL
     WHERE dataset = $1`,
    [dataset],
  );
}

async function withSavepoint<T>(fn: () => Promise<T>): Promise<T> {
  const c = requireClient();
  savepointSeq += 1;
  const name = `bp_tools_it_${savepointSeq}`;
  await c.query(`SAVEPOINT ${name}`);
  try {
    return await fn();
  } finally {
    await c.query(`ROLLBACK TO SAVEPOINT ${name}`);
    await c.query(`RELEASE SAVEPOINT ${name}`);
  }
}

type ToolOutcome = { result: unknown } | { missing: string };

async function runAllowedTool(
  toolName: string,
  args: unknown,
  expectedDataSql: RegExp,
  allowedNotFound: readonly string[] = [],
): Promise<ToolOutcome> {
  resetCaptured();
  let outcome: ToolOutcome;
  try {
    const result = await executeMcpTool(toolName, args);
    outcome = { result };
  } catch (error) {
    assertNoRecordedSqlErrors();
    const message = error instanceof Error ? error.message : String(error);
    if (!allowedNotFound.includes(message)) throw error;
    outcome = { missing: message };
  }
  assertNoRecordedSqlErrors();
  assertToolSqlReachedData(toolName, expectedDataSql);
  if ("result" in outcome) {
    const result = outcome.result as { metadata?: { tool?: unknown } } | null;
    expect(result?.metadata?.tool, `${toolName} metadata.tool`).toBe(toolName);
  }
  return outcome;
}

async function expectDenied(
  toolName: string,
  args: unknown,
  expectedMessage: RegExp,
): Promise<void> {
  resetCaptured();
  let thrown: unknown;
  try {
    await executeMcpTool(toolName, args);
  } catch (error) {
    thrown = error;
  }
  assertNoRecordedSqlErrors();
  expect(thrown, `${toolName} must reject under denied policy`).toBeInstanceOf(Error);
  expect((thrown as Error).message).toMatch(expectedMessage);
  expect(
    h.calls.some((call) => POLICY_SQL_RE.test(call.text)),
    `${toolName} must check bp_source_policy before denying`,
  ).toBe(true);
  assertOnlyPolicyQueries();
}

describe.runIf(RUN)("MCP tools real-PostgreSQL schema and policy integration", () => {
  beforeAll(async () => {
    const raw =
      process.env.BP_WEB_DATABASE_URL?.trim() || process.env.DATABASE_URL?.trim();
    if (!raw) {
      throw new Error(
        "BP_WEB_DATABASE_URL or DATABASE_URL is required for tools integration tests",
      );
    }

    const { connectionString, port } = validateLocalDatabaseUrl(raw);
    const c = new Client({
      connectionString,
      application_name: "bp-tools-integration-test",
      connectionTimeoutMillis: 5_000,
    });
    client = c;

    try {
      await c.connect();
      const infoResult = await c.query<{
        name: string;
        version_num: number;
        host: string | null;
        port: number | null;
        has_timescaledb: boolean;
      }>(
        `SELECT current_database()::text AS name,
                current_setting('server_version_num')::integer AS version_num,
                host(inet_server_addr()) AS host,
                inet_server_port()::integer AS port,
                EXISTS (
                  SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'
                ) AS has_timescaledb`,
      );
      const info = infoResult.rows[0];
      if (!info) throw new Error("could not determine PostgreSQL server identity");

      if (!ALLOWED_DATABASES.has(info.name)) {
        throw new Error(
          `Refusing tools integration tests on current_database()=${info.name}; expected bp_next_x or bp_next`,
        );
      }

      const serverHost = (info.host ?? "").toLowerCase();
      if (!LOOPBACK_HOSTS.has(serverHost)) {
        throw new Error(
          `Refusing tools integration tests on non-loopback server host ${serverHost || "<unknown>"}`,
        );
      }

      if (info.port !== port) {
        throw new Error(
          `Refusing tools integration tests: URL port ${port} != server port ${String(info.port)}`,
        );
      }

      if (info.version_num < 180000) {
        throw new Error(
          `Refusing tools integration tests: PostgreSQL 18+ required, found ${info.version_num}`,
        );
      }

      if (!info.has_timescaledb) {
        throw new Error(
          "Refusing tools integration tests: timescaledb extension is not installed",
        );
      }

      await c.query("BEGIN");
      txOpen = true;
      await c.query("SET LOCAL statement_timeout = 7000");
      h.queryFn = async (text: string, values?: unknown[]) => {
        const result = await c.query(text, values ?? []);
        return { rows: result.rows };
      };
      guarded = true;
    } catch (error) {
      h.queryFn = null;
      guarded = false;
      if (txOpen) {
        try {
          await c.query("ROLLBACK");
        } catch {
          // Closing the client also aborts the transaction.
        }
        txOpen = false;
      }
      await c.end().catch(() => undefined);
      if (client === c) client = null;
      throw error;
    }
  }, 30_000);

  afterAll(async () => {
    h.queryFn = null;
    guarded = false;
    const c = client;
    client = null;
    if (!c) return;
    try {
      if (txOpen) {
        try {
          await c.query("ROLLBACK");
        } finally {
          txOpen = false;
        }
      }
    } finally {
      await c.end().catch(() => undefined);
    }
  }, 30_000);

  beforeEach(() => {
    if (!guarded) throw new Error("tools integration database guards are not initialized");
    resetCaptured();
  });

  afterEach(() => {
    assertNoRecordedSqlErrors();
  });

  it("denies exact-source tools by default, when unreviewed, and for unknown policy rows", async () => {
    await withSavepoint(async () => {
      const args = { q: "600519", limit: 10 };
      const expected = /未授权数据源 stock_master\/bp_stock_master/;

      await upsertPolicy("stock_master", "bp_stock_master", false, null);
      await expectDenied("search_a_shares", args, expected);

      await upsertPolicy("stock_master", "bp_stock_master", true, null);
      await expectDenied("search_a_shares", args, expected);

      await upsertPolicy("stock_master", "bp_stock_master", false, FIXTURE_REVIEWED_AT);
      await expectDenied("search_a_shares", args, expected);

      await upsertPolicy("stock_master", "unknown_source", true, FIXTURE_REVIEWED_AT);
      await upsertPolicy("unknown_dataset", "bp_stock_master", true, FIXTURE_REVIEWED_AT);
      await expectDenied("search_a_shares", args, expected);
    });
  }, 15_000);

  it("denies multi-source datasets by default when no reviewed allowed source exists", async () => {
    await withSavepoint(async () => {
      await disableDatasetPolicy("stock_quote");
      await expectDenied(
        "get_a_share_quotes",
        {
          symbol: "600519",
          adjust: "hfq",
          start_date: FIXTURE_START,
          end_date: FIXTURE_END,
          limit: 5,
        },
        /未授权数据集 stock_quote/,
      );
    });
  }, 15_000);

  it("rejects unknown tool names without touching PostgreSQL", async () => {
    resetCaptured();
    await expect(executeMcpTool("unknown_tool", { q: "x" })).rejects.toThrow("未知工具");
    expect(h.calls).toEqual([]);
  });

  it("executes every exposed tool against reviewed policy fixtures with real SQL", async () => {
    await withSavepoint(async () => {
      for (const fixture of ALLOWED_FIXTURES) {
        await upsertPolicy(fixture.dataset, fixture.source, true, FIXTURE_REVIEWED_AT);
      }

      const called = new Set<string>();
      const call = async (
        toolName: string,
        args: unknown,
        expectedDataSql: RegExp,
        allowedNotFound: readonly string[] = [],
      ) => {
        called.add(toolName);
        return runAllowedTool(toolName, args, expectedDataSql, allowedNotFound);
      };

      await call(
        "search_a_shares",
        { q: "600519", limit: 10 },
        /public\.bp_stock_master/i,
      );

      for (const adjust of ["bfq", "hfq"] as const) {
        const outcome = await call(
          "get_a_share_quotes",
          {
            symbol: "600519",
            adjust,
            start_date: FIXTURE_START,
            end_date: FIXTURE_END,
            limit: 10,
          },
          /public\.bp_stock_quote_daily/i,
        );
        expect((outcome as { result?: { adjust?: unknown } }).result?.adjust).toBe(adjust);
      }

      await call(
        "get_a_share_risk",
        { symbol: "600519", window: 60 },
        /public\.bp_stock_master/i,
        ["未找到在市股票"],
      );

      await call(
        "search_indices",
        { q: "沪深300", only_with_valuation: false, limit: 10 },
        /public\.bp_index_(?:master|valuation_latest)/i,
      );

      await call(
        "get_index_valuation",
        {
          index_code: "000300",
          metric: "pe_ttm",
          window: "5y",
          start_date: FIXTURE_START,
          end_date: FIXTURE_END,
          limit: 10,
        },
        /public\.bp_index_(?:alias|master|valuation_latest|percentile|valuation_series)/i,
        ["未找到在市指数"],
      );

      await call(
        "get_market_mvi",
        { days: 30 },
        /public\.bp_mvi_published/i,
      );

      await call(
        "search_mutual_funds",
        { q: "510300", is_etf: true, limit: 10 },
        /public\.bp_fund_master/i,
      );

      await call(
        "get_fund_nav_and_risk",
        {
          fund_code: "510300",
          start_date: FIXTURE_START,
          end_date: FIXTURE_END,
          limit: 10,
        },
        /public\.bp_fund_(?:master|performance|nav_daily)|ads\.fund_tracking_latest/i,
        ["未找到基金"],
      );

      await call(
        "search_etfs",
        { q: "510300", limit: 10 },
        /public\.bp_etf_master/i,
      );

      for (const adjust of ["bfq", "hfq"] as const) {
        const outcome = await call(
          "get_etf_quotes",
          {
            etf_code: "510300",
            adjust,
            start_date: FIXTURE_START,
            end_date: FIXTURE_END,
            limit: 10,
          },
          /public\.bp_etf_(?:master|quote_daily)/i,
          ["未找到在市ETF/LOF"],
        );
        if ("result" in outcome) {
          expect((outcome.result as { adjust?: unknown }).adjust).toBe(adjust);
        }
      }

      await call(
        "get_index_levels",
        {
          index_code: "000300",
          start_date: FIXTURE_START,
          end_date: FIXTURE_END,
          limit: 10,
        },
        /public\.bp_index_(?:alias|master|quote_daily)/i,
        ["未找到在市指数"],
      );

      await call(
        "get_cffex_futures",
        {
          contract: "IF2406",
          start_date: FIXTURE_START,
          end_date: FIXTURE_END,
          limit: 10,
        },
        /public\.bp_cffex_contract_daily/i,
      );

      await call(
        "get_cffex_basis",
        {
          variety: "IF",
          contract_symbol: "IF2406",
          start_date: FIXTURE_START,
          end_date: FIXTURE_END,
          limit: 10,
        },
        /public\.bp_cffex_premium_daily/i,
      );

      await call(
        "get_macro_rates",
        {
          series_code: "us_10y_yield",
          start_date: FIXTURE_START,
          end_date: FIXTURE_END,
          as_of: FIXTURE_MACRO_AS_OF,
          limit: 10,
        },
        /public\.bp_macro_as_of/i,
      );

      expect(called).toEqual(new Set(MCP_TOOL_DEFINITIONS.map((tool) => tool.name)));
    });
  }, 30_000);
});
