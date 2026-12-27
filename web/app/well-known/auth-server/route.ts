import type { NextRequest } from "next/server";
import { handleAuthServerMetadata } from "@/lib/mcp/authorization";

export async function GET(request: NextRequest) {
  return handleAuthServerMetadata(request);
}
