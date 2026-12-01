"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type ChartTimeframe, type UpdateRiskPlanRequest } from "@/lib/api/client";
import type { RiskProfileUpdate } from "@/types/owner-views";
import type {
  AgentMatrix,
  ChatTurn,
  CockpitBrief,
  DecisionMatrix,
  PaperTradingState,
  TradeTicketList,
} from "@/types/generated/api";
import { usePanelQueryPolicy } from "@/lib/panel-runtime";
import { qk } from "./keys";

export const useHealth = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({ queryKey: qk.health, queryFn: api.health, ...policy });
};

export const useSystemHealth = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.systemHealth,
    queryFn: api.systemHealth,
    staleTime: 15_000,
    ...policy,
  });
};

// Olay-sonrası takip — tick 30 sn'de bir yazar; panel dakikada bir yeter.
export const useEventOutcomes = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.eventOutcomes,
    queryFn: api.eventOutcomes,
    staleTime: 30_000,
    ...policy,
  });
};

export const useRegimeReport = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.regimeReport,
    queryFn: api.regimeReport,
    staleTime: 60_000,
    ...policy,
  });
};

/** Heart Haberler: karar snapshot'ından bağımsız geniş read-only haber duvarı. */
export const useNewsCurrent = () => {
  return useQuery({
    queryKey: qk.newsCurrent,
    queryFn: () => api.newsCurrent(48),
    staleTime: 15_000,
    ...usePanelQueryPolicy(30_000),
  });
};

export const useDashboardState = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.dashboardState,
    queryFn: api.dashboardState,
    staleTime: 30_000,
    ...policy,
  });
};

export const useAIReport = () => {
  const policy = usePanelQueryPolicy(30 * 60_000);
  return useQuery({
    queryKey: qk.aiReport,
    queryFn: api.aiReport,
    staleTime: 30 * 60_000,
    ...policy,
  });
};

export const usePaperTradingState = () => {
  const policy = usePanelQueryPolicy(15_000);
  return useQuery({
    queryKey: qk.cockpitBrief,
    queryFn: api.cockpitBrief,
    select: (brief: CockpitBrief) => brief.paper_state as PaperTradingState,
    staleTime: 15_000,
    ...policy,
  });
};

export const useClosePaperPosition = () => {
  const queryClient = useQueryClient();
  return useMutation({
    // Komut servisi (sv_command): ikinci tıklama, ilk tıklamada sunucunun verdiği kodla onaylar.
    mutationFn: (code: string) => api.confirmCommand(code),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.paperTradingState });
      void queryClient.invalidateQueries({ queryKey: qk.cockpitBrief });
      void queryClient.invalidateQueries({ queryKey: qk.decisionMatrix });
    },
  });
};

// Onay kuyruğu — tick adayı kuyruğa koyar; owner onaylar/reddeder/geçer. Aday bir bar yaşar.
export const useManualReady = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.manualReady,
    queryFn: api.manualReady,
    staleTime: 15_000,
    ...policy,
  });
};

export const useManualReadyAction = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      manualId,
      action,
      note,
    }: {
      manualId: string;
      action: "approve" | "reject" | "dismiss";
      note?: string;
    }) => api.manualReadyAction(manualId, action, note),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: qk.manualReady });
      void queryClient.invalidateQueries({ queryKey: qk.paperTradingState });
      void queryClient.invalidateQueries({ queryKey: qk.cockpitBrief });
      void queryClient.invalidateQueries({ queryKey: qk.decisionMatrix });
    },
  });
};

// Karar zinciri — tick 30 sn'de bir yayımlar; tick.complete ayrıca matrisi tazeler.
export const useDecisionChain = (symbol: string | null) => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.decisionChain(symbol ?? ""),
    queryFn: () => api.decisionChain(symbol ?? ""),
    enabled: Boolean(symbol),
    staleTime: 15_000,
    ...policy,
  });
};

