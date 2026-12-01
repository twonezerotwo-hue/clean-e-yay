"use client";

import { useState, type FormEvent } from "react";

// Uzaktan giriş (op_access): telefondan/ngrok'tan panele ilk girişte yazma anahtarı bir
// kez sorulur; doğruysa 30 günlük oturum açılır ve anahtar yazma istekleri için de bu
// tarayıcıda saklanır (ayrıca sorulmaz).
export default function LoginPage() {
  const [token, setToken] = useState("");
  const [code, setCode] = useState("");
  const [needCode, setNeedCode] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!token.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/session", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ token: token.trim(), code: code.trim() }),
      });
      if (!res.ok) {
        const detail = ((await res.json().catch(() => ({}))) as { detail?: string }).detail;
        if (detail === "code required") {
          setNeedCode(true);
          setError("İki adımlı giriş açık: doğrulayıcı uygulamadaki 6 haneli kodu gir.");
        } else if (detail === "wrong") {
          setError("Kod yanlış ya da süresi geçmiş.");
        } else if (res.status === 429) {
          setError("Çok fazla yanlış kod; 5 dakika sonra tekrar dene.");
        } else {
          setError(res.status === 401 ? "Anahtar yanlış." : "Giriş şu an yapılamıyor.");
        }
        return;
      }
      try {
        window.localStorage.setItem("eyay.write_token", token.trim());
      } catch {
        // depolama kapalıysa yazma anahtarı ilk eylemde ayrıca sorulur
      }
      const next = new URLSearchParams(window.location.search).get("next") || "/";
      window.location.replace(next.startsWith("/") ? next : "/");
    } catch {
      setError("Bağlantı kurulamadı.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="grid min-h-screen place-items-center bg-[#02030a] px-4 text-white">
      <form
        onSubmit={submit}
        className="w-full max-w-sm rounded-2xl border border-accent-cyan/25 bg-black/40 p-5 shadow-[0_0_48px_rgba(34,211,238,0.08)]"
      >
        <div className="flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl border border-accent-cyan/35 bg-accent-cyan/10 font-display text-sm text-accent-cyan">
            EY
          </div>
          <div>
            <div className="font-display text-sm text-white/92">E-yAy Brain</div>
            <div className="text-[10px] uppercase tracking-[0.22em] text-white/42">Uzaktan giriş</div>
          </div>
        </div>
        <p className="mt-4 text-xs leading-5 text-white/55">
          Panel bu cihazdan ilk kez açılıyor. Yazma anahtarını gir; 30 gün boyunca tekrar sorulmaz.
        </p>
        <input
          type="password"
          autoComplete="current-password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          aria-label="Yazma anahtarı"
          placeholder="Yazma anahtarı"
          className="mt-3 w-full rounded-lg border border-white/12 bg-black/40 px-3 py-2 text-sm text-white/85 placeholder:text-white/30 focus:border-accent-cyan/50 focus:outline-none"
        />
        {needCode ? (
          <input
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            aria-label="Doğrulama kodu"
            placeholder="6 haneli kod"
            className="mt-2 w-full rounded-lg border border-white/12 bg-black/40 px-3 py-2 text-sm tracking-[0.3em] text-white/85 placeholder:tracking-normal placeholder:text-white/30 focus:border-accent-cyan/50 focus:outline-none"
          />
        ) : null}
        {error ? <p className="mt-2 text-xs text-amber-200" aria-live="polite">{error}</p> : null}
        <button
          type="submit"
          disabled={busy}
          className="mt-3 min-h-10 w-full rounded-lg border border-accent-cyan/55 bg-accent-cyan/15 text-xs font-bold uppercase tracking-[0.14em] text-accent-cyan hover:bg-accent-cyan/25 disabled:opacity-50"
        >
          {busy ? "Kontrol ediliyor…" : "Giriş"}
        </button>
      </form>
    </main>
  );
}
