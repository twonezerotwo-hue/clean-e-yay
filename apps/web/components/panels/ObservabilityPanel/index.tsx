"use client";

import type { ReactNode } from "react";

import { PanelFrame } from "@/components/shell/PanelFrame";
import { PanelHeader } from "@/components/shell/PanelHeader";
import { LoadingState } from "@/components/shell/LoadingState";
import { useObservability } from "@/lib/queries/hooks";

// Gözlem panosu (op_obs): tick süreleri, sağlayıcı başarı oranı, kota, canlı akışlar,
// öğrenme turu, alarm doğruluğu ve kritik açıklama yakalama tek yerde. Salt okuma;
// sayılar backend'den (/api/v1/system/observability), panel hesap yapmaz.

function pct(v: number | null | undefined): string {
  return v == null ? "—" : `%${Math.round(v * 100)}`;
}

function sec(v: number | null | undefined): string {
  return v == null ? "—" : `${v.toFixed(1)} sn`;
}

function Box({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded border border-white/10 bg-white/[0.02] px-2.5 py-2">
      <div className="mb-1.5 text-[10px] uppercase tracking-[0.16em] text-white/45">{title}</div>
      {children}
    </div>
  );
}

function Row({ label, value, tone = "text-white/75" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="flex justify-between gap-2 text-[11px]">
      <span className="truncate text-white/50">{label}</span>
      <span className={`shrink-0 font-mono ${tone}`}>{value}</span>
    </div>
  );
}

