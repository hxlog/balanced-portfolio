import { describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { sql } from "drizzle-orm";
import { PgDialect } from "drizzle-orm/pg-core";

vi.mock("./api-token", () => ({
  authorizeApiV1Request: vi.fn(),
  logApiV1Request: vi.fn(),
}));

import {
  V1_MAX_ROWS,
  parseV1Adjust,
  parseV1Limit,
  parseV1ListParam,
  sqlTextArray,
  wantsV1Csv,
} from "./v1-handler";

describe("parseV1Limit", () => {
  it("defaults to 50000 and accepts 1..50000", () => {
    expect(V1_MAX_ROWS).toBe(50000);
    expect(parseV1Limit(null)).toEqual({ ok: true, limit: 50000 });
    expect(parseV1Limit("")).toEqual({ ok: true, limit: 50000 });
    expect(parseV1Limit("1")).toEqual({ ok: true, limit: 1 });
    expect(parseV1Limit("50000")).toEqual({ ok: true, limit: 50000 });
  });

  it("rejects out-of-range integers with invalid_limit and non-integers with validation_error", () => {
    expect(parseV1Limit("0")).toMatchObject({ ok: false, code: "invalid_limit" });
    expect(parseV1Limit("50001")).toMatchObject({ ok: false, code: "invalid_limit" });
    expect(parseV1Limit("-5")).toMatchObject({ ok: false, code: "invalid_limit" });
    expect(parseV1Limit("abc")).toMatchObject({ ok: false, code: "validation_error" });
    expect(parseV1Limit("10.5")).toMatchObject({ ok: false, code: "validation_error" });
  });

  it("honours a custom max/default for bounded slices", () => {
    expect(parseV1Limit(null, { max: 600, defaultValue: 600 })).toEqual({ ok: true, limit: 600 });
    expect(parseV1Limit("601", { max: 600 })).toMatchObject({ ok: false, code: "invalid_limit" });
  });
});

describe("wantsV1Csv", () => {
  it("honours format param and Accept header; rejects unknown format", () => {
    const req = (accept = "") =>
      new NextRequest("https://xushilu.com/api/v1/market/daily", { headers: { accept } });
    expect(wantsV1Csv(req(), "csv")).toEqual({ ok: true, csv: true });
    expect(wantsV1Csv(req(), "JSON")).toEqual({ ok: true, csv: false });
    expect(wantsV1Csv(req("text/csv"), null)).toEqual({ ok: true, csv: true });
    expect(wantsV1Csv(req("application/json"), null)).toEqual({ ok: true, csv: false });
    expect(wantsV1Csv(req(), "xml")).toMatchObject({ ok: false });
  });
});

describe("parseV1Adjust", () => {
  it("accepts only bfq/hfq (case-insensitive) and permanently rejects qfq", () => {
    expect(parseV1Adjust(null)).toEqual({ ok: true, adjust: "bfq" });
    expect(parseV1Adjust("")).toEqual({ ok: true, adjust: "bfq" });
    expect(parseV1Adjust("bfq")).toEqual({ ok: true, adjust: "bfq" });
    expect(parseV1Adjust("HFQ")).toEqual({ ok: true, adjust: "hfq" });
    expect(parseV1Adjust("qfq")).toMatchObject({ ok: false });
    expect(parseV1Adjust("QFQ")).toMatchObject({ ok: false });
    expect(parseV1Adjust("split")).toMatchObject({ ok: false });
  });
});

describe("parseV1ListParam", () => {
  it("uses defaults, dedupes, and surfaces invalid values", () => {
    expect(parseV1ListParam(null, ["a", "b"], ["a"])).toEqual({ ok: true, items: ["a"] });
    expect(parseV1ListParam("b, a ,b", ["a", "b"], ["a"])).toEqual({ ok: true, items: ["b", "a"] });
    expect(parseV1ListParam("a,c", ["a", "b"], ["a"])).toMatchObject({
      ok: false,
      invalid: ["c"],
    });
    expect(parseV1ListParam(" , ", ["a"], ["a"])).toMatchObject({ ok: false, invalid: [] });
  });
});


describe("sqlTextArray", () => {
  it("compiles to a single ARRAY[$1, $2]::text[] parameter list (not flattened ANY(($1,$2)))", () => {
    const query = new PgDialect().sqlToQuery(
      sql`SELECT 1 WHERE x = ANY(${sqlTextArray(["000300", "510300"])})`,
    );
    expect(query.sql).toContain("ARRAY[$1, $2]::text[]");
    expect(query.sql).not.toContain("($1, $2)::text[]");
    expect(query.params).toEqual(["000300", "510300"]);
  });

  it("handles empty arrays safely", () => {
    const query = new PgDialect().sqlToQuery(sql`SELECT 1 WHERE x = ANY(${sqlTextArray([])})`);
    expect(query.sql).toContain("ARRAY[]::text[]");
    expect(query.params).toEqual([]);
  });
});
