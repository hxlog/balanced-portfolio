import type { NextRequest } from "next/server";
import { handleProtectedResourceMetadata } from "@/lib/mcp/authorization";

export async function GET(request: NextRequest) {
  return handleProtectedResourceMetadata(request);
}