export const useRiskProfile = () => {
  const policy = usePanelQueryPolicy(120_000);
  return useQuery({ queryKey: qk.riskProfile, queryFn: api.riskProfile, staleTime: 60_000, ...policy });
};

export const useUpdateRiskProfile = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: RiskProfileUpdate) => api.updateRiskProfile(body),
    onSuccess: (data) => queryClient.setQueryData(qk.riskProfile, data),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: qk.riskProfile });
      void queryClient.invalidateQueries({ queryKey: qk.decisionMatrix });
    },
  });
};

export const useAdminRegistry = () => {
  const policy = usePanelQueryPolicy(300_000);
  return useQuery({ queryKey: qk.adminRegistry, queryFn: api.adminRegistry, staleTime: 120_000, ...policy });
};

export const useChampionReplay = () => {
  const policy = usePanelQueryPolicy(300_000);
  return useQuery({ queryKey: qk.championReplay, queryFn: api.championReplay, staleTime: 120_000, ...policy });
};

// Dış veri kaynakları — saatlik/günlük yenilenir; panel 10 dakikada bir okur.
export const useAltData = () => {
  const policy = usePanelQueryPolicy(600_000);
  return useQuery({ queryKey: qk.altData, queryFn: api.altData, staleTime: 300_000, ...policy });
};

export const useReferenceData = () => {
  const policy = usePanelQueryPolicy(600_000);
  return useQuery({ queryKey: qk.referenceData, queryFn: api.referenceData, staleTime: 300_000, ...policy });
};

export const useFundamentals = () => {
  const policy = usePanelQueryPolicy(600_000);
  return useQuery({ queryKey: qk.fundamentals, queryFn: api.fundamentals, staleTime: 300_000, ...policy });
};

export const useObservability = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({ queryKey: qk.observability, queryFn: api.observability, staleTime: 30_000, ...policy });
};

export const useUpdatePaperPositionRiskPlan = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      positionId,
      body,
    }: {
      positionId: string;
      body: UpdateRiskPlanRequest;
    }) => api.updatePaperPositionRiskPlan(positionId, body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.paperTradingState });
      void queryClient.invalidateQueries({ queryKey: qk.cockpitBrief });
      void queryClient.invalidateQueries({ queryKey: qk.decisionMatrix });
    },
  });
};

export const useMarketSessions = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.marketSessions,
    queryFn: api.marketSessions,
    staleTime: 60_000,
    ...policy,
  });
};

export const useMarketSessionsTradeUniverse = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.marketSessionsTradeUniverse,
    queryFn: api.marketSessionsTradeUniverse,
    staleTime: 60_000,
    ...policy,
  });
};

export const useAgentQuorumMatrix = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.agentQuorumMatrix,
    queryFn: api.agentQuorumMatrix,
    staleTime: 20_000,
    ...policy,
  });
};

export const useMarketSessionAsset = (symbol: string) => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.marketSessionAsset(symbol),
    queryFn: () => api.marketSessionAsset(symbol),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useAssetRegistry = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.assetRegistry,
    queryFn: api.assetRegistry,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

export const useAssetAnalysis = (symbol: string) => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.assetAnalysis(symbol),
    queryFn: () => api.assetAnalysis(symbol),
    enabled: Boolean(symbol),
    staleTime: 45_000,
    ...policy,
  });
};

export const useTechnicalInsight = (symbol: string) => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.technicalInsight(symbol),
    queryFn: () => api.technicalInsight(symbol),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useTechnicalChart = (
  symbol: string,
  timeframe: ChartTimeframe = "1d",
  limit = 180,
) => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.technicalChart(symbol, timeframe, limit),
    queryFn: () => api.technicalChart(symbol, timeframe, limit),
    enabled: Boolean(symbol && timeframe),
    staleTime: 45_000,
    ...policy,
  });
};

