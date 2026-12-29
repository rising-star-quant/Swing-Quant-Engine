import {
  AccountTier,
  AuditLensFilter,
  AuditLogResponse,
  AuthTokenResponse,
  ClosedTradeRecord,
  DailyCandleBar,
  DeskResponse,
  EpochChangeEvent,
  EquityHistoryPoint,
  EquityHistoryResponse,
  ExitReasonCode,
  GateCheckResult,
  HoldingSummaryCard,
  LensPolicyBadgeDTO,
  LensSearchDecision,
  LensStatus,
  ParliamentComparisonResponse,
  PortfolioEpochRecord,
  PortfolioEpochsResponse,
  PortfolioOverviewResponse,
  PositionDeepDiveResponse,
  RejectionStageCode,
  StyleLensId,
  SupportedLanguage,
  SupportedTheme,
  TickerSearchResult,
  TimeBarrierUrgency,
  UniverseCode,
  UserPreferencesResponse,
  UserPreferencesUpdateRequest,
  RebalanceRequest,
  RebalanceResponse,
  CalmLensId,
  CalmParliamentComparisonResponse,
  CalmPortfolioSummaryResponse,
} from '../types/sirix';
import { buildApiUrl, RUNTIME_CONFIG } from '../config/runtimeConfig';
import { formatNyTradingDate } from '../utils/marketTime';

const CACHE_PREFIX = 'sirix_eod_cache_v2_';
const EPOCH_ID_STORAGE_KEY = 'sirix_active_epoch_id';
const EPOCH_ALIAS_STORAGE_KEY = 'sirix_active_epoch_alias';
const STATE_REV_STORAGE_KEY = 'sirix_state_revision_id';

export const DEFAULT_LENS_POLICIES: Record<StyleLensId, LensPolicyBadgeDTO> = {
  sniper: {
    lens_id: 'sniper',
    display_name: '🎯 Sniper',
    compact_subtitle: '10d • 3.5x',
    entry_gate_label: 'Score >= 88 • EV >= 0.35R',
    min_primary_score: 88,
    min_ev_r_multiple: 0.35,
    stop_atr_mult: 1.5,
    profit_atr_mult: 3.5,
    max_holding_days: 10,
    chandelier_atr_mult: 2.0,
    max_positions_cap: 4,
    max_heat_cap_pct: 5.0,
  },
  balanced: {
    lens_id: 'balanced',
    display_name: '⚖️ Balanced',
    compact_subtitle: '14d • 4.5x',
    entry_gate_label: 'Score >= 75 • EV > 0.0R',
    min_primary_score: 75,
    min_ev_r_multiple: 0.0,
    stop_atr_mult: 2.0,
    profit_atr_mult: 4.5,
    max_holding_days: 14,
    chandelier_atr_mult: 2.5,
    max_positions_cap: 10,
    max_heat_cap_pct: 6.0,
  },
  trend_rider: {
    lens_id: 'trend_rider',
    display_name: '🌊 Trend Rider',
    compact_subtitle: '60d • ∞ TP',
    entry_gate_label: 'Score >= 75 • EV > 0.0R',
    min_primary_score: 75,
    min_ev_r_multiple: 0.0,
    stop_atr_mult: 2.5,
    profit_atr_mult: null,
    max_holding_days: 60,
    chandelier_atr_mult: 3.5,
    max_positions_cap: 8,
    max_heat_cap_pct: 6.0,
  },
};

export const ALL_DEFAULT_LENSES: LensPolicyBadgeDTO[] = [
  DEFAULT_LENS_POLICIES.sniper,
  DEFAULT_LENS_POLICIES.balanced,
  DEFAULT_LENS_POLICIES.trend_rider,
];

const SANDBOX_EPOCHS: PortfolioEpochRecord[] = [
  {
    epoch_id: 1,
    epoch_alias: 'Genesis Baseline',
    reset_timestamp_utc: '2025-04-01T21:00:00Z',
    closing_equity_before_reset: 112450.0,
    starting_equity: 100000.0,
    positions_liquidated_count: 3,
    triggered_by: 'GENESIS',
    closed_at_utc: '2025-05-01T21:00:00Z',
    epoch_return_pct: 12.45,
  },
  {
    epoch_id: 2,
    epoch_alias: 'ATR 2.5x Calibration',
    reset_timestamp_utc: '2025-05-01T21:00:00Z',
    closing_equity_before_reset: 112450.0,
    starting_equity: 100000.0,
    positions_liquidated_count: 3,
    triggered_by: 'GITHUB_ACTIONS_MANUAL',
    closed_at_utc: null,
    epoch_return_pct: 8.45,
  },
];

const SANDBOX_EQUITY_HISTORY: EquityHistoryPoint[] = [
  { date: '2025-04-02', raw_portfolio_value: 100000.0, cumulative_algo_return_pct: 0.0, epoch_id: 1, epoch_marker: null },
  { date: '2025-04-08', raw_portfolio_value: 103200.0, cumulative_algo_return_pct: 3.2, epoch_id: 1, epoch_marker: null },
  { date: '2025-04-15', raw_portfolio_value: 106800.0, cumulative_algo_return_pct: 6.8, epoch_id: 1, epoch_marker: null },
  { date: '2025-04-22', raw_portfolio_value: 109600.0, cumulative_algo_return_pct: 9.6, epoch_id: 1, epoch_marker: null },
  { date: '2025-04-30', raw_portfolio_value: 112450.0, cumulative_algo_return_pct: 12.45, epoch_id: 1, epoch_marker: null },
  {
    date: '2025-05-01',
    raw_portfolio_value: 100000.0,
    cumulative_algo_return_pct: 12.45,
    epoch_id: 2,
    epoch_marker: { epoch_id: 2, alias: 'ATR 2.5x Calibration' },
  },
  { date: '2025-05-05', raw_portfolio_value: 102850.0, cumulative_algo_return_pct: 15.65, epoch_id: 2, epoch_marker: null },
  { date: '2025-05-08', raw_portfolio_value: 105420.0, cumulative_algo_return_pct: 18.54, epoch_id: 2, epoch_marker: null },
  { date: '2025-05-12', raw_portfolio_value: 108450.25, cumulative_algo_return_pct: 21.95, epoch_id: 2, epoch_marker: null },
];

/* ==========================================================================
   Deterministic Institutional Sandbox Telemetry (RUT & MID Universes)
   Matches F01, F02, F03 specifications and api/main.py schemas 100%
   ========================================================================== */

const SANDBOX_HOLDINGS_FULL: HoldingSummaryCard[] = [
  {
    ticker: 'CELH',
    company_name: 'Celsius Holdings Inc.',
    universe: 'MID',
    shares: 310,
    entry_price: 58.40,
    current_price: 65.85,
    position_value: 20413.50,
    unrealized_pnl: 2309.50,
    unrealized_pnl_pct: 12.76,
    weight_pct: 18.82,
    days_held: 4,
    max_hold_days: 14,
    time_barrier_urgency: 'FRESH',
    conviction_score: 94.2,
    stop_distance_atr: 2.45,
  },
  {
    ticker: 'FN',
    company_name: 'Fabrinet',
    universe: 'RUT',
    shares: 92,
    entry_price: 214.20,
    current_price: 231.90,
    position_value: 21334.80,
    unrealized_pnl: 1628.40,
    unrealized_pnl_pct: 8.26,
    weight_pct: 19.67,
    days_held: 6,
    max_hold_days: 14,
    time_barrier_urgency: 'FRESH',
    conviction_score: 91.5,
    stop_distance_atr: 2.18,
  },
  {
    ticker: 'MOD',
    company_name: 'Modine Manufacturing Co.',
    universe: 'RUT',
    shares: 185,
    entry_price: 98.50,
    current_price: 104.25,
    position_value: 19286.25,
    unrealized_pnl: 1063.75,
    unrealized_pnl_pct: 5.84,
    weight_pct: 17.78,
    days_held: 9,
    max_hold_days: 14,
    time_barrier_urgency: 'MATURING',
    conviction_score: 88.7,
    stop_distance_atr: 1.92,
  },
  {
    ticker: 'MEDP',
    company_name: 'Medpace Holdings Inc.',
    universe: 'MID',
    shares: 48,
    entry_price: 388.00,
    current_price: 382.40,
    position_value: 18355.20,
    unrealized_pnl: -268.80,
    unrealized_pnl_pct: -1.44,
    weight_pct: 16.92,
    days_held: 11,
    max_hold_days: 14,
    time_barrier_urgency: 'MATURING',
    conviction_score: 84.1,
    stop_distance_atr: 1.35,
  },
  {
    ticker: 'ANF',
    company_name: 'Abercrombie & Fitch Co.',
    universe: 'MID',
    shares: 115,
    entry_price: 148.60,
    current_price: 159.10,
    position_value: 18296.50,
    unrealized_pnl: 1207.50,
    unrealized_pnl_pct: 7.07,
    weight_pct: 16.87,
    days_held: 13,
    max_hold_days: 14,
    time_barrier_urgency: 'CRITICAL',
    conviction_score: 86.9,
    stop_distance_atr: 1.74,
  },
];

const SANDBOX_DEEP_DIVES: Record<
  string,
  Omit<PositionDeepDiveResponse, 'account_tier' | 'is_tier_restricted'>
