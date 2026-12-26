import { drizzle, type NodePgDatabase } from "drizzle-orm/node-postgres";
import { Pool } from "pg";
import * as schema from "./schema";

declare global {
  // eslint-disable-next-line no-var
  var __bpPgPool: Pool | undefined;
  // eslint-disable-next-line no-var
  var __bpDrizzleDb: NodePgDatabase<typeof schema> | undefined;
}

function createPool(): Pool {
  const connectionString = process.env.DATABASE_URL;
  if (!connectionString && process.env.NODE_ENV === "production" && process.env.NEXT_PHASE !== "phase-production-build") {
    console.warn("[db] DATABASE_URL is not set; PostgreSQL queries will fail until configured.");
  }

  return new Pool({
    connectionString,
    max: Number(process.env.PG_POOL_MAX ?? 15),
    idleTimeoutMillis: 30_000,
    connectionTimeoutMillis: 10_000,
  });
}

export const pool: Pool = globalThis.__bpPgPool ?? createPool();
export const db: NodePgDatabase<typeof schema> =
  globalThis.__bpDrizzleDb ?? drizzle(pool, { schema });

if (process.env.NODE_ENV !== "production") {
  globalThis.__bpPgPool = pool;
  globalThis.__bpDrizzleDb = db;
}

export * from "./schema";
