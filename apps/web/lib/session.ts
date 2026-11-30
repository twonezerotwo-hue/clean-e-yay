// Uzaktan (ngrok/telefon) okuma oturumu (hedef mimari op_access). Çerez değeri
// "<bitiş-saniye>.<HMAC-SHA256(anahtar, 'eyay-session:' + bitiş)>"; anahtarın kendisi
// çerezde durmaz. Web Crypto hem middleware (edge) hem route (node) tarafında var.

export const SESSION_COOKIE = "eyay_session";
export const SESSION_DAYS = 30;

const enc = new TextEncoder();

async function hmac(secret: string, message: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [
    "sign",
  ]);
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  return Array.from(new Uint8Array(sig), (b) => b.toString(16).padStart(2, "0")).join("");
}

function sameText(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export async function signSession(secret: string, nowMs = Date.now()): Promise<string> {
  const exp = Math.floor(nowMs / 1000) + SESSION_DAYS * 86_400;
  return `${exp}.${await hmac(secret, `eyay-session:${exp}`)}`;
}

export async function verifySession(value: string | undefined, secret: string, nowMs = Date.now()): Promise<boolean> {
  if (!value) return false;
  const [expText, sig] = value.split(".");
  const exp = Number(expText);
  if (!Number.isFinite(exp) || exp * 1000 < nowMs || !sig) return false;
  return sameText(sig, await hmac(secret, `eyay-session:${exp}`));
}

/** Anahtar karşılaştırması: iki tarafın HMAC'i eşit uzunlukta karşılaştırılır (zamanlama sızmaz). */
export async function tokenMatches(given: string, secret: string): Promise<boolean> {
  return sameText(await hmac(secret, `eyay-login:${given}`), await hmac(secret, `eyay-login:${secret}`));
}

const LOCAL_HOSTS = new Set(["localhost:4000", "127.0.0.1:4000"]);
const LOOPBACK = new Set(["127.0.0.1", "::1", "::ffff:127.0.0.1"]);

/** İstek bu bilgisayardan mı (yerel panel)? ngrok Host'u ve dış X-Forwarded-For uzak sayılır. */
export function isLocalRequest(headers: Headers): boolean {
  const host = (headers.get("host") ?? "").toLowerCase();
  const forwarded = (headers.get("x-forwarded-for") ?? "")
    .split(",")
    .map((ip) => ip.trim())
    .filter(Boolean);
  return LOCAL_HOSTS.has(host) && forwarded.every((ip) => LOOPBACK.has(ip));
}

/** Kapı yalnız tünelli yerel kurulumda ve anahtar tanımlıyken çalışır (AWS'te değişiklik yok). */
export function remoteGateSecret(): string | null {
  if (process.env.WEB_LOCAL_WRITE_AUTH !== "1") return null;
  const token = process.env.API_AUTH_TOKEN?.trim();
  return token ? token : null;
}