> = {
  CELH: {
    ticker: 'CELH',
    company_name: 'Celsius Holdings Inc.',
    universe: 'MID',
    sector: 'Consumer Staples • Functional Beverages',
    entry_date: '2025-05-06',
    days_held: 4,
    max_hold_days: 14,
    days_remaining: 10,
    time_barrier_urgency: 'FRESH',
    shares: 310,
    position_value: 20413.50,
    unrealized_pnl: 2309.50,
    unrealized_pnl_pct: 12.76,
    r_multiple_current: 1.84,
    conviction_score: 94.2,
    momentum_rank_pct: 98.4,
    next_earnings_date: '2025-08-07',
    days_until_earnings: 64,
    earnings_blackout_SAFE: true,
    triple_barrier: {
      take_profit_price: 70.52,
      take_profit_pct: 7.09,
      entry_price: 58.40,
      current_price: 65.85,
      chandelier_stop_price: 60.12,
      chandelier_stop_pct: -8.70,
      atr_14: 2.34,
      stop_distance_atr: 2.45,
    },
    recent_candles: [
      { date: '2025-05-02', open: 56.90, high: 58.15, low: 56.40, close: 57.85, volume: 6820000 },
      { date: '2025-05-05', open: 57.95, high: 59.10, low: 57.60, close: 58.40, volume: 7450000 },
      { date: '2025-05-06', open: 58.45, high: 61.20, low: 58.30, close: 60.85, volume: 9120000 },
      { date: '2025-05-07', open: 60.90, high: 62.75, low: 60.40, close: 62.10, volume: 8340000 },
      { date: '2025-05-08', open: 62.20, high: 64.50, low: 61.95, close: 63.95, volume: 7910000 },
      { date: '2025-05-09', open: 64.05, high: 65.20, low: 63.50, close: 64.70, volume: 6980000 },
      { date: '2025-05-12', open: 64.80, high: 66.40, low: 64.55, close: 65.85, volume: 8150000 },
    ],
    strategy_rationale:
      'Triggered Stage-4 Breakout Rank #3 across S&P MidCap 400 with Choppiness Index at 39.4 (strong directional trend) and 2.1x institutional volume expansion. Trailing Chandelier Stop has ratcheted above entry ($60.12 vs $58.40), locking in +0.42R risk-free floor.',
  },
  FN: {
    ticker: 'FN',
    company_name: 'Fabrinet',
    universe: 'RUT',
    sector: 'Information Technology • Optical Packaging',
    entry_date: '2025-05-02',
    days_held: 6,
    max_hold_days: 14,
    days_remaining: 8,
    time_barrier_urgency: 'FRESH',
    shares: 92,
    position_value: 21334.80,
    unrealized_pnl: 1628.40,
    unrealized_pnl_pct: 8.26,
    r_multiple_current: 1.38,
    conviction_score: 91.5,
    momentum_rank_pct: 96.8,
    next_earnings_date: '2025-08-18',
    days_until_earnings: 75,
    earnings_blackout_SAFE: true,
    triple_barrier: {
      take_profit_price: 252.60,
      take_profit_pct: 8.93,
      entry_price: 214.20,
      current_price: 231.90,
      chandelier_stop_price: 216.85,
      chandelier_stop_pct: -6.49,
      atr_14: 6.90,
      stop_distance_atr: 2.18,
    },
    recent_candles: [
      { date: '2025-05-02', open: 213.80, high: 217.50, low: 212.90, close: 214.20, volume: 910000 },
      { date: '2025-05-05', open: 214.90, high: 219.80, low: 214.20, close: 218.60, volume: 980000 },
      { date: '2025-05-06', open: 218.50, high: 223.40, low: 217.90, close: 222.10, volume: 1050000 },
      { date: '2025-05-07', open: 222.40, high: 226.90, low: 221.30, close: 225.75, volume: 1120000 },
      { date: '2025-05-08', open: 225.50, high: 228.40, low: 223.80, close: 227.15, volume: 890000 },
      { date: '2025-05-09', open: 227.30, high: 230.60, low: 226.70, close: 229.80, volume: 940000 },
      { date: '2025-05-12', open: 230.10, high: 233.20, low: 229.40, close: 231.90, volume: 1080000 },
    ],
    strategy_rationale:
      'Top-decile Russell 2000 optical interconnect leader with persistent 60-day risk-adjusted momentum and low intraday wick noise. Chandelier Stop has ratcheted above entry anchor ($216.85), eliminating principal downside.',
  },
  MOD: {
    ticker: 'MOD',
    company_name: 'Modine Manufacturing Co.',
    universe: 'RUT',
    sector: 'Industrials • Data Center Thermal Systems',
    entry_date: '2025-04-29',
    days_held: 9,
    max_hold_days: 14,
    days_remaining: 5,
    time_barrier_urgency: 'MATURING',
    shares: 185,
    position_value: 19286.25,
    unrealized_pnl: 1063.75,
    unrealized_pnl_pct: 5.84,
    r_multiple_current: 0.96,
    conviction_score: 88.7,
    momentum_rank_pct: 93.1,
    next_earnings_date: '2025-07-30',
    days_until_earnings: 58,
    earnings_blackout_SAFE: true,
    triple_barrier: {
      take_profit_price: 116.80,
      take_profit_pct: 12.04,
      entry_price: 98.50,
      current_price: 104.25,
      chandelier_stop_price: 97.60,
      chandelier_stop_pct: -6.38,
      atr_14: 3.46,
      stop_distance_atr: 1.92,
    },
    recent_candles: [
      { date: '2025-05-02', open: 99.40, high: 101.20, low: 98.80, close: 100.65, volume: 1420000 },
      { date: '2025-05-05', open: 100.80, high: 102.50, low: 100.10, close: 101.90, volume: 1380000 },
      { date: '2025-05-06', open: 101.70, high: 103.10, low: 100.95, close: 102.40, volume: 1290000 },
      { date: '2025-05-07', open: 102.50, high: 103.85, low: 101.60, close: 101.95, volume: 1190000 },
      { date: '2025-05-08', open: 102.10, high: 104.10, low: 101.85, close: 103.40, volume: 1350000 },
      { date: '2025-05-09', open: 103.50, high: 104.60, low: 102.90, close: 103.85, volume: 1260000 },
      { date: '2025-05-12', open: 103.90, high: 105.15, low: 103.40, close: 104.25, volume: 1410000 },
    ],
    strategy_rationale:
      'Entered on high-tight flag breakout in RUT industrial momentum basket. Currently Day 9 of 14; requires +12.04% continuation to hit Ceiling before the Day-14 Time Barrier recycles capital.',
  },
  MEDP: {
    ticker: 'MEDP',
    company_name: 'Medpace Holdings Inc.',
    universe: 'MID',
    sector: 'Health Care • Clinical CRO',
    entry_date: '2025-04-25',
    days_held: 11,
    max_hold_days: 14,
    days_remaining: 3,
    time_barrier_urgency: 'MATURING',
    shares: 48,
    position_value: 18355.20,
    unrealized_pnl: -268.80,
    unrealized_pnl_pct: -1.44,
    r_multiple_current: -0.24,
    conviction_score: 84.1,
    momentum_rank_pct: 89.2,
    next_earnings_date: '2025-07-22',
    days_until_earnings: 50,
    earnings_blackout_SAFE: true,
    triple_barrier: {
      take_profit_price: 448.50,
      take_profit_pct: 17.29,
      entry_price: 388.00,
      current_price: 382.40,
      chandelier_stop_price: 368.10,
      chandelier_stop_pct: -3.74,
      atr_14: 10.59,
      stop_distance_atr: 1.35,
    },
    recent_candles: [
      { date: '2025-05-02', open: 389.50, high: 393.00, low: 386.20, close: 388.90, volume: 310000 },
      { date: '2025-05-05', open: 388.80, high: 391.40, low: 385.00, close: 386.50, volume: 295000 },
      { date: '2025-05-06', open: 386.20, high: 388.70, low: 383.10, close: 384.80, volume: 305000 },
      { date: '2025-05-07', open: 384.90, high: 387.20, low: 381.90, close: 383.60, volume: 280000 },
      { date: '2025-05-08', open: 383.50, high: 386.00, low: 380.40, close: 381.90, volume: 315000 },
      { date: '2025-05-09', open: 382.00, high: 384.80, low: 380.90, close: 383.10, volume: 270000 },
      { date: '2025-05-12', open: 383.20, high: 385.10, low: 381.00, close: 382.40, volume: 290000 },
    ],
    strategy_rationale:
      'Consolidating slightly below entry anchor (-0.24R) while remaining 1.35 ATR above the Chandelier Stop floor ($368.10). Protected by the 14-day Time Barrier in 3 trading days if momentum fails to resume.',
  },
  ANF: {
    ticker: 'ANF',
    company_name: 'Abercrombie & Fitch Co.',
    universe: 'MID',
    sector: 'Consumer Discretionary • Specialty Retail',
    entry_date: '2025-04-23',
    days_held: 13,
    max_hold_days: 14,
    days_remaining: 1,
    time_barrier_urgency: 'CRITICAL',
    shares: 115,
    position_value: 18296.50,
    unrealized_pnl: 1207.50,
    unrealized_pnl_pct: 7.07,
    r_multiple_current: 1.15,
    conviction_score: 86.9,
    momentum_rank_pct: 91.4,
    next_earnings_date: '2025-05-28',
    days_until_earnings: 12,
    earnings_blackout_SAFE: true,
    triple_barrier: {
      take_profit_price: 174.20,
      take_profit_pct: 9.49,
      entry_price: 148.60,
      current_price: 159.10,
      chandelier_stop_price: 150.45,
      chandelier_stop_pct: -5.44,
      atr_14: 4.97,
      stop_distance_atr: 1.74,
    },
    recent_candles: [
      { date: '2025-05-02', open: 151.20, high: 154.00, low: 150.10, close: 153.40, volume: 2150000 },
      { date: '2025-05-05', open: 153.60, high: 156.20, low: 152.80, close: 155.10, volume: 2040000 },
      { date: '2025-05-06', open: 155.00, high: 157.80, low: 154.20, close: 156.90, volume: 1980000 },
      { date: '2025-05-07', open: 157.10, high: 158.90, low: 155.60, close: 157.40, volume: 1890000 },
      { date: '2025-05-08', open: 157.50, high: 159.60, low: 156.80, close: 158.20, volume: 2110000 },
      { date: '2025-05-09', open: 158.30, high: 160.10, low: 157.50, close: 158.75, volume: 1760000 },
      { date: '2025-05-12', open: 158.80, high: 160.45, low: 158.10, close: 159.10, volume: 1930000 },
    ],
    strategy_rationale:
      'Day 13 of 14 — approaching vertical Time Barrier expiration tomorrow at EOD. Position holds +1.15R unrealized gain with Chandelier Stop locked above entry at $150.45.',
  },
};

const SANDBOX_CLOSED_TRADES: ClosedTradeRecord[] = [
  {
    trade_id: 'TRD-2025-041',
    ticker: 'WSM',
    company_name: 'Williams-Sonoma Inc.',
    universe: 'MID',
    entry_date: '2025-04-14',
    exit_date: '2025-04-28',
    days_held: 10,
    shares: 120,
    entry_price: 154.20,
    exit_price: 176.85,
    realized_pnl: 2718.00,
    realized_pnl_pct: 14.69,
    r_multiple: 2.94,
    exit_reason: 'TAKE_PROFIT_HIT',
    exit_reason_label: 'Take-Profit Ceiling Hit (+2.94R)',
  },
  {
    trade_id: 'TRD-2025-040',
    ticker: 'CRS',
    company_name: 'Carpenter Technology Corp.',
    universe: 'RUT',
    entry_date: '2025-04-09',
    exit_date: '2025-04-24',
    days_held: 11,
    shares: 190,
    entry_price: 102.40,
    exit_price: 115.90,
    realized_pnl: 2565.00,
    realized_pnl_pct: 13.18,
    r_multiple: 2.42,
    exit_reason: 'CHANDELIER_STOP_HIT',
    exit_reason_label: 'Trailing Chandelier Ratchet (+2.42R)',
  },
  {
    trade_id: 'TRD-2025-039',
    ticker: 'ELF',
    company_name: 'e.l.f. Beauty Inc.',
    universe: 'MID',
    entry_date: '2025-04-01',
    exit_date: '2025-04-21',
    days_held: 14,
    shares: 140,
    entry_price: 118.50,
    exit_price: 124.80,
    realized_pnl: 882.00,
    realized_pnl_pct: 5.32,
    r_multiple: 0.91,
    exit_reason: 'TIME_BARRIER_EXPIRED',
    exit_reason_label: '14-Day Time Barrier Recycle (+0.91R)',
  },
  {
    trade_id: 'TRD-2025-038',
    ticker: 'RMBS',
    company_name: 'Rambus Inc.',
    universe: 'RUT',
    entry_date: '2025-03-26',
    exit_date: '2025-04-03',
    days_held: 6,
    shares: 310,
    entry_price: 59.80,
    exit_price: 56.15,
    realized_pnl: -1131.50,
    realized_pnl_pct: -6.10,
    r_multiple: -1.00,
    exit_reason: 'CHANDELIER_STOP_HIT',
    exit_reason_label: 'Initial Chandelier Stop Floor (-1.00R)',
  },
  {
    trade_id: 'TRD-2025-037',
    ticker: 'WING',
    company_name: 'Wingstop Inc.',
    universe: 'MID',
    entry_date: '2025-03-18',
    exit_date: '2025-03-28',
    days_held: 8,
    shares: 52,
    entry_price: 342.00,
    exit_price: 368.40,
    realized_pnl: 1372.80,
    realized_pnl_pct: 7.72,
    r_multiple: 1.65,
    exit_reason: 'EARNINGS_BLACKOUT_EXIT',
    exit_reason_label: 'Pre-Earnings Blackout Shield (+1.65R)',
  },
  {
    trade_id: 'TRD-2025-036',
    ticker: 'POWL',
    company_name: 'Powell Industries Inc.',
    universe: 'RUT',
    entry_date: '2025-03-05',
    exit_date: '2025-03-17',
    days_held: 8,
    shares: 110,
    entry_price: 162.00,
    exit_price: 189.40,
    realized_pnl: 3014.00,
    realized_pnl_pct: 16.91,
    r_multiple: 3.05,
    exit_reason: 'TAKE_PROFIT_HIT',
    exit_reason_label: 'Take-Profit Ceiling Hit (+3.05R)',
  },
  {
    trade_id: 'TRD-2025-035',
    ticker: 'ONON',
    company_name: 'On Holding AG',
    universe: 'MID',
    entry_date: '2025-02-21',
    exit_date: '2025-03-11',
    days_held: 12,
    shares: 480,
    entry_price: 36.20,
    exit_price: 40.15,
    realized_pnl: 1896.00,
    realized_pnl_pct: 10.91,
    r_multiple: 2.10,
    exit_reason: 'CHANDELIER_STOP_HIT',
    exit_reason_label: 'Trailing Chandelier Ratchet (+2.10R)',
  },
  {
    trade_id: 'TRD-2025-034',
    ticker: 'CVLT',
    company_name: 'Commvault Systems Inc.',
    universe: 'RUT',
    entry_date: '2025-02-10',
    exit_date: '2025-02-28',
    days_held: 14,
    shares: 155,
    entry_price: 119.00,
    exit_price: 123.40,
    realized_pnl: 682.00,
    realized_pnl_pct: 3.70,
    r_multiple: 0.74,
    exit_reason: 'TIME_BARRIER_EXPIRED',
    exit_reason_label: '14-Day Time Barrier Recycle (+0.74R)',
  },
];

