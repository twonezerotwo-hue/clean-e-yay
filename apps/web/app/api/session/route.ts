import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE, SESSION_DAYS, remoteGateSecret, signSession, tokenMatches } from "@/lib/session";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const noStore = { "cache-control": "no-store" };
const API = process.env.API_PROXY_TARGET ?? "http://127.0.0.1:9000";

type MfaGate = "ok" | "code_required" | "wrong" | "locked" | "unavailable";

/** İki adımlı giriş (op_access): kurulu değilse geçer; kuruluysa kod API'de doğrulanır.
 *  API'ye ulaşılamazsa giriş açılmaz (kurulu olup olmadığı bilinemez). */
async function mfaGate(code: string, secret: string): Promise<MfaGate> {
  try {
    const st = await fetch(`${API}/api/v1/system/mfa`, { cache: "no-store" });
    if (!st.ok) return "unavailable";
    const { enrolled } = (await st.json()) as { enrolled?: boolean };
    if (!enrolled) return "ok";
    if (!code) return "code_required";
    const res = await fetch(`${API}/api/v1/system/mfa/verify`, {
      method: "POST",
      cache: "no-store",
      headers: { "content-type": "application/json", authorization: `Bearer ${secret}` },
      body: JSON.stringify({ code }),
    });
    if (!res.ok) return "unavailable";
    const { result } = (await res.json()) as { result?: string };
    return result === "ok" || result === "not_enrolled" ? "ok" : result === "locked" ? "locked" : "wrong";
  } catch {
    return "unavailable";
  }
}

/** Uzaktan giriş (op_access): doğru yazma anahtarı → 30 günlük oturum çerezi. */
export async function POST(request: NextRequest) {
  const secret = remoteGateSecret();
  if (!secret) return NextResponse.json({ detail: "not available" }, { status: 404, headers: noStore });
  let given = "";
  let code = "";
  try {
    const body = (await request.json()) as { token?: unknown; code?: unknown };
    given = typeof body.token === "string" ? body.token.trim() : "";
    code = typeof body.code === "string" ? body.code.trim() : "";
  } catch {
    given = "";
  }
  if (!given || !(await tokenMatches(given, secret))) {
    await new Promise((resolve) => setTimeout(resolve, 600)); // deneme-yanılmayı yavaşlat
    return NextResponse.json({ detail: "wrong key" }, { status: 401, headers: noStore });
  }
  const gate = await mfaGate(code, secret);
  if (gate !== "ok") {
    if (gate === "wrong") await new Promise((resolve) => setTimeout(resolve, 600));
    const status = gate === "locked" ? 429 : gate === "unavailable" ? 503 : 401;
    return NextResponse.json({ detail: gate === "code_required" ? "code required" : gate }, { status, headers: noStore });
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