export const useElliottScenario = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.elliottScenario(symbol, timeframe),
    queryFn: () => api.elliottScenario(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useZoneAnalysis = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.zoneAnalysis(symbol, timeframe),
    queryFn: () => api.zoneAnalysis(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useVolumeAnalysis = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.volumeAnalysis(symbol, timeframe),
    queryFn: () => api.volumeAnalysis(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useVwapAnalysis = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.vwapAnalysis(symbol, timeframe),
    queryFn: () => api.vwapAnalysis(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useLiquiditySweepAnalysis = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.liquiditySweepAnalysis(symbol, timeframe),
    queryFn: () => api.liquiditySweepAnalysis(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useExhaustionScore = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.exhaustionScore(symbol, timeframe),
    queryFn: () => api.exhaustionScore(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useLocationScore = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.locationScore(symbol, timeframe),
    queryFn: () => api.locationScore(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useTriggerAnalysis = (symbol: string, timeframe = "1d") => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.triggerAnalysis(symbol, timeframe),
    queryFn: () => api.triggerAnalysis(symbol, timeframe),
    enabled: Boolean(symbol),
    staleTime: 60_000,
    ...policy,
  });
};

export const useLearningSummary = () => {
  const policy = usePanelQueryPolicy();
  return useQuery({
    queryKey: qk.learningSummary,
    queryFn: api.learningSummary,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

export const useDataSnapshot = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.dataSnapshot,
    queryFn: api.dataSnapshot,
    staleTime: 15_000,
    ...policy,
  });
};

export const useLiquidityRotation = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.liquidityRotation,
    queryFn: api.liquidityRotation,
    staleTime: 30_000,
    ...policy,
  });
};

export const useRebalanceProposal = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.rebalanceProposal,
    queryFn: api.rebalanceProposal,
    staleTime: 60_000,
    ...policy,
  });
};

export const useCalibration = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.calibration,
    queryFn: api.calibration,
    staleTime: 60_000,
    ...policy,
  });
};

export const useTfWeights = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.tfWeights,
    queryFn: api.tfWeights,
    staleTime: 60_000,
    ...policy,
  });
};

export const useTfTargets = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.tfTargets,
    queryFn: api.tfTargets,
    staleTime: 60_000,
    ...policy,
  });
};

export const useMissedOpportunities = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.missedOpportunities,
    queryFn: api.missedOpportunities,
    staleTime: 60_000,
    ...policy,
  });
};

export const useBookAudit = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.bookAudit,
    queryFn: api.bookAudit,
    staleTime: 30_000,
    ...policy,
  });
};

export const useDatasetHealth = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.datasetHealth,
    queryFn: api.datasetHealth,
    staleTime: 60_000,
    ...policy,
  });
};

export const useEdgeReport = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.edgeReport,
    queryFn: api.edgeReport,
    staleTime: 60_000,
    ...policy,
  });
};

// D5 — sinyal karnesi haftalık üretilir; panel seyrek tazeler (10 dk).
export const useSubsignalScorecard = () => {
  const policy = usePanelQueryPolicy(10 * 60_000);
  return useQuery({
    queryKey: qk.subsignalScorecard,
    queryFn: api.subsignalScorecard,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

// R4 — v2 gölge her learning-cycle (~5 dk) tazelenir.
export const useTfScoringShadow = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.tfScoringShadow,
    queryFn: api.tfScoringShadow,
    staleTime: 60_000,
    ...policy,
  });
};

// R5 — gölge yarış raporu her learning-cycle (~5 dk) tazelenir.
export const useTfScoringRace = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.tfScoringRace,
    queryFn: api.tfScoringRace,
    staleTime: 60_000,
    ...policy,
  });
};

export const useThresholdAutotune = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.thresholdAutotune,
    queryFn: api.thresholdAutotune,
    staleTime: 60_000,
    ...policy,
  });
};

export const useThresholdAb = (
  paramPath: string,
  values: string,
  symbol: string,
  timeframe: string,
  enabled: boolean,
) => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.thresholdAb(paramPath, values, symbol, timeframe),
    queryFn: () => api.thresholdAb(paramPath, values, symbol, timeframe),
    enabled: enabled && Boolean(paramPath) && Boolean(values.trim()),
    staleTime: 60_000,
    ...policy,
  });
};

