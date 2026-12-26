import { NextResponse } from "next/server";
import { db } from "@/lib/db";
import { bpDataFreshness } from "@/lib/db/schema";

export async function GET() {
  try {
    const rows = await db
      .select()
      .from(bpDataFreshness)
      .orderBy(bpDataFreshness.dataset);
    return NextResponse.json({
      data: rows.map((r) => ({
        dataset: r.dataset,
        label: r.label,
        as_of: r.asOf ? String(r.asOf).slice(0, 10) : null,
        expected_date: r.expectedDate ? String(r.expectedDate).slice(0, 10) : null,
        status: r.status,
        note: r.note,
        updated_at: r.updatedAt.toISOString(),
      })),
      meta: { rows: rows.length },
      error: null,
    });
  } catch {
    return NextResponse.json({
      data: [],
      meta: { rows: 0 },
      error: null,
    });
  }
}
