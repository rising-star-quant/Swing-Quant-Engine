/**
 * SIRIX Data Contracts, Auth, and Edge States TypeScript Definitions
 * Strictly mirrors docs/ui-spec/F01_data_contracts_auth_edge_states_spec.md and api/main.py
 */

export type AccountTier = 'FREE' | 'PRO' | 'EXPERT';
export type SupportedLanguage = 'en' | 'he' | 'ar' | 'ru';
export type SupportedTheme = 'obsidian-dark' | 'sirius-ice-light' | 'midnight-sapphire';
export type UniverseCode = 'RUT' | 'MID';
export type SystemState = 'NORMAL' | 'DEFENSIVE_CASH' | 'HALTED_KILL_SWITCH';
export type TimeBarrierUrgency = 'FRESH' | 'MATURING' | 'CRITICAL';
export type StyleLensId = 'sniper' | 'balanced' | 'trend_rider';
export type LensStatus = 'ACTIVE' | 'AWAITING_NEXT_EOD';

export interface LensPolicyBadgeDTO {
  lens_id: StyleLensId;
  display_name: string;
  compact_subtitle: string;
  entry_gate_label: string;
  min_primary_score: number;
  min_ev_r_multiple: number;
  stop_atr_mult: number;
  profit_atr_mult: number | null;
  max_holding_days: number;
  chandelier_atr_mult: number;
  max_positions_cap: number;
  max_heat_cap_pct: number;
}

export interface LensComparisonCardDTO {
  lens_id: StyleLensId;
  display_name: string;
  status: LensStatus;
  as_of_utc: string;
  is_stale_epoch: boolean;
  policy: LensPolicyBadgeDTO;
  total_equity_usd: number;
  cash_balance_usd: number;
  invested_capital_usd: number;
  cumulative_return_pct: number;
  daily_change_pct: number;
  portfolio_heat_pct: number;
  max_heat_cap_pct: number;
  open_positions_count: number;
  max_positions_cap: number;
  closed_trades_count: number;
  win_rate_pct: number;
  avg_winner_r: number;
  expectancy_r: number;
  max_drawdown_pct: number;
}

export interface AlignedEquitySeriesPoint {
  date: string;
  sniper_nav: number;
  balanced_nav: number;
  trend_rider_nav: number;
  sniper_return_pct: number;
  balanced_return_pct: number;
  trend_rider_return_pct: number;
  benchmark_iwm_norm: number;
}

export interface ParliamentComparisonResponse {
  as_of_utc: string;
  epoch_id: number;
  epoch_alias: string;
  state_revision_id: string;
  is_legacy_fallback: boolean;
  lenses: LensComparisonCardDTO[];
  aligned_equity_series: AlignedEquitySeriesPoint[];
}

export type ExitReasonCode =
  | 'TAKE_PROFIT_HIT'
  | 'CHANDELIER_STOP_HIT'
  | 'TIME_BARRIER_EXPIRED'
  | 'EARNINGS_BLACKOUT_EXIT'
  | 'KILL_SWITCH_LIQUIDATION'
  | 'EPOCH_RESET_LIQUIDATION';

export type RejectionStageCode =
  | 'STAGE_1_LIQUIDITY'
  | 'STAGE_2_EARNINGS_BLACKOUT'
  | 'STAGE_3_CHOPPINESS_FILTER'
  | 'STAGE_4_MOMENTUM_RANK'
  | 'PORTFOLIO_HEAT_CAP';

/* ==========================================================================
   1. Authentication Contracts (/api/v1/auth/*)
   ========================================================================== */

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  expires_in_seconds: number;
  user_id: string;
  account_tier: AccountTier;
}

/* ==========================================================================
   2. Portfolio Overview Contract (GET /api/v1/portfolio/overview)
   ========================================================================== */

