import { NextRequest, NextResponse } from "next/server";
import {
  clearGitHubSessionCookie,
  getGitHubOAuthConfig,
  getGitHubUserOverview,
  readGitHubSession,
} from "@/lib/auth-github";

export async function GET(request: NextRequest) {
  const { configured } = getGitHubOAuthConfig();
  const session = await readGitHubSession(request);
  if (!session) {
    return NextResponse.json({
      authenticated: false,
      configured,
      user: null,
      quota: null,
      tokens: [],
    });
  }

  const overview = await getGitHubUserOverview(session.githubId);
  if (!overview) {
    const res = NextResponse.json({
      authenticated: false,
      configured,
      user: null,
      quota: null,
      tokens: [],
    });
    clearGitHubSessionCookie(res);
    return res;
  }

  return NextResponse.json({
    authenticated: true,
    configured,
    ...overview,
  });
}

export async function DELETE() {
  const res = NextResponse.json({ ok: true });
  clearGitHubSessionCookie(res);
  return res;
}
