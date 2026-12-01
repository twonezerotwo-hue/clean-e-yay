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

// Yeni veri kaynakları (src_alt, src_ref, src_fund) — /api/v1/data/{alt,reference,fundamentals}.
export type SourceRow<T> = { status?: string; fetched_at?: string | null; error?: string | null; data?: T | null };

export type AltDataView = {
  generated_at?: string;
  missing?: string[];
  sources?: {
    stablecoins?: SourceRow<{ total_usd: number; change_1d_pct?: number | null; change_7d_pct?: number | null;
      change_30d_pct?: number | null }>;
    btc_onchain?: SourceRow<{ transactions_per_day?: { last: number; avg_7d: number; avg_30d: number } | null;
      hash_rate_th_s?: { last: number; avg_7d: number; avg_30d: number } | null }>;
    mempool?: SourceRow<{ pending_tx?: number; fee_fastest_sat_vb?: number; fee_hour_sat_vb?: number }>;
    fear_greed?: SourceRow<{ value: number; classification?: string; avg_7d?: number }>;
    // dp_evidence — FRED kredi/stres/likidite, TGA, net likidite; CFTC COT.
    credit_liquidity?: SourceRow<{
      series?: Record<string, { label: string; date: string; value: number; change_4w?: number | null }>;
      tga?: { date: string; tga_musd: number; change_1w_musd?: number | null } | null;
      net_liquidity_musd?: number; net_liquidity_formula?: string }>;
    cot?: SourceRow<Record<string, { report_date: string; net?: number | null; net_pct_oi?: number | null;
      change_1w?: number | null }>>;
  };
};

export type FuturesRow = { contract_month: string; last_trade: string; days: number; business_days: number };

export type ReferenceDataView = {
  generated_at?: string;
  futures?: Record<string, { ticker: string; venue: string; front: FuturesRow; next: FuturesRow[]; roll_window: boolean }>;
  holidays?: Record<string, string[]>;
  sources?: { corporate_actions?: SourceRow<Record<string, { dividends: { date: string; amount: number }[];
    splits: { date: string; ratio: string }[] }>> };
};

export type FundSignal = { direction: string; strength: number; sector_etf?: string | null; sector_strength?: number };

export type FundamentalsRow = {
  name?: string | null;
  sector_etf?: string | null;
  filings?: { form: string; filed: string }[];
  earnings?: { reported?: { date: string; eps_surprise_pct?: number | null; revenue_surprise_pct?: number | null }[];
    next?: { date?: string; hour?: string } | null } | null;
  fda?: { devices?: { date?: string }[]; drugs?: { date?: string }[] } | null;
  trials?: { by_status?: Record<string, number> } | null;
  contracts?: { awards?: number; total_usd?: number; capped?: boolean } | null;
  signal?: FundSignal | null;
  summaries?: { type?: string; filed?: string; summary: string }[];
};

export type FundamentalsView = { generated_at?: string; authority?: string; by_symbol?: Record<string, FundamentalsRow> };

export type ObservabilityView = {
  generated_at?: string;
  tick?: { status?: string; samples?: number; total_sec?: Record<string, number> | null;
    trigger?: { day?: string; counts?: Record<string, number>; last_reason?: string; last_at?: string } };
  providers?: { count: number; ok: number; by_provider: Record<string, { status?: string; calls: number;
    fallbacks: number; success_share?: number | null; last_error?: string | null }> };
  quota?: Record<string, { count?: number; day?: string; denied?: number; per_day?: number }>;
  connectors?: { open: string[]; hosts: Record<string, { calls: number; ok: number; failures: number; retries: number;
    short_circuited: number; opened: number; state: "closed" | "open" | "half_open"; open_in?: string[];
    last_error?: string | null; last_error_at?: string | null }> };
  streams?: Record<string, { connected?: boolean; messages?: number; reconnects?: number; last_error?: string | null }>;
  learning?: { status?: string; completed_at?: string; duration_ms?: number; errors?: number };
  cost?: { llm_tokens_today?: number; llm_daily_budget?: number; llm_budget_share?: number | null };
  alerts?: { window_days: number; episodes: number; flapping_share?: number | null;
    by_key: Record<string, { raised: number; resolved: number; repeats: number; mean_duration_min?: number | null;
      flapping_share?: number | null }> };
  releases?: { window_days: number; released: number; captured: number; capture_share?: number | null;
    median_detection_min?: number | null };
  // Ajan orkestratörü (ag_orch) + grafik ajanı / incelemesi (ag_chart, kh_chart).
  agents?: {
    vision_model?: string;
    agents?: Record<string, { task?: string; privacy?: string; daily_calls?: number; calls_today: number;
      outcomes: Record<string, number>; avg_latency_ms?: number | null; last_model?: string | null;
      last_at?: string | null }>;
    chart?: { status: string; reviews?: number; valid_share?: number; grounded_level_share?: number | null;
      agreement?: { agree: number; partial: number; contradict: number };
      recent?: { symbol: string; timeframe: string; pattern?: string | null; bias?: string | null;
        system_lean?: string | null; agreement?: string | null; note?: string | null; tagged?: boolean;
        levels?: { price: number; kind: string }[] }[] };
    news_race?: { status?: string; readout_after?: string; min_pairs?: number; pairs?: number; resolved?: number;
      agent_hit?: number | null; classifier_hit?: number | null; placebo_hit?: number | null };
  };
};

export type ReadinessCriterion = { id: string; passed: boolean; target?: string; reason?: string };
