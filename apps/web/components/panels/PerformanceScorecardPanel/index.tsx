"use client";

import { PanelFrame } from "@/components/shell/PanelFrame";
import { PanelHeader } from "@/components/shell/PanelHeader";
import { LoadingState } from "@/components/shell/LoadingState";
import { useLearningSummary } from "@/lib/queries/hooks";
import type { LearningPerformance } from "@/types/generated/api";
import type { PerformanceExtras, ReadinessCriterion } from "@/types/owner-views";

// Performans ve karne (ui_perf): win rate'in yanında beklenti, maliyet sonrası net,
// profit factor, Sharpe/Sortino, en büyük düşüş, CVaR (en kötü %5) ve rejim bazında
// kalibrasyon (tahmin edilen ↔ gerçekleşen isabet). Tüm sayılar temiz öğrenme
// kohortundan backend'de hesaplanır (/api/v1/learning/summary); panel hesap yapmaz.

const CRITERION: Record<string, string> = {
  clean_sample: "Temiz örneklem",
  positive_expectancy: "Pozitif beklenti",
  net_of_costs: "Maliyet sonrası",
  drawdown: "Düşüş sınırı",
  beats_buy_and_hold: "Al-tut kıyası",
  significant_edge: "İstatistiksel anlam",
  positive_sharpe: "Pozitif Sharpe",
  walk_forward: "Dış örneklem",
  timeframe_stability: "TF tutarlılığı",
  exit_quality: "Çıkış kalitesi",
  provenance_quality: "Kayıt kökeni",
};

function num(v: number | null | undefined, digits = 2, suffix = ""): string {
  return v == null || !Number.isFinite(v) ? "—" : `${v.toFixed(digits)}${suffix}`;
}

