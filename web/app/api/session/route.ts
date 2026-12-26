import { NextRequest, NextResponse } from "next/server";
import {
  apiBase,
  clearSessionToken,
  internalHeaders,
  readSessionToken,
  setSessionToken,
} from "@/lib/session-server";

type LoginBody = {
  email: string;
  password: string;
  otp_code?: string;
};

export async function POST(request: NextRequest) {
  const body = (await request.json()) as LoginBody;
  const res = await fetch(`${apiBase()}/api/auth/login`, {
    method: "POST",
    headers: internalHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    return NextResponse.json(data, { status: res.status });
  }
  if (data.requires_2fa && !data.token) {
    return NextResponse.json(data);
  }
  if (!data.token) {
    return NextResponse.json({ detail: "登录失败" }, { status: 401 });
  }
  await setSessionToken(data.token);
  return NextResponse.json(data);
}

export async function GET() {
  // 未登录返回 200 + authenticated=false：浏览器对 401 fetch 会在 console 打
  // "Failed to load resource"，首页此前唯一的 console error 即来自这里。
  // 客户端 api.restoreSession 会识别 authenticated=false 并抛错，调用方语义不变。
  const token = await readSessionToken();
  if (!token) {
    return NextResponse.json({ authenticated: false });
  }
  const res = await fetch(`${apiBase()}/api/auth/me`, {
    headers: internalHeaders({ Authorization: `Bearer ${token}` }),
  });
  const profile = await res.json().catch(() => ({}));
  if (!res.ok) {
    await clearSessionToken();
    if (res.status === 401 || res.status === 403) {
      return NextResponse.json({ authenticated: false });
    }
    return NextResponse.json(profile, { status: res.status });
  }
  return NextResponse.json({ ...profile, token, authenticated: true });
}

export async function DELETE() {
  await clearSessionToken();
  return NextResponse.json({ ok: true });
}