const SANDBOX_REJECTED_TICKERS: Record<string, Omit<TickerSearchResult, 'account_tier'>> = {
  DUOL: {
    query_ticker: 'DUOL',
    company_name: 'Duolingo Inc.',
    universe: 'MID',
    as_of_date: '2025-05-12',
    status: 'REJECTED',
    rejection_stage: 'STAGE_2_EARNINGS_BLACKOUT',
    headline_verdict: 'Blocked at Stage 2 — Quarterly Earnings in 3 Trading Days',
    plain_English_explanation:
      'DUOL passed institutional liquidity ($184M daily dollar volume) and exhibits top-decile momentum, but reports Q1 earnings in 3 trading days. SIRIX enforces a strict 5-day pre-earnings blackout shield to prevent binary overnight gap risk.',
    conviction_score: 89.4,
    gate_checks: [
      {
        stage: 'Stage 1 • Institutional Liquidity',
        passed: true,
        metric_label: '20D Avg Dollar Volume',
        metric_value: '$184.2M / day',
        threshold_required: '≥ $20.0M / day',
      },
      {
        stage: 'Stage 2 • Earnings Blackout Shield',
        passed: false,
        metric_label: 'Days Until Next Earnings',
        metric_value: '3 Trading Days',
        threshold_required: '> 5 Trading Days',
      },
      {
        stage: 'Stage 3 • Choppiness Index (CI₁₄)',
        passed: true,
        metric_label: '14-Day Choppiness Index',
        metric_value: '41.8 (Trending)',
        threshold_required: '< 50.0',
      },
      {
        stage: 'Stage 4 • Risk-Adjusted Momentum Rank',
        passed: true,
        metric_label: 'Universe Percentile',
        metric_value: '94.6th Percentile',
        threshold_required: '≥ 90.0th Percentile',
      },
    ],
  },
  MSTR: {
    query_ticker: 'MSTR',
    company_name: 'MicroStrategy Inc.',
    universe: 'RUT',
    as_of_date: '2025-05-12',
    status: 'REJECTED',
    rejection_stage: 'STAGE_3_CHOPPINESS_FILTER',
    headline_verdict: 'Blocked at Stage 3 — Excessive Whipsaw Volatility (CI₁₄ = 58.9)',
    plain_English_explanation:
      'While MSTR exhibits high raw price velocity, its 14-day Choppiness Index (58.9) exceeds the 50.0 smooth-trend threshold due to wide overlapping daily bars. Entering choppy regimes increases premature Chandelier Stop whipsaws.',
    conviction_score: 61.2,
    gate_checks: [
      {
        stage: 'Stage 1 • Institutional Liquidity',
        passed: true,
        metric_label: '20D Avg Dollar Volume',
        metric_value: '$1,420.0M / day',
        threshold_required: '≥ $20.0M / day',
      },
      {
        stage: 'Stage 2 • Earnings Blackout Shield',
        passed: true,
        metric_label: 'Days Until Next Earnings',
        metric_value: '54 Trading Days',
        threshold_required: '> 5 Trading Days',
      },
      {
        stage: 'Stage 3 • Choppiness Index (CI₁₄)',
        passed: false,
        metric_label: '14-Day Choppiness Index',
        metric_value: '58.9 (Whipsaw Regime)',
        threshold_required: '< 50.0',
      },
      {
        stage: 'Stage 4 • Risk-Adjusted Momentum Rank',
        passed: true,
        metric_label: 'Universe Percentile',
        metric_value: '91.2th Percentile',
        threshold_required: '≥ 90.0th Percentile',
      },
    ],
  },
  CAVA: {
    query_ticker: 'CAVA',
    company_name: 'CAVA Group Inc.',
    universe: 'MID',
    as_of_date: '2025-05-12',
    status: 'REJECTED',
    rejection_stage: 'PORTFOLIO_HEAT_CAP',
    headline_verdict: 'Blocked at Allocation — Portfolio Heat Cap Reached (5 Positions Active)',
    plain_English_explanation:
      'CAVA passed all 4 quantitative screening stages (Conviction 87.6), but the portfolio already holds 5 higher-ranked positions consuming 4.15% of the 5.00% Max Portfolio Heat envelope. CAVA is queued as #1 replacement candidate when ANF reaches its Day-14 Time Barrier.',
    conviction_score: 87.6,
    gate_checks: [
      {
        stage: 'Stage 1 • Institutional Liquidity',
        passed: true,
        metric_label: '20D Avg Dollar Volume',
        metric_value: '$215.8M / day',
        threshold_required: '≥ $20.0M / day',
      },
      {
        stage: 'Stage 2 • Earnings Blackout Shield',
        passed: true,
        metric_label: 'Days Until Next Earnings',
        metric_value: '16 Trading Days',
        threshold_required: '> 5 Trading Days',
      },
      {
        stage: 'Stage 3 • Choppiness Index (CI₁₄)',
        passed: true,
        metric_label: '14-Day Choppiness Index',
        metric_value: '43.1 (Smooth Trend)',
        threshold_required: '< 50.0',
      },
      {
        stage: 'Stage 4 • Risk-Adjusted Momentum Rank',
        passed: true,
        metric_label: 'Universe Percentile',
        metric_value: '92.0th Percentile (Rank #6)',
        threshold_required: 'Top 5 Open Slots',
      },
    ],
  },
};

/* ==========================================================================
   Local Snapshot Cache Helpers (Offline Resilience)
   ========================================================================== */

function saveSnapshotCache<T>(key: string, data: T): void {
  try {
    localStorage.setItem(`${CACHE_PREFIX}${key}`, JSON.stringify({ timestamp: Date.now(), data }));
  } catch {
    // Ignore quota errors
  }
}

