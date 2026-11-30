// Owner/karar ekranlarının görünüm tipleri (ui_cockpit, kh_explain, ui_onboard, ui_admin,
// ui_perf). Uçlar sözleşmede `additionalProperties: true` ViewModel olarak tanımlı
// (contracts/openapi.yaml); alanlar backend'in döndürdüğü şekli birebir izler.

export type ChainModule = { module: string; label: string; lean: number; layer?: string | null };

export type DecisionChainRow = {
  timeframe: string;
  signal: {
    direction?: string | null;
    consensus_score?: number | null;
    directional_strength?: number | null;
    confidence?: number | null;
    calibrated_p_win?: number | null;
    dominant_module?: string | null;
  };
  explanation: {
    drivers?: ChainModule[];
    against?: ChainModule[];
    blocker?: string | null;
    why_now?: string | null;
  };
  risk: {
    candidate_action?: string | null;
    action?: string | null;
    blocked_by?: string[] | null;
    reason?: string | null;
    expected_value?: number | null;
    size_multiplier?: number | null;
    execution_state?: string | null;
    status?: string | null;
  };
  approval: {
    lifecycle_state?: string | null;
    lifecycle_reason?: string | null;
    paper_action?: string | null;
    manual?: { manual_id: string; side: string; requested_at: string; expires_at?: string | null } | null;
  };
};

export type DecisionChainView = {
  symbol: string;
  snapshot_id?: string | null;
  generated_at?: string | null;
  risk_gate?: { action?: string; reason?: string } | null;
  decision_source?: { source?: string; published_age_sec?: number | null } | null;
  timeframes: DecisionChainRow[];
};

export type RiskLimits = {
  max_daily_loss_pct?: number | null;
  max_drawdown_pct?: number | null;
  max_open_positions?: number | null;
};

export type RiskProfileView = {
  profile: RiskLimits & { banned_symbols?: string[]; watchlist?: string[]; updated_at?: string | null };
  effective: RiskLimits;
  global: RiskLimits;
};

export type RiskProfileUpdate = RiskLimits & { banned_symbols?: string[]; watchlist?: string[] };

export type FlagLifetime = { owner?: string; since?: string; review_by?: string; why?: string };

export type DataLicense = {
  provider?: string;
  personal_use?: boolean;
  commercial_use?: string;
  third_party_display?: string;
  redistribution?: string;
  fee_note?: string;
};

export type AdminRegistryView = {
  weights?: { version?: string | null } & Record<string, unknown>;
  flag_lifetimes?: Record<string, FlagLifetime>;
  data_licenses?: Record<string, DataLicense>;
  compliance?: { scope?: Record<string, unknown>; retention?: Record<string, string> };
  agent_eval?: {
    news_event_type_accuracy?: number | null;
    injection_refusal_rate?: number | null;
    false_refusal_rate?: number | null;
    floors?: Record<string, number>;
  };
  secrets?: {
    count?: number;
    set?: number;
    secrets?: Record<string, { set?: boolean; fingerprint?: string | null; last_rotated?: string | null; rotations?: number }>;
  };
};

export type ReplayHit = [number, number];

export type WalkForwardProposal = {
  generated_at?: string;
  from_version?: string;
  to_version?: string;
  status?: string;
  in_sample?: { samples?: number; gain?: number | null };
  out_of_sample?: { samples?: number; gain?: number | null };
};

export type ChampionReplayView = {
  generated_at?: string;
  champion_version?: string | null;
  candidate_version?: string | null;
  samples?: number;
  verdict?: string | null;
  candidate_minus_champion_ci95?: [number, number] | null;
  overall?: Record<string, ReplayHit>;
  walk_forward?: { proposals?: WalkForwardProposal[] } | null;
};

// Performans karnesine eklenen alanlar (LearningPerformance'ın üst kümesi).
export type PerformanceExtras = {
  cost_r?: number | null;
  net_expectancy_r?: number | null;
  max_drawdown_r?: number | null;
  profit_factor?: number | null;
  cvar_95_r?: number | null;
  significance?: { p_value?: number | null; n?: number; t_stat?: number | null } | null;
  benchmark?: { system_net_return_pct?: number | null; benchmark_return_pct?: number | null } | null;
  regime_calibration?: Record<string, { n: number; predicted: number; actual: number; gap: number }> | null;
};

export type ReadinessCriterion = { id: string; passed: boolean; target?: string; reason?: string };
