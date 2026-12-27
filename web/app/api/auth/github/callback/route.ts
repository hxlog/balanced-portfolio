import { NextRequest, NextResponse } from "next/server";
import {
  applyNoStore,
  attachGitHubSessionCookie,
  clearGitHubOAuthCookies,
  exchangeGitHubOAuthCode,
  fetchGitHubProfileAndEvents,
  GITHUB_PKCE_COOKIE,
  GITHUB_STATE_COOKIE,
  getGitHubOAuthConfig,
  resolveSiteOrigin,
  signGitHubSessionCookie,
  upsertGitHubUserRecord,
  verifyOAuthPkceCookie,
  verifyOAuthState,
} from "@/lib/auth-github";

function errorRedirect(origin: string, code: string): NextResponse {
  const url = new URL("/mcp", origin);
  url.searchParams.set("oauth_error", code);
  const res = NextResponse.redirect(url);
  clearGitHubOAuthCookies(res);
  return applyNoStore(res);
}

export async function GET(request: NextRequest) {
  const origin = resolveSiteOrigin(request);
  const cfg = getGitHubOAuthConfig();
  if (!cfg.configured) {
    return errorRedirect(origin, "config_missing");
  }

  const params = request.nextUrl.searchParams;
  const code = params.get("code");
  const stateParam = params.get("state");
  const stateCookie = request.cookies.get(GITHUB_STATE_COOKIE)?.value;
  const pkceCookie = request.cookies.get(GITHUB_PKCE_COOKIE)?.value;

  const stateCheck = await verifyOAuthState(stateCookie, stateParam);
  if (!stateCheck.valid || !stateCheck.codeChallenge || !code) {
    return errorRedirect(origin, "state_invalid");
  }

  const pkceCheck = await verifyOAuthPkceCookie(
    pkceCookie,
    stateParam ?? "",
    stateCheck.codeChallenge,
  );
  if (!pkceCheck.valid || !pkceCheck.codeVerifier) {
    return errorRedirect(origin, "state_invalid");
  }

  try {
    const redirectUri = `${origin}/api/auth/github/callback`;
    const accessToken = await exchangeGitHubOAuthCode(
      code,
      redirectUri,
      pkceCheck.codeVerifier,
    );
    const profile = await fetchGitHubProfileAndEvents(accessToken);
    await upsertGitHubUserRecord(profile);

    if (profile.accountType && profile.accountType !== "User") {
      return errorRedirect(origin, "account_type");
    }

    const sessionCookie = await signGitHubSessionCookie(
      profile.githubId,
      profile.login,
    );

    const targetUrl = new URL(stateCheck.returnTo, origin);
    if (targetUrl.origin !== origin) {
      return errorRedirect(origin, "state_invalid");
    }
    if (!profile.eligibility.eligible) {
      targetUrl.searchParams.set("eligible", "0");
    }

    const res = NextResponse.redirect(targetUrl);
    clearGitHubOAuthCookies(res);
    attachGitHubSessionCookie(res, sessionCookie);
    return applyNoStore(res);
  } catch {
    return errorRedirect(origin, "oauth_failed");
  }
}