export const useEntryExitQuality = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.entryExitQuality,
    queryFn: api.entryExitQuality,
    staleTime: 60_000,
    ...policy,
  });
};

export const useExitForensics = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.exitForensics,
    queryFn: api.exitForensics,
    staleTime: 60_000,
    ...policy,
  });
};

// Çıkış stop-verim backtest'i haftalık üretilir; panel seyrek tazeler (10 dk).
export const useExitBacktest = () => {
  const policy = usePanelQueryPolicy(10 * 60_000);
  return useQuery({
    queryKey: qk.exitBacktest,
    queryFn: api.exitBacktest,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

// 0-2 tam-strateji gölge karnesi haftalık üretilir; panel seyrek tazeler (10 dk).
export const useZeroTwoStrategy = () => {
  const policy = usePanelQueryPolicy(10 * 60_000);
  return useQuery({
    queryKey: qk.zeroTwoStrategy,
    queryFn: api.zeroTwoStrategy,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

// Konsey karnesi günlük üretilir; panel seyrek tazeler (10 dk).
export const useCouncil = () => {
  const policy = usePanelQueryPolicy(10 * 60_000);
  return useQuery({
    queryKey: qk.council,
    queryFn: api.council,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

// Aday bölge önericisi günlük üretilir; panel seyrek tazeler (10 dk).
// Onay/iptal butonları POST sonrası bu sorguyu invalidate eder.
export const useZoneProposer = () => {
  const policy = usePanelQueryPolicy(10 * 60_000);
  return useQuery({
    queryKey: qk.zoneProposer,
    queryFn: api.zoneProposer,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

// Faz-A (EV kapısı) — per-hücre payoff hazırlık yüzeyi learning-cycle'da tazelenir.
export const usePayoffReadiness = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.payoffReadiness,
    queryFn: api.payoffReadiness,
    staleTime: 60_000,
    ...policy,
  });
};

// Faz-A (Kalibrasyon) — per-TF fit güven yüzeyi learning-cycle'da tazelenir.
export const useCalibrationFit = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.calibrationFit,
    queryFn: api.calibrationFit,
    staleTime: 60_000,
    ...policy,
  });
};

// Y-6 — haber olay-çalışması learning-cycle'da (~5 dk) tazelenir.
export const useNewsEventStudy = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.newsEventStudy,
    queryFn: api.newsEventStudy,
    staleTime: 60_000,
    ...policy,
  });
};

export const useDiscovery = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.discovery,
    queryFn: api.discovery,
    staleTime: 60_000,
    ...policy,
  });
};

// Fikir Panosu (mevcut /api/v1/ideas) — Heart "Yeni Asset Fırsatları" paneli tüketir.
// Yeni polling/SSE yok; useDiscovery ile aynı TanStack deseni.
export const useIdeas = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.ideas,
    queryFn: api.ideas,
    staleTime: 60_000,
    ...policy,
  });
};

// Fikir onayı → paper pozisyon. Sonuç (açıldı ya da gerçek engel nedeniyle reddedildi) ne olursa olsun
// ön-durum (ideas) ve açık pozisyonlar yenilenir; açıldıysa Brain özeti (cockpit brief) de.
export const useOpenIdeaPaperPosition = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (symbol: string) => api.openIdeaPaperPosition(symbol),
    onSuccess: (result) => {
      if (result.status === "opened") {
        void queryClient.invalidateQueries({ queryKey: qk.cockpitBrief });
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: qk.paperTradingState });
      void queryClient.invalidateQueries({ queryKey: qk.ideas });
      void queryClient.invalidateQueries({ queryKey: qk.cockpitBrief });
      void queryClient.invalidateQueries({ queryKey: qk.decisionMatrix });
    },
  });
};

export const useBacktestChallenger = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.backtestChallenger,
    queryFn: api.backtestChallenger,
    staleTime: 60_000,
    ...policy,
  });
};

