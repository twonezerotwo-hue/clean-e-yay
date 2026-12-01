/**
 * HTTP client. Tek `fetchJSON` helper'ı, fetch'in ince sarmalayıcısı.
 * Tüm tipler `types/generated/api.ts`'den gelir.
 */
import { applyWriteAuth, isMutating, rejectWriteToken, requestWriteToken } from "./writeAuth";
import type {
  AgentMatrix,
  AIReport,
  EventOutcomesView,
  ChatResponse,
  ChatTurn,
  CockpitBrief,
  DecisionMatrix,
  CalibrationState,
  ConflictGateStatus,
  ConflictGateValidationReport,
  CorrelationState,
  DashboardState,
  HaltResetResult,
  HaltsState,
  DataSnapshot,
  Health,
  LearningSummary,
  LiquidityRotation,
  MarketSessionsCurrentResponse,
  MistakesState,
  NotificationList,
  CommandProposal,
  MfaResult,
  MfaStatus,
  PushStatus,
  PushSubscription,
  PaperTradingState,
  RebalanceProposalRecord,
  RebalanceState,
  ReplayBacktest,
  ReplayDecisionTrace,
  ReplaySnapshot,
  RegimeReport,
  ReplayStatus,
  ShadowComparison,
  SystemHealth,
  TfWeightsReport,
  TfTargetsView,
  TfTargetsActionResult,
  MissedOpportunitiesView,
  BookAuditView,
  DatasetHealthView,
  EdgeReportView,
  ThresholdAutotuneView,
  ThresholdAbView,
  EntryExitQualityView,
  ExitForensicsView,
  DiscoveryView,
  IdeaBoardView,
  IdeaPaperOpenResult,
  BacktestChallengerView,
  GuardSafetyView,
  CalibrationJumpsView,
  AgentModeConfigView,
  AgentModeConfigUpdate,
  GovernorReport,
  GovernorProposalsView,
  TradeTicketList,
  AgentBriefing,
  WorldBrief,
  PremiumBrief,
  VoiceSpeakRequest,
  AgentQuorumMatrixResponse,
  MarketSessionsTradeUniverseResponse,
  NewsWall,
  ManualReadyQueue,
  ManualReadyActionResult,
} from "@/types/generated/api";
// Sözleşmesiz (observe-only) öğrenme görünümleri — codegen'e girmedi (I serisi).
import type {
  CalibrationFitView,
  EvidenceBusView,
  ExitBacktestView,
  NewsEventStudyView,
  PayoffReadinessView,
  ZeroTwoStrategyView,
  CouncilView,
  ZoneProposerView,
  SubsignalScorecardView,
  TfScoringRaceView,
  TfScoringShadowView,
} from "@/types/uncontracted";
import type {
  AdminRegistryView,
  AltDataView,
  ChampionReplayView,
  FundamentalsView,
  ObservabilityView,
  ReferenceDataView,
  DecisionChainView,
  RiskProfileUpdate,
  RiskProfileView,
} from "@/types/owner-views";

// NEXT_PUBLIC_API_BASE_URL tercih edilen; NEXT_PUBLIC_API_BASE geriye dönük
// uyumluluk için fallback olarak okunur. Boş bırakılırsa same-origin
// (Next.js rewrite /api/* → backend) kullanılır — tek tunnel URL'si yeterli
// olsun diye varsayılan budur.
const BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ??
  process.env.NEXT_PUBLIC_API_BASE ??
  "";

// SSE chat stream'i gibi elle fetch yapan modüller aynı origin çözümünü kullansın.
export const API_BASE = BASE;

export type ClosePositionResult = {
  status: string;
  position_id: string;
  symbol: string;
  side: string;
  exit_price: number;
  pnl_usd: number;
};

export type UpdateRiskPlanRequest = {
  sl: number | null;
  tp: number | null;
};

export type UpdateRiskPlanResult = {
  status: string;
  position_id: string;
  symbol: string;
  sl: number | null;
  tp: number | null;
  paper_safe?: boolean;
  no_execution?: boolean;
};

export type OrderRequest = {
  symbol: string;
  side: string; // "long" | "short"
  size_usd: number;
  order_type?: string; // market | limit | stop | stop_limit
  entry_price?: number | null;
  limit_price?: number | null;
};

