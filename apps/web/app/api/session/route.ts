import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE, SESSION_DAYS, remoteGateSecret, signSession, tokenMatches } from "@/lib/session";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const noStore = { "cache-control": "no-store" };

/** Uzaktan giriş (op_access): doğru yazma anahtarı → 30 günlük oturum çerezi. */
export async function POST(request: NextRequest) {
  const secret = remoteGateSecret();
  if (!secret) return NextResponse.json({ detail: "not available" }, { status: 404, headers: noStore });
  let given = "";
  try {
    const body = (await request.json()) as { token?: unknown };
    given = typeof body.token === "string" ? body.token.trim() : "";
  } catch {
    given = "";
  }
  if (!given || !(await tokenMatches(given, secret))) {
    await new Promise((resolve) => setTimeout(resolve, 600)); // deneme-yanılmayı yavaşlat
    return NextResponse.json({ detail: "wrong key" }, { status: 401, headers: noStore });
  }
  const res = NextResponse.json({ ok: true }, { headers: noStore });
  res.cookies.set(SESSION_COOKIE, await signSession(secret), {
    httpOnly: true,
    secure: request.nextUrl.protocol === "https:" || request.headers.get("x-forwarded-proto") === "https",
    sameSite: "lax",
    path: "/",
    maxAge: SESSION_DAYS * 86_400,
  });
  return res;
}

/** Çıkış: oturum çerezini siler. */
export function DELETE() {
  const res = NextResponse.json({ ok: true }, { headers: noStore });
  res.cookies.set(SESSION_COOKIE, "", { path: "/", maxAge: 0 });
  return res;
}
