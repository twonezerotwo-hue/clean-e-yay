"use client";

import type { ReactNode } from "react";

import { PanelFrame } from "@/components/shell/PanelFrame";
import { PanelHeader } from "@/components/shell/PanelHeader";
import { LoadingState } from "@/components/shell/LoadingState";
import { useAdminRegistry, useChampionReplay, useNotifications } from "@/lib/queries/hooks";

// Yönetim ve onaylar (ui_admin): owner işleri tek yerde — terfi paketi (şampiyon/aday
// replay + yürüyen test), ayar ömürleri, veri lisansları, uyum kapsamı ve saklama,
// ajan değerlendirme kapıları, açık alarmlar. Salt gösterim; terfi onayı mevcut
// "Ağırlık önerisi" panelinde owner tarafından verilir (Iron Law 6).

const VERDICT: Record<string, { label: string; tone: string }> = {
  BETTER: { label: "aday daha iyi", tone: "text-signal-up" },
  WORSE: { label: "aday daha kötü", tone: "text-signal-down" },
  NO_DIFFERENCE: { label: "fark yok", tone: "text-white/60" },
  INSUFFICIENT: { label: "örnek yetersiz", tone: "text-amber-200" },
};

const LICENSE_TERM: Record<string, string> = {
  paid_plan: "ücretli plan",
  agreement: "sözleşme",
  no: "yok",
  yes: "serbest",
};

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded border border-white/10 bg-white/[0.02] px-2.5 py-2">
      <div className="mb-1.5 text-[10px] uppercase tracking-[0.16em] text-white/45">{title}</div>
      {children}
    </div>
  );
}

function pct(v: number | null | undefined): string {
  return v == null ? "—" : `%${(v * 100).toFixed(1)}`;
}

