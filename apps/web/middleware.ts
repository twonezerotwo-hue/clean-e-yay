import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE, isLocalRequest, remoteGateSecret, verifySession } from "@/lib/session";

// op_access: ngrok tüneli paneli internete açıyor; yazmalar anahtarla korunuyordu ama
// okumalar (defter, kararlar, bildirimler) URL'yi bilen herkese açıktı. Artık uzaktan
// gelen her istek bir kez anahtarla giriş ister (30 günlük çerez). Bu bilgisayardan
// gelen istek ve AWS (WEB_LOCAL_WRITE_AUTH yok) etkilenmez.

// B2B (ui_b2b): kiracı uçları ve gömülü bileşen oturum değil kiracı anahtarıyla doğrulanır.
const OPEN_PATHS = [/^\/login(\/|$)/, /^\/api\/session$/, /^\/icons\//, /^\/favicon/, /^\/sw\.js$/,
  /^\/api\/b2b\/v1\//, /^\/embed\//];

export async function middleware(request: NextRequest) {
  const secret = remoteGateSecret();
  const path = request.nextUrl.pathname;
  if (!secret || isLocalRequest(request.headers) || OPEN_PATHS.some((rx) => rx.test(path))) {
    return NextResponse.next();
  }
  if (await verifySession(request.cookies.get(SESSION_COOKIE)?.value, secret)) {
    return NextResponse.next();
  }
  if (path.startsWith("/api/")) {
    return NextResponse.json({ detail: "login required" }, { status: 401, headers: { "cache-control": "no-store" } });
  }
  // Sunucu kendini localhost sanır; yönlendirme isteğin geldiği adrese (ngrok) yapılır.
  const host = request.headers.get("x-forwarded-host") ?? request.headers.get("host") ?? request.nextUrl.host;
  const proto = request.headers.get("x-forwarded-proto") ?? request.nextUrl.protocol.replace(":", "");
  const next = encodeURIComponent(path + request.nextUrl.search);
  return NextResponse.redirect(new URL(`/login?next=${next}`, `${proto}://${host}`));
}

export const config = {
  matcher: ["/((?!_next/static|_next/image).*)"],
};
