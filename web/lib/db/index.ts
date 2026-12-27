import { drizzle, type NodePgDatabase } from "drizzle-orm/node-postgres";
import { Pool, type PoolConfig } from "pg";
import * as schema from "./schema";

declare global {
  // eslint-disable-next-line no-var
  var __bpPgPool: Pool | undefined;
  // eslint-disable-next-line no-var
  var __bpDrizzleDb: NodePgDatabase<typeof schema> | undefined;
}

const DEFAULT_POOL_MAX = 3;
const MAX_POOL_MAX = 10;
const DEFAULT_STATEMENT_TIMEOUT_MS = 7500;
const MAX_STATEMENT_TIMEOUT_MS = 30_000;
const MAX_LOCAL_STATEMENT_TIMEOUT_MS = 60_000;

function clampInt(
  raw: string | undefined,
  fallback: number,
  min: number,
  max: number,
): number {
  const n = Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, Math.floor(n)));
}

function resolveWebConnectionString(): string | undefined {
  const base =
    process.env.BP_WEB_DATABASE_URL?.trim() ||
    process.env.DATABASE_URL?.trim();
  if (!base) return undefined;
  const dbName = process.env.BP_WEB_DB_NAME?.trim();
  if (!dbName || !/^[A-Za-z_][A-Za-z0-9_]{0,62}$/.test(dbName)) return base;
  if (!/^postgres(?:ql)?:\/\//i.test(base)) return base;
  try {
    const url = new URL(base);
    url.pathname = `/${encodeURIComponent(dbName)}`;
    return url.toString();
  } catch {
    return base;
  }
}

function isLocalDatabase(connectionString: string | undefined): boolean {
  if (!connectionString) return false;
  try {
    const host = new URL(connectionString).hostname.toLowerCase();
    return (
      host === "localhost" ||
      host === "127.0.0.1" ||
      host === "::1" ||
      host === "[::1]"
    );
  } catch {
    return /(?:^|[@/])(?:localhost|127\.0\.0\.1)(?::|\/|$)/i.test(connectionString);
  }
}

function createPool(): Pool {
  const connectionString = resolveWebConnectionString();
  if (
    !connectionString &&
    process.env.NODE_ENV === "production" &&
    process.env.NEXT_PHASE !== "phase-production-build"
  ) {
    console.warn(
      "[db] DATABASE_URL is not set; PostgreSQL queries will fail until configured.",
    );
  }

  const maxTimeout = isLocalDatabase(connectionString)
    ? MAX_LOCAL_STATEMENT_TIMEOUT_MS
    : MAX_STATEMENT_TIMEOUT_MS;
  const statementTimeout = clampInt(
    process.env.BP_DB_STATEMENT_TIMEOUT_MS ??
      process.env.PG_STATEMENT_TIMEOUT_MS,
    DEFAULT_STATEMENT_TIMEOUT_MS,
    1000,
    maxTimeout,
  );
  const max = clampInt(
    process.env.BP_WEB_DB_POOL_MAX ?? process.env.PG_POOL_MAX,
    DEFAULT_POOL_MAX,
    1,
    MAX_POOL_MAX,
  );

  const config: PoolConfig = {
    connectionString,
    max,
    idleTimeoutMillis: 30_000,
    connectionTimeoutMillis: 10_000,
    statement_timeout: statementTimeout,
    application_name:
      process.env.BP_WEB_APP_NAME?.trim() || "balanced-portfolio-web",
  };
  const pool = new Pool(config);
  pool.on("error", () => {
    console.error("[db] PostgreSQL pool error");
  });
  return pool;
}

export const pool: Pool = globalThis.__bpPgPool ?? createPool();
export const db: NodePgDatabase<typeof schema> =
  globalThis.__bpDrizzleDb ?? drizzle(pool, { schema });

if (process.env.NODE_ENV !== "production") {
  globalThis.__bpPgPool = pool;
  globalThis.__bpDrizzleDb = db;
}

export * from "./schema";