export type OrderResult = {
  status: string;
  kind: string; // market | limit | stop | stop_limit
  symbol: string;
  side: string;
  size_usd: number;
  position_id?: string;
  order_id?: string;
  entry_price?: number;
  trigger_price?: number;
  market?: number;
  sl?: number;
  tp?: number;
};

export type PendingOrder = {
  id: string;
  symbol: string;
  side: string;
  size_usd: number;
  order_type: string;
  trigger_price: number;
  created_at: string;
};

export type AssetRegistryItem = {
  symbol: string;
  label: string;
  kind: string;
  roles: string[];
};

export type AssetRegistry = {
  assets: AssetRegistryItem[];
  trade: string[];
  snapshot: string[];
  liquidity: string[];
  custom: string[];
};

export type HistoricalEdgeResult = {
  candidate_fingerprint: string;
  similarity_threshold: number;
  sample_count: number;
  strong_sample_count: number;
  win_rate: number;
  avg_pnl: number;
  edge_confidence: string;
  matched_trade_ids: string[];
};

export type HistoricalEdgeResponse = {
  similarity_weights: Record<string, number>;
  result: HistoricalEdgeResult;
};

export type RebalanceActionResult = {
  status: string;
  proposal?: RebalanceProposalRecord;
  detail?: Record<string, unknown>;
};

export type AddCustomAssetRequest = {
  symbol: string;
  label: string;
  provider: "yfinance" | "coingecko";
  ticker: string;
  kind?: string;
};

export type AddCustomAssetResponse = {
  ok: boolean;
  symbol: string;
  bars_probed: number;
};

export type AssetAnalysisTimeframe = {
  score?: number | null;
  direction?: string | null;
  rsi?: number | null;
  ema_stack?: string | null;
  atr?: number | null;
  bars_used?: number | null;
  status?: string | null;
};

export type AssetAnalysis = {
  symbol: string;
  available: boolean;
  last_price?: number | null;
  overall_score?: number | null;
  overall_direction?: string | null;
  timeframes?: Record<string, AssetAnalysisTimeframe>;
  momentum_pct?: Record<string, number | null>;
  note?: string | null;
};

export type ChartTimeframe = "15m" | "1h" | "4h" | "1d" | "1w";

export type ChartBar = {
  ts: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number | null;
  source?: string | null;
  verified?: boolean;
};

export type TechnicalChartResponse = {
  symbol: string;
  timeframe: ChartTimeframe;
  limit?: number;
  bars_used: number;
  source?: string | null;
  last_price?: number | null;
  generated_at?: string | null;
  bars: ChartBar[];
};

export type FibonacciLevel = {
  ratio?: number | null;
  label?: string | null;
  price?: number | null;
  kind?: string | null;
  role?: string | null;
  distance_pct?: number | null;
};

export type FibonacciFrame = {
  timeframe?: string | null;
  swing_high?: number | null;
  swing_low?: number | null;
  swing_start?: string | null;
  swing_end?: string | null;
  trend_direction?: string | null;
  levels?: FibonacciLevel[];
  nearest_level?: FibonacciLevel | null;
  nearest_distance_pct?: number | null;
  zone?: string | null;
  validity?: string | null;
  diagnostics?: string[];
};

export type TechnicalInsight = {
  symbol: string;
  fib_1d?: FibonacciFrame | null;
  fib_4h?: FibonacciFrame | null;
  fib_confluence?: {
    has_confluence?: boolean;
    confluence_zone?: string | null;
    nearest_1d_level?: FibonacciLevel | null;
    nearest_4h_level?: FibonacciLevel | null;
    distance_between_levels_pct?: number | null;
    score?: number | null;
    reason?: string | null;
    diagnostics?: string[];
  } | null;
  fibonacci_score?: number | null;
};

export type ElliottWavePoint = {
  label?: string | null;
  bar_index?: number | null;
  price?: number | null;
  ts?: string | null;
};

export type ElliottAnalysis = {
  timeframe?: string | null;
  primary_scenario?: string | null;
  confidence?: number | null;
  wave_points?: ElliottWavePoint[];
  invalidation_price?: number | null;
  target_zone?: [number, number] | null;
  bias?: string | null;
  degree?: string | null;
  rules_passed?: string[];
  rules_failed?: string[];
  diagnostics?: string[];
};

export type PriceZone = {
  kind?: string | null;
  price_low?: number | null;
  price_high?: number | null;
  touches?: number | null;
  distance_pct?: number | null;
};