function loadSnapshotCache<T>(key: string): T | null {
  try {
    const raw = localStorage.getItem(`${CACHE_PREFIX}${key}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { timestamp: number; data: T };
    return parsed.data;
  } catch {
    return null;
  }
}

function clearAllSnapshotCaches(): void {
  try {
    const keysToRemove: string[] = [];
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.startsWith('sirix_eod_cache_')) {
        keysToRemove.push(key);
      }
    }
    keysToRemove.forEach((k) => localStorage.removeItem(k));
  } catch {
    // Ignore storage access errors
  }
}

/* ==========================================================================
   SIRIX Typed API Client Class
   ========================================================================== */

type EpochChangeListener = (event: EpochChangeEvent) => void;

export class SirixApiError extends Error {
  public readonly statusCode: number | null;
  public readonly endpoint: string;
  public readonly targetOrigin: string;
  public readonly isNetworkError: boolean;

  constructor(
    message: string,
    opts: {
      statusCode?: number | null;
      endpoint: string;
      targetOrigin?: string;
      isNetworkError?: boolean;
    }
  ) {
    super(message);
    this.name = 'SirixApiError';
    this.statusCode = opts.statusCode ?? null;
    this.endpoint = opts.endpoint;
    this.targetOrigin = opts.targetOrigin ?? RUNTIME_CONFIG.resolvedOriginDisplay;
    this.isNetworkError = Boolean(opts.isNetworkError);
  }
}

export class SirixApiClient {
  private accessToken: string | null = null;
  private userId = 'usr_sirix_primary';
  private accountTier: AccountTier = 'PRO';
  private simulateDefensiveCash = false;
  private epochListeners = new Set<EpochChangeListener>();

  private isExplicitSandboxSession(): boolean {
    return (
      RUNTIME_CONFIG.isSandboxAllowed &&
      Boolean(this.accessToken && this.accessToken.startsWith('sirix_sandbox_'))
    );
  }

  public subscribeEpochChange(listener: EpochChangeListener): () => void {
    this.epochListeners.add(listener);
    return () => {
      this.epochListeners.delete(listener);
    };
  }

  public clearLocalCache(): void {
    clearAllSnapshotCaches();
  }

  public getStoredEpochMetadata(): {
    epochId: number | null;
    epochAlias: string | null;
    stateRevisionId: string | null;
  } {
    try {
      const rawId = localStorage.getItem(EPOCH_ID_STORAGE_KEY);
      const rawAlias = localStorage.getItem(EPOCH_ALIAS_STORAGE_KEY);
      const rawRev = localStorage.getItem(STATE_REV_STORAGE_KEY);
      return {
        epochId: rawId ? Number(rawId) : null,
        epochAlias: rawAlias,
        stateRevisionId: rawRev,
      };
    } catch {
      return { epochId: null, epochAlias: null, stateRevisionId: null };
    }
  }

  private evaluateEpochGuard(
    serverEpochId: number | null,
    serverStateRev: string | null,
    serverEpochAlias?: string | null
  ): void {
    if (!serverEpochId && !serverStateRev) return;

    const stored = this.getStoredEpochMetadata();
    const resolvedEpochId = serverEpochId ?? stored.epochId ?? 1;
    const resolvedStateRev = serverStateRev ?? stored.stateRevisionId ?? `epoch_${resolvedEpochId}`;
    const resolvedAlias = serverEpochAlias || stored.epochAlias || `Epoch #${resolvedEpochId}`;

    const epochChanged =
      stored.epochId !== null && serverEpochId !== null && serverEpochId !== stored.epochId;
    const revisionChanged =
      stored.stateRevisionId !== null &&
      serverStateRev !== null &&
      serverStateRev !== stored.stateRevisionId;

    try {
      localStorage.setItem(EPOCH_ID_STORAGE_KEY, String(resolvedEpochId));
      if (serverEpochAlias) {
        localStorage.setItem(EPOCH_ALIAS_STORAGE_KEY, serverEpochAlias);
      }
      localStorage.setItem(STATE_REV_STORAGE_KEY, resolvedStateRev);
    } catch {
      // Ignore storage write errors
    }

    if (epochChanged || revisionChanged) {
      clearAllSnapshotCaches();
      const changeEvent: EpochChangeEvent = {
        previousEpochId: stored.epochId,
        newEpochId: resolvedEpochId,
        newEpochAlias: resolvedAlias,
        previousStateRev: stored.stateRevisionId,
        newStateRev: resolvedStateRev,
      };
      this.epochListeners.forEach((cb) => cb(changeEvent));
    }
  }

  public setSession(token: string | null, tier: AccountTier): void {
    if (token && token.startsWith('sirix_sandbox_') && !RUNTIME_CONFIG.isSandboxAllowed) {
      throw new Error(
        'Sandbox mode is disabled in live production builds. Authenticate against the live Cloud Run FastAPI backend.'
      );
    }
    this.accessToken = token;
    this.accountTier = tier;
  }

  public setTier(tier: AccountTier): void {
    this.accountTier = tier;
  }

  public getTier(): AccountTier {
    return this.accountTier;
  }

  public setSimulateDefensiveCash(active: boolean): void {
    this.simulateDefensiveCash = active;
  }

  public getSimulateDefensiveCash(): boolean {
    return this.simulateDefensiveCash;
  }

  public isOfflineOrSandbox(): boolean {
    return this.isExplicitSandboxSession();
  }

  public getApiOriginDisplay(): string {
    return RUNTIME_CONFIG.resolvedOriginDisplay;
  }

  private normalizeAuthPayload(raw: Record<string, unknown>, fallbackTier: AccountTier): AuthTokenResponse {
    const nestedUser = (raw.user as Record<string, unknown> | undefined) || {};
    const tier = ((nestedUser.account_tier || raw.account_tier || fallbackTier) as AccountTier) || 'PRO';
    const uid = String(nestedUser.user_id || raw.user_id || 'usr_sirix_primary');
    const expires = Number(raw.expires_in_seconds ?? raw.expires_in ?? 900);
    const token = String(raw.access_token || '');

    this.accessToken = token;
    this.userId = uid;
    this.accountTier = tier;

    return {
      access_token: token,
      token_type: String(raw.token_type || 'bearer'),
      expires_in_seconds: expires,
      user_id: uid,
      account_tier: tier,
    };
  }

  private normalizePreferencesPayload(raw: Record<string, unknown>): UserPreferencesResponse {
    const uiObj = (raw.ui as Record<string, unknown> | undefined) || {};
    const guardrailsObj = (raw.guardrails as Record<string, unknown> | undefined) || {};

    const language = ((raw.language || uiObj.language || 'en') as SupportedLanguage) || 'en';
    const theme = ((raw.theme || uiObj.theme || 'obsidian-dark') as SupportedTheme) || 'obsidian-dark';
    const tier = ((raw.account_tier || this.accountTier) as AccountTier) || this.accountTier;

    return {
      user_id: String(raw.user_id || this.userId || 'usr_sirix_primary'),
      account_tier: tier,
      language,
      theme,
      notifications_enabled: Boolean(raw.notifications_enabled ?? true),
      guardrails_editable: tier === 'EXPERT',
      guardrails: {
        max_portfolio_heat_pct: Number(guardrailsObj.max_portfolio_heat_pct ?? 6.0),
        risk_per_trade_pct: Number(guardrailsObj.risk_per_trade_pct ?? 1.0),
        time_barrier_days: Number(guardrailsObj.time_barrier_days ?? 14),
        earnings_blackout_days: Number(guardrailsObj.earnings_blackout_days ?? 5),
        active_universes: (Array.isArray(guardrailsObj.active_universes)
          ? guardrailsObj.active_universes
          : ['RUT', 'MID']) as UniverseCode[],
        zero_override_enforced: true,
        kill_switch_active: Boolean(guardrailsObj.kill_switch_active ?? false),
      },
    };
  }

  private async requestWithAuth<T>(
    path: string,
    options: RequestInit = {},
    forceBust = false
  ): Promise<T> {
    if (this.isExplicitSandboxSession()) {
      throw new Error('EXPLICIT_SANDBOX_SESSION');
    }

    const headers = new Headers(options.headers || {});
    headers.set('Content-Type', 'application/json');
    if (forceBust) {
      headers.set('Cache-Control', 'no-cache, no-store, max-age=0');
    }
    if (this.accessToken) {
      headers.set('Authorization', `Bearer ${this.accessToken}`);
    }

    const targetUrl = buildApiUrl(path, forceBust);
    let response: Response;
    try {
      response = await fetch(targetUrl, {
        ...options,
        headers,
        cache: 'no-store',
        credentials: 'include',
      });
    } catch (networkErr) {
      const detail = networkErr instanceof Error ? networkErr.message : 'Network unreachable';
      throw new SirixApiError(
        `Unable to reach live SIRIX API (${path}) at ${RUNTIME_CONFIG.resolvedOriginDisplay}: ${detail}`,
        { statusCode: null, endpoint: path, isNetworkError: true }
      );
    }

    // Silent token refresh on 401 via HttpOnly refresh cookie
    if (
      response.status === 401 &&
      path !== '/api/v1/auth/login' &&
      path !== '/api/v1/auth/refresh'
    ) {
      try {
        const refreshRes = await fetch(buildApiUrl('/api/v1/auth/refresh'), {
          method: 'POST',
          cache: 'no-store',
          credentials: 'include',
        });
        if (refreshRes.ok) {
          const rawRefresh = (await refreshRes.json()) as Record<string, unknown>;
          this.normalizeAuthPayload(rawRefresh, this.accountTier);
          headers.set('Authorization', `Bearer ${this.accessToken}`);
          response = await fetch(targetUrl, {
            ...options,
            headers,
            cache: 'no-store',
            credentials: 'include',
          });
        }
      } catch {
        // Proceed to raise the 401 SirixApiError below
      }
    }

    const contentType = (response.headers.get('content-type') || '').toLowerCase();

    if (!response.ok) {
      let serverDetail = '';
      if (contentType.includes('application/json')) {
        try {
          const errJson = (await response.json()) as Record<string, unknown>;
          serverDetail = String(errJson.detail || errJson.message || '');
        } catch {
          serverDetail = '';
        }
      }
      throw new SirixApiError(
        serverDetail ||
          `Live SIRIX API returned HTTP ${response.status} for ${path} (${RUNTIME_CONFIG.resolvedOriginDisplay}).`,
        { statusCode: response.status, endpoint: path }
      );
    }

    if (!contentType.includes('application/json')) {
      throw new SirixApiError(
        `Expected JSON from live SIRIX API (${path}) at ${RUNTIME_CONFIG.resolvedOriginDisplay}, ` +
          `but received "${contentType || 'unknown'}". Verify VITE_API_URL points to the live Cloud Run FastAPI service.`,
        { statusCode: response.status, endpoint: path }
      );
    }

    const headerEpochRaw = response.headers.get('X-SIRIX-Epoch-ID');
    const headerStateRev = response.headers.get('X-SIRIX-State-Rev');
    const parsedHeaderEpoch = headerEpochRaw ? Number(headerEpochRaw) : null;

    const payload = (await response.json()) as T;

    // Layer 4 Epoch-Change Guard: check headers + root JSON payload metadata
    const payloadObj =
      payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : null;
    const payloadEpoch =
      payloadObj && (payloadObj.epoch_id != null || payloadObj.active_epoch_id != null)
        ? Number(payloadObj.epoch_id ?? payloadObj.active_epoch_id)
        : null;
    const payloadRev =
      payloadObj && typeof payloadObj.state_revision_id === 'string'
        ? payloadObj.state_revision_id
        : null;
    const payloadAlias =
      payloadObj &&
      (typeof payloadObj.epoch_alias === 'string' ||
        typeof payloadObj.active_epoch_alias === 'string')
        ? String(payloadObj.epoch_alias ?? payloadObj.active_epoch_alias)
        : null;

    this.evaluateEpochGuard(
      Number.isFinite(parsedHeaderEpoch) ? parsedHeaderEpoch : payloadEpoch,
      headerStateRev || payloadRev,
      payloadAlias
    );

    return payload;
  }

  private decodeJwtClaims(token: string): Record<string, unknown> | null {
    try {
      const parts = token.split('.');
      if (parts.length < 2) return null;
      const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
      const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
      return JSON.parse(atob(padded)) as Record<string, unknown>;
    } catch {
      return null;
    }
  }

  public async restoreSession(): Promise<AuthTokenResponse | null> {
    try {
      const refreshRes = await fetch(buildApiUrl('/api/v1/auth/refresh'), {
        method: 'POST',
        cache: 'no-store',
        credentials: 'include',
      });
      if (!refreshRes.ok) {
        return null;
      }
      const contentType = (refreshRes.headers.get('content-type') || '').toLowerCase();
      if (!contentType.includes('application/json')) {
        return null;
      }
      const raw = (await refreshRes.json()) as Record<string, unknown>;
      const token = String(raw.access_token || '');
      if (!token) {
        return null;
      }
      const claims = this.decodeJwtClaims(token);
      const tierFromClaims = String(claims?.tier || 'PRO').toUpperCase() as AccountTier;
      const resolvedTier: AccountTier =
        tierFromClaims === 'FREE' || tierFromClaims === 'PRO' || tierFromClaims === 'EXPERT'
          ? tierFromClaims
          : 'PRO';
      return this.normalizeAuthPayload(
        {
          ...raw,
          user_id: claims?.sub || raw.user_id || 'usr_sirix_primary',
          account_tier: resolvedTier,
        },
        resolvedTier
      );
    } catch {
      return null;
    }
  }

  public async logout(): Promise<void> {
    try {
      await fetch(buildApiUrl('/api/v1/auth/logout'), {
        method: 'POST',
        cache: 'no-store',
        credentials: 'include',
      });
    } catch {
      // Ignore network errors during logout
    } finally {
      this.accessToken = null;
      this.clearLocalCache();
    }
  }

  /* ------------------------------------------------------------------------
     1. Authentication (/api/v1/auth/login) — NEVER falls back to mock tokens
     ------------------------------------------------------------------------ */
  public async login(
    email: string,
    password: string,
    preferredTier: AccountTier = 'PRO'
  ): Promise<AuthTokenResponse> {
    try {
      const raw = await this.requestWithAuth<Record<string, unknown>>('/api/v1/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      });
      this.clearLocalCache();
      return this.normalizeAuthPayload(raw, preferredTier);
    } catch (err) {
      if (err instanceof SirixApiError) {
        if (err.statusCode === 401 || err.statusCode === 403 || err.statusCode === 422) {
          throw new Error(
            'Invalid email or password. Use trader@sirix.quant, pro@sirix.quant, or free@sirix.quant.'
          );
        }
        throw new Error(
          `Cannot authenticate against live SIRIX backend (${err.targetOrigin}): ${err.message}`
        );
      }
      throw new Error(
        `Authentication request failed against ${RUNTIME_CONFIG.resolvedOriginDisplay}. Verify the Cloud Run backend is reachable.`
      );
    }
  }

  /* ------------------------------------------------------------------------
     2. Portfolio Overview (GET /api/v1/portfolio/overview?lens=...)
     ------------------------------------------------------------------------ */
  public async getPortfolioOverview(
    killSwitchActive = false,
    forceBust = false,
    lens: StyleLensId = 'balanced'
  ): Promise<PortfolioOverviewResponse> {
    const fallbackPolicy = DEFAULT_LENS_POLICIES[lens];

    if (this.isExplicitSandboxSession()) {
      const tier = this.accountTier;
      if (this.simulateDefensiveCash || killSwitchActive) {
        return {
          as_of_timestamp: '2026-11-17T21:00:00Z',
          account_tier: tier,
          system_state: killSwitchActive ? 'HALTED_KILL_SWITCH' : 'DEFENSIVE_CASH',
          epoch_id: 2,
          epoch_alias: 'ATR 2.5x Calibration',
          state_revision_id: 'epoch_2_20250512T213000Z',
          active_lens: fallbackPolicy,
          lens_status: 'ACTIVE',
          max_positions_cap: fallbackPolicy.max_positions_cap,
          available_lenses: ALL_DEFAULT_LENSES,
          audit_closed_trades_count: SANDBOX_CLOSED_TRADES.length,
          total_equity: 100000.0,
          cash_balance: 100000.0,
          invested_capital: 0,
          daily_change_usd: 0,
          daily_change_pct: 0,
          inception_return_usd: 0,
          inception_return_pct: 0,
          portfolio_heat_pct: 0.0,
          max_portfolio_heat_pct: fallbackPolicy.max_heat_cap_pct,
          active_positions_count: 0,
          visible_positions_count: 0,
          is_truncated_for_tier: false,
          defensive_mode_context: {
            is_active: true,
            reason_code: killSwitchActive ? 'KILL_SWITCH_ACTIVE' : 'UNIVERSE_CHOPPINESS_HIGH',
            title: killSwitchActive
              ? 'Emergency Kill-Switch Engaged — 100% Capital in Cash'
              : 'Autonomous Capital Preservation Active — High Market Choppiness',
            explanation: killSwitchActive
              ? 'All autonomous entries are halted and 100% of portfolio equity is held in cash per your Emergency Kill-Switch directive.'
              : 'SIRIX evaluated all 2,400 constituents across Russell 2000 (RUT) and S&P MidCap 400 (MID) at EOD. Median universe Choppiness Index (CI₁₄ = 56.4) exceeded the 50.0 regime threshold, so the engine preserved 100% of capital in cash rather than forcing low-probability trades.',
            candidates_evaluated: 2400,
            capital_preserved_pct: 100.0,
          },
          holdings: [],
        };
      }

      const isFree = tier === 'FREE';
      const lensHoldingsBase =
        lens === 'sniper'
          ? SANDBOX_HOLDINGS_FULL.slice(0, 2)
          : lens === 'trend_rider'
          ? SANDBOX_HOLDINGS_FULL.slice(0, 4)
          : SANDBOX_HOLDINGS_FULL;
      const adaptedHoldings = lensHoldingsBase.map((h) => {
        const maxDays = fallbackPolicy.max_holding_days;
        const ratio = h.days_held / maxDays;
        const urgency: TimeBarrierUrgency =
          ratio <= 0.5 ? 'FRESH' : ratio <= 0.8 ? 'MATURING' : 'CRITICAL';
        return {
          ...h,
          max_hold_days: maxDays,
          time_barrier_urgency: urgency,
          conviction_score: isFree ? null : h.conviction_score,
          stop_distance_atr: isFree ? null : h.stop_distance_atr,
        };
      });
      const visibleHoldings = isFree ? adaptedHoldings.slice(0, 2) : adaptedHoldings;

      return {
        as_of_timestamp: '2025-05-12T21:30:00Z',
        account_tier: tier,
        system_state: 'NORMAL',
        epoch_id: 2,
        epoch_alias: 'ATR 2.5x Calibration',
        state_revision_id: 'epoch_2_20250512T213000Z',
        active_lens: fallbackPolicy,
        lens_status: 'ACTIVE',
        max_positions_cap: fallbackPolicy.max_positions_cap,
        available_lenses: ALL_DEFAULT_LENSES,
        audit_closed_trades_count: SANDBOX_CLOSED_TRADES.length,
        total_equity: lens === 'sniper' ? 105820.4 : lens === 'trend_rider' ? 111240.8 : 108450.25,
        cash_balance: lens === 'sniper' ? 64072.1 : lens === 'trend_rider' ? 31850.5 : 10764.0,
        invested_capital: lens === 'sniper' ? 41748.3 : lens === 'trend_rider' ? 79390.3 : 97686.25,
        daily_change_usd: lens === 'sniper' ? 812.4 : lens === 'trend_rider' ? 1745.2 : 1412.8,
        daily_change_pct: lens === 'sniper' ? 0.77 : lens === 'trend_rider' ? 1.59 : 1.32,
        inception_return_usd: lens === 'sniper' ? 5820.4 : lens === 'trend_rider' ? 11240.8 : 8450.25,
        inception_return_pct: lens === 'sniper' ? 5.82 : lens === 'trend_rider' ? 11.24 : 8.45,
        portfolio_heat_pct: lens === 'sniper' ? 2.4 : lens === 'trend_rider' ? 3.85 : 4.15,
        max_portfolio_heat_pct: fallbackPolicy.max_heat_cap_pct,
        active_positions_count: adaptedHoldings.length,
        visible_positions_count: visibleHoldings.length,
        is_truncated_for_tier: isFree && adaptedHoldings.length > visibleHoldings.length,
        defensive_mode_context: null,
        holdings: visibleHoldings,
      };
    }

    const cacheKey = `overview_${lens}_${this.accountTier}_${killSwitchActive}`;
    const raw = await this.requestWithAuth<Record<string, unknown>>(
      `/api/v1/portfolio/overview?lens=${encodeURIComponent(lens)}`,
      {},
      forceBust
    );

    // Normalize canonical F01 + F04 backend payload
    if (raw.summary && typeof raw.summary === 'object') {
      const summary = raw.summary as Record<string, unknown>;
      const auditBadge = (raw.audit_badge as Record<string, unknown> | undefined) || {};
      const activeLens = (raw.active_lens as LensPolicyBadgeDTO | undefined) || fallbackPolicy;
      const availableLenses =
        Array.isArray(raw.available_lenses) && raw.available_lenses.length > 0
          ? (raw.available_lenses as LensPolicyBadgeDTO[])
          : ALL_DEFAULT_LENSES;
      const lensStatus = (raw.lens_status as LensStatus | undefined) || 'ACTIVE';
      const totalEquity = Number(summary.total_equity ?? 100000);
      const rawHoldings = Array.isArray(raw.holdings)
        ? (raw.holdings as Record<string, unknown>[])
        : [];

      const mappedHoldings: HoldingSummaryCard[] = rawHoldings.map((h) => {
        const posVal = Number(h.position_value ?? h.market_value ?? 0);
        const pnlPct = Number(h.unrealized_pnl_pct ?? 0);
        const daysHeld = Number(h.days_held ?? 0);
        const maxDays = Number(h.max_days ?? h.max_hold_days ?? activeLens.max_holding_days);
        const weightPct = totalEquity > 0 ? Number(((posVal / totalEquity) * 100).toFixed(2)) : 0;
        const urgency = (h.timeline_phase || h.time_barrier_urgency || 'FRESH') as TimeBarrierUrgency;

        return {
          ticker: String(h.ticker || ''),
          company_name: String(h.company_name || `${h.ticker} Corp.`),
          universe: (h.universe as UniverseCode) || 'RUT',
          shares: Number(
            h.shares ?? (Number(h.current_price) > 0 ? Math.round(posVal / Number(h.current_price)) : 0)
          ),
          entry_price: Number(h.entry_price ?? Number(h.current_price ?? 0)),
          current_price: Number(h.current_price ?? 0),
          position_value: posVal,
          unrealized_pnl: Number(
            h.unrealized_pnl_amount ?? h.unrealized_pnl ?? (posVal * pnlPct) / (100 + pnlPct || 100)
          ),
          unrealized_pnl_pct: pnlPct,
          weight_pct: weightPct,
          days_held: daysHeld,
          max_hold_days: maxDays,
          time_barrier_urgency: urgency,
          conviction_score:
            this.accountTier === 'FREE'
              ? null
              : h.conviction_score != null
              ? Number(h.conviction_score)
              : 88.0,
          stop_distance_atr:
            this.accountTier === 'FREE'
              ? null
              : h.stop_distance_atr != null
              ? Number(h.stop_distance_atr)
              : 2.0,
        };
      });

      const truncatedCount = Number(raw.truncated_count ?? 0);
      const isDefensive = Boolean(raw.defensive_cash_mode) || mappedHoldings.length === 0;

      const normalized: PortfolioOverviewResponse = {
        as_of_timestamp: String(raw.as_of_eod || raw.as_of_timestamp || new Date().toISOString()),
        account_tier: this.accountTier,
        system_state: killSwitchActive
          ? 'HALTED_KILL_SWITCH'
          : isDefensive
          ? 'DEFENSIVE_CASH'
          : 'NORMAL',
        epoch_id: Number(raw.epoch_id ?? 1),
        epoch_alias: String(raw.epoch_alias || 'Genesis Epoch'),
        state_revision_id: String(raw.state_revision_id || 'epoch_1_genesis'),
        active_lens: activeLens,
        lens_status: lensStatus,
        max_positions_cap: Number(raw.max_positions_cap ?? activeLens.max_positions_cap),
        available_lenses: availableLenses,
        audit_closed_trades_count: Number(auditBadge.closed_trades_count ?? 0),
        total_equity: totalEquity,
        cash_balance: Number(summary.cash_balance ?? 100000),
        invested_capital: Number(summary.invested_value ?? 0),
        daily_change_usd: Number(summary.daily_change_amount ?? 0),
        daily_change_pct: Number(summary.daily_change_pct ?? 0),
        inception_return_usd: Number(summary.inception_change_amount ?? 0),
        inception_return_pct: Number(summary.inception_change_pct ?? 0),
        portfolio_heat_pct: Number(summary.portfolio_heat_pct ?? 0),
        max_portfolio_heat_pct: Number(
          summary.max_portfolio_heat_pct ?? activeLens.max_heat_cap_pct
        ),
        active_positions_count: mappedHoldings.length + truncatedCount,
        visible_positions_count: mappedHoldings.length,
        is_truncated_for_tier: truncatedCount > 0,
        defensive_mode_context: isDefensive
          ? {
              is_active: true,
              reason_code: killSwitchActive ? 'KILL_SWITCH_ACTIVE' : 'UNIVERSE_CHOPPINESS_HIGH',
              title: killSwitchActive
                ? 'Emergency Kill-Switch Engaged — 100% Capital in Cash'
                : `0 Active Positions — ${activeLens.display_name} Gate awaiting ${activeLens.entry_gate_label}`,
              explanation: killSwitchActive
                ? 'All autonomous entries are halted and 100% of portfolio equity is held in cash per your Emergency Kill-Switch directive.'
                : `${activeLens.display_name} holds 100% of capital in cash awaiting qualified EOD setups matching ${activeLens.entry_gate_label} across Russell 2000 (RUT) and S&P MidCap 400 (MID).`,
              candidates_evaluated: 2400,
              capital_preserved_pct: 100.0,
            }
          : null,
        holdings: mappedHoldings,
      };

      saveSnapshotCache(cacheKey, normalized);
      return normalized;
    }

    const typedLive = raw as unknown as PortfolioOverviewResponse;
    saveSnapshotCache(cacheKey, typedLive);
    return typedLive;
  }

  /* ------------------------------------------------------------------------
     2A. E.1 Portfolio Epochs & Continuous TWR Equity History
     ------------------------------------------------------------------------ */
  public async getPortfolioEpochs(forceBust = false): Promise<PortfolioEpochsResponse> {
    if (this.isExplicitSandboxSession()) {
      return {
        active_epoch_id: 2,
        active_epoch_alias: 'ATR 2.5x Calibration',
        state_revision_id: 'epoch_2_20250512T213000Z',
        epochs: SANDBOX_EPOCHS,
      };
    }

    return this.requestWithAuth<PortfolioEpochsResponse>(
      '/api/v1/portfolio/epochs',
      {},
      forceBust
    );
  }

  public async getEquityHistory(
    forceBust = false,
    lens: StyleLensId = 'balanced'
  ): Promise<EquityHistoryResponse> {
    if (this.isExplicitSandboxSession()) {
      return {
        active_epoch_id: 2,
        active_epoch_alias: 'ATR 2.5x Calibration',
        state_revision_id: 'epoch_2_20250512T213000Z',
        lens_id: lens,
        points: SANDBOX_EQUITY_HISTORY,
      };
    }

    return this.requestWithAuth<EquityHistoryResponse>(
      `/api/v1/portfolio/equity-history?lens=${encodeURIComponent(lens)}`,
      {},
      forceBust
    );
  }

  /* ------------------------------------------------------------------------
     2B. F04 Multi-Lens Style Parliament Comparative Arena
     ------------------------------------------------------------------------ */
  public async getParliamentComparison(
    forceBust = false
  ): Promise<ParliamentComparisonResponse> {
    if (this.isExplicitSandboxSession()) {
      const nowIso = '2025-05-12T21:30:00Z';
      return {
        as_of_utc: nowIso,
        epoch_id: 2,
        epoch_alias: 'ATR 2.5x Calibration',
        state_revision_id: 'epoch_2_20250512T213000Z',
        is_legacy_fallback: false,
        lenses: [
          {
            lens_id: 'sniper',
            display_name: DEFAULT_LENS_POLICIES.sniper.display_name,
            status: 'ACTIVE',
            as_of_utc: nowIso,
            is_stale_epoch: false,
            policy: DEFAULT_LENS_POLICIES.sniper,
            total_equity_usd: 105820.4,
            cash_balance_usd: 64072.1,
            invested_capital_usd: 41748.3,
            cumulative_return_pct: 5.82,
            daily_change_pct: 0.77,
            portfolio_heat_pct: 2.4,
            max_heat_cap_pct: 5.0,
            open_positions_count: 2,
            max_positions_cap: 4,
            closed_trades_count: 6,
            win_rate_pct: 83.3,
            avg_winner_r: 2.45,
            expectancy_r: 1.62,
            max_drawdown_pct: -1.45,
          },
          {
            lens_id: 'balanced',
            display_name: DEFAULT_LENS_POLICIES.balanced.display_name,
            status: 'ACTIVE',
            as_of_utc: nowIso,
            is_stale_epoch: false,
            policy: DEFAULT_LENS_POLICIES.balanced,
            total_equity_usd: 108450.25,
            cash_balance_usd: 10764.0,
            invested_capital_usd: 97686.25,
            cumulative_return_pct: 8.45,
            daily_change_pct: 1.32,
            portfolio_heat_pct: 4.15,
            max_heat_cap_pct: 6.0,
            open_positions_count: 5,
            max_positions_cap: 10,
            closed_trades_count: 8,
            win_rate_pct: 75.0,
            avg_winner_r: 2.8,
            expectancy_r: 1.48,
            max_drawdown_pct: -2.1,
          },
          {
            lens_id: 'trend_rider',
            display_name: DEFAULT_LENS_POLICIES.trend_rider.display_name,
            status: 'ACTIVE',
            as_of_utc: nowIso,
            is_stale_epoch: false,
            policy: DEFAULT_LENS_POLICIES.trend_rider,
            total_equity_usd: 111240.8,
            cash_balance_usd: 31850.5,
            invested_capital_usd: 79390.3,
            cumulative_return_pct: 11.24,
            daily_change_pct: 1.59,
            portfolio_heat_pct: 3.85,
            max_heat_cap_pct: 6.0,
            open_positions_count: 4,
            max_positions_cap: 8,
            closed_trades_count: 4,
            win_rate_pct: 62.5,
            avg_winner_r: 4.35,
            expectancy_r: 1.94,
            max_drawdown_pct: -3.2,
          },
        ],
        aligned_equity_series: [
          {
            date: '2025-05-01',
            sniper_nav: 100000,
            balanced_nav: 100000,
            trend_rider_nav: 100000,
            sniper_return_pct: 0,
            balanced_return_pct: 0,
            trend_rider_return_pct: 0,
            benchmark_iwm_norm: 100,
          },
          {
            date: '2025-05-05',
            sniper_nav: 102100,
            balanced_nav: 102850,
            trend_rider_nav: 103420,
            sniper_return_pct: 2.1,
            balanced_return_pct: 2.85,
            trend_rider_return_pct: 3.42,
            benchmark_iwm_norm: 101.2,
          },
          {
            date: '2025-05-08',
            sniper_nav: 104120,
            balanced_nav: 105420,
            trend_rider_nav: 107600,
            sniper_return_pct: 4.12,
            balanced_return_pct: 5.42,
            trend_rider_return_pct: 7.6,
            benchmark_iwm_norm: 102.5,
          },
          {
            date: '2025-05-12',
            sniper_nav: 105820.4,
            balanced_nav: 108450.25,
            trend_rider_nav: 111240.8,
            sniper_return_pct: 5.82,
            balanced_return_pct: 8.45,
            trend_rider_return_pct: 11.24,
            benchmark_iwm_norm: 103.1,
          },
        ],
      };
    }

    return this.requestWithAuth<ParliamentComparisonResponse>(
      '/api/v1/parliament/comparison',
      {},
      forceBust
    );
  }

  /* ------------------------------------------------------------------------
     3. Position Deep-Dive Inspector (GET /api/v1/positions/{ticker}?lens=...)
     ------------------------------------------------------------------------ */
  public async getPositionDeepDive(
    ticker: string,
    lens: StyleLensId = 'balanced'
  ): Promise<PositionDeepDiveResponse> {
    const cleanTicker = ticker.trim().toUpperCase();
    const fallbackPolicy = DEFAULT_LENS_POLICIES[lens];

    if (this.isExplicitSandboxSession()) {
      const base = SANDBOX_DEEP_DIVES[cleanTicker] || SANDBOX_DEEP_DIVES.CELH;
      const isFree = this.accountTier === 'FREE';
      const isUncapped = fallbackPolicy.profit_atr_mult === null;
      return {
        ...base,
        lens_id: lens,
        active_lens: fallbackPolicy,
        max_hold_days: fallbackPolicy.max_holding_days,
        days_remaining: Math.max(0, fallbackPolicy.max_holding_days - base.days_held),
        account_tier: this.accountTier,
        is_tier_restricted: isFree,
        r_multiple_current: isFree ? null : base.r_multiple_current,
        conviction_score: isFree ? null : base.conviction_score,
        momentum_rank_pct: isFree ? null : base.momentum_rank_pct,
        triple_barrier: isFree
          ? {
              take_profit_price: null,
              take_profit_pct: null,
              entry_price: base.triple_barrier.entry_price,
              current_price: base.triple_barrier.current_price,
              chandelier_stop_price: null,
              chandelier_stop_pct: null,
              atr_14: null,
              stop_distance_atr: null,
              chandelier_atr_mult: fallbackPolicy.chandelier_atr_mult,
              profit_atr_mult: fallbackPolicy.profit_atr_mult,
            }
          : {
              ...base.triple_barrier,
              take_profit_price: isUncapped ? null : base.triple_barrier.take_profit_price,
              take_profit_pct: isUncapped ? null : base.triple_barrier.take_profit_pct,
              chandelier_atr_mult: fallbackPolicy.chandelier_atr_mult,
              profit_atr_mult: fallbackPolicy.profit_atr_mult,
            },
      };
    }

    const cacheKey = `deep_dive_${lens}_${cleanTicker}_${this.accountTier}`;
    const raw = await this.requestWithAuth<Record<string, unknown>>(
      `/api/v1/positions/${encodeURIComponent(cleanTicker)}?lens=${encodeURIComponent(lens)}`
    );

    if (raw.barriers && typeof raw.barriers === 'object') {
      const barriers = raw.barriers as Record<string, unknown>;
      const qm = (raw.quant_metrics as Record<string, unknown> | undefined) || {};
      const ohlc = Array.isArray(raw.ohlc_7d) ? (raw.ohlc_7d as Record<string, unknown>[]) : [];
      const activeLens = (raw.active_lens as LensPolicyBadgeDTO | undefined) || fallbackPolicy;

      const entryPrice = Number(raw.entry_price ?? 0);
      const currentPrice = Number(raw.current_price ?? 0);
      const tpPrice = barriers.take_profit != null ? Number(barriers.take_profit) : null;
      const slPrice = barriers.chandelier_stop != null ? Number(barriers.chandelier_stop) : null;
      const initialStopPrice =
        barriers.initial_stop != null ? Number(barriers.initial_stop) : null;
      const daysHeld = Number(barriers.days_held ?? 0);
      const maxDays = Number(barriers.max_days ?? activeLens.max_holding_days);
      const ratio = maxDays > 0 ? daysHeld / maxDays : 0;
      const urgency: TimeBarrierUrgency =
        ratio <= 0.5 ? 'FRESH' : ratio <= 0.8 ? 'MATURING' : 'CRITICAL';
      const isFree = this.accountTier === 'FREE';
      const rawConv = qm.conviction_score != null ? Number(qm.conviction_score) : null;
      const convPct =
        rawConv != null ? (rawConv <= 1.0 ? Number((rawConv * 100).toFixed(1)) : rawConv) : null;
      const chandelierMult =
        barriers.chandelier_atr_mult != null
          ? Number(barriers.chandelier_atr_mult)
          : activeLens.chandelier_atr_mult;
      const profitMult =
        barriers.profit_atr_mult !== undefined
          ? (barriers.profit_atr_mult as number | null)
          : activeLens.profit_atr_mult;

      const mappedCandles: DailyCandleBar[] = ohlc.map((bar) => ({
        date: String(bar.date || ''),
        open: Number(bar.open ?? 0),
        high: Number(bar.high ?? 0),
        low: Number(bar.low ?? 0),
        close: Number(bar.close ?? 0),
        volume: Number(bar.volume ?? 1000000),
      }));

      const computedRMultiple =
        raw.r_multiple_current != null
          ? Number(raw.r_multiple_current)
          : initialStopPrice != null && entryPrice > initialStopPrice
          ? Number(((currentPrice - entryPrice) / (entryPrice - initialStopPrice)).toFixed(2))
          : 0.0;

      const isUncapped = tpPrice === null;
      const rationaleText = isUncapped
        ? `${activeLens.display_name} pure trend-riding position: upper Take-Profit barrier is UNCAPPED (∞). Exits are governed exclusively by the ${chandelierMult}× ATR trailing Chandelier Stop or the ${maxDays}-trading-day vertical time barrier.`
        : `${activeLens.display_name} autonomous Triple-Barrier position governed by a ${profitMult ?? 3.5}× ATR profit target ceiling, ${chandelierMult}× ATR EOD Chandelier trailing stop, and a ${maxDays}-trading-day vertical time barrier.`;

      const normalized: PositionDeepDiveResponse = {
        ticker: String(raw.ticker || cleanTicker),
        company_name: String(raw.company_name || `${cleanTicker} Corp.`),
        universe: (raw.universe as UniverseCode) || 'RUT',
        sector: String(raw.sector || `${raw.universe || 'RUT'} Quantitative Momentum Basket`),
        lens_id: (raw.lens_id as StyleLensId | undefined) || lens,
        active_lens: activeLens,
        account_tier: this.accountTier,
        is_tier_restricted: isFree,
        entry_date: String(raw.entry_date || ''),
        days_held: daysHeld,
        max_hold_days: maxDays,
        days_remaining: Math.max(0, maxDays - daysHeld),
        time_barrier_urgency: urgency,
        shares: Number(raw.shares ?? 0),
        position_value: Number(raw.position_value ?? 0),
        weight_pct: raw.weight_pct != null ? Number(raw.weight_pct) : null,
        unrealized_pnl: Number(raw.unrealized_pnl_amount ?? 0),
        unrealized_pnl_pct: Number(raw.unrealized_pnl_pct ?? 0),
        stop_distance_pct: raw.stop_distance_pct != null ? Number(raw.stop_distance_pct) : null,
        tp_distance_pct: raw.tp_distance_pct != null ? Number(raw.tp_distance_pct) : null,
        consensus_lenses: Array.isArray(raw.consensus_lenses)
          ? (raw.consensus_lenses as StyleLensId[])
          : [],
        r_multiple_current: isFree ? null : computedRMultiple,
        conviction_score: isFree ? null : convPct,
        momentum_rank_pct: isFree ? null : 95.0,
        next_earnings_date: qm.next_earnings_date ? String(qm.next_earnings_date) : null,
        days_until_earnings: 45,
        earnings_blackout_SAFE: !Boolean(qm.earnings_blackout_active),
        triple_barrier: {
          take_profit_price: isFree ? null : tpPrice,
          take_profit_pct:
            !isFree && tpPrice != null && currentPrice > 0
              ? Number((((tpPrice - currentPrice) / currentPrice) * 100).toFixed(2))
              : null,
          entry_price: entryPrice,
          current_price: currentPrice,
          initial_stop_price: isFree ? null : initialStopPrice,
          chandelier_stop_price: isFree ? null : slPrice,
          chandelier_stop_pct:
            !isFree && slPrice != null && currentPrice > 0
              ? Number((((slPrice - currentPrice) / currentPrice) * 100).toFixed(2))
              : null,
          atr_14: !isFree && qm.atr_14 != null ? Number(qm.atr_14) : null,
          stop_distance_atr:
            !isFree && barriers.stop_distance_atr != null
              ? Number(barriers.stop_distance_atr)
              : null,
          chandelier_atr_mult: chandelierMult,
          profit_atr_mult: profitMult,
        },
        recent_candles: mappedCandles,
        strategy_rationale: rationaleText,
      };

      saveSnapshotCache(cacheKey, normalized);
      return normalized;
    }

    const typedLive = raw as unknown as PositionDeepDiveResponse;
    saveSnapshotCache(cacheKey, typedLive);
    return typedLive;
  }

  /* ------------------------------------------------------------------------
     4. Algorithmic Universe Search (GET /api/v1/search/{ticker}?lens=...)
     ------------------------------------------------------------------------ */
  public async searchUniverseTicker(
    query: string,
    lens: StyleLensId = 'balanced'
  ): Promise<TickerSearchResult> {
    const clean = query.trim().toUpperCase() || 'DUOL';

    if (this.isExplicitSandboxSession()) {
      const tier = this.accountTier;
      const isFree = tier === 'FREE';
      const heldMatch = SANDBOX_HOLDINGS_FULL.find((h) => h.ticker === clean);
      if (heldMatch) {
        return {
          query_ticker: heldMatch.ticker,
          company_name: heldMatch.company_name,
          universe: heldMatch.universe,
          as_of_date: '2025-05-12',
          account_tier: tier,
          status: 'HELD',
          rejection_stage: null,
          headline_verdict: 'Active Holding — Passed All 4 Quantitative Screening Gates',
          plain_English_explanation: `${heldMatch.ticker} (${heldMatch.company_name}) is currently held in your active autonomous portfolio (Day ${heldMatch.days_held} of ${heldMatch.max_hold_days}) with ${heldMatch.unrealized_pnl_pct >= 0 ? '+' : ''}${heldMatch.unrealized_pnl_pct.toFixed(2)}% unrealized return.`,
          conviction_score: isFree ? null : heldMatch.conviction_score,
          gate_checks: isFree
            ? []
            : [
                {
                  stage: 'Stage 1 • Institutional Liquidity',
                  passed: true,
                  metric_label: '20D Avg Dollar Volume',
                  metric_value: '$142.5M / day',
                  threshold_required: '≥ $20.0M / day',
                },
                {
                  stage: 'Stage 2 • Earnings Blackout Shield',
                  passed: true,
                  metric_label: 'Days Until Next Earnings',
                  metric_value: '> 12 Trading Days',
                  threshold_required: '> 5 Trading Days',
                },
                {
                  stage: 'Stage 3 • Choppiness Index (CI₁₄)',
                  passed: true,
                  metric_label: '14-Day Choppiness Index',
                  metric_value: '39.4 (Trending)',
                  threshold_required: '< 50.0',
                },
                {
                  stage: 'Stage 4 • Risk-Adjusted Momentum Rank',
                  passed: true,
                  metric_label: 'Universe Percentile',
                  metric_value: 'Top 2% Breakout Rank',
                  threshold_required: '≥ 90.0th Percentile',
                },
              ],
        };
      }

      const predefined = SANDBOX_REJECTED_TICKERS[clean];
      if (predefined) {
        return {
          ...predefined,
          account_tier: tier,
          conviction_score: isFree ? null : predefined.conviction_score,
          gate_checks: isFree ? [] : predefined.gate_checks,
        };
      }

      const charCodeSum = clean.split('').reduce((acc, ch) => acc + ch.charCodeAt(0), 0);
      const isStage1 = charCodeSum % 2 === 0;
      const universe = charCodeSum % 3 === 0 ? 'MID' : 'RUT';
      return {
        query_ticker: clean,
        company_name: `${clean} Corp. (${universe} Constituent)`,
        universe,
        as_of_date: '2025-05-12',
        account_tier: tier,
        status: 'REJECTED',
        rejection_stage: isStage1 ? 'STAGE_1_LIQUIDITY' : 'STAGE_4_MOMENTUM_RANK',
        headline_verdict: isStage1
          ? 'Blocked at Stage 1 — Insufficient Institutional Dollar Volume ($8.4M / day)'
          : 'Blocked at Stage 4 — Momentum Rank Below Top-Decile Cutoff (68.4th Percentile)',
        plain_English_explanation: isStage1
          ? `${clean} traded an average of $8.4M daily dollar volume over the past 20 sessions, below SIRIX's $20.0M institutional liquidity floor required to prevent slippage.`
          : `${clean} passed liquidity, earnings blackout, and trend smoothness checks, but its 60-day risk-adjusted momentum ranked in the 68.4th percentile—below the 90.0th percentile threshold required to displace current holdings.`,
        conviction_score: isFree ? null : isStage1 ? 42.5 : 71.8,
        gate_checks: isFree
          ? []
          : [
              {
                stage: 'Stage 1 • Institutional Liquidity',
                passed: !isStage1,
                metric_label: '20D Avg Dollar Volume',
                metric_value: isStage1 ? '$8.4M / day' : '$64.2M / day',
                threshold_required: '≥ $20.0M / day',
              },
              {
                stage: 'Stage 2 • Earnings Blackout Shield',
                passed: true,
                metric_label: 'Days Until Next Earnings',
                metric_value: '29 Trading Days',
                threshold_required: '> 5 Trading Days',
              },
              {
                stage: 'Stage 3 • Choppiness Index (CI₁₄)',
                passed: true,
                metric_label: '14-Day Choppiness Index',
                metric_value: '46.2 (Trending)',
                threshold_required: '< 50.0',
              },
              {
                stage: 'Stage 4 • Risk-Adjusted Momentum Rank',
                passed: false,
                metric_label: 'Universe Percentile',
                metric_value: '68.4th Percentile',
                threshold_required: '≥ 90.0th Percentile',
              },
            ],
      };
    }

    const raw = await this.requestWithAuth<Record<string, unknown>>(
      `/api/v1/search/${encodeURIComponent(clean)}?lens=${encodeURIComponent(lens)}`
    );

    if (raw.ticker && raw.status) {
      const status = (raw.status as 'HELD' | 'REJECTED') || 'REJECTED';
      const reasons = Array.isArray(raw.rejection_reasons)
        ? (raw.rejection_reasons as Record<string, unknown>[])
        : [];
      const firstCode = reasons[0]?.code ? String(reasons[0].code) : '';
      const stageMap: Record<string, RejectionStageCode> = {
        LIQUIDITY_FLOOR: 'STAGE_1_LIQUIDITY',
        EARNINGS_BLACKOUT: 'STAGE_2_EARNINGS_BLACKOUT',
        VOLATILITY_CAP: 'STAGE_3_CHOPPINESS_FILTER',
        MOMENTUM_THRESHOLD: 'STAGE_4_MOMENTUM_RANK',
        SECTOR_HEAT_LIMIT: 'PORTFOLIO_HEAT_CAP',
      };
      const gateChecks: GateCheckResult[] = reasons.map((r, idx) => ({
        stage: `Gate ${idx + 1} • ${String(r.title || r.code || 'Filter')}`,
        passed: false,
        metric_label: String(r.code || 'Rejection Rule'),
        metric_value: String(r.title || 'Blocked'),
        threshold_required: String(r.explanation || ''),
      }));

      const rawLensDecisions =
        raw.lens_decisions && typeof raw.lens_decisions === 'object'
          ? (raw.lens_decisions as Record<StyleLensId, LensSearchDecision>)
          : undefined;

      return {
        query_ticker: String(raw.ticker),
        company_name: String(raw.company_name || `${clean} Corp.`),
        universe: (raw.universe as UniverseCode) || 'RUT',
        as_of_date: formatNyTradingDate(
          raw.last_scan_eod ? String(raw.last_scan_eod) : undefined
        ),
        account_tier: this.accountTier,
        status,
        rejection_stage:
          status === 'HELD' ? null : stageMap[firstCode] || 'STAGE_4_MOMENTUM_RANK',
        headline_verdict:
          status === 'HELD'
            ? 'Active Holding — Passed All Quantitative Screening Gates'
            : String(reasons[0]?.title || 'Blocked by Quantitative Screening Gate'),
        plain_English_explanation:
          status === 'HELD'
            ? `${raw.ticker} is currently an active holding in the ${DEFAULT_LENS_POLICIES[lens].display_name} autonomous portfolio.`
            : String(
                reasons[0]?.explanation ||
                  'Candidate did not satisfy all quantitative screening thresholds during the latest EOD scan.'
              ),
        conviction_score: this.accountTier === 'FREE' ? null : status === 'HELD' ? 91.0 : 64.0,
        gate_checks: this.accountTier === 'FREE' ? [] : gateChecks,
        lens_decisions: rawLensDecisions,
      };
    }

    return raw as unknown as TickerSearchResult;
  }

  /* ------------------------------------------------------------------------
     4B. GUI v2 Multi-Lens Decision Desk (GET /api/v1/desk)
     ------------------------------------------------------------------------ */
  public async getDesk(forceBust = false): Promise<DeskResponse> {
    if (this.isExplicitSandboxSession()) {
      const today = '2026-12-14';
      const buildSandboxHoldings = (lid: StyleLensId) => {
        const cap = lid === 'sniper' ? 2 : lid === 'balanced' ? 4 : 5;
        return SANDBOX_HOLDINGS_FULL.slice(0, cap).map((h, i) => ({
          ticker: h.ticker,
          company_name: h.company_name,
          universe: h.universe,
          entry_date: i === 0 && lid === 'balanced' ? today : '2026-12-09',
          entry_price: h.entry_price,
          current_price: h.current_price,
          weight_pct: Number((h.weight_pct || 8.5).toFixed(1)),
          unrealized_pnl_pct: h.unrealized_pnl_pct,
          stop_price: Number((h.current_price * 0.94).toFixed(2)),
          stop_distance_pct: -6.0,
          take_profit_price: lid === 'trend_rider' ? null : Number((h.current_price * 1.14).toFixed(2)),
          tp_distance_pct: lid === 'trend_rider' ? null : 14.0,
          days_held: h.days_held,
          max_holding_days: DEFAULT_LENS_POLICIES[lid].max_holding_days,
          timeline_phase: h.time_barrier_urgency,
          consensus_lenses: (i < 2
            ? (['sniper', 'balanced', 'trend_rider'] as StyleLensId[]).filter((l) => l !== lid)
            : []) as StyleLensId[],
          conviction_score: this.accountTier === 'FREE' ? null : h.conviction_score,
        }));
      };
      const mkLens = (lid: StyleLensId, ret: number, mdd: number, wr: number) => {
        const holdings = buildSandboxHoldings(lid);
        const inv = Number(holdings.reduce((s, h) => s + h.weight_pct, 0).toFixed(1));
        const p = DEFAULT_LENS_POLICIES[lid];
        return {
          lens_id: lid,
          display_name: p.display_name,
          policy_summary: `${p.entry_gate_label} · ${p.stop_atr_mult}x SL · ${p.profit_atr_mult != null ? `${p.profit_atr_mult}x TP` : '∞ TP'} · ${p.max_holding_days}d`,
          lens_status: 'ACTIVE' as LensStatus,
          invested_pct: inv,
          cash_pct: Number(Math.max(0, 100 - inv).toFixed(1)),
          portfolio_heat_pct: Number((inv * 0.06).toFixed(2)),
          max_heat_cap_pct: p.max_heat_cap_pct,
          open_positions_count: holdings.length,
          max_positions_cap: p.max_positions_cap,
          daily_return_pct: lid === 'sniper' ? 0.54 : lid === 'balanced' ? 0.31 : -0.06,
          cumulative_return_pct: ret,
          max_drawdown_pct: mdd,
          win_rate_pct: wr,
          avg_winner_pct: lid === 'trend_rider' ? 19.2 : lid === 'balanced' ? 15.9 : 11.1,
          avg_loser_pct: lid === 'trend_rider' ? -9.1 : lid === 'balanced' ? -7.3 : -5.6,
          avg_hold_days: lid === 'trend_rider' ? 23.7 : lid === 'balanced' ? 8.2 : 5.2,
          closed_trades_count: lid === 'trend_rider' ? 58 : 126,
          today_orders: {
            sell: lid !== 'trend_rider' ? [{ ticker: 'PGNY', universe: 'MID' as UniverseCode, exit_reason: 'Chandelier Stop', exit_date: today }] : [],
            buy: lid === 'balanced' ? [{ ticker: holdings[0].ticker, universe: holdings[0].universe, weight_pct: holdings[0].weight_pct, stop_distance_pct: -6.0, tp_distance_pct: 14.0, max_holding_days: 14, consensus_lenses: ['sniper', 'trend_rider'] as StyleLensId[] }] : [],
          },
          holdings,
        };
      };
      return {
        as_of_eod: today,
        as_of_utc: `${today}T21:00:00Z`,
        epoch_id: 1,
        epoch_alias: 'Sandbox Epoch',
        state_revision_id: 'sandbox_v2',
        environment: 'sandbox',
        kill_switch_active: false,
        lenses: {
          sniper: mkLens('sniper', 6.54, -13.29, 36.7),
          balanced: mkLens('balanced', 26.39, -11.33, 44.4),
          trend_rider: mkLens('trend_rider', 18.1, -11.83, 46.6),
        },
        equity_series: [
          { date: '2026-11-16', sniper_nav: 100000, balanced_nav: 100000, trend_rider_nav: 100000, benchmark_iwm_norm: 100, benchmark_mdy_norm: 100, benchmark_spy_norm: 100 },
          { date: '2026-11-23', sniper_nav: 101400, balanced_nav: 104200, trend_rider_nav: 103100, benchmark_iwm_norm: 101.2, benchmark_mdy_norm: 101.5, benchmark_spy_norm: 101.8 },
          { date: '2026-12-01', sniper_nav: 103800, balanced_nav: 112600, trend_rider_nav: 109400, benchmark_iwm_norm: 102.9, benchmark_mdy_norm: 103.4, benchmark_spy_norm: 103.2 },
          { date: '2026-12-08', sniper_nav: 105100, balanced_nav: 121900, trend_rider_nav: 115200, benchmark_iwm_norm: 103.8, benchmark_mdy_norm: 104.7, benchmark_spy_norm: 104.5 },
          { date: '2026-12-11', sniper_nav: 105966, balanced_nav: 126001, trend_rider_nav: 118174, benchmark_iwm_norm: 105.5, benchmark_mdy_norm: 106.6, benchmark_spy_norm: 105.9 },
          { date: today, sniper_nav: 106538, balanced_nav: 126391, trend_rider_nav: 118105, benchmark_iwm_norm: 104.6, benchmark_mdy_norm: 105.8, benchmark_spy_norm: 105.4 },
        ],
      };
    }

    const res = await this.requestWithAuth<DeskResponse>('/api/v1/desk', {}, forceBust);
    this.evaluateEpochGuard(res.epoch_id, res.state_revision_id, res.epoch_alias);
    saveSnapshotCache(`desk_${this.accountTier}`, res);
    return res;
  }

  /* ------------------------------------------------------------------------
     5. Closed Trades Audit Log (GET /api/v1/audit-log?lens=all|...)
     ------------------------------------------------------------------------ */
  public async getAuditLog(lens: AuditLensFilter = 'all'): Promise<AuditLogResponse> {
    if (this.isExplicitSandboxSession()) {
      const tier = this.accountTier;
      const isFree = tier === 'FREE';
      const taggedTrades = SANDBOX_CLOSED_TRADES.map((t, idx) => ({
        ...t,
        lens_id: (['sniper', 'balanced', 'trend_rider'] as StyleLensId[])[idx % 3],
      }));
      const filtered = lens === 'all' ? taggedTrades : taggedTrades.filter((t) => t.lens_id === lens);
      const visibleTrades = isFree ? filtered.slice(0, 5) : filtered;
      return {
        lens_id: lens,
        account_tier: tier,
        total_closed_trades: filtered.length,
        win_rate_pct: 87.5,
        avg_r_multiple: 1.6,
        cumulative_realized_pnl: 11998.3,
        is_truncated_for_tier: isFree,
        csv_export_allowed: tier === 'EXPERT',
        trades: visibleTrades,
      };
    }

    const cacheKey = `audit_${lens}_${this.accountTier}`;
    const raw = await this.requestWithAuth<Record<string, unknown>>(
      `/api/v1/audit-log?lens=${encodeURIComponent(lens)}`
    );

    if (Array.isArray(raw.items)) {
      const rawItems = raw.items as Record<string, unknown>[];
      const totalCount = Number(raw.total_count ?? rawItems.length);
      const exitMap: Record<string, ExitReasonCode> = {
        TAKE_PROFIT: 'TAKE_PROFIT_HIT',
        CHANDELIER_STOP: 'CHANDELIER_STOP_HIT',
        TIME_BARRIER: 'TIME_BARRIER_EXPIRED',
        EARNINGS_BLACKOUT: 'EARNINGS_BLACKOUT_EXIT',
        KILL_SWITCH: 'KILL_SWITCH_LIQUIDATION',
        EPOCH_RESET_LIQUIDATION: 'EPOCH_RESET_LIQUIDATION',
      };

      const trades: ClosedTradeRecord[] = rawItems.map((item) => {
        const reasonKey = String(item.exit_reason || 'TAKE_PROFIT');
        const mappedReason = exitMap[reasonKey] || (reasonKey as ExitReasonCode) || 'TAKE_PROFIT_HIT';
        const pnlPct = Number(item.realized_pnl_pct ?? 0);
        const rMult =
          item.r_multiple != null
            ? Number(item.r_multiple)
            : Number((pnlPct / 5.0).toFixed(2));
        return {
          trade_id: String(item.trade_id || ''),
          ticker: String(item.ticker || ''),
          company_name: String(item.company_name || `${item.ticker} Corp.`),
          universe: (item.universe as UniverseCode) || 'RUT',
          lens_id: (item.lens_id as StyleLensId | undefined) || (lens !== 'all' ? lens : 'balanced'),
          entry_date: String(item.entry_date || ''),
          exit_date: String(item.exit_date || ''),
          days_held: Number(item.days_held ?? 1),
          shares: Number(item.shares ?? 100),
          entry_price: Number(item.entry_price ?? 0),
          exit_price: Number(item.exit_price ?? 0),
          realized_pnl: Number(item.realized_pnl_amount ?? item.realized_pnl ?? 0),
          realized_pnl_pct: pnlPct,
          r_multiple: rMult,
          exit_reason: mappedReason,
          exit_reason_label: `${reasonKey.replace(/_/g, ' ')} (${pnlPct >= 0 ? '+' : ''}${pnlPct.toFixed(2)}%)`,
        };
      });

      const winners = trades.filter((t) => t.realized_pnl_pct > 0).length;
      const winRate =
        raw.win_rate_pct != null
          ? Number(raw.win_rate_pct)
          : trades.length > 0
          ? Number(((winners / trades.length) * 100).toFixed(1))
          : 0;
      const totalPnl =
        raw.cumulative_realized_pnl != null
          ? Number(raw.cumulative_realized_pnl)
          : trades.reduce((acc, t) => acc + t.realized_pnl, 0);
      const avgR =
        raw.avg_r_multiple != null
          ? Number(raw.avg_r_multiple)
          : trades.length > 0
          ? Number((trades.reduce((acc, t) => acc + t.r_multiple, 0) / trades.length).toFixed(2))
          : 0;

      const normalized: AuditLogResponse = {
        lens_id: (raw.lens_id as AuditLensFilter | undefined) || lens,
        account_tier: this.accountTier,
        total_closed_trades: totalCount,
        win_rate_pct: winRate,
        avg_r_multiple: avgR,
        cumulative_realized_pnl: Number(totalPnl.toFixed(2)),
        is_truncated_for_tier: this.accountTier === 'FREE' && totalCount > trades.length,
        csv_export_allowed: this.accountTier === 'EXPERT',
        trades,
      };

      saveSnapshotCache(cacheKey, normalized);
      return normalized;
    }

    const typedLive = raw as unknown as AuditLogResponse;
    saveSnapshotCache(cacheKey, typedLive);
    return typedLive;
  }

  /* ------------------------------------------------------------------------
     6. User Preferences & Guardrails (GET / PATCH /api/v1/preferences)
     ------------------------------------------------------------------------ */
  public async getPreferences(forceBust = false): Promise<UserPreferencesResponse> {
    const cached = loadSnapshotCache<UserPreferencesResponse>('user_prefs');

    if (this.isExplicitSandboxSession() || !this.accessToken) {
      return {
        user_id: this.userId,
        account_tier: this.accountTier,
        language: cached?.language || 'en',
        theme: cached?.theme || 'obsidian-dark',
        notifications_enabled: cached?.notifications_enabled ?? true,
        guardrails_editable: this.accountTier === 'EXPERT',
        guardrails: {
          max_portfolio_heat_pct: cached?.guardrails?.max_portfolio_heat_pct ?? 6.0,
          risk_per_trade_pct: cached?.guardrails?.risk_per_trade_pct ?? 1.0,
          time_barrier_days: cached?.guardrails?.time_barrier_days ?? 14,
          earnings_blackout_days: cached?.guardrails?.earnings_blackout_days ?? 5,
          active_universes: cached?.guardrails?.active_universes ?? ['RUT', 'MID'],
          zero_override_enforced: true,
          kill_switch_active: false,
        },
      };
    }

    const raw = await this.requestWithAuth<Record<string, unknown>>(
      '/api/v1/preferences',
      {},
      forceBust
    );
    const normalized = this.normalizePreferencesPayload(raw);
    saveSnapshotCache('user_prefs', normalized);
    return normalized;
  }

  public async updatePreferences(
    current: UserPreferencesResponse,
    patch: UserPreferencesUpdateRequest
  ): Promise<UserPreferencesResponse> {
    if (this.isExplicitSandboxSession()) {
      const updated: UserPreferencesResponse = {
        ...current,
        account_tier: this.accountTier,
        language: patch.language ?? current.language,
        theme: patch.theme ?? current.theme,
        notifications_enabled: patch.notifications_enabled ?? current.notifications_enabled,
        guardrails_editable: this.accountTier === 'EXPERT',
        guardrails: {
          ...current.guardrails,
          ...(this.accountTier === 'EXPERT' && patch.guardrails ? patch.guardrails : {}),
          zero_override_enforced: true,
        },
      };
      saveSnapshotCache('user_prefs', updated);
      return updated;
    }

    const backendPatchBody: Record<string, unknown> = {};
    if (patch.language !== undefined || patch.theme !== undefined) {
      backendPatchBody.ui = {
        ...(patch.language !== undefined ? { language: patch.language } : {}),
        ...(patch.theme !== undefined ? { theme: patch.theme } : {}),
      };
    }
    if (patch.guardrails !== undefined) {
      backendPatchBody.guardrails = {
        ...(patch.guardrails.max_portfolio_heat_pct !== undefined
          ? { max_portfolio_heat_pct: patch.guardrails.max_portfolio_heat_pct }
          : {}),
        ...(patch.guardrails.risk_per_trade_pct !== undefined
          ? { risk_per_trade_pct: patch.guardrails.risk_per_trade_pct }
          : {}),
        ...(patch.guardrails.time_barrier_days !== undefined
          ? { time_barrier_days: patch.guardrails.time_barrier_days }
          : {}),
        ...(patch.guardrails.earnings_blackout_days !== undefined
          ? { earnings_blackout_days: patch.guardrails.earnings_blackout_days }
          : {}),
        ...(patch.guardrails.zero_override_enforced !== undefined
          ? { zero_override_enforced: patch.guardrails.zero_override_enforced }
          : {}),
        ...(patch.guardrails.kill_switch_active !== undefined
          ? { kill_switch_active: patch.guardrails.kill_switch_active }
          : {}),
      };
    }

    const raw = await this.requestWithAuth<Record<string, unknown>>('/api/v1/preferences', {
      method: 'PATCH',
      body: JSON.stringify(backendPatchBody),
    });
    const normalized = this.normalizePreferencesPayload(raw);
    saveSnapshotCache('user_prefs', normalized);
    return normalized;
  }

  /* ------------------------------------------------------------------------
     7. Dual-Mode Rebalance Calculator (POST /api/v1/rebalance — F04.X)
     ------------------------------------------------------------------------ */
  public async calculateRebalance(req: RebalanceRequest): Promise<RebalanceResponse> {
    if (this.isExplicitSandboxSession()) {
      const weights = req.target_weights ?? {
        balanced: 0.45,
        trend_rider: 0.4,
        rocket: 0.15,
      };
      const values: Record<string, number> = req.current_values ?? {
        balanced: 108450.25,
        trend_rider: 111240.8,
        rocket: 32500.0,
      };
      const keys = Object.keys(weights);
      const totalEquity = Number(
        keys.reduce((acc, k) => acc + Number(values[k] ?? 0), 0).toFixed(2)
      );
      const deposit = req.mode === 'deposit' ? Math.max(0, Number(req.deposit_amount ?? 0)) : 0;
      const newTotal = Number((totalEquity + deposit).toFixed(2));
      const deficits: Record<string, number> = {};
      let sumDef = 0;
      for (const k of keys) {
        const d = Math.max(0, newTotal * weights[k] - Number(values[k] ?? 0));
        deficits[k] = d;
        sumDef += d;
      }
      const sleeves = keys.map((k) => {
        const cur = Number(values[k] ?? 0);
        const curPct = totalEquity > 0 ? cur / totalEquity : 0;
        const tgtPct = weights[k];
        const drift = curPct - tgtPct;
        let amt = 0;
        if (req.mode === 'periodic') {
          amt = Number((totalEquity * tgtPct - cur).toFixed(2));
        } else if (deposit > 0 && sumDef > 1e-9 && deficits[k] > 0) {
          amt = Number(((deposit * deficits[k]) / sumDef).toFixed(2));
        }
        const action: 'BUY' | 'SELL' | 'HOLD' =
          amt > 0.005 ? 'BUY' : amt < -0.005 ? 'SELL' : 'HOLD';
        return {
          sleeve: k,
          current_value: cur,
          current_pct: Number(curPct.toFixed(6)),
          target_pct: Number(tgtPct.toFixed(6)),
          drift_pct: Number(drift.toFixed(6)),
          drift_alert: Math.abs(drift) >= 0.05 - 1e-9,
          action,
          amount: action === 'HOLD' ? 0 : amt,
        };
      });
      return {
        mode: req.mode,
        total_equity: totalEquity,
        new_total: newTotal,
        deposit_amount: deposit,
        drift_threshold_pct: 0.05,
        sleeves,
      };
    }

    return this.requestWithAuth<RebalanceResponse>('/api/v1/rebalance', {
      method: 'POST',
      body: JSON.stringify(req),
    });
  }

  /* ------------------------------------------------------------------------
     9. F04 V2 Calm UI Endpoints (GET /api/portfolio/summary & /api/parliament/comparison)
     Strictly Read-Only (Zero-Override Mandate)
     ------------------------------------------------------------------------ */
  public async getPortfolioSummaryV2(
    lens: CalmLensId = 'balanced',
    forceBust = false
  ): Promise<CalmPortfolioSummaryResponse> {
    if (this.isExplicitSandboxSession()) {
      const initMap: Record<CalmLensId, number> = {
        balanced: 30000,
        trend_rider: 35000,
        rocket: 35000,
        sniper: 30000,
      };
      const eqMap: Record<CalmLensId, number> = {
        balanced: 31840,
        trend_rider: 37910,
        rocket: 38700,
        sniper: 30000,
      };
      const weightMap: Record<CalmLensId, number> = {
        balanced: 30,
        trend_rider: 35,
        rocket: 35,
        sniper: 0,
      };
      const nameMap: Record<CalmLensId, string> = {
        balanced: 'Balanced',
        trend_rider: 'TrendRider',
        rocket: 'Rocket V3',
        sniper: 'Sniper',
      };
      const stopMap: Record<CalmLensId, string> = {
        balanced: '2.5x ATR Chandelier',
        trend_rider: '3.5x ATR Chandelier',
        rocket: '+3.5% Stop',
        sniper: '2.0x ATR Chandelier',
      };
      const initialEq = initMap[lens];
      const totalEq = eqMap[lens];
      const retPct = Number((((totalEq - initialEq) / initialEq) * 100).toFixed(2));
      return {
        as_of_utc: '2026-12-29T21:45:00Z',
        epoch_id: 'EPOCH_STAGING_UNIFIED_30_35_35_LIVE',
        environment: 'STAGING',
        regime_state: 'BULL / NORMAL',
        cash_parking_mode: '50_SPY_50_SGOV',
        total_equity_usd: totalEq,
        initial_equity_usd: initialEq,
        cumulative_return_pct: retPct,
        max_drawdown_pct: -2.1,
        active_lens: {
          lens_id: lens,
          display_name: nameMap[lens],
          target_weight_pct: weightMap[lens],
          initial_equity_usd: initialEq,
          entry_gate_label: 'Regime-Gated Momentum',
          stop_rule_label: stopMap[lens],
          max_holding_days: lens === 'rocket' ? null : lens === 'trend_rider' ? 60 : 14,
        },
        lens_status: 'ACTIVE',
        open_positions_count: lens === 'rocket' ? 2 : lens === 'trend_rider' ? 3 : 2,
        positions: [],
      };
    }

    return this.requestWithAuth<CalmPortfolioSummaryResponse>(
      `/api/portfolio/summary?lens=${encodeURIComponent(lens)}`,
      {},
      forceBust
    );
  }

  public async getParliamentComparisonV2(
    forceBust = false
  ): Promise<CalmParliamentComparisonResponse> {
    if (this.isExplicitSandboxSession()) {
      const nowIso = '2026-12-29T21:45:00Z';
      return {
        as_of_utc: nowIso,
        epoch_id: 2,
        epoch_alias: 'EPOCH_STAGING_UNIFIED_30_35_35_LIVE',
        state_revision_id: 'epoch_2_unified_30_35_35',
        regime_state: 'BULL / NORMAL',
        is_legacy_fallback: false,
        lenses: [
          {
            lens_id: 'balanced',
            display_name: 'Balanced',
            status: 'ACTIVE',
            as_of_utc: nowIso,
            is_stale_epoch: false,
            target_weight_pct: 30,
            initial_equity_usd: 30000,
            total_equity_usd: 31840,
            cash_balance_usd: 11200,
            invested_capital_usd: 20640,
            cumulative_return_pct: 6.13,
            open_positions_count: 2,
            max_drawdown_pct: -1.4,
            volatility_label: 'Low-Moderate Vol',
            sparkline_series: [30000, 30320, 30610, 30980, 31420, 31840],
          },
          {
            lens_id: 'trend_rider',
            display_name: 'TrendRider',
            status: 'ACTIVE',
            as_of_utc: nowIso,
            is_stale_epoch: false,
            target_weight_pct: 35,
            initial_equity_usd: 35000,
            total_equity_usd: 37910,
            cash_balance_usd: 9400,
            invested_capital_usd: 28510,
            cumulative_return_pct: 8.31,
            open_positions_count: 3,
            max_drawdown_pct: -2.1,
            volatility_label: 'Moderate Vol',
            sparkline_series: [35000, 35450, 36100, 36680, 37250, 37910],
          },
          {
            lens_id: 'rocket',
            display_name: 'Rocket V3',
            status: 'ACTIVE',
            as_of_utc: nowIso,
            is_stale_epoch: false,
            target_weight_pct: 35,
            initial_equity_usd: 35000,
            total_equity_usd: 38700,
            cash_balance_usd: 12100,
            invested_capital_usd: 26600,
            cumulative_return_pct: 10.57,
            open_positions_count: 2,
            max_drawdown_pct: -3.2,
            volatility_label: 'High Growth Vol',
            sparkline_series: [35000, 35800, 36400, 37150, 37900, 38700],
          },
        ],
        aligned_equity_series: [
          { date: '2026-10-01', portfolio_nav: 100000, balanced_nav: 30000, trend_rider_nav: 35000, rocket_nav: 35000, spy_norm: 100.0 },
          { date: '2026-10-20', portfolio_nav: 101570, balanced_nav: 30320, trend_rider_nav: 35450, rocket_nav: 35800, spy_norm: 100.8 },
          { date: '2026-11-05', portfolio_nav: 103110, balanced_nav: 30610, trend_rider_nav: 36100, rocket_nav: 36400, spy_norm: 101.6 },
          { date: '2026-11-24', portfolio_nav: 104810, balanced_nav: 30980, trend_rider_nav: 36680, rocket_nav: 37150, spy_norm: 102.3 },
          { date: '2026-12-12', portfolio_nav: 106570, balanced_nav: 31420, trend_rider_nav: 37250, rocket_nav: 37900, spy_norm: 103.5 },
          { date: '2026-12-29', portfolio_nav: 108450, balanced_nav: 31840, trend_rider_nav: 37910, rocket_nav: 38700, spy_norm: 104.2 },
        ],
      };
    }

    return this.requestWithAuth<CalmParliamentComparisonResponse>(
      '/api/parliament/comparison',
      {},
      forceBust
    );
  }
}

export const sirixClient = new SirixApiClient();
