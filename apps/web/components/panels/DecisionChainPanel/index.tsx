"use client";

import { useMemo, useState } from "react";

import { PanelFrame } from "@/components/shell/PanelFrame";
import { PanelHeader } from "@/components/shell/PanelHeader";
import { LoadingState } from "@/components/shell/LoadingState";
import { useDecisionChain, useDecisionMatrix, useManualReadyAction } from "@/lib/queries/hooks";
import type { ChainModule, DecisionChainRow } from "@/types/owner-views";

// Karar kokpiti (ui_cockpit) + açıklama paketi (kh_explain): seçili varlığın her zaman
// dilimi için sinyal → gerekçe → risk → onay tek satırda. Frontend hesap YAPMAZ;
// zincir /api/v1/decision/chain ViewModel'inden gelir (tick'in yayınladığı karar).

const DIRECTION: Record<string, { label: string; tone: string }> = {
  bullish: { label: "Yükseliş", tone: "text-signal-up" },
  bearish: { label: "Düşüş", tone: "text-signal-down" },
  neutral: { label: "Nötr", tone: "text-white/55" },
};

const ACTION: Record<string, string> = {
  open_long: "long aç",
  open_short: "short aç",
  hold: "bekle",
  blocked: "bloklu",
  watch: "izle",
};

const LIFECYCLE: Record<string, string> = {
  OBSERVED: "gözlemde",
  TECHNICAL_CONFIRMED: "teknik onaylı",
  NEWS_CONFIRMED: "haber onaylı",
  CONFLUENCE_READY: "uyum hazır",
  RISK_CHECKED: "risk kontrol edildi",
  PAPER_READY: "paper hazır",
  OWNER_APPROVAL: "owner onayı bekliyor",
  PAPER_OPEN: "paper pozisyon açık",
  BLOCKED: "engellendi",
};

const RESULT: Record<string, string> = {
  opened: "Paper pozisyon açıldı",
  rejected: "Reddedildi",
  blocked: "Kapı engelledi",
  no_price: "Güncel fiyat yok",
  not_found: "Aday artık kuyrukta değil",
};

function fmt(v: number | null | undefined, digits = 1): string {
  return v == null || !Number.isFinite(v) ? "—" : v.toFixed(digits);
}

function signed(v: number | null | undefined, digits = 2): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(digits)}`;
}

function percent(v: number | null | undefined): string {
  return v == null || !Number.isFinite(v) ? "—" : `%${Math.round(v * 100)}`;
}

function Chip({ m, against }: { m: ChainModule; against?: boolean }) {
  return (
    <span
      className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
        against
          ? "border-white/12 bg-white/[0.03] text-white/55"
          : "border-accent-cyan/25 bg-accent-cyan/10 text-accent-cyan"
      }`}
      title={against ? "Karara karşı duran modül" : "Kararı iten modül"}
    >
      {m.label} {signed(m.lean, 1)}
    </span>
  );
}

function StepLabel({ children }: { children: string }) {
  return <div className="mb-1 text-[9px] uppercase tracking-[0.16em] text-white/35 md:hidden">{children}</div>;
}

