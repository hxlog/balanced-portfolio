import { NextRequest } from "next/server";
import {
  handleMcpHttpRequest,
  handleMcpMethodNotAllowed,
} from "@/lib/mcp/server";

export async function POST(request: NextRequest) {
  return handleMcpHttpRequest(request);
}

export async function GET(request: NextRequest) {
  return handleMcpMethodNotAllowed(request);
}

export async function DELETE(request: NextRequest) {
  return handleMcpMethodNotAllowed(request);
}
