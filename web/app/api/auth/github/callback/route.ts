import { NextRequest, NextResponse } from "next/server";
import {
  attachGitHubSessionCookie,
  exchangeGitHubOAuthCode,
  fetchGitHubProfileAndEvents,
  GITHUB_STATE_COOKIE,
  resolveSiteOrigin,
  signGitHubSessionCookie,
  upsertGitHubUserRecord,
  verifyOAuthState,
} from "@/lib/auth-github";

export async function GET(request: NextRequest) {
  const sp = request.nextUrl.searchParams;
  const code = sp.get("code");
  const stateParam = sp.get("state");
  const origin = resolveSiteOrigin(request);

  const stateCheck = await verifyOAuthState(
    request.cookies.get(GITHUB_STATE_COOKIE)?.value,
    stateParam,
  );
  if (!stateCheck.valid || !code) {
    const errUrl = new URL("/mcp", origin);
    errUrl.searchParams.set("oauth_error", "state_invalid");
    const res = NextResponse.redirect(errUrl);
    res.cookies.delete(GITHUB_STATE_COOKIE);
    return res;
  }

  try {
    const redirectUri = `${origin}/api/auth/github/callback`;
    const accessToken = await exchangeGitHubOAuthCode(code, redirectUri);
    const profile = await fetchGitHubProfileAndEvents(accessToken);
    await upsertGitHubUserRecord(profile);

    const sessionCookie = await signGitHubSessionCookie(
      profile.githubId,
      profile.login,
    );
    const targetUrl = new URL(stateCheck.returnTo, origin);
    if (!profile.eligibility.eligible) {
      targetUrl.searchParams.set("eligible", "0");
    }
    const res = NextResponse.redirect(targetUrl);
    res.cookies.delete(GITHUB_STATE_COOKIE);
    attachGitHubSessionCookie(res, sessionCookie);
    return res;
  } catch (err) {
    const errUrl = new URL("/mcp", origin);
    errUrl.searchParams.set(
      "oauth_error",
      err instanceof Error ? err.message : "oauth_failed",
    );
    const res = NextResponse.redirect(errUrl);
    res.cookies.delete(GITHUB_STATE_COOKIE);
    return res;
  }
}
