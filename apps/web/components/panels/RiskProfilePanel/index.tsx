"use client";

import { useEffect, useState } from "react";

import { PanelFrame } from "@/components/shell/PanelFrame";
import { PanelHeader } from "@/components/shell/PanelHeader";
import { LoadingState } from "@/components/shell/LoadingState";
import { useRiskProfile, useUpdateRiskProfile } from "@/lib/queries/hooks";
import type { RiskLimits, RiskProfileUpdate } from "@/types/owner-views";

// Risk tercihleri ve izleme listesi (ui_onboard). Owner kendi günlük zarar, düşüş ve
// açık pozisyon sınırını, yasak varlıklarını ve izleme listesini yazar. Sınırlar YALNIZ
// sıkılaşır: genel RiskGate sınırından gevşek değer backend'de 422 ile reddedilir
// (Iron Law 2). Etkin sınır = genel ile profilin küçüğü (backend hesaplar).

type LimitKey = keyof RiskLimits;

const LIMITS: { key: LimitKey; label: string; ratio: boolean }[] = [
  { key: "max_daily_loss_pct", label: "Günlük zarar sınırı", ratio: true },
  { key: "max_drawdown_pct", label: "En büyük düşüş", ratio: true },
  { key: "max_open_positions", label: "Açık pozisyon", ratio: false },
];

// Oran ↔ yüzde metni (gösterim dönüşümü; karar hesabı değil).
function toText(v: number | null | undefined, ratio: boolean): string {
  if (v == null) return "";
  return ratio ? String(Number((v * 100).toFixed(3))) : String(v);
}

function fromText(text: string, ratio: boolean): number | null | "error" {
  const t = text.trim().replace(",", ".").replace("%", "");
  if (!t) return null;
  const n = Number(t);
  if (!Number.isFinite(n) || n <= 0) return "error";
  return ratio ? n / 100 : Math.round(n);
}

function shown(v: number | null | undefined, ratio: boolean): string {
  return v == null ? "—" : ratio ? `%${toText(v, true)}` : String(v);
}

function listText(items?: string[]): string {
  return (items ?? []).join(", ");
}

function parseList(text: string): string[] {
  return text
    .split(/[\s,;]+/)
    .map((s) => s.trim().toUpperCase())
    .filter(Boolean);
}

export function RiskProfilePanel() {
  const { data, isLoading } = useRiskProfile();
  const save = useUpdateRiskProfile();
  const [drafts, setDrafts] = useState<Record<LimitKey, string>>({
    max_daily_loss_pct: "",
    max_drawdown_pct: "",
    max_open_positions: "",
  });
  const [banned, setBanned] = useState("");
  const [watch, setWatch] = useState("");
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (!data) return;
    setDrafts({
      max_daily_loss_pct: toText(data.profile.max_daily_loss_pct, true),
      max_drawdown_pct: toText(data.profile.max_drawdown_pct, true),
      max_open_positions: toText(data.profile.max_open_positions, false),
    });
    setBanned(listText(data.profile.banned_symbols));
    setWatch(listText(data.profile.watchlist));
  }, [data]);

  if (isLoading || !data) {
    return (
      <PanelFrame id="risk_profile">
        <PanelHeader title="Risk Tercihlerim" />
        <LoadingState />
      </PanelFrame>
    );
  }

  const submit = () => {
    const body: RiskProfileUpdate = { banned_symbols: parseList(banned), watchlist: parseList(watch) };
    for (const { key, ratio, label } of LIMITS) {
      const v = fromText(drafts[key], ratio);
      if (v === "error") {
        setMessage({ ok: false, text: `${label}: pozitif bir sayı girin.` });
        return;
      }
      body[key] = v;
    }
    save.mutate(body, {
      onSuccess: () => setMessage({ ok: true, text: "Kaydedildi. RiskGate bir sonraki turdan itibaren bu sınırları kullanır." }),
      onError: (err) => setMessage({ ok: false, text: err instanceof Error ? err.message : "Kaydedilemedi." }),
    });
  };

  return (
    <PanelFrame id="risk_profile">
      <PanelHeader
        title="Risk Tercihlerim"
        subtitle="Kendi sınırların, yasak varlıkların ve izleme listen · yalnız sıkılaştırır"
        actions={
          <span className="rounded px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide text-amber-300 bg-amber-400/15">
            owner
          </span>
        }
      />

      <div className="grid gap-2 sm:grid-cols-3">
        {LIMITS.map(({ key, label, ratio }) => (
          <label key={key} className="rounded border border-white/10 bg-white/[0.02] px-2 py-2">
            <span className="block text-[10px] uppercase tracking-wide text-white/45">{label}</span>
            <span className="mt-1 flex items-center gap-1">
              {ratio ? <span className="text-[11px] text-white/45">%</span> : null}
              <input
                inputMode="decimal"
                value={drafts[key]}
                onChange={(e) => setDrafts((d) => ({ ...d, [key]: e.target.value }))}
                placeholder={toText(data.global[key], ratio)}
                className="w-full rounded border border-white/12 bg-black/30 px-1.5 py-1 font-mono text-[12px] text-white/85 placeholder:text-white/25 focus:border-accent-cyan/50 focus:outline-none"
              />
            </span>
            <span className="mt-1 block text-[10px] text-white/40">
              genel {shown(data.global[key], ratio)} · etkin{" "}
              <span className="text-accent-cyan">{shown(data.effective[key], ratio)}</span>
            </span>
          </label>
        ))}
      </div>

      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        <label className="block">
          <span className="text-[10px] uppercase tracking-wide text-white/45">Yasak varlıklar</span>
          <input
            value={banned}
            onChange={(e) => setBanned(e.target.value)}
            placeholder="ör. DODOUSD, NVDA"
            className="mt-1 w-full rounded border border-white/12 bg-black/30 px-2 py-1 font-mono text-[11px] text-white/85 placeholder:text-white/25 focus:border-accent-cyan/50 focus:outline-none"
          />
          <span className="mt-0.5 block text-[10px] text-white/35">Hiçbir yoldan açılmaz (karar, manuel emir, onay).</span>
        </label>
        <label className="block">
          <span className="text-[10px] uppercase tracking-wide text-white/45">İzleme listesi</span>
          <input
            value={watch}
            onChange={(e) => setWatch(e.target.value)}
            placeholder="ör. BTCUSD, XAUUSD"
            className="mt-1 w-full rounded border border-white/12 bg-black/30 px-2 py-1 font-mono text-[11px] text-white/85 placeholder:text-white/25 focus:border-accent-cyan/50 focus:outline-none"
          />
          <span className="mt-0.5 block text-[10px] text-white/35">Yalnız gösterim; karara etki etmez.</span>
        </label>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={save.isPending}
          onClick={submit}
          className="min-h-8 rounded-lg border border-accent-cyan/55 bg-accent-cyan/15 px-3 text-[10px] font-bold uppercase tracking-[0.11em] text-accent-cyan hover:bg-accent-cyan/25 disabled:opacity-50"
        >
          {save.isPending ? "Kaydediliyor…" : "Kaydet"}
        </button>
        <span className="text-[10px] text-white/40">
          Boş alan = genel sınır. {data.profile.updated_at ? `Son değişiklik ${data.profile.updated_at.slice(0, 16).replace("T", " ")}` : "Henüz profil yok."}
        </span>
      </div>
      {message ? (
        <p aria-live="polite" className={`mt-2 text-[11px] ${message.ok ? "text-signal-up" : "text-amber-200"}`}>
          {message.text}
        </p>
      ) : null}
    </PanelFrame>
  );
}
