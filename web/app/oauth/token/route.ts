import type { NextRequest } from "next/server";
import { handleToken } from "@/lib/mcp/authorization";

export async function POST(request: NextRequest) {
  return handleToken(request);
}
