import { NextRequest, NextResponse } from "next/server";
import {
  applyNoStore,
  attachGitHubOAuthCookies,
  createOAuthStateCookieValue,
  getGitHubOAuthConfig,
  resolveSiteOrigin,
  sanitizeReturnTo,
} from "@/lib/auth-github";

export async function GET(request: NextRequest) {
  const cfg = getGitHubOAuthConfig();
  if (!cfg.configured) {
    return applyNoStore(
      NextResponse.json({ error: "GitHub 登录暂未配置" }, { status: 503 }),
    );
  }

  const returnTo = sanitizeReturnTo(request.nextUrl.searchParams.get("returnTo"));

  let stateData: Awaited<ReturnType<typeof createOAuthStateCookieValue>>;
  try {
    stateData = await createOAuthStateCookieValue(returnTo);
  } catch {
    return applyNoStore(
      NextResponse.json({ error: "登录服务暂不可用" }, { status: 503 }),
    );
  }

  const origin = resolveSiteOrigin(request);
  const redirectUri = `${origin}/api/auth/github/callback`;

  const authUrl = new URL("https://github.com/login/oauth/authorize");
  authUrl.searchParams.set("client_id", cfg.clientId);
  authUrl.searchParams.set("redirect_uri", redirectUri);
  authUrl.searchParams.set("scope", "read:user");
  authUrl.searchParams.set("state", stateData.state);
  authUrl.searchParams.set("code_challenge", stateData.codeChallenge);
  authUrl.searchParams.set("code_challenge_method", "S256");

  const response = NextResponse.redirect(authUrl);
  attachGitHubOAuthCookies(
    response,
    stateData.cookieVal,
    stateData.pkceCookieVal,
  );
  return applyNoStore(response);
}
