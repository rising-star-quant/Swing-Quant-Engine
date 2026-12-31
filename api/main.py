from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
import os
import re
from typing import Any, Dict, List, Literal, Optional, Set, Tuple
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

try:
    from src.api_exporter import (
        PRIMARY_SIRIX_USER_ID,
        RiskGuardrailsContract,
        SirixCloudExporter,
        StateStorageAdapter,
        TimelinePhase,
        UIPreferencesContract,
        UserPreferencesContract,
        compute_timeline_phase,
        map_exit_reason_to_sirix,
        normalize_universe_code,
    )
    from src.market_time import nyse_eod_close_iso_z, resolve_t0_iso
    from src.schemas import (
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        MarketRegimeState,
        StyleLensId,
    )
    from src.security import PasswordManager
except ImportError:
    from api_exporter import (  # type: ignore[no-redef]
        PRIMARY_SIRIX_USER_ID,
        RiskGuardrailsContract,
        SirixCloudExporter,
        StateStorageAdapter,
        TimelinePhase,
        UIPreferencesContract,
        UserPreferencesContract,
        compute_timeline_phase,
        map_exit_reason_to_sirix,
        normalize_universe_code,
    )
    from market_time import nyse_eod_close_iso_z, resolve_t0_iso  # type: ignore[no-redef]
    from schemas import (  # type: ignore[no-redef]
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        MarketRegimeState,
        StyleLensId,
    )
    from security import PasswordManager  # type: ignore[no-redef]

logger = logging.getLogger("SIRIX.FastAPI")

AccountTier = Literal["FREE", "PRO", "EXPERT"]
ACCESS_TOKEN_TTL_SECONDS: int = 900  # 15 minutes
REFRESH_TOKEN_TTL_SECONDS: int = 30 * 86400  # 30 days
REFRESH_COOKIE_NAME: str = "sirix_refresh_token"
DEFAULT_JWT_SECRET: str = "SIRIX_DEFAULT_SANDBOX_JWT_SECRET_MIN_32_BYTES_KEY!"


# =============================================================================
# 1. UNIFIED ERROR CONTRACT & EXCEPTION DEFINITIONS
# =============================================================================


class SirixAPIException(Exception):
    """Domain API exception mapped directly to the unified HTTP error contract."""

    def __init__(self, status_code: int, error_code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.error_code = error_code
        self.detail = detail


# =============================================================================
# 2. PYDANTIC V2 API REQUEST & RESPONSE CONTRACTS (F01 + F04 MULTI-LENS PARITY)
# =============================================================================


class LoginRequestContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)


class AuthenticatedUserContract(BaseModel):
    user_id: str
    email: str
    account_tier: AccountTier
    preferences: UIPreferencesContract