export interface DefensiveModeContext {
  is_active: boolean;
  reason_code: 'REGIME_VOLATILITY_SPIKE' | 'UNIVERSE_CHOPPINESS_HIGH' | 'KILL_SWITCH_ACTIVE';
  title: string;
  explanation: string;
  candidates_evaluated: number;
  capital_preserved_pct: number;
}

export interface HoldingSummaryCard {
  ticker: string;
  company_name: string;
  universe: UniverseCode;
  shares: number;
  entry_price: number;
  current_price: number;
  position_value: number;
  unrealized_pnl: number;
  unrealized_pnl_pct: number;
  weight_pct: number;
  days_held: number;
  max_hold_days: number;
  time_barrier_urgency: TimeBarrierUrgency;
  conviction_score: number | null; // Masked (null) for FREE tier
  stop_distance_atr: number | null; // Masked (null) for FREE tier
}

export interface PortfolioOverviewResponse {
  as_of_timestamp: string;
  account_tier: AccountTier;
  system_state: SystemState;
  epoch_id?: number;
  epoch_alias?: string;
  state_revision_id?: string;
  active_lens?: LensPolicyBadgeDTO;
  lens_status?: LensStatus;
  max_positions_cap?: number;
  available_lenses?: LensPolicyBadgeDTO[];
  audit_closed_trades_count?: number;
  total_equity: number;
  cash_balance: number;
  invested_capital: number;
  daily_change_usd: number;
  daily_change_pct: number;
  inception_return_usd: number;
  inception_return_pct: number;
  portfolio_heat_pct: number;
  max_portfolio_heat_pct: number;
  active_positions_count: number;
  visible_positions_count: number;
  is_truncated_for_tier: boolean;
  defensive_mode_context: DefensiveModeContext | null;
  holdings: HoldingSummaryCard[];
}

/* ==========================================================================
   2A. E.1 Portfolio Epochs & Continuous TWR Equity History Contracts
   ========================================================================== */

export interface EpochMarker {
  epoch_id: number;
  alias: string;
}

export interface PortfolioEpochRecord {
  epoch_id: number;
  epoch_alias: string;
  reset_timestamp_utc: string;
  closing_equity_before_reset: number | null;
  starting_equity: number;
  positions_liquidated_count: number;
  triggered_by: 'GENESIS' | 'GITHUB_ACTIONS_MANUAL' | 'PWA_AUTHORIZED_USER' | string;
  closed_at_utc?: string | null;
  epoch_return_pct?: number | null;
}

export interface PortfolioEpochsResponse {
  active_epoch_id: number;
  active_epoch_alias: string;
  state_revision_id: string;
  epochs: PortfolioEpochRecord[];
}

export interface EquityHistoryPoint {
  date: string;
  raw_portfolio_value: number;
  cumulative_algo_return_pct: number;
  epoch_id: number;
  epoch_marker: EpochMarker | null;
}

export interface EquityHistoryResponse {
  active_epoch_id: number;
  active_epoch_alias: string;
  state_revision_id: string;
  lens_id?: StyleLensId;
  points: EquityHistoryPoint[];
}

export interface EpochChangeEvent {
  previousEpochId: number | null;
  newEpochId: number;
  newEpochAlias: string;
  previousStateRev: string | null;
  newStateRev: string;
}

/* ==========================================================================
   3. Position Deep-Dive Inspector (GET /api/v1/portfolio/positions/{ticker})
   ========================================================================== */

