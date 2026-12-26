import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import {
  createMcpTokenForGitHubUser,
  listMcpTokensForGitHubUser,
  readGitHubSession,
  revokeMcpTokenForGitHubUser,
} from "@/lib/auth-github";

const CreateTokenSchema = z.object({
  name: z.string().trim().min(1).max(60),
});

export async function GET(request: NextRequest) {
  const session = await readGitHubSession(request);
  if (!session) {
    return NextResponse.json({ error: "请先使用 GitHub 登录" }, { status: 401 });
  }
  const tokens = await listMcpTokensForGitHubUser(session.githubId);
  return NextResponse.json({ tokens });
}

export async function POST(request: NextRequest) {
  const session = await readGitHubSession(request);
  if (!session) {
    return NextResponse.json({ error: "请先使用 GitHub 登录" }, { status: 401 });
  }

  const body = await request.json().catch(() => null);
  const parsed = CreateTokenSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { error: "请填写有效的 Token 名称（1-60 字符）" },
      { status: 400 },
    );
  }

  const result = await createMcpTokenForGitHubUser(
    session.githubId,
    parsed.data.name,
  );
  if (!result.ok) {
    return NextResponse.json({ error: result.error }, { status: result.status });
  }
  return NextResponse.json({ token: result.token }, { status: 201 });
}

export async function DELETE(request: NextRequest) {
  const session = await readGitHubSession(request);
  if (!session) {
    return NextResponse.json({ error: "请先使用 GitHub 登录" }, { status: 401 });
  }
  const tokenId = request.nextUrl.searchParams.get("id")?.trim() ?? "";
  if (!/^[0-9a-f-]{36}$/i.test(tokenId)) {
    return NextResponse.json({ error: "Token ID 无效" }, { status: 400 });
  }

  const ok = await revokeMcpTokenForGitHubUser(session.githubId, tokenId);
  if (!ok) {
    return NextResponse.json({ error: "Token 不存在或已撤销" }, { status: 404 });
  }
  return NextResponse.json({ ok: true, token_id: tokenId });
}
