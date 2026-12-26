import { NextRequest, NextResponse } from "next/server";
import {
  createOAuthStateCookieValue,
  GITHUB_STATE_COOKIE,
  getGitHubOAuthConfig,
  resolveSiteOrigin,
} from "@/lib/auth-github";

export async function GET(request: NextRequest) {
  const cfg = getGitHubOAuthConfig();
  if (!cfg.configured) {
    return NextResponse.json(
      {
        error: "服务端尚未配置 GitHub OAuth（BP_GITHUB_CLIENT_ID / BP_GITHUB_CLIENT_SECRET）",
      },
      { status: 503 },
    );
  }

  const returnTo = request.nextUrl.searchParams.get("returnTo") || "/mcp";
  const { state, cookieVal } = await createOAuthStateCookieValue(returnTo);
  const origin = resolveSiteOrigin(request);
  const redirectUri = `${origin}/api/auth/github/callback`;

  const authUrl = new URL("https://github.com/login/oauth/authorize");
  authUrl.searchParams.set("client_id", cfg.clientId);
  authUrl.searchParams.set("redirect_uri", redirectUri);
  authUrl.searchParams.set("scope", "read:user");
  authUrl.searchParams.set("state", state);

  const response = NextResponse.redirect(authUrl);
  response.cookies.set(GITHUB_STATE_COOKIE, cookieVal, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 600,
  });
  return response;
}
