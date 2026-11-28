"use client";

import { PanelFrame } from "@/components/shell/PanelFrame";
import { PanelHeader } from "@/components/shell/PanelHeader";
import { LoadingState } from "@/components/shell/LoadingState";
import { useTfScoringRace } from "@/lib/queries/hooks";
import type { TfScoringRaceDesign, TfScoringRaceView } from "@/types/uncontracted";

// Teknik oy yarışı: v4 (owner formülü) 31 Ekim 2026'dan beri gölgede; canlı teknik oy
// zemin motorudur. Her yön çağrısı gerçekleşen ileri-getiriyle puanlanır ve canlı oy,
// hep yukarı, hep aşağı ve plaseboyla yan yana kıyaslanır. v4'ü canlıya almak owner
// kararı. Frontend HESAP YAPMAZ; otomatik aksiyon YOK.

const DESIGN_LABEL: Record<string, string> = {
  live: "Canlı oy (zemin)",
  v4: "v4 (gölge)",
  backup: "Yedek motor",
  baseline: "Hep yukarı",
  always_down: "Hep aşağı",
  placebo: "Plasebo",
};
const DESIGN_ORDER = ["live", "v4", "backup", "baseline", "always_down", "placebo"];

const VERDICT: Record<string, { label: string; cls: string }> = {
  COLLECTING: { label: "kanıt biriktiriyor", cls: "bg-white/5 text-white/40" },
  V4_AHEAD: { label: "v4 canlıdan iyi", cls: "bg-signal-up/20 text-signal-up" },
  V4_BEHIND: { label: "v4 canlıdan kötü", cls: "bg-signal-down/20 text-signal-down" },
  NO_DIFFERENCE: { label: "fark yok", cls: "bg-white/10 text-white/60" },
};

function fmtPct(v?: number | null): string {
  if (v == null) return "—";
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function fmtRate(v?: number | null): string {
  return v == null ? "—" : `%${Math.round(v * 100)}`;
}

function DesignRow({ name, d, best }: { name: string; d: TfScoringRaceDesign; best: boolean }) {
  return (
    <div
      className={`flex items-center justify-between gap-2 rounded border px-2 py-1 ${
        best ? "border-signal-up/40 bg-signal-up/10" : "border-white/10 bg-black/20"
      }`}
    >
      <span className="w-28 truncate text-[11px] text-white/80">
        {DESIGN_LABEL[name] ?? name}
        {name === "live" ? <span className="ml-1 text-signal-up/70">★</span> : null}
      </span>
      <span className="text-[10px] uppercase tracking-wide text-white/40">n={d.decisive}</span>
      <span className="flex items-center gap-2">
        <span className="font-mono text-[10px] tabular-nums text-white/55">
          isabet {fmtRate(d.hit_rate)}
        </span>
        <span
          className={`w-16 text-right font-mono text-[11px] tabular-nums ${
            (d.avg_return_pct ?? 0) > 0
              ? "text-signal-up"
              : (d.avg_return_pct ?? 0) < 0
                ? "text-signal-down"
                : "text-white/45"
          }`}
        >
          {fmtPct(d.avg_return_pct)}
        </span>
      </span>
    </div>
  );
}

export function TfScoringRacePanel() {
  const { data, isLoading } = useTfScoringRace();

  if (isLoading) {
    return (
      <PanelFrame id="tf_scoring_race">
        <PanelHeader title="Teknik Oy Yarışı" />
        <LoadingState />
      </PanelFrame>
    );
  }

  const d: TfScoringRaceView | undefined = data;
  const designs = d?.designs ?? {};
  const hasData = d?.status === "OK" && (d?.resolved ?? 0) > 0;
  const verdict = VERDICT[d?.race_status ?? "COLLECTING"] ?? VERDICT.COLLECTING;
  const ci = d?.v4_minus_live_ci ?? null;
  const same = d?.same_rows ?? {};
  const bestName =
    Object.entries(designs).reduce<[string, number]>(
      (best, [k, v]) => ((v.avg_return_pct ?? -Infinity) > best[1] ? [k, v.avg_return_pct ?? -Infinity] : best),
      ["", -Infinity],
    )[0];

  const flag = (v?: boolean | null) => (v == null ? "?" : v ? "geçiyor" : "GEÇEMİYOR");

  return (
    <PanelFrame id="tf_scoring_race">
      <PanelHeader
        title="Teknik Oy Yarışı"
        subtitle="v4 gölgede — canlı oyla, piyasa yönüyle ve plaseboyla kıyas"
        actions={
          <span
            className={`rounded px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wide ${verdict.cls}`}
          >
            {verdict.label}
          </span>
        }
      />
      <p className="mb-2 rounded border border-white/10 bg-white/[0.02] px-2 py-1 text-[11px] leading-5 text-white/55">
        Canlı teknik oy <strong className="text-white/75">zemin motorundan</strong> gelir; v4 31
        Ekim 2026&apos;dan beri gölgede. Her yön çağrısı fiyatla deftere yazılır, ufuk dolunca
        gerçekleşen hareketle puanlanır. Bir oy ancak <strong className="text-white/75">piyasa
        yönünü (hep yukarı / hep aşağı) ve plaseboyu</strong> geçerse bilgi taşır. v4&apos;ü canlıya
        almak owner kararı.
      </p>

      {hasData ? (
        <>
          <div className="mb-2 flex items-center justify-between gap-2 text-[10px] uppercase tracking-wide text-white/40">
            <span>çözülen: {d?.resolved}</span>
            <span>
              v4 canlıyı:{" "}
              <span className={d?.beats_live ? "text-signal-up" : "text-white/45"}>{flag(d?.beats_live)}</span>
            </span>
            <span>
              canlı piyasayı:{" "}
              <span className={d?.beats_market?.live ? "text-signal-up" : "text-white/45"}>
                {flag(d?.beats_market?.live)}
              </span>
            </span>
          </div>
          <div className="flex flex-col gap-1">
            {DESIGN_ORDER.map((name) =>
              designs[name] ? (
                <DesignRow key={name} name={name} d={designs[name]} best={name === bestName} />
              ) : null,
            )}
          </div>
          <p className="mt-2 text-[10px] leading-4 text-white/35">
            Aynı satırlarda (canlı oy 30 Ekim&apos;den beri ölçülüyor): canlı {fmtRate(same.live?.hit_rate)},
            v4 {fmtRate(same.v4?.hit_rate)}, hep aşağı {fmtRate(same.always_down?.hit_rate)}, plasebo{" "}
            {fmtRate(same.placebo?.hit_rate)} · v4 eksi canlı isabet farkı gün kümeli %95:{" "}
            {ci ? `${(ci[0] * 100).toFixed(1)} ile ${(ci[1] * 100).toFixed(1)} puan` : "—"} · otomatik
            aksiyon yok, karar owner&apos;ın.
          </p>
        </>
      ) : (
        <div className="rounded border border-white/10 bg-white/[0.02] px-2 py-2 text-[11px] text-white/50">
          Henüz çözülmüş çağrı yok{d?.enabled === false ? " (adım kapalı)" : ""}. Defter her döngüde
          büyür; konuşan barın ufku dolunca sonuç burada puanlanır.
        </div>
      )}
    </PanelFrame>
  );
}
