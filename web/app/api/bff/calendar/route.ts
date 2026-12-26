import { NextRequest, NextResponse } from "next/server";
import { guardBffRequest } from "@/lib/bff/guard";
import { queryTradingCalendar } from "@/lib/bff/queries-market";

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export async function GET(request: NextRequest) {
  const guard = await guardBffRequest(request);
  if (!guard.ok) return guard.response;

  const dfrom = request.nextUrl.searchParams.get("from") ?? "2026-01-01";
  const dto = request.nextUrl.searchParams.get("to") ?? "2027-12-31";
  if (!ISO_DATE_RE.test(dfrom) || !ISO_DATE_RE.test(dto) || dfrom > dto) {
    return NextResponse.json(
      { error: "日期参数须为有效 YYYY-MM-DD 且 from <= to" },
      { status: 400, headers: guard.headers },
    );
  }
  const spanDays =
    (Date.parse(`${dto}T00:00:00Z`) - Date.parse(`${dfrom}T00:00:00Z`)) /
    86400_000;
  if (spanDays > 366 * 4) {
    return NextResponse.json(
      { error: "日历查询跨度不能超过 4 年" },
      { status: 400, headers: guard.headers },
    );
  }

  const payload = await queryTradingCalendar(dfrom, dto);
  return NextResponse.json(
    { data: payload, error: null },
    { headers: guard.headers },
  );
}