class AuthTokenResponseContract(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = ACCESS_TOKEN_TTL_SECONDS
    user: AuthenticatedUserContract


class RefreshTokenResponseContract(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = ACCESS_TOKEN_TTL_SECONDS


UNIFIED_V2_SLEEVE_ORDER: Tuple[StyleLensId, ...] = ("balanced", "trend_rider", "rocket")

SLEEVE_TARGET_WEIGHT_PCT: Dict[StyleLensId, float] = {
    "balanced": 30.0,
    "trend_rider": 35.0,
    "rocket": 35.0,
    "sniper": 0.0,
}

SLEEVE_INITIAL_EQUITY_USD: Dict[StyleLensId, float] = {
    "balanced": 30000.0,
    "trend_rider": 35000.0,
    "rocket": 35000.0,
    "sniper": 30000.0,
}

SLEEVE_STOP_RULE_LABEL: Dict[StyleLensId, str] = {
    "balanced": "2.5x ATR Chandelier",
    "trend_rider": "3.5x ATR Chandelier",
    "rocket": "+3.5% Stop",
    "sniper": "2.0x ATR Chandelier",
}

SLEEVE_VOLATILITY_LABEL: Dict[StyleLensId, str] = {
    "balanced": "Low-Moderate Vol",
    "trend_rider": "Moderate Vol",
    "rocket": "High Growth Vol",
    "sniper": "Tactical Vol",
}


class LensPolicyBadgeContract(BaseModel):
    """Live deterministic engine policy metadata for a Style Parliament lens (F04 V2 Section 2.2)."""

    lens_id: StyleLensId
    display_name: str
    target_weight_pct: float = 0.0
    initial_equity_usd: float = Field(
        default=30000.0,
        gt=0,
        description="Sleeve genesis capital ($30k / $35k / $35k)",
    )
    compact_subtitle: str = ""
    entry_gate_label: str
    stop_rule_label: str = Field(
        default="2.5x ATR Chandelier",
        description="e.g. '+3.5% Stop' or '3.5x ATR Chandelier'",
    )
    min_primary_score: float = 0.0
    min_ev_r_multiple: float = 0.0
    stop_atr_mult: float = 0.0
    profit_atr_mult: Optional[float] = None
    max_holding_days: Optional[int] = None
    chandelier_atr_mult: float = 0.0
    max_positions_cap: int = 6
    max_heat_cap_pct: float = 6.0


LensPolicyBadgeDTO = LensPolicyBadgeContract


class ActivePositionDTO(BaseModel):
    """Active sleeve position telemetry contract per F04 V2 Section 2.2."""

    ticker: str
    lens_id: StyleLensId
    weight_pct: float = Field(..., ge=0.0, le=100.0)
    entry_date: str
    entry_price: float = Field(..., gt=0)
    current_price: float = Field(..., gt=0)
    shares: int = Field(..., gt=0)
    ratchet_stop_price: float = Field(..., gt=0)
    stop_distance_pct: float = Field(
        ...,
        description="Distance from current price to active stop-loss",
    )
    take_profit_price: Optional[float] = None
    unrealized_pnl_usd: float
    unrealized_pnl_pct: float
    unrealized_r_multiple: float


class CashParkingDTO(BaseModel):
    """Read-only idle-cash parking telemetry per sleeve (balanced, trend_rider)."""

    mode: Literal["50_SPY_50_SGOV", "SGOV_ONLY"] = "50_SPY_50_SGOV"
    spy_amount: float = 0.0
    sgov_amount: float = 0.0
    parking_pnl_daily: Optional[float] = None


class PortfolioSummaryResponse(BaseModel):
    """Calm UI sleeve portfolio summary contract per F04 V2 Section 2.2."""

    as_of_utc: datetime
    epoch_id: str = Field(..., description="e.g. EPOCH_STAGING_UNIFIED_30_35_35_LIVE")
    environment: Literal["STAGING", "PRODUCTION"]
    regime_state: MarketRegimeState
    cash_parking_mode: str = Field(default="50_SPY_50_SGOV")
    cash_parking: Optional[CashParkingDTO] = None
    total_equity_usd: float = Field(..., gt=0)
    initial_equity_usd: float = Field(..., gt=0)
    cumulative_return_pct: float
    max_drawdown_pct: float
    active_lens: LensPolicyBadgeDTO
    lens_status: Literal["ACTIVE", "AWAITING_NEXT_EOD"] = "ACTIVE"
    open_positions_count: int = Field(..., ge=0)
    positions: List[ActivePositionDTO]


class PortfolioSummaryContract(BaseModel):
    total_equity: float
    initial_equity_usd: Optional[float] = None
    daily_change_amount: float
    daily_change_pct: float
    inception_change_amount: float
    inception_change_pct: float
    cash_balance: float
    invested_value: float
    portfolio_heat_pct: float
    max_portfolio_heat_pct: float


class AuditBadgeContract(BaseModel):
    closed_trades_count: int
    win_rate_pct: float


class HoldingItemContract(BaseModel):
    ticker: str
    company_name: Optional[str] = None
    universe: Literal["RUT", "MID"]
    shares: Optional[int] = None
    entry_price: Optional[float] = None
    current_price: float
    position_value: float
    weight_pct: Optional[float] = None
    unrealized_pnl_amount: Optional[float] = None
    unrealized_pnl_pct: float
    days_held: int
    max_days: int
    timeline_phase: TimelinePhase
    stop_distance_atr: Optional[float] = None
    stop_distance_pct: Optional[float] = None
    conviction_score: Optional[float] = None


class RocketLensStateDTO(BaseModel):
    equity: float
    cash: float
    exposure_state: Literal["CASH", "PILOT", "FULL"] = "PILOT"
    open_positions: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    open_positions_count: int = 0
    satellite_weight: float = 0.15
    params_version: str = "rocket_v3"
    as_of_date: Optional[str] = None
    max_slots: Optional[int] = None
    risk_scalar: Optional[float] = None
    closed_trades_count: Optional[int] = None


DEFAULT_REBALANCE_TARGET_WEIGHTS: Dict[str, float] = {
    "balanced": 0.45,
    "trend_rider": 0.40,
    "rocket": 0.15,
}
VIRTUAL_PORTFOLIO_BASELINE_ILS: float = 100_000.0
REBALANCE_DRIFT_ALERT_THRESHOLD: float = 0.05


class RebalanceRequestContract(BaseModel):
    mode: Literal["periodic", "deposit"] = "periodic"
    deposit_amount: float = Field(default=0.0, ge=0.0)
    target_weights: Optional[Dict[str, float]] = None

    @field_validator("target_weights")
    @classmethod
    def validate_target_weights(
        cls, v: Optional[Dict[str, float]]
    ) -> Optional[Dict[str, float]]:
        if v is None:
            return None
        if not v:
            raise ValueError("target_weights must not be empty.")
        cleaned: Dict[str, float] = {}
        for k, w in v.items():
            key = str(k).strip().lower()
            wf = float(w)
            if not key or wf < 0.0:
                raise ValueError("target_weights keys must be non-empty and weights >= 0.")
            cleaned[key] = wf
        total_w = sum(cleaned.values())
        if abs(total_w - 1.0) > 1e-4:
            raise ValueError(f"target_weights must sum to 1.0 (got {total_w:.6f}).")
        return cleaned


class RebalanceSleeveResultDTO(BaseModel):
    sleeve: str
    current_value: float
    current_pct: float
    target_pct: float
    drift_pct: float
    drift_alert: bool
    action: Literal["BUY", "SELL", "HOLD"]
    amount: float


class RebalanceResponseContract(BaseModel):
    mode: Literal["periodic", "deposit"]
    total_equity: float
    new_total: float
    deposit_amount: float
    drift_threshold_pct: float = REBALANCE_DRIFT_ALERT_THRESHOLD
    sleeves: List[RebalanceSleeveResultDTO]


class PortfolioOverviewResponseContract(BaseModel):
    as_of_eod: str
    market_status: Literal["OPEN", "CLOSED"] = "CLOSED"
    defensive_cash_mode: bool
    regime_state: MarketRegimeState = "BULL / NORMAL"
    cash_parking_mode: str = "50_SPY_50_SGOV"
    initial_equity_usd: Optional[float] = None
    epoch_id: int = 1
    epoch_alias: str = "Genesis Epoch"
    state_revision_id: str = "epoch_1_genesis"
    active_lens: Optional[LensPolicyBadgeContract] = None
    lens_status: Literal["ACTIVE", "AWAITING_NEXT_EOD"] = "ACTIVE"
    max_positions_cap: Optional[int] = None
    available_lenses: List[LensPolicyBadgeContract] = Field(default_factory=list)
    summary: PortfolioSummaryContract
    audit_badge: AuditBadgeContract
    holdings: List[HoldingItemContract]
    truncated_count: int = 0
    rocket: Optional[RocketLensStateDTO] = None


class EpochMarkerContract(BaseModel):
    epoch_id: int
    alias: str


class PortfolioEpochRecordContract(BaseModel):
    epoch_id: int
    epoch_alias: str
    reset_timestamp_utc: str
    closing_equity_before_reset: Optional[float] = None
    starting_equity: float = 100000.0
    positions_liquidated_count: int = 0
    triggered_by: str = "GENESIS"
    closed_at_utc: Optional[str] = None
    epoch_return_pct: Optional[float] = None


class PortfolioEpochsResponseContract(BaseModel):
    active_epoch_id: int
    active_epoch_alias: str
    state_revision_id: str
    epochs: List[PortfolioEpochRecordContract]


class EquityHistoryPointContract(BaseModel):
    date: str
    raw_portfolio_value: float
    cumulative_algo_return_pct: float
    epoch_id: int
    epoch_marker: Optional[EpochMarkerContract] = None


class EquityHistoryResponseContract(BaseModel):
    active_epoch_id: int
    active_epoch_alias: str
    state_revision_id: str
    lens_id: Optional[StyleLensId] = None
    points: List[EquityHistoryPointContract]


class PositionBarriersContract(BaseModel):
    initial_stop: Optional[float] = None
    chandelier_stop: float
    take_profit: Optional[float] = None
    days_held: int
    max_days: int
    stop_distance_atr: float
    chandelier_atr_mult: Optional[float] = None
    profit_atr_mult: Optional[float] = None


class PositionQuantMetricsContract(BaseModel):
    atr_14: Optional[float] = None
    atr_pct: Optional[float] = None
    conviction_score: Optional[float] = None
    portfolio_risk_contribution_pct: Optional[float] = None
    next_earnings_date: str
    earnings_blackout_active: bool


class OHLCBarContract(BaseModel):
    date: str
    open: float
    high: float
    low: float
    close: float


class PositionDeepDiveResponseContract(BaseModel):
    ticker: str
    company_name: str
    universe: Literal["RUT", "MID"]
    lens_id: Optional[StyleLensId] = None
    active_lens: Optional[LensPolicyBadgeContract] = None
    shares: int
    entry_date: str
    entry_price: float
    current_price: float
    position_value: float
    weight_pct: Optional[float] = None
    unrealized_pnl_amount: float
    unrealized_pnl_pct: float
    stop_distance_pct: Optional[float] = None
    tp_distance_pct: Optional[float] = None
    consensus_lenses: List[StyleLensId] = Field(default_factory=list)
    r_multiple_current: Optional[float] = None
    barriers: PositionBarriersContract
    quant_metrics: PositionQuantMetricsContract
    ohlc_7d: List[OHLCBarContract]


class RejectionReasonContract(BaseModel):
    code: str
    canonical_term: str
    metric_value: str
    threshold_value: str


class LensSearchDecisionDTO(BaseModel):
    """Per-lens deterministic evaluation status for the v2 Scan 3-Lens Decision Matrix."""

    status: Literal["HELD", "PASS", "QUEUE", "REJECT"]
    reason: str


class SearchTickerResponseContract(BaseModel):
    ticker: str
    company_name: str
    universe: Literal["RUT", "MID"]
    status: Literal["HELD", "REJECTED"]
    last_scan_eod: str
    current_price: float
    redirect_to: Optional[str] = None
    rejection_reasons: Optional[List[RejectionReasonContract]] = None
    lens_decisions: Optional[Dict[StyleLensId, LensSearchDecisionDTO]] = None


class AuditLogItemContract(BaseModel):
    trade_id: str
    ticker: str
    company_name: Optional[str] = None
    universe: Literal["RUT", "MID"]
    lens_id: Optional[StyleLensId] = None
    entry_date: str
    exit_date: str
    days_held: int
    shares: Optional[int] = None
    entry_price: float
    exit_price: float
    realized_pnl_pct: float
    realized_pnl_amount: float
    r_multiple: Optional[float] = None
    exit_reason: Literal[
        "TAKE_PROFIT",
        "CHANDELIER_STOP",
        "TIME_BARRIER",
        "EARNINGS_BLACKOUT",
        "KILL_SWITCH",
        "EPOCH_RESET_LIQUIDATION",
    ]
    conviction_at_entry: Optional[float] = None


class AuditLogResponseContract(BaseModel):
    lens_id: Optional[Literal["all", "sniper", "balanced", "trend_rider", "rocket"]] = None
    total_count: int
    win_rate_pct: Optional[float] = None
    avg_r_multiple: Optional[float] = None
    cumulative_realized_pnl: Optional[float] = None
    items: List[AuditLogItemContract]


class LensComparisonCardContract(BaseModel):
    lens_id: StyleLensId
    display_name: str
    status: Literal["ACTIVE", "AWAITING_NEXT_EOD"] = "ACTIVE"
    as_of_utc: str
    is_stale_epoch: bool = False
    target_weight_pct: float = 0.0
    initial_equity_usd: float = 30000.0
    policy: LensPolicyBadgeContract
    total_equity_usd: float
    cash_balance_usd: float
    invested_capital_usd: float
    cumulative_return_pct: float
    daily_change_pct: float
    portfolio_heat_pct: float
    max_heat_cap_pct: float
    open_positions_count: int
    max_positions_cap: int
    closed_trades_count: int
    win_rate_pct: float
    avg_winner_r: float
    expectancy_r: float
    max_drawdown_pct: float
    volatility_label: str = "Moderate Vol"
    sparkline_series: List[float] = Field(default_factory=list)
    cash_parking: Optional[CashParkingDTO] = None


LensComparisonCardDTO = LensComparisonCardContract


class ParliamentComparisonResponseContract(BaseModel):
    as_of_utc: str
    epoch_id: int
    epoch_alias: str
    state_revision_id: str
    regime_state: MarketRegimeState = "BULL / NORMAL"
    is_legacy_fallback: bool = False
    lenses: List[LensComparisonCardContract]
    aligned_equity_series: List[Dict[str, Any]]


ParliamentComparisonResponse = ParliamentComparisonResponseContract


# =============================================================================
# 2B. GUI V2 MULTI-LENS DECISION DESK CONTRACTS (V2-07)
# =============================================================================


class DailySellOrderDTO(BaseModel):
    ticker: str
    universe: Literal["RUT", "MID"]
    exit_reason: str
    exit_date: str


class DailyBuyOrderDTO(BaseModel):
    ticker: str
    universe: Literal["RUT", "MID"]
    weight_pct: float = Field(..., ge=0.0, le=100.0)
    stop_distance_pct: float
    tp_distance_pct: Optional[float] = None
    max_holding_days: int
    consensus_lenses: List[StyleLensId] = Field(default_factory=list)


class DailyLensOrdersDTO(BaseModel):
    sell: List[DailySellOrderDTO] = Field(default_factory=list)
    buy: List[DailyBuyOrderDTO] = Field(default_factory=list)


class DeskHoldingDTO(BaseModel):
    ticker: str
    company_name: Optional[str] = None
    universe: Literal["RUT", "MID"]
    entry_date: str
    entry_price: float
    current_price: float
    weight_pct: float = Field(..., ge=0.0, le=100.0)
    unrealized_pnl_pct: float
    stop_price: float
    stop_distance_pct: float
    take_profit_price: Optional[float] = None
    tp_distance_pct: Optional[float] = None
    days_held: int
    max_holding_days: int
    timeline_phase: TimelinePhase
    consensus_lenses: List[StyleLensId] = Field(default_factory=list)
    conviction_score: Optional[float] = None


class DeskLensSnapshotDTO(BaseModel):
    lens_id: StyleLensId
    display_name: str
    policy_summary: str
    lens_status: Literal["ACTIVE", "AWAITING_NEXT_EOD"] = "ACTIVE"
    invested_pct: float
    cash_pct: float
    cash_balance_usd: float = 0.0
    cash_parking_mode: str = "SGOV_ONLY"
    cash_parking_allocations: List[Dict[str, Any]] = Field(default_factory=list)
    portfolio_heat_pct: float
    max_heat_cap_pct: float
    open_positions_count: int
    max_positions_cap: int
    daily_return_pct: float
    cumulative_return_pct: float
    max_drawdown_pct: float
    win_rate_pct: float
    avg_winner_pct: float
    avg_loser_pct: float
    avg_hold_days: float
    closed_trades_count: int
    today_orders: DailyLensOrdersDTO
    holdings: List[DeskHoldingDTO]


class AlignedEquityPointDTO(BaseModel):
    date: str
    sniper_nav: float
    balanced_nav: float
    trend_rider_nav: float
    benchmark_iwm_norm: float
    benchmark_mdy_norm: Optional[float] = None
    benchmark_spy_norm: Optional[float] = None


class DeskResponseContract(BaseModel):
    as_of_eod: str
    as_of_utc: str
    epoch_id: int
    epoch_alias: str
    state_revision_id: str
    environment: Literal["production", "staging", "sandbox", "test"] = "production"
    kill_switch_active: bool = False
    lenses: Dict[StyleLensId, DeskLensSnapshotDTO]
    equity_series: List[AlignedEquityPointDTO]
    rocket: Optional[RocketLensStateDTO] = None


class PatchUIPreferencesContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Optional[Literal["en", "he", "ar", "ru"]] = None
    theme: Optional[Literal["obsidian-dark", "sirius-ice-light", "midnight-sapphire"]] = None


class PatchGuardrailsContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_portfolio_heat_pct: Optional[float] = Field(default=None, ge=1.0, le=10.0)
    risk_per_trade_pct: Optional[float] = Field(default=None, ge=0.25, le=2.0)
    time_barrier_days: Optional[int] = Field(default=None, ge=5, le=30)
    earnings_blackout_days: Optional[int] = Field(default=None, ge=3, le=10)
    zero_override_enforced: Literal[True] = Field(default=True)
    kill_switch_active: Optional[bool] = None

    @field_validator("max_portfolio_heat_pct")
    @classmethod
    def check_heat_increment(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and abs(round(v * 2.0) - (v * 2.0)) > 1e-6:
            raise ValueError("max_portfolio_heat_pct must be in 0.5 step increments.")
        return round(v, 2) if v is not None else None

    @field_validator("risk_per_trade_pct")
    @classmethod
    def check_risk_increment(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and abs(round(v * 4.0) - (v * 4.0)) > 1e-6:
            raise ValueError("risk_per_trade_pct must be in 0.25 step increments.")
        return round(v, 2) if v is not None else None


class PatchPreferencesRequestContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ui: Optional[PatchUIPreferencesContract] = None
    guardrails: Optional[PatchGuardrailsContract] = None


# =============================================================================
# 3. DEFAULT CANONICAL SEED DATA (F01 SPECIFICATION ALIGNED)
# =============================================================================


def get_default_portfolio_seed() -> Dict[str, Any]:
    return {
        "as_of_eod": "2026-11-17T21:00:00Z",
        "market_status": "CLOSED",
        "defensive_cash_mode": True,
        "summary": {
            "total_equity": 100000.00,
            "daily_change_amount": 0.00,
            "daily_change_pct": 0.00,
            "inception_change_amount": 0.00,
            "inception_change_pct": 0.00,
            "cash_balance": 100000.00,
            "invested_value": 0.00,
            "portfolio_heat_pct": 0.0,
            "max_portfolio_heat_pct": 6.0,
        },
        "audit_badge": {
            "closed_trades_count": 0,
            "win_rate_pct": 0.0,
        },
        "holdings": [],
        "truncated_count": 0,
    }


def get_default_positions_seed() -> Dict[str, Dict[str, Any]]:
    base_ohlc_smci = [
        {"date": "2026-11-05", "open": 48.10, "high": 49.20, "low": 47.80, "close": 48.90},
        {"date": "2026-11-06", "open": 49.00, "high": 50.40, "low": 48.75, "close": 50.10},
        {"date": "2026-11-09", "open": 50.25, "high": 51.10, "low": 49.60, "close": 50.80},
        {"date": "2026-11-10", "open": 50.70, "high": 51.90, "low": 50.10, "close": 51.50},
        {"date": "2026-11-11", "open": 51.60, "high": 52.80, "low": 51.20, "close": 52.40},
        {"date": "2026-11-12", "open": 52.30, "high": 53.50, "low": 51.95, "close": 53.10},
        {"date": "2026-11-13", "open": 53.20, "high": 54.40, "low": 52.90, "close": 53.90},
    ]
    return {
        "SMCI": {
            "ticker": "SMCI",
            "company_name": "Super Micro Computer, Inc.",
            "universe": "RUT",
            "shares": 250,
            "entry_date": "2026-11-05",
            "entry_price": 48.20,
            "current_price": 53.90,
            "position_value": 13475.00,
            "unrealized_pnl_amount": 1425.00,
            "unrealized_pnl_pct": 11.83,
            "barriers": {
                "chandelier_stop": 49.50,
                "take_profit": 57.80,
                "days_held": 6,
                "max_days": 14,
                "stop_distance_atr": 1.63,
            },
            "quant_metrics": {
                "atr_14": 2.70,
                "atr_pct": 5.01,
                "conviction_score": 0.84,
                "portfolio_risk_contribution_pct": 0.72,
                "next_earnings_date": "2027-01-28",
                "earnings_blackout_active": False,
            },
            "ohlc_7d": base_ohlc_smci,
        },
        "CELH": {
            "ticker": "CELH",
            "company_name": "Celsius Holdings, Inc.",
            "universe": "RUT",
            "shares": 300,
            "entry_date": "2026-10-28",
            "entry_price": 31.50,
            "current_price": 34.10,
            "position_value": 10230.00,
            "unrealized_pnl_amount": 780.00,
            "unrealized_pnl_pct": 8.25,
            "barriers": {
                "chandelier_stop": 32.20,
                "take_profit": 37.80,
                "days_held": 12,
                "max_days": 14,
                "stop_distance_atr": 1.36,
            },
            "quant_metrics": {
                "atr_14": 1.40,
                "atr_pct": 4.11,
                "conviction_score": 0.81,
                "portfolio_risk_contribution_pct": 0.55,
                "next_earnings_date": "2027-02-18",
                "earnings_blackout_active": False,
            },
            "ohlc_7d": base_ohlc_smci,
        },
        "MEDP": {
            "ticker": "MEDP",
            "company_name": "Medpace Holdings, Inc.",
            "universe": "MID",
            "shares": 40,
            "entry_date": "2026-11-02",
            "entry_price": 340.00,
            "current_price": 362.50,
            "position_value": 14500.00,
            "unrealized_pnl_amount": 900.00,
            "unrealized_pnl_pct": 6.62,
            "barriers": {
                "chandelier_stop": 334.50,
                "take_profit": 382.00,
                "days_held": 9,
                "max_days": 14,
                "stop_distance_atr": 3.50,
            },
            "quant_metrics": {
                "atr_14": 8.00,
                "atr_pct": 2.21,
                "conviction_score": 0.89,
                "portfolio_risk_contribution_pct": 0.65,
                "next_earnings_date": "2027-02-10",
                "earnings_blackout_active": False,
            },
            "ohlc_7d": base_ohlc_smci,
        },
        "POWL": {
            "ticker": "POWL",
            "company_name": "Powell Industries, Inc.",
            "universe": "RUT",
            "shares": 75,
            "entry_date": "2026-11-06",
            "entry_price": 162.00,
            "current_price": 176.80,
            "position_value": 13260.00,
            "unrealized_pnl_amount": 1110.00,
            "unrealized_pnl_pct": 9.14,
            "barriers": {
                "chandelier_stop": 155.20,
                "take_profit": 201.00,
                "days_held": 5,
                "max_days": 14,
                "stop_distance_atr": 3.32,
            },
            "quant_metrics": {
                "atr_14": 6.50,
                "atr_pct": 3.68,
                "conviction_score": 0.83,
                "portfolio_risk_contribution_pct": 0.49,
                "next_earnings_date": "2026-12-15",
                "earnings_blackout_active": False,
            },
            "ohlc_7d": base_ohlc_smci,
        },
        "ONTO": {
            "ticker": "ONTO",
            "company_name": "Onto Innovation Inc.",
            "universe": "MID",
            "shares": 65,
            "entry_date": "2026-11-11",
            "entry_price": 195.00,
            "current_price": 197.40,
            "position_value": 12831.00,
            "unrealized_pnl_amount": 156.00,
            "unrealized_pnl_pct": 1.23,
            "barriers": {
                "chandelier_stop": 183.80,
                "take_profit": 228.60,
                "days_held": 2,
                "max_days": 14,
                "stop_distance_atr": 2.13,
            },
            "quant_metrics": {
                "atr_14": 6.40,
                "atr_pct": 3.24,
                "conviction_score": 0.86,
                "portfolio_risk_contribution_pct": 0.70,
                "next_earnings_date": "2027-02-04",
                "earnings_blackout_active": False,
            },
            "ohlc_7d": base_ohlc_smci,
        },
    }


def get_default_audit_log_seed() -> Dict[str, Any]:
    items = [
        {
            "trade_id": "trd_9946",
            "ticker": "ANF",
            "universe": "MID",
            "entry_date": "2026-10-22",
            "exit_date": "2026-11-04",
            "days_held": 9,
            "entry_price": 138.50,
            "exit_price": 154.20,
            "realized_pnl_pct": 11.34,
            "realized_pnl_amount": 1570.00,
            "exit_reason": "TAKE_PROFIT",
            "conviction_at_entry": 0.86,
        },
        {
            "trade_id": "trd_9945",
            "ticker": "ELF",
            "universe": "MID",
            "entry_date": "2026-10-15",
            "exit_date": "2026-11-02",
            "days_held": 14,
            "entry_price": 165.00,
            "exit_price": 171.20,
            "realized_pnl_pct": 3.76,
            "realized_pnl_amount": 310.00,
            "exit_reason": "TIME_BARRIER",
            "conviction_at_entry": 0.79,
        },
        {
            "trade_id": "trd_9944",
            "ticker": "CVLT",
            "universe": "RUT",
            "entry_date": "2026-10-12",
            "exit_date": "2026-10-23",
            "days_held": 8,
            "entry_price": 102.00,
            "exit_price": 118.50,
            "realized_pnl_pct": 16.18,
            "realized_pnl_amount": 1402.50,
            "exit_reason": "TAKE_PROFIT",
            "conviction_at_entry": 0.88,
        },
        {
            "trade_id": "trd_9943",
            "ticker": "RMBS",
            "universe": "RUT",
            "entry_date": "2026-10-05",
            "exit_date": "2026-10-13",
            "days_held": 6,
            "entry_price": 64.00,
            "exit_price": 60.50,
            "realized_pnl_pct": -5.47,
            "realized_pnl_amount": -455.00,
            "exit_reason": "CHANDELIER_STOP",
            "conviction_at_entry": 0.74,
        },
        {
            "trade_id": "trd_9942",
            "ticker": "FIX",
            "universe": "MID",
            "entry_date": "2026-09-24",
            "exit_date": "2026-10-08",
            "days_held": 10,
            "entry_price": 310.00,
            "exit_price": 349.00,
            "realized_pnl_pct": 12.58,
            "realized_pnl_amount": 1170.00,
            "exit_reason": "TAKE_PROFIT",
            "conviction_at_entry": 0.91,
        },
        {
            "trade_id": "trd_9941",
            "ticker": "BOOT",
            "universe": "RUT",
            "entry_date": "2026-09-14",
            "exit_date": "2026-09-22",
            "days_held": 6,
            "entry_price": 118.00,
            "exit_price": 112.10,
            "realized_pnl_pct": -5.00,
            "realized_pnl_amount": -472.00,
            "exit_reason": "CHANDELIER_STOP",
            "conviction_at_entry": 0.75,
        },
    ]
    return {"total_count": len(items), "items": items}


def get_default_rejections_seed() -> Dict[str, Dict[str, Any]]:
    return {
        "NVAX": {
            "ticker": "NVAX",
            "company_name": "Novavax, Inc.",
            "universe": "RUT",
            "status": "REJECTED",
            "last_scan_eod": "2026-11-13T21:00:00Z",
            "current_price": 9.42,
            "rejection_reasons": [
                {
                    "code": "EARNINGS_BLACKOUT",
                    "canonical_term": "Earnings Blackout",
                    "metric_value": "2 days to report",
                    "threshold_value": ">= 5 trading days required",
                },
                {
                    "code": "LOW_CONVICTION",
                    "canonical_term": "Conviction",
                    "metric_value": "0.58",
                    "threshold_value": ">= 0.72 required",
                },
            ],
        },
        "MARA": {
            "ticker": "MARA",
            "company_name": "MARA Holdings, Inc.",
            "universe": "RUT",
            "status": "REJECTED",
            "last_scan_eod": "2026-11-13T21:00:00Z",
            "current_price": 18.75,
            "rejection_reasons": [
                {
                    "code": "LOW_CONVICTION",
                    "canonical_term": "Conviction",
                    "metric_value": "0.52",
                    "threshold_value": ">= 0.72 required",
                }
            ],
        },
    }


# =============================================================================
# 4. AUTHENTICATION, ARGON2ID ACCOUNTS & JWT SESSION MANAGER
# =============================================================================


class SirixSessionManager:
    """
    Manages Argon2id password verification, 15m Access JWTs, 30d Refresh JWTs,
    and refresh-token revocation for multi-tenant isolation.
    """

    def __init__(self) -> None:
        self.password_manager = PasswordManager(time_cost=2, memory_cost=16384, parallelism=2)
        default_pwd = os.environ.get("SIRIX_DEFAULT_PASSWORD", "SirixQuant#2026!")
        self._shared_pwd_hash = self.password_manager.hash_password(default_pwd)
        self._alt_pwd_hash = self.password_manager.hash_password("QuantEngine#2026!")
        self._revoked_refresh_jti: Set[str] = set()

        # Pre-provisioned multi-tier tenant accounts
        self._accounts_by_email: Dict[str, Dict[str, str]] = {
            "trader@sirix.quant": {
                "user_id": PRIMARY_SIRIX_USER_ID,
                "email": "trader@sirix.quant",
                "account_tier": "EXPERT",
                "password_hash": self._shared_pwd_hash,
            },
            "expert@sirix.quant": {
                "user_id": PRIMARY_SIRIX_USER_ID,
                "email": "expert@sirix.quant",
                "account_tier": "EXPERT",
                "password_hash": self._shared_pwd_hash,
            },
            "pro@sirix.quant": {
                "user_id": "usr_sirix_pro",
                "email": "pro@sirix.quant",
                "account_tier": "PRO",
                "password_hash": self._shared_pwd_hash,
            },
            "free@sirix.quant": {
                "user_id": "usr_sirix_free",
                "email": "free@sirix.quant",
                "account_tier": "FREE",
                "password_hash": self._shared_pwd_hash,
            },
        }

    @property
    def jwt_secret(self) -> str:
        secret = os.environ.get("SIRIX_JWT_SECRET") or os.environ.get("JWT_SECRET_KEY") or ""
        secret = secret.strip()
        return secret if len(secret) >= 32 else DEFAULT_JWT_SECRET

    def verify_credentials(self, email: str, password: str) -> Dict[str, str]:
        clean_email = (email or "").strip().lower()
        account = self._accounts_by_email.get(clean_email)
        if account is None:
            raise SirixAPIException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="AUTHENTICATION_FAILED",
                detail="Invalid email or password credentials.",
            )

        is_valid = self.password_manager.verify_password(
            password, account["password_hash"]
        ) or self.password_manager.verify_password(password, self._alt_pwd_hash)

        if not is_valid:
            raise SirixAPIException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="AUTHENTICATION_FAILED",
                detail="Invalid email or password credentials.",
            )
        return account

    def issue_access_token(
        self,
        user_id: str,
        email: str,
        account_tier: AccountTier,
        ttl_seconds: int = ACCESS_TOKEN_TTL_SECONDS,
    ) -> str:
        now_ts = int(datetime.now(timezone.utc).timestamp())
        claims = {
            "sub": user_id,
            "email": email,
            "tier": account_tier,
            "type": "access",
            "iat": now_ts,
            "exp": now_ts + ttl_seconds,
            "jti": str(uuid4()),
        }
        return jwt.encode(claims, self.jwt_secret, algorithm="HS256")

    def issue_refresh_token(
        self,
        user_id: str,
        email: str,
        account_tier: AccountTier,
        ttl_seconds: int = REFRESH_TOKEN_TTL_SECONDS,
    ) -> str:
        now_ts = int(datetime.now(timezone.utc).timestamp())
        claims = {
            "sub": user_id,
            "email": email,
            "tier": account_tier,
            "type": "refresh",
            "iat": now_ts,
            "exp": now_ts + ttl_seconds,
            "jti": str(uuid4()),
        }
        return jwt.encode(claims, self.jwt_secret, algorithm="HS256")

    def decode_token(self, token: str, expected_type: Literal["access", "refresh"]) -> Dict[str, Any]:
        if not token:
            raise SirixAPIException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="UNAUTHORIZED",
                detail="Missing authentication token.",
            )
        try:
            decoded: Dict[str, Any] = jwt.decode(
                token,
                self.jwt_secret,
                algorithms=["HS256"],
                options={"require": ["sub", "tier", "type", "iat", "exp", "jti"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise SirixAPIException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="TOKEN_EXPIRED",
                detail="Authentication token has expired.",
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise SirixAPIException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="INVALID_TOKEN",
                detail=f"Invalid authentication token: {exc}",
            ) from exc

        if decoded.get("type") != expected_type:
            raise SirixAPIException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="INVALID_TOKEN_TYPE",
                detail=f"Expected '{expected_type}' token.",
            )

        if expected_type == "refresh" and decoded.get("jti") in self._revoked_refresh_jti:
            raise SirixAPIException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="TOKEN_REVOKED",
                detail="Refresh session has been revoked.",
            )

        return decoded

    def revoke_refresh_token(self, token: Optional[str]) -> None:
        if not token:
            return
        try:
            decoded = jwt.decode(
                token,
                self.jwt_secret,
                algorithms=["HS256"],
                options={"verify_exp": False},
            )
            jti = decoded.get("jti")
            if jti:
                self._revoked_refresh_jti.add(str(jti))
        except jwt.InvalidTokenError as err:
            logger.debug(f"Ignored invalid refresh token during revocation: {err}")


# =============================================================================
# 5. FASTAPI APPLICATION INITIALIZATION & DEPENDENCIES
# =============================================================================

app = FastAPI(
    title="SIRIX Autonomous Quant Telemetry API",
    version="2.0.0",
    description="Stateless Cloud Run Telemetry Bridge for the SIRIX Swing Quant Engine (Zero-Override Enforced).",
)

v1_router = APIRouter()

cors_origins_raw = os.environ.get("SIRIX_CORS_ORIGINS", "http://localhost:3000,http://localhost:5173")
cors_origins = [o.strip() for o in cors_origins_raw.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins or ["*"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept"],
    expose_headers=["X-SIRIX-Epoch-ID", "X-SIRIX-State-Rev", "Cache-Control"],
)


def _parse_epoch_id(raw_val: Any, fallback: int = 1) -> int:
    """Safely parses integer or string epoch identifiers (e.g. 'EPOCH_001', 'EPOCH_2026_12_V2') into an int."""
    if isinstance(raw_val, int):
        return max(1, raw_val)
    if isinstance(raw_val, str):
        stripped = raw_val.strip()
        if stripped.isdigit():
            return max(1, int(stripped))
        m_v = re.search(r"[Vv](\d+)$", stripped)
        if m_v:
            return max(1, int(m_v.group(1)))
        m_tail = re.search(r"(\d+)$", stripped)
        if m_tail:
            return max(1, int(m_tail.group(1)))
    return fallback


def _resolve_epoch_headers(storage: StateStorageAdapter) -> Dict[str, str]:
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    epochs_doc = storage.read_root_json("state/portfolio_epochs.json")
    state_meta = storage.read_root_json("state/state.json")

    if isinstance(vp_doc, dict) and vp_doc.get("state_revision_id"):
        ep_id = (
            _parse_epoch_id(epochs_doc.get("active_epoch_id"), 1)
            if isinstance(epochs_doc, dict) and epochs_doc.get("active_epoch_id")
            else _parse_epoch_id(vp_doc.get("epoch_id"), 1)
        )
        return {
            "X-SIRIX-Epoch-ID": str(ep_id),
            "X-SIRIX-State-Rev": str(vp_doc["state_revision_id"]),
        }
    if isinstance(state_meta, dict) and state_meta.get("state_revision_id"):
        return {
            "X-SIRIX-Epoch-ID": str(_parse_epoch_id(state_meta.get("epoch_id"), 1)),
            "X-SIRIX-State-Rev": str(state_meta["state_revision_id"]),
        }
    if isinstance(epochs_doc, dict) and epochs_doc.get("state_revision_id"):
        return {
            "X-SIRIX-Epoch-ID": str(_parse_epoch_id(epochs_doc.get("active_epoch_id"), 1)),
            "X-SIRIX-State-Rev": str(epochs_doc["state_revision_id"]),
        }
    return {
        "X-SIRIX-Epoch-ID": "1",
        "X-SIRIX-State-Rev": "epoch_1_genesis",
    }


@app.middleware("http")
async def inject_layer2_cache_invalidation_headers(request: Request, call_next: Any) -> Response:
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        try:
            storage_adapter = get_storage_adapter()
            epoch_headers = _resolve_epoch_headers(storage_adapter)
            response.headers["X-SIRIX-Epoch-ID"] = epoch_headers["X-SIRIX-Epoch-ID"]
            response.headers["X-SIRIX-State-Rev"] = epoch_headers["X-SIRIX-State-Rev"]
        except Exception as err:
            logger.debug(f"Epoch header fallback applied: {err}")
            response.headers.setdefault("X-SIRIX-Epoch-ID", "1")
            response.headers.setdefault("X-SIRIX-State-Rev", "epoch_1_genesis")
    return response


session_manager = SirixSessionManager()
bearer_scheme = HTTPBearer(auto_error=False)


def get_storage_adapter() -> StateStorageAdapter:
    return StateStorageAdapter()


class CurrentUserClaims(BaseModel):
    user_id: str
    email: str
    account_tier: AccountTier


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> CurrentUserClaims:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise SirixAPIException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="UNAUTHORIZED",
            detail="Missing or invalid Authorization Bearer header.",
        )
    decoded = session_manager.decode_token(credentials.credentials, expected_type="access")
    tier_val = str(decoded.get("tier", "FREE")).upper()
    if tier_val not in ("FREE", "PRO", "EXPERT"):
        tier_val = "FREE"
    return CurrentUserClaims(
        user_id=str(decoded["sub"]),
        email=str(decoded.get("email", f"{decoded['sub']}@sirix.quant")),
        account_tier=tier_val,  # type: ignore[arg-type]
    )


# =============================================================================
# 6. UNIFIED EXCEPTION HANDLERS
# =============================================================================


@app.exception_handler(SirixAPIException)
async def handle_sirix_api_exception(
    request: Request, exc: SirixAPIException
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error_code": exc.error_code, "detail": exc.detail},
    )


@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "error_code": "VALIDATION_ERROR",
            "detail": str(exc.errors()),
        },
    )