function ChainRow({ row }: { row: DecisionChainRow }) {
  const act = useManualReadyAction();
  const [note, setNote] = useState("");
  const [result, setResult] = useState<string | null>(null);
  const dir = DIRECTION[row.signal.direction ?? "neutral"] ?? DIRECTION.neutral;
  const blocked = row.risk.blocked_by ?? [];
  const manual = row.approval.manual;

  const run = async (action: "approve" | "reject") => {
    if (!manual) return;
    try {
      const res = await act.mutateAsync({ manualId: manual.manual_id, action, note });
      setResult(RESULT[res.status] ? `${RESULT[res.status]}${res.reason ? ` · ${res.reason}` : ""}` : res.status);
      setNote("");
    } catch (err) {
      setResult(err instanceof Error ? err.message : "İşlem tamamlanamadı");
    }
  };

  return (
    <li className="grid gap-2 rounded-xl border border-white/[0.08] bg-black/20 p-2.5 md:grid-cols-[52px_minmax(0,0.8fr)_minmax(0,1.6fr)_minmax(0,1.1fr)_minmax(0,1.1fr)] md:items-start">
      <div className="font-mono text-[12px] font-semibold text-white/80">{row.timeframe}</div>

      <div>
        <StepLabel>Sinyal</StepLabel>
        <div className={`text-[12px] font-semibold ${dir.tone}`}>{dir.label}</div>
        <div className="mt-0.5 font-mono text-[10px] text-white/50">
          skor {fmt(row.signal.consensus_score)} · p {percent(row.signal.calibrated_p_win ?? row.signal.confidence)}
        </div>
      </div>

      <div>
        <StepLabel>Gerekçe</StepLabel>
        <div className="flex flex-wrap gap-1">
          {(row.explanation.drivers ?? []).map((m) => (
            <Chip key={`d-${m.module}`} m={m} />
          ))}
          {(row.explanation.against ?? []).map((m) => (
            <Chip key={`a-${m.module}`} m={m} against />
          ))}
          {!row.explanation.drivers?.length && !row.explanation.against?.length ? (
            <span className="text-[10px] text-white/40">Yön yok — iten modül yok.</span>
          ) : null}
        </div>
        {row.explanation.why_now ? (
          <p className="mt-1 text-[10px] leading-4 text-white/50">{row.explanation.why_now}</p>
        ) : null}
      </div>

      <div>
        <StepLabel>Risk</StepLabel>
        <div className="text-[11px] text-white/80">
          {ACTION[row.risk.candidate_action ?? ""] ?? row.risk.candidate_action ?? "—"}
          {" → "}
          <span className={row.risk.action?.startsWith("open") ? "text-signal-up" : "text-amber-200"}>
            {ACTION[row.risk.action ?? ""] ?? row.risk.action ?? "—"}
          </span>
        </div>
        {blocked.length ? (
          <div className="mt-0.5 font-mono text-[10px] text-amber-200/80">{blocked.join(" · ")}</div>
        ) : null}
        <div className="mt-0.5 font-mono text-[10px] text-white/45">
          EV {signed(row.risk.expected_value)}R · boyut ×{fmt(row.risk.size_multiplier, 2)}
        </div>
        {row.risk.reason ? (
          <p className="mt-0.5 line-clamp-2 text-[10px] leading-4 text-white/45" title={row.risk.reason}>
            {row.risk.reason}
          </p>
        ) : null}
      </div>

      <div>
        <StepLabel>Onay</StepLabel>
        <div className="text-[11px] text-white/75">
          {LIFECYCLE[row.approval.lifecycle_state ?? ""] ?? row.approval.lifecycle_state ?? "—"}
        </div>
        {manual ? (
          <div className="mt-1 space-y-1">
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              maxLength={280}
              placeholder="Gerekçe (isteğe bağlı)"
              aria-label={`${row.timeframe} onay gerekçesi`}
              className="w-full rounded-md border border-white/12 bg-black/30 px-2 py-1 text-[10px] text-white/80 placeholder:text-white/30 focus:border-accent-cyan/50 focus:outline-none"
            />
            <div className="grid grid-cols-2 gap-1">
              <button
                type="button"
                disabled={act.isPending}
                onClick={() => void run("approve")}
                className="min-h-7 rounded-md border border-accent-cyan/55 bg-accent-cyan/15 px-2 text-[10px] font-bold uppercase tracking-[0.1em] text-accent-cyan hover:bg-accent-cyan/25 disabled:opacity-50"
              >
                Onayla
              </button>
              <button
                type="button"
                disabled={act.isPending}
                onClick={() => void run("reject")}
                className="min-h-7 rounded-md border border-red-400/40 bg-red-400/10 px-2 text-[10px] font-bold uppercase tracking-[0.1em] text-red-200 hover:bg-red-400/20 disabled:opacity-50"
              >
                Reddet
              </button>
            </div>
          </div>
        ) : row.approval.lifecycle_reason ? (
          <p className="mt-0.5 line-clamp-2 text-[10px] leading-4 text-white/45" title={row.approval.lifecycle_reason}>
            {row.approval.lifecycle_reason}
          </p>
        ) : null}
        {result ? <p className="mt-1 text-[10px] text-white/60" aria-live="polite">{result}</p> : null}
      </div>
    </li>
  );
}

export function DecisionChainPanel() {
  const matrix = useDecisionMatrix();
  const symbols = useMemo(() => matrix.data?.symbols ?? [], [matrix.data]);
  // Varsayılan: onay bekleyen, yoksa adayı olan ilk varlık (seçim yalnız görünüm).
  const preferred = useMemo(() => {
    const cells = matrix.data?.cells ?? [];
    return (
      cells.find((c) => c.lifecycle_state === "OWNER_APPROVAL")?.symbol ??
      cells.find((c) => c.candidate_action === "open_long" || c.candidate_action === "open_short")?.symbol ??
      symbols[0] ??
      null
    );
  }, [matrix.data, symbols]);
  const [picked, setPicked] = useState<string | null>(null);
  const symbol = picked ?? preferred;
  const chain = useDecisionChain(symbol);
  const rows = chain.data?.timeframes ?? [];

  return (
    <PanelFrame id="decision_chain" className="h-full">
      <PanelHeader
        title="KARAR ZİNCİRİ"
        subtitle="Sinyal → gerekçe → risk → onay · kararı en çok etkileyen kanıtla"
        actions={
          <select
            value={symbol ?? ""}
            onChange={(e) => setPicked(e.target.value || null)}
            aria-label="Varlık seç"
            className="rounded-md border border-white/12 bg-black/40 px-2 py-1 font-mono text-[11px] text-white/85 focus:border-accent-cyan/50 focus:outline-none"
          >
            {symbols.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        }
      />
      <div className="mb-2 hidden grid-cols-[52px_minmax(0,0.8fr)_minmax(0,1.6fr)_minmax(0,1.1fr)_minmax(0,1.1fr)] gap-2 px-2.5 text-[9px] uppercase tracking-[0.16em] text-white/35 md:grid">
        <span>TF</span>
        <span>Sinyal</span>
        <span>Gerekçe</span>
        <span>Risk</span>
        <span>Onay</span>
      </div>
      {chain.isLoading || (!chain.data && matrix.isLoading) ? (
        <LoadingState label="Karar zinciri yükleniyor…" />
      ) : rows.length ? (
        <ul className="max-h-[56vh] space-y-1.5 overflow-y-auto pr-0.5 [scrollbar-width:thin]">
          {rows.map((row) => (
            <ChainRow key={`${chain.data?.symbol}-${row.timeframe}`} row={row} />
          ))}
        </ul>
      ) : (
        <p className="rounded-lg border border-white/10 bg-white/[0.03] px-3 py-2 text-[11px] text-white/50">
          Bu varlık için karar yok.
        </p>
      )}
      {chain.data?.risk_gate?.action ? (
        <p className="mt-2 text-[10px] text-white/40">
          Risk kapısı: <span className="text-white/65">{chain.data.risk_gate.action}</span>
          {chain.data.risk_gate.reason ? ` · ${chain.data.risk_gate.reason}` : ""}
        </p>
      ) : null}
    </PanelFrame>
  );
}
