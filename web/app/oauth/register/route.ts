import type { NextRequest } from "next/server";
import { handleRegister } from "@/lib/mcp/authorization";

export async function POST(request: NextRequest) {
  return handleRegister(request);
}
