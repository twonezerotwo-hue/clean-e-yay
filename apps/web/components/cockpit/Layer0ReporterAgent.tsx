"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  useAgentBriefing,
  useChat,
  useDataSnapshot,
  useClosePaperPosition,
  useUpdatePaperPositionRiskPlan,
  usePaperTradingState,
} from "@/lib/queries/hooks";
import { api } from "@/lib/api/client";
import { streamChat, type ChatStreamStatus } from "@/lib/api/chatStream";
import { selectDqs, selectSnapshotMeta } from "@/lib/selectors/snapshot";
import type { AgentBriefing, ChatResponse, ChatTurn, Position, PremiumBrief, WorldBrief } from "@/types/generated/api";
import { HologramAssetIdeaBanner } from "./HologramAssetIdeaBanner";
import { Layer0ApprovalQueue } from "./Layer0ApprovalQueue";
import { normalizeVoiceText } from "@/lib/voiceText";
import { startLocalVoiceStream, type LocalVoiceStreamHandle } from "@/lib/voiceStream";
import {
  Layer0HumanComputerModel,
  type Layer0DataQualityPulse,
} from "./Layer0HumanComputerModel";

type ReporterMessage = {
  role: "user" | "agent";
  text: string;
  meta?: ChatResponse;
  /** true → cevap şu an canlı akıyor (yalnız transcript'in son agent mesajı). */
  streaming?: boolean;
  /** Akış başlamadan gösterilen aşama etiketi ("Sistem state okunuyor..."). */
  status?: string;
};

type SpeechRecognitionResultLike = {
  0: { transcript: string };
};

type SpeechRecognitionEventLike = {
  results: {
    [index: number]: SpeechRecognitionResultLike;
    length: number;
  };
};

type SpeechRecognitionLike = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
};

type SpeechRecognitionConstructor = new () => SpeechRecognitionLike;

type ExecutiveBriefing = {
  tone: string;
  stance_label: string;
  headline: string;
  narrative: string;
  recommendation: string;
  flags?: string[];
};

type BriefingEngine = {
  stale?: boolean;
  age_seconds?: number | null;
};

type AgentBriefingWithExecutive = AgentBriefing & {
  executive?: ExecutiveBriefing | null;
  engine?: BriefingEngine | null;
  world_brief?: WorldBrief;
  premium_brief?: PremiumBrief;
};

/** Center "ilk ekran" durum paneli için CockpitView'den gelen hazır veriler. */
type ScanState = "OK" | "IZLE" | "ENGEL";
type ScanItem = {
  label: string;
  value: string;
  ok: boolean;
  state?: ScanState;
  href?: string;
  /** Ham backend kodu (örn. NO_POSITION_INCREASE) — teknik referans satırı için. */
  code?: string;
};
export type Layer0HeroProps = {
  title: string;
  detail: string;
  tone: string;
  pnl: { value: string; tone: string };
  scans: { veri: ScanItem; risk: ScanItem };
  entryOverride?: { word: string; tone: string; source: string };
};

const QUICK_PROMPTS = [
  "15 dakikalik firsat var mi?",
  "Son 1 saat haberlerini ozetle.",
  "Neden islem yok?",
  "Isleme en yakin aday hangisi?",
  "Risk tarafinda beni ne engelliyor?",
  "Bana 30 saniyelik piyasa brifingi ver.",
];

const CATEGORY_LABEL: Record<string, string> = {
  market: "Piyasa",
  agent: "Agent",
  risk: "Risk",
  events: "Olay",
  news: "Haber",
  providers: "Saglayici",
  alerts: "Bildirim",
  system: "Sistem",
};

function fmtAge(seconds: number | null | undefined): string {
  if (seconds == null) return "bilinmiyor";
  if (seconds < 90) return `${Math.round(seconds)} sn`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} dk`;
  return `${(seconds / 3600).toFixed(1)} sa`;
}
function getSpeechRecognition(): SpeechRecognitionConstructor | null {
  if (typeof window === "undefined") return null;
  const scopedWindow = window as Window & {
    SpeechRecognition?: SpeechRecognitionConstructor;
    webkitSpeechRecognition?: SpeechRecognitionConstructor;
  };
  return scopedWindow.SpeechRecognition ?? scopedWindow.webkitSpeechRecognition ?? null;
}

function localizeBriefText(text: string) {
  return text
    .replace(/Here[’']s what happened in crypto today/gi, "Bugün kripto piyasasında yaşananlar")
    .replace(/Big Tech/gi, "büyük teknoloji şirketleri")
    .replace(/may leave/gi, "riske atabilir")
    .replace(/crypto bots exposed/gi, "kripto botlarını açıkta bırakabilir")
    .replace(/CertiK warns/gi, "CertiK uyarıyor")
    .replace(/Gold turns higher as oil prices dip/gi, "Petrol fiyatları düşerken altın yükseliyor")
    .replace(/investors eye Fed rate outlook/gi, "yatırımcılar Fed'in faiz görünümünü izliyor")
    .replace(/Breaking News/gi, "son dakika haberi")
    .replace(/Latest News and Videos/gi, "son haberler ve videolar")
    .replace(/\bbullish\b/gi, "yukarı yönlü")
    .replace(/\bbearish\b/gi, "aşağı yönlü")
    .replace(/\bneutral\b/gi, "nötr")
    .replace(/\bLONG\b/g, "alış")
    .replace(/\bSHORT\b/g, "satış")
    .replace(/\bWATCH\b/gi, "izlemede")
    .replace(/\bHOLD\b/gi, "beklemede")
    .replace(/\bNFP\b/g, "tarım dışı istihdam verisi")
    .replace(/\bCPI\b/g, "enflasyon verisi")
    .replace(/\bAI\b/g, "yapay zekâ")
    .replace(/\bETF\b/g, "borsa yatırım fonu")
    .replace(/\bPnL\b/g, "kâr-zarar")
    .replace(/\bpaper[_ -]?only\b/gi, "yalnızca kâğıt üzerinde")
    .replace(/\bno[_ -]?execution\b/gi, "gerçek emir yok")
    .replace(/White House event/gi, "Beyaz Saray etkinliği");
}

function cleanForVoice(text: string) {
  return normalizeVoiceText(text);
}

function fmtMoney(value: number | null | undefined, digits = 0) {
  if (value == null || !Number.isFinite(value)) return "---";
  return value.toLocaleString("en-US", {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  });
}

// PnL is often a fraction of a dollar for small paper positions. Do not hide
// a real, non-zero result behind the integer-only dashboard format.
function pnlDigits(value: number) {
  return value !== 0 && Math.abs(value) < 100 ? 2 : 0;
}

function fmtSignedMoney(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "---";
  const prefix = value >= 0 ? "+" : "";
  return `${prefix}$${fmtMoney(value, pnlDigits(value))}`;
}

function fmtMoneyCompact(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "---";
  const abs = Math.abs(value);
  if (abs >= 1_000_000) return `$${(value / 1_000_000).toFixed(2)}M`;
  if (abs >= 10_000) return `$${(value / 1_000).toFixed(1)}K`;
  return `$${fmtMoney(value)}`;
}

function fmtHoldingAge(seconds: number) {
  if (seconds < 60) return "şimdi";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}dk`;
  if (seconds < 86400) {
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    return minutes ? `${hours}sa ${minutes}dk` : `${hours}sa`;
  }
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  return hours ? `${days}g ${hours}sa` : `${days}g`;
}