function signedR(v: number | null | undefined, digits = 3): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(digits)}R`;
}

function Kpi({ label, value, tone = "text-white/85", hint }: { label: string; value: string; tone?: string; hint?: string }) {
  return (
    <div className="rounded border border-white/10 bg-white/[0.02] px-2 py-2" title={hint}>
      <div className={`font-mono text-[15px] font-semibold tabular-nums ${tone}`}>{value}</div>
      <div className="mt-0.5 text-[10px] uppercase tracking-wide text-white/45">{label}</div>
    </div>
  );
}

function tone(v: number | null | undefined, good: (x: number) => boolean): string {
  if (v == null || !Number.isFinite(v)) return "text-white/60";
  return good(v) ? "text-signal-up" : "text-signal-down";
}

export function PerformanceScorecardPanel() {
  const { data, isLoading } = useLearningSummary();

  if (isLoading || !data) {
    return (
      <PanelFrame id="performance_scorecard">
        <PanelHeader title="Performans Karnesi" />
        <LoadingState />
      </PanelFrame>
    );
  }

  const p = (data.performance ?? {}) as Partial<LearningPerformance> & PerformanceExtras;
  const ready = data.performance_readiness;
  const criteria = ((ready as { criteria?: ReadinessCriterion[] } | undefined)?.criteria ?? []);
  const calib = Object.entries(p.regime_calibration ?? {});
  const bench = p.benchmark;
  const sig = p.significance;

  return (
    <PanelFrame id="performance_scorecard">
      <PanelHeader
        title="Performans Karnesi"
        subtitle={`Temiz kohort · ${p.total_trades ?? 0} işlem · win rate tek başına yetmez`}
        actions={
          ready ? (
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide ${
                ready.score >= ready.target_score ? "bg-signal-up/20 text-signal-up" : "bg-amber-400/20 text-amber-300"
              }`}
              title="Kanıt hazırlığı: geçen ölçüt / toplam"
            >
              {num(ready.score, 1)} / {ready.target_score}
            </span>
          ) : null
        }
      />

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        <Kpi label="Win rate" value={p.win_rate == null ? "—" : `%${num(p.win_rate * 100, 1)}`} />
        <Kpi label="Beklenti" value={signedR(p.expectancy_r)} tone={tone(p.expectancy_r, (x) => x > 0)} hint="İşlem başına ortalama R" />
        <Kpi
          label="Maliyet sonrası"
          value={signedR(p.net_expectancy_r)}
          tone={tone(p.net_expectancy_r, (x) => x > 0)}
          hint={`İşlem başı maliyet ${num(p.cost_r, 3)}R`}
        />
        <Kpi label="Profit factor" value={num(p.profit_factor, 2)} tone={tone(p.profit_factor, (x) => x > 1)} hint="Brüt kazanç / brüt kayıp (R)" />
        <Kpi label="Sharpe" value={num(p.sharpe, 2)} tone={tone(p.sharpe, (x) => x > 0)} hint={`Sortino ${num(data.sortino, 2)}`} />
        <Kpi label="En büyük düşüş" value={p.max_drawdown_r == null ? "—" : `${num(p.max_drawdown_r, 2)}R`} tone="text-white/80" />
        <Kpi
          label="CVaR %5"
          value={p.cvar_95_r == null ? "—" : `${num(p.cvar_95_r, 2)}R`}
          tone="text-white/80"
          hint="En kötü %5 işlemin ortalaması (kuyruk kaybı)"
        />
        <Kpi
          label="Al-tut farkı"
          value={
            bench?.system_net_return_pct == null || bench?.benchmark_return_pct == null
              ? "—"
              : `%${num(bench.system_net_return_pct, 2)} / %${num(bench.benchmark_return_pct, 2)}`
          }
          hint="Sistem net getirisi / aynı dönem eşit ağırlıklı al-tut"
        />
        <Kpi
          label="p değeri"
          value={num(sig?.p_value, 3)}
          tone={tone(sig?.p_value, (x) => x < 0.05)}
          hint="Ortalama R > 0 için tek yönlü test; < 0,05 şanstan ayrılır"
        />
        <Kpi label="Örneklem" value={`${p.verified ?? 0}/${p.total_trades ?? 0}`} hint="Doğrulanmış / toplam" />
      </div>

      <div className="mt-3 grid gap-2 lg:grid-cols-2">
        <div className="rounded border border-white/10 bg-white/[0.02] px-2.5 py-2">
          <div className="mb-1.5 text-[10px] uppercase tracking-[0.16em] text-white/45">Kalibrasyon · rejim</div>
          {calib.length ? (
            <table className="w-full text-[10px]">
              <thead>
                <tr className="text-left text-white/35">
                  <th className="font-normal">Rejim</th>
                  <th className="text-right font-normal">n</th>
                  <th className="text-right font-normal">tahmin</th>
                  <th className="text-right font-normal">gerçek</th>
                  <th className="text-right font-normal">fark</th>
                </tr>
              </thead>
              <tbody className="font-mono">
                {calib.map(([regime, c]) => (
                  <tr key={regime} className="text-white/65">
                    <td className="font-sans">{regime}</td>
                    <td className="text-right">{c.n}</td>
                    <td className="text-right">%{num(c.predicted * 100, 0)}</td>
                    <td className="text-right">%{num(c.actual * 100, 0)}</td>
                    <td className={`text-right ${Math.abs(c.gap) > 0.1 ? "text-amber-200" : "text-white/55"}`}>
                      {c.gap >= 0 ? "+" : "−"}
                      {num(Math.abs(c.gap) * 100, 0)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <span className="text-[11px] text-white/45">Kalibrasyon için yeterli kapanış yok.</span>
          )}
        </div>

        <div className="rounded border border-white/10 bg-white/[0.02] px-2.5 py-2">
          <div className="mb-1.5 text-[10px] uppercase tracking-[0.16em] text-white/45">
            Kanıt hazırlığı · {ready?.criteria_passed ?? 0}/{ready?.criteria_total ?? 0} ölçüt
          </div>
          <ul className="grid grid-cols-1 gap-x-3 gap-y-0.5 sm:grid-cols-2">
            {criteria.map((c) => (
              <li key={c.id} className="flex items-center gap-1.5 text-[10px]" title={`${c.target ?? ""} — ${c.reason ?? ""}`}>
                <span className={c.passed ? "text-signal-up" : "text-signal-down"}>{c.passed ? "✓" : "✕"}</span>
                <span className={c.passed ? "text-white/60" : "text-white/80"}>{CRITERION[c.id] ?? c.id}</span>
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-[10px] text-white/35">Salt rapor; eşik, ağırlık ve RiskGate'e dokunmaz.</p>
        </div>
      </div>
    </PanelFrame>
  );
}
