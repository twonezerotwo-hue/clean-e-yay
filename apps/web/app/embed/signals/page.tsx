"use client";

// ui_b2b — gömülebilir sinyal bileşeni (iframe). Kiracının "embed" planlı anahtarı `?t=` ile
// gelir (yalnız sinyal kapsamı, dakika ve gün sınırlı; sahibin verisine erişemez). Dil `?lang=tr|en`.
// Sayılar backend'den (/api/b2b/v1/signals); lisansı başkalarına gösterime izin vermeyen
// kaynaktan türeyen sinyal "lisans bekliyor" olarak görünür, yön verilmez.

import { useEffect, useState } from "react";

type Signal = {
  symbol: string; timeframe: string; status: "ok" | "license_pending"; reason?: string;
  direction_label?: string; direction?: string; score?: number; action_label?: string;
};
type View = { status: string; signals: Signal[]; note?: string; generated_at?: string };

const T = {
  tr: { title: "Sinyaller", loading: "Yükleniyor…", error: "Sinyal alınamadı", pending: "lisans bekliyor", empty: "Sinyal yok" },
  en: { title: "Signals", loading: "Loading…", error: "Could not load signals", pending: "licence pending", empty: "No signals" },
};

export default function EmbedSignals() {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lang, setLang] = useState<"tr" | "en">("tr");

  useEffect(() => {
    const qs = new URLSearchParams(window.location.search);
    const l = qs.get("lang") === "en" ? "en" : "tr";
    setLang(l);
    const key = qs.get("t") ?? "";
    fetch(`/api/b2b/v1/signals?lang=${l}`, { headers: { "x-api-key": key } })
      .then(async (r) => {
        if (!r.ok) throw new Error(String(r.status));
        setView((await r.json()) as View);
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  const t = T[lang];
  const rows = (view?.signals ?? []).filter((s) => s.timeframe === "1d" || s.timeframe === "4h");
  return (
    <main className="min-h-screen bg-[#0b0d12] p-3 text-[12px] text-white/80">
      <div className="mb-2 flex items-baseline justify-between">
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-white/60">{t.title}</span>
        {view?.generated_at ? (
          <span className="text-[10px] text-white/35">{new Date(view.generated_at).toLocaleString(lang === "tr" ? "tr-TR" : "en-GB")}</span>
        ) : null}
      </div>
      {error ? <div className="text-amber-200">{t.error} ({error})</div> : null}
      {!view && !error ? <div className="text-white/45">{t.loading}</div> : null}
      {view && rows.length === 0 ? <div className="text-white/45">{t.empty}</div> : null}
      <ul className="space-y-1">
        {rows.map((s) => (
          <li key={`${s.symbol}-${s.timeframe}`} className="flex justify-between gap-2 rounded border border-white/10 px-2 py-1">
            <span className="font-mono">{s.symbol} <span className="text-white/40">{s.timeframe}</span></span>
            {s.status === "ok" ? (
              <span className={s.direction === "bullish" ? "text-emerald-300" : s.direction === "bearish" ? "text-rose-300" : "text-white/60"}>
                {s.direction_label} · {s.score?.toFixed(1)} · {s.action_label}
              </span>
            ) : (
              <span className="text-white/40" title={s.reason}>{t.pending}</span>
            )}
          </li>
        ))}
      </ul>
      {view?.note ? <p className="mt-2 text-[10px] text-white/35">{view.note}</p> : null}
    </main>
  );
}
