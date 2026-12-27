import { NextRequest, NextResponse } from "next/server";
import {
  applyNoStore,
  clearGitHubSessionCookie,
  getGitHubOAuthConfig,
  getGitHubUserOverview,
  readGitHubSession,
  validateMutationOrigin,
} from "@/lib/auth-github";

function noStoreJson(body: unknown, status = 200): NextResponse {
  const res = NextResponse.json(body, { status });
  res.headers.set("Vary", "Cookie");
  return applyNoStore(res);
}

export async function GET(request: NextRequest) {
  const { configured } = getGitHubOAuthConfig();
  try {
    const session = await readGitHubSession(request);
    if (!session) {
      return noStoreJson({
        authenticated: false,
        configured,
        user: null,
        session: null,
        quota: null,
        usage: null,
        tokens: [],
      });
    }

    const overview = await getGitHubUserOverview(session.githubId);
    if (!overview) {
      const res = noStoreJson({
        authenticated: false,
        configured,
        user: null,
        session: null,
        quota: null,
        usage: null,
        tokens: [],
      });
      clearGitHubSessionCookie(res);
      return res;
    }

    return noStoreJson({
      authenticated: true,
      configured,
      ...overview,
      session: {
        github_id: session.githubId,
        login: session.login,
        exp: session.exp,
        issued_at: session.issuedAt ?? null,
        session_id: session.sessionId ?? null,
        verified: true,
        signed: true,
      },
    });
  } catch {
    return noStoreJson(
      { error: "服务暂时不可用，请稍后重试" },
      503,
    );
  }
}

export async function DELETE(request: NextRequest) {
  const originCheck = validateMutationOrigin(request);
  if (!originCheck.ok) {
    return noStoreJson({ error: "同源校验失败" }, 403);
  }

  const res = noStoreJson({ ok: true });
  clearGitHubSessionCookie(res);
  return res;
}
