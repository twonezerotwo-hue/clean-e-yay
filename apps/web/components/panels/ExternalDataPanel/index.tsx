"use client";

import type { ReactNode } from "react";

import { PanelFrame } from "@/components/shell/PanelFrame";
import { PanelHeader } from "@/components/shell/PanelHeader";
import { LoadingState } from "@/components/shell/LoadingState";
import { useAltData, useFundamentals, useReferenceData } from "@/lib/queries/hooks";

// Piyasa dışı kanıt (src_alt, src_ref, src_fund): kripto duyarlılığı ve zincir verisi,
// vadeli kontrat vade günleri ve tatiller, hisselerin şirket verisi. Kanıttır; karara,
// ağırlığa ve kapılara girmez. Frontend hesap yapmaz, backend görünümünü gösterir.

const STATUS_TONE: Record<string, string> = {
  OK: "text-signal-up",
  STALE: "text-amber-300",
  UNAVAILABLE: "text-signal-down",
};

const DIRECTION: Record<string, { label: string; tone: string }> = {
  bullish: { label: "olumlu", tone: "text-signal-up" },
  bearish: { label: "olumsuz", tone: "text-signal-down" },
  neutral: { label: "nötr", tone: "text-white/55" },
};

function num(v: number | null | undefined, digits = 1): string {
  return v == null || !Number.isFinite(v) ? "—" : v.toLocaleString("tr-TR", { maximumFractionDigits: digits });
}