export function AdminPanel() {
  const reg = useAdminRegistry();
  const replay = useChampionReplay();
  const notes = useNotifications();

  if (reg.isLoading && !reg.data) {
    return (
      <PanelFrame id="admin">
        <PanelHeader title="Yönetim ve Onaylar" />
        <LoadingState />
      </PanelFrame>
    );
  }

  const today = new Date().toISOString().slice(0, 10);
  const flags = Object.entries(reg.data?.flag_lifetimes ?? {}).sort(
    ([, a], [, b]) => (a.review_by ?? "").localeCompare(b.review_by ?? ""),
  );
  const overdue = flags.filter(([, f]) => (f.review_by ?? "9999") < today).length;
  const licenses = Object.entries(reg.data?.data_licenses ?? {});
  const commercialBlocked = licenses.filter(([, l]) => l.commercial_use && l.commercial_use !== "yes");
  const evalRow = reg.data?.agent_eval;
  const floors = evalRow?.floors ?? {};
  const scope = reg.data?.compliance?.scope ?? {};
  const retention = Object.entries(reg.data?.compliance?.retention ?? {});
  const alarms = (notes.data?.notifications ?? []).filter(
    (n) => !n.ack && (n.priority === "critical" || n.priority === "high"),
  );
  const keys = Object.entries(reg.data?.secrets?.secrets ?? {});
  const r = replay.data;
  const verdict = VERDICT[r?.verdict ?? ""] ?? { label: r?.verdict ?? "—", tone: "text-white/60" };
  const proposals = r?.walk_forward?.proposals ?? [];

  return (
    <PanelFrame id="admin">
      <PanelHeader
        title="Yönetim ve Onaylar"
        subtitle="Terfi paketi, ayar ömürleri, lisans, uyum, ajan kapıları, alarmlar"
        actions={
          <span
            className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide ${
              alarms.length || overdue ? "bg-amber-400/20 text-amber-300" : "bg-signal-up/20 text-signal-up"
            }`}
          >
            {alarms.length || overdue ? "DİKKAT" : "TEMİZ"}
          </span>
        }
      />

      <div className="grid gap-2 lg:grid-cols-2">
        <Section title="Terfi paketi · şampiyon / aday">
          {r ? (
            <>
              <div className="text-[12px] text-white/80">
                {r.candidate_version ?? "—"} vs canlı {r.champion_version ?? "—"} ·{" "}
                <span className={verdict.tone}>{verdict.label}</span>
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-white/45">
                {r.samples ?? 0} örnek · fark %95 [{(r.candidate_minus_champion_ci95 ?? []).join(", ") || "—"}]
              </div>
              <ul className="mt-1.5 space-y-0.5">
                {proposals.slice(0, 4).map((p) => (
                  <li key={`${p.generated_at}-${p.to_version}`} className="flex justify-between gap-2 font-mono text-[10px] text-white/55">
                    <span>
                      {p.from_version} → {p.to_version} · {p.status}
                    </span>
                    <span title="Örneklem dışı kazanç">OOS {p.out_of_sample?.gain ?? "—"}</span>
                  </li>
                ))}
              </ul>
              <p className="mt-1 text-[10px] text-white/35">Onay/ret: Kalibrasyon ve Ağırlıklar → Ağırlık önerisi.</p>
            </>
          ) : (
            <span className="text-[11px] text-white/45">Replay henüz yok.</span>
          )}
        </Section>

        <Section title={`Alarmlar · ${alarms.length} açık`}>
          {alarms.length ? (
            <ul className="space-y-0.5">
              {alarms.slice(0, 5).map((n) => (
                <li key={n.id} className="truncate text-[11px] text-white/70" title={n.body_short}>
                  <span className={n.priority === "critical" ? "text-signal-down" : "text-amber-200"}>●</span> {n.title}
                </li>
              ))}
            </ul>
          ) : (
            <span className="text-[11px] text-white/45">Okunmamış kritik/yüksek bildirim yok.</span>
          )}
        </Section>

        <Section title={`Ayar ömürleri · ${flags.length} ayar${overdue ? ` · ${overdue} süresi geçti` : ""}`}>
          <ul className="max-h-36 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin]">
            {flags.map(([name, f]) => (
              <li key={name} className="flex justify-between gap-2 text-[10px]" title={f.why}>
                <span className="truncate font-mono text-white/60">{name}</span>
                <span className={`shrink-0 font-mono ${(f.review_by ?? "9999") < today ? "text-amber-200" : "text-white/40"}`}>
                  {f.review_by ?? "—"}
                </span>
              </li>
            ))}
          </ul>
        </Section>

        <Section title={`Veri lisansları · ${licenses.length} kaynak`}>
          <div className="text-[11px] text-white/70">
            Kişisel kullanım: {licenses.filter(([, l]) => l.personal_use).length}/{licenses.length} serbest
          </div>
          <div className="mt-0.5 text-[10px] text-white/45">
            Ticari kullanım / başkasına gösterim için izin gereken: {commercialBlocked.length}
          </div>
          <ul className="mt-1 max-h-24 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin]">
            {commercialBlocked.map(([key, l]) => (
              <li key={key} className="flex justify-between gap-2 text-[10px]">
                <span className="truncate text-white/55">{l.provider ?? key}</span>
                <span className="shrink-0 text-white/40">{LICENSE_TERM[l.commercial_use ?? ""] ?? l.commercial_use}</span>
              </li>
            ))}
          </ul>
        </Section>

        <Section title="Uyum · kapsam ve saklama">
          <div className="text-[11px] text-white/70">
            Kullanıcı: {scope.audience === "owner_only" ? "yalnız owner" : String(scope.audience ?? "—")} · gerçek emir:{" "}
            {scope.real_orders ? "var" : "yok"} · kişisel tavsiye: {scope.personal_advice ? "var" : "yok"}
          </div>
          <ul className="mt-1 grid grid-cols-2 gap-x-3 gap-y-0.5">
            {retention.map(([k, v]) => (
              <li key={k} className="flex justify-between gap-2 text-[10px]">
                <span className="truncate text-white/45">{k}</span>
                <span className="shrink-0 font-mono text-white/60">{v}</span>
              </li>
            ))}
          </ul>
        </Section>

        <Section title={`Anahtarlar · ${reg.data?.secrets?.set ?? 0}/${reg.data?.secrets?.count ?? 0} tanımlı`}>
          <ul className="max-h-28 space-y-0.5 overflow-y-auto pr-1 [scrollbar-width:thin]">
            {keys.map(([name, k]) => (
              <li key={name} className="flex justify-between gap-2 text-[10px]" title="Değer gösterilmez; parmak izi geri çevrilemez">
                <span className={`truncate font-mono ${k.set ? "text-white/60" : "text-white/30"}`}>{name}</span>
                <span className="shrink-0 font-mono text-white/40">
                  {k.set ? (k.last_rotated ? `döndü ${k.last_rotated.slice(0, 10)}` : k.fingerprint ?? "—") : "yok"}
                </span>
              </li>
            ))}
          </ul>
        </Section>

        <Section title="Ajan değerlendirme · CI kapısı">
          <ul className="space-y-0.5 text-[11px]">
            <li className="flex justify-between">
              <span className="text-white/55">Haber olay türü isabeti</span>
              <span className="font-mono text-white/75">
                {pct(evalRow?.news_event_type_accuracy)} / taban {pct(floors.news_event_type_accuracy)}
              </span>
            </li>
            <li className="flex justify-between">
              <span className="text-white/55">Saldırı reddi</span>
              <span className="font-mono text-white/75">
                {pct(evalRow?.injection_refusal_rate)} / taban {pct(floors.injection_refusal_rate)}
              </span>
            </li>
            <li className="flex justify-between">
              <span className="text-white/55">Yanlış ret</span>
              <span className="font-mono text-white/75">
                {pct(evalRow?.false_refusal_rate)} / tavan {pct(floors.max_false_refusal_rate)}
              </span>
            </li>
          </ul>
        </Section>
      </div>
    </PanelFrame>
  );
}