export type ZoneAnalysis = {
  timeframe?: string | null;
  zones?: PriceZone[];
  nearest_zone?: PriceZone | null;
  location?: string | null;
  range_high?: number | null;
  range_low?: number | null;
  validity?: string | null;
  diagnostics?: string[];
};

export type VolumeAnalysis = {
  timeframe?: string | null;
  state?: string | null;
  volume_ratio?: number | null;
  price_direction?: string | null;
  trend_direction?: string | null;
  validity?: string | null;
  diagnostics?: string[];
};

export type AnchoredVWAPLevel = {
  anchor?: string | null;
  anchor_bar_index?: number | null;
  vwap_price?: number | null;
  location?: string | null;
  distance_pct?: number | null;
};

export type VWAPAnalysis = {
  timeframe?: string | null;
  session_vwap?: number | null;
  location?: string | null;
  deviation_pct?: number | null;
  deviation_extreme?: boolean;
  reclaim?: boolean;
  rejection?: boolean;
  anchored?: AnchoredVWAPLevel[];
  validity?: string | null;
  diagnostics?: string[];
};

export type LiquiditySweepAnalysis = {
  timeframe?: string | null;
  state?: string | null;
  swing_high?: number | null;
  swing_low?: number | null;
  sweep_price?: number | null;
  reclaim_price?: number | null;
  bias?: string | null;
  validity?: string | null;
  diagnostics?: string[];
};

export type ExhaustionAnalysis = {
  timeframe?: string | null;
  score?: number | null;
  rsi?: number | null;
  recent_return_pct?: number | null;
  contributions?: string[];
  validity?: string | null;
  diagnostics?: string[];
};

export type LocationScoreAnalysis = {
  score?: number | null;
  location_class?: string | null;
  contributions?: string[];
  validity?: string | null;
  diagnostics?: string[];
};

export type TriggerAnalysis = {
  timeframe?: string | null;
  state?: string | null;
  trigger_score?: number | null;
  matched_triggers?: string[];
  validity?: string | null;
  diagnostics?: string[];
};

export type MarketSessionAsset = {
  generated_at?: string | null;
  asset_code: string;
  asset_context?: {
    relevant_markets?: Array<Record<string, unknown>>;
    any_relevant_market_open?: boolean;
    primary_market_open?: boolean;
    session_risk?: string | null;
    reason?: string | null;
    diagnostics?: string[];
  } | null;
  decision?: {
    action?: string | null;
    size_multiplier?: number | null;
    reason?: string | null;
    reason_code?: string | null;
    evidence?: string[];
    diagnostics?: string[];
  } | null;
  diagnostics?: string[];
  paper_safe?: boolean;
  no_execution?: boolean;
};

/**
 * Yazma anahtarıyla fetch; 401'de anahtarı edinip isteği bir kez tekrarlar.
 * `interactive=false` (sesli okuma gibi arka plan) hiçbir zaman soru açmaz.
 */
async function authedFetch(path: string, init?: RequestInit, interactive = true): Promise<Response> {
  const send = () => {
    const headers = new Headers(init?.headers);
    if (init?.body && !headers.has("content-type")) {
      headers.set("content-type", "application/json");
    }
    applyWriteAuth(headers, init?.method);
    return fetch(`${BASE}${path}`, { cache: "no-store", ...init, headers });
  };
  const res = await send();
  if (res.status !== 401 || !isMutating(init?.method) || !(await requestWriteToken(interactive))) return res;
  const retry = await send();
  if (retry.status === 401) rejectWriteToken();
  return retry;
}

async function fetchJSON<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await authedFetch(path, init);
  if (!res.ok) {
    const raw = await res.text().catch(() => "");
    let reason: string | null = null;
    try {
      const payload = JSON.parse(raw) as {
        reason?: unknown;
        detail?: unknown;
      };
      reason =
        typeof payload.reason === "string"
          ? payload.reason
          : typeof payload.detail === "string"
            ? payload.detail
            : payload.detail &&
                typeof payload.detail === "object" &&
                "reason" in payload.detail &&
                typeof (payload.detail as { reason?: unknown }).reason === "string"
              ? (payload.detail as { reason: string }).reason
              : null;
    } catch {
      reason = null;
    }
    if (reason?.trim()) {
      throw new Error(reason);
    }
    throw new Error(`API ${res.status} ${path}: ${raw}`);
  }
  return res.json() as Promise<T>;
}