/** opened_at (UTC ISO) → yerel "02 Tem 14:35" + pozisyon yaşı. Parse edilemezse null. */
function fmtOpenedStamp(iso: string | null | undefined) {
  if (!iso) return null;
  const parsed = Date.parse(iso);
  if (!Number.isFinite(parsed)) return null;
  const date = new Date(parsed);
  const sameYear = date.getFullYear() === new Date().getFullYear();
  const day = date.toLocaleDateString("tr-TR", {
    day: "2-digit",
    month: "short",
    ...(sameYear ? {} : { year: "2-digit" as const }),
  });
  const time = date.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
  return {
    label: `${day} ${time}`,
    age: fmtHoldingAge(Math.max(0, (Date.now() - parsed) / 1000)),
  };
}

function fmtPrice(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "---";
  const digits = Math.abs(value) >= 100 ? 2 : 4;
  return value.toLocaleString("en-US", {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  });
}

function numericDraft(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "";
  return String(value);
}

function normalizeDecimalInput(value: string) {
  return value.replace(",", ".").replace(/[^\d.-]/g, "");
}

function parseRiskDraft(value: string) {
  const trimmed = value.trim().replace(",", ".");
  if (!trimmed) return { value: null as number | null, error: null as string | null };
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) {
    return { value: null, error: "Geçerli sayı gir." };
  }
  return { value: parsed, error: null };
}

function mutationErrorMessage(error: unknown, fallback: string) {
  return error instanceof Error && error.message.trim() ? error.message : fallback;
}

function breakEvenState(position: Position) {
  const side = String(position.side ?? "").toLowerCase();
  if (side !== "long" && side !== "short") {
    return {
      enabled: false,
      reason: "Pozisyon yönü okunamadığı için break-even uygulanamaz.",
    };
  }
  const current = position.current_price;
  if (current == null || !Number.isFinite(current)) {
    return { enabled: false, reason: "Break-even için güncel fiyat gerekli." };
  }
  const entry = position.entry_price;
  if (!Number.isFinite(entry)) {
    return { enabled: false, reason: "Break-even için güncel fiyat gerekli." };
  }
  if (side === "long" && current <= entry) {
    return {
      enabled: false,
      reason: "Break-even için LONG pozisyon önce kâra geçmeli.",
    };
  }
  if (side === "short" && current >= entry) {
    return {
      enabled: false,
      reason: "Break-even için SHORT pozisyon önce kâra geçmeli.",
    };
  }
  return { enabled: true, reason: null };
}

function positionSideLabel(side: Position["side"]) {
  return side === "long" ? "LONG" : "SHORT";
}

function positionPnlTone(value: number | null | undefined) {
  if (value == null) return "text-white/62";
  return value >= 0 ? "text-emerald-300" : "text-red-300";
}

/**
 * A position with no positive size is not an open financial exposure. Older
 * paper-state records can briefly surface in ERROR_STATE while the worker
 * retires them; never render those missing values as a believable `$0`.
 */
function hasPositionStateError(position: Position) {
  return (
    position.lifecycle_status !== undefined &&
    position.lifecycle_status !== "OPEN"
  ) || !Number.isFinite(position.size_usd) || position.size_usd <= 0;
}

function fmtDollarValue(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "—";
  return `$${fmtMoney(value)}`;
}

function statusText(value: string | null | undefined) {
  return value ? value.replace(/_/g, " ") : "---";
}

