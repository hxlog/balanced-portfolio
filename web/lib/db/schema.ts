import {
  bigint,
  boolean,
  char,
  date,
  doublePrecision,
  integer,
  jsonb,
  numeric,
  pgTable,
  pgView,
  primaryKey,
  smallint,
  text,
  timestamp,
  uuid,
} from "drizzle-orm/pg-core";

// ============================================================================
// 1. Users, Admin Settings & Auth
// ============================================================================

export const bpAdminUser = pgTable("bp_admin_user", {
  id: bigint("id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  email: text("email").notNull().unique(),
  passwordHash: text("password_hash").notNull(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpUser = pgTable("bp_user", {
  userId: bigint("user_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  email: text("email").notNull().unique(),
  passwordHash: text("password_hash").notNull(),
  role: text("role").notNull().default("user"),
  status: text("status").notNull().default("active"),
  portfolioLimit: integer("portfolio_limit").default(3),
  totpEnabled: boolean("totp_enabled").notNull().default(false),
  totpSecret: text("totp_secret"),
  canManageAssets: boolean("can_manage_assets").notNull().default(false),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpAdminSettings = pgTable("bp_admin_settings", {
  key: text("key").primaryKey(),
  value: jsonb("value").$type<Record<string, unknown>>().notNull(),
  description: text("description"),
  updatedBy: bigint("updated_by", { mode: "number" }).references(() => bpUser.userId, {
    onDelete: "set null",
  }),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpAuditLog = pgTable("bp_audit_log", {
  auditId: bigint("audit_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  actorUserId: bigint("actor_user_id", { mode: "number" }).references(() => bpUser.userId),
  action: text("action").notNull(),
  entityType: text("entity_type").notNull(),
  entityId: text("entity_id"),
  detail: jsonb("detail").$type<Record<string, unknown>>().notNull().default({}),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

// ============================================================================
// 2. GitHub OAuth, API Tokens & MCP Quota / Audit (ddl/56, ddl/86)
// ============================================================================

export const bpGithubUser = pgTable("bp_github_user", {
  githubId: bigint("github_id", { mode: "number" }).primaryKey(),
  login: text("login").notNull(),
  avatarUrl: text("avatar_url"),
  htmlUrl: text("html_url"),
  githubCreatedAt: timestamp("github_created_at", { withTimezone: true }).notNull(),
  publicRepos: integer("public_repos").notNull().default(0),
  recentPublicEvents: integer("recent_public_events").notNull().default(0),
  isEligible: boolean("is_eligible").notNull().default(false),
  eligibilityReason: text("eligibility_reason"),
  userId: bigint("user_id", { mode: "number" }).references(() => bpUser.userId, {
    onDelete: "set null",
  }),
  lastCheckedAt: timestamp("last_checked_at", { withTimezone: true }).notNull().defaultNow(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpApiToken = pgTable("bp_api_token", {
  tokenId: uuid("token_id").defaultRandom().primaryKey(),
  name: text("name").notNull(),
  prefix: char("prefix", { length: 8 }).notNull().unique(),
  tokenHash: char("token_hash", { length: 64 }).notNull().unique(),
  scopes: text("scopes").array().notNull().default(["quotes"]),
  userId: bigint("user_id", { mode: "number" }).references(() => bpUser.userId, {
    onDelete: "set null",
  }),
  githubId: bigint("github_id", { mode: "number" }).references(() => bpGithubUser.githubId, {
    onDelete: "cascade",
  }),
  dailyQuota: integer("daily_quota").notNull().default(100),
  expiresAt: timestamp("expires_at", { withTimezone: true }),
  revokedAt: timestamp("revoked_at", { withTimezone: true }),
  lastUsedAt: timestamp("last_used_at", { withTimezone: true }),
  createdBy: bigint("created_by", { mode: "number" }).references(() => bpUser.userId),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpApiRequestLog = pgTable("bp_api_request_log", {
  logId: bigint("log_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  tokenId: uuid("token_id").references(() => bpApiToken.tokenId, { onDelete: "set null" }),
  path: text("path").notNull(),
  status: smallint("status"),
  latencyMs: integer("latency_ms"),
  rows: integer("rows"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpMcpQuotaDaily = pgTable(
  "bp_mcp_quota_daily",
  {
    subjectKey: text("subject_key").notNull(),
    usageDate: date("usage_date").notNull(),
    usedCount: integer("used_count").notNull().default(0),
    lastCallAt: timestamp("last_call_at", { withTimezone: true }),
  },
  (table) => [primaryKey({ columns: [table.subjectKey, table.usageDate] })],
);

export const bpMcpCallLog = pgTable("bp_mcp_call_log", {
  id: bigint("id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  githubId: bigint("github_id", { mode: "number" }),
  tokenId: uuid("token_id").references(() => bpApiToken.tokenId, { onDelete: "set null" }),
  toolName: text("tool_name").notNull(),
  argsSummary: jsonb("args_summary").$type<Record<string, unknown>>().notNull().default({}),
  status: integer("status").notNull(),
  latencyMs: integer("latency_ms").notNull().default(0),
  errorCode: text("error_code"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

// ============================================================================
// 3. Market Data Sources, Asset Config, Quotes & Trading Calendar
// ============================================================================

export const bpDataSource = pgTable("bp_data_source", {
  code: text("code").primaryKey(),
  description: text("description").notNull(),
  akshareFunc: text("akshare_func").notNull(),
  assetClass: text("asset_class").notNull(),
  hasVolume: boolean("has_volume").notNull().default(true),
  supportsDateRange: boolean("supports_date_range").notNull().default(false),
  symbolHint: text("symbol_hint"),
  isEnabled: boolean("is_enabled").notNull().default(true),
  vendor: text("vendor"),
  logicalSource: text("logical_source"),
  isBackup: boolean("is_backup").notNull().default(false),
  isAddable: boolean("is_addable").notNull().default(true),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpIndexMaster = pgTable("bp_index_master", {
  indexCode: text("index_code").primaryKey(),
  market: text("market").notNull(),
  windCode: text("wind_code"),
  name: text("name").notNull(),
  shortName: text("short_name"),
  indexType: text("index_type"),
  publisher: text("publisher"),
  baseDate: date("base_date"),
  basePoint: numeric("base_point", { precision: 20, scale: 6 }),
  incomeMethod: text("income_method"),
  weightMethod: text("weight_method"),
  intro: text("intro"),
  industry: text("industry"),
  isActive: boolean("is_active").notNull().default(true),
  isTracked: boolean("is_tracked").notNull().default(true),
  status: text("status").notNull().default("active"),
  firstSeenAt: timestamp("first_seen_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpIndexAlias = pgTable("bp_index_alias", {
  aliasCode: text("alias_code").primaryKey(),
  canonicalCode: text("canonical_code")
    .notNull()
    .references(() => bpIndexMaster.indexCode, { onDelete: "cascade" }),
  exchange: text("exchange"),
  note: text("note"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpIndexConfig = pgTable("bp_index_config", {
  configId: bigint("config_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  symbol: text("symbol").notNull(),
  source: text("source")
    .notNull()
    .references(() => bpDataSource.code),
  category: text("category"),
  name: text("name"),
  startDate: date("start_date"),
  extraParams: jsonb("extra_params").$type<Record<string, unknown>>().notNull().default({}),
  isDeleted: smallint("is_deleted").notNull().default(0),
  isSelectable: boolean("is_selectable").notNull().default(true),
  lastSyncAt: timestamp("last_sync_at", { withTimezone: true }),
  lastError: text("last_error"),
  rowHash: char("row_hash", { length: 32 }),
  currency: text("currency").notNull().default("CNY"),
  adjust: text("adjust").notNull().default("bfq"),
  adjustModes: text("adjust_modes").array().notNull().default(["bfq"]),
  indexCode: text("index_code").references(() => bpIndexMaster.indexCode, {
    onDelete: "set null",
  }),
  managedBy: text("managed_by"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpIndexQuoteDaily = pgTable(
  "bp_index_quote_daily",
  {
    tradeDate: date("trade_date").notNull(),
    symbol: text("symbol").notNull(),
    source: text("source")
      .notNull()
      .references(() => bpDataSource.code),
    adjust: text("adjust").notNull().default("bfq"),
    category: text("category"),
    name: text("name"),
    open: numeric("open", { precision: 20, scale: 6 }),
    high: numeric("high", { precision: 20, scale: 6 }),
    low: numeric("low", { precision: 20, scale: 6 }),
    close: numeric("close", { precision: 20, scale: 6 }).notNull(),
    volume: bigint("volume", { mode: "number" }),
    amount: numeric("amount", { precision: 24, scale: 4 }),
    turnoverRate: numeric("turnover_rate", { precision: 12, scale: 6 }),
    pctChange: numeric("pct_change", { precision: 12, scale: 6 }),
    rowHash: char("row_hash", { length: 32 }),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({ columns: [table.symbol, table.source, table.adjust, table.tradeDate] }),
  ],
);

export const bpQuoteClean = pgTable(
  "bp_quote_clean",
  {
    tradeDate: date("trade_date").notNull(),
    symbol: text("symbol").notNull(),
    source: text("source")
      .notNull()
      .references(() => bpDataSource.code),
    adjust: text("adjust").notNull().default("bfq"),
    close: numeric("close", { precision: 20, scale: 6 }).notNull(),
    open: numeric("open", { precision: 20, scale: 6 }),
    high: numeric("high", { precision: 20, scale: 6 }),
    low: numeric("low", { precision: 20, scale: 6 }),
    volume: bigint("volume", { mode: "number" }),
    ret: doublePrecision("ret"),
    fxRate: numeric("fx_rate", { precision: 18, scale: 8 }),
    fillFlag: text("fill_flag").notNull().default("real"),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({ columns: [table.symbol, table.source, table.adjust, table.tradeDate] }),
  ],
);

export const bpAssetDataStatus = pgTable(
  "bp_asset_data_status",
  {
    symbol: text("symbol").notNull(),
    source: text("source")
      .notNull()
      .references(() => bpDataSource.code),
    lastRawDate: date("last_raw_date"),
    lastCleanDate: date("last_clean_date"),
    firstCleanDate: date("first_clean_date"),
    rawRows: bigint("raw_rows", { mode: "number" }).notNull().default(0),
    cleanRows: bigint("clean_rows", { mode: "number" }).notNull().default(0),
    lastSuccessAt: timestamp("last_success_at", { withTimezone: true }),
    lastError: text("last_error"),
    lastProbeMs: integer("last_probe_ms"),
    lastProbeKind: text("last_probe_kind"),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.symbol, table.source] })],
);

export const bpAssetCoverage = pgTable(
  "bp_asset_coverage",
  {
    kind: text("kind").notNull(),
    code: text("code").notNull(),
    adjust: text("adjust").notNull(),
    lastDate: date("last_date"),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.kind, table.code, table.adjust] })],
);

export const bpTradingCalendar = pgTable(
  "bp_trading_calendar",
  {
    market: text("market").notNull().default("CN"),
    calDate: date("cal_date").notNull(),
    isTrading: boolean("is_trading").notNull(),
    confidence: text("confidence").notNull().default("official"),
    note: text("note"),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.market, table.calDate] })],
);

export const bpMacroSeries = pgTable(
  "bp_macro_series",
  {
    seriesCode: text("series_code").notNull(),
    tradeDate: date("trade_date").notNull(),
    value: numeric("value", { precision: 16, scale: 8 }).notNull(),
    unit: text("unit"),
    source: text("source").notNull(),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.seriesCode, table.tradeDate] })],
);

// ============================================================================
// 4. Stocks, ETFs & Mutual Funds
// ============================================================================

export const bpStockMaster = pgTable("bp_stock_master", {
  stockCode: text("stock_code").primaryKey(),
  market: text("market").notNull(),
  board: text("board"),
  name: text("name").notNull(),
  industryL1: text("industry_l1"),
  industryL2: text("industry_l2"),
  isSt: boolean("is_st").notNull().default(false),
  isDelisted: boolean("is_delisted").notNull().default(false),
  listedAt: date("listed_at"),
  delistedAt: date("delisted_at"),
  adjustModes: text("adjust_modes").array().notNull().default(["bfq", "hfq"]),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpStockQuoteDaily = pgTable(
  "bp_stock_quote_daily",
  {
    symbol: text("symbol").notNull(),
    tradeDate: date("trade_date").notNull(),
    source: text("source").notNull(),
    adjust: text("adjust").notNull(),
    open: numeric("open", { precision: 20, scale: 4 }),
    high: numeric("high", { precision: 20, scale: 4 }),
    low: numeric("low", { precision: 20, scale: 4 }),
    close: numeric("close", { precision: 20, scale: 4 }),
    volume: bigint("volume", { mode: "number" }),
    amount: numeric("amount", { precision: 24, scale: 2 }),
    pctChange: numeric("pct_change", { precision: 10, scale: 4 }),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({ columns: [table.symbol, table.tradeDate, table.source, table.adjust] }),
  ],
);

export const bpEtfMaster = pgTable("bp_etf_master", {
  etfCode: text("etf_code").primaryKey(),
  name: text("name"),
  market: text("market"),
  category: text("category"),
  source: text("source").notNull().default("sina_fund_list"),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpEtfQuoteDaily = pgTable(
  "bp_etf_quote_daily",
  {
    etfCode: text("etf_code").notNull(),
    tradeDate: date("trade_date").notNull(),
    source: text("source").notNull(),
    adjust: text("adjust").notNull().default("bfq"),
    open: numeric("open", { precision: 20, scale: 6 }),
    high: numeric("high", { precision: 20, scale: 6 }),
    low: numeric("low", { precision: 20, scale: 6 }),
    close: numeric("close", { precision: 20, scale: 6 }).notNull(),
    volume: bigint("volume", { mode: "number" }),
    amount: numeric("amount", { precision: 24, scale: 4 }),
    pctChange: numeric("pct_change", { precision: 14, scale: 6 }),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({ columns: [table.etfCode, table.tradeDate, table.source, table.adjust] }),
  ],
);

export const bpFundMaster = pgTable("bp_fund_master", {
  fundCode: text("fund_code").primaryKey(),
  name: text("name").notNull(),
  companyName: text("company_name"),
  riskGrade: text("risk_grade"),
  isEtf: boolean("is_etf").notNull().default(true),
  manager: text("manager"),
  fundType: text("fund_type"),
  managementFee: numeric("management_fee", { precision: 6, scale: 3 }),
  custodyFee: numeric("custody_fee", { precision: 6, scale: 3 }),
  establishedDate: date("established_date"),
  fundScale: numeric("fund_scale", { precision: 20, scale: 2 }),
  benchmark: text("benchmark"),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpFundNavDaily = pgTable(
  "bp_fund_nav_daily",
  {
    fundCode: text("fund_code").notNull(),
    tradeDate: date("trade_date").notNull(),
    nav: numeric("nav", { precision: 16, scale: 6 }),
    accNav: numeric("acc_nav", { precision: 16, scale: 6 }),
    source: text("source").notNull().default("em_pingzhongdata"),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.fundCode, table.tradeDate] })],
);

export const bpFundPerformance = pgTable(
  "bp_fund_performance",
  {
    fundCode: text("fund_code")
      .notNull()
      .references(() => bpFundMaster.fundCode, { onDelete: "cascade" }),
    asOf: date("as_of").notNull(),
    aum: numeric("aum", { precision: 20, scale: 2 }),
    ret1m: numeric("ret_1m", { precision: 10, scale: 2 }),
    ret3m: numeric("ret_3m", { precision: 10, scale: 2 }),
    ret6m: numeric("ret_6m", { precision: 10, scale: 2 }),
    ret12m: numeric("ret_12m", { precision: 10, scale: 2 }),
    ret2y: numeric("ret_2y", { precision: 10, scale: 2 }),
    ret3y: numeric("ret_3y", { precision: 10, scale: 2 }),
    ret5y: numeric("ret_5y", { precision: 10, scale: 2 }),
    ytd: numeric("ytd", { precision: 10, scale: 2 }),
    manager: text("manager"),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.fundCode, table.asOf] })],
);

export const bpFundRisk = pgTable("bp_fund_risk", {
  fundCode: text("fund_code").primaryKey(),
  asOf: date("as_of"),
  benchmarkCode: text("benchmark_code"),
  ret1y: numeric("ret_1y", { precision: 10, scale: 4 }),
  ret3yAnn: numeric("ret_3y_ann", { precision: 10, scale: 4 }),
  ret5yAnn: numeric("ret_5y_ann", { precision: 10, scale: 4 }),
  ytd: numeric("ytd", { precision: 10, scale: 4 }),
  annVol1y: numeric("ann_vol_1y", { precision: 10, scale: 4 }),
  maxDd1y: numeric("max_dd_1y", { precision: 10, scale: 4 }),
  trackingError1y: numeric("tracking_error_1y", { precision: 10, scale: 4 }),
  infoRatio1y: numeric("info_ratio_1y", { precision: 10, scale: 4 }),
  nObs: integer("n_obs"),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

// ============================================================================
// 5. Index Valuation, Percentiles, Constituents & Daily MVI
// ============================================================================

export const bpIndexValuationDaily = pgTable(
  "bp_index_valuation_daily",
  {
    indexCode: text("index_code")
      .notNull()
      .references(() => bpIndexMaster.indexCode, { onDelete: "cascade" }),
    tradeDate: date("trade_date").notNull(),
    calcSrc: text("calc_src")
      .notNull()
      .references(() => bpDataSource.code),
    peTtm: numeric("pe_ttm", { precision: 14, scale: 4 }),
    peStatic: numeric("pe_static", { precision: 14, scale: 4 }),
    pb: numeric("pb", { precision: 14, scale: 4 }),
    dividendYieldTtm: numeric("dividend_yield_ttm", { precision: 10, scale: 6 }),
    dividendYieldLyr: numeric("dividend_yield_lyr", { precision: 10, scale: 6 }),
    roeTtm: numeric("roe_ttm", { precision: 10, scale: 4 }),
    roaTtm: numeric("roa_ttm", { precision: 10, scale: 4 }),
    bond10y: numeric("bond10y", { precision: 10, scale: 6 }),
    erp: numeric("erp", { precision: 10, scale: 6 }),
    peBasis: text("pe_basis"),
    pbBasis: text("pb_basis"),
    divBasis: text("div_basis"),
    levelPe: text("level_pe"),
    levelPb: text("level_pb"),
    levelDividend: text("level_dividend"),
    isPrimary: boolean("is_primary").notNull().default(false),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
    raw: jsonb("raw").$type<Record<string, unknown>>(),
  },
  (table) => [primaryKey({ columns: [table.indexCode, table.tradeDate, table.calcSrc] })],
);

export const bpIndexValuationLatest = pgTable("bp_index_valuation_latest", {
  indexCode: text("index_code")
    .primaryKey()
    .references(() => bpIndexMaster.indexCode, { onDelete: "cascade" }),
  tradeDate: date("trade_date").notNull(),
  calcSrc: text("calc_src").notNull(),
  isPrimary: boolean("is_primary").notNull().default(false),
  peTtm: numeric("pe_ttm", { precision: 14, scale: 4 }),
  pb: numeric("pb", { precision: 14, scale: 4 }),
  dividendYieldTtm: numeric("dividend_yield_ttm", { precision: 10, scale: 6 }),
  erp: numeric("erp", { precision: 10, scale: 6 }),
  roeTtm: numeric("roe_ttm", { precision: 10, scale: 4 }),
  pePercentile: numeric("pe_percentile", { precision: 8, scale: 4 }),
  pbPercentile: numeric("pb_percentile", { precision: 8, scale: 4 }),
  dividendPercentile: numeric("dividend_percentile", { precision: 8, scale: 4 }),
  erpPercentile: numeric("erp_percentile", { precision: 8, scale: 4 }),
  percentiles: jsonb("percentiles").$type<Record<string, unknown>>(),
  peSpark: jsonb("pe_spark").$type<Array<Record<string, unknown>>>(),
  closePrice: numeric("close_price", { precision: 20, scale: 6 }),
  changePct: numeric("change_pct", { precision: 14, scale: 6 }),
  change52wPct: numeric("change_52w_pct", { precision: 14, scale: 6 }),
  position52wPct: numeric("position_52w_pct", { precision: 10, scale: 4 }),
  priceTradeDate: date("price_trade_date"),
  coverageStart: date("coverage_start"),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpIndexValuationSeries = pgTable(
  "bp_index_valuation_series",
  {
    indexCode: text("index_code")
      .notNull()
      .references(() => bpIndexMaster.indexCode, { onDelete: "cascade" }),
    tradeDate: date("trade_date").notNull(),
    metric: text("metric").notNull(),
    calcSrc: text("calc_src")
      .notNull()
      .references(() => bpDataSource.code),
    value: numeric("value", { precision: 16, scale: 6 }).notNull(),
    isWeekly: boolean("is_weekly").notNull().default(false),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({
      columns: [table.indexCode, table.tradeDate, table.metric, table.calcSrc],
    }),
  ],
);

export const bpIndexPercentile = pgTable(
  "bp_index_percentile",
  {
    indexCode: text("index_code")
      .notNull()
      .references(() => bpIndexMaster.indexCode, { onDelete: "cascade" }),
    asOfDate: date("as_of_date").notNull(),
    metric: text("metric").notNull(),
    windowKey: text("window_key").notNull(),
    calcSrc: text("calc_src").notNull(),
    pct: numeric("pct", { precision: 8, scale: 4 }),
    mean: numeric("mean", { precision: 16, scale: 6 }),
    sd: numeric("sd", { precision: 16, scale: 6 }),
    p20: numeric("p20", { precision: 16, scale: 6 }),
    p50: numeric("p50", { precision: 16, scale: 6 }),
    p80: numeric("p80", { precision: 16, scale: 6 }),
    minValue: numeric("min_value", { precision: 16, scale: 6 }),
    maxValue: numeric("max_value", { precision: 16, scale: 6 }),
    sampleSize: integer("sample_size").notNull(),
    computedAt: timestamp("computed_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({
      columns: [table.indexCode, table.asOfDate, table.metric, table.windowKey, table.calcSrc],
    }),
  ],
);

export const bpIndexQuoteExtremes = pgTable("bp_index_quote_extremes", {
  symbol: text("symbol").primaryKey(),
  highAll: numeric("high_all"),
  close52wAgo: numeric("close_52w_ago"),
  firstDate: date("first_date"),
  lastDate: date("last_date"),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpIndexQuoteHealth = pgTable("bp_index_quote_health", {
  symbol: text("symbol")
    .primaryKey()
    .references(() => bpIndexMaster.indexCode, { onDelete: "cascade" }),
  lastTradeDate: date("last_trade_date"),
  expectedTradeDate: date("expected_trade_date"),
  lagTradingDays: integer("lag_trading_days"),
  hasQuote: boolean("has_quote").notNull().default(false),
  status: text("status").notNull().default("ok"),
  checkedAt: timestamp("checked_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpIndexConstituent = pgTable(
  "bp_index_constituent",
  {
    indexCode: text("index_code").notNull(),
    effectiveDate: date("effective_date").notNull(),
    stockCode: text("stock_code").notNull(),
    weight: numeric("weight", { precision: 10, scale: 6 }),
    rank: integer("rank"),
    source: text("source").notNull(),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({
      columns: [table.indexCode, table.effectiveDate, table.stockCode, table.source],
    }),
  ],
);

export const bpIndexTrackerFund = pgTable(
  "bp_index_tracker_fund",
  {
    indexCode: text("index_code").notNull(),
    fundCode: text("fund_code").notNull(),
    tradeDate: date("trade_date").notNull(),
    aum: numeric("aum", { precision: 20, scale: 2 }),
    source: text("source").notNull(),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({ columns: [table.indexCode, table.fundCode, table.tradeDate, table.source] }),
  ],
);

export const bpIndexFundScale = pgTable("bp_index_fund_scale", {
  indexCode: text("index_code").primaryKey(),
  fundCount: integer("fund_count").notNull().default(0),
  aumSum: numeric("aum_sum", { precision: 20, scale: 2 }),
  asOf: date("as_of"),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

// Board-level market PE/PB daily (ddl/54 — preserved untouched)
export const bpMarketValuationDaily = pgTable(
  "bp_market_valuation_daily",
  {
    board: text("board").notNull(),
    tradeDate: date("trade_date").notNull(),
    peMedian: numeric("pe_median", { precision: 14, scale: 4 }),
    peEqual: numeric("pe_equal", { precision: 14, scale: 4 }),
    pbMedian: numeric("pb_median", { precision: 14, scale: 4 }),
    pbEqual: numeric("pb_equal", { precision: 14, scale: 4 }),
    pctPe: numeric("pct_pe", { precision: 8, scale: 4 }),
    pctPb: numeric("pct_pb", { precision: 8, scale: 4 }),
    sampleSize: integer("sample_size").notNull().default(0),
    calcSrc: text("calc_src").notNull(),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.board, table.tradeDate] })],
);

// Legacy weekly MVI (ddl/67 — preserved for transition compatibility)
export const bpMarketValuationIndex = pgTable("bp_market_valuation_index", {
  asOf: date("as_of").primaryKey(),
  mvi: numeric("mvi", { precision: 6, scale: 2 }).notNull(),
  cheapScore: numeric("cheap_score", { precision: 6, scale: 2 }),
  riskScore: numeric("risk_score", { precision: 6, scale: 2 }),
  zone: text("zone").notNull(),
  factors: jsonb("factors").$type<Record<string, unknown>>(),
  weights: jsonb("weights").$type<Record<string, unknown>>(),
  contributions: jsonb("contributions").$type<Record<string, unknown>>(),
  riskFactors: jsonb("risk_factors").$type<Record<string, unknown>>(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

// New daily MVI with causal valuation/risk sub-scores & 1Y Rank IC/ICIR (ddl/84)
export const bpMviDaily = pgTable("bp_mvi_daily", {
  tradeDate: date("trade_date").primaryKey(),
  mvi: numeric("mvi", { precision: 6, scale: 2 }).notNull(),
  valuationScore: numeric("valuation_score", { precision: 6, scale: 2 }),
  riskScore: numeric("risk_score", { precision: 6, scale: 2 }),
  regime: text("regime").notNull(),
  factors: jsonb("factors").$type<Record<string, unknown>>(),
  weights: jsonb("weights").$type<Record<string, unknown>>(),
  icVal1y: numeric("ic_val_1y", { precision: 8, scale: 4 }),
  icRisk1y: numeric("ic_risk_1y", { precision: 8, scale: 4 }),
  icMvi1y: numeric("ic_mvi_1y", { precision: 8, scale: 4 }),
  icir1y: numeric("icir_1y", { precision: 8, scale: 4 }),
  lookbackDays: integer("lookback_days"),
  methodVersion: text("method_version").notNull().default("v2_daily"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpUserFavoriteIndex = pgTable(
  "bp_user_favorite_index",
  {
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => bpUser.userId, { onDelete: "cascade" }),
    indexCode: text("index_code")
      .notNull()
      .references(() => bpIndexMaster.indexCode, { onDelete: "cascade" }),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.userId, table.indexCode] })],
);

// ============================================================================
// 6. Portfolios, Baskets, Backtest Results & Async Tasks
// ============================================================================

export const bpPortfolio = pgTable("bp_portfolio", {
  portfolioId: bigint("portfolio_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  name: text("name").notNull(),
  method: text("method").notNull().default("quadrant_inner_sharpe_outer_rp"),
  ratio: text("ratio").notNull().default("sharpe"),
  lookbackDays: integer("lookback_days").notNull().default(156),
  startDate: date("start_date").notNull(),
  effectiveStartDate: date("effective_start_date"),
  benchmarkSymbol: text("benchmark_symbol").notNull().default("000300"),
  benchmarkSource: text("benchmark_source").notNull().default("cn_index_em"),
  benchmarkKey: text("benchmark_key").notNull().default("000300"),
  maxWeight: numeric("max_weight", { precision: 6, scale: 4 }),
  rebalanceBand: numeric("rebalance_band", { precision: 6, scale: 4 }).notNull().default("0.05"),
  description: text("description").notNull().default("组合描述"),
  isDemo: boolean("is_demo").notNull().default(false),
  status: text("status").notNull().default("pending"),
  error: text("error"),
  lastRunParams: jsonb("last_run_params").$type<Record<string, unknown>>().notNull().default({}),
  ownerUserId: bigint("owner_user_id", { mode: "number" }).references(() => bpUser.userId),
  createdBy: bigint("created_by", { mode: "number" }).references(() => bpUser.userId),
  updatedBy: bigint("updated_by", { mode: "number" }).references(() => bpUser.userId),
  riskFreeRate: numeric("risk_free_rate", { precision: 10, scale: 6 }).notNull().default("0.015000"),
  feeRate: numeric("fee_rate", { precision: 10, scale: 6 }).notNull().default("0"),
  slippageRate: numeric("slippage_rate", { precision: 10, scale: 6 }).notNull().default("0"),
  stampDutyRate: numeric("stamp_duty_rate", { precision: 10, scale: 6 }).notNull().default("0"),
  resultVersion: integer("result_version").notNull().default(1),
  resultUpdatedAt: timestamp("result_updated_at", { withTimezone: true }),
  dataAsOfDate: date("data_as_of_date"),
  displayOrder: integer("display_order"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpPortfolioAsset = pgTable(
  "bp_portfolio_asset",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    symbol: text("symbol").notNull(),
    source: text("source")
      .notNull()
      .references(() => bpDataSource.code),
    quadrant: text("quadrant").notNull(),
    displayName: text("display_name"),
    sortOrder: integer("sort_order").notNull().default(0),
    adjust: text("adjust").notNull().default("hfq"),
  },
  (table) => [
    primaryKey({ columns: [table.portfolioId, table.symbol, table.source, table.quadrant] }),
  ],
);

export const bpBacktestNav = pgTable(
  "bp_backtest_nav",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    method: text("method").notNull(),
    tradeDate: date("trade_date").notNull(),
    nav: doublePrecision("nav").notNull(),
    benchmarkNav: doublePrecision("benchmark_nav"),
    ret: doublePrecision("ret"),
    benchRet: doublePrecision("bench_ret"),
  },
  (table) => [primaryKey({ columns: [table.portfolioId, table.method, table.tradeDate] })],
);

export const bpBacktestRebalance = pgTable(
  "bp_backtest_rebalance",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    method: text("method").notNull(),
    tradeDate: date("trade_date").notNull(),
    reason: text("reason"),
    targetWeights: jsonb("target_weights").$type<Record<string, number>>().notNull(),
    prevWeights: jsonb("prev_weights").$type<Record<string, number>>(),
    delta: jsonb("delta").$type<Record<string, number>>(),
    quadrantWeights: jsonb("quadrant_weights").$type<Record<string, number>>(),
    maxDeviation: doublePrecision("max_deviation"),
  },
  (table) => [primaryKey({ columns: [table.portfolioId, table.method, table.tradeDate] })],
);

export const bpBacktestMetric = pgTable(
  "bp_backtest_metric",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    method: text("method").notNull(),
    scope: text("scope").notNull(),
    metrics: jsonb("metrics").$type<Record<string, unknown>>().notNull(),
  },
  (table) => [primaryKey({ columns: [table.portfolioId, table.method, table.scope] })],
);

export const bpBacktestCov = pgTable(
  "bp_backtest_cov",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    method: text("method").notNull(),
    asOfDate: date("as_of_date").notNull(),
    labels: jsonb("labels").$type<string[]>().notNull(),
    corrMatrix: jsonb("corr_matrix").$type<number[][]>().notNull(),
    covMatrix: jsonb("cov_matrix").$type<number[][]>(),
    optimalWeights: jsonb("optimal_weights").$type<Record<string, number>>(),
    optimalQuadrantWeights: jsonb("optimal_quadrant_weights").$type<Record<string, number>>(),
  },
  (table) => [primaryKey({ columns: [table.portfolioId, table.method] })],
);

export const bpBacktestBenchmark = pgTable(
  "bp_backtest_benchmark",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    benchmarkKey: text("benchmark_key").notNull(),
    tradeDate: date("trade_date").notNull(),
    nav: doublePrecision("nav").notNull(),
    ret: doublePrecision("ret"),
  },
  (table) => [
    primaryKey({ columns: [table.portfolioId, table.benchmarkKey, table.tradeDate] }),
  ],
);

export const bpBacktestAttribution = pgTable(
  "bp_backtest_attribution",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    method: text("method").notNull(),
    benchmarkKey: text("benchmark_key").notNull().default("bond6040"),
    payload: jsonb("payload").$type<Record<string, unknown>>().notNull(),
  },
  (table) => [primaryKey({ columns: [table.portfolioId, table.method, table.benchmarkKey] })],
);

export const bpBacktestCoverage = pgTable(
  "bp_backtest_coverage",
  {
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    symbol: text("symbol").notNull(),
    source: text("source").notNull(),
    firstDate: date("first_date"),
    lastDate: date("last_date"),
    firstCoveredDate: date("first_covered_date"),
    coveredAtStart: boolean("covered_at_start").notNull(),
  },
  (table) => [primaryKey({ columns: [table.portfolioId, table.symbol, table.source] })],
);

export const bpPortfolioUpdateState = pgTable("bp_portfolio_update_state", {
  portfolioId: bigint("portfolio_id", { mode: "number" })
    .primaryKey()
    .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
  lastResultTradeDate: date("last_result_trade_date"),
  lastDataTradeDate: date("last_data_trade_date"),
  lastTaskId: uuid("last_task_id"),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpUserPortfolioOrder = pgTable(
  "bp_user_portfolio_order",
  {
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => bpUser.userId, { onDelete: "cascade" }),
    portfolioId: bigint("portfolio_id", { mode: "number" })
      .notNull()
      .references(() => bpPortfolio.portfolioId, { onDelete: "cascade" }),
    displayOrder: integer("display_order").notNull().default(0),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.userId, table.portfolioId] })],
);

export const bpBasket = pgTable("bp_basket", {
  basketId: bigint("basket_id", { mode: "number" }).generatedByDefaultAsIdentity().primaryKey(),
  ownerUserId: integer("owner_user_id").references(() => bpUser.userId, {
    onDelete: "cascade",
  }),
  name: text("name").notNull(),
  description: text("description"),
  method: text("method").notNull().default("risk_parity"),
  assets: jsonb("assets").$type<Array<Record<string, unknown>>>().notNull(),
  params: jsonb("params").$type<Record<string, unknown>>().notNull().default({}),
  latestResult: jsonb("latest_result").$type<Record<string, unknown>>(),
  isDemo: boolean("is_demo").notNull().default(false),
  displayOrder: integer("display_order"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpTask = pgTable("bp_task", {
  taskId: uuid("task_id").primaryKey(),
  celeryId: text("celery_id"),
  taskType: text("task_type").notNull(),
  status: text("status").notNull().default("queued"),
  portfolioId: bigint("portfolio_id", { mode: "number" }).references(() => bpPortfolio.portfolioId, {
    onDelete: "cascade",
  }),
  ownerUserId: bigint("owner_user_id", { mode: "number" }).references(() => bpUser.userId),
  progressCurrent: integer("progress_current").notNull().default(0),
  progressTotal: integer("progress_total").notNull().default(1),
  progressMessage: text("progress_message"),
  result: jsonb("result").$type<Record<string, unknown>>().notNull().default({}),
  error: text("error"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  startedAt: timestamp("started_at", { withTimezone: true }),
  finishedAt: timestamp("finished_at", { withTimezone: true }),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpDataRefreshRun = pgTable("bp_data_refresh_run", {
  runId: bigint("run_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  taskId: uuid("task_id").references(() => bpTask.taskId),
  targetTradeDate: date("target_trade_date"),
  status: text("status").notNull().default("running"),
  error: text("error"),
  startedAt: timestamp("started_at", { withTimezone: true }).notNull().defaultNow(),
  finishedAt: timestamp("finished_at", { withTimezone: true }),
});

// ============================================================================
// 7. CFFEX Index Futures
// ============================================================================

export const bpCffexContractDaily = pgTable(
  "bp_cffex_contract_daily",
  {
    tradeDate: date("trade_date").notNull(),
    symbol: text("symbol").notNull(),
    variety: text("variety").notNull(),
    open: numeric("open", { precision: 20, scale: 4 }),
    high: numeric("high", { precision: 20, scale: 4 }),
    low: numeric("low", { precision: 20, scale: 4 }),
    close: numeric("close", { precision: 20, scale: 4 }).notNull(),
    settle: numeric("settle", { precision: 20, scale: 4 }),
    volume: bigint("volume", { mode: "number" }),
    openInterest: bigint("open_interest", { mode: "number" }),
    preSettle: numeric("pre_settle", { precision: 20, scale: 4 }),
    turnover: numeric("turnover", { precision: 20, scale: 4 }),
    rowHash: char("row_hash", { length: 32 }),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.symbol, table.tradeDate] })],
);

export const bpCffexPremiumDaily = pgTable(
  "bp_cffex_premium_daily",
  {
    tradeDate: date("trade_date").notNull(),
    variety: text("variety").notNull(),
    contractSymbol: text("contract_symbol").notNull(),
    contractType: text("contract_type").notNull(),
    daysToExpiry: integer("days_to_expiry").notNull(),
    spotPrice: numeric("spot_price", { precision: 20, scale: 4 }).notNull(),
    futuresPrice: numeric("futures_price", { precision: 20, scale: 4 }).notNull(),
    basis: numeric("basis", { precision: 20, scale: 4 }).notNull(),
    premiumRate: numeric("premium_rate", { precision: 12, scale: 6 }),
    annPremiumRate: numeric("ann_premium_rate", { precision: 12, scale: 6 }),
    compositeRate: numeric("composite_rate", { precision: 12, scale: 6 }),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({ columns: [table.tradeDate, table.variety, table.contractSymbol] }),
  ],
);

// ============================================================================
// 8. Crypto Analytics, Perpetual OI, Top-Trader Ratios & Forward IC/ICIR
// ============================================================================

export const bpCryptoContract = pgTable("bp_crypto_contract", {
  contractCode: text("contract_code").primaryKey(),
  symbol: text("symbol").notNull(),
  baseAsset: text("base_asset").notNull(),
  quoteAsset: text("quote_asset").notNull().default("USDT"),
  listedAt: timestamp("listed_at", { withTimezone: true }),
  isActive: boolean("is_active").notNull().default(true),
  oiNotionalRank: integer("oi_notional_rank"),
  provider: text("provider").notNull().default("binance"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpCryptoContractDaily = pgTable(
  "bp_crypto_contract_daily",
  {
    contractCode: text("contract_code")
      .notNull()
      .references(() => bpCryptoContract.contractCode, { onDelete: "cascade" }),
    tradeDate: date("trade_date").notNull(),
    open: doublePrecision("open"),
    high: doublePrecision("high"),
    low: doublePrecision("low"),
    close: doublePrecision("close"),
    volume: doublePrecision("volume"),
    quoteVolume: doublePrecision("quote_volume"),
    fundingRate: doublePrecision("funding_rate"),
    oiClose: doublePrecision("oi_close"),
    oiNotionalClose: doublePrecision("oi_notional_close"),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.contractCode, table.tradeDate] })],
);

export const bpCryptoFuturesSnapshot5m = pgTable(
  "bp_crypto_futures_snapshot_5m",
  {
    contractCode: text("contract_code")
      .notNull()
      .references(() => bpCryptoContract.contractCode, { onDelete: "cascade" }),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull(),
    markPrice: doublePrecision("mark_price"),
    indexPrice: doublePrecision("index_price"),
    oiContracts: doublePrecision("oi_contracts"),
    oiNotional: doublePrecision("oi_notional"),
    longShortRatio: doublePrecision("long_short_ratio"),
    takerBuySellRatio: doublePrecision("taker_buy_sell_ratio"),
    basisPct: doublePrecision("basis_pct"),
    provider: text("provider").notNull().default("binance"),
    topAccountRatio: numeric("top_account_ratio", { precision: 12, scale: 4 }),
    topPositionRatio: numeric("top_position_ratio", { precision: 12, scale: 4 }),
  },
  (table) => [primaryKey({ columns: [table.contractCode, table.capturedAt] })],
);

export const bpCryptoFuturesPercentile = pgTable(
  "bp_crypto_futures_percentile",
  {
    contractCode: text("contract_code")
      .notNull()
      .references(() => bpCryptoContract.contractCode, { onDelete: "cascade" }),
    metric: text("metric").notNull(),
    windowDays: smallint("window_days").notNull(),
    asOf: date("as_of").notNull(),
    pct: doublePrecision("pct").notNull(),
    sampleSize: integer("sample_size").notNull(),
    provider: text("provider").notNull().default("binance"),
    computedAt: timestamp("computed_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({
      columns: [table.contractCode, table.metric, table.windowDays, table.asOf],
    }),
  ],
);

export const bpCryptoFundingHistory = pgTable(
  "bp_crypto_funding_history",
  {
    contractCode: text("contract_code").notNull(),
    fundingTime: timestamp("funding_time", { withTimezone: true }).notNull(),
    fundingRate: numeric("funding_rate", { precision: 14, scale: 8 }),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.contractCode, table.fundingTime] })],
);

export const bpCryptoTopRatioHistory = pgTable(
  "bp_crypto_top_ratio_history",
  {
    contractCode: text("contract_code").notNull(),
    ts: timestamp("ts", { withTimezone: true }).notNull(),
    topAccountRatio: numeric("top_account_ratio", { precision: 12, scale: 4 }),
    topPositionRatio: numeric("top_position_ratio", { precision: 12, scale: 4 }),
    capturedAt: timestamp("captured_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.contractCode, table.ts] })],
);

export const bpCryptoOiDaily = pgTable(
  "bp_crypto_oi_daily",
  {
    tradeDate: date("trade_date").notNull(),
    asset: text("asset").notNull(),
    exchange: text("exchange").notNull().default("binance_all"),
    oiContracts: doublePrecision("oi_contracts"),
    oiNotionalUsd: doublePrecision("oi_notional_usd"),
    topAccountRatio: doublePrecision("top_account_ratio"),
    topPositionRatio: doublePrecision("top_position_ratio"),
    longShortAccountRatio: doublePrecision("long_short_account_ratio"),
    fundingRateAvg: doublePrecision("funding_rate_avg"),
    closePrice: doublePrecision("close_price"),
    source: text("source"),
    contractsCovered: integer("contracts_covered"),
    contractsTotal: integer("contracts_total"),
    coverageRatio: doublePrecision("coverage_ratio"),
    methodVersion: text("method_version"),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.tradeDate, table.asset, table.exchange] })],
);

export const bpCryptoFactorIcDaily = pgTable(
  "bp_crypto_factor_ic_daily",
  {
    asOf: date("as_of").notNull(),
    asset: text("asset").notNull(),
    factorName: text("factor_name").notNull(),
    horizonDays: integer("horizon_days").notNull(),
    rankIc: doublePrecision("rank_ic"),
    pearsonIc: doublePrecision("pearson_ic"),
    icir: doublePrecision("icir"),
    tStat: doublePrecision("t_stat"),
    pValue: doublePrecision("p_value"),
    sampleN: integer("sample_n"),
    windowDays: integer("window_days"),
    labelMaturedAt: date("label_matured_at"),
    isPublished: boolean("is_published").notNull().default(false),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({
      columns: [table.asOf, table.asset, table.factorName, table.horizonDays],
    }),
  ],
);

/**
 * 公开加密因子检验视图（ddl/88_governance_publication.sql）：
 * 只暴露 is_published = TRUE 且 label_matured_at <= CURRENT_DATE 的行。
 * 公开 BFF / 首页 / 看板读取 IC 必须走此视图，不得直接读研究表 bp_crypto_factor_ic_daily。
 */
export const bpCryptoIcPublished = pgView("bp_crypto_ic_published", {
  asOf: date("as_of").notNull(),
  asset: text("asset").notNull(),
  factorName: text("factor_name").notNull(),
  horizonDays: integer("horizon_days").notNull(),
  rankIc: doublePrecision("rank_ic"),
  pearsonIc: doublePrecision("pearson_ic"),
  icir: doublePrecision("icir"),
  tStat: doublePrecision("t_stat"),
  pValue: doublePrecision("p_value"),
  sampleN: integer("sample_n"),
  windowDays: integer("window_days"),
  labelMaturedAt: date("label_matured_at"),
  updatedAt: timestamp("updated_at", { withTimezone: true }),
}).existing();

export const bpCryptoCorrDaily = pgTable(
  "bp_crypto_corr_daily",
  {
    tradeDate: date("trade_date").notNull(),
    pairKey: text("pair_key").notNull(),
    assetA: text("asset_a").notNull(),
    assetB: text("asset_b").notNull(),
    method: text("method").notNull(),
    corr3m: numeric("corr_3m", { precision: 12, scale: 6 }),
    corr6m: numeric("corr_6m", { precision: 12, scale: 6 }),
    corr9m: numeric("corr_9m", { precision: 12, scale: 6 }),
    corr12m: numeric("corr_12m", { precision: 12, scale: 6 }),
    asOfTs: timestamp("as_of_ts", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.tradeDate, table.pairKey, table.method] })],
);

export const bpCryptoPriceDaily = pgTable(
  "bp_crypto_price_daily",
  {
    tradeDate: date("trade_date").notNull(),
    symbol: text("symbol").notNull(),
    source: text("source").notNull(),
    close: numeric("close", { precision: 20, scale: 4 }).notNull(),
    asOfTs: timestamp("as_of_ts", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.tradeDate, table.symbol] })],
);

export const bpCryptoMeta = pgTable("bp_crypto_meta", {
  key: text("key").primaryKey(),
  value: text("value").notNull(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

// ============================================================================
// 9. OTC Derivatives Bookkeeping
// ============================================================================

export const bpOtcDeal = pgTable("bp_otc_deal", {
  dealId: bigint("deal_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  name: text("name").notNull(),
  productType: text("product_type").notNull(),
  engine: text("engine").notNull().default("mc"),
  underlyingSymbol: text("underlying_symbol").notNull(),
  underlyingSource: text("underlying_source").notNull().default("cn_index_em"),
  terms: jsonb("terms").$type<Record<string, unknown>>().notNull().default({}),
  isExample: boolean("is_example").notNull().default(false),
  ownerUserId: bigint("owner_user_id", { mode: "number" }).references(() => bpUser.userId, {
    onDelete: "cascade",
  }),
  lastPrice: numeric("last_price", { precision: 20, scale: 4 }),
  lastPresentNotional: numeric("last_present_notional", { precision: 24, scale: 4 }),
  lastGreeks: jsonb("last_greeks").$type<Record<string, unknown>>(),
  lastStatus: text("last_status"),
  lastValuedAt: timestamp("last_valued_at", { withTimezone: true }),
  lastResult: jsonb("last_result").$type<Record<string, unknown>>(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpOtcDealPriceHistory = pgTable("bp_otc_deal_price_history", {
  historyId: bigint("history_id", { mode: "number" }).generatedByDefaultAsIdentity().primaryKey(),
  dealId: bigint("deal_id", { mode: "number" })
    .notNull()
    .references(() => bpOtcDeal.dealId, { onDelete: "cascade" }),
  pricedAt: timestamp("priced_at", { withTimezone: true }).notNull().defaultNow(),
  price: doublePrecision("price"),
  status: text("status"),
  currentPnl: doublePrecision("current_pnl"),
  result: jsonb("result").$type<Record<string, unknown>>().notNull(),
  taskId: text("task_id"),
});

export const bpUserOtcDealOrder = pgTable(
  "bp_user_otc_deal_order",
  {
    userId: bigint("user_id", { mode: "number" })
      .notNull()
      .references(() => bpUser.userId, { onDelete: "cascade" }),
    dealId: bigint("deal_id", { mode: "number" })
      .notNull()
      .references(() => bpOtcDeal.dealId, { onDelete: "cascade" }),
    displayOrder: integer("display_order").notNull().default(0),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.userId, table.dealId] })],
);

// ============================================================================
// 10. Data Health, Freshness & ETL Observability
// ============================================================================

export const bpDataFreshness = pgTable("bp_data_freshness", {
  dataset: text("dataset").primaryKey(),
  label: text("label").notNull(),
  asOf: date("as_of"),
  expectedDate: date("expected_date"),
  status: text("status").notNull().default("missing"),
  note: text("note"),
  source: text("source"),
  meta: jsonb("meta").$type<Record<string, unknown>>().notNull().default({}),
  updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpDataAuditDaily = pgTable(
  "bp_data_audit_daily",
  {
    dataset: text("dataset").notNull(),
    statDate: date("stat_date").notNull(),
    metric: text("metric").notNull(),
    value: numeric("value"),
    threshold: numeric("threshold"),
    status: text("status").notNull().default("ok"),
    detail: jsonb("detail").$type<Record<string, unknown>>().notNull().default({}),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.dataset, table.statDate, table.metric] })],
);

export const bpDataQualityLog = pgTable("bp_data_quality_log", {
  logId: bigint("log_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  indexCode: text("index_code"),
  tradeDate: date("trade_date"),
  metric: text("metric"),
  primarySrc: text("primary_src"),
  checkSrc: text("check_src"),
  primaryValue: numeric("primary_value", { precision: 16, scale: 6 }),
  checkValue: numeric("check_value", { precision: 16, scale: 6 }),
  relDiff: numeric("rel_diff", { precision: 10, scale: 6 }),
  level: text("level").notNull(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpEtlRun = pgTable("bp_etl_run", {
  runId: bigint("run_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  dataset: text("dataset").notNull(),
  tradeDate: date("trade_date").notNull(),
  wave: integer("wave").notNull().default(0),
  status: text("status").notNull(),
  targetCoverage: numeric("target_coverage", { precision: 6, scale: 4 }),
  achievedCoverage: numeric("achieved_coverage", { precision: 6, scale: 4 }),
  rowsWritten: integer("rows_written").notNull().default(0),
  sourcesUsed: jsonb("sources_used").$type<Record<string, unknown>>().notNull().default({}),
  errors: integer("errors").notNull().default(0),
  detail: jsonb("detail").$type<Record<string, unknown>>().notNull().default({}),
  startedAt: timestamp("started_at", { withTimezone: true }).notNull().defaultNow(),
  finishedAt: timestamp("finished_at", { withTimezone: true }),
});

export const bpEtlSourceHealth = pgTable(
  "bp_etl_source_health",
  {
    statDate: date("stat_date").notNull(),
    dataset: text("dataset").notNull(),
    source: text("source").notNull(),
    channel: text("channel").notNull(),
    attempts: integer("attempts").notNull().default(0),
    ok: integer("ok").notNull().default(0),
    failed: integer("failed").notNull().default(0),
    bannedCount: integer("banned_count").notNull().default(0),
    avgLatencyMs: numeric("avg_latency_ms", { precision: 10, scale: 2 }),
    p95LatencyMs: numeric("p95_latency_ms", { precision: 10, scale: 2 }),
    coverageToday: numeric("coverage_today", { precision: 6, scale: 4 }),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.statDate, table.dataset, table.source, table.channel] })],
);

export const bpEtlQualityIssue = pgTable("bp_etl_quality_issue", {
  issueId: bigint("issue_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  dataset: text("dataset").notNull(),
  symbol: text("symbol"),
  tradeDate: date("trade_date"),
  kind: text("kind").notNull(),
  severity: text("severity").notNull().default("warn"),
  detail: jsonb("detail").$type<Record<string, unknown>>().notNull().default({}),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  resolvedAt: timestamp("resolved_at", { withTimezone: true }),
});

export const bpEtlDatasetState = pgTable(
  "bp_etl_dataset_state",
  {
    dataset: text("dataset").notNull(),
    adjust: text("adjust").notNull().default(""),
    lastSuccessDate: date("last_success_date"),
    lastRunId: bigint("last_run_id", { mode: "number" }).references(() => bpEtlRun.runId, {
      onDelete: "set null",
    }),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [primaryKey({ columns: [table.dataset, table.adjust] })],
);

export const bpDatasetLineage = pgTable("bp_dataset_lineage", {
  lineageId: bigint("lineage_id", { mode: "number" }).generatedAlwaysAsIdentity().primaryKey(),
  dataset: text("dataset").notNull(),
  sourceSchema: text("source_schema").notNull(),
  sourceTable: text("source_table").notNull(),
  targetSchema: text("target_schema"),
  targetTable: text("target_table"),
  relationKind: text("relation_kind").notNull(),
  methodVersion: text("method_version").notNull(),
  notes: text("notes"),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const bpEtlBacklog = pgTable(
  "bp_etl_backlog",
  {
    dataset: text("dataset").notNull(),
    tradeDate: date("trade_date").notNull(),
    adjust: text("adjust").notNull().default(""),
    scope: text("scope").notNull().default("dataset"),
    symbol: text("symbol").notNull().default(""),
    reason: text("reason"),
    attempts: integer("attempts").notNull().default(0),
    nextRetryAt: timestamp("next_retry_at", { withTimezone: true }).notNull().defaultNow(),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    updatedAt: timestamp("updated_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (table) => [
    primaryKey({ columns: [table.dataset, table.tradeDate, table.adjust, table.scope, table.symbol] }),
  ],
);
