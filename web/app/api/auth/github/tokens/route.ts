import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import {
  applyNoStore,
  createMcpTokenForGitHubUser,
  listMcpTokensForGitHubUser,
  readGitHubSession,
  revokeMcpTokenForGitHubUser,
  validateMutationOrigin,
} from "@/lib/auth-github";

const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const CreateTokenSchema = z.object({
  name: z
    .string()
    .trim()
    .min(1)
    .max(60)
    .regex(/^[^\u0000-\u001f\u007f]+$/, "Token 名称包含非法字符"),
});

function noStoreJson(body: unknown, status = 200): NextResponse {
  const res = NextResponse.json(body, { status });
  res.headers.set("Vary", "Cookie");
  return applyNoStore(res);
}

export async function GET(request: NextRequest) {
  try {
    const session = await readGitHubSession(request);
    if (!session) {
      return noStoreJson({ error: "请先使用 GitHub 登录" }, 401);
    }
    const tokens = await listMcpTokensForGitHubUser(session.githubId);
    return noStoreJson({ tokens });
  } catch {
    return noStoreJson({ error: "服务暂时不可用，请稍后重试" }, 503);
  }
}

export async function POST(request: NextRequest) {
  const originCheck = validateMutationOrigin(request);
  if (!originCheck.ok) {
    return noStoreJson({ error: "同源校验失败" }, 403);
  }

  const session = await readGitHubSession(request);
  if (!session) {
    return noStoreJson({ error: "请先使用 GitHub 登录" }, 401);
  }

  const body = await request.json().catch(() => null);
  const parsed = CreateTokenSchema.safeParse(body);
  if (!parsed.success) {
    return noStoreJson({ error: "请填写有效的 Token 名称（1-60 字符）" }, 400);
  }

  try {
    const result = await createMcpTokenForGitHubUser(
      session.githubId,
      parsed.data.name,
    );
    if (!result.ok) {
      return noStoreJson({ error: result.error }, result.status);
    }
    return noStoreJson({ token: result.token }, 201);
  } catch {
    return noStoreJson({ error: "创建 MCP Token 失败，请稍后重试" }, 503);
  }
}

export async function DELETE(request: NextRequest) {
  const originCheck = validateMutationOrigin(request);
  if (!originCheck.ok) {
    return noStoreJson({ error: "同源校验失败" }, 403);
  }

  const session = await readGitHubSession(request);
  if (!session) {
    return noStoreJson({ error: "请先使用 GitHub 登录" }, 401);
  }

  const tokenId = request.nextUrl.searchParams.get("id")?.trim() ?? "";
  if (!UUID_RE.test(tokenId)) {
    return noStoreJson({ error: "Token ID 无效" }, 400);
  }

  try {
    const ok = await revokeMcpTokenForGitHubUser(session.githubId, tokenId);
    if (!ok) {
      return noStoreJson({ error: "Token 不存在或已撤销" }, 404);
    }
    return noStoreJson({ ok: true, token_id: tokenId });
  } catch {
    return noStoreJson({ error: "撤销 Token 失败，请稍后重试" }, 503);
  }
}