function Layer0PositionManager({
  positions,
  totalPnl,
  loading,
}: {
  positions: Position[];
  totalPnl: number;
  loading: boolean;
}) {
  const closePosition = useClosePaperPosition();
  const updateRiskPlan = useUpdatePaperPositionRiskPlan();
  const [selectedPosition, setSelectedPosition] = useState<Position | null>(null);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());

  const totalSize = useMemo(
    () => positions.reduce((sum, position) => sum + (position.size_usd ?? 0), 0),
    [positions],
  );
  const invalidPositions = useMemo(
    () => positions.filter(hasPositionStateError),
    [positions],
  );
  const bookDataReady = invalidPositions.length === 0;
  useEffect(() => {
    setExpandedIds((current) => {
      const validIds = new Set(positions.map((position) => position.id));
      const next = new Set([...current].filter((id) => validIds.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [positions]);

  const toggleExpanded = (positionId: string) => {
    setExpandedIds((current) => {
      const next = new Set(current);
      if (next.has(positionId)) {
        next.delete(positionId);
      } else {
        next.add(positionId);
      }
      return next;
    });
  };

  return (
    <div className="layer0-card layer0-position-center relative flex min-h-0 flex-1 flex-col overflow-hidden border-accent-cyan/20 bg-[radial-gradient(circle_at_82%_10%,rgba(34,211,238,0.12),transparent_34%),linear-gradient(180deg,rgba(3,12,24,0.88),rgba(2,6,13,0.96))] shadow-[0_0_54px_rgba(34,211,238,0.08),inset_0_1px_0_rgba(255,255,255,0.05)]">
      <div className="pointer-events-none absolute inset-x-4 top-0 h-px bg-gradient-to-r from-transparent via-accent-cyan/45 to-transparent" />
      <div className="relative flex items-start justify-between gap-3 border-b border-accent-cyan/10 pb-3">
        <div>
          <div className="text-[15px] font-semibold uppercase tracking-[0.18em] text-white/88">
            Açık Pozisyonlar
          </div>
        </div>
        <div className="rounded-full border border-white/10 bg-white/[0.035] px-2.5 py-1 text-[9px] font-semibold uppercase tracking-widest text-white/42">
          PAPER_SAFE
        </div>
      </div>

      <div className="relative mt-3 grid grid-cols-3 gap-1.5">
        <PositionMetric
          label="Açık"
          value={
            loading
              ? "..."
              : bookDataReady
                ? String(positions.length)
                : `${positions.length - invalidPositions.length}/${positions.length}`
          }
          tone={bookDataReady ? "text-white/88" : "text-amber-200"}
        />
        <PositionMetric
          label="Açık P&L"
          value={loading ? "..." : bookDataReady ? fmtSignedMoney(totalPnl) : "VERİ HATASI"}
          tone={bookDataReady ? positionPnlTone(totalPnl) : "text-amber-200"}
        />
        <PositionMetric
          label="Büyüklük"
          value={loading ? "..." : bookDataReady ? fmtMoneyCompact(totalSize) : "VERİ HATASI"}
          tone={bookDataReady ? "text-white/88" : "text-amber-200"}
        />
      </div>

      {invalidPositions.length ? (
        <div
          role="status"
          className="relative mt-2 rounded-lg border border-amber-400/30 bg-amber-400/[0.08] px-3 py-2 text-[10px] leading-4 text-amber-100/85"
        >
          {invalidPositions.length} pozisyon kaydında kullanılabilir büyüklük yok. Bu kayıtlar
          risk hesabına dahil edilmez; worker güvenli state onarımı yapıyor.
        </div>
      ) : null}

      <div className="relative mt-3 min-h-0 flex-1 overflow-y-auto pr-1">
        {positions.length ? (
          <div className="space-y-1.5">
            {positions.map((position) => (
              <PositionCard
                key={position.id}
                position={position}
                expanded={expandedIds.has(position.id)}
                onToggle={() => toggleExpanded(position.id)}
                onManage={() => setSelectedPosition(position)}
              />
            ))}
          </div>
        ) : (
          <div className="rounded-xl border border-white/10 bg-white/[0.035] px-3 py-3 text-sm text-white/50">
            Açık pozisyon yok.
          </div>
        )}
      </div>

      {selectedPosition ? (
        <PositionManageModal
          position={selectedPosition}
          closePosition={closePosition}
          updateRiskPlan={updateRiskPlan}
          onClose={() => setSelectedPosition(null)}
        />
      ) : null}
    </div>
  );
}

function PositionMetric({
  label,
  value,
  tone = "text-white/88",
}: {
  label: string;
  value: string;
  tone?: string;
}) {
  return (
    <div className="rounded-lg border border-accent-cyan/15 bg-cyan-950/20 px-2 py-1.5 shadow-[inset_0_1px_0_rgba(255,255,255,0.035)]">
      <div className="text-[8px] uppercase tracking-[0.18em] text-white/34">{label}</div>
      <div className={`mt-0.5 truncate font-mono text-[13px] font-bold tabular-nums ${tone}`}>
        {value}
      </div>
    </div>
  );
}

function PositionCard({
  position,
  expanded,
  onToggle,
  onManage,
}: {
  position: Position;
  expanded: boolean;
  onToggle: () => void;
  onManage: () => void;
}) {
  const stateError = hasPositionStateError(position);
  const pnl = stateError ? null : position.unrealized_pnl_usd;
  const openedStamp = fmtOpenedStamp(position.opened_at);
  const isLong = position.side === "long";
  const accentClass = stateError
    ? "border-amber-300/30 bg-[linear-gradient(135deg,rgba(120,75,10,0.2),rgba(1,7,13,0.94))] shadow-[0_0_22px_rgba(245,158,11,0.08)]"
    : isLong
    ? "border-emerald-300/25 bg-[radial-gradient(circle_at_0%_0%,rgba(16,185,129,0.13),transparent_36%),linear-gradient(135deg,rgba(4,18,18,0.88),rgba(1,7,13,0.94))] shadow-[0_0_22px_rgba(16,185,129,0.08),inset_0_1px_0_rgba(255,255,255,0.04)]"
    : "border-rose-300/30 bg-[radial-gradient(circle_at_0%_0%,rgba(244,63,94,0.14),transparent_36%),linear-gradient(135deg,rgba(20,6,16,0.88),rgba(1,7,13,0.94))] shadow-[0_0_22px_rgba(244,63,94,0.08),inset_0_1px_0_rgba(255,255,255,0.04)]";
  const badgeClass = stateError
    ? "border-amber-300/35 bg-amber-300/10 text-amber-200"
    : isLong
    ? "border-emerald-300/35 bg-emerald-300/10 text-emerald-200 shadow-[0_0_16px_rgba(16,185,129,0.14)]"
    : "border-rose-300/35 bg-rose-300/10 text-rose-200 shadow-[0_0_16px_rgba(244,63,94,0.14)]";

  return (
    <article
      onClick={onToggle}
      className={`group cursor-pointer rounded-xl border p-2.5 transition-[border-color,box-shadow,transform] duration-200 hover:-translate-y-0.5 ${accentClass}`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[15px] font-bold text-white/94">{position.symbol}</span>
            <span
              className={`rounded-md border px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-widest ${badgeClass}`}
            >
              {stateError ? "VERİ HATASI" : positionSideLabel(position.side)}
            </span>
            <span className="rounded border border-accent-cyan/30 bg-accent-cyan/10 px-1.5 py-0.5 text-[10px] uppercase tracking-widest text-accent-cyan/80">
              {String(position.timeframe ?? "--").toUpperCase()}
            </span>
          </div>
          {openedStamp ? (
            <div className="mt-1.5 flex items-center gap-1.5 text-[9px] uppercase tracking-[0.14em] text-white/34">
              <svg
                viewBox="0 0 12 12"
                className="h-2.5 w-2.5 shrink-0 text-white/28"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.2"
                aria-hidden
              >
                <circle cx="6" cy="6" r="4.4" />
                <path d="M6 3.8V6l1.7 1.1" strokeLinecap="round" />
              </svg>
              <span className="font-mono tabular-nums text-white/44">{openedStamp.label}</span>
              <span className="text-white/20">·</span>
              <span>{openedStamp.age}</span>
            </div>
          ) : null}
          <div className="mt-2 grid grid-cols-3 gap-1.5">
            <PositionMiniValue label="Entry" value={fmtPrice(position.entry_price)} />
            <PositionMiniValue label="Current" value={stateError ? "—" : fmtPrice(position.current_price)} />
            <PositionMiniValue label="Size" value={stateError ? "—" : fmtDollarValue(position.size_usd)} />
          </div>
        </div>
        <div className="text-right">
          <div className={`font-mono text-base font-black tabular-nums ${positionPnlTone(pnl)}`}>
            {fmtSignedMoney(pnl)}
          </div>
          <div className="mt-0.5 text-[9px] uppercase tracking-widest text-white/32">Açık P&L</div>
        </div>
      </div>

      <div className="mt-2 flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation();
            onToggle();
          }}
          className="rounded-lg border border-white/10 bg-white/[0.035] px-2.5 py-1.5 text-[9px] font-semibold uppercase tracking-[0.18em] text-white/46 transition-colors hover:border-accent-cyan/30 hover:text-accent-cyan"
        >
          {expanded ? "Detay Kapat" : "Detay"}
        </button>
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation();
            onManage();
          }}
          className="rounded-lg border border-accent-cyan/30 bg-accent-cyan/10 px-3 py-1.5 text-[10px] font-semibold uppercase tracking-[0.18em] text-accent-cyan transition-colors hover:border-accent-cyan/50 hover:bg-accent-cyan/20"
        >
          Yönet
        </button>
      </div>

      {expanded ? (
        <div className="mt-2 border-t border-white/[0.07] pt-2">
          <div className="grid grid-cols-2 gap-1.5 text-[11px]">
            <PositionField label="SL" value={fmtPrice(position.sl)} tone={position.sl == null ? "text-amber-200" : "text-white/76"} />
            <PositionField label="TP" value={fmtPrice(position.tp)} tone={position.tp == null ? "text-amber-200" : "text-white/76"} />
            <PositionField label="Lifecycle" value={statusText(position.lifecycle_status)} />
            <PositionField label="Time-stop" value={statusText(position.time_stop_status)} />
            <PositionField label="Açılış" value={openedStamp?.label ?? "---"} />
            <PositionField label="Süre" value={openedStamp?.age ?? "---"} />
          </div>
          <div className="mt-2 flex items-center justify-between gap-2 text-[9px] uppercase tracking-widest">
            <span className="rounded border border-white/10 bg-white/[0.03] px-2 py-1 text-white/38">
              PAPER_SAFE
            </span>
            <span className="min-w-0 truncate font-mono text-white/30">
              ID {position.id}
            </span>
          </div>
        </div>
      ) : null}
    </article>
  );
}

function PositionMiniValue({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0 rounded-lg border border-white/[0.06] bg-black/18 px-2 py-1">
      <div className="text-[8px] uppercase tracking-[0.16em] text-white/30">{label}</div>
      <div className="mt-0.5 truncate font-mono text-[11px] font-semibold tabular-nums text-white/74">
        {value}
      </div>
    </div>
  );
}

function PositionField({
  label,
  value,
  tone = "text-white/68",
}: {
  label: string;
  value: string;
  tone?: string;
}) {
  return (
    <div className="min-w-0 rounded-lg border border-white/[0.06] bg-white/[0.025] px-2 py-1.5">
      <div className="text-[8px] uppercase tracking-[0.18em] text-white/30">{label}</div>
      <div className={`mt-0.5 truncate font-mono text-[11px] tabular-nums ${tone}`}>
        {value}
      </div>
    </div>
  );
}

function PositionManageModal({
  position,
  closePosition,
  updateRiskPlan,
  onClose,
}: {
  position: Position;
  closePosition: ReturnType<typeof useClosePaperPosition>;
  updateRiskPlan: ReturnType<typeof useUpdatePaperPositionRiskPlan>;
  onClose: () => void;
}) {
  const [slDraft, setSlDraft] = useState(numericDraft(position.sl));
  const [tpDraft, setTpDraft] = useState(numericDraft(position.tp));
  const [actionOpen, setActionOpen] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const [closeCode, setCloseCode] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setSlDraft(numericDraft(position.sl));
    setTpDraft(numericDraft(position.tp));
    setActionOpen(false);
    setConfirmClose(false);
    setNotice(null);
    setError(null);
  }, [position]);

  const beState = breakEvenState(position);
  const openedStamp = fmtOpenedStamp(position.opened_at);

  const saveRiskPlan = () => {
    const parsedSl = parseRiskDraft(slDraft);
    const parsedTp = parseRiskDraft(tpDraft);
    if (parsedSl.error || parsedTp.error) {
      setNotice(null);
      setError(parsedSl.error ?? parsedTp.error);
      return;
    }
    setError(null);
    updateRiskPlan.mutate(
      {
        positionId: position.id,
        body: { sl: parsedSl.value, tp: parsedTp.value },
      },
      {
        onSuccess: (result) => {
          setSlDraft(numericDraft(result.sl));
          setTpDraft(numericDraft(result.tp));
          setNotice("Risk planı güncellendi.");
          setConfirmClose(false);
        },
        onError: (mutationError) => {
          setNotice(null);
          setError(mutationErrorMessage(mutationError, "Risk planı güncellenemedi."));
        },
      },
    );
  };

  const fullClose = () => {
    if (!confirmClose) {
      setError(null);
      api
        .prepareClosePosition(position.id)
        .then((proposal) => {
          setCloseCode(proposal.code);
          setConfirmClose(true);
          setNotice(`${proposal.summary} Onay için 2 dakika var.`);
        })
        .catch((prepareError: unknown) =>
          setError(mutationErrorMessage(prepareError, "Kapatma önerisi alınamadı.")),
        );
      return;
    }
    setError(null);
    setConfirmClose(false);
    closePosition.mutate(closeCode, {
      onSuccess: () => {
        setNotice("Pozisyon kapatma isteği backend'e iletildi.");
        onClose();
      },
      onError: (mutationError) => {
        setError(mutationErrorMessage(mutationError, "Pozisyon kapatma başarısız oldu."));
      },
    });
  };

  return (
    <div className="fixed inset-0 z-[120] flex items-end justify-center bg-black/62 px-3 pb-[calc(0.75rem_+_env(safe-area-inset-bottom))] pt-16 backdrop-blur-sm sm:items-center sm:p-3">
      <div className="max-h-[calc(100dvh_-_6.5rem_-_env(safe-area-inset-bottom))] w-full max-w-2xl overflow-hidden rounded-2xl border border-accent-cyan/20 bg-[#040b14]/95 shadow-[0_28px_90px_rgba(0,0,0,0.55),0_0_60px_rgba(34,211,238,0.13)] sm:max-h-[92dvh]">
        <div className="flex items-start justify-between gap-3 border-b border-white/[0.08] px-4 py-3">
          <div>
            <div className="text-sm font-semibold uppercase tracking-[0.2em] text-white/88">
              Pozisyon Yönet
            </div>
            <div className="mt-1 text-[11px] uppercase tracking-widest text-accent-cyan/70">
              {position.symbol} · {positionSideLabel(position.side)} · {position.timeframe ?? "--"}
            </div>
            {openedStamp ? (
              <div className="mt-1 text-[10px] uppercase tracking-widest text-white/38">
                Açılış {openedStamp.label} · {openedStamp.age}
              </div>
            ) : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="grid h-8 w-8 place-items-center rounded-lg border border-white/10 bg-white/[0.035] text-white/58 transition-colors hover:border-white/22 hover:text-white"
            aria-label="Kapat"
          >
            ×
          </button>
        </div>

        <div className="max-h-[calc(100dvh_-_11rem_-_env(safe-area-inset-bottom))] overflow-y-auto p-4 pb-[calc(80px_+_env(safe-area-inset-bottom))] sm:max-h-[calc(92dvh_-_64px)] sm:pb-4">
          <div className="grid gap-2 sm:grid-cols-3">
            <PositionMetric label="Entry" value={fmtPrice(position.entry_price)} />
            <PositionMetric label="Current" value={fmtPrice(position.current_price)} />
            <PositionMetric label="Size" value={`$${fmtMoney(position.size_usd)}`} />
            <PositionMetric
              label="P&L"
              value={fmtSignedMoney(position.unrealized_pnl_usd)}
              tone={positionPnlTone(position.unrealized_pnl_usd)}
            />
            <PositionMetric label="SL" value={fmtPrice(position.sl)} tone={position.sl == null ? "text-amber-200" : "text-white/88"} />
            <PositionMetric label="TP" value={fmtPrice(position.tp)} tone={position.tp == null ? "text-amber-200" : "text-white/88"} />
          </div>

          {position.lifecycle_status ? (
            <div className="mt-3 rounded-xl border border-white/[0.08] bg-white/[0.025] px-3 py-2 text-[11px] uppercase tracking-widest text-white/42">
              lifecycle: <span className="text-white/72">{statusText(position.lifecycle_status)}</span>
            </div>
          ) : null}

          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <label className="space-y-1.5">
              <span className="text-[10px] uppercase tracking-[0.18em] text-white/40">
                Stop Loss
              </span>
              <input
                value={slDraft}
                onChange={(event) => setSlDraft(normalizeDecimalInput(event.target.value))}
                inputMode="decimal"
                placeholder="örn. 63800.5"
                className="w-full rounded-xl border border-white/10 bg-black/28 px-3 py-2 font-mono text-sm text-white/86 outline-none transition-colors focus:border-accent-cyan/45"
              />
            </label>
            <label className="space-y-1.5">
              <span className="text-[10px] uppercase tracking-[0.18em] text-white/40">
                Take Profit
              </span>
              <input
                value={tpDraft}
                onChange={(event) => setTpDraft(normalizeDecimalInput(event.target.value))}
                inputMode="decimal"
                placeholder="örn. 67250"
                className="w-full rounded-xl border border-white/10 bg-black/28 px-3 py-2 font-mono text-sm text-white/86 outline-none transition-colors focus:border-accent-cyan/45"
              />
            </label>
          </div>

          <div className="mt-4 grid gap-2 sm:flex sm:flex-wrap sm:items-center">
            <button
              type="button"
              onClick={saveRiskPlan}
              disabled={updateRiskPlan.isPending}
              className="w-full rounded-xl border border-accent-cyan/30 bg-accent-cyan/10 px-3 py-2 text-[10px] font-semibold uppercase tracking-[0.18em] text-accent-cyan transition-colors hover:border-accent-cyan/50 disabled:cursor-not-allowed disabled:border-white/10 disabled:bg-white/[0.035] disabled:text-white/32 sm:w-auto"
            >
              {updateRiskPlan.isPending ? "Kaydediliyor..." : "Risk Planı Kaydet"}
            </button>
            <button
              type="button"
              onClick={() => {
                if (!beState.enabled) return;
                setSlDraft(numericDraft(position.entry_price));
                setNotice("Break-even SL alanına yazıldı. Kaydetmek için Risk Planı Kaydet'e bas.");
                setError(null);
                setConfirmClose(false);
              }}
              disabled={!beState.enabled}
              title={beState.enabled ? "Stop loss'u entry seviyesine hazırla." : beState.reason ?? undefined}
              className="w-full rounded-xl border border-emerald-300/30 bg-emerald-300/10 px-3 py-2 text-[10px] font-semibold uppercase tracking-[0.18em] text-emerald-200 transition-colors hover:border-emerald-300/40 disabled:cursor-not-allowed disabled:border-white/10 disabled:bg-white/[0.035] disabled:text-white/30 sm:w-auto"
            >
              Break-even
            </button>
            <div className="relative w-full sm:w-auto">
              <button
                type="button"
                onClick={() => setActionOpen((value) => !value)}
                className="w-full rounded-xl border border-red-300/30 bg-red-300/10 px-3 py-2 text-[10px] font-semibold uppercase tracking-[0.18em] text-red-200 transition-colors hover:border-red-300/40 sm:w-auto"
              >
                Kapat / Azalt
              </button>
              {actionOpen ? (
                <div className="absolute bottom-full left-0 z-10 mb-2 w-64 overflow-hidden rounded-xl border border-white/10 bg-[#050b14] shadow-2xl">
                  <button
                    type="button"
                    disabled
                    className="block w-full px-3 py-2 text-left text-xs text-white/30"
                  >
                    %25 azalt
                    <span className="mt-0.5 block text-[10px] text-white/24">
                      Partial close backend endpoint bekleniyor.
                    </span>
                  </button>
                  <button
                    type="button"
                    disabled
                    className="block w-full border-t border-white/[0.06] px-3 py-2 text-left text-xs text-white/30"
                  >
                    %50 azalt
                    <span className="mt-0.5 block text-[10px] text-white/24">
                      Partial close backend endpoint bekleniyor.
                    </span>
                  </button>
                  <button
                    type="button"
                    onClick={fullClose}
                    disabled={closePosition.isPending}
                    className="block w-full border-t border-white/[0.06] px-3 py-2 text-left text-xs font-semibold text-red-200 transition-colors hover:bg-red-400/10 disabled:opacity-50"
                  >
                    {closePosition.isPending
                      ? "Kapatılıyor..."
                      : confirmClose
                        ? "Onayla"
                        : "Tamamını kapat"}
                  </button>
                </div>
              ) : null}
            </div>
          </div>

          {!beState.enabled && beState.reason ? (
            <div className="mt-2 rounded-xl border border-white/[0.08] bg-white/[0.03] px-3 py-2 text-xs text-white/46">
              {beState.reason}
            </div>
          ) : null}

          {notice ? (
            <div className="mt-3 rounded-xl border border-accent-cyan/20 bg-accent-cyan/10 px-3 py-2 text-xs text-accent-cyan/80">
              {notice}
            </div>
          ) : null}
          {error ? (
            <div className="mt-3 rounded-xl border border-red-300/20 bg-red-400/10 px-3 py-2 text-xs text-red-200">
              {error}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/** Layer 0 navigasyon şeridi — durum kartı kaldırıldı, geçişler sütunun altında kalır. */
function Layer0NavigationActions({
  hero,
  onNavigate,
}: {
  hero: Layer0HeroProps;
  onNavigate: (layer: 0 | 1 | 2 | 3) => void;
}) {
  return (
    <div className="brain-matrix-actions mt-auto shrink-0">
      <button type="button" onClick={() => onNavigate(1)}>
        Heart radar
      </button>
      <button type="button" onClick={() => onNavigate(3)}>
        Conscious
      </button>
      <a href={hero.scans.risk.href ?? "/dashboard#risk_gate"}>Risk gate</a>
    </div>
  );
}

export function Layer0ReporterAgent({
  hero,
  onNavigate,
}: {
  hero: Layer0HeroProps;
  onNavigate: (layer: 0 | 1 | 2 | 3) => void;
}) {
  const briefing = useAgentBriefing();
  const chat = useChat();
  const paper = usePaperTradingState();
  const snapshot = useDataSnapshot();
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const voiceStreamRef = useRef<LocalVoiceStreamHandle | null>(null);
  const pttTextRef = useRef("");
  const [messages, setMessages] = useState<ReporterMessage[]>([]);
  const [input, setInput] = useState("");
  // Tek kontrol: "Sessiz". Varsayilan sesli mod (otomatik TTS + bas-konus acik).
  // Sessizde: TTS yok, mikrofon yok — kalabalik ortam icin yaziyla calisir.
  const [silent, setSilent] = useState(false);
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [voiceLoading, setVoiceLoading] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [micReady, setMicReady] = useState(false);
  const [liveTranscript, setLiveTranscript] = useState("");
  // Gerçek SSE akış fazı: pending = ilk parça bekleniyor, streaming = parçalar akıyor.
  const [streamPhase, setStreamPhase] = useState<"idle" | "pending" | "streaming">("idle");
  const streamAbortRef = useRef<AbortController | null>(null);
  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  // Kullanıcı yukarı scroll ettiyse otomatik dibe çekme kapanır (okumayı bozma).
  const stickToBottomRef = useRef(true);
  const silentRef = useRef(false);
  const listeningRef = useRef(false);
  const speakingRef = useRef(false);
  const chatPendingRef = useRef(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const speechRunRef = useRef(0);
  const audioUnlockedRef = useRef(false);

  // Tarayıcı autoplay politikası: ilk kullanıcı etkileşiminde sessiz bir
  // audio çalarak Piper çıktısının audio elementinden oynatılmasına izin ver.
  const unlockAudio = useCallback(() => {
    if (audioUnlockedRef.current) return;
    audioUnlockedRef.current = true;
    try {
      // Keep the same media element that receives Piper's WAV.  A temporary
      // element can satisfy the click gesture, but the later element created
      // after the network request is treated as autoplay and stops silently.
      const audio = audioRef.current ?? new Audio();
      audioRef.current = audio;
      audio.src =
        "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
      void audio.play().catch(() => {});
    } catch {
      // yut — autoplay yine de engellenmişse sonraki adımlar normal akışa düşer
    }
  }, []);

  useEffect(() => {
    window.addEventListener("pointerdown", unlockAudio, { passive: true });
    window.addEventListener("keydown", unlockAudio);
    window.addEventListener("touchstart", unlockAudio, { passive: true });
    return () => {
      window.removeEventListener("pointerdown", unlockAudio);
      window.removeEventListener("keydown", unlockAudio);
      window.removeEventListener("touchstart", unlockAudio);
    };
  }, [unlockAudio]);

  useEffect(() => {
    setMicReady(
      Boolean(getSpeechRecognition()) ||
        Boolean("mediaDevices" in navigator && typeof WebSocket !== "undefined"),
    );
    return () => {
      speechRunRef.current += 1;
      audioRef.current?.pause();
      audioRef.current = null;
      if (audioUrlRef.current) {
        window.URL.revokeObjectURL(audioUrlRef.current);
        audioUrlRef.current = null;
      }
      setSpeaking(false);
      setVoiceLoading(false);
      try {
        recognitionRef.current?.stop();
      } catch {
        // yut
      }
      recognitionRef.current = null;
      voiceStreamRef.current?.stop();
      voiceStreamRef.current = null;
      streamAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    silentRef.current = silent;
  }, [silent]);

  useEffect(() => {
    listeningRef.current = listening;
  }, [listening]);

  useEffect(() => {
    speakingRef.current = speaking;
  }, [speaking]);


  const briefingData = briefing.data as AgentBriefingWithExecutive | undefined;
  const executive = briefingData?.executive ?? null;
  const timelineSummary = briefingData?.world_brief?.timeline_summary?.trim() ?? "";
  const timelineRows = briefingData?.world_brief?.event_timeline ?? [];
  const premiumBrief = briefingData?.premium_brief;
  const premiumModeLabel = premiumBrief?.mode === "ALERT"
    ? "SON DAKİKA"
    : premiumBrief?.mode === "DELTA"
      ? "GÜNCELLENDİ"
      : "GÜNCEL";

  const briefingText = useMemo(() => {
    if (executive) {
      return localizeBriefText(
        `${executive.headline} ${executive.narrative} Tavsiyem: ${executive.recommendation}`,
      );
    }
    const headlines = briefingData?.headlines ?? [];
    if (!headlines.length) return "Briefing bekleniyor. Bir sonraki veri cycle'i okunuyor.";
    return headlines
      .slice(0, 4)
      .map((item) => localizeBriefText(`${CATEGORY_LABEL[item.category] ?? item.category}: ${item.title}`))
      .join(". ");
  }, [briefingData?.headlines, executive]);

  const voiceTimeline = timelineRows
    .filter((row) => row.phase !== "NEWS")
    .slice(0, 3)
    .map((row) => `${String(row.source ?? "haber kaynağı")}: ${String(row.title ?? "başlık yok")}`)
    .join(". ");
  const premiumVoiceText = premiumBrief
    ? [
        premiumBrief.alert,
        premiumBrief.report || premiumBrief.main_idea,
      ].filter(Boolean).join(". ")
    : "";
  const voiceBriefingText = premiumVoiceText
    ? premiumVoiceText
      : timelineSummary
        ? `${briefingText} Dünya olay zinciri: ${timelineSummary}${voiceTimeline ? ` Öne çıkan haberler: ${voiceTimeline}` : ""}`
        : briefingText;

  const dataQualityPulse = useMemo<Layer0DataQualityPulse | null>(() => {
    const dqs = selectDqs(snapshot.data);
    if (!dqs) return null;
    const meta = selectSnapshotMeta(snapshot.data);
    const generatedAt = meta?.generated_at ? Date.parse(meta.generated_at) : NaN;
    const ageSeconds = Number.isFinite(generatedAt)
      ? Math.max(0, (Date.now() - generatedAt) / 1000)
      : null;
    return {
      score: dqs.score,
      status: dqs.status,
      freshness: dqs.freshness,
      completeness: dqs.completeness,
      drift: dqs.drift,
      reconciliation: dqs.reconciliation,
      decisionUsage: dqs.decision_usage,
      // Backend-türetilmiş (DqsBreakdown.stress_score); eski/uyumsuz yanıt
      // ihtimaline karşı sabit nötr varsayılan — burada YENİDEN hesaplanmaz.
      stressScore: dqs.stress_score ?? 0.25,
      ageLabel: ageSeconds == null ? "snapshot bekleniyor" : `${fmtAge(ageSeconds)} önce`,
    };
  }, [snapshot.data]);

  const clearAudioPlayback = (preserveElement = false) => {
    audioRef.current?.pause();
    if (!preserveElement) audioRef.current = null;
    if (audioUrlRef.current) {
      window.URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
  };

  const speak = async (text: string, interactive = false) => {
    const cleanText = cleanForVoice(text);
    if (silentRef.current || !cleanText || typeof window === "undefined") {
      return false;
    }

    if (interactive) unlockAudio();

    const runId = speechRunRef.current + 1;
    speechRunRef.current = runId;
    setVoiceError(null);
    setVoiceLoading(true);
    setSpeaking(false);
    // Preserve the element unlocked by the user's click so the Piper WAV is
    // allowed to play after the asynchronous API response arrives.
    clearAudioPlayback(interactive);
    try {
      const audioBlob = await api.voiceSpeak({ text: cleanText }, interactive);
      if (speechRunRef.current !== runId) return false;

      const audioUrl = window.URL.createObjectURL(audioBlob);
      const audio = audioRef.current ?? new Audio();
      audio.src = audioUrl;
      audioRef.current = audio;
      audioUrlRef.current = audioUrl;
      audio.onended = () => {
        if (speechRunRef.current !== runId) return;
        setSpeaking(false);
        clearAudioPlayback();
      };
      audio.onerror = () => {
        if (speechRunRef.current !== runId) return;
        setSpeaking(false);
        setVoiceError("Ses üretilemedi.");
        clearAudioPlayback();
      };

      setVoiceLoading(false);
      setSpeaking(true);
      await audio.play();
      return true;
    } catch {
      if (speechRunRef.current !== runId) return false;
      setVoiceLoading(false);
      setSpeaking(false);
      clearAudioPlayback();
      setVoiceError("Yerel ses üretilemedi.");
      return false;
    }
  };

  const readBriefing = () => {
    if (!voiceBriefingText.trim()) return;
    unlockAudio();
    // Yalnızca kullanıcının o anda gördüğü metni oku. Brief polling'i sırasında
    // eski metnin otomatik olarak kuyruğa girmesi ses ile ekranın ayrışmasına
    // neden oluyordu; brief artık kendiliğinden okunmaz.
    setVoiceError(null);
    void speak(voiceBriefingText, true);
  };

  // Gönderim kilidi: stream sürerken ya da non-stream fallback beklerken yeni soru yok.
  const chatBusy = streamPhase !== "idle" || chat.isPending;

  useEffect(() => {
    chatPendingRef.current = chatBusy;
  }, [chatBusy]);

  // Transcript'in son agent mesajını (aktif akış balonu) günceller. Append-only
  // yapı + chatBusy kilidi sayesinde aktif balon her zaman listenin sonundadır.
  const patchLastAgent = (patch: (message: ReporterMessage) => ReporterMessage) => {
    setMessages((items) => {
      const last = items[items.length - 1];
      if (!last || last.role !== "agent") return items;
      return [...items.slice(0, -1), patch(last)];
    });
  };

  const streamStatusLabel = (status: ChatStreamStatus) => {
    if (status.stage === "llm") {
      return status.source === "ollama" ? "Yerel model yaziyor..." : "Cevap yaziliyor...";
    }
    if (status.stage === "grounded") return "Kanitlar toplandi, cevap hazirlaniyor...";
    return "Sistem state okunuyor...";
  };

  const finalizeAgent = (response: ChatResponse) => {
    patchLastAgent((m) => ({
      ...m,
      streaming: false,
      status: undefined,
      // done OTORİTE: biriken delta metni done.answer ile DEĞİŞTİRİLİR
      // (kesinti/bulgu-düşürme düzeltmeleri backend'de answer'a işlenir).
      text: response.answer,
      meta: response,
    }));
    // Sesli modda cevabi otomatik oku; sessizde sessizce gecer (yazi-only).
    void speak(response.answer);
  };

  const failAgent = (note: string) => {
    patchLastAgent((m) => ({
      ...m,
      streaming: false,
      status: undefined,
      text: m.text.trim() ? `${m.text}\n\n(${note})` : note,
    }));
  };

  // Stream hiç başlayamadıysa (endpoint yok / ağ hatası) eski non-stream POST /chat
  // ile aynı soruyu dener — cevap kaybolmaz, sadece canlı akış olmaz.
  const fallbackNonStream = (text: string, history: ChatTurn[]) => {
    chat.mutate({ message: text, history }, {
      onSuccess: (response) => finalizeAgent(response),
      onError: () => {
        const fallback =
          "API chat yaniti alinamadi. Katman 0 sadece mevcut backend verisine bagli calisir; baglanti gelince soruyu yeniden cevaplayabilirim.";
        failAgent(fallback);
        void speak(fallback);
      },
    });
  };

  const runChatStream = async (text: string, history: ChatTurn[]) => {
    streamAbortRef.current?.abort();
    const controller = new AbortController();
    streamAbortRef.current = controller;
    setStreamPhase("pending");
    let sawDelta = false;
    try {
      const done = await streamChat(
        { message: text, history },
        {
          onStatus: (status) =>
            patchLastAgent((m) =>
              m.streaming ? { ...m, status: streamStatusLabel(status) } : m,
            ),
          onDelta: (chunk) => {
            sawDelta = true;
            setStreamPhase("streaming");
            patchLastAgent((m) =>
              m.streaming ? { ...m, status: undefined, text: m.text + chunk } : m,
            );
          },
        },
        controller.signal,
      );
      if (done) {
        finalizeAgent(done);
      } else if (sawDelta) {
        failAgent("Baglanti akis ortasinda kesildi — cevabin kalan kismi gelmedi.");
      } else {
        fallbackNonStream(text, history);
      }
    } catch {
      if (controller.signal.aborted) return;
      if (sawDelta) {
        failAgent("Baglanti akis ortasinda kesildi — cevabin kalan kismi gelmedi.");
      } else {
        fallbackNonStream(text, history);
      }
    } finally {
      if (streamAbortRef.current === controller) {
        setStreamPhase("idle");
      }
    }
  };

  const send = (message: string) => {
    const text = message.trim();
    if (!text || chatBusy) return;
    setLiveTranscript("");
    // Son turlar backend LLM bağlamına gider — takip sorusu ("peki neden?")
    // önceki cevabıyla birlikte anlaşılır. Yeni soru history'ye girmez.
    const history = messages
      .slice(-6)
      .filter((m) => m.text.trim())
      .map((m) => ({ role: m.role, text: m.text.slice(0, 500) }));
    // Soru + boş agent balonu birlikte eklenir; eski mesajlar SABİT kalır,
    // yalnız yeni balon akar (owner şikayeti: eski yazı yeniden akıyordu).
    setMessages((items) => [
      ...items,
      { role: "user", text },
      { role: "agent", text: "", streaming: true, status: "Sistem state okunuyor..." },
    ]);
    setInput("");
    void runChatStream(text, history);
  };

  // Tum ses cikisini durdur (TTS + audio). Bas-konus baslarken ve Sessiz'e
  // gecerken cagrilir.
  const stopAllVoice = () => {
    speechRunRef.current += 1;
    clearAudioPlayback();
    setSpeaking(false);
    setVoiceLoading(false);
  };

  // ── Bas-konus (push-to-talk) ───────────────────────────────────────────────
  // Önce VoiceStudio'nun yerel PCM akışı denenir. Servis yoksa mevcut tarayıcı
  // tanıma yolu çalışır; böylece eski kullanım bozulmadan kalır.
  const startBrowserRecognition = () => {
    const Recognition = getSpeechRecognition();
    if (!Recognition) {
      setVoiceError("Yerel ses tanıma kullanılamıyor; aşağıdan yazarak sorabilirsin.");
      return;
    }
    stopAllVoice();
    const recognition = new Recognition();
    recognition.lang = "tr-TR";
    recognition.interimResults = true;
    recognition.continuous = true;
    recognition.maxAlternatives = 1;
    pttTextRef.current = "";
    setLiveTranscript("");
    recognition.onresult = (event) => {
      let full = "";
      for (let i = 0; i < event.results.length; i += 1) {
        full += event.results[i]?.[0]?.transcript ?? "";
      }
      pttTextRef.current = full;
      setLiveTranscript(full);
    };
    recognition.onerror = () => {
      setListening(false);
      recognitionRef.current = null;
    };
    recognition.onend = () => {
      setListening(false);
      const text = pttTextRef.current.trim();
      pttTextRef.current = "";
      recognitionRef.current = null;
      if (text) send(text);
    };
    recognitionRef.current = recognition;
    setListening(true);
    try {
      recognition.start();
    } catch {
      setListening(false);
      recognitionRef.current = null;
    }
  };

  const startPushToTalk = () => {
    if (silentRef.current) return;
    if (listeningRef.current || chatPendingRef.current) return;
    stopAllVoice();
    setVoiceError(null);
    void startLocalVoiceStream({
      onPartial: (text) => {
        setListening(true);
        setLiveTranscript(text);
      },
      onFinal: (text) => {
        voiceStreamRef.current = null;
        setListening(false);
        setLiveTranscript("");
        if (text) send(text);
      },
      onStatus: (stage) => {
        setListening(true);
        if (stage === "loading" || stage === "downloading") {
          setVoiceError("Yerel Türkçe ses modeli hazırlanıyor...");
        } else {
          setVoiceError(null);
        }
      },
      onError: (message) => {
        setListening(false);
        setVoiceError(message);
      },
    }).then((handle) => {
      if (handle) {
        voiceStreamRef.current = handle;
        setListening(true);
        return;
      }
      if (!silentRef.current && !chatPendingRef.current) startBrowserRecognition();
    });
  };

  const stopPushToTalk = () => {
    if (voiceStreamRef.current) {
      setListening(false);
      voiceStreamRef.current.stop();
      return;
    }
    const recognition = recognitionRef.current;
    if (!recognition) return;
    try {
      recognition.stop();
    } catch {
      setListening(false);
      recognitionRef.current = null;
    }
  };

  // Çift dokunma ile aç/kapa: dinliyorsa durdur (toplanan metni gönderir),
  // değilse başlat. Holograma basili-tut KALDIRILDI (mobilde bağlam menüsü).
  const toggleListen = () => {
    if (listeningRef.current) {
      stopPushToTalk();
    } else {
      startPushToTalk();
    }
  };


  // Sessiz'e gecince: suren TTS'i ve aktif dinlemeyi durdur (yazi-only mod).
  const enterSilent = () => {
    stopAllVoice();
    try {
      recognitionRef.current?.stop();
    } catch {
      // yut
    }
    recognitionRef.current = null;
    voiceStreamRef.current?.stop();
    voiceStreamRef.current = null;
    pttTextRef.current = "";
    setListening(false);
    setLiveTranscript("");
  };

  const modelMode = listening
    ? "listening"
    : streamPhase === "pending" || chat.isPending || voiceLoading
      ? "thinking"
      : streamPhase === "streaming" || speaking
        ? "speaking"
        : "idle";
  const positions = paper.data?.open_positions ?? [];
  const totalPnl = paper.data?.unrealized_pnl_usd ?? 0;
  // Yeni mesaj/parça geldikçe transcript dibe kilitli kalır — kullanıcı yukarı
  // scroll ettiyse (stickToBottom=false) okuma bozulmaz.
  useEffect(() => {
    const el = chatScrollRef.current;
    if (!el || !stickToBottomRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [messages, liveTranscript]);

  return (
    <section className="layer0-mobile-flow grid h-full min-h-0 gap-4 overflow-y-auto pb-2 pr-1 xl:grid-cols-[minmax(360px,1fr)_minmax(380px,1fr)_minmax(360px,1fr)] xl:overflow-hidden xl:pb-0 xl:pr-0">
      {/* ── Sutun 1: Acik pozisyon yonetim merkezi ───────────────── */}
      <div className="order-3 flex h-[calc(100dvh-8rem)] min-h-0 snap-start flex-col xl:order-1 xl:h-full xl:min-h-0">
        {/* Onay kuyruğu: yalnız bekleyen aday varken görünür (boşken sütun aynen eskisi gibi). */}
        <Layer0ApprovalQueue />
        <Layer0PositionManager
          positions={positions}
          totalPnl={totalPnl}
          loading={paper.isLoading}
        />
      </div>

      {/* ── Sutun 2: Human-computer model + karar hero ──────────────── */}
      <div className="layer0-center-stack order-1 flex h-[calc(100dvh-8rem)] min-h-0 snap-start flex-col gap-3 xl:order-2 xl:h-full xl:min-h-0">
        <div className="reporter-model-card shrink-0">
          <Layer0HumanComputerModel
            mode={modelMode}
            dataQuality={dataQualityPulse}
            pttEnabled={!silent && micReady}
            pttActive={listening}
            onToggleListen={toggleListen}
          />
          <div className="reporter-model-hud">
            <div className="reporter-model-spectrum" aria-hidden>
              <span />
              <span />
              <span />
              <span />
              <span />
              <span />
            </div>
          </div>
        </div>

        {/* Hologramın altında: Heart "Yeni Asset" panelinin kompakt görünümü (aynı useIdeas sorgusu). */}
        <HologramAssetIdeaBanner />
        <Layer0NavigationActions hero={hero} onNavigate={onNavigate} />
      </div>

      {/* ── Sutun 3: Konusma paneli ─────────────────────────────────── */}
      <div className={`reporter-agent-console layer0-voice-console layer0-voice-console--${modelMode} order-2 h-[calc(100dvh-8rem)] min-h-0 snap-start xl:order-3 xl:h-full xl:min-h-0`}>
        <div className="reporter-agent-grid" />
        <div className="reporter-agent-orb" aria-hidden>
          <span />
          <span />
          <span />
        </div>
        <div className="layer0-voice-beam" aria-hidden />

        <div className="relative z-10 flex items-center justify-between gap-2 border-b border-white/[0.08] pb-3">
          <div className="flex min-w-0 items-center gap-2 text-sm font-semibold uppercase tracking-[0.18em] text-white/85">
            <span className="grid h-6 w-6 place-items-center rounded-md border border-accent-cyan/30 bg-accent-cyan/10 text-accent-cyan">
              ▢
            </span>
            <span className="min-w-0 truncate text-base normal-case tracking-normal text-white/90">
              E-yAy
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            {!silent ? (
              <button
                type="button"
                onPointerDown={unlockAudio}
                onClick={speaking || voiceLoading ? stopAllVoice : readBriefing}
                title={speaking || voiceLoading ? "Brief sesini durdur" : "Güncel brief'i sesli oku"}
                className="inline-flex items-center gap-1.5 rounded-lg border border-accent-cyan/35 bg-accent-cyan/10 px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-widest text-accent-cyan transition-colors hover:bg-accent-cyan/20"
              >
                <span aria-hidden>{speaking || voiceLoading ? "■" : "▶"}</span>
                {speaking || voiceLoading ? "Durdur" : "Oku"}
              </button>
            ) : null}
            <button
              type="button"
              onPointerDown={unlockAudio}
              onClick={() => {
                setSilent((value) => {
                  const next = !value;
                  if (next) enterSilent();
                  return next;
                });
              }}
              aria-pressed={silent}
              title={silent ? "Sessiz mod acik — sesi ac" : "Sessiz mod — sesli cevabi ve mikrofonu kapat"}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-widest transition-colors ${
                silent
                  ? "border-amber-400/45 bg-amber-400/12 text-amber-200"
                  : "border-emerald-400/40 bg-emerald-400/10 text-emerald-300"
              }`}
            >
              <span aria-hidden>{silent ? "🔇" : "🔊"}</span>
              {silent ? "Sessiz" : "Sesli"}
            </button>
          </div>
        </div>

        <div
          ref={chatScrollRef}
          onScroll={(event) => {
            const el = event.currentTarget;
            stickToBottomRef.current =
              el.scrollHeight - el.scrollTop - el.clientHeight < 120;
          }}
          className="layer0-voice-scroll mt-2 min-h-0 flex-1 space-y-2 overflow-y-auto pr-1"
        >
          {premiumBrief ? (
            <div
              className={`rounded-xl border px-3 py-3 text-xs leading-5 ${
                premiumBrief.alert
                  ? "border-amber-300/45 bg-amber-300/[0.09] text-amber-50"
                  : "border-accent-cyan/25 bg-accent-cyan/[0.06] text-white/80"
              }`}
            >
              <div className="mb-2 flex items-center justify-between gap-2 border-b border-white/10 pb-2">
                <div className={`text-[10px] font-semibold uppercase tracking-[0.18em] ${premiumBrief.alert ? "text-amber-200" : "text-accent-cyan/85"}`}>
                  {premiumBrief.alert ? "Son dakika · dikkat" : "E-yAy · yönetici brifi"}
                </div>
                <span className="text-[10px] uppercase tracking-widest text-white/40">{premiumModeLabel}</span>
              </div>
              {premiumBrief.alert ? (
                <div className="mb-2 rounded-md border border-amber-200/25 bg-black/20 px-2 py-1.5 text-amber-50">
                  {premiumBrief.alert}
                </div>
              ) : null}
              <div className="whitespace-pre-line text-[13px] leading-6 text-white/85">
                {premiumBrief.report || premiumBrief.main_idea}
              </div>
              <div className="mt-2 border-t border-white/10 pt-2 text-[10px] text-white/40">
                {premiumBrief.source_note} · {premiumBrief.evidence_count ?? 0} kanıt · {premiumBrief.ai?.status === "UPDATING" ? "AI değerlendiriyor" : premiumBrief.ai?.status === "READY" ? "AI raporu hazır" : "güvenli kısa özet"}
              </div>
            </div>
          ) : (
            <div className="layer0-chat-msg layer0-chat-msg--agent">
              <div className="layer0-chat-msg-role">E-yAy</div>
              <div className="layer0-chat-msg-text">Brief hazırlanıyor.</div>
            </div>
          )}
          {messages.map((message, index) => (
            <div
              key={`${message.role}-${index}`}
              className={`layer0-chat-msg ${
                message.role === "user"
                  ? "layer0-chat-msg--user"
                  : message.meta?.refused
                    ? "layer0-chat-msg--blocked"
                    : "layer0-chat-msg--agent"
              }`}
            >
              <div className="layer0-chat-msg-role">
                {message.role === "user" ? "Sen" : "E-yAy"}
              </div>
              <div className="layer0-chat-msg-text">
                {message.text}
                {message.streaming && message.text ? (
                  <span className="layer0-chat-caret" aria-hidden />
                ) : null}
              </div>
              {message.streaming && !message.text ? (
                <div className="layer0-chat-status">
                  {message.status ?? "Analiz ediliyor..."}
                </div>
              ) : null}
              {message.role === "agent" && !message.streaming && message.meta?.evidence_used?.length ? (
                <div className="layer0-voice-evidence">
                  <span className="layer0-voice-evidence__label">kanit</span>
                  {message.meta.evidence_used.slice(0, 4).map((item) => (
                    <span key={item}>{item}</span>
                  ))}
                </div>
              ) : null}
            </div>
          ))}
          {listening && liveTranscript ? (
            <div className="layer0-chat-msg layer0-chat-msg--user layer0-chat-msg--live">
              <div className="layer0-chat-msg-role">Sen · canli</div>
              <div className="layer0-chat-msg-text">{liveTranscript}</div>
            </div>
          ) : null}
          {!silent && (speaking || voiceLoading) ? (
            <button
              type="button"
              onClick={stopAllVoice}
              className="layer0-voice-read-button"
            >
              {voiceLoading ? "SES URETILIYOR..." : "DURDUR"}
            </button>
          ) : null}
          {voiceError ? <div className="layer0-voice-error">{voiceError}</div> : null}
        </div>

        <div className="layer0-voice-prompts">
          {QUICK_PROMPTS.map((prompt) => (
            <button
              key={prompt}
              type="button"
              onClick={() => send(prompt)}
              disabled={chatBusy}
            >
              {prompt}
            </button>
          ))}
        </div>

        <form
          onSubmit={(event) => {
            event.preventDefault();
            send(input);
          }}
          className="layer0-voice-input"
        >
          <input
            value={input}
            onChange={(event) => setInput(event.target.value)}
            maxLength={2000}
          />
          <button
            type="submit"
            disabled={chatBusy || !input.trim()}
          >
            Sor
          </button>
        </form>
      </div>
    </section>
  );
}