// I6 — Öğrenme Beyni (evidence_bus): tüm öğrenme kanıtı + I2 olgunluk damgası.
export const useEvidenceBus = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.evidenceBus,
    queryFn: api.evidenceBus,
    staleTime: 60_000,
    ...policy,
  });
};

export const useGuardSafety = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.guardSafety,
    queryFn: api.guardSafety,
    staleTime: 60_000,
    ...policy,
  });
};

export const useGuardSafetyAdopt = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.guardSafetyAdopt,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.guardSafety });
    },
  });
};

export const useCalibrationJumps = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.calibrationJumps,
    queryFn: api.calibrationJumps,
    staleTime: 60_000,
    ...policy,
  });
};

export const useHistoricalEdge = (fingerprint: string) => {
  const trimmed = fingerprint.trim();
  const policy = usePanelQueryPolicy(2 * 60_000);
  return useQuery({
    queryKey: qk.historicalEdge(trimmed),
    queryFn: () => api.historicalEdge(trimmed),
    enabled: Boolean(trimmed),
    staleTime: 60_000,
    ...policy,
  });
};

export const useAgentModeConfig = () => {
  const policy = usePanelQueryPolicy(5 * 60_000);
  return useQuery({
    queryKey: qk.agentModeConfig,
    queryFn: api.agentModeConfig,
    staleTime: 60_000,
    ...policy,
  });
};

// ── Governor (self-managing katman) ─────────────────────────────────────────

export const useGovernorReport = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.governorReport,
    queryFn: api.governorReport,
    staleTime: 30_000,
    ...policy,
  });
};

export const useGovernorProposals = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.governorProposals,
    queryFn: api.governorProposals,
    staleTime: 30_000,
    ...policy,
  });
};

export const useApproveGovernorProposal = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (proposalId: string) => api.governorProposalApprove(proposalId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.governorProposals });
      void queryClient.invalidateQueries({ queryKey: qk.governorReport });
    },
  });
};

export const useRejectGovernorProposal = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ proposalId, reason }: { proposalId: string; reason?: string }) =>
      api.governorProposalReject(proposalId, reason),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.governorProposals });
      void queryClient.invalidateQueries({ queryKey: qk.governorReport });
    },
  });
};

export const useMistakes = () => {
  const policy = usePanelQueryPolicy(2 * 60_000);
  return useQuery({
    queryKey: qk.mistakes,
    queryFn: api.mistakes,
    staleTime: 60_000,
    ...policy,
  });
};

export const useRiskCorrelation = () => {
  const policy = usePanelQueryPolicy(2 * 60_000);
  return useQuery({
    queryKey: qk.riskCorrelation,
    queryFn: api.riskCorrelation,
    staleTime: 60_000,
    ...policy,
  });
};

export const useDecisionMatrix = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.cockpitBrief,
    queryFn: api.cockpitBrief,
    select: (brief: CockpitBrief) => brief.decision_matrix as DecisionMatrix,
    staleTime: 15_000,
    ...policy,
  });
};

export const useAgentMatrix = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.cockpitBrief,
    queryFn: api.cockpitBrief,
    select: (brief: CockpitBrief) => brief.agent_matrix as AgentMatrix,
    staleTime: 15_000,
    ...policy,
  });
};

export const useShadowComparison = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.shadowComparison,
    queryFn: api.shadowComparison,
    staleTime: 15_000,
    ...policy,
  });
};

export const useConflictGateStatus = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.conflictGateStatus,
    queryFn: api.conflictGateStatus,
    staleTime: 30_000,
    ...policy,
  });
};

export const useConflictGateValidation = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.conflictGateValidation,
    queryFn: api.conflictGateValidation,
    staleTime: 30_000,
    ...policy,
  });
};

export const useCockpitBrief = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.cockpitBrief,
    queryFn: api.cockpitBrief,
    staleTime: 15_000,
    ...policy,
  });
};

