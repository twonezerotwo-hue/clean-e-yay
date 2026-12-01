"use client";

import { useEffect, useState, type FormEvent } from "react";

import { api } from "@/lib/api/client";
import type { MfaStatus } from "@/types/generated/api";

// İki adımlı giriş kurulumu (op_access, owner kararı 1 Aralık 2026). Anahtar doğrulayıcı
// uygulamaya (Google Authenticator, Aegis, 1Password vb.) eklenir, ilk kod doğrulanınca
// telefondan/ngrok'tan girişte yazma anahtarına ek olarak kod istenir. Kurulana kadar
// hiçbir şey değişmez.
export default function SecurityPage() {
  const [status, setStatus] = useState<MfaStatus | null>(null);
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [code, setCode] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.mfaStatus().then(setStatus).catch(() => setMsg("Durum okunamadı."));
  }, []);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
    } catch {
      setMsg("İşlem yapılamadı; kodu kontrol et.");
    } finally {
      setBusy(false);
    }
  };

  const start = () =>
    run(async () => {
      setSetup(await api.mfaEnroll());
    });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (code.length !== 6) return;
    void run(async () => {
      if (status?.enrolled) {
        const out = await api.mfaDisable(code);
        setStatus({ enrolled: Boolean(out.enrolled), pending: Boolean(out.pending) });
        setMsg(out.result === "ok" ? "İki adımlı giriş kapatıldı." : out.result === "locked" ? "Çok fazla yanlış kod; 5 dakika bekle." : "Kod yanlış.");
      } else {
        setStatus(await api.mfaConfirm(code));
        setSetup(null);
        setMsg("İki adımlı giriş açıldı. Uzaktan girişte kod sorulacak.");
      }
      setCode("");
    });
  };

  const box = "w-full max-w-md rounded-2xl border border-accent-cyan/25 bg-black/40 p-5";
  return (
    <main className="grid min-h-screen place-items-center bg-[#02030a] px-4 text-white">
      <div className={box}>
        <div className="font-display text-sm text-white/92">İki adımlı giriş</div>
        <p className="mt-2 text-xs leading-5 text-white/55">
          Telefondan ya da ngrok adresinden girişte yazma anahtarına ek olarak doğrulayıcı uygulamanın 6 haneli kodu
          sorulur. Bu bilgisayardan giriş etkilenmez.
        </p>
        <p className="mt-3 text-xs text-white/70">
          Durum:{" "}
          <span className="text-accent-cyan">
            {status == null ? "…" : status.enrolled ? "açık" : setup || status.pending ? "kurulum bekliyor" : "kapalı"}
          </span>
        </p>
        {!status?.enrolled && !setup ? (
          <button
            type="button"
            disabled={busy || status == null}
            onClick={() => void start()}
            className="mt-3 min-h-10 w-full rounded-lg border border-accent-cyan/55 bg-accent-cyan/15 text-xs font-bold uppercase tracking-[0.14em] text-accent-cyan hover:bg-accent-cyan/25 disabled:opacity-50"
          >
            Kur
          </button>
        ) : null}
        {setup ? (
          <div className="mt-3 space-y-2 text-xs text-white/70">
            <p>Doğrulayıcı uygulamada &quot;anahtarla ekle&quot; seç ve şu anahtarı gir (zaman tabanlı):</p>
            <code className="block break-all rounded-lg border border-white/12 bg-black/50 px-3 py-2 font-mono text-sm tracking-[0.12em] text-white/90">
              {setup.secret.match(/.{1,4}/g)?.join(" ")}
            </code>
            <p>
              Telefonda bu sayfayı açtıysan{" "}
              <a className="text-accent-cyan underline" href={setup.otpauth_uri}>
                uygulamada aç
              </a>
              . Sonra uygulamanın gösterdiği kodu aşağıya yaz.
            </p>
          </div>
        ) : null}
        {setup || status?.enrolled ? (
          <form onSubmit={submit} className="mt-3 flex gap-2">
            <input
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
              aria-label="Doğrulama kodu"
              placeholder="6 haneli kod"
              className="min-w-0 flex-1 rounded-lg border border-white/12 bg-black/40 px-3 py-2 text-sm tracking-[0.3em] text-white/85 placeholder:tracking-normal placeholder:text-white/30 focus:border-accent-cyan/50 focus:outline-none"
            />
            <button
              type="submit"
              disabled={busy || code.length !== 6}
              className="rounded-lg border border-accent-cyan/55 bg-accent-cyan/15 px-3 text-xs font-bold uppercase tracking-[0.14em] text-accent-cyan disabled:opacity-50"
            >
              {status?.enrolled ? "Kapat" : "Doğrula"}
            </button>
          </form>
        ) : null}
        {msg ? <p className="mt-2 text-xs text-amber-200" aria-live="polite">{msg}</p> : null}
      </div>
    </main>
  );
}
