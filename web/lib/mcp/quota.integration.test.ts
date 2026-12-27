import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { pool } from "@/lib/db";
import {
  MCP_LIMITS,
  MCP_PROTOCOL_LIMITS,
  readMcpUsage,
  releaseMcp,
  reserveMcp,
  type McpUsage,
} from "./quota";

const RUN = process.env.BP_QUOTA_INTEGRATION === "1";
const GITHUB_ID = 918273645001;
const SUBJECT = `gh:${GITHUB_ID}`;
const LOCAL_HOSTS = new Set([
  "localhost",
  "127.0.0.1",
  "::1",
  "[::1]",
  "::ffff:127.0.0.1",
]);
let guarded = false;

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function requireLease(r: { leaseId: string | null }): string {
  if (!r.leaseId) throw new Error("expected an active lease");
  return r.leaseId;
}

async function wipe(): Promise<void> {
  await pool.query("DELETE FROM bp_mcp_request_ledger WHERE subject_key = $1", [SUBJECT]);
  await pool.query("DELETE FROM bp_mcp_quota_daily WHERE subject_key = $1", [SUBJECT]);
  await pool.query("DELETE FROM bp_mcp_account_policy WHERE github_id = $1", [GITHUB_ID]);
}

async function ledgerCount(kind: "tool" | "protocol"): Promise<number> {
  const res = await pool.query<{ c: number }>(
    "SELECT COUNT(*)::integer AS c FROM bp_mcp_request_ledger WHERE subject_key = $1 AND kind = $2",
    [SUBJECT, kind],
  );
  return res.rows[0]?.c ?? 0;
}

async function dailyTotal(): Promise<number> {
  const res = await pool.query<{ used: number }>(
    "SELECT COALESCE(SUM(used_count), 0)::integer AS used FROM bp_mcp_quota_daily WHERE subject_key = $1",
    [SUBJECT],
  );
  return res.rows[0]?.used ?? 0;
}

async function maxRollingCount(kind: "tool" | "protocol"): Promise<number> {
  const res = await pool.query<{ max_count: number }>(
    `
      SELECT COALESCE(MAX(cnt), 0)::integer AS max_count
      FROM (
        SELECT (
          SELECT COUNT(*)::integer
          FROM bp_mcp_request_ledger AS x
          WHERE x.subject_key = l.subject_key
            AND x.kind = l.kind
            AND x.called_at > l.called_at - INTERVAL '1 second'
            AND x.called_at <= l.called_at
        ) AS cnt
        FROM bp_mcp_request_ledger AS l
        WHERE l.subject_key = $1
          AND l.kind = $2
      ) AS s
    `,
    [SUBJECT, kind],
  );
  return res.rows[0]?.max_count ?? 0;
}

async function readSnapshotAt(iso: string): Promise<McpUsage> {
  const res = await pool.query<{ usage: McpUsage }>(
    "SELECT bp_mcp_usage_snapshot($1::bigint, $2::text, $3::timestamptz) AS usage",
    [GITHUB_ID, SUBJECT, iso],
  );
  const usage = res.rows[0]?.usage;
  if (!usage) throw new Error("missing usage snapshot");
  return usage;
}

async function waitUntilAfter(iso: string): Promise<void> {
  const res = await pool.query<{ ms: number }>(
    "SELECT GREATEST(50, CEIL(EXTRACT(EPOCH FROM ($1::timestamptz - clock_timestamp())) * 1000)::integer + 80) AS ms",
    [iso],
  );
  await sleep(res.rows[0]?.ms ?? 100);
}