export interface DailyCandleBar {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface TripleBarrierLevels {
  take_profit_price: number | null;
  take_profit_pct: number | null;
  entry_price: number;
  current_price: number;
  initial_stop_price?: number | null;
  chandelier_stop_price: number | null;
  chandelier_stop_pct: number | null;
  atr_14: number | null;
  stop_distance_atr: number | null;
  chandelier_atr_mult?: number | null;
  profit_atr_mult?: number | null;
}

export interface PositionDeepDiveResponse {
  ticker: string;
  company_name: string;
  universe: UniverseCode;
  sector: string;
  lens_id?: StyleLensId;
  active_lens?: LensPolicyBadgeDTO;
  account_tier: AccountTier;
  is_tier_restricted: boolean;
  entry_date: string;
  days_held: number;
  max_hold_days: number;
  days_remaining: number;
  time_barrier_urgency: TimeBarrierUrgency;
  shares: number;
  position_value: number;
  weight_pct?: number | null;
  unrealized_pnl: number;
  unrealized_pnl_pct: number;
  stop_distance_pct?: number | null;
  tp_distance_pct?: number | null;
  consensus_lenses?: StyleLensId[];
  r_multiple_current: number | null;
  conviction_score: number | null;
  momentum_rank_pct: number | null;
  next_earnings_date: string | null;
  days_until_earnings: number | null;
  earnings_blackout_SAFE: boolean;
  triple_barrier: TripleBarrierLevels;
  recent_candles: DailyCandleBar[];
  strategy_rationale: string;
}

/* ==========================================================================
   4. Algorithmic Universe Search (GET /api/v1/search/{ticker})
   ========================================================================== */

export interface GateCheckResult {
  stage: string;
  passed: boolean;
  metric_label: string;
  metric_value: string;
  threshold_required: string;
}

export interface LensSearchDecision {
  status: 'HELD' | 'PASS' | 'QUEUE' | 'REJECT';
  reason: string;
}

export interface TickerSearchResult {
  query_ticker: string;
  company_name: string;
  universe: UniverseCode;
  as_of_date: string;
  account_tier: AccountTier;
  status: 'HELD' | 'REJECTED';
  rejection_stage: RejectionStageCode | null;
  headline_verdict: string;
  plain_English_explanation: string;
  conviction_score: number | null;
  gate_checks: GateCheckResult[];
  lens_decisions?: Record<StyleLensId, LensSearchDecision>;
}

/* ==========================================================================
   5. Audit Log (GET /api/v1/audit-log?lens=all|sniper|balanced|trend_rider)
   ========================================================================== */

export type AuditLensFilter = 'all' | StyleLensId;

export interface ClosedTradeRecord {
  trade_id: string;
  ticker: string;
  company_name: string;
  universe: UniverseCode;
  lens_id?: StyleLensId;
  entry_date: string;
  exit_date: string;
  days_held: number;
  shares: number;
  entry_price: number;
  exit_price: number;
  realized_pnl: number;
  realized_pnl_pct: number;
  r_multiple: number;
  exit_reason: ExitReasonCode;
  exit_reason_label: string;
}

export interface AuditLogResponse {
  lens_id?: AuditLensFilter;
  account_tier: AccountTier;
  total_closed_trades: number;
  win_rate_pct: number;
  avg_r_multiple: number;
  cumulative_realized_pnl: number;
  is_truncated_for_tier: boolean;
  csv_export_allowed: boolean;
  trades: ClosedTradeRecord[];
}

/* ==========================================================================
   5B. GUI v2 Multi-Lens Decision Desk Contracts (GET /api/v1/desk)
   ========================================================================== */

export type ChartTimeframeId = '1D' | '1W' | '1M' | '3M' | '6M' | 'YTD' | '1Y' | '5Y' | 'ALL';
export type BenchmarkKey = 'iwm' | 'mdy' | 'spy';
export type RuntimeEnvironment = 'production' | 'staging' | 'sandbox' | 'test';

export interface DailySellOrder {
  ticker: string;
  universe: UniverseCode;
  exit_reason: string;
  exit_date: string;
}

export interface DailyBuyOrder {
  ticker: string;
  universe: UniverseCode;
  weight_pct: number;
  stop_distance_pct: number;
  tp_distance_pct: number | null;
  max_holding_days: number;
  consensus_lenses: StyleLensId[];
}

export interface DailyLensOrders {
  sell: DailySellOrder[];
  buy: DailyBuyOrder[];
}

export interface DeskHolding {
  ticker: string;
  company_name: string | null;
  universe: UniverseCode;
  entry_date: string;
  entry_price: number;
  current_price: number;
  weight_pct: number;
  unrealized_pnl_pct: number;
  stop_price: number;
  stop_distance_pct: number;
  take_profit_price: number | null;
  tp_distance_pct: number | null;
  days_held: number;
  max_holding_days: number;
  timeline_phase: TimeBarrierUrgency;
  consensus_lenses: StyleLensId[];
  conviction_score: number | null;
}

export interface DeskLensSnapshot {
  lens_id: StyleLensId;
  display_name: string;
  policy_summary: string;
  lens_status: LensStatus;
  invested_pct: number;
  cash_pct: number;
  cash_balance_usd?: number;
  cash_parking_mode?: string;
  cash_parking_allocations?: Array<{
    symbol: string;
    weight_pct: number;
    amount_usd: number;
  }>;
  portfolio_heat_pct: number;
  max_heat_cap_pct: number;
  open_positions_count: number;
  max_positions_cap: number;
  daily_return_pct: number;
  cumulative_return_pct: number;
  max_drawdown_pct: number;
  win_rate_pct: number;
  avg_winner_pct: number;
  avg_loser_pct: number;
  avg_hold_days: number;
  closed_trades_count: number;
  today_orders: DailyLensOrders;
  holdings: DeskHolding[];
}

export interface DeskEquityPoint {
  date: string;
  sniper_nav: number;
  balanced_nav: number;
  trend_rider_nav: number;
  benchmark_iwm_norm: number;
  benchmark_mdy_norm: number | null;
  benchmark_spy_norm: number | null;
}

export type RocketExposureState = 'CASH' | 'PILOT' | 'FULL';

export interface RocketOpenPosition {
  ticker?: string;
  entry_date?: string;
  entry_price?: number;
  initial_shares?: number;
  remaining_shares?: number;
  initial_stop_price?: number;
  active_stop_price?: number;
  bars_held?: number;
  leg1_taken?: boolean;
  [key: string]: unknown;
}

export interface RocketLensState {
  equity: number;
  cash: number;
  exposure_state: RocketExposureState;
  open_positions: Record<string, RocketOpenPosition>;
  open_positions_count: number;
  satellite_weight: number;
  params_version: string;
  as_of_date?: string | null;
  max_slots?: number | null;
  risk_scalar?: number | null;
  closed_trades_count?: number | null;
}

export interface DeskResponse {
  as_of_eod: string;
  as_of_utc: string;
  epoch_id: number;
  epoch_alias: string;
  state_revision_id: string;
  environment: RuntimeEnvironment;
  kill_switch_active: boolean;
  lenses: Record<StyleLensId, DeskLensSnapshot>;
  equity_series: DeskEquityPoint[];
  rocket?: RocketLensState | null;
}

export type RebalanceMode = 'periodic' | 'deposit';
export type RebalanceAction = 'BUY' | 'SELL' | 'HOLD';

export interface RebalanceRequest {
  mode: RebalanceMode;
  deposit_amount?: number;
  target_weights?: Record<string, number>;
  current_values?: Record<string, number>;
}

export interface RebalanceSleeveResult {
  sleeve: string;
  current_value: number;
  current_pct: number;
  target_pct: number;
  drift_pct: number;
  drift_alert: boolean;
  action: RebalanceAction;
  amount: number;
}

export interface RebalanceResponse {
  mode: RebalanceMode;
  total_equity: number;
  new_total: number;
  deposit_amount: number;
  drift_threshold_pct: number;
  sleeves: RebalanceSleeveResult[];
}

/* ==========================================================================
   6. User Preferences & Risk Guardrails (GET / PATCH /api/v1/preferences)
   ========================================================================== */

export interface RiskGuardrailConfig {
  max_portfolio_heat_pct: number;
  risk_per_trade_pct: number;
  time_barrier_days: number;
  earnings_blackout_days: number;
  active_universes: UniverseCode[];
  zero_override_enforced: true;
  kill_switch_active: boolean;
}

export interface UserPreferencesResponse {
  user_id: string;
  account_tier: AccountTier;
  language: SupportedLanguage;
  theme: SupportedTheme;
  notifications_enabled: boolean;
  guardrails_editable: boolean;
  guardrails: RiskGuardrailConfig;
}

export interface UserPreferencesUpdateRequest {
  language?: SupportedLanguage;
  theme?: SupportedTheme;
  notifications_enabled?: boolean;
  guardrails?: Partial<RiskGuardrailConfig>;
}

/* ==========================================================================
   7. F04 V2 Calm UI & Progressive Disclosure Contracts (Stage 1 Alignment)
   ========================================================================== */

export type CalmLensId = 'sniper' | 'balanced' | 'trend_rider' | 'rocket';
export type CalmSleeveId = 'balanced' | 'trend_rider' | 'rocket';
export type MarketRegimeState = 'BULL / NORMAL' | 'CAUTION' | 'RISK-OFF';
export type CalmTabId = 'overview' | 'positions' | 'sleeves' | 'system';
export type CalmTimeframe = '1D' | '1W' | '1M' | '3M' | 'YTD' | 'ALL';

export interface CalmLensPolicyBadgeDTO {
  lens_id: CalmLensId;
  display_name: string;
  target_weight_pct: number;
  initial_equity_usd: number;
  entry_gate_label: string;
  stop_rule_label: string;
  max_holding_days: number | null;
}

export interface CalmActivePositionDTO {
  ticker: string;
  lens_id: CalmLensId;
  weight_pct: number;
  entry_date: string;
  entry_price: number;
  current_price: number;
  shares: number;
  ratchet_stop_price: number;
  stop_distance_pct: number;
  take_profit_price: number | null;
  unrealized_pnl_usd: number;
  unrealized_pnl_pct: number;
  unrealized_r_multiple: number;
}

export interface CalmCashParkingDTO {
  mode: '50_SPY_50_SGOV' | 'SGOV_ONLY';
  spy_amount: number;
  sgov_amount: number;
  parking_pnl_daily?: number | null;
}

export interface CalmPortfolioSummaryResponse {
  as_of_utc: string;
  epoch_id: string;
  environment: 'STAGING' | 'PRODUCTION';
  regime_state: MarketRegimeState;
  cash_parking_mode: string;
  cash_parking?: CalmCashParkingDTO | null;
  total_equity_usd: number;
  initial_equity_usd: number;
  cumulative_return_pct: number;
  max_drawdown_pct: number;
  active_lens: CalmLensPolicyBadgeDTO;
  lens_status: LensStatus;
  open_positions_count: number;
  positions: CalmActivePositionDTO[];
}

export interface CalmAlignedEquityPoint {
  date: string;
  portfolio_nav: number;
  balanced_nav: number;
  trend_rider_nav: number;
  rocket_nav: number;
  spy_norm: number;
}

export interface CalmLensComparisonCardDTO {
  lens_id: CalmLensId;
  display_name: string;
  status: LensStatus;
  as_of_utc: string;
  is_stale_epoch: boolean;
  target_weight_pct: number;
  initial_equity_usd: number;
  total_equity_usd: number;
  cash_balance_usd: number;
  invested_capital_usd: number;
  cumulative_return_pct: number;
  open_positions_count: number;
  max_drawdown_pct: number;
  volatility_label: string;
  sparkline_series: number[];
  cash_parking?: CalmCashParkingDTO | null;
}

export interface CalmParliamentComparisonResponse {
  as_of_utc: string;
  epoch_id: number;
  epoch_alias: string;
  state_revision_id: string;
  regime_state: MarketRegimeState;
  is_legacy_fallback: boolean;
  lenses: CalmLensComparisonCardDTO[];
  aligned_equity_series: CalmAlignedEquityPoint[];
}