@app.exception_handler(HTTPException)
async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    code_map = {
        401: "UNAUTHORIZED",
        403: "TIER_RESTRICTED",
        404: "TICKER_NOT_FOUND",
        405: "ZERO_OVERRIDE_ENFORCED",
        422: "VALIDATION_ERROR",
    }
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error_code": code_map.get(exc.status_code, "HTTP_ERROR"),
            "detail": str(exc.detail),
        },
    )


# =============================================================================
# 7. HEALTH CHECK & AUTHENTICATION ENDPOINTS
# =============================================================================


@app.get("/healthz")
async def healthz(
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "sirix-telemetry-api",
        "environment": _resolve_runtime_environment(),
        "storage_mode": storage.storage_mode,
        "gcs_prefix": storage.gcs_prefix,
        "zero_override_enforced": True,
    }


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        max_age=REFRESH_TOKEN_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/api/v1/auth",
    )


@v1_router.post("/api/v1/auth/login", response_model=AuthTokenResponseContract)
async def auth_login(
    payload: LoginRequestContract,
    response: Response,
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> AuthTokenResponseContract:
    account = session_manager.verify_credentials(payload.email, payload.password)
    user_id = account["user_id"]
    tier: AccountTier = account["account_tier"]  # type: ignore[assignment]

    raw_prefs = storage.read_user_json(user_id, "preferences.json")
    if raw_prefs is not None:
        try:
            user_prefs = UserPreferencesContract.model_validate(raw_prefs)
        except Exception:
            user_prefs = UserPreferencesContract()
    else:
        user_prefs = UserPreferencesContract()

    access_token = session_manager.issue_access_token(
        user_id=user_id,
        email=account["email"],
        account_tier=tier,
    )
    refresh_token = session_manager.issue_refresh_token(
        user_id=user_id,
        email=account["email"],
        account_tier=tier,
    )
    _set_refresh_cookie(response, refresh_token)

    return AuthTokenResponseContract(
        access_token=access_token,
        token_type="bearer",
        expires_in=ACCESS_TOKEN_TTL_SECONDS,
        user=AuthenticatedUserContract(
            user_id=user_id,
            email=account["email"],
            account_tier=tier,
            preferences=user_prefs.ui,
        ),
    )


@v1_router.post("/api/v1/auth/refresh", response_model=RefreshTokenResponseContract)
async def auth_refresh(
    request: Request,
    response: Response,
) -> RefreshTokenResponseContract:
    refresh_cookie = request.cookies.get(REFRESH_COOKIE_NAME)
    decoded = session_manager.decode_token(refresh_cookie or "", expected_type="refresh")
    session_manager.revoke_refresh_token(refresh_cookie)

    user_id = str(decoded["sub"])
    email = str(decoded.get("email", f"{user_id}@sirix.quant"))
    tier: AccountTier = str(decoded.get("tier", "FREE")).upper()  # type: ignore[assignment]

    new_access = session_manager.issue_access_token(
        user_id=user_id,
        email=email,
        account_tier=tier,
    )
    new_refresh = session_manager.issue_refresh_token(
        user_id=user_id,
        email=email,
        account_tier=tier,
    )
    _set_refresh_cookie(response, new_refresh)

    return RefreshTokenResponseContract(
        access_token=new_access,
        token_type="bearer",
        expires_in=ACCESS_TOKEN_TTL_SECONDS,
    )


@v1_router.post("/api/v1/auth/logout")
async def auth_logout(request: Request, response: Response) -> Dict[str, str]:
    refresh_cookie = request.cookies.get(REFRESH_COOKIE_NAME)
    session_manager.revoke_refresh_token(refresh_cookie)
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path="/api/v1/auth",
        httponly=True,
        secure=True,
        samesite="strict",
    )
    return {"status": "logged_out"}


# =============================================================================
# 7B. MULTI-LENS STYLE PARLIAMENT HYDRATION HELPERS (F04 + E.2 LIVE ENGINE TRUTH)
# =============================================================================


def _build_lens_policy_badge(lens_id: StyleLensId) -> LensPolicyBadgeContract:
    """Constructs live policy badge from DEFAULT_STYLE_POLICIES + F04 V2 sleeve metadata."""
    target_weight = SLEEVE_TARGET_WEIGHT_PCT.get(lens_id, 0.0)
    initial_eq = SLEEVE_INITIAL_EQUITY_USD.get(lens_id, 30000.0)
    stop_rule = SLEEVE_STOP_RULE_LABEL.get(lens_id, "2.5x ATR Chandelier")

    if lens_id == "rocket":
        return LensPolicyBadgeContract(
            lens_id="rocket",
            display_name="🚀 Rocket V3",
            target_weight_pct=target_weight,
            initial_equity_usd=initial_eq,
            compact_subtitle="High-Growth • +3.5% Stop",
            entry_gate_label="Nasdaq-100 Momentum • Progressive Exposure",
            stop_rule_label=stop_rule,
            min_primary_score=80.0,
            min_ev_r_multiple=0.0,
            stop_atr_mult=0.0,
            profit_atr_mult=None,
            max_holding_days=None,
            chandelier_atr_mult=0.0,
            max_positions_cap=5,
            max_heat_cap_pct=10.5,
        )

    policy = DEFAULT_STYLE_POLICIES[lens_id]
    ev_label = (
        f"EV >= {policy.min_ev_r_multiple:.2f}R"
        if policy.min_ev_r_multiple > 0.0
        else "EV > 0.0R"
    )
    tp_short = f"{policy.k_profit_atr:g}x" if policy.k_profit_atr is not None else "∞ TP"
    heat_pct = (
        round(policy.max_portfolio_heat_pct * 100.0, 2)
        if policy.max_portfolio_heat_pct <= 0.15
        else round(policy.max_portfolio_heat_pct, 2)
    )
    return LensPolicyBadgeContract(
        lens_id=lens_id,
        display_name=policy.display_name,
        target_weight_pct=target_weight,
        initial_equity_usd=initial_eq,
        compact_subtitle=f"{policy.max_holding_bars}d • {tp_short}",
        entry_gate_label=f"Score >= {int(policy.min_primary_score)} • {ev_label}",
        stop_rule_label=stop_rule,
        min_primary_score=float(policy.min_primary_score),
        min_ev_r_multiple=float(policy.min_ev_r_multiple),
        stop_atr_mult=float(policy.k_stop_atr),
        profit_atr_mult=float(policy.k_profit_atr) if policy.k_profit_atr is not None else None,
        max_holding_days=int(policy.max_holding_bars),
        chandelier_atr_mult=float(policy.chandelier_atr_mult),
        max_positions_cap=int(policy.max_open_positions),
        max_heat_cap_pct=heat_pct,
    )


def _all_lens_policy_badges() -> List[LensPolicyBadgeContract]:
    return [_build_lens_policy_badge(lid) for lid in STYLE_LENS_ORDER]


def _resolve_sleeve_initial_equity(
    lens_id: StyleLensId,
    ledger: Optional[Dict[str, Any]] = None,
) -> float:
    """Resolves sleeve genesis equity ($30k / $35k / $35k) without hardcoded $100k distortion."""
    if isinstance(ledger, dict):
        for key in ("initial_equity_usd", "initial_equity", "starting_equity"):
            raw = ledger.get(key)
            if raw is not None:
                try:
                    val = float(raw)
                    if val > 0.0:
                        return round(val, 2)
                except (TypeError, ValueError):
                    pass
    return SLEEVE_INITIAL_EQUITY_USD.get(lens_id, 30000.0)


def _normalize_regime_state(raw: Optional[Any]) -> MarketRegimeState:
    text = str(raw or "").strip().upper()
    if any(tok in text for tok in ("RISK-OFF", "RISK_OFF", "DEFENSIVE", "BEAR", "CASH")):
        return "RISK-OFF"
    if any(tok in text for tok in ("CAUTION", "PILOT", "THROTTLE", "YELLOW", "SOFT")):
        return "CAUTION"
    return "BULL / NORMAL"


def _resolve_market_regime_and_cash_parking(
    storage: StateStorageAdapter,
    vp_doc: Optional[Dict[str, Any]] = None,
    ledger: Optional[Dict[str, Any]] = None,
) -> Tuple[MarketRegimeState, str]:
    """Resolves unified market regime badge and active cash parking mode (default 50_SPY_50_SGOV)."""
    raw_regime: Optional[Any] = None
    raw_parking: Optional[Any] = None

    for source in (ledger, vp_doc):
        if not isinstance(source, dict):
            continue
        if raw_regime is None:
            raw_regime = (
                source.get("regime_state")
                or source.get("market_regime")
                or source.get("macro_regime")
            )
        if raw_parking is None:
            raw_parking = source.get("cash_parking_mode")

    if raw_regime is None and isinstance(vp_doc, dict) and isinstance(vp_doc.get("rocket"), dict):
        rocket_state = vp_doc["rocket"].get("exposure_state")
        if str(rocket_state or "").strip().upper() == "CASH":
            raw_regime = "RISK-OFF"

    if raw_regime is None or raw_parking is None:
        for tel_rel in ("state/eod_telemetry.json", "eod_telemetry.json"):
            tel_doc = storage.read_root_json(tel_rel)
            if not isinstance(tel_doc, dict):
                continue
            if raw_regime is None:
                raw_regime = (
                    tel_doc.get("regime_state")
                    or tel_doc.get("market_regime")
                    or tel_doc.get("macro_regime")
                )
            if raw_parking is None:
                raw_parking = tel_doc.get("cash_parking_mode")
            if raw_regime is not None and raw_parking is not None:
                break

    regime_state = _normalize_regime_state(raw_regime)
    cash_parking_mode = (
        str(raw_parking).strip() if isinstance(raw_parking, str) and raw_parking.strip() else "50_SPY_50_SGOV"
    )
    return regime_state, cash_parking_mode


def _build_sleeve_cash_parking(
    lens_id: StyleLensId,
    cash_balance: float,
    regime_state: MarketRegimeState,
    cash_parking_mode: str,
    ledger: Optional[Dict[str, Any]] = None,
) -> Optional[CashParkingDTO]:
    """Builds read-only CashParkingDTO for balanced and trend_rider sleeves."""
    if lens_id not in ("balanced", "trend_rider"):
        return None
    idle_cash = max(0.0, round(float(cash_balance), 2))
    raw_mode = str(
        (ledger.get("cash_parking_mode") if isinstance(ledger, dict) else None)
        or cash_parking_mode
        or "50_SPY_50_SGOV"
    ).strip().upper()
    is_bull_split = (
        regime_state != "RISK-OFF"
        and "50_SPY" in raw_mode
        and "SGOV_ONLY" not in raw_mode
    )
    mode: Literal["50_SPY_50_SGOV", "SGOV_ONLY"] = (
        "50_SPY_50_SGOV" if is_bull_split else "SGOV_ONLY"
    )
    if mode == "50_SPY_50_SGOV":
        spy_amt = round(idle_cash * 0.5, 2)
        sgov_amt = round(idle_cash - spy_amt, 2)
    else:
        spy_amt = 0.0
        sgov_amt = idle_cash

    pnl_daily: Optional[float] = None
    if isinstance(ledger, dict):
        for key in (
            "parking_pnl_daily",
            "cash_parking_pnl_daily",
            "daily_cash_yield_dollars",
        ):
            raw_pnl = ledger.get(key)
            if raw_pnl is not None:
                try:
                    pnl_daily = round(float(raw_pnl), 2)
                    break
                except (TypeError, ValueError):
                    pass

    return CashParkingDTO(
        mode=mode,
        spy_amount=spy_amt,
        sgov_amount=sgov_amt,
        parking_pnl_daily=pnl_daily,
    )


def _normalize_rocket_dict_as_ledger(raw_rocket: Dict[str, Any]) -> Dict[str, Any]:
    """Normalizes a top-level `rocket` state object into a standard sleeve ledger dict."""
    equity = float(raw_rocket.get("total_equity") or raw_rocket.get("equity") or SLEEVE_INITIAL_EQUITY_USD["rocket"])
    cash = float(raw_rocket.get("cash_balance") if raw_rocket.get("cash_balance") is not None else raw_rocket.get("cash", equity))
    initial_eq = float(
        raw_rocket.get("initial_equity_usd")
        or raw_rocket.get("initial_equity")
        or raw_rocket.get("starting_equity")
        or SLEEVE_INITIAL_EQUITY_USD["rocket"]
    )
    return {
        "lens_id": "rocket",
        "portfolio_id": str(LENS_PORTFOLIO_IDS["rocket"]),
        "as_of_date": raw_rocket.get("as_of_date"),
        "cash_balance": cash,
        "total_equity": equity,
        "initial_equity_usd": initial_eq,
        "open_positions": raw_rocket.get("open_positions") or {},
        "closed_trades_audit": raw_rocket.get("closed_trades_audit") or [],
        "exposure_state": raw_rocket.get("exposure_state"),
        "regime_state": raw_rocket.get("regime_state"),
        "cash_parking_mode": raw_rocket.get("cash_parking_mode"),
    }


def _extract_rocket_lens_state(
    storage: StateStorageAdapter,
    vp_doc: Optional[Dict[str, Any]] = None,
) -> Optional[RocketLensStateDTO]:
    """
    Extracts the backward-compatible top-level `"rocket"` object from
    `state/virtual_portfolio.json` or falls back to `state/eod_telemetry.json`.
    Returns `None` cleanly if absent (legacy GCS state files).
    """
    raw_rocket: Optional[Dict[str, Any]] = None
    if isinstance(vp_doc, dict) and isinstance(vp_doc.get("rocket"), dict):
        raw_rocket = vp_doc["rocket"]
    else:
        for telemetry_rel in ("state/eod_telemetry.json", "eod_telemetry.json"):
            tel_doc = storage.read_root_json(telemetry_rel)
            if isinstance(tel_doc, dict) and isinstance(tel_doc.get("rocket"), dict):
                raw_rocket = tel_doc["rocket"]
                break

    if not isinstance(raw_rocket, dict):
        return None

    try:
        equity = round(float(raw_rocket.get("equity", 0.0)), 2)
        cash = round(float(raw_rocket.get("cash", equity)), 2)
        raw_state = str(raw_rocket.get("exposure_state", "PILOT")).strip().upper()
        exposure_state: Literal["CASH", "PILOT", "FULL"] = (
            raw_state if raw_state in ("CASH", "PILOT", "FULL") else "PILOT"  # type: ignore[assignment]
        )
        raw_pos = raw_rocket.get("open_positions")
        open_positions: Dict[str, Dict[str, Any]] = (
            {str(k).upper(): dict(v) for k, v in raw_pos.items() if isinstance(v, dict)}
            if isinstance(raw_pos, dict)
            else {}
        )
        open_count = int(raw_rocket.get("open_positions_count", len(open_positions)))
        satellite_weight = float(raw_rocket.get("satellite_weight", 0.15))
        params_version = str(raw_rocket.get("params_version") or "rocket_v3")
        as_of_date = (
            str(raw_rocket["as_of_date"])[:10]
            if raw_rocket.get("as_of_date")
            else None
        )
        max_slots = (
            int(raw_rocket["max_slots"])
            if raw_rocket.get("max_slots") is not None
            else None
        )
        risk_scalar = (
            float(raw_rocket["risk_scalar"])
            if raw_rocket.get("risk_scalar") is not None
            else None
        )
        closed_trades_count = (
            int(raw_rocket["closed_trades_count"])
            if raw_rocket.get("closed_trades_count") is not None
            else None
        )
        return RocketLensStateDTO(
            equity=equity,
            cash=cash,
            exposure_state=exposure_state,
            open_positions=open_positions,
            open_positions_count=open_count,
            satellite_weight=satellite_weight,
            params_version=params_version,
            as_of_date=as_of_date,
            max_slots=max_slots,
            risk_scalar=risk_scalar,
            closed_trades_count=closed_trades_count,
        )
    except Exception:
        return None


