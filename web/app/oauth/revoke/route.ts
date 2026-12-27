import type { NextRequest } from "next/server";
import { handleRevoke } from "@/lib/mcp/authorization";

export async function POST(request: NextRequest) {
  return handleRevoke(request);
}