export function ObservabilityPanel() {
  const { data, isLoading } = useObservability();
  if (isLoading || !data) {
    return (
      <PanelFrame id="observability">
        <PanelHeader title="Gözlem Panosu" />
        <LoadingState />
      </PanelFrame>
    );
  }
  const total = data.tick?.total_sec ?? {};
  const providers = Object.entries(data.providers?.by_provider ?? {});
  const weak = providers.filter(([, p]) => (p.success_share ?? 1) < 0.95 || String(p.status).toLowerCase() !== "ok");
  const quota = Object.entries(data.quota ?? {}).filter(([, q]) => (q.count ?? 0) > 0);
  const alerts = Object.entries(data.alerts?.by_key ?? {});
  const ws = data.streams?.kraken_ws;
  // Tek bağlayıcı (dp_connect): açık devreler önce, sonra en çok hata alan hostlar.
  const hosts = Object.entries(data.connectors?.hosts ?? {})
    .filter(([, h]) => h.state !== "closed" || h.failures > 0 || h.retries > 0)
    .sort(([, a], [, b]) => Number(b.state === "open") - Number(a.state === "open") || b.failures - a.failures);
  // Ajanlar (ag_orch): çağrı/sonuç; grafik ajanı (ag_chart) son incelemeler ve sistemle uyum (kh_chart).
  const agents = Object.entries(data.agents?.agents ?? {});
  const chart = data.agents?.chart;
  const AGREE: Record<string, { label: string; tone: string }> = {
    agree: { label: "uyumlu", tone: "text-emerald-300" },
    partial: { label: "kısmen", tone: "text-white/70" },
    contradict: { label: "ÇELİŞKİ", tone: "text-amber-200" },
    no_system_view: { label: "sistem görüşü yok", tone: "text-white/45" },
  };

  return (
    <PanelFrame id="observability">
      <PanelHeader
        title="Gözlem Panosu"
        subtitle="Süre, başarı, kota, akış, alarm doğruluğu ve açıklama yakalama"
        actions={
          <span className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide text-white/60">
            {data.providers?.ok ?? 0}/{data.providers?.count ?? 0} sağlayıcı ok
          </span>
        }
      />
      <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
        <Box title="Tick">
          <Row label="Son / p50 / p95" value={`${sec(total.last)} · ${sec(total.p50)} · ${sec(total.p95)}`} />
          <Row label="Örnek" value={String(data.tick?.samples ?? 0)} />
          {data.tick?.trigger?.counts ? (
            <Row label="Tur nedeni (bugün)"
                 value={Object.entries(data.tick.trigger.counts)
                   .map(([k, v]) => `${({ bar_close: "bar", sweep: "tarama", event: "olay", release: "açıklama", start: "başlangıç" } as Record<string, string>)[k] ?? k} ${v}`)
                   .join(" · ")} />
          ) : null}
        </Box>
        <Box title="Öğrenme turu">
          <Row label="Durum" value={data.learning?.status ?? "—"} />
          <Row label="Süre / hata" value={`${((data.learning?.duration_ms ?? 0) / 1000).toFixed(0)} sn · ${data.learning?.errors ?? 0}`} />
          <Row label="YZ token (bugün)" value={`${data.cost?.llm_tokens_today ?? 0} / ${data.cost?.llm_daily_budget ?? "—"} · ${pct(data.cost?.llm_budget_share)}`} />
        </Box>
        <Box title="Kraken WebSocket">
          <Row label="Bağlı" value={ws?.connected ? "evet" : "hayır"} tone={ws?.connected ? "text-signal-up" : "text-amber-200"} />
          <Row label="Mesaj / yeniden" value={`${ws?.messages ?? 0} · ${ws?.reconnects ?? 0}`} />
        </Box>
        <Box title={`Açıklama yakalama · ${data.releases?.window_days ?? 30} gün`}>
          <Row label="Yakalanan" value={`${data.releases?.captured ?? 0}/${data.releases?.released ?? 0} · ${pct(data.releases?.capture_share)}`} />
          <Row label="Tespit gecikmesi (medyan)" value={data.releases?.median_detection_min == null ? "—" : `${data.releases.median_detection_min} dk`} />
        </Box>
      </div>
      <div className="mt-2 grid gap-2 lg:grid-cols-3">
        <Box title={`Sağlayıcılar · ${weak.length} zayıf`}>
          <ul className="max-h-40 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin]">
            {(weak.length ? weak : providers.slice(0, 8)).map(([name, p]) => (
              <li key={name} title={p.last_error ?? undefined}>
                <Row label={name} value={`${p.status ?? "—"} · ${pct(p.success_share)} · ${p.calls}`}
                     tone={String(p.status).toLowerCase() === "ok" ? "text-white/70" : "text-amber-200"} />
              </li>
            ))}
          </ul>
        </Box>
        <Box title={`Alarmlar · ${data.alerts?.window_days ?? 7} gün · ${data.alerts?.episodes ?? 0} dönem`}>
          <Row label="Çırpınma payı (<10 dk)" value={pct(data.alerts?.flapping_share)} />
          <ul className="mt-1 max-h-32 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin]">
            {alerts.map(([key, a]) => (
              <li key={key}>
                <Row label={key} value={`${a.raised}× · ${a.mean_duration_min ?? "—"} dk · tekrar ${a.repeats}`} />
              </li>
            ))}
          </ul>
        </Box>
        <Box title="Bugünkü kota">
          <ul className="max-h-40 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin]">
            {quota.map(([name, q]) => (
              <li key={name}>
                <Row label={name} value={`${q.count ?? 0}${q.per_day ? ` / ${q.per_day}` : ""}${q.denied ? ` · ret ${q.denied}` : ""}`} />
              </li>
            ))}
          </ul>
        </Box>
      </div>
      <div className="mt-2">
        <Box title={`Bağlayıcı · devre kesici · ${data.connectors?.open.length ?? 0} açık`}>
          {hosts.length === 0 ? (
            <div className="text-[11px] text-white/45">Bütün hostlar sağlıklı (hata ya da yeniden deneme yok).</div>
          ) : (
            <ul className="max-h-40 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin] md:columns-2">
              {hosts.map(([host, h]) => (
                <li key={host} title={h.last_error ? `${h.last_error} · ${h.last_error_at ?? ""}` : undefined}>
                  <Row label={host}
                       value={`${h.state === "open" ? "AÇIK" : h.state === "half_open" ? "deneme" : "kapalı"} · hata ${h.failures}/${h.calls} · tekrar ${h.retries} · atlandı ${h.short_circuited}`}
                       tone={h.state === "open" ? "text-amber-200" : "text-white/70"} />
                </li>
              ))}
            </ul>
          )}
        </Box>
      </div>
      <div className="mt-2 grid gap-2 md:grid-cols-2">
        <Box title={`Ajanlar · ${data.agents?.vision_model ? `görsel ${data.agents.vision_model}` : "orkestratör"}`}>
          {agents.length === 0 ? (
            <div className="text-[11px] text-white/45">Ajan kaydı okunamadı.</div>
          ) : (
            <ul className="space-y-0.5">
              {agents.map(([name, a]) => (
                <li key={name} title={Object.entries(a.outcomes).map(([k, v]) => `${k} ${v}`).join(" · ")}>
                  <Row label={`${name} · ${a.task === "vision" ? "görsel" : "metin"} · ${a.privacy === "private" ? "yerel" : "kamu"}`}
                       value={`bugün ${a.calls_today}/${a.daily_calls ?? "—"} · başarılı ${a.outcomes.ok ?? 0}${a.avg_latency_ms ? ` · ${(a.avg_latency_ms / 1000).toFixed(1)} sn` : ""}`} />
                </li>
              ))}
            </ul>
          )}
          {data.agents?.news_race?.status && data.agents.news_race.status !== "NO_DATA" ? (
            <div className="mt-1.5 border-t border-white/10 pt-1.5"
                 title="Haber analisti ajanının etiketi ile mevcut sınıflandırıcı aynı makalede yan yana; 24 saatlik getiri yönü. Ölçüt önceden yazıldı.">
              <Row label={`Haber etiketi yarışı · okuma ${data.agents.news_race.readout_after ?? "—"}`}
                   value={`${data.agents.news_race.resolved ?? 0}/${data.agents.news_race.min_pairs ?? 60} çift · ajan ${pct(data.agents.news_race.agent_hit)} / sınıflandırıcı ${pct(data.agents.news_race.classifier_hit)}`} />
            </div>
          ) : null}
        </Box>
        <Box title={`Grafik ajanı · ${chart?.reviews ?? 0} inceleme${chart?.agreement ? ` · çelişki ${chart.agreement.contradict}` : ""}`}>
          {!chart || chart.status !== "OK" ? (
            <div className="text-[11px] text-white/45">Henüz grafik incelemesi yok (yerel görsel model gerekir).</div>
          ) : (
            <ul className="max-h-40 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin]">
              {(chart.recent ?? []).map((r) => {
                const ag = AGREE[r.agreement ?? ""] ?? { label: "—", tone: "text-white/45" };
                return (
                  <li key={`${r.symbol}-${r.timeframe}`}
                      title={[r.note, (r.levels ?? []).map((l) => `${l.kind === "support" ? "destek" : "direnç"} ${l.price}`).join(", ")].filter(Boolean).join(" · ")}>
                    <Row label={`${r.symbol} ${r.timeframe}${r.tagged ? " ★" : ""} · ${r.pattern ?? "—"} · ajan ${r.bias ?? "—"} / sistem ${r.system_lean ?? "—"}`}
                         value={ag.label} tone={ag.tone} />
                  </li>
                );
              })}
            </ul>
          )}
        </Box>
      </div>
    </PanelFrame>
  );
}