export const useRiskHalts = () => {
  const policy = usePanelQueryPolicy(30_000);
  return useQuery({
    queryKey: qk.riskHalts,
    queryFn: api.riskHalts,
    staleTime: 15_000,
    ...policy,
  });
};

export const useReplayStatus = () => {
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.replayStatus,
    queryFn: api.replayStatus,
    staleTime: 60_000,
    ...policy,
  });
};

export const useReplayBacktest = () => {
  const policy = usePanelQueryPolicy();
  return useQuery({
    queryKey: qk.replayBacktest,
    queryFn: api.replayBacktest,
    enabled: false,
    retry: false,
    staleTime: 5 * 60_000,
    ...policy,
  });
};

export const useReplaySnapshot = (snapshotId?: string | null) => {
  const id = snapshotId ?? "";
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.replaySnapshot(id),
    queryFn: () => api.replaySnapshot(id),
    enabled: Boolean(id),
    staleTime: 60_000,
    ...policy,
  });
};

export const useReplayDecisionTrace = (snapshotId?: string | null) => {
  const id = snapshotId ?? "";
  const policy = usePanelQueryPolicy(60_000);
  return useQuery({
    queryKey: qk.replayDecisionTrace(id),
    queryFn: () => api.replayDecisionTrace(id),
    enabled: Boolean(id),
    staleTime: 60_000,
    ...policy,
  });
};

export type ChatInput = string | { message: string; history?: ChatTurn[] };

export const useChat = () =>
  useMutation({
    // string (eski çağrı) veya { message, history } — history son konuşma
    // turlarını backend LLM bağlamına taşır (takip sorusu anlaşılsın diye).
    mutationFn: (input: ChatInput) =>
      typeof input === "string" ? api.chat(input) : api.chat(input.message, input.history),
  });

export const useTradeTickets = () => {
  const policy = usePanelQueryPolicy(15_000);
  return useQuery({
    queryKey: qk.cockpitBrief,
    queryFn: api.cockpitBrief,
    select: (brief: CockpitBrief) => brief.trade_tickets as TradeTicketList,
    staleTime: 15_000,
    ...policy,
  });
};

export const useNotifications = () => {
  const policy = usePanelQueryPolicy(10_000);
  return useQuery({
    queryKey: qk.notifications,
    queryFn: () => api.notifications(false),
    staleTime: 5_000,
    ...policy,
  });
};

/** Owner bekleyen (limit/stop) emirleri. */
export const usePendingOrders = () =>
  useQuery({
    queryKey: qk.pendingOrders,
    queryFn: api.pendingOrders,
    staleTime: 5_000,
    refetchInterval: 8_000,
  });

/** Owner emir aç (market/limit/stop/stop_limit). */
export const usePlaceOrder = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.placeOrder,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.pendingOrders });
      void queryClient.invalidateQueries({ queryKey: qk.paperTradingState });
      void queryClient.invalidateQueries({ queryKey: qk.cockpitBrief });
      void queryClient.invalidateQueries({ queryKey: qk.decisionMatrix });
    },
  });
};

/** Bekleyen emir iptal. */
export const useCancelOrder = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (orderId: string) => api.cancelOrder(orderId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.pendingOrders });
    },
  });
};

export const useAckNotification = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.ackNotification(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.notifications });
    },
  });
};

export const useAckAllNotifications = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.ackAllNotifications,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.notifications });
    },
  });
};

export const useAgentBriefing = () => {
  const policy = usePanelQueryPolicy(15_000);
  return useQuery({
    queryKey: qk.agentBriefing,
    queryFn: api.agentBriefing,
    staleTime: 5_000,
    ...policy,
  });
};

export const useHaltReset = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: api.riskHaltsReset,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: qk.riskHalts });
      void queryClient.invalidateQueries({ queryKey: qk.dashboardState });
      void queryClient.invalidateQueries({ queryKey: qk.cockpitBrief });
      void queryClient.invalidateQueries({ queryKey: qk.paperTradingState });
      void queryClient.invalidateQueries({ queryKey: qk.decisionMatrix });
    },
  });
};
