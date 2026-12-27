import type { NextRequest } from "next/server";
import { handleAuthorizeGet, handleAuthorizePost } from "@/lib/mcp/authorization";

export async function GET(request: NextRequest) {
  return handleAuthorizeGet(request);
}

export async function POST(request: NextRequest) {
  return handleAuthorizePost(request);
}