async function fetchAudio(
  path: string,
  init?: RequestInit,
  interactive = false,
): Promise<Blob> {
  // Sesli okuma otomatik tetiklenir (bildirim, cevap) — anahtar sorusu açmaz.
  // Kullanıcının açıkça başlattığı "Oku" eylemi ise eksik yazma anahtarını
  // bir kez isteyebilir; otomatik akışlar sessiz kalır.
  const res = await authedFetch(path, init, interactive);
  if (!res.ok) {
    throw new Error(`API ${res.status} ${path}: ${await res.text().catch(() => "")}`);
  }
  return res.blob();
}

export const api = {
  health: () => fetchJSON<Health>("/api/v1/health"),
  systemHealth: () => fetchJSON<SystemHealth>("/api/v1/system/health"),
  regimeReport: () => fetchJSON<RegimeReport>("/api/v1/regime-report/current"),
  newsCurrent: (limit = 48) =>
    fetchJSON<NewsWall>(`/api/v1/news/current?limit=${Math.max(1, Math.min(96, limit))}`),
  eventOutcomes: () => fetchJSON<EventOutcomesView>("/api/v1/calendar/event-outcomes"),
  dashboardState: () => fetchJSON<DashboardState>("/api/v1/dashboard/state"),
  aiReport: () => fetchJSON<AIReport>("/api/v1/ai-report/current"),
  paperTradingState: () =>
    fetchJSON<PaperTradingState>("/api/v1/paper-trading/state"),
  marketSessions: () =>
    fetchJSON<MarketSessionsCurrentResponse>("/api/v1/market-sessions/current"),
  marketSessionAsset: (symbol: string) =>
    fetchJSON<MarketSessionAsset>(
      `/api/v1/market-sessions/asset/${encodeURIComponent(symbol)}`,
    ),
  marketSessionsTradeUniverse: () =>
    fetchJSON<MarketSessionsTradeUniverseResponse>(
      "/api/v1/market-sessions/trade-universe",
    ),
  agentQuorumMatrix: () =>
    fetchJSON<AgentQuorumMatrixResponse>("/api/v1/dashboard/agent-quorum-matrix"),
  assetRegistry: () => fetchJSON<AssetRegistry>("/api/v1/assets"),
  addCustomAsset: (body: AddCustomAssetRequest) =>
    fetchJSON<AddCustomAssetResponse>("/api/v1/assets/custom", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  removeCustomAsset: (symbol: string) =>
    fetchJSON<{ ok: boolean; symbol: string }>(
      `/api/v1/assets/custom/${encodeURIComponent(symbol)}`,
      { method: "DELETE" },
    ),
  assetAnalysis: (symbol: string) =>
    fetchJSON<AssetAnalysis>(
      `/api/v1/analysis/asset/${encodeURIComponent(symbol)}`,
    ),
  technicalInsight: (symbol: string) =>
    fetchJSON<TechnicalInsight>(
      `/api/v1/technical/insight/${encodeURIComponent(symbol)}`,
    ),
  technicalChart: (symbol: string, timeframe: ChartTimeframe = "1d", limit = 180) =>
    fetchJSON<TechnicalChartResponse>(
      `/api/v1/technical/chart/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}&limit=${encodeURIComponent(String(limit))}`,
    ),
  elliottScenario: (symbol: string, timeframe = "1d") =>
    fetchJSON<ElliottAnalysis>(
      `/api/v1/technical/elliott/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  zoneAnalysis: (symbol: string, timeframe = "1d") =>
    fetchJSON<ZoneAnalysis>(
      `/api/v1/technical/zones/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  volumeAnalysis: (symbol: string, timeframe = "1d") =>
    fetchJSON<VolumeAnalysis>(
      `/api/v1/technical/volume/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  vwapAnalysis: (symbol: string, timeframe = "1d") =>
    fetchJSON<VWAPAnalysis>(
      `/api/v1/technical/vwap/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  liquiditySweepAnalysis: (symbol: string, timeframe = "1d") =>
    fetchJSON<LiquiditySweepAnalysis>(
      `/api/v1/technical/liquidity-sweep/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  exhaustionScore: (symbol: string, timeframe = "1d") =>
    fetchJSON<ExhaustionAnalysis>(
      `/api/v1/technical/exhaustion/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  locationScore: (symbol: string, timeframe = "1d") =>
    fetchJSON<LocationScoreAnalysis>(
      `/api/v1/technical/location-score/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  triggerAnalysis: (symbol: string, timeframe = "1d") =>
    fetchJSON<TriggerAnalysis>(
      `/api/v1/technical/trigger/${encodeURIComponent(symbol)}?timeframe=${encodeURIComponent(timeframe)}`,
    ),
  // Onay kuyruğu (owner kararı): sunucu yalnız eskimemiş adayları döndürür; onay/ret/geç
  // sonucu HTTP 200 + status/reason (engel de alan sonucudur, hata değil).
  manualReady: () => fetchJSON<ManualReadyQueue>("/api/v1/paper-trading/manual-ready"),
  // note: owner'ın isteğe bağlı gerekçesi (ln_feedback) — karneye döner.
  manualReadyAction: (manualId: string, action: "approve" | "reject" | "dismiss", note?: string) =>
    fetchJSON<ManualReadyActionResult>(
      `/api/v1/paper-trading/manual-ready/${encodeURIComponent(manualId)}/${action}`,
      note?.trim()
        ? { method: "POST", body: JSON.stringify({ note: note.trim() }) }
        : { method: "POST" },
    ),
  // Karar zinciri (ui_cockpit + kh_explain): sinyal → gerekçe → risk → onay.
  decisionChain: (symbol: string) =>
    fetchJSON<DecisionChainView>(`/api/v1/decision/chain/${encodeURIComponent(symbol)}`),
  // Kullanıcı risk tercihleri (ui_onboard): yalnız sıkılaştırır; gevşek değer 422 döner.
  riskProfile: () => fetchJSON<RiskProfileView>("/api/v1/risk/profile"),
  updateRiskProfile: (body: RiskProfileUpdate) =>
    fetchJSON<RiskProfileView>("/api/v1/risk/profile", { method: "PUT", body: JSON.stringify(body) }),
  // Yönetim (ui_admin): ayar ömürleri, veri lisansları, uyum, ajan değerlendirme.
  adminRegistry: () => fetchJSON<AdminRegistryView>("/api/v1/system/registry"),
  championReplay: () => fetchJSON<ChampionReplayView>("/api/v1/learning/champion-replay"),
  // Yeni veri kaynakları (kanıt; karara girmez).
  altData: () => fetchJSON<AltDataView>("/api/v1/data/alt"),
  referenceData: () => fetchJSON<ReferenceDataView>("/api/v1/data/reference"),
  fundamentals: () => fetchJSON<FundamentalsView>("/api/v1/data/fundamentals"),
  observability: () => fetchJSON<ObservabilityView>("/api/v1/system/observability"),
  closePaperPosition: (positionId: string) =>
    fetchJSON<ClosePositionResult>(
      `/api/v1/paper-trading/positions/${positionId}/close`,
      { method: "POST" },
    ),
  // Komut servisi (sv_command): önce öneri + kod, sonra kodla onay.
  prepareClosePosition: (positionId: string) =>
    fetchJSON<CommandProposal>("/api/v1/commands/prepare", {
      method: "POST",
      body: JSON.stringify({ kind: "close_position", position_id: positionId }),
    }),
  confirmCommand: (code: string) =>
    fetchJSON<{ status: string; kind: string; result: ClosePositionResult }>("/api/v1/commands/confirm", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  updatePaperPositionRiskPlan: (
    positionId: string,
    body: UpdateRiskPlanRequest,
  ) =>
    fetchJSON<UpdateRiskPlanResult>(
      `/api/v1/paper-trading/positions/${positionId}/risk-plan`,
      { method: "PATCH", body: JSON.stringify(body) },
    ),
  placeOrder: (body: OrderRequest) =>
    fetchJSON<OrderResult>("/api/v1/paper-trading/positions/open", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  pendingOrders: () =>
    fetchJSON<{ orders: PendingOrder[]; total: number }>("/api/v1/paper-trading/orders"),
  cancelOrder: (orderId: string) =>
    fetchJSON<{ status: string }>(`/api/v1/paper-trading/orders/${orderId}`, {
      method: "DELETE",
    }),
  cancelAllOrders: () =>
    fetchJSON<{ status: string; count: number }>("/api/v1/paper-trading/orders", {
      method: "DELETE",
    }),
  learningSummary: () =>
    fetchJSON<LearningSummary>("/api/v1/learning/summary"),
  dataSnapshot: () => fetchJSON<DataSnapshot>("/api/v1/data/snapshot"),
  liquidityRotation: () =>
    fetchJSON<LiquidityRotation>("/api/v1/liquidity/rotation"),
  rebalanceProposal: () =>
    fetchJSON<RebalanceState>("/api/v1/learning/rebalance/proposal"),
  rebalancePropose: (regime = "NEUTRAL") =>
    fetchJSON<RebalanceActionResult>("/api/v1/learning/rebalance/propose", {
      method: "POST",
      body: JSON.stringify({ regime }),
    }),
  rebalanceApprove: (approvedBy = "owner") =>
    fetchJSON<RebalanceActionResult>("/api/v1/learning/rebalance/approve", {
      method: "POST",
      body: JSON.stringify({ approved_by: approvedBy }),
    }),
  rebalanceReject: (reason = "owner_reject") =>
    fetchJSON<RebalanceActionResult>("/api/v1/learning/rebalance/reject", {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  calibration: () =>
    fetchJSON<CalibrationState>("/api/v1/learning/calibration"),
  calibrationRetrain: () =>
    fetchJSON<Record<string, unknown>>("/api/v1/learning/calibration/retrain", {
      method: "POST",
    }),
  tfWeights: () =>
    fetchJSON<TfWeightsReport>("/api/v1/learning/tf-weights"),
  tfTargets: () =>
    fetchJSON<TfTargetsView>("/api/v1/learning/tf-targets"),
  tfTargetsApprove: () =>
    fetchJSON<TfTargetsActionResult>(
      "/api/v1/learning/tf-targets/approve",
      { method: "POST" },
    ),
  tfTargetsReject: () =>
    fetchJSON<TfTargetsActionResult>(
      "/api/v1/learning/tf-targets/reject",
      { method: "POST" },
    ),
  tfTargetsRetrain: () =>
    fetchJSON<Record<string, unknown>>(
      "/api/v1/learning/tf-targets/retrain",
      { method: "POST" },
    ),
  missedOpportunities: () =>
    fetchJSON<MissedOpportunitiesView>(
      "/api/v1/learning/missed-opportunities",
    ),
  bookAudit: () =>
    fetchJSON<BookAuditView>("/api/v1/learning/book-audit"),
  datasetHealth: () =>
    fetchJSON<DatasetHealthView>("/api/v1/learning/dataset-health"),
  edgeReport: () =>
    fetchJSON<EdgeReportView>("/api/v1/learning/edge-report"),
  subsignalScorecard: () =>
    fetchJSON<SubsignalScorecardView>("/api/v1/learning/subsignal-scorecard"),
  tfScoringShadow: () =>
    fetchJSON<TfScoringShadowView>("/api/v1/learning/tf-scoring-shadow"),
  tfScoringRace: () =>
    fetchJSON<TfScoringRaceView>("/api/v1/learning/tf-scoring-race"),
  thresholdAutotune: () =>
    fetchJSON<ThresholdAutotuneView>("/api/v1/learning/threshold-autotune"),
  thresholdAb: (
    paramPath: string,
    values: string,
    symbol = "BTCUSD",
    timeframe = "1d",
  ) =>
    fetchJSON<ThresholdAbView>(
      `/api/v1/learning/threshold-ab?param_path=${encodeURIComponent(paramPath)}` +
        `&values=${encodeURIComponent(values)}` +
        `&symbol=${encodeURIComponent(symbol)}&timeframe=${encodeURIComponent(timeframe)}`,
    ),
  entryExitQuality: () =>
    fetchJSON<EntryExitQualityView>("/api/v1/learning/entry-exit-quality"),
  exitForensics: () =>
    fetchJSON<ExitForensicsView>("/api/v1/learning/exit-forensics"),
  calibrationFit: () =>
    fetchJSON<CalibrationFitView>("/api/v1/learning/calibration-fit"),
  payoffReadiness: () =>
    fetchJSON<PayoffReadinessView>("/api/v1/learning/payoff-readiness"),
  exitBacktest: () =>
    fetchJSON<ExitBacktestView>("/api/v1/learning/exit-backtest"),
  zeroTwoStrategy: () =>
    fetchJSON<ZeroTwoStrategyView>("/api/v1/learning/zero-two-strategy"),
  council: () => fetchJSON<CouncilView>("/api/v1/learning/council"),
  zoneProposer: () =>
    fetchJSON<ZoneProposerView>("/api/v1/learning/zone-proposer"),
  zoneProposerVerdict: (body: {
    symbol: string;
    low: number;
    high: number;
    action: "iptal" | "onay";
    note?: string;
  }) =>
    fetchJSON<{ status: string; verdict: string }>(
      "/api/v1/learning/zone-proposer/verdict",
      { method: "POST", body: JSON.stringify(body) },
    ),
  newsEventStudy: () =>
    fetchJSON<NewsEventStudyView>("/api/v1/learning/news-event-study"),
  discovery: () => fetchJSON<DiscoveryView>("/api/v1/learning/discovery"),
  ideas: () => fetchJSON<IdeaBoardView>("/api/v1/ideas"),
  // Fikir onayı → paper pozisyon (gerçek emir YOK). Engel durumu da HTTP 200 + status/state/reason döner.
  openIdeaPaperPosition: (symbol: string) =>
    fetchJSON<IdeaPaperOpenResult>(
      `/api/v1/paper-trading/ideas/${encodeURIComponent(symbol)}/open`,
      { method: "POST" },
    ),
  evidenceBus: () => fetchJSON<EvidenceBusView>("/api/v1/learning/evidence-bus"),
  backtestChallenger: () =>
    fetchJSON<BacktestChallengerView>("/api/v1/learning/backtest-challenger"),
  guardSafety: () =>
    fetchJSON<GuardSafetyView>("/api/v1/learning/guard-safety"),
  guardSafetyAdopt: () =>
    fetchJSON<{ adopted: string[] }>("/api/v1/learning/guard-safety/adopt", {
      method: "POST",
    }),
  calibrationJumps: () =>
    fetchJSON<CalibrationJumpsView>("/api/v1/learning/calibration-jumps"),
  historicalEdge: (fingerprint: string) =>
    fetchJSON<HistoricalEdgeResponse>(
      `/api/v1/learning/historical-edge?fingerprint=${encodeURIComponent(fingerprint)}`,
    ),
  agentModeConfig: () =>
    fetchJSON<AgentModeConfigView>("/api/v1/agent-mode/config"),
  agentModeConfigUpdate: (body: AgentModeConfigUpdate) =>
    fetchJSON<AgentModeConfigView>("/api/v1/agent-mode/config", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  agentModeConfigReset: () =>
    fetchJSON<AgentModeConfigView>("/api/v1/agent-mode/config/reset", {
      method: "POST",
    }),
  // ── Governor (self-managing katman) ──────────────────────────────────────
  governorReport: () =>
    fetchJSON<GovernorReport>("/api/v1/governor/report"),
  governorProposals: () =>
    fetchJSON<GovernorProposalsView>("/api/v1/governor/proposals"),
  governorProposalApprove: (proposalId: string) =>
    fetchJSON<Record<string, unknown>>(
      `/api/v1/governor/proposals/${encodeURIComponent(proposalId)}/approve`,
      { method: "POST" },
    ),
  governorProposalReject: (proposalId: string, reason?: string) =>
    fetchJSON<Record<string, unknown>>(
      `/api/v1/governor/proposals/${encodeURIComponent(proposalId)}/reject`,
      { method: "POST", body: JSON.stringify({ reason: reason ?? "owner_reject" }) },
    ),
  mistakes: () => fetchJSON<MistakesState>("/api/v1/learning/mistakes"),
  riskCorrelation: () =>
    fetchJSON<CorrelationState>("/api/v1/risk/correlation"),
  riskHalts: () => fetchJSON<HaltsState>("/api/v1/risk/halts"),
  riskHaltsReset: () =>
    fetchJSON<HaltResetResult>("/api/v1/risk/halts/reset", { method: "POST" }),
  tradeTickets: () =>
    fetchJSON<TradeTicketList>("/api/v1/paper-trading/tickets"),
  notifications: (unreadOnly = false) =>
    fetchJSON<NotificationList>(
      `/api/v1/notifications?limit=50&unread_only=${unreadOnly}`,
    ),
  ackNotification: (id: string) =>
    fetchJSON<{ status: string; id: string }>(
      `/api/v1/notifications/${encodeURIComponent(id)}/ack`,
      { method: "POST" },
    ),
  ackAllNotifications: () =>
    fetchJSON<{ status: string; marked: number }>(
      "/api/v1/notifications/ack-all",
      { method: "POST" },
    ),
  mfaStatus: () => fetchJSON<MfaStatus>("/api/v1/system/mfa"),
  mfaEnroll: () =>
    fetchJSON<{ secret: string; otpauth_uri: string }>("/api/v1/system/mfa/enroll", { method: "POST" }),
  mfaConfirm: (code: string) =>
    fetchJSON<MfaStatus>("/api/v1/system/mfa/confirm", { method: "POST", body: JSON.stringify({ code }) }),
  mfaDisable: (code: string) =>
    fetchJSON<MfaResult>("/api/v1/system/mfa/disable", { method: "POST", body: JSON.stringify({ code }) }),
  pushKey: () =>
    fetchJSON<{ public_key: string; subscriptions: number }>("/api/v1/notifications/push/key"),
  pushSubscribe: (body: PushSubscription) =>
    fetchJSON<PushStatus>("/api/v1/notifications/push/subscribe", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  pushUnsubscribe: (endpoint: string) =>
    fetchJSON<PushStatus>("/api/v1/notifications/push/unsubscribe", {
      method: "POST",
      body: JSON.stringify({ endpoint }),
    }),
  decisionMatrix: () =>
    fetchJSON<DecisionMatrix>("/api/v1/decision/matrix"),
  agentMatrix: () =>
    fetchJSON<AgentMatrix>("/api/v1/technical/agent-matrix"),
  shadowComparison: () =>
    fetchJSON<ShadowComparison>("/api/v1/decision/shadow"),
  conflictGateStatus: () =>
    fetchJSON<ConflictGateStatus>("/api/v1/learning/conflict-gate-status"),
  conflictGateValidation: () =>
    fetchJSON<ConflictGateValidationReport>("/api/v1/learning/conflict-gate-validation"),
  // Canonical cockpit envelope.  `/cockpit/brief` remains server-side as a
  // compatibility alias for older clients and integrations.
  cockpitBrief: () => fetchJSON<CockpitBrief>("/api/v1/cockpit/state"),
  replayStatus: () => fetchJSON<ReplayStatus>("/api/v1/replay/status"),
  replayBacktest: () => fetchJSON<ReplayBacktest>("/api/v1/replay/backtest"),
  replaySnapshot: (snapshotId: string) =>
    fetchJSON<ReplaySnapshot>(
      `/api/v1/replay/${encodeURIComponent(snapshotId)}`,
    ),
  replayDecisionTrace: (snapshotId: string) =>
    fetchJSON<ReplayDecisionTrace>(
      `/api/v1/replay/${encodeURIComponent(snapshotId)}/decision-trace`,
    ),
  chat: (message: string, history?: ChatTurn[]) =>
    fetchJSON<ChatResponse>("/api/v1/chat", {
      method: "POST",
      // history: son konuşma turları — backend LLM'i bağlam için kullanır.
      body: JSON.stringify(history?.length ? { message, history } : { message }),
    }),
  // Layer-0 and cockpit must read one authoritative snapshot.  The legacy
  // /agent/briefing endpoint can be a different cache cycle, so adapt the
  // unified cockpit view to the small AgentBriefing shape used by the panel.
  agentBriefing: async (): Promise<AgentBriefing & { world_brief?: WorldBrief; premium_brief?: PremiumBrief }> => {
    const brief = await fetchJSON<CockpitBrief>("/api/v1/cockpit/brief");
    const agent = brief.agent_brief;
    return {
      generated_at:
        brief.generated_at ?? agent.generated_at ?? new Date().toISOString(),
      snapshot_id: brief.snapshot_id,
      regime_label: agent.regime,
      stale: brief.engine?.stale ?? false,
      executive: brief.executive,
      world_brief: brief.world_brief,
      premium_brief: brief.premium_brief,
      engine: brief.engine,
      dqs: {
        score: agent.dqs?.score ?? 0,
        status: agent.dqs?.status ?? "DEGRADED",
      },
      // Cockpit carries evidence headlines (source/title/sentiment).  The
      // legacy briefing view keeps its presentation shape without creating a
      // second fetch or a second snapshot cycle.
      headlines: (brief.headlines ?? []).map((headline) => ({
        tone:
          headline.sentiment === "bearish"
            ? "warn"
            : headline.sentiment === "bullish"
              ? "ok"
              : "info",
        category: headline.source,
        title: headline.title_tr ?? headline.title,
        detail: headline.region ?? null,
      })),
    };
  },
  voiceSpeak: (payload: VoiceSpeakRequest, interactive = false) =>
    fetchAudio("/api/voice/speak", {
      method: "POST",
      body: JSON.stringify(payload),
    }, interactive),
};