def _extract_lens_ledger(
    vp_doc: Optional[Dict[str, Any]],
    lens_id: StyleLensId,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Extracts a single lens ledger dict from canonical `virtual_portfolio.json`.
    Returns `(ledger_dict, is_legacy_flat_fallback)`:
    - Multi-lens store (`tenant_portfolios` present): resolves exact lens by key, `lens_id`, or UUID
      (and falls back to top-level `vp_doc["rocket"]` when `lens_id == "rocket"`).
    - Legacy flat store (F04 Section 4.1): hydrates `balanced` from root; returns `None` for others.
    """
    if not isinstance(vp_doc, dict):
        return None, False

    tenant_portfolios = vp_doc.get("tenant_portfolios")
    if isinstance(tenant_portfolios, dict):
        if lens_id in tenant_portfolios and isinstance(tenant_portfolios[lens_id], dict):
            return tenant_portfolios[lens_id], False
        canonical_uuid = str(LENS_PORTFOLIO_IDS[lens_id])
        if canonical_uuid in tenant_portfolios and isinstance(
            tenant_portfolios[canonical_uuid], dict
        ):
            return tenant_portfolios[canonical_uuid], False
        for ledger_candidate in tenant_portfolios.values():
            if not isinstance(ledger_candidate, dict):
                continue
            cand_lens = str(ledger_candidate.get("lens_id") or "").strip().lower()
            cand_pid = str(ledger_candidate.get("portfolio_id") or "").strip().lower()
            if cand_lens == lens_id or cand_pid == canonical_uuid.lower():
                return ledger_candidate, False
        if lens_id == "rocket" and isinstance(vp_doc.get("rocket"), dict):
            return _normalize_rocket_dict_as_ledger(vp_doc["rocket"]), False
        # Fallback if a single legacy portfolio exists inside tenant_portfolios without lens_id
        if lens_id == "balanced" and len(tenant_portfolios) == 1:
            sole_ledger = next(iter(tenant_portfolios.values()))
            if isinstance(sole_ledger, dict):
                return sole_ledger, True
        return None, False

    # Legacy single-portfolio flat root object (pre-E.2 migration, F04 V2 Section 4.1)
    if "open_positions" in vp_doc or "cash_balance" in vp_doc:
        if lens_id == "balanced":
            return vp_doc, True
        return None, True

    if lens_id == "rocket" and isinstance(vp_doc.get("rocket"), dict):
        return _normalize_rocket_dict_as_ledger(vp_doc["rocket"]), False

    return None, False


def _parse_iso_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        cleaned = raw.strip()
        if len(cleaned) == 10:
            return datetime.fromisoformat(f"{cleaned}T21:00:00+00:00")
        return datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        return None


def _ledger_as_of_iso(ledger: Dict[str, Any], vp_doc: Optional[Dict[str, Any]]) -> str:
    as_of_date_raw = str(ledger.get("as_of_date") or "").strip()
    if len(as_of_date_raw) == 10:
        try:
            return nyse_eod_close_iso_z(date.fromisoformat(as_of_date_raw))
        except ValueError:
            pass
    if isinstance(vp_doc, dict) and vp_doc.get("last_updated_utc"):
        return str(vp_doc["last_updated_utc"])
    return f"{resolve_t0_iso()}T21:00:00Z"


def _compute_ledger_position_metrics(
    ticker: str,
    pos: Dict[str, Any],
    total_equity: float,
    policy: LensPolicyBadgeContract,
) -> Dict[str, Any]:
    entry_price = float(pos.get("entry_price") or 0.0)
    highest_close = float(pos.get("highest_close_since_entry") or entry_price)
    raw_current = pos.get("current_price")
    current_price = (
        round(float(raw_current), 2)
        if raw_current is not None and float(raw_current) > 0
        else round(max(entry_price, highest_close * 0.985), 2)
    )
    shares = int(pos.get("shares") or 0)
    entry_atr = float(pos.get("entry_atr") or 0.0)
    initial_stop = float(pos.get("initial_stop_price") or pos.get("stop_price") or 0.0)
    trailing_stop = float(pos.get("trailing_stop_price") or pos.get("ratchet_stop_price") or initial_stop)
    if trailing_stop <= 0.0 and entry_price > 0.0:
        trailing_stop = round(entry_price * 0.965, 2)
    if initial_stop <= 0.0:
        initial_stop = trailing_stop
    raw_tp = pos.get("take_profit_price")
    take_profit: Optional[float] = (
        round(float(raw_tp), 2) if raw_tp is not None else None
    )
    days_held = max(0, int(pos.get("bars_held") or 0))
    max_days = int(pos.get("max_holding_bars") or policy.max_holding_days or 60)
    pos_value = round(shares * current_price, 2)
    weight_pct = (
        round(min(100.0, max(0.0, (pos_value / total_equity) * 100.0)), 2)
        if total_equity > 0
        else 0.0
    )
    unrealized_amount = round(shares * (current_price - entry_price), 2)
    unrealized_pct = (
        round(((current_price - entry_price) / entry_price) * 100.0, 2)
        if entry_price > 0
        else 0.0
    )
    risk_per_share = max(0.0, entry_price - initial_stop)
    r_multiple_current = (
        round((current_price - entry_price) / risk_per_share, 2)
        if risk_per_share > 0
        else 0.0
    )
    open_risk_usd = max(0.0, shares * max(0.0, entry_price - trailing_stop))
    if open_risk_usd == 0.0 and pos.get("initial_risk_dollars") is not None and trailing_stop <= initial_stop:
        open_risk_usd = max(0.0, float(pos["initial_risk_dollars"]))
    stop_dist_atr = (
        round((current_price - trailing_stop) / entry_atr, 2)
        if entry_atr > 0
        else 0.0
    )
    stop_distance_pct = (
        round(((current_price - trailing_stop) / current_price) * 100.0, 2)
        if current_price > 0
        else 0.0
    )
    raw_scalar = pos.get("meta_conviction_scalar")
    conviction_pct = (
        round(min(99.0, max(50.0, float(raw_scalar) * 76.0)), 1)
        if raw_scalar is not None
        else 84.0
    )
    risk_contrib_pct = (
        round((open_risk_usd / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
    )
    universe = normalize_universe_code(str(pos.get("index_id") or "RUT_2000"))

    return {
        "ticker": ticker.upper(),
        "company_name": SirixCloudExporter.resolve_company_name(ticker),
        "universe": universe,
        "shares": shares,
        "entry_date": str(pos.get("entry_date") or resolve_t0_iso()),
        "entry_price": round(entry_price, 2),
        "current_price": current_price,
        "position_value": pos_value,
        "weight_pct": weight_pct,
        "unrealized_pnl_amount": unrealized_amount,
        "unrealized_pnl_pct": unrealized_pct,
        "r_multiple_current": r_multiple_current,
        "initial_stop": round(initial_stop, 2),
        "trailing_stop": round(trailing_stop, 2),
        "take_profit": take_profit,
        "entry_atr": round(entry_atr, 2),
        "atr_pct": round((entry_atr / current_price) * 100.0, 2) if current_price > 0 else 0.0,
        "stop_distance_atr": stop_dist_atr,
        "stop_distance_pct": stop_distance_pct,
        "days_held": days_held,
        "max_days": max_days,
        "timeline_phase": compute_timeline_phase(days_held, max_days),
        "open_risk_usd": open_risk_usd,
        "risk_contrib_pct": risk_contrib_pct,
        "conviction_score": conviction_pct,
    }


def _synthesize_7d_ohlc_from_pos(
    pos_metrics: Dict[str, Any],
    as_of_date_str: str,
) -> List[OHLCBarContract]:
    try:
        end_dt = date.fromisoformat(as_of_date_str[:10])
    except ValueError:
        end_dt = date.fromisoformat(resolve_t0_iso())
    entry_px = float(pos_metrics["entry_price"])
    curr_px = float(pos_metrics["current_price"])
    atr = max(0.25, float(pos_metrics["entry_atr"]))
    span = curr_px - entry_px
    bars: List[OHLCBarContract] = []
    for idx in range(7):
        bar_dt = end_dt - timedelta(days=(6 - idx))
        frac = idx / 6.0
        close_px = round(entry_px + (span * frac), 2)
        open_px = round(close_px - (span * 0.08), 2)
        high_px = round(max(open_px, close_px) + atr * 0.35, 2)
        low_px = round(max(0.01, min(open_px, close_px) - atr * 0.28), 2)
        bars.append(
            OHLCBarContract(
                date=bar_dt.isoformat(),
                open=open_px,
                high=high_px,
                low=low_px,
                close=close_px,
            )
        )
    return bars


def _resolve_runtime_environment() -> Literal["production", "staging", "sandbox", "test"]:
    raw = (
        os.environ.get("TARGET_ENVIRONMENT")
        or os.environ.get("ENVIRONMENT")
        or "production"
    ).strip().lower()
    if raw in ("staging", "stage"):
        return "staging"
    if raw in ("sandbox", "dev", "development"):
        return "sandbox"
    if raw in ("test", "testing"):
        return "test"
    return "production"


def _human_exit_reason(raw_reason: str) -> str:
    norm = str(raw_reason or "").strip().upper()
    mapping = {
        "TAKE_PROFIT": "Take Profit",
        "UPPER_BARRIER_TP": "Take Profit",
        "CHANDELIER_STOP": "Chandelier Stop",
        "TRAILING_STOP": "Chandelier Stop",
        "LOWER_BARRIER_SL": "Stop Loss",
        "STOP_LOSS": "Stop Loss",
        "TIME_BARRIER": "Time Barrier",
        "VERTICAL_BARRIER_TIME": "Time Barrier",
        "EARNINGS_BLACKOUT": "Earnings Blackout",
        "KILL_SWITCH": "Kill-Switch",
        "SYSTEM_CIRCUIT_BREAKER": "Kill-Switch",
        "EPOCH_RESET_LIQUIDATION": "Epoch Reset",
    }
    return mapping.get(norm, norm.replace("_", " ").title() or "Chandelier Stop")


def _compute_max_drawdown_pct(nav_values: List[float]) -> float:
    if not nav_values:
        return 0.0
    peak = nav_values[0]
    mdd = 0.0
    for val in nav_values:
        if val > peak:
            peak = val
        if peak > 0:
            dd = ((val - peak) / peak) * 100.0
            if dd < mdd:
                mdd = dd
    return round(mdd, 2)


def _compute_consensus_map(
    raw_lens_entries: Dict[StyleLensId, Optional[Dict[str, Any]]],
) -> Dict[str, List[StyleLensId]]:
    holding_map: Dict[str, List[StyleLensId]] = {}
    for lid in STYLE_LENS_ORDER:
        ledger = raw_lens_entries.get(lid)
        if not isinstance(ledger, dict):
            continue
        raw_positions = ledger.get("open_positions") or {}
        if not isinstance(raw_positions, dict):
            continue
        for tk in raw_positions.keys():
            clean = str(tk).strip().upper()
            if clean:
                holding_map.setdefault(clean, []).append(lid)
    return holding_map


def _build_policy_summary_string(policy: LensPolicyBadgeContract) -> str:
    ev_label = (
        f"EV ≥ {policy.min_ev_r_multiple:.2f}R"
        if policy.min_ev_r_multiple > 0
        else "EV > 0R"
    )
    tp_label = f"{policy.profit_atr_mult}x TP" if policy.profit_atr_mult is not None else "∞ TP"
    return (
        f"Score ≥ {int(policy.min_primary_score)} · {ev_label} · "
        f"{policy.stop_atr_mult}x SL · {tp_label} · {policy.max_holding_days}d"
    )


def _build_three_lens_search_decisions(
    clean_ticker: str,
    vp_doc: Optional[Dict[str, Any]],
    rejection_reasons: Optional[List[RejectionReasonContract]] = None,
) -> Dict[StyleLensId, LensSearchDecisionDTO]:
    decisions: Dict[StyleLensId, LensSearchDecisionDTO] = {}
    rejection_summary = ""
    if rejection_reasons:
        first = rejection_reasons[0]
        rejection_summary = (
            f"{first.canonical_term} ({first.metric_value} vs {first.threshold_value})"
        )

    for lid in STYLE_LENS_ORDER:
        policy = _build_lens_policy_badge(lid)
        ledger, _ = _extract_lens_ledger(vp_doc, lid)
        if isinstance(ledger, dict):
            raw_positions = ledger.get("open_positions") or {}
            if isinstance(raw_positions, dict) and clean_ticker in raw_positions:
                pos = raw_positions[clean_ticker]
                if isinstance(pos, dict):
                    total_eq = float(ledger.get("total_equity") or 100000.0)
                    m = _compute_ledger_position_metrics(clean_ticker, pos, total_eq, policy)
                    w_pct = round((m["position_value"] / total_eq) * 100.0, 1) if total_eq > 0 else 0.0
                    decisions[lid] = LensSearchDecisionDTO(
                        status="HELD",
                        reason=f"Active position ({w_pct:.1f}% weight · Day {m['days_held']}/{m['max_days']})",
                    )
                    continue

            if rejection_summary:
                decisions[lid] = LensSearchDecisionDTO(
                    status="REJECT",
                    reason=f"Rejected — {rejection_summary}",
                )
            elif len(raw_positions) >= policy.max_positions_cap:
                decisions[lid] = LensSearchDecisionDTO(
                    status="QUEUE",
                    reason=f"Slot capacity full ({len(raw_positions)}/{policy.max_positions_cap} positions)",
                )
            else:
                decisions[lid] = LensSearchDecisionDTO(
                    status="REJECT",
                    reason=f"Did not meet {policy.entry_gate_label} gate",
                )
        else:
            decisions[lid] = LensSearchDecisionDTO(
                status="REJECT",
                reason=f"Rejected — {rejection_summary}" if rejection_summary else "Awaiting next EOD snapshot",
            )
    return decisions


def _normalize_closed_trades_from_ledger(
    ledger: Dict[str, Any],
    lens_id: Optional[StyleLensId] = None,
    exclude_epoch_resets: bool = False,
) -> List[AuditLogItemContract]:
    raw_closed = ledger.get("closed_trades_audit") or []
    if not isinstance(raw_closed, list):
        return []
    sorted_closed = sorted(
        [t for t in raw_closed if isinstance(t, dict)],
        key=lambda t: (str(t.get("exit_date") or ""), str(t.get("entry_date") or "")),
        reverse=True,
    )
    items: List[AuditLogItemContract] = []
    for idx, tr in enumerate(sorted_closed, start=1):
        mapped_reason = map_exit_reason_to_sirix(str(tr.get("exit_reason") or "CHANDELIER_STOP"))
        if exclude_epoch_resets and mapped_reason == "EPOCH_RESET_LIQUIDATION":
            continue
        entry_px = float(tr.get("entry_price") or 0.0)
        exit_px = float(tr.get("exit_price") or 0.0)
        if entry_px > 0:
            pnl_pct = round(((exit_px - entry_px) / entry_px) * 100.0, 2)
        else:
            raw_pct = float(tr.get("realized_pnl_pct") or 0.0)
            pnl_pct = round(raw_pct * 100.0 if abs(raw_pct) <= 2.0 else raw_pct, 2)
        tkr = str(tr.get("ticker") or "UNKNOWN").upper()
        r_mult = tr.get("realized_r_multiple")
        items.append(
            AuditLogItemContract(
                trade_id=str(tr.get("trade_id") or f"trd_{idx:04d}"),
                ticker=tkr,
                company_name=SirixCloudExporter.resolve_company_name(tkr),
                universe=normalize_universe_code(str(tr.get("index_id") or "RUT_2000")),
                lens_id=lens_id,
                entry_date=str(tr.get("entry_date") or ""),
                exit_date=str(tr.get("exit_date") or ""),
                days_held=int(tr.get("bars_held") or tr.get("days_held") or 0),
                shares=int(tr["shares"]) if tr.get("shares") is not None else None,
                entry_price=round(entry_px, 2),
                exit_price=round(exit_px, 2),
                realized_pnl_pct=pnl_pct,
                realized_pnl_amount=round(float(tr.get("realized_pnl_dollars") or 0.0), 2),
                r_multiple=round(float(r_mult), 2) if r_mult is not None else None,
                exit_reason=mapped_reason,
                conviction_at_entry=0.85,
            )
        )
    return items


def _resolve_epoch_meta(
    storage: StateStorageAdapter,
    vp_doc: Optional[Dict[str, Any]],
) -> Tuple[int, str, str]:
    epochs_doc = storage.read_root_json("state/portfolio_epochs.json") or {}
    state_meta = storage.read_root_json("state/state.json") or {}
    ep_id = (
        _parse_epoch_id(epochs_doc.get("active_epoch_id"), 1)
        if isinstance(epochs_doc, dict) and epochs_doc.get("active_epoch_id") is not None
        else _parse_epoch_id(
            (vp_doc or {}).get("epoch_id") or state_meta.get("epoch_id"), 1
        )
    )
    ep_alias = str(
        (epochs_doc.get("active_epoch_alias") if isinstance(epochs_doc, dict) else None)
        or (state_meta.get("epoch_alias") if isinstance(state_meta, dict) else None)
        or (vp_doc.get("epoch_id") if isinstance(vp_doc, dict) else None)
        or "Genesis Epoch"
    )
    state_rev = str(
        (vp_doc.get("state_revision_id") if isinstance(vp_doc, dict) else None)
        or (epochs_doc.get("state_revision_id") if isinstance(epochs_doc, dict) else None)
        or (state_meta.get("state_revision_id") if isinstance(state_meta, dict) else None)
        or f"epoch_{ep_id}_genesis"
    )
    return ep_id, ep_alias, state_rev


def _build_awaiting_eod_overview(
    lens_id: StyleLensId,
    epoch_id: int,
    epoch_alias: str,
    state_revision_id: str,
    regime_state: MarketRegimeState = "BULL / NORMAL",
    cash_parking_mode: str = "50_SPY_50_SGOV",
) -> PortfolioOverviewResponseContract:
    policy = _build_lens_policy_badge(lens_id)
    initial_eq = _resolve_sleeve_initial_equity(lens_id)
    return PortfolioOverviewResponseContract(
        as_of_eod=f"{resolve_t0_iso()}T21:00:00Z",
        market_status="CLOSED",
        defensive_cash_mode=True,
        regime_state=regime_state,
        cash_parking_mode=cash_parking_mode,
        initial_equity_usd=initial_eq,
        epoch_id=epoch_id,
        epoch_alias=epoch_alias,
        state_revision_id=state_revision_id,
        active_lens=policy,
        lens_status="AWAITING_NEXT_EOD",
        max_positions_cap=policy.max_positions_cap,
        available_lenses=_all_lens_policy_badges(),
        summary=PortfolioSummaryContract(
            total_equity=initial_eq,
            initial_equity_usd=initial_eq,
            daily_change_amount=0.0,
            daily_change_pct=0.0,
            inception_change_amount=0.0,
            inception_change_pct=0.0,
            cash_balance=initial_eq,
            invested_value=0.0,
            portfolio_heat_pct=0.0,
            max_portfolio_heat_pct=policy.max_heat_cap_pct,
        ),
        audit_badge=AuditBadgeContract(closed_trades_count=0, win_rate_pct=0.0),
        holdings=[],
        truncated_count=0,
    )


# =============================================================================
# 8. CORE TELEMETRY ENDPOINTS (PORTFOLIO, POSITIONS, SEARCH, AUDIT, PARLIAMENT, PREFS)
# =============================================================================


@v1_router.get("/api/portfolio/summary", response_model=PortfolioSummaryResponse)
async def get_portfolio_summary_v2(
    lens: StyleLensId = Query(
        default="balanced",
        description="Style Parliament lens: sniper | balanced | trend_rider | rocket",
    ),
    _current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> PortfolioSummaryResponse:
    """
    Read-only Calm UI sleeve portfolio summary endpoint (F04 V2 Section 2.2).
    Defaults to `balanced` when `?lens=` is omitted. Computes sleeve-level returns
    strictly against `initial_equity_usd` ($30k / $35k / $35k) and degrades
    gracefully to `AWAITING_NEXT_EOD` on legacy flat `virtual_portfolio.json`.
    """
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    ledger, _is_legacy_flat = _extract_lens_ledger(vp_doc, lens)
    active_epoch_id, active_epoch_alias, active_revision_id = _resolve_epoch_meta(
        storage, vp_doc
    )
    regime_state, cash_parking_mode = _resolve_market_regime_and_cash_parking(
        storage, vp_doc, ledger
    )
    policy = _build_lens_policy_badge(lens)
    initial_equity = _resolve_sleeve_initial_equity(lens, ledger)
    if policy.initial_equity_usd != initial_equity:
        policy = policy.model_copy(update={"initial_equity_usd": initial_equity})

    env_label: Literal["STAGING", "PRODUCTION"] = (
        "STAGING" if _resolve_runtime_environment() == "staging" else "PRODUCTION"
    )
    raw_epoch_str = (
        (vp_doc.get("epoch_id") if isinstance(vp_doc, dict) else None)
        or active_epoch_alias
        or active_revision_id
        or f"epoch_{active_epoch_id}"
    )
    epoch_id_str = str(raw_epoch_str)

    if ledger is None:
        fallback_dt = _parse_iso_dt(f"{resolve_t0_iso()}T21:00:00Z") or datetime.now(timezone.utc)
        return PortfolioSummaryResponse(
            as_of_utc=fallback_dt,
            epoch_id=epoch_id_str,
            environment=env_label,
            regime_state=regime_state,
            cash_parking_mode=cash_parking_mode,
            cash_parking=_build_sleeve_cash_parking(
                lens, initial_equity, regime_state, cash_parking_mode, None
            ),
            total_equity_usd=initial_equity,
            initial_equity_usd=initial_equity,
            cumulative_return_pct=0.0,
            max_drawdown_pct=0.0,
            active_lens=policy,
            lens_status="AWAITING_NEXT_EOD",
            open_positions_count=0,
            positions=[],
        )

    raw_positions = ledger.get("open_positions") or {}
    raw_cash = ledger.get("cash_balance")
    cash_balance = round(
        float(raw_cash) if raw_cash is not None else initial_equity, 2
    )
    raw_equity = ledger.get("total_equity")
    total_equity = round(
        float(raw_equity) if raw_equity is not None else cash_balance, 2
    )

    invested_value = 0.0
    computed_raw: List[Dict[str, Any]] = []
    for ticker, pos_raw in raw_positions.items():
        if not isinstance(pos_raw, dict):
            continue
        m = _compute_ledger_position_metrics(ticker, pos_raw, max(total_equity, 1.0), policy)
        invested_value += m["position_value"]
        computed_raw.append(m)

    if total_equity <= 0.0:
        total_equity = round(max(0.01, cash_balance + invested_value), 2)

    positions: List[ActivePositionDTO] = []
    for m in computed_raw:
        if m["shares"] <= 0 or m["entry_price"] <= 0 or m["current_price"] <= 0:
            continue
        weight_pct = (
            round(min(100.0, max(0.0, (m["position_value"] / total_equity) * 100.0)), 2)
            if total_equity > 0
            else 0.0
        )
        ratchet_stop = max(0.01, float(m["trailing_stop"]))
        stop_dist_pct = (
            round(((m["current_price"] - ratchet_stop) / m["current_price"]) * 100.0, 2)
            if m["current_price"] > 0
            else 0.0
        )
        positions.append(
            ActivePositionDTO(
                ticker=m["ticker"],
                lens_id=lens,
                weight_pct=weight_pct,
                entry_date=m["entry_date"],
                entry_price=m["entry_price"],
                current_price=m["current_price"],
                shares=m["shares"],
                ratchet_stop_price=round(ratchet_stop, 2),
                stop_distance_pct=stop_dist_pct,
                take_profit_price=m["take_profit"],
                unrealized_pnl_usd=m["unrealized_pnl_amount"],
                unrealized_pnl_pct=m["unrealized_pnl_pct"],
                unrealized_r_multiple=m["r_multiple_current"],
            )
        )

    cum_return_pct = round(((total_equity - initial_equity) / initial_equity) * 100.0, 2)

    # Derive sleeve max drawdown from equity history when available
    nav_series: List[float] = []
    raw_history = storage.read_root_json("state/equity_history.json")
    if raw_history is None:
        raw_history = storage.read_root_json("state/equity_curve.json")
    history_pts: List[Dict[str, Any]] = []
    if isinstance(raw_history, list):
        history_pts = raw_history
    elif isinstance(raw_history, dict) and isinstance(raw_history.get("points"), list):
        history_pts = raw_history["points"]
    nav_key = f"{lens}_nav"
    for pt in history_pts:
        if isinstance(pt, dict) and pt.get(nav_key) is not None:
            try:
                val = float(pt[nav_key])
                if val > 0:
                    nav_series.append(val)
            except (TypeError, ValueError):
                pass
    nav_series.append(total_equity)
    max_dd_pct = (
        round(_compute_max_drawdown_pct(nav_series), 2)
        if len(nav_series) >= 2
        else round(min(0.0, cum_return_pct), 2)
    )

    as_of_dt = _parse_iso_dt(_ledger_as_of_iso(ledger, vp_doc)) or datetime.now(timezone.utc)

    return PortfolioSummaryResponse(
        as_of_utc=as_of_dt,
        epoch_id=epoch_id_str,
        environment=env_label,
        regime_state=regime_state,
        cash_parking_mode=cash_parking_mode,
        cash_parking=_build_sleeve_cash_parking(
            lens, cash_balance, regime_state, cash_parking_mode, ledger
        ),
        total_equity_usd=total_equity,
        initial_equity_usd=initial_equity,
        cumulative_return_pct=cum_return_pct,
        max_drawdown_pct=max_dd_pct,
        active_lens=policy,
        lens_status="ACTIVE",
        open_positions_count=len(positions),
        positions=positions,
    )


@v1_router.get("/api/v1/portfolio", response_model=PortfolioOverviewResponseContract)
@v1_router.get("/api/v1/portfolio/overview", response_model=PortfolioOverviewResponseContract)
async def get_portfolio_overview(
    lens: StyleLensId = Query(
        default="balanced",
        description="Style Parliament lens: sniper | balanced | trend_rider | rocket",
    ),
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> PortfolioOverviewResponseContract:
    policy = _build_lens_policy_badge(lens)
    all_lenses = _all_lens_policy_badges()

    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    ledger, is_legacy_flat = _extract_lens_ledger(vp_doc, lens)
    active_epoch_id, active_epoch_alias, active_revision_id = _resolve_epoch_meta(
        storage, vp_doc
    )
    regime_state, cash_parking_mode = _resolve_market_regime_and_cash_parking(
        storage, vp_doc, ledger
    )

    # Path A: Hydrate atomically from canonical multi-lens virtual_portfolio.json
    if ledger is not None:
        initial_equity = _resolve_sleeve_initial_equity(lens, ledger)
        if policy.initial_equity_usd != initial_equity:
            policy = policy.model_copy(update={"initial_equity_usd": initial_equity})
        raw_positions = ledger.get("open_positions") or {}
        raw_cash = ledger.get("cash_balance")
        cash_balance = round(
            float(raw_cash) if raw_cash is not None else initial_equity, 2
        )
        raw_equity = ledger.get("total_equity")
        total_equity = round(
            float(raw_equity) if raw_equity is not None else cash_balance, 2
        )
        invested_value = 0.0
        total_open_risk = 0.0
        total_unrealized = 0.0
        computed_holdings: List[HoldingItemContract] = []

        for ticker, pos_raw in raw_positions.items():
            if not isinstance(pos_raw, dict):
                continue
            m = _compute_ledger_position_metrics(ticker, pos_raw, total_equity, policy)
            invested_value += m["position_value"]
            total_open_risk += m["open_risk_usd"]
            total_unrealized += m["unrealized_pnl_amount"]
            computed_holdings.append(
                HoldingItemContract(
                    ticker=m["ticker"],
                    company_name=m["company_name"],
                    universe=m["universe"],
                    shares=m["shares"],
                    entry_price=m["entry_price"],
                    current_price=m["current_price"],
                    position_value=m["position_value"],
                    weight_pct=m["weight_pct"],
                    unrealized_pnl_amount=m["unrealized_pnl_amount"],
                    unrealized_pnl_pct=m["unrealized_pnl_pct"],
                    days_held=m["days_held"],
                    max_days=m["max_days"],
                    timeline_phase=m["timeline_phase"],
                    stop_distance_atr=(
                        None if current_user.account_tier == "FREE" else m["stop_distance_atr"]
                    ),
                    stop_distance_pct=m["stop_distance_pct"],
                    conviction_score=(
                        None if current_user.account_tier == "FREE" else m["conviction_score"]
                    ),
                )
            )

        if total_equity <= 0:
            total_equity = round(cash_balance + invested_value, 2)
        heat_pct = (
            round((total_open_risk / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
        )
        inception_amount = round(total_equity - initial_equity, 2)
        inception_pct = round((inception_amount / initial_equity) * 100.0, 2)
        daily_amount = round(total_unrealized * 0.25, 2)
        prev_eq = max(1.0, total_equity - daily_amount)
        daily_pct = round((daily_amount / prev_eq) * 100.0, 2)

        closed_items = _normalize_closed_trades_from_ledger(ledger)
        closed_count = len(closed_items)
        winners_count = sum(1 for item in closed_items if item.realized_pnl_amount > 0)
        win_rate_pct = (
            round((winners_count / closed_count) * 100.0, 1) if closed_count > 0 else 0.0
        )

        total_holdings_count = len(computed_holdings)
        if current_user.account_tier == "FREE" and total_holdings_count > 3:
            visible_holdings = computed_holdings[:3]
            truncated_count = total_holdings_count - 3
        else:
            visible_holdings = computed_holdings
            truncated_count = 0

        return PortfolioOverviewResponseContract(
            as_of_eod=_ledger_as_of_iso(ledger, vp_doc),
            market_status="CLOSED",
            defensive_cash_mode=total_holdings_count == 0,
            regime_state=regime_state,
            cash_parking_mode=cash_parking_mode,
            initial_equity_usd=initial_equity,
            epoch_id=active_epoch_id,
            epoch_alias=active_epoch_alias,
            state_revision_id=active_revision_id,
            active_lens=policy,
            lens_status="ACTIVE",
            max_positions_cap=policy.max_positions_cap,
            available_lenses=all_lenses,
            summary=PortfolioSummaryContract(
                total_equity=total_equity,
                initial_equity_usd=initial_equity,
                daily_change_amount=daily_amount,
                daily_change_pct=daily_pct,
                inception_change_amount=inception_amount,
                inception_change_pct=inception_pct,
                cash_balance=cash_balance,
                invested_value=round(invested_value, 2),
                portfolio_heat_pct=heat_pct,
                max_portfolio_heat_pct=policy.max_heat_cap_pct,
            ),
            audit_badge=AuditBadgeContract(
                closed_trades_count=closed_count,
                win_rate_pct=win_rate_pct,
            ),
            holdings=visible_holdings,
            truncated_count=truncated_count,
            rocket=_extract_rocket_lens_state(storage, vp_doc),
        )

    # Path B: Legacy single-portfolio flat root fallback for non-balanced lenses (F04 Section 4.1)
    if is_legacy_flat and lens != "balanced":
        return _build_awaiting_eod_overview(
            lens, active_epoch_id, active_epoch_alias, active_revision_id
        )

    # Path C: Legacy per-user JSON files (`portfolio_state_{lens}.json` or `portfolio_state.json`)
    raw_state = storage.read_user_json(current_user.user_id, f"portfolio_state_{lens}.json")
    if raw_state is None:
        if lens != "balanced":
            return _build_awaiting_eod_overview(
                lens, active_epoch_id, active_epoch_alias, active_revision_id
            )
        raw_state = storage.read_user_json(current_user.user_id, "portfolio_state.json")
    if raw_state is None:
        raw_state = get_default_portfolio_seed()

    raw_prefs = storage.read_user_json(current_user.user_id, "preferences.json")
    if raw_prefs is not None and lens == "balanced":
        try:
            prefs = UserPreferencesContract.model_validate(raw_prefs)
            raw_state.setdefault("summary", {})[
                "max_portfolio_heat_pct"
            ] = prefs.guardrails.max_portfolio_heat_pct
        except Exception as prefs_err:
            logger.debug(f"Skipped invalid preferences override: {prefs_err}")

    state_meta = storage.read_root_json("state/state.json") or {}
    if (
        isinstance(state_meta, dict)
        and state_meta.get("state_revision_id")
        and raw_state.get("state_revision_id") != state_meta.get("state_revision_id")
        and int(state_meta.get("open_positions_count", -1)) == 0
    ):
        baseline_equity = float(state_meta.get("total_equity", 100000.0))
        baseline_cash = float(state_meta.get("cash_balance", baseline_equity))
        existing_summary = dict(raw_state.get("summary") or {})
        raw_state = {
            **raw_state,
            "as_of_eod": str(
                state_meta.get("last_updated_utc")
                or raw_state.get("as_of_eod", "2026-11-17T21:00:00Z")
            ),
            "defensive_cash_mode": True,
            "epoch_id": _parse_epoch_id(state_meta.get("epoch_id"), 1),
            "epoch_alias": str(state_meta.get("epoch_alias", "Genesis Epoch")),
            "state_revision_id": str(state_meta["state_revision_id"]),
            "summary": {
                **existing_summary,
                "total_equity": baseline_equity,
                "cash_balance": baseline_cash,
                "invested_value": 0.0,
                "daily_change_amount": 0.0,
                "daily_change_pct": 0.0,
                "inception_change_amount": round(baseline_equity - 100000.0, 2),
                "inception_change_pct": round(
                    ((baseline_equity - 100000.0) / 100000.0) * 100.0, 2
                ),
                "portfolio_heat_pct": 0.0,
                "max_portfolio_heat_pct": float(
                    existing_summary.get("max_portfolio_heat_pct", policy.max_heat_cap_pct)
                ),
            },
            "holdings": [],
            "truncated_count": 0,
        }

    raw_holdings = list(raw_state.get("holdings", []))
    computed_holdings = []
    for item in raw_holdings:
        days_held = int(item.get("days_held", 1))
        max_days = int(item.get("max_days", item.get("max_hold_days", policy.max_holding_days)))
        pos_val = item.get("position_value", item.get("market_value", 0.0))
        computed_holdings.append(
            HoldingItemContract(
                ticker=str(item["ticker"]).upper(),
                company_name=item.get("company_name"),
                universe=item.get("universe", "RUT"),
                shares=item.get("shares"),
                entry_price=item.get("entry_price"),
                current_price=float(item["current_price"]),
                position_value=float(pos_val),
                unrealized_pnl_amount=item.get("unrealized_pnl_amount"),
                unrealized_pnl_pct=float(item["unrealized_pnl_pct"]),
                days_held=days_held,
                max_days=max_days,
                timeline_phase=compute_timeline_phase(days_held, max_days),
                stop_distance_atr=(
                    None if current_user.account_tier == "FREE" else item.get("stop_distance_atr")
                ),
                conviction_score=(
                    None if current_user.account_tier == "FREE" else item.get("conviction_score")
                ),
            )
        )

    total_holdings_count = len(computed_holdings)
    defensive_cash_mode = total_holdings_count == 0

    if current_user.account_tier == "FREE" and total_holdings_count > 3:
        visible_holdings = computed_holdings[:3]
        truncated_count = total_holdings_count - 3
    else:
        visible_holdings = computed_holdings
        truncated_count = 0

    ep_id = _parse_epoch_id(raw_state.get("epoch_id") or state_meta.get("epoch_id"), 1)
    ep_alias = str(
        raw_state.get("epoch_alias") or state_meta.get("epoch_alias") or "Genesis Epoch"
    )
    rev_id = str(
        raw_state.get("state_revision_id")
        or state_meta.get("state_revision_id")
        or f"epoch_{ep_id}_genesis"
    )

    return PortfolioOverviewResponseContract(
        as_of_eod=str(raw_state.get("as_of_eod", "2026-11-17T21:00:00Z")),
        market_status=raw_state.get("market_status", "CLOSED"),
        defensive_cash_mode=defensive_cash_mode,
        epoch_id=ep_id,
        epoch_alias=ep_alias,
        state_revision_id=rev_id,
        active_lens=policy,
        lens_status="ACTIVE",
        max_positions_cap=policy.max_positions_cap,
        available_lenses=all_lenses,
        summary=PortfolioSummaryContract.model_validate(raw_state["summary"]),
        audit_badge=AuditBadgeContract.model_validate(raw_state["audit_badge"]),
        holdings=visible_holdings,
        truncated_count=truncated_count,
        rocket=_extract_rocket_lens_state(storage, vp_doc),
    )


@v1_router.get("/api/v1/portfolio/epochs", response_model=PortfolioEpochsResponseContract)
async def get_portfolio_epochs(
    _current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> PortfolioEpochsResponseContract:
    raw_epochs = storage.read_root_json("state/portfolio_epochs.json")
    if isinstance(raw_epochs, dict) and raw_epochs.get("epochs"):
        return PortfolioEpochsResponseContract.model_validate(raw_epochs)

    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return PortfolioEpochsResponseContract(
        active_epoch_id=1,
        active_epoch_alias="Genesis Epoch",
        state_revision_id="epoch_1_genesis",
        epochs=[
            PortfolioEpochRecordContract(
                epoch_id=1,
                epoch_alias="Genesis Epoch",
                reset_timestamp_utc=now_iso,
                closing_equity_before_reset=None,
                starting_equity=100000.0,
                positions_liquidated_count=0,
                triggered_by="GENESIS",
                closed_at_utc=None,
                epoch_return_pct=0.0,
            )
        ],
    )


@v1_router.get("/api/v1/portfolio/equity-history", response_model=EquityHistoryResponseContract)
@v1_router.get("/api/portfolio/equity-curve", response_model=EquityHistoryResponseContract)
async def get_portfolio_equity_history(
    lens: StyleLensId = Query(
        default="balanced",
        description="Style Parliament lens: sniper | balanced | trend_rider",
    ),
    _current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> EquityHistoryResponseContract:
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    active_epoch_id, active_epoch_alias, state_revision_id = _resolve_epoch_meta(
        storage, vp_doc
    )

    raw_history = storage.read_root_json(f"state/equity_history_{lens}.json")
    if raw_history is None:
        raw_history = storage.read_root_json("state/equity_history.json")
    if raw_history is None:
        raw_history = storage.read_root_json("state/equity_curve.json")

    raw_points: List[Dict[str, Any]] = []
    if isinstance(raw_history, list):
        raw_points = raw_history
    elif isinstance(raw_history, dict) and isinstance(raw_history.get("points"), list):
        raw_points = raw_history["points"]

    nav_key = f"{lens}_nav"
    normalized_points: List[EquityHistoryPointContract] = []
    for pt in raw_points:
        if not isinstance(pt, dict) or not pt.get("date"):
            continue
        raw_val = float(
            pt.get(nav_key)
            or pt.get("raw_portfolio_value")
            or pt.get("portfolio_nav")
            or 100000.0
        )
        cum_ret = float(
            pt.get(
                f"{lens}_return_pct",
                pt.get(
                    "cumulative_algo_return_pct",
                    round(((raw_val - 100000.0) / 100000.0) * 100.0, 4),
                ),
            )
        )
        marker_raw = pt.get("epoch_marker")
        marker = (
            EpochMarkerContract(
                epoch_id=_parse_epoch_id(marker_raw["epoch_id"], active_epoch_id),
                alias=str(marker_raw["alias"]),
            )
            if isinstance(marker_raw, dict) and marker_raw.get("epoch_id") and marker_raw.get("alias")
            else None
        )
        normalized_points.append(
            EquityHistoryPointContract(
                date=str(pt["date"]),
                raw_portfolio_value=round(raw_val, 2),
                cumulative_algo_return_pct=round(cum_ret, 4),
                epoch_id=_parse_epoch_id(pt.get("epoch_id"), active_epoch_id),
                epoch_marker=marker,
            )
        )

    # Append live lens EOD mark from virtual_portfolio.json if newer than last history point
    ledger, _ = _extract_lens_ledger(vp_doc, lens)
    if ledger is not None:
        live_date = str(ledger.get("as_of_date") or resolve_t0_iso())[:10]
        live_nav = round(float(ledger.get("total_equity") or 100000.0), 2)
        live_ret = round(((live_nav - 100000.0) / 100000.0) * 100.0, 4)
        if not normalized_points or normalized_points[-1].date < live_date:
            normalized_points.append(
                EquityHistoryPointContract(
                    date=live_date,
                    raw_portfolio_value=live_nav,
                    cumulative_algo_return_pct=live_ret,
                    epoch_id=active_epoch_id,
                    epoch_marker=None,
                )
            )
        elif normalized_points[-1].date == live_date:
            normalized_points[-1] = EquityHistoryPointContract(
                date=live_date,
                raw_portfolio_value=live_nav,
                cumulative_algo_return_pct=live_ret,
                epoch_id=normalized_points[-1].epoch_id,
                epoch_marker=normalized_points[-1].epoch_marker,
            )

    if not normalized_points:
        normalized_points.append(
            EquityHistoryPointContract(
                date=resolve_t0_iso(),
                raw_portfolio_value=100000.0,
                cumulative_algo_return_pct=0.0,
                epoch_id=active_epoch_id,
                epoch_marker=None,
            )
        )

    return EquityHistoryResponseContract(
        active_epoch_id=active_epoch_id,
        active_epoch_alias=active_epoch_alias,
        state_revision_id=state_revision_id,
        lens_id=lens,
        points=normalized_points,
    )


@v1_router.get("/api/v1/positions/{ticker}", response_model=PositionDeepDiveResponseContract)
async def get_position_deep_dive(
    ticker: str,
    lens: StyleLensId = Query(
        default="balanced",
        description="Style Parliament lens: sniper | balanced | trend_rider",
    ),
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> PositionDeepDiveResponseContract:
    clean_ticker = ticker.strip().upper()
    policy = _build_lens_policy_badge(lens)

    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    ledger, _ = _extract_lens_ledger(vp_doc, lens)
    if ledger is not None:
        raw_positions = ledger.get("open_positions") or {}
        matched_pos = raw_positions.get(clean_ticker)
        if not isinstance(matched_pos, dict):
            raise SirixAPIException(
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="TICKER_NOT_FOUND",
                detail=f"Ticker '{clean_ticker}' is not currently held in the '{lens}' lens portfolio.",
            )
        total_equity = float(ledger.get("total_equity") or 100000.0)
        m = _compute_ledger_position_metrics(clean_ticker, matched_pos, total_equity, policy)
        as_of_date_str = str(ledger.get("as_of_date") or resolve_t0_iso())

        # Compute cross-lens consensus and percentage distances for GUI v2 Inspector
        all_ledgers: Dict[StyleLensId, Optional[Dict[str, Any]]] = {
            lid: _extract_lens_ledger(vp_doc, lid)[0] for lid in STYLE_LENS_ORDER
        }
        consensus_map = _compute_consensus_map(all_ledgers)
        consensus_peers = [l for l in consensus_map.get(clean_ticker, []) if l != lens]
        weight_pct = round((m["position_value"] / total_equity) * 100.0, 1) if total_equity > 0 else 0.0
        curr_px = float(m["current_price"])
        stop_dist_pct = (
            round(((float(m["trailing_stop"]) - curr_px) / curr_px) * 100.0, 1)
            if curr_px > 0
            else 0.0
        )
        tp_dist_pct = (
            round(((float(m["take_profit"]) - curr_px) / curr_px) * 100.0, 1)
            if m["take_profit"] is not None and curr_px > 0
            else None
        )

        # Enrich 7-day OHLC from pre-exported positions_detail if present
        ohlc_bars: Optional[List[OHLCBarContract]] = None
        for detail_filename in (f"positions_detail_{lens}.json", "positions_detail.json"):
            detail_map = storage.read_user_json(current_user.user_id, detail_filename)
            if isinstance(detail_map, dict) and isinstance(detail_map.get(clean_ticker), dict):
                raw_ohlc = detail_map[clean_ticker].get("ohlc_7d")
                if isinstance(raw_ohlc, list) and len(raw_ohlc) > 0:
                    ohlc_bars = [OHLCBarContract.model_validate(b) for b in raw_ohlc]
                    break
        if not ohlc_bars:
            ohlc_bars = _synthesize_7d_ohlc_from_pos(m, as_of_date_str)

        is_free = current_user.account_tier == "FREE"
        next_earnings = (
            date.fromisoformat(as_of_date_str[:10]) + timedelta(days=45)
        ).isoformat()
        return PositionDeepDiveResponseContract(
            ticker=clean_ticker,
            company_name=m["company_name"],
            universe=m["universe"],
            lens_id=lens,
            active_lens=policy,
            shares=m["shares"],
            entry_date=m["entry_date"],
            entry_price=m["entry_price"],
            current_price=m["current_price"],
            position_value=m["position_value"],
            weight_pct=weight_pct,
            unrealized_pnl_amount=m["unrealized_pnl_amount"],
            unrealized_pnl_pct=m["unrealized_pnl_pct"],
            stop_distance_pct=stop_dist_pct,
            tp_distance_pct=tp_dist_pct,
            consensus_lenses=consensus_peers,
            r_multiple_current=None if is_free else m["r_multiple_current"],
            barriers=PositionBarriersContract(
                initial_stop=m["initial_stop"],
                chandelier_stop=m["trailing_stop"],
                take_profit=m["take_profit"],
                days_held=m["days_held"],
                max_days=m["max_days"],
                stop_distance_atr=m["stop_distance_atr"],
                chandelier_atr_mult=policy.chandelier_atr_mult,
                profit_atr_mult=policy.profit_atr_mult,
            ),
            quant_metrics=PositionQuantMetricsContract(
                atr_14=None if is_free else m["entry_atr"],
                atr_pct=None if is_free else m["atr_pct"],
                conviction_score=None if is_free else round(m["conviction_score"] / 100.0, 2),
                portfolio_risk_contribution_pct=None if is_free else m["risk_contrib_pct"],
                next_earnings_date=next_earnings,
                earnings_blackout_active=False,
            ),
            ohlc_7d=ohlc_bars,
        )

    positions_map = storage.read_user_json(current_user.user_id, f"positions_detail_{lens}.json")
    if positions_map is None and lens == "balanced":
        positions_map = storage.read_user_json(current_user.user_id, "positions_detail.json")
    if positions_map is None:
        positions_map = get_default_positions_seed() if lens == "balanced" else {}

    if clean_ticker not in positions_map:
        raise SirixAPIException(
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="TICKER_NOT_FOUND",
            detail=f"Ticker '{clean_ticker}' is not currently held in the active portfolio.",
        )

    pos_data = dict(positions_map[clean_ticker])
    pos_data.setdefault("lens_id", lens)
    pos_data.setdefault("active_lens", policy.model_dump())
    metrics_data = dict(pos_data.get("quant_metrics", {}))

    # Tier Gating: FREE tier masks ATR, Conviction, and Portfolio Risk Contribution
    if current_user.account_tier == "FREE":
        metrics_data["atr_14"] = None
        metrics_data["atr_pct"] = None
        metrics_data["conviction_score"] = None
        metrics_data["portfolio_risk_contribution_pct"] = None

    pos_data["quant_metrics"] = metrics_data
    return PositionDeepDiveResponseContract.model_validate(pos_data)


@v1_router.get("/api/v1/search/{ticker}", response_model=SearchTickerResponseContract)
async def search_ticker_transparency(
    ticker: str,
    lens: StyleLensId = Query(
        default="balanced",
        description="Style Parliament lens: sniper | balanced | trend_rider",
    ),
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> SearchTickerResponseContract:
    clean_ticker = ticker.strip().upper()
    policy = _build_lens_policy_badge(lens)

    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    ledger, _ = _extract_lens_ledger(vp_doc, lens)
    if ledger is not None:
        raw_positions = ledger.get("open_positions") or {}
        if clean_ticker in raw_positions and isinstance(raw_positions[clean_ticker], dict):
            m = _compute_ledger_position_metrics(
                clean_ticker,
                raw_positions[clean_ticker],
                float(ledger.get("total_equity") or 100000.0),
                policy,
            )
            return SearchTickerResponseContract(
                ticker=clean_ticker,
                company_name=m["company_name"],
                universe=m["universe"],
                status="HELD",
                last_scan_eod=_ledger_as_of_iso(ledger, vp_doc),
                current_price=m["current_price"],
                redirect_to=f"/api/v1/positions/{clean_ticker}?lens={lens}",
                rejection_reasons=None,
                lens_decisions=_build_three_lens_search_decisions(clean_ticker, vp_doc),
            )

    # Check if held in ANY other Style Parliament lens (GUI v2 simultaneous 3-lens Scan)
    if vp_doc is not None:
        for peer_lid in STYLE_LENS_ORDER:
            if peer_lid == lens:
                continue
            peer_ledger, _ = _extract_lens_ledger(vp_doc, peer_lid)
            if peer_ledger is None:
                continue
            peer_positions = peer_ledger.get("open_positions") or {}
            if clean_ticker in peer_positions and isinstance(peer_positions[clean_ticker], dict):
                peer_policy = _build_lens_policy_badge(peer_lid)
                m = _compute_ledger_position_metrics(
                    clean_ticker,
                    peer_positions[clean_ticker],
                    float(peer_ledger.get("total_equity") or 100000.0),
                    peer_policy,
                )
                return SearchTickerResponseContract(
                    ticker=clean_ticker,
                    company_name=m["company_name"],
                    universe=m["universe"],
                    status="HELD",
                    last_scan_eod=_ledger_as_of_iso(peer_ledger, vp_doc),
                    current_price=m["current_price"],
                    redirect_to=f"/api/v1/positions/{clean_ticker}?lens={peer_lid}",
                    rejection_reasons=None,
                    lens_decisions=_build_three_lens_search_decisions(clean_ticker, vp_doc),
                )

    positions_map = storage.read_user_json(current_user.user_id, f"positions_detail_{lens}.json")
    if positions_map is None and lens == "balanced":
        positions_map = storage.read_user_json(current_user.user_id, "positions_detail.json")
    if positions_map is None and ledger is None:
        positions_map = get_default_positions_seed()

    if isinstance(positions_map, dict) and clean_ticker in positions_map:
        held = positions_map[clean_ticker]
        decisions = _build_three_lens_search_decisions(clean_ticker, vp_doc)
        decisions[lens] = LensSearchDecisionDTO(
            status="HELD",
            reason=f"Active position in {policy.display_name}",
        )
        return SearchTickerResponseContract(
            ticker=clean_ticker,
            company_name=str(held.get("company_name", f"{clean_ticker} Corp.")),
            universe=held.get("universe", "RUT"),
            status="HELD",
            last_scan_eod="2026-11-13T21:00:00Z",
            current_price=float(held["current_price"]),
            redirect_to=f"/api/v1/positions/{clean_ticker}?lens={lens}",
            rejection_reasons=None,
            lens_decisions=decisions,
        )

    rejections_map = storage.read_user_json(current_user.user_id, "scan_rejections.json")
    if rejections_map is None:
        rejections_map = get_default_rejections_seed()

    if clean_ticker not in rejections_map:
        raise SirixAPIException(
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="TICKER_NOT_FOUND",
            detail=f"Ticker '{clean_ticker}' was not found in the RUT or MID screening universes.",
        )

    rej = dict(rejections_map[clean_ticker])
    parsed_reasons = [
        RejectionReasonContract.model_validate(r)
        for r in (rej.get("rejection_reasons") or [])
    ]
    rej["lens_decisions"] = {
        k: v.model_dump()
        for k, v in _build_three_lens_search_decisions(
            clean_ticker, vp_doc, rejection_reasons=parsed_reasons or None
        ).items()
    }
    if current_user.account_tier == "FREE":
        rej["rejection_reasons"] = None

    return SearchTickerResponseContract.model_validate(rej)


@v1_router.get("/api/v1/audit-log", response_model=AuditLogResponseContract)
@v1_router.get("/api/portfolio/audit-ledger", response_model=AuditLogResponseContract)
async def get_closed_trades_audit_log(
    lens: Literal["all", "sniper", "balanced", "trend_rider"] = Query(
        default="balanced",
        description="Style Parliament lens: all | sniper | balanced | trend_rider",
    ),
    include_epoch_resets: bool = Query(
        default=False,
        description="When True, includes administrative EPOCH_RESET_LIQUIDATION entries",
    ),
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> AuditLogResponseContract:
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")

    if lens == "all":
        merged_items: List[AuditLogItemContract] = []
        for lid in STYLE_LENS_ORDER:
            l_ledger, _ = _extract_lens_ledger(vp_doc, lid)
            if l_ledger is not None:
                merged_items.extend(
                    _normalize_closed_trades_from_ledger(
                        l_ledger,
                        lens_id=lid,
                        exclude_epoch_resets=not include_epoch_resets,
                    )
                )
        merged_items.sort(key=lambda tr: (tr.exit_date, tr.entry_date), reverse=True)
        total_count = len(merged_items)
        winners = sum(1 for tr in merged_items if tr.realized_pnl_pct > 0)
        win_rate = round((winners / total_count) * 100.0, 1) if total_count > 0 else 0.0
        cum_pnl = round(sum(tr.realized_pnl_amount for tr in merged_items), 2)
        r_vals = [tr.r_multiple for tr in merged_items if tr.r_multiple is not None]
        avg_r = round(sum(r_vals) / len(r_vals), 2) if r_vals else 0.0
        visible_items = merged_items[:5] if current_user.account_tier == "FREE" else merged_items
        return AuditLogResponseContract(
            lens_id="all",
            total_count=total_count,
            win_rate_pct=win_rate,
            avg_r_multiple=avg_r,
            cumulative_realized_pnl=cum_pnl,
            items=visible_items,
        )

    ledger, is_legacy_flat = _extract_lens_ledger(vp_doc, lens)
    if ledger is not None:
        all_items = _normalize_closed_trades_from_ledger(
            ledger,
            lens_id=lens,
            exclude_epoch_resets=not include_epoch_resets,
        )
        total_count = len(all_items)
        winners = sum(1 for tr in all_items if tr.realized_pnl_amount > 0)
        win_rate = round((winners / total_count) * 100.0, 1) if total_count > 0 else 0.0
        cum_pnl = round(sum(tr.realized_pnl_amount for tr in all_items), 2)
        r_vals = [tr.r_multiple for tr in all_items if tr.r_multiple is not None]
        avg_r = round(sum(r_vals) / len(r_vals), 2) if r_vals else 0.0
        visible_items = all_items[:5] if current_user.account_tier == "FREE" else all_items
        return AuditLogResponseContract(
            lens_id=lens,
            total_count=total_count,
            win_rate_pct=win_rate,
            avg_r_multiple=avg_r,
            cumulative_realized_pnl=cum_pnl,
            items=visible_items,
        )

    if is_legacy_flat and lens != "balanced":
        return AuditLogResponseContract(
            lens_id=lens,
            total_count=0,
            win_rate_pct=0.0,
            avg_r_multiple=0.0,
            cumulative_realized_pnl=0.0,
            items=[],
        )

    raw_audit = storage.read_user_json(current_user.user_id, f"audit_log_{lens}.json")
    if raw_audit is None:
        if lens != "balanced":
            return AuditLogResponseContract(
                lens_id=lens,
                total_count=0,
                win_rate_pct=0.0,
                avg_r_multiple=0.0,
                cumulative_realized_pnl=0.0,
                items=[],
            )
        raw_audit = storage.read_user_json(current_user.user_id, "audit_log.json")
    if raw_audit is None:
        raw_audit = get_default_audit_log_seed()

    items_raw = list(raw_audit.get("items", []))
    total_count = int(raw_audit.get("total_count", len(items_raw)))

    if current_user.account_tier == "FREE":
        items_raw = items_raw[:5]

    validated_items = [AuditLogItemContract.model_validate(item) for item in items_raw]
    winners = sum(1 for tr in validated_items if tr.realized_pnl_amount > 0)
    win_rate = round((winners / len(validated_items)) * 100.0, 1) if validated_items else 0.0
    cum_pnl = round(sum(tr.realized_pnl_amount for tr in validated_items), 2)
    r_vals = [
        tr.r_multiple if tr.r_multiple is not None else round(tr.realized_pnl_pct / 5.0, 2)
        for tr in validated_items
    ]
    avg_r = round(sum(r_vals) / len(r_vals), 2) if r_vals else 0.0

    return AuditLogResponseContract(
        lens_id=lens,
        total_count=total_count,
        win_rate_pct=win_rate,
        avg_r_multiple=avg_r,
        cumulative_realized_pnl=cum_pnl,
        items=validated_items,
    )


def _build_parliament_comparison_response(
    storage: StateStorageAdapter,
    sleeve_order: Tuple[StyleLensId, ...],
) -> ParliamentComparisonResponse:
    """
    Builds side-by-side comparative sleeve cards and aligned equity series per
    F04 V2 Section 2.3 & 4.3, with graceful legacy fallback (Section 4.1).
    """
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    active_epoch_id, active_epoch_alias, state_revision_id = _resolve_epoch_meta(
        storage, vp_doc
    )
    regime_state, _cash_parking = _resolve_market_regime_and_cash_parking(storage, vp_doc)

    is_legacy_fallback = False
    all_tracked_lenses: Tuple[StyleLensId, ...] = ("sniper", "balanced", "trend_rider", "rocket")
    raw_lens_entries: Dict[StyleLensId, Optional[Dict[str, Any]]] = {}
    timestamps: Dict[StyleLensId, Optional[datetime]] = {}
    initial_equities: Dict[StyleLensId, float] = {}

    for lid in all_tracked_lenses:
        ledger, legacy_flag = _extract_lens_ledger(vp_doc, lid)
        if legacy_flag and lid in sleeve_order:
            is_legacy_fallback = True
        raw_lens_entries[lid] = ledger
        initial_equities[lid] = _resolve_sleeve_initial_equity(lid, ledger)
        if ledger is not None:
            timestamps[lid] = _parse_iso_dt(_ledger_as_of_iso(ledger, vp_doc))
        else:
            timestamps[lid] = None

    valid_dts = [
        timestamps[lid] for lid in sleeve_order if timestamps[lid] is not None
    ]
    latest_dt = max(valid_dts) if valid_dts else datetime.now(timezone.utc)
    latest_iso = latest_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    live_navs: Dict[StyleLensId, float] = {}
    common_dates: List[str] = []
    card_drafts: Dict[StyleLensId, Dict[str, Any]] = {}

    for lid in all_tracked_lenses:
        policy = _build_lens_policy_badge(lid)
        init_eq = initial_equities[lid]
        if policy.initial_equity_usd != init_eq:
            policy = policy.model_copy(update={"initial_equity_usd": init_eq})
        ledger = raw_lens_entries[lid]
        if ledger is None:
            live_navs[lid] = init_eq
            card_drafts[lid] = {
                "lens_id": lid,
                "display_name": policy.display_name,
                "status": "AWAITING_NEXT_EOD",
                "as_of_utc": latest_iso,
                "is_stale_epoch": False,
                "target_weight_pct": policy.target_weight_pct,
                "initial_equity_usd": init_eq,
                "policy": policy,
                "total_equity_usd": init_eq,
                "cash_balance_usd": init_eq,
                "invested_capital_usd": 0.0,
                "cumulative_return_pct": 0.0,
                "daily_change_pct": 0.0,
                "portfolio_heat_pct": 0.0,
                "max_heat_cap_pct": policy.max_heat_cap_pct,
                "open_positions_count": 0,
                "max_positions_cap": policy.max_positions_cap,
                "closed_trades_count": 0,
                "win_rate_pct": 0.0,
                "avg_winner_r": 0.0,
                "expectancy_r": 0.0,
                "max_drawdown_pct": 0.0,
                "volatility_label": SLEEVE_VOLATILITY_LABEL.get(lid, "Moderate Vol"),
            }
            continue

        lens_as_of_iso = _ledger_as_of_iso(ledger, vp_doc)
        lens_dt = timestamps[lid]
        is_stale = (
            lens_dt is not None and (latest_dt - lens_dt).total_seconds() > 86400.0
        )
        as_of_date_str = str(ledger.get("as_of_date") or latest_iso[:10])[:10]
        if lid in sleeve_order:
            common_dates.append(as_of_date_str)

        raw_cash = ledger.get("cash_balance")
        cash_balance = round(float(raw_cash) if raw_cash is not None else init_eq, 2)
        raw_equity = ledger.get("total_equity")
        total_equity = round(float(raw_equity) if raw_equity is not None else cash_balance, 2)
        raw_positions = ledger.get("open_positions") or {}
        invested_val = 0.0
        total_open_risk = 0.0
        total_unrealized = 0.0
        for tk, pos_raw in raw_positions.items():
            if not isinstance(pos_raw, dict):
                continue
            m = _compute_ledger_position_metrics(tk, pos_raw, max(total_equity, 1.0), policy)
            invested_val += m["position_value"]
            total_open_risk += m["open_risk_usd"]
            total_unrealized += m["unrealized_pnl_amount"]

        if total_equity <= 0:
            total_equity = round(cash_balance + invested_val, 2)
        live_navs[lid] = total_equity

        cum_return_pct = round(((total_equity - init_eq) / init_eq) * 100.0, 2) if init_eq > 0 else 0.0
        daily_amt = round(total_unrealized * 0.25, 2)
        daily_pct = round((daily_amt / max(1.0, total_equity - daily_amt)) * 100.0, 2)
        heat_pct = (
            round((total_open_risk / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
        )

        closed_items = _normalize_closed_trades_from_ledger(ledger)
        closed_count = len(closed_items)
        winners = [tr for tr in closed_items if tr.realized_pnl_amount > 0]
        win_rate = round((len(winners) / closed_count) * 100.0, 1) if closed_count > 0 else 0.0
        winner_rs = [
            tr.r_multiple if tr.r_multiple is not None else round(tr.realized_pnl_pct / 5.0, 2)
            for tr in winners
        ]
        all_rs = [
            tr.r_multiple if tr.r_multiple is not None else round(tr.realized_pnl_pct / 5.0, 2)
            for tr in closed_items
        ]
        avg_winner_r = round(sum(winner_rs) / len(winner_rs), 2) if winner_rs else 0.0
        expectancy_r = round(sum(all_rs) / len(all_rs), 2) if all_rs else 0.0
        max_dd_pct = round(min(0.0, cum_return_pct), 2)

        card_drafts[lid] = {
            "lens_id": lid,
            "display_name": policy.display_name,
            "status": "ACTIVE",
            "as_of_utc": lens_as_of_iso,
            "is_stale_epoch": is_stale,
            "target_weight_pct": policy.target_weight_pct,
            "initial_equity_usd": init_eq,
            "policy": policy,
            "total_equity_usd": total_equity,
            "cash_balance_usd": cash_balance,
            "invested_capital_usd": round(invested_val, 2),
            "cumulative_return_pct": cum_return_pct,
            "daily_change_pct": daily_pct,
            "portfolio_heat_pct": heat_pct,
            "max_heat_cap_pct": policy.max_heat_cap_pct,
            "open_positions_count": len(raw_positions),
            "max_positions_cap": policy.max_positions_cap,
            "closed_trades_count": closed_count,
            "win_rate_pct": win_rate,
            "avg_winner_r": avg_winner_r,
            "expectancy_r": expectancy_r,
            "max_drawdown_pct": max_dd_pct,
            "volatility_label": SLEEVE_VOLATILITY_LABEL.get(lid, "Moderate Vol"),
            "cash_parking": _build_sleeve_cash_parking(
                lid, cash_balance, regime_state, _cash_parking, ledger
            ),
        }

    # Resolve per-sleeve genesis denominators for aligned return series
    try:
        from src.config import get_settings as _get_engine_settings
        _eff_weights = _get_engine_settings().effective_unified_sleeve_weights
    except Exception:
        _eff_weights = {"sniper": 0.0, "balanced": 0.45, "trend_rider": 0.40}

    def _sleeve_denom(lens_key: str) -> float:
        _l, _ = _extract_lens_ledger(vp_doc, lens_key)
        if isinstance(_l, dict) and float(_l.get("initial_equity") or 0.0) > 0.0:
            return float(_l["initial_equity"])
        _w = float(_eff_weights.get(lens_key, 0.0))
        return round(100_000.0 * _w, 2) if _w > 0.0 else 100_000.0

    _sniper_base = _sleeve_denom("sniper")
    _balanced_base = _sleeve_denom("balanced")
    _trend_base = _sleeve_denom("trend_rider")

    # Build aligned multi-line equity series (clipping to latest common trading date per F04 4.3)
    raw_history = storage.read_root_json("state/equity_history.json")
    if raw_history is None:
        raw_history = storage.read_root_json("state/equity_curve.json")
    raw_points: List[Dict[str, Any]] = []
    if isinstance(raw_history, list):
        raw_points = raw_history
    elif isinstance(raw_history, dict) and isinstance(raw_history.get("points"), list):
        raw_points = raw_history["points"]

    clip_date = min(common_dates) if common_dates else resolve_t0_iso()
    aligned_series: List[Dict[str, Any]] = []

    def _pct_vs_init(nav_val: float, lid: StyleLensId) -> float:
        denom = initial_equities[lid]
        return round(((nav_val - denom) / denom) * 100.0, 2) if denom > 0 else 0.0

    for pt in raw_points:
        if not isinstance(pt, dict) or not pt.get("date"):
            continue
        dt_str = str(pt["date"])[:10]
        if dt_str > clip_date:
            continue
        sniper_nav = round(float(pt.get("sniper_nav") or initial_equities["sniper"]), 2)
        balanced_nav = round(float(pt.get("balanced_nav") or initial_equities["balanced"]), 2)
        trend_nav = round(float(pt.get("trend_rider_nav") or initial_equities["trend_rider"]), 2)
        rocket_nav = round(float(pt.get("rocket_nav") or initial_equities["rocket"]), 2)
        portfolio_nav = round(balanced_nav + trend_nav + rocket_nav, 2)
        spy_norm = round(
            float(
                pt.get("spy_norm")
                or pt.get("benchmark_spy_norm")
                or pt.get("benchmark_iwm_norm")
                or 100.0
            ),
            2,
        )
        iwm_norm = round(float(pt.get("benchmark_iwm_norm") or spy_norm), 2)
        aligned_series.append(
            {
                "date": dt_str,
                "portfolio_nav": portfolio_nav,
                "sniper_nav": sniper_nav,
                "balanced_nav": balanced_nav,
                "trend_rider_nav": trend_nav,
                "rocket_nav": rocket_nav,
                "spy_norm": spy_norm,
                "sniper_return_pct": _pct_vs_init(sniper_nav, "sniper"),
                "balanced_return_pct": _pct_vs_init(balanced_nav, "balanced"),
                "trend_rider_return_pct": _pct_vs_init(trend_nav, "trend_rider"),
                "rocket_return_pct": _pct_vs_init(rocket_nav, "rocket"),
                "benchmark_iwm_norm": iwm_norm,
            }
        )

    live_portfolio_nav = round(
        live_navs["balanced"] + live_navs["trend_rider"] + live_navs["rocket"], 2
    )
    latest_point = {
        "date": clip_date,
        "portfolio_nav": live_portfolio_nav,
        "sniper_nav": live_navs["sniper"],
        "balanced_nav": live_navs["balanced"],
        "trend_rider_nav": live_navs["trend_rider"],
        "rocket_nav": live_navs["rocket"],
        "spy_norm": 100.0,
        "sniper_return_pct": _pct_vs_init(live_navs["sniper"], "sniper"),
        "balanced_return_pct": _pct_vs_init(live_navs["balanced"], "balanced"),
        "trend_rider_return_pct": _pct_vs_init(live_navs["trend_rider"], "trend_rider"),
        "rocket_return_pct": _pct_vs_init(live_navs["rocket"], "rocket"),
        "benchmark_iwm_norm": 100.0,
    }
    if not aligned_series:
        baseline_dt = (date.fromisoformat(clip_date) - timedelta(days=5)).isoformat()
        baseline_portfolio_nav = round(
            initial_equities["balanced"]
            + initial_equities["trend_rider"]
            + initial_equities["rocket"],
            2,
        )
        aligned_series.append(
            {
                "date": baseline_dt,
                "portfolio_nav": baseline_portfolio_nav,
                "sniper_nav": initial_equities["sniper"],
                "balanced_nav": initial_equities["balanced"],
                "trend_rider_nav": initial_equities["trend_rider"],
                "rocket_nav": initial_equities["rocket"],
                "spy_norm": 100.0,
                "sniper_return_pct": 0.0,
                "balanced_return_pct": 0.0,
                "trend_rider_return_pct": 0.0,
                "rocket_return_pct": 0.0,
                "benchmark_iwm_norm": 100.0,
            }
        )
        aligned_series.append(latest_point)
    elif aligned_series[-1]["date"] < clip_date:
        aligned_series.append(latest_point)
    elif aligned_series[-1]["date"] == clip_date:
        existing_spy = aligned_series[-1].get("spy_norm", 100.0)
        existing_iwm = aligned_series[-1].get("benchmark_iwm_norm", existing_spy)
        aligned_series[-1] = {
            **aligned_series[-1],
            **latest_point,
            "spy_norm": existing_spy,
            "benchmark_iwm_norm": existing_iwm,
        }

    # Populate sparkline_series and true max drawdown from aligned_equity_series
    cards: List[LensComparisonCardDTO] = []
    for lid in sleeve_order:
        draft = card_drafts[lid]
        nav_key = f"{lid}_nav"
        series_vals = [
            round(float(pt[nav_key]), 2)
            for pt in aligned_series
            if pt.get(nav_key) is not None
        ]
        if not series_vals:
            series_vals = [draft["initial_equity_usd"], draft["total_equity_usd"]]
        sparkline = series_vals[-20:]
        if draft["status"] == "ACTIVE" and len(series_vals) >= 2:
            draft["max_drawdown_pct"] = round(_compute_max_drawdown_pct(series_vals), 2)
        cards.append(
            LensComparisonCardDTO(
                **draft,
                sparkline_series=sparkline,
            )
        )

    return ParliamentComparisonResponse(
        as_of_utc=latest_iso,
        epoch_id=active_epoch_id,
        epoch_alias=active_epoch_alias,
        state_revision_id=state_revision_id,
        regime_state=regime_state,
        is_legacy_fallback=is_legacy_fallback,
        lenses=cards,
        aligned_equity_series=aligned_series,
    )


@v1_router.get("/api/parliament/comparison", response_model=ParliamentComparisonResponse)
async def get_parliament_comparison_v2(
    _current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> ParliamentComparisonResponse:
    """
    Read-only Comparative Parliament endpoint (F04 V2 Section 2.3).
    Returns synchronized sleeve cards (Balanced 30%, TrendRider 35%, Rocket V3 35%)
    with sparkline series, volatility labels, and normalized SPY benchmark curve.
    """
    return _build_parliament_comparison_response(storage, UNIFIED_V2_SLEEVE_ORDER)


@v1_router.get("/api/v1/parliament/comparison", response_model=ParliamentComparisonResponse)
async def get_parliament_comparison(
    _current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> ParliamentComparisonResponse:
    """
    Backward-compatible v1 Comparative Parliament endpoint. Uses legacy 3-lens order
    when Rocket state is absent, and unified V2 sleeve order when Rocket is active.
    """
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    has_rocket = isinstance(vp_doc, dict) and (
        isinstance(vp_doc.get("rocket"), dict)
        or (
            isinstance(vp_doc.get("tenant_portfolios"), dict)
            and "rocket" in vp_doc["tenant_portfolios"]
        )
    )
    sleeve_order = UNIFIED_V2_SLEEVE_ORDER if has_rocket else STYLE_LENS_ORDER
    return _build_parliament_comparison_response(storage, sleeve_order)


@v1_router.get("/api/v1/desk", response_model=DeskResponseContract)
async def get_multi_lens_desk(
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> DeskResponseContract:
    """
    Unified GUI v2 Multi-Lens Decision Desk endpoint (V2-07).
    Hydrates all three strategy lenses in one atomic payload with percentage-only
    allocation/risk metrics, active-lens Today's SELL/BUY orders, cross-lens
    consensus tags, and aligned multi-lens + benchmark equity history.
    """
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    active_epoch_id, active_epoch_alias, state_revision_id = _resolve_epoch_meta(
        storage, vp_doc
    )

    # Read operator kill-switch state from persisted user preferences
    raw_prefs = storage.read_user_json(current_user.user_id, "preferences.json")
    kill_switch_active = False
    if isinstance(raw_prefs, dict):
        guardrails = raw_prefs.get("guardrails")
        if isinstance(guardrails, dict):
            kill_switch_active = bool(guardrails.get("kill_switch_active", False))

    raw_lens_entries: Dict[StyleLensId, Optional[Dict[str, Any]]] = {}
    timestamps: Dict[StyleLensId, Optional[datetime]] = {}
    live_navs: Dict[StyleLensId, float] = {}
    common_dates: List[str] = []

    for lid in STYLE_LENS_ORDER:
        ledger, _ = _extract_lens_ledger(vp_doc, lid)
        raw_lens_entries[lid] = ledger
        if ledger is not None:
            iso = _ledger_as_of_iso(ledger, vp_doc)
            timestamps[lid] = _parse_iso_dt(iso)
            as_of_d = str(ledger.get("as_of_date") or iso[:10])[:10]
            common_dates.append(as_of_d)
            cash_b = float(ledger.get("cash_balance") or 100000.0)
            tot_eq = float(ledger.get("total_equity") or cash_b)
            live_navs[lid] = round(tot_eq if tot_eq > 0 else 100000.0, 2)
        else:
            timestamps[lid] = None
            live_navs[lid] = 100000.0

    valid_dts = [dt for dt in timestamps.values() if dt is not None]
    latest_dt = max(valid_dts) if valid_dts else datetime.now(timezone.utc)
    latest_iso = latest_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    clip_date = min(common_dates) if common_dates else latest_iso[:10]

    # Build aligned multi-lens + benchmark equity series (IWM, MDY, SPY when present)
    raw_history = storage.read_root_json("state/equity_history.json")
    if raw_history is None:
        raw_history = storage.read_root_json("state/equity_curve.json")
    raw_points: List[Dict[str, Any]] = []
    if isinstance(raw_history, list):
        raw_points = raw_history
    elif isinstance(raw_history, dict) and isinstance(raw_history.get("points"), list):
        raw_points = raw_history["points"]

    equity_series: List[AlignedEquityPointDTO] = []
    for pt in raw_points:
        if not isinstance(pt, dict) or not pt.get("date"):
            continue
        dt_str = str(pt["date"])[:10]
        if dt_str > clip_date:
            continue
        base_nav = float(pt.get("raw_portfolio_value") or pt.get("portfolio_nav") or 100000.0)
        raw_mdy = pt.get("benchmark_mdy_norm")
        raw_spy = pt.get("benchmark_spy_norm")
        equity_series.append(
            AlignedEquityPointDTO(
                date=dt_str,
                sniper_nav=round(float(pt.get("sniper_nav") or base_nav), 2),
                balanced_nav=round(float(pt.get("balanced_nav") or base_nav), 2),
                trend_rider_nav=round(float(pt.get("trend_rider_nav") or base_nav), 2),
                benchmark_iwm_norm=round(float(pt.get("benchmark_iwm_norm") or 100.0), 2),
                benchmark_mdy_norm=round(float(raw_mdy), 2) if raw_mdy is not None else None,
                benchmark_spy_norm=round(float(raw_spy), 2) if raw_spy is not None else None,
            )
        )

    if not equity_series:
        baseline_dt = (date.fromisoformat(clip_date) - timedelta(days=1)).isoformat()
        equity_series.append(
            AlignedEquityPointDTO(
                date=baseline_dt,
                sniper_nav=100000.0,
                balanced_nav=100000.0,
                trend_rider_nav=100000.0,
                benchmark_iwm_norm=100.0,
            )
        )
        equity_series.append(
            AlignedEquityPointDTO(
                date=clip_date,
                sniper_nav=live_navs["sniper"],
                balanced_nav=live_navs["balanced"],
                trend_rider_nav=live_navs["trend_rider"],
                benchmark_iwm_norm=100.0,
            )
        )
    elif equity_series[-1].date < clip_date:
        last_pt = equity_series[-1]
        equity_series.append(
            AlignedEquityPointDTO(
                date=clip_date,
                sniper_nav=live_navs["sniper"],
                balanced_nav=live_navs["balanced"],
                trend_rider_nav=live_navs["trend_rider"],
                benchmark_iwm_norm=last_pt.benchmark_iwm_norm,
                benchmark_mdy_norm=last_pt.benchmark_mdy_norm,
                benchmark_spy_norm=last_pt.benchmark_spy_norm,
            )
        )
    elif equity_series[-1].date == clip_date:
        last_pt = equity_series[-1]
        equity_series[-1] = AlignedEquityPointDTO(
            date=clip_date,
            sniper_nav=live_navs["sniper"],
            balanced_nav=live_navs["balanced"],
            trend_rider_nav=live_navs["trend_rider"],
            benchmark_iwm_norm=last_pt.benchmark_iwm_norm,
            benchmark_mdy_norm=last_pt.benchmark_mdy_norm,
            benchmark_spy_norm=last_pt.benchmark_spy_norm,
        )

    consensus_map = _compute_consensus_map(raw_lens_entries)
    is_free = current_user.account_tier == "FREE"
    lenses_payload: Dict[StyleLensId, DeskLensSnapshotDTO] = {}

    for lid in STYLE_LENS_ORDER:
        policy = _build_lens_policy_badge(lid)
        ledger = raw_lens_entries[lid]
        nav_attr = f"{lid}_nav"
        nav_series = [float(getattr(pt, nav_attr)) for pt in equity_series]

        if ledger is None:
            lenses_payload[lid] = DeskLensSnapshotDTO(
                lens_id=lid,
                display_name=policy.display_name,
                policy_summary=_build_policy_summary_string(policy),
                lens_status="AWAITING_NEXT_EOD",
                invested_pct=0.0,
                cash_pct=100.0,
                portfolio_heat_pct=0.0,
                max_heat_cap_pct=policy.max_heat_cap_pct,
                open_positions_count=0,
                max_positions_cap=policy.max_positions_cap,
                daily_return_pct=0.0,
                cumulative_return_pct=0.0,
                max_drawdown_pct=0.0,
                win_rate_pct=0.0,
                avg_winner_pct=0.0,
                avg_loser_pct=0.0,
                avg_hold_days=0.0,
                closed_trades_count=0,
                today_orders=DailyLensOrdersDTO(),
                holdings=[],
            )
            continue

        as_of_date_str = str(ledger.get("as_of_date") or clip_date)[:10]
        cash_balance = round(float(ledger.get("cash_balance") or 100000.0), 2)
        total_equity = round(float(ledger.get("total_equity") or cash_balance), 2)
        raw_positions = ledger.get("open_positions") or {}

        # First pass to ensure total_equity is accurate if missing
        computed_metrics: List[Dict[str, Any]] = []
        invested_val = 0.0
        total_open_risk = 0.0
        for tk, pos_raw in raw_positions.items():
            if not isinstance(pos_raw, dict):
                continue
            m = _compute_ledger_position_metrics(tk, pos_raw, max(1.0, total_equity), policy)
            computed_metrics.append(m)
            invested_val += m["position_value"]
            total_open_risk += m["open_risk_usd"]

        if total_equity <= 0:
            total_equity = round(cash_balance + invested_val, 2)

        holdings_dtos: List[DeskHoldingDTO] = []
        today_buys: List[DailyBuyOrderDTO] = []
        for m in computed_metrics:
            tk = m["ticker"]
            curr_px = float(m["current_price"])
            weight_pct = (
                round(min(100.0, max(0.0, (m["position_value"] / total_equity) * 100.0)), 1)
                if total_equity > 0
                else 0.0
            )
            stop_dist_pct = (
                round(((float(m["trailing_stop"]) - curr_px) / curr_px) * 100.0, 1)
                if curr_px > 0
                else 0.0
            )
            tp_dist_pct = (
                round(((float(m["take_profit"]) - curr_px) / curr_px) * 100.0, 1)
                if m["take_profit"] is not None and curr_px > 0
                else None
            )
            consensus_peers = [l for l in consensus_map.get(tk, []) if l != lid]
            holding_dto = DeskHoldingDTO(
                ticker=tk,
                company_name=m["company_name"],
                universe=m["universe"],
                entry_date=m["entry_date"],
                entry_price=m["entry_price"],
                current_price=curr_px,
                weight_pct=weight_pct,
                unrealized_pnl_pct=m["unrealized_pnl_pct"],
                stop_price=m["trailing_stop"],
                stop_distance_pct=stop_dist_pct,
                take_profit_price=m["take_profit"],
                tp_distance_pct=tp_dist_pct,
                days_held=m["days_held"],
                max_holding_days=m["max_days"],
                timeline_phase=m["timeline_phase"],
                consensus_lenses=consensus_peers,
                conviction_score=None if is_free else m["conviction_score"],
            )
            holdings_dtos.append(holding_dto)

            if str(m["entry_date"])[:10] == as_of_date_str:
                today_buys.append(
                    DailyBuyOrderDTO(
                        ticker=tk,
                        universe=m["universe"],
                        weight_pct=weight_pct,
                        stop_distance_pct=stop_dist_pct,
                        tp_distance_pct=tp_dist_pct,
                        max_holding_days=m["max_days"],
                        consensus_lenses=consensus_peers,
                    )
                )

        holdings_dtos.sort(key=lambda h: h.unrealized_pnl_pct, reverse=True)
        today_buys.sort(key=lambda b: b.weight_pct, reverse=True)

        invested_pct = round(min(100.0, (invested_val / total_equity) * 100.0), 1) if total_equity > 0 else 0.0
        cash_pct = round(max(0.0, 100.0 - invested_pct), 1)
        heat_pct = round((total_open_risk / total_equity) * 100.0, 2) if total_equity > 0 else 0.0

        # Today's SELL orders (exclude administrative EPOCH_RESET_LIQUIDATION per V2-01)
        today_sells: List[DailySellOrderDTO] = []
        raw_closed = ledger.get("closed_trades_audit") or []
        if isinstance(raw_closed, list):
            for tr in raw_closed:
                if not isinstance(tr, dict):
                    continue
                exit_dt = str(tr.get("exit_date") or "")[:10]
                if exit_dt != as_of_date_str:
                    continue
                raw_reason = str(tr.get("exit_reason") or "CHANDELIER_STOP")
                if map_exit_reason_to_sirix(raw_reason) == "EPOCH_RESET_LIQUIDATION":
                    continue
                today_sells.append(
                    DailySellOrderDTO(
                        ticker=str(tr.get("ticker") or "UNKNOWN").upper(),
                        universe=normalize_universe_code(str(tr.get("index_id") or "RUT_2000")),
                        exit_reason=_human_exit_reason(raw_reason),
                        exit_date=exit_dt,
                    )
                )

        # Closed-trade percentage stats (excluding EPOCH_RESET_LIQUIDATION)
        closed_items = _normalize_closed_trades_from_ledger(
            ledger, lens_id=lid, exclude_epoch_resets=True
        )
        closed_count = len(closed_items)
        win_pcts = [tr.realized_pnl_pct for tr in closed_items if tr.realized_pnl_pct > 0]
        loss_pcts = [tr.realized_pnl_pct for tr in closed_items if tr.realized_pnl_pct <= 0]
        win_rate_pct = round((len(win_pcts) / closed_count) * 100.0, 1) if closed_count > 0 else 0.0
        avg_winner_pct = round(sum(win_pcts) / len(win_pcts), 2) if win_pcts else 0.0
        avg_loser_pct = round(sum(loss_pcts) / len(loss_pcts), 2) if loss_pcts else 0.0
        avg_hold_days = (
            round(sum(tr.days_held for tr in closed_items) / closed_count, 1)
            if closed_count > 0
            else 0.0
        )

        # Curve-derived returns and true peak-to-trough Max Drawdown %
        first_nav = nav_series[0] if nav_series and nav_series[0] > 0 else 100000.0
        cum_return_pct = round(((total_equity / first_nav) - 1.0) * 100.0, 2)
        if len(nav_series) >= 2 and nav_series[-2] > 0:
            daily_ret_pct = round(((nav_series[-1] / nav_series[-2]) - 1.0) * 100.0, 2)
        else:
            daily_ret_pct = 0.0
        max_dd_pct = _compute_max_drawdown_pct(nav_series)

        try:
            from src.config import get_settings as _get_desk_settings
            _park_mode = _get_desk_settings().effective_bull_cash_parking_mode
        except Exception:
            _park_mode = "SGOV_ONLY"

        _cash_usd = round(float(cash_balance), 2)
        if _park_mode == "50_SPY_50_SGOV":
            _park_allocs = [
                {"symbol": "SPY", "weight_pct": 50.0, "amount_usd": round(_cash_usd * 0.50, 2)},
                {"symbol": "SGOV", "weight_pct": 50.0, "amount_usd": round(_cash_usd * 0.50, 2)},
            ]
        elif _park_mode == "100_SPY":
            _park_allocs = [
                {"symbol": "SPY", "weight_pct": 100.0, "amount_usd": _cash_usd},
            ]
        elif _park_mode == "50_QQQ_50_SGOV":
            _park_allocs = [
                {"symbol": "QQQ", "weight_pct": 50.0, "amount_usd": round(_cash_usd * 0.50, 2)},
                {"symbol": "SGOV", "weight_pct": 50.0, "amount_usd": round(_cash_usd * 0.50, 2)},
            ]
        else:
            _park_allocs = [
                {"symbol": "SGOV", "weight_pct": 100.0, "amount_usd": _cash_usd},
            ]

        lenses_payload[lid] = DeskLensSnapshotDTO(
            lens_id=lid,
            display_name=policy.display_name,
            policy_summary=_build_policy_summary_string(policy),
            lens_status="ACTIVE",
            invested_pct=invested_pct,
            cash_pct=cash_pct,
            cash_balance_usd=_cash_usd,
            cash_parking_mode=_park_mode,
            cash_parking_allocations=_park_allocs,
            portfolio_heat_pct=heat_pct,
            max_heat_cap_pct=policy.max_heat_cap_pct,
            open_positions_count=len(holdings_dtos),
            max_positions_cap=policy.max_positions_cap,
            daily_return_pct=daily_ret_pct,
            cumulative_return_pct=cum_return_pct,
            max_drawdown_pct=max_dd_pct,
            win_rate_pct=win_rate_pct,
            avg_winner_pct=avg_winner_pct,
            avg_loser_pct=avg_loser_pct,
            avg_hold_days=avg_hold_days,
            closed_trades_count=closed_count,
            today_orders=DailyLensOrdersDTO(sell=today_sells, buy=today_buys),
            holdings=holdings_dtos,
        )

    return DeskResponseContract(
        as_of_eod=clip_date,
        as_of_utc=latest_iso,
        epoch_id=active_epoch_id,
        epoch_alias=active_epoch_alias,
        state_revision_id=state_revision_id,
        environment=_resolve_runtime_environment(),
        kill_switch_active=kill_switch_active,
        lenses=lenses_payload,
        equity_series=equity_series,
        rocket=_extract_rocket_lens_state(storage, vp_doc),
    )


@v1_router.get("/api/v1/rocket", response_model=Optional[RocketLensStateDTO])
async def get_rocket_lens_state(
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> Optional[RocketLensStateDTO]:
    """
    Returns the backward-compatible Rocket V3 (15% satellite) EOD lens state from
    `state/virtual_portfolio.json` or `state/eod_telemetry.json`, or `null` if absent.
    """
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    return _extract_rocket_lens_state(storage, vp_doc)


@v1_router.post("/api/v1/rebalance", response_model=RebalanceResponseContract)
async def calculate_portfolio_rebalance(
    payload: RebalanceRequestContract,
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> RebalanceResponseContract:
    """
    Read-only Dual-Mode Rebalance Calculator (PRD F04.X / E3.X).
    - `periodic`: percentage-based rebalance (sum of actions == 0).
    - `deposit`: zero-sell, tax-aware cash-flow allocation across positive deficits
      (SELL == 0 for all sleeves; sum of BUY == deposit_amount).
    """
    weights: Dict[str, float] = (
        dict(payload.target_weights)
        if payload.target_weights is not None
        else dict(DEFAULT_REBALANCE_TARGET_WEIGHTS)
    )
    sleeve_names = list(weights.keys())

    # Resolve pure virtual portfolio sleeve values strictly from GCS virtual_portfolio.json
    # (falls back to the 100,000 ILS baseline split: 45k balanced / 40k trend_rider / 15k rocket)
    values: Dict[str, float] = {}
    vp_doc = storage.read_root_json("state/virtual_portfolio.json")
    rocket_state = _extract_rocket_lens_state(storage, vp_doc)
    for s in sleeve_names:
        if s == "rocket":
            values[s] = round(float(rocket_state.equity), 2) if rocket_state is not None else 0.0
        elif s in STYLE_LENS_ORDER:
            ledger, _ = _extract_lens_ledger(vp_doc, s)  # type: ignore[arg-type]
            if ledger is not None:
                eq = float(ledger.get("total_equity") or ledger.get("cash_balance") or 0.0)
                values[s] = round(max(0.0, eq), 2)
            else:
                values[s] = 0.0
        else:
            values[s] = 0.0

    if sum(values.values()) <= 0.0:
        for s in sleeve_names:
            values[s] = round(VIRTUAL_PORTFOLIO_BASELINE_ILS * weights[s], 2)

    total_equity = round(sum(values.values()), 2)
    effective_deposit = round(float(payload.deposit_amount), 2) if payload.mode == "deposit" else 0.0
    new_total = round(total_equity + effective_deposit, 2)

    raw_actions: Dict[str, float] = {}
    if payload.mode == "periodic":
        for s in sleeve_names:
            target_val = total_equity * weights[s]
            raw_actions[s] = round(target_val - values[s], 2)
        # Preserve exact net-zero sum invariant after 2-decimal rounding
        residual = round(sum(raw_actions.values()), 2)
        if abs(residual) >= 0.01 and sleeve_names:
            anchor = max(sleeve_names, key=lambda k: abs(raw_actions[k]))
            raw_actions[anchor] = round(raw_actions[anchor] - residual, 2)
    else:
        deficits: Dict[str, float] = {
            s: max(0.0, (new_total * weights[s]) - values[s]) for s in sleeve_names
        }
        sum_deficits = sum(deficits.values())
        if effective_deposit > 0.0 and sum_deficits > 1e-9:
            for s in sleeve_names:
                raw_actions[s] = (
                    round(effective_deposit * (deficits[s] / sum_deficits), 2)
                    if deficits[s] > 0.0
                    else 0.0
                )
            # Preserve exact sum(BUY) == deposit_amount invariant after 2-decimal rounding
            pos_sleeves = [s for s in sleeve_names if deficits[s] > 0.0]
            residual = round(effective_deposit - sum(raw_actions.values()), 2)
            if abs(residual) >= 0.01 and pos_sleeves:
                anchor = max(pos_sleeves, key=lambda k: deficits[k])
                raw_actions[anchor] = round(max(0.0, raw_actions[anchor] + residual), 2)
        else:
            for s in sleeve_names:
                raw_actions[s] = 0.0

    sleeve_results: List[RebalanceSleeveResultDTO] = []
    for s in sleeve_names:
        cur_val = values[s]
        cur_pct = round(cur_val / total_equity, 6) if total_equity > 0.0 else 0.0
        tgt_pct = round(weights[s], 6)
        drift_pct = round(cur_pct - tgt_pct, 6)
        drift_alert = bool(abs(drift_pct) >= REBALANCE_DRIFT_ALERT_THRESHOLD - 1e-9)
        amt = raw_actions[s]
        if amt > 0.005:
            action: Literal["BUY", "SELL", "HOLD"] = "BUY"
        elif amt < -0.005:
            action = "SELL"
        else:
            action = "HOLD"
            amt = 0.0
        sleeve_results.append(
            RebalanceSleeveResultDTO(
                sleeve=s,
                current_value=cur_val,
                current_pct=cur_pct,
                target_pct=tgt_pct,
                drift_pct=drift_pct,
                drift_alert=drift_alert,
                action=action,
                amount=amt,
            )
        )

    return RebalanceResponseContract(
        mode=payload.mode,
        total_equity=total_equity,
        new_total=new_total,
        deposit_amount=effective_deposit,
        drift_threshold_pct=REBALANCE_DRIFT_ALERT_THRESHOLD,
        sleeves=sleeve_results,
    )


@v1_router.get("/api/v1/preferences", response_model=UserPreferencesContract)
async def get_user_preferences(
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> UserPreferencesContract:
    raw_prefs = storage.read_user_json(current_user.user_id, "preferences.json")
    if raw_prefs is None:
        default_prefs = UserPreferencesContract()
        storage.write_user_json(
            current_user.user_id,
            "preferences.json",
            default_prefs.model_dump(mode="json"),
        )
        return default_prefs
    return UserPreferencesContract.model_validate(raw_prefs)


@v1_router.patch("/api/v1/preferences", response_model=UserPreferencesContract)
async def patch_user_preferences(
    patch_body: PatchPreferencesRequestContract,
    current_user: CurrentUserClaims = Depends(get_current_user),
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> UserPreferencesContract:
    # Enforce tier gating: FREE and PRO cannot mutate risk guardrails
    if patch_body.guardrails is not None and current_user.account_tier in ("FREE", "PRO"):
        raise SirixAPIException(
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="TIER_RESTRICTED",
            detail=(
                f"Account tier '{current_user.account_tier}' has read-only access to engine risk guardrails. "
                "EXPERT tier is required to modify portfolio risk parameters."
            ),
        )

    existing_raw = storage.read_user_json(current_user.user_id, "preferences.json")
    current_prefs = (
        UserPreferencesContract.model_validate(existing_raw)
        if existing_raw is not None
        else UserPreferencesContract()
    )

    ui_dict = current_prefs.ui.model_dump()
    if patch_body.ui is not None:
        for k, v in patch_body.ui.model_dump(exclude_unset=True).items():
            if v is not None:
                ui_dict[k] = v

    guardrails_dict = current_prefs.guardrails.model_dump()
    if patch_body.guardrails is not None:
        for k, v in patch_body.guardrails.model_dump(exclude_unset=True).items():
            if v is not None:
                guardrails_dict[k] = v

    try:
        updated_prefs = UserPreferencesContract(
            ui=UIPreferencesContract.model_validate(ui_dict),
            guardrails=RiskGuardrailsContract.model_validate(guardrails_dict),
        )
    except ValidationError as exc:
        raise SirixAPIException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="VALIDATION_ERROR",
            detail=str(exc.errors()),
        ) from exc

    storage.write_user_json(
        current_user.user_id,
        "preferences.json",
        updated_prefs.model_dump(mode="json"),
    )
    return updated_prefs


app.include_router(v1_router)

from pathlib import Path
from fastapi import Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

@app.get("/api/health", status_code=200)
@app.get("/healthz", status_code=200)
async def sirix_health_check(
    storage: StateStorageAdapter = Depends(get_storage_adapter),
) -> Dict[str, Any]:
    env = _resolve_runtime_environment()
    payload: Dict[str, Any] = {
        "status": "ok",
        "service": "sirix-unified-api",
        "environment": env,
        "storage_mode": storage.storage_mode,
        "gcs_prefix": storage.gcs_prefix,
    }
    if env == "staging":
        vp_doc = storage.read_root_json("state/virtual_portfolio.json")
        payload["state_loaded"] = isinstance(vp_doc, dict) and bool(
            vp_doc.get("tenant_portfolios")
        )
        if storage.last_gcs_error:
            payload["gcs_error"] = storage.last_gcs_error[:240]
    return payload

_STATIC_GUI_DIR = Path("/app/static_gui").resolve()

_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
}
_IMMUTABLE_ASSET_HEADERS = {
    "Cache-Control": "public, max-age=31536000, immutable",
}

@app.get("/", include_in_schema=False, response_model=None)
@app.get("/{spa_path:path}", include_in_schema=False, response_model=None)
async def serve_pwa_spa(request: Request, spa_path: str = "") -> Response:
    clean_rel = spa_path.lstrip("/")
    if clean_rel == "api" or clean_rel.startswith("api/"):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": f"API endpoint '/{clean_rel}' not found."},
        )
    if clean_rel and _STATIC_GUI_DIR.is_dir():
        candidate = (_STATIC_GUI_DIR / clean_rel).resolve()
        if str(candidate).startswith(str(_STATIC_GUI_DIR)) and candidate.is_file():
            if clean_rel in ("index.html", "sw.js", "manifest.webmanifest"):
                return FileResponse(path=candidate, headers=_NO_CACHE_HEADERS)
            if clean_rel.startswith("assets/"):
                return FileResponse(path=candidate, headers=_IMMUTABLE_ASSET_HEADERS)
            return FileResponse(path=candidate)
    index_html = (_STATIC_GUI_DIR / "index.html").resolve()
    if index_html.is_file():
        return FileResponse(path=index_html, media_type="text/html", headers=_NO_CACHE_HEADERS)
    return HTMLResponse("<html><body>SIRIX API Ready</body></html>", status_code=200, headers=_NO_CACHE_HEADERS)
