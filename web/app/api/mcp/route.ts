import { NextRequest, NextResponse } from "next/server";
import { handleMcpPost, MCP_PROTOCOL_VERSION } from "@/lib/mcp/server";
import { MCP_TOOL_DEFINITIONS } from "@/lib/mcp/tools";

export async function POST(request: NextRequest) {
  const rawBody = await request.json().catch(() => null);
  const outcome = await handleMcpPost({
    authorizationHeader: request.headers.get("authorization"),
    rawBody,
  });

  if (outcome.body === null) {
    return new NextResponse(null, {
      status: outcome.status,
      headers: outcome.headers,
    });
  }

  return NextResponse.json(outcome.body, {
    status: outcome.status,
    headers: {
      "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
      ...outcome.headers,
    },
  });
}

export async function GET() {
  return NextResponse.json({
    name: "balanced-portfolio-mcp",
    version: "1.0.0",
    transport: "streamable-http",
    protocol_version: MCP_PROTOCOL_VERSION,
    auth: "Authorization: Bearer bp_mcp_...",
    quota: "100 tools/call per day (Asia/Shanghai), 15 req/min, max 2 concurrent",
    tools_count: MCP_TOOL_DEFINITIONS.length,
    docs_url: "/mcp",
  });
}

export async function DELETE() {
  return NextResponse.json({ ok: true });
}