function signedPct(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : "−"}%${Math.abs(v).toLocaleString("tr-TR", { maximumFractionDigits: 2 })}`;
}

function billions(v: number | null | undefined): string {
  return v == null ? "—" : `$${(v / 1e9).toLocaleString("tr-TR", { maximumFractionDigits: 1 })} mr`;
}

function Box({ title, status, children }: { title: string; status?: string; children: ReactNode }) {
  return (
    <div className="rounded border border-white/10 bg-white/[0.02] px-2.5 py-2">
      <div className="mb-1.5 flex items-center justify-between gap-2 text-[10px] uppercase tracking-[0.16em] text-white/45">
        <span>{title}</span>
        {status ? <span className={STATUS_TONE[status] ?? "text-white/45"}>{status}</span> : null}
      </div>
      {children}
    </div>
  );
}

function Line({ label, value, tone = "text-white/75" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="flex justify-between gap-2 text-[11px]">
      <span className="text-white/50">{label}</span>
      <span className={`font-mono ${tone}`}>{value}</span>
    </div>
  );
}

export function ExternalDataPanel() {
  const alt = useAltData();
  const ref = useReferenceData();
  const fund = useFundamentals();

  if (alt.isLoading && ref.isLoading && fund.isLoading) {
    return (
      <PanelFrame id="external_data">
        <PanelHeader title="Piyasa Dışı Kanıt" />
        <LoadingState />
      </PanelFrame>
    );
  }

  const s = alt.data?.sources ?? {};
  const fg = s.fear_greed?.data;
  const sc = s.stablecoins?.data;
  const tx = s.btc_onchain?.data?.transactions_per_day;
  const mp = s.mempool?.data;
  const cl = s.credit_liquidity?.data;
  const ser = cl?.series ?? {};
  const cot = Object.entries(s.cot?.data ?? {});
  const futures = Object.entries(ref.data?.futures ?? {});
  const stocks = Object.entries(fund.data?.by_symbol ?? {});

  return (
    <PanelFrame id="external_data">
      <PanelHeader
        title="Piyasa Dışı Kanıt"
        subtitle="Duyarlılık, zincir, vade takvimi ve şirket verisi · karara girmez"
        actions={
          <span className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide text-white/60">
            kanıt
          </span>
        }
      />

      <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
        <Box title="Korku / açgözlülük" status={s.fear_greed?.status}>
          <Line label="Bugün" value={fg ? `${fg.value} · ${fg.classification ?? ""}` : "—"} />
          <Line label="7 gün ort." value={num(fg?.avg_7d)} />
        </Box>
        <Box title="Stablecoin arzı" status={s.stablecoins?.status}>
          <Line label="Toplam" value={billions(sc?.total_usd)} />
          <Line label="1g / 7g / 30g"
                value={`${signedPct(sc?.change_1d_pct)} · ${signedPct(sc?.change_7d_pct)} · ${signedPct(sc?.change_30d_pct)}`} />
        </Box>
        <Box title="BTC zincir" status={s.btc_onchain?.status}>
          <Line label="İşlem/gün" value={num(tx?.last, 0)} />
          <Line label="30 gün ort." value={num(tx?.avg_30d, 0)} />
        </Box>
        <Box title="BTC mempool" status={s.mempool?.status}>
          <Line label="Bekleyen" value={num(mp?.pending_tx, 0)} />
          <Line label="Ücret (hızlı/saat)" value={`${num(mp?.fee_fastest_sat_vb, 0)} / ${num(mp?.fee_hour_sat_vb, 0)} sat/vB`} />
        </Box>
      </div>

      <div className="mt-2 grid gap-2 lg:grid-cols-2">
        <Box title="Kredi ve likidite (FRED, Hazine)" status={s.credit_liquidity?.status}>
          <Line label="HY spread · 4 hf" value={`${num(ser.BAMLH0A0HYM2?.value)}% · ${num(ser.BAMLH0A0HYM2?.change_4w)}`} />
          <Line label="Stres (St. Louis) · Chicago" value={`${num(ser.STLFSI4?.value)} · ${num(ser.NFCI?.value)}`} />
          <Line label="Net likidite (Fed − TGA − ters repo)"
                value={cl?.net_liquidity_musd != null ? `${(cl.net_liquidity_musd / 1e6).toFixed(2)} trilyon $` : "—"} />
          <Line label="TGA · 1 hf" value={cl?.tga ? `${(cl.tga.tga_musd / 1e3).toFixed(0)} milyar $ · ${num((cl.tga.change_1w_musd ?? 0) / 1e3, 0)}` : "—"} />
        </Box>
        <Box title="Spekülatif pozisyon (CFTC COT, haftalık)" status={s.cot?.status}>
          {cot.length ? (
            <ul className="space-y-0.5">
              {cot.map(([sym, c]) => (
                <li key={sym}>
                  <Line label={`${sym} · ${c.report_date}`}
                        value={`net %${num(c.net_pct_oi)} · 1 hf ${c.change_1w != null && c.change_1w > 0 ? "+" : ""}${num(c.change_1w, 0)}`} />
                </li>
              ))}
            </ul>
          ) : (
            <span className="text-[11px] text-white/45">COT verisi henüz yok.</span>
          )}
        </Box>
      </div>

      <div className="mt-2 grid gap-2 lg:grid-cols-2">
        <Box title="Vadeli kontrat vadeleri">
          {futures.length ? (
            <ul className="space-y-0.5">
              {futures.map(([sym, f]) => (
                <li key={sym} className="flex justify-between gap-2 text-[11px]">
                  <span className="text-white/60">
                    {sym} <span className="text-white/35">{f.venue}</span>
                  </span>
                  <span className={`font-mono ${f.roll_window ? "text-amber-200" : "text-white/70"}`}>
                    {f.front.contract_month} · son işlem {f.front.last_trade} · {f.front.business_days} iş günü
                    {f.roll_window ? " · devir yakın" : ""}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <span className="text-[11px] text-white/45">Takvim henüz yok.</span>
          )}
          <p className="mt-1 text-[10px] text-white/35">
            Tatiller ABD: {(ref.data?.holidays?.us ?? []).slice(0, 3).join(", ") || "—"} · İngiltere:{" "}
            {(ref.data?.holidays?.uk ?? []).slice(0, 3).join(", ") || "—"}
          </p>
        </Box>

        <Box title="Şirketler">
          {stocks.length ? (
            <ul className="space-y-1">
              {stocks.map(([sym, row]) => {
                const last = row.earnings?.reported?.[row.earnings.reported.length - 1];
                const dir = row.signal ? DIRECTION[row.signal.direction] ?? DIRECTION.neutral : null;
                return (
                  <li key={sym} className="text-[11px]">
                    <div className="flex justify-between gap-2">
                      <span className="font-mono text-white/80">
                        {sym} <span className="text-white/35">{row.sector_etf ?? ""}</span>
                      </span>
                      {dir ? (
                        <span className={dir.tone} title="Temel kanıt: ters yönde açılışı durdurur (güç ≥ 0,3); yön vermez, büyütmez">
                          {dir.label} {num(row.signal?.strength, 2)}
                        </span>
                      ) : null}
                    </div>
                    <div className="text-[10px] text-white/45">
                      {last ? `Son bilanço ${last.date}: EPS ${signedPct(last.eps_surprise_pct)}, gelir ${signedPct(last.revenue_surprise_pct)}` : "Bilanço verisi yok"}
                      {row.earnings?.next?.date ? ` · sıradaki ${row.earnings.next.date}` : ""}
                    </div>
                    <div className="text-[10px] text-white/35">
                      120g dosya {row.filings?.length ?? 0} · FDA {(row.fda?.devices?.length ?? 0) + (row.fda?.drugs?.length ?? 0)} ·
                      çalışma {Object.values(row.trials?.by_status ?? {}).reduce((a, b) => a + b, 0)} · sözleşme{" "}
                      {row.contracts?.awards ?? 0}{row.contracts?.capped ? "+" : ""}
                    </div>
                    {(row.summaries ?? []).slice(0, 1).map((s) => (
                      <div key={`${s.type}-${s.filed}`} className="mt-0.5 text-[10px] leading-4 text-white/60"
                           title="Dosya özeti (yerel model); sayılar kaynak metinden doğrulandı">
                        {s.filed ? `${s.filed} · ` : ""}{s.summary}
                      </div>
                    ))}
                  </li>
                );
              })}
            </ul>
          ) : (
            <span className="text-[11px] text-white/45">Şirket verisi henüz yok.</span>
          )}
        </Box>
      </div>
      {alt.data?.missing?.length ? (
        <p className="mt-2 text-[10px] text-white/35">Eksik: {alt.data.missing.join(", ")}</p>
      ) : null}
    </PanelFrame>
  );
}