describe.runIf(RUN)("MCP account-shared quota (real PostgreSQL)", () => {
  beforeAll(async () => {
    const raw = process.env.DATABASE_URL;
    if (!raw) throw new Error("DATABASE_URL is required for quota integration tests");

    let parsed: URL;
    try {
      parsed = new URL(raw);
    } catch {
      throw new Error("DATABASE_URL must be a valid PostgreSQL URL");
    }

    if (parsed.protocol !== "postgres:" && parsed.protocol !== "postgresql:") {
      throw new Error("DATABASE_URL must use the postgres protocol");
    }
    if (!LOCAL_HOSTS.has(parsed.hostname.toLowerCase())) {
      throw new Error("Quota integration tests only run against localhost PostgreSQL");
    }

    const dbPort = Number(parsed.port || "5432");
    if (!Number.isInteger(dbPort) || dbPort <= 0 || dbPort > 65535) {
      throw new Error("DATABASE_URL must include a valid local PostgreSQL port");
    }

    const server = await pool.query<{
      name: string;
      host: string | null;
      port: number | null;
    }>(
      `
        SELECT current_database()::text AS name,
               host(inet_server_addr()) AS host,
               inet_server_port()::integer AS port
      `,
    );
    const serverRow = server.rows[0];
    const dbName = serverRow?.name;
    if (!dbName || !["bp_next", "bp_test"].includes(dbName)) {
      throw new Error(`Refusing quota integration tests on database: ${dbName ?? "unknown"}`);
    }

    const serverHost = (serverRow?.host ?? "").toLowerCase();
    if (!LOCAL_HOSTS.has(serverHost)) {
      throw new Error("Quota integration tests require a localhost PostgreSQL server");
    }
    if (serverRow?.port !== dbPort) {
      throw new Error(
        "Quota integration tests require the localhost PostgreSQL port from DATABASE_URL",
      );
    }

    const migrationSql = await readFile(
      new URL("../../../ddl/92_mcp_quota.sql", import.meta.url),
      "utf8",
    );
    await pool.query(migrationSql);
    await wipe();
    guarded = true;
  });

  beforeEach(async () => {
    if (!guarded) {
      throw new Error("Quota integration guards are not initialized");
    }
    await wipe();
  });

  afterAll(async () => {
    try {
      if (guarded) await wipe();
    } finally {
      await pool.end().catch(() => undefined);
    }
  });

  it("starts at 0, enforces rolling 2/s, and does not debit denied calls", async () => {
    const initial = await readMcpUsage(GITHUB_ID);
    expect(initial.subjectKey).toBe(SUBJECT);
    expect(initial.limits.tool).toEqual({
      perSecond: MCP_LIMITS.perSecond,
      perMinute: MCP_LIMITS.perMinute,
      perDay: MCP_LIMITS.perDay,
    });
    expect(initial.tool.day.used).toBe(0);
    expect(initial.tool.day.remaining).toBe(100);
    expect(initial.tool.second.used).toBe(0);
    expect(initial.concurrency.active).toBe(0);
    expect(initial.canCall).toBe(true);

    const first = await reserveMcp(GITHUB_ID, "tool");
    expect(first.allowed).toBe(true);
    expect(first.reason).toBeNull();
    expect(first.retryAfter).toBe(0);
    expect(first.usage.tool.second.used).toBe(1);
    expect(first.usage.tool.day.used).toBe(1);
    expect(first.usage.concurrency.active).toBe(1);
    const firstLease = requireLease(first);

    const second = await reserveMcp(GITHUB_ID, "tool");
    expect(second.allowed).toBe(true);
    const secondLease = requireLease(second);
    expect(second.usage.tool.second.used).toBe(2);
    expect(second.usage.tool.day.used).toBe(2);
    expect(second.usage.concurrency.active).toBe(2);

    await releaseMcp(firstLease);
    await releaseMcp(secondLease);

    const denied = await reserveMcp(GITHUB_ID, "tool");
    expect(denied.allowed).toBe(false);
    expect(denied.leaseId).toBeNull();
    expect(denied.reason).toBe("second");
    expect(denied.retryAfter).toBeGreaterThanOrEqual(1);
    expect(denied.usage.tool.second.used).toBe(2);
    expect(denied.usage.tool.day.used).toBe(2);
    expect(denied.usage.concurrency.active).toBe(0);
    expect(denied.usage.reason).toBe("second");
    expect(denied.retryAfter).toBe(denied.usage.tool.retryAfter);
    expect(denied.usage.nextEligibleAt).toBe(denied.usage.tool.second.recoverAt);
    expect(await ledgerCount("tool")).toBe(2);
    expect(await dailyTotal()).toBe(2);

    await waitUntilAfter(denied.usage.nextEligibleAt);
    const recovered = await reserveMcp(GITHUB_ID, "tool");
    expect(recovered.allowed).toBe(true);
    expect(recovered.usage.tool.day.used).toBe(3);
    await releaseMcp(requireLease(recovered));
    expect(await ledgerCount("tool")).toBe(3);
    expect(await dailyTotal()).toBe(3);
  });

  it("enforces the strict rolling 15/min limit and recovers after 60 seconds", async () => {
    for (let i = 0; i < 15; i += 1) {
      if (i > 0) {
        await pool.query(
          `
            UPDATE bp_mcp_request_ledger
            SET called_at = called_at - INTERVAL '2 seconds'
            WHERE subject_key = $1
              AND kind = 'tool'
              AND called_at > clock_timestamp() - INTERVAL '2 seconds'
          `,
          [SUBJECT],
        );
      }
      const allowed = await reserveMcp(GITHUB_ID, "tool");
      expect(allowed.allowed).toBe(true);
      await releaseMcp(requireLease(allowed));
    }

    const blocked = await reserveMcp(GITHUB_ID, "tool");
    expect(blocked.allowed).toBe(false);
    expect(blocked.leaseId).toBeNull();
    expect(blocked.reason).toBe("minute");
    expect(blocked.retryAfter).toBeGreaterThanOrEqual(1);
    expect(blocked.usage.tool.minute.used).toBe(15);
    expect(blocked.usage.tool.minute.remaining).toBe(0);
    expect(blocked.usage.tool.day.used).toBe(15);
    expect(await ledgerCount("tool")).toBe(15);
    expect(await dailyTotal()).toBe(15);

    await pool.query(
      "UPDATE bp_mcp_request_ledger SET called_at = called_at - INTERVAL '61 seconds' WHERE subject_key = $1 AND kind = 'tool'",
      [SUBJECT],
    );

    const recovered = await reserveMcp(GITHUB_ID, "tool");
    expect(recovered.allowed).toBe(true);
    expect(recovered.usage.tool.day.used).toBe(16);
    await releaseMcp(requireLease(recovered));
    expect(await ledgerCount("tool")).toBe(16);
  });

  it("allows the 100th daily tool call and rejects the next without debiting", async () => {
    const dateRow = await pool.query<{ d: string }>(
      "SELECT TO_CHAR(clock_timestamp() AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD') AS d",
    );
    const today = dateRow.rows[0]?.d;
    if (!today) throw new Error("missing Shanghai date");

    await pool.query(
      `
        INSERT INTO bp_mcp_quota_daily (subject_key, usage_date, used_count, last_call_at)
        VALUES ($1, $2::date, 99, clock_timestamp())
        ON CONFLICT (subject_key, usage_date) DO UPDATE
          SET used_count = 99,
              last_call_at = clock_timestamp()
      `,
      [SUBJECT, today],
    );

    const before = await readMcpUsage(GITHUB_ID);
    expect(before.tool.day.used).toBe(99);
    expect(before.tool.day.remaining).toBe(1);
    expect(before.canCall).toBe(true);

    const last = await reserveMcp(GITHUB_ID, "tool");
    expect(last.allowed).toBe(true);
    expect(last.usage.tool.day.used).toBe(100);
    expect(last.usage.tool.day.remaining).toBe(0);
    await releaseMcp(requireLease(last));

    const denied = await reserveMcp(GITHUB_ID, "tool");
    expect(denied.allowed).toBe(false);
    expect(denied.leaseId).toBeNull();
    expect(denied.reason).toBe("day");
    expect(denied.retryAfter).toBeGreaterThanOrEqual(1);
    expect(denied.usage.tool.day.used).toBe(100);
    expect(denied.usage.tool.day.remaining).toBe(0);
    expect(denied.usage.tool.day.recoverAt).toBe(denied.usage.tool.day.resetAt);
    expect(denied.usage.nextEligibleAt).toBe(denied.usage.tool.day.resetAt);
    expect(denied.retryAfter).toBe(denied.usage.tool.retryAfter);
    expect(await ledgerCount("tool")).toBe(1);
    expect(await dailyTotal()).toBe(100);
  });

  it("uses Asia/Shanghai calendar dates and exact midnight reset", async () => {
    await pool.query(
      `
        INSERT INTO bp_mcp_quota_daily (subject_key, usage_date, used_count, last_call_at)
        VALUES
          ($1, DATE '2026-03-01', 100, clock_timestamp()),
          ($1, DATE '2026-03-02', 7, clock_timestamp())
      `,
      [SUBJECT],
    );

    const before = await readSnapshotAt("2026-03-01T15:59:59.500Z");
    expect(before.tool.day.date).toBe("2026-03-01");
    expect(before.tool.day.used).toBe(100);
    expect(before.tool.day.remaining).toBe(0);
    expect(before.tool.day.resetAt).toBe("2026-03-01T16:00:00.000000Z");
    expect(before.tool.day.recoverAt).toBe("2026-03-01T16:00:00.000000Z");
    expect(before.canCall).toBe(false);
    expect(before.reason).toBe("day");
    expect(before.retryAfter).toBe(1);
    expect(before.nextEligibleAt).toBe("2026-03-01T16:00:00.000000Z");

    const after = await readSnapshotAt("2026-03-01T16:00:00.000Z");
    expect(after.serverTime).toBe("2026-03-01T16:00:00.000000Z");
    expect(after.tool.day.date).toBe("2026-03-02");
    expect(after.tool.day.used).toBe(7);
    expect(after.tool.day.remaining).toBe(93);
    expect(after.tool.day.resetAt).toBe("2026-03-02T16:00:00.000000Z");
    expect(after.tool.day.recoverAt).toBe(after.serverTime);
    expect(after.canCall).toBe(true);
    expect(after.reason).toBeNull();
    expect(after.retryAfter).toBe(0);
  });

  it("serializes parallel bursts and enforces protocol 5/s without daily quota", async () => {
    const results = await Promise.all(
      Array.from({ length: 20 }, async () => {
        const reservation = await reserveMcp(GITHUB_ID, "tool");
        if (reservation.allowed && reservation.leaseId) {
          await releaseMcp(reservation.leaseId);
        }
        return reservation;
      }),
    );

    const allowed = results.filter((r) => r.allowed);
    expect(allowed.length).toBeGreaterThanOrEqual(MCP_LIMITS.perSecond);
    for (const r of results) {
      if (r.allowed) {
        expect(r.reason).toBeNull();
        expect(r.leaseId).not.toBeNull();
      } else {
        expect(r.reason).not.toBeNull();
        expect(r.leaseId).toBeNull();
        expect(r.retryAfter).toBeGreaterThanOrEqual(1);
      }
    }

    expect(await maxRollingCount("tool")).toBeLessThanOrEqual(MCP_LIMITS.perSecond);
    expect(await ledgerCount("tool")).toBe(allowed.length);
    expect(await dailyTotal()).toBe(allowed.length);
    const dailyAfterTools = await dailyTotal();

    for (let i = 0; i < MCP_PROTOCOL_LIMITS.perSecond; i += 1) {
      const p = await reserveMcp(GITHUB_ID, "protocol");
      expect(p.allowed).toBe(true);
      await releaseMcp(requireLease(p));
    }

    const sixth = await reserveMcp(GITHUB_ID, "protocol");
    expect(sixth.allowed).toBe(false);
    expect(sixth.leaseId).toBeNull();
    expect(sixth.reason).toBe("second");
    expect(sixth.retryAfter).toBeGreaterThanOrEqual(1);
    expect(sixth.usage.protocol.second.used).toBe(MCP_PROTOCOL_LIMITS.perSecond);

    expect(await maxRollingCount("protocol")).toBeLessThanOrEqual(MCP_PROTOCOL_LIMITS.perSecond);
    expect(await ledgerCount("protocol")).toBe(MCP_PROTOCOL_LIMITS.perSecond);
    expect(await dailyTotal()).toBe(dailyAfterTools);
  });

  it("uses 30-second shared leases, ignores expiry, and makes release idempotent", async () => {
    const toolLease = await reserveMcp(GITHUB_ID, "tool");
    expect(toolLease.allowed).toBe(true);
    const toolLeaseId = requireLease(toolLease);

    const protocolLease = await reserveMcp(GITHUB_ID, "protocol");
    expect(protocolLease.allowed).toBe(true);
    const protocolLeaseId = requireLease(protocolLease);
    expect(protocolLease.usage.concurrency.active).toBe(2);

    const duration = await pool.query<{ seconds: number }>(
      `
        SELECT EXTRACT(EPOCH FROM (lease_expires_at - called_at))::double precision AS seconds
        FROM bp_mcp_request_ledger
        WHERE lease_id = $1::uuid
      `,
      [toolLeaseId],
    );
    expect(duration.rows[0]?.seconds).toBeCloseTo(30, 3);

    const denied = await reserveMcp(GITHUB_ID, "tool");
    expect(denied.allowed).toBe(false);
    expect(denied.reason).toBe("concurrent");
    expect(denied.retryAfter).toBeGreaterThanOrEqual(1);
    expect(denied.retryAfter).toBeLessThanOrEqual(31);
    expect(denied.usage.concurrency.active).toBe(2);
    expect(denied.usage.concurrency.remaining).toBe(0);
    expect(await ledgerCount("tool")).toBe(1);
    expect(await ledgerCount("protocol")).toBe(1);
    expect(await dailyTotal()).toBe(1);

    await releaseMcp(toolLeaseId);
    const releasedFirst = await pool.query<{ released_at: Date | null }>(
      "SELECT released_at FROM bp_mcp_request_ledger WHERE lease_id = $1::uuid",
      [toolLeaseId],
    );
    const firstReleasedAt = releasedFirst.rows[0]?.released_at?.getTime();
    expect(firstReleasedAt).toBeTypeOf("number");

    await releaseMcp(toolLeaseId);
    await releaseMcp(randomUUID());

    const releasedSecond = await pool.query<{ released_at: Date | null }>(
      "SELECT released_at FROM bp_mcp_request_ledger WHERE lease_id = $1::uuid",
      [toolLeaseId],
    );
    expect(releasedSecond.rows[0]?.released_at?.getTime()).toBe(firstReleasedAt);

    const afterRelease = await readMcpUsage(GITHUB_ID);
    expect(afterRelease.concurrency.active).toBe(1);
    expect(afterRelease.concurrency.remaining).toBe(1);
    expect(await ledgerCount("tool")).toBe(1);

    const third = await reserveMcp(GITHUB_ID, "tool");
    expect(third.allowed).toBe(true);
    const thirdLeaseId = requireLease(third);
    expect(third.usage.concurrency.active).toBe(2);
    expect(third.usage.tool.second.used).toBe(2);

    for (const leaseId of [protocolLeaseId, thirdLeaseId]) {
      await pool.query(
        "UPDATE bp_mcp_request_ledger SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE lease_id = $1::uuid",
        [leaseId],
      );
    }

    const expired = await readMcpUsage(GITHUB_ID);
    expect(expired.concurrency.active).toBe(0);

    const afterExpiry = await reserveMcp(GITHUB_ID, "protocol");
    expect(afterExpiry.allowed).toBe(true);
    expect(afterExpiry.usage.concurrency.active).toBe(1);
    expect(afterExpiry.leaseId).not.toBeNull();
  });

  it("applies only lower account policy limits and separate protocol minute limits", async () => {
    await pool.query(
      `
        INSERT INTO bp_mcp_account_policy (
          github_id, tool_per_second, tool_per_minute, tool_per_day,
          concurrent, protocol_per_second, protocol_per_minute
        )
        VALUES ($1, 2, 15, 1, 1, 1, 2)
      `,
      [GITHUB_ID],
    );

    const lowered = await readMcpUsage(GITHUB_ID);
    expect(lowered.limits.tool.perDay).toBe(1);
    expect(lowered.limits.concurrent).toBe(1);
    expect(lowered.limits.protocol).toEqual({ perSecond: 1, perMinute: 2 });

    const p1 = await reserveMcp(GITHUB_ID, "protocol");
    expect(p1.allowed).toBe(true);
    await releaseMcp(requireLease(p1));

    const p2 = await reserveMcp(GITHUB_ID, "protocol");
    expect(p2.allowed).toBe(false);
    expect(p2.reason).toBe("second");
    expect(p2.usage.protocol.second.used).toBe(1);
    expect(await ledgerCount("protocol")).toBe(1);
    expect(await dailyTotal()).toBe(0);

    await pool.query(
      "UPDATE bp_mcp_request_ledger SET called_at = called_at - INTERVAL '2 seconds' WHERE subject_key = $1 AND kind = 'protocol'",
      [SUBJECT],
    );
    const p3 = await reserveMcp(GITHUB_ID, "protocol");
    expect(p3.allowed).toBe(true);
    await releaseMcp(requireLease(p3));

    await pool.query(
      "UPDATE bp_mcp_request_ledger SET called_at = called_at - INTERVAL '2 seconds' WHERE subject_key = $1 AND kind = 'protocol'",
      [SUBJECT],
    );
    const p4 = await reserveMcp(GITHUB_ID, "protocol");
    expect(p4.allowed).toBe(false);
    expect(p4.reason).toBe("minute");
    expect(p4.retryAfter).toBeGreaterThanOrEqual(1);
    expect(p4.usage.protocol.minute.used).toBe(2);
    expect(await ledgerCount("protocol")).toBe(2);
    expect(await dailyTotal()).toBe(0);

    const t1 = await reserveMcp(GITHUB_ID, "tool");
    expect(t1.allowed).toBe(true);
    await releaseMcp(requireLease(t1));

    const t2 = await reserveMcp(GITHUB_ID, "tool");
    expect(t2.allowed).toBe(false);
    expect(t2.reason).toBe("day");
    expect(t2.usage.tool.day.used).toBe(1);
    expect(await ledgerCount("tool")).toBe(1);
    expect(await dailyTotal()).toBe(1);

    await pool.query("DELETE FROM bp_mcp_account_policy WHERE github_id = $1", [GITHUB_ID]);
    const base = await readMcpUsage(GITHUB_ID);
    expect(base.limits.tool.perDay).toBe(MCP_LIMITS.perDay);
    expect(base.limits.protocol.perSecond).toBe(MCP_PROTOCOL_LIMITS.perSecond);
    expect(base.limits.concurrent).toBe(MCP_LIMITS.concurrent);
    expect(base.tool.day.used).toBe(1);

    await expect(
      pool.query(
        `
          INSERT INTO bp_mcp_account_policy (
            github_id, tool_per_second, tool_per_minute, tool_per_day,
            concurrent, protocol_per_second, protocol_per_minute
          )
          VALUES ($1, 3, 15, 100, 2, 5, 30)
        `,
        [GITHUB_ID],
      ),
    ).rejects.toThrow();
  });
});
