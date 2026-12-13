from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Tuple, Union
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
    computed_field,
)

# =============================================================================
# 1. MULTI-TENANT IDENTITY & RBAC SCHEMAS (Zero-Override SaaS Governance)
# =============================================================================


class UserRole(str, Enum):
    """
    Role-Based Access Control (RBAC) tiers.
    - ADMIN: System owner; can manage Index Registry and global system parameters.
             Still strictly bound to the Zero-Override Rule for trade execution.
    - SUBSCRIBER: Multi-tenant read-only consumer; views assigned virtual portfolio,
                  signals, and daily telemetry reports.
    """

    ADMIN = "ADMIN"
    SUBSCRIBER = "SUBSCRIBER"


class UserIdentitySchema(BaseModel):
    """Immutable multi-tenant user identity record."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    user_id: UUID = Field(
        default_factory=uuid4,
        description="Globally unique tenant identifier",
    )
    email: EmailStr = Field(
        ...,
        description="Verified tenant email address used for authentication",
    )
    password_hash: str = Field(
        ...,
        min_length=20,
        description="Bcrypt/Argon2 salted password hash (never plaintext)",
    )
    role: UserRole = Field(
        default=UserRole.SUBSCRIBER,
        description="RBAC authorization tier",
    )
    is_active: bool = Field(
        default=True,
        description="Account activation flag",
    )
    telegram_chat_id: Optional[str] = Field(
        default=None,
        description="Optional tenant-specific Telegram chat ID for daily HTML reports",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC creation timestamp",
    )


class JWTTokenPayload(BaseModel):
    """Stateless JWT claim payload for API/UI session verification."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sub: str = Field(
        ...,
        min_length=1,
        description="Subject claim (stringified user_id UUID)",
    )
    role: UserRole = Field(
        ...,
        description="Tenant RBAC role encoded in token",
    )
    exp: int = Field(
        ...,
        gt=0,
        description="Expiration timestamp (Unix epoch seconds)",
    )
    iat: int = Field(
        ...,
        gt=0,
        description="Issued-at timestamp (Unix epoch seconds)",
    )

    @model_validator(mode="after")
    def validate_token_timestamps(self) -> JWTTokenPayload:
        if self.exp <= self.iat:
            raise ValueError(
                f"JWT expiration (exp={self.exp}) must be strictly greater than issued-at (iat={self.iat})."
            )
        return self


# =============================================================================
# 1B. MULTI-LENS STYLE PARLIAMENT SCHEMAS (Extension E.2)
# =============================================================================

StyleLensId = Literal["sniper", "balanced", "trend_rider"]

STYLE_LENS_ORDER: Tuple[StyleLensId, ...] = ("sniper", "balanced", "trend_rider")

SNIPER_PORTFOLIO_ID: UUID = UUID("00000000-0000-4000-8000-000000000201")
BALANCED_PORTFOLIO_ID: UUID = UUID("00000000-0000-4000-8000-000000000101")
TREND_RIDER_PORTFOLIO_ID: UUID = UUID("00000000-0000-4000-8000-000000000203")

LENS_PORTFOLIO_IDS: Dict[StyleLensId, UUID] = {
    "sniper": SNIPER_PORTFOLIO_ID,
    "balanced": BALANCED_PORTFOLIO_ID,
    "trend_rider": TREND_RIDER_PORTFOLIO_ID,
}

PORTFOLIO_ID_TO_LENS: Dict[UUID, StyleLensId] = {
    uid: lens for lens, uid in LENS_PORTFOLIO_IDS.items()
}


class StylePolicyConfig(BaseModel):
    """Deterministic execution and risk policy for a single Style Lens in the Parliament."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lens_id: StyleLensId
    display_name: str
    min_primary_score: float = Field(..., ge=50.0, le=100.0)
    min_ev_r_multiple: float = Field(..., ge=0.0, le=5.0)
    max_portfolio_heat_pct: float = Field(..., gt=0.0, le=15.0)
    max_open_positions: int = Field(..., ge=1, le=25)
    max_position_notional_pct: float = Field(..., gt=0.0, le=1.0)
    k_stop_atr: float = Field(..., gt=0.5, le=10.0)
    k_profit_atr: Optional[float] = Field(default=None, gt=1.0, le=50.0)
    max_holding_bars: int = Field(..., ge=1, le=252)
    chandelier_atr_mult: float = Field(..., gt=0.5, le=10.0)

    @property
    def max_portfolio_heat_fraction(self) -> float:
        """
        Normalizes `max_portfolio_heat_pct` to a decimal ratio in `(0.0, 0.15]`
        whether configured as a percentage (e.g. `5.0` -> `0.05`, `6.0` -> `0.06`)
        or already as a decimal ratio (e.g. `0.05`, `0.06`).
        """
        if self.max_portfolio_heat_pct > 0.15:
            return round(self.max_portfolio_heat_pct / 100.0, 6)
        return round(self.max_portfolio_heat_pct, 6)


DEFAULT_STYLE_POLICIES: Dict[StyleLensId, StylePolicyConfig] = {
    "sniper": StylePolicyConfig(
        lens_id="sniper",
        display_name="🎯 Sniper",
        min_primary_score=88.0,
        min_ev_r_multiple=0.35,
        max_portfolio_heat_pct=5.0,
        max_open_positions=4,
        max_position_notional_pct=0.25,
        k_stop_atr=1.5,
        k_profit_atr=3.5,
        max_holding_bars=10,
        chandelier_atr_mult=2.0,
    ),
    "balanced": StylePolicyConfig(
        lens_id="balanced",
        display_name="⚖️ Balanced",
        min_primary_score=75.0,
        min_ev_r_multiple=0.0,
        max_portfolio_heat_pct=6.0,
        max_open_positions=10,
        max_position_notional_pct=0.15,
        k_stop_atr=2.0,
        k_profit_atr=4.5,
        max_holding_bars=14,
        chandelier_atr_mult=2.5,
    ),
    "trend_rider": StylePolicyConfig(
        lens_id="trend_rider",
        display_name="🌊 Trend Rider",
        min_primary_score=75.0,
        min_ev_r_multiple=0.0,
        max_portfolio_heat_pct=6.0,
        max_open_positions=8,
        max_position_notional_pct=0.15,
        k_stop_atr=2.5,
        k_profit_atr=None,
        max_holding_bars=60,
        chandelier_atr_mult=3.5,
    ),
}


CALIBRATED_STYLE_POLICIES: Dict[StyleLensId, StylePolicyConfig] = {
    "sniper": DEFAULT_STYLE_POLICIES["sniper"],
    "balanced": StylePolicyConfig(
        lens_id="balanced",
        display_name="⚖️ Balanced",
        min_primary_score=82.0,
        min_ev_r_multiple=0.20,
        max_portfolio_heat_pct=6.0,
        max_open_positions=6,
        max_position_notional_pct=0.15,
        k_stop_atr=2.0,
        k_profit_atr=4.5,
        max_holding_bars=14,
        chandelier_atr_mult=3.0,
    ),
    "trend_rider": DEFAULT_STYLE_POLICIES["trend_rider"],
}


def get_style_policy(
    lens_id: Union[StyleLensId, str],
    *,
    calibrated: bool = False,
) -> StylePolicyConfig:
    """Returns the canonical `StylePolicyConfig` for the given style lens identifier."""
    normalized = str(lens_id).strip().lower()
    table = CALIBRATED_STYLE_POLICIES if calibrated else DEFAULT_STYLE_POLICIES
    if normalized not in table:
        raise KeyError(
            f"Unknown StyleLensId '{lens_id}'. Valid lenses: {list(STYLE_LENS_ORDER)}."
        )
    return table[normalized]  # type: ignore[index]


# =============================================================================
# 2. MODULAR INDEX REGISTRY SCHEMAS (config/index_registry.json)
# =============================================================================


class IndexTier(str, Enum):
    """Market-capitalization / liquidity tier classification for index universes."""

    SMALL_CAP = "SMALL_CAP"
    MID_CAP = "MID_CAP"
    LARGE_CAP = "LARGE_CAP"


class IndexConfigSchema(BaseModel):
    """
    Configuration schema for a plug-and-play equity index universe.
    Loaded dynamically from `config/index_registry.json`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    index_id: str = Field(
        ...,
        min_length=2,
        max_length=32,
        pattern=r"^[A-Z0-9_]+$",
        description="Canonical index identifier (e.g., RUT_2000, SP_400, SP_500)",
    )
    display_name: str = Field(
        ...,
        min_length=2,
        max_length=80,
        description="Human-readable index name",
    )
    benchmark_ticker: str = Field(
        ...,
        min_length=1,
        max_length=12,
        pattern=r"^[A-Z0-9\.\-]+$",
        description="Benchmark ETF ticker for relative strength calculation (e.g., IWM, MDY, SPY)",
    )
    tier: IndexTier = Field(
        ...,
        description="Liquidity & volatility tier classification",
    )
    is_active: bool = Field(
        default=True,
        description="Whether the daily EOD pipeline actively screens this index",
    )

    # --- Liquidity & Microstructure Gates ---
    min_price: float = Field(
        default=5.0,
        ge=1.0,
        le=500.0,
        description="Minimum closing price ($5.00 default to filter penny-stock microstructure noise)",
    )
    min_adv_30d: int = Field(
        default=500_000,
        ge=50_000,
        description="Minimum 30-day average daily share volume",
    )
    max_relative_spread: float = Field(
        default=0.005,
        gt=0.0,
        le=0.05,
        description="Maximum allowable relative bid-ask spread ((Ask - Bid)/Mid <= 0.5%)",
    )

    # --- Momentum & Volume Surge Thresholds ---
    volume_surge_multiplier: float = Field(
        default=1.8,
        ge=1.0,
        le=10.0,
        description="Minimum institutional volume breakout ratio vs 20-day mean volume (1.8x default)",
    )
    weight_momentum: float = Field(
        default=0.45,
        ge=0.0,
        le=1.0,
        description="Composite score weight w1 for volatility-adjusted momentum",
    )
    weight_volume: float = Field(
        default=0.35,
        ge=0.0,
        le=1.0,
        description="Composite score weight w2 for volume breakout z-score",
    )
    weight_rs: float = Field(
        default=0.20,
        ge=0.0,
        le=1.0,
        description="Composite score weight w3 for relative strength vs index benchmark",
    )

    # --- Triple-Barrier Multipliers ---
    k_stop_atr: float = Field(
        default=2.0,
        ge=0.5,
        le=5.0,
        description="Lower stop-loss barrier ATR(14) multiplier (e.g., 2.0 * ATR_14)",
    )
    k_profit_atr: float = Field(
        default=6.0,
        ge=1.5,
        le=15.0,
        description="Upper take-profit barrier ATR(14) multiplier (enforces >= 3:1 R:R when k_stop=2.0)",
    )
    max_holding_bars: int = Field(
        default=14,
        ge=3,
        le=252,
        description="Vertical time barrier in trading bars (14 trading days default)",
    )

    # --- Universe Constituent Sourcing ---
    static_tickers: List[str] = Field(
        default_factory=list,
        description="Optional curated or fallback constituent ticker list for the index",
    )
    wikipedia_url: Optional[str] = Field(
        default=None,
        description="Optional Wikipedia/public constituent table URL for dynamic index scraping",
    )
    wikipedia_table_index: int = Field(
        default=0,
        ge=0,
        description="Table index when parsing constituent tables from URL",
    )
    wikipedia_symbol_column: str = Field(
        default="Symbol",
        description="Column header containing ticker symbols in the scraped constituent table",
    )

    @field_validator("static_tickers", mode="before")
    @classmethod
    def normalize_static_tickers(cls, v: Optional[List[str]]) -> List[str]:
        if not v:
            return []
        cleaned: List[str] = []
        seen: set[str] = set()
        for raw_ticker in v:
            ticker = str(raw_ticker).strip().upper().replace(".", "-")
            if ticker and ticker not in seen:
                seen.add(ticker)
                cleaned.append(ticker)
        return cleaned

    @model_validator(mode="after")
    def validate_weights_and_barriers(self) -> IndexConfigSchema:
        weight_sum = round(
            self.weight_momentum + self.weight_volume + self.weight_rs, 6
        )
        if abs(weight_sum - 1.0) > 1e-4:
            raise ValueError(
                f"Composite score weights must sum to 1.0 (got {weight_sum:.6f} for index '{self.index_id}')."
            )
        if self.k_profit_atr < 2.0 * self.k_stop_atr:
            raise ValueError(
                f"Asymmetric reward-to-risk violation in '{self.index_id}': "
                f"k_profit_atr ({self.k_profit_atr}) must be at least 2.0x k_stop_atr ({self.k_stop_atr})."
            )
        return self


# =============================================================================
# 3. QUANTITATIVE SIGNAL & 500-DAY META-LABELING SCHEMAS
# =============================================================================


class DirectionalSignalSchema(BaseModel):
    """
    Stage-1 Primary Directional Signal output before Meta-Labeling validation.
    Generated from vectorized feature engineering across the active index universe.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    signal_id: UUID = Field(
        default_factory=uuid4,
        description="Unique directional candidate identifier",
    )
    as_of_date: date = Field(
        ...,
        description="Trading session date (T_0) on which the EOD bar was evaluated",
    )
    ticker: str = Field(
        ...,
        min_length=1,
        max_length=12,
        pattern=r"^[A-Z0-9\.\-]+$",
        description="Normalized equity ticker symbol",
    )
    index_id: str = Field(
        ...,
        min_length=2,
        max_length=32,
        description="Originating index identifier from the Index Registry",
    )
    side: Literal[1] = Field(
        default=1,
        description="Long-only directional side (+1)",
    )
    close_price: float = Field(
        ...,
        gt=0.0,
        description="Adjusted closing price on T_0",
    )
    atr_14: float = Field(
        ...,
        gt=0.0,
        description="14-day Wilder Average True Range on T_0",
    )
    adv_30d: float = Field(
        ...,
        gt=0.0,
        description="30-day average daily share volume",
    )
    estimated_relative_spread: float = Field(
        default=0.001,
        ge=0.0,
        le=0.05,
        description="Estimated or observed relative bid-ask spread",
    )

    # --- Normalized Factor Components ---
    vol_adj_momentum: float = Field(
        ...,
        description="Volatility-adjusted 20-day momentum score M_i(t) = (Close_t - Close_{t-20}) / ATR_14",
    )
    volume_zscore: float = Field(
        ...,
        description="20-day volume breakout Z-score V_zscore(t)",
    )
    norm_relative_strength: float = Field(
        ...,
        description="Volatility-normalized 20-day excess return vs index benchmark ETF",
    )
    primary_score: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Percentile-scaled composite directional ranking score in [0, 100]",
    )


class MetaLabeledSignalSchema(BaseModel):
    """
    Stage-2 Meta-Labeling & 500-Day Walk-Forward Validation output.
    Determines conviction probability P_meta in [0.0, 1.0], historical EV,
    and whether the signal passes the expected-value veto gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    primary_signal: DirectionalSignalSchema = Field(
        ...,
        description="Underlying Stage-1 directional signal",
    )
    backtest_lookback_days: int = Field(
        default=500,
        ge=120,
        le=2000,
        description="Rolling trading-day lookback window used for walk-forward evaluation (500 days default)",
    )
    historical_sample_size: int = Field(
        default=0,
        ge=0,
        description="Number of analogous historical Triple-Barrier setups evaluated in the 500-day window",
    )
    historical_win_rate: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Empirical probability of hitting the upper take-profit barrier before stop/time expiry",
    )
    avg_win_r_multiple: float = Field(
        default=3.0,
        ge=0.0,
        description="Average realized positive R-multiple on winning historical setups",
    )
    avg_loss_r_multiple: float = Field(
        default=1.0,
        ge=0.0,
        description="Average realized negative R-multiple magnitude on losing historical setups",
    )
    round_trip_cost_r_multiple: float = Field(
        default=0.08,
        ge=0.0,
        description="Conservative slippage + spread friction penalty expressed in R-multiples",
    )
    historical_ev_r_multiple: float = Field(
        ...,
        description="Net expected value per unit of risk: EV = p*R_win - (1-p)*R_loss - C_round_trip",
    )
    meta_probability: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Calibrated Meta-Labeling success probability P_meta in [0.0, 1.0]",
    )
    meta_conviction_scalar: float = Field(
        ...,
        ge=0.0,
        le=1.5,
        description="Position risk-scaling multiplier derived from P_meta and historical EV",
    )
    is_approved: bool = Field(
        ...,
        description="True only if EV > 0, primary_score >= 75.0, and all microstructure gates pass",
    )
    veto_reason: Optional[str] = Field(
        default=None,
        description="Explicit human-readable audit reason if the signal was vetoed (is_approved=False)",
    )

    # --- Pre-Computed Triple-Barrier Levels for Approved Signals ---
    initial_stop_price: float = Field(
        ...,
        gt=0.0,
        description="Initial lower barrier price: Close_t - k_stop * ATR_14",
    )
    take_profit_price: Optional[float] = Field(
        default=None,
        gt=0.0,
        description="Upper take-profit barrier price: Close_t + k_profit * ATR_14 (or None for uncapped lens)",
    )
    max_holding_bars: int = Field(
        default=14,
        ge=1,
        le=252,
        description="Vertical time barrier in trading days",
    )

    @model_validator(mode="after")
    def validate_approval_invariants(self) -> MetaLabeledSignalSchema:
        entry_price = self.primary_signal.close_price
        if self.initial_stop_price >= entry_price:
            raise ValueError(
                f"initial_stop_price ({self.initial_stop_price}) must be strictly below entry_price ({entry_price})."
            )
        if self.take_profit_price is not None and self.take_profit_price <= entry_price:
            raise ValueError(
                f"take_profit_price ({self.take_profit_price}) must be strictly above entry_price ({entry_price})."
            )
        if self.is_approved and self.historical_ev_r_multiple <= 0.0:
            raise ValueError(
                f"Meta-Labeling invariant breach: signal for '{self.primary_signal.ticker}' cannot be approved "
                f"with non-positive historical_ev_r_multiple ({self.historical_ev_r_multiple})."
            )
        if not self.is_approved and not self.veto_reason:
            raise ValueError(
                "Vetoed signals (is_approved=False) must include a non-empty veto_reason."
            )
        return self


# =============================================================================
# 3B. GRANULAR SCREENING & META-LABELING AUDIT TELEMETRY SCHEMA
# =============================================================================


ScreeningDecisionStatus = Literal[
    "REJECTED_ALREADY_HELD",
    "REJECTED_LIQUIDITY_GATE",
    "REJECTED_PRIMARY_GATES",
    "REJECTED_TOP_N_CUTOFF",
    "VETOED_META_LABEL",
    "APPROVED_PENDING_ALLOCATION",
    "EXECUTED_BUY",
    "REJECTED_HEAT_OR_CAPACITY_CAP",
]


class TickerAuditRecordSchema(BaseModel):
    """
    Per-ticker granular screening, Meta-Labeling, and portfolio allocation
    audit record persisted to `data/state/latest_screening_audit.csv` (or
    `data/state/dry_run_screening_audit.csv` during dry runs).
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
    
class TickerAuditRecordSchema(BaseModel):
    """
    Per-ticker granular screening, Meta-Labeling, and portfolio allocation
    audit record persisted to `data/state/latest_screening_audit.csv` (or
    `data/state/dry_run_screening_audit.csv` during dry runs).
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    as_of_date: date = Field(
        ...,
        description="Target EOD trading date (T_0) evaluated",
    )
    ticker: str = Field(
        ...,
        min_length=1,
        max_length=12,
        description="Normalized equity ticker symbol",
    )
    index_id: str = Field(
        ...,
        min_length=2,
        max_length=32,
        description="Originating index identifier from the Index Registry",
    )
    data_provider: str = Field(
        default="alpaca",
        description="Active market data source used for evaluation ('alpaca' or 'yfinance_fallback')",
    )
    close_price: float = Field(
        default=0.0,
        ge=0.0,
        description="Closing price on T_0 (0.0 if history missing)",
    )
    sma_20: float = Field(
        default=0.0,
        ge=0.0,
        description="20-day Simple Moving Average of Close",
    )
    sma_50: float = Field(
        default=0.0,
        ge=0.0,
        description="50-day Simple Moving Average of Close",
    )
    sma_200: float = Field(
        default=0.0,
        ge=0.0,
        description="200-day Simple Moving Average of Close",
    )
    rsi_14: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="14-day Wilder Relative Strength Index in [0, 100]",
    )
    atr_14: float = Field(
        default=0.0,
        ge=0.0,
        description="14-day Wilder Average True Range",
    )
    atr_pct: float = Field(
        default=0.0,
        ge=0.0,
        description="Normalized ATR percentage of Close ((ATR_14 / Close) * 100)",
    )
    adv_30d: float = Field(
        default=0.0,
        ge=0.0,
        description="30-day average daily share volume",
    )
    vol_surge_ratio: float = Field(
        default=0.0,
        ge=0.0,
        description="Volume surge ratio on T_0 (Volume_t / Vol_Mean_20)",
    )
    volume_zscore: float = Field(
        default=0.0,
        description="20-day volume breakout Z-score",
    )
    vol_adj_momentum: float = Field(
        default=0.0,
        description="Volatility-adjusted 20-day momentum score",
    )
    norm_relative_strength: float = Field(
        default=0.0,
        description="Volatility-normalized 20-day excess return vs benchmark ETF",
    )
    primary_score: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Composite directional ranking score in [0, 100]",
    )
    meta_probability: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Calibrated Meta-Labeling probability P_meta in [0.0, 1.0] if backtested",
    )
    historical_win_rate: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="500-day walk-forward historical win rate if backtested",
    )
    historical_ev_r_multiple: Optional[float] = Field(
        default=None,
        description="500-day walk-forward expected value (EV) in R-multiples if backtested",
    )
    historical_sample_size: int = Field(
        default=0,
        ge=0,
        description="Number of historical Triple-Barrier setups sampled in 500-day window",
    )
    decision_status: ScreeningDecisionStatus = Field(
        ...,
        description="Canonical pipeline funnel stage decision status",
    )
    rejection_reason: str = Field(
        default="PASSED_ALL_GATES",
        min_length=1,
        description="Human-readable explanation of gate outcome or rejection/veto reason",
    )
    @computed_field
    @property
    def historical_ev_r(self) -> Optional[float]:
        return self.historical_ev_r_multiple
    
    meta_conviction_scalar: Optional[float] = Field(
        default=None,
        description="Meta-Labeling position sizing conviction scalar",
    )
    proposed_stop_loss: Optional[float] = Field(
        default=None,
        description="Proposed Triple-Barrier stop-loss price",
    )
    proposed_take_profit: Optional[float] = Field(
        default=None,
        description="Proposed Triple-Barrier take-profit price",
    )
# =============================================================================
# 4. TRIPLE-BARRIER VIRTUAL PORTFOLIO & STATE PERSISTENCE SCHEMAS
# =============================================================================


class ExitReason(str, Enum):
    """Canonical exit trigger classification for Triple-Barrier position lifecycle."""

    UPPER_BARRIER_TP = "UPPER_BARRIER_TP"
    LOWER_BARRIER_SL = "LOWER_BARRIER_SL"
    VERTICAL_BARRIER_TIME = "VERTICAL_BARRIER_TIME"
    CORPORATE_ACTION_INVALIDATION = "CORPORATE_ACTION_INVALIDATION"


class TripleBarrierPositionSchema(BaseModel):
    """
    Active virtual position managed under the Triple-Barrier & Chandelier Ratchet protocol.
    Strictly enforces the Monotonic Trailing Stop Ratchet Invariant:
    `trailing_stop_price` can NEVER decrease once a position is opened.
    Supports `take_profit_price=None` for uncapped trend-following lenses (`trend_rider`).
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    position_id: UUID = Field(
        default_factory=uuid4,
        description="Unique position ledger identifier",
    )
    ticker: str = Field(
        ...,
        min_length=1,
        max_length=12,
        pattern=r"^[A-Z0-9\.\-]+$",
        description="Normalized equity ticker symbol",
    )
    index_id: str = Field(
        ...,
        min_length=2,
        max_length=32,
        description="Originating index identifier",
    )
    lens_id: Optional[StyleLensId] = Field(
        default=None,
        description="Optional Style Parliament lens identifier ('sniper', 'balanced', 'trend_rider')",
    )
    entry_date: date = Field(
        ...,
        description="Execution entry date",
    )
    entry_price: float = Field(
        ...,
        gt=0.0,
        description="Execution entry price per share",
    )
    shares: int = Field(
        ...,
        ge=1,
        description="Whole integer share quantity (floor-rounded via ATR risk sizing)",
    )
    entry_atr: float = Field(
        ...,
        gt=0.0,
        description="ATR(14) at position entry",
    )
    initial_stop_price: float = Field(
        ...,
        gt=0.0,
        description="Immutable initial stop-loss barrier at entry (Price_entry - k_stop * ATR_14)",
    )
    trailing_stop_price: float = Field(
        ...,
        gt=0.0,
        description="Dynamic Chandelier trailing stop price (strictly non-decreasing: Stop_t >= Stop_{t-1})",
    )
    highest_close_since_entry: float = Field(
        ...,
        gt=0.0,
        description="Highest observed closing price since position entry for Chandelier ratchet calculation",
    )
    take_profit_price: Optional[float] = Field(
        default=None,
        gt=0.0,
        description="Upper profit-taking barrier (Price_entry + k_profit * ATR_14), or None for uncapped trend lenses",
    )
    current_price: float = Field(
        ...,
        gt=0.0,
        description="Latest mark-to-market closing price",
    )
    bars_held: int = Field(
        default=0,
        ge=0,
        description="Number of completed trading sessions held since entry",
    )
    max_holding_bars: int = Field(
        default=14,
        ge=1,
        le=252,
        description="Vertical time barrier in trading sessions",
    )
    initial_risk_dollars: float = Field(
        ...,
        gt=0.0,
        description="Initial dollar risk at entry: shares * (entry_price - initial_stop_price)",
    )
    meta_conviction_scalar: float = Field(
        default=1.0,
        gt=0.0,
        le=1.5,
        description="Meta-Labeling conviction scalar applied at entry",
    )

    @property
    def market_value(self) -> float:
        """Current mark-to-market position value in USD."""
        return round(self.shares * self.current_price, 2)

    @property
    def cost_basis(self) -> float:
        """Total entry cost basis in USD."""
        return round(self.shares * self.entry_price, 2)

    @property
    def unrealized_pnl_dollars(self) -> float:
        """Unrealized profit/loss in USD."""
        return round(self.shares * (self.current_price - self.entry_price), 2)

    @property
    def unrealized_pnl_pct(self) -> float:
        """Unrealized profit/loss as a decimal ratio (e.g., 0.052 = +5.2%)."""
        return round((self.current_price - self.entry_price) / self.entry_price, 6)

    @property
    def unrealized_r_multiple(self) -> float:
        """Current unrealized return expressed as an R-multiple of initial dollar risk."""
        if self.initial_risk_dollars <= 0.0:
            return 0.0
        return round(
            (self.shares * (self.current_price - self.entry_price))
            / self.initial_risk_dollars,
            3,
        )

    @property
    def current_open_risk_dollars(self) -> float:
        """
        Remaining downside risk to the active trailing stop.
        Once trailing_stop_price >= entry_price (breakeven or locked profit), open risk is $0.00.
        """
        per_share_risk = max(0.0, self.entry_price - self.trailing_stop_price)
        return round(self.shares * per_share_risk, 2)

    @model_validator(mode="after")
    def validate_barrier_ordering(self) -> TripleBarrierPositionSchema:
        if self.initial_stop_price >= self.entry_price:
            raise ValueError(
                f"initial_stop_price ({self.initial_stop_price}) must be strictly below entry_price ({self.entry_price})."
            )
        if (
            self.take_profit_price is not None
            and self.take_profit_price <= self.entry_price
        ):
            raise ValueError(
                f"take_profit_price ({self.take_profit_price}) must be strictly above entry_price ({self.entry_price})."
            )
        if self.trailing_stop_price + 1e-6 < self.initial_stop_price:
            raise ValueError(
                f"Monotonic Trailing Stop Ratchet Invariant violated for '{self.ticker}': "
                f"trailing_stop_price ({self.trailing_stop_price}) cannot be below initial_stop_price ({self.initial_stop_price})."
            )
        if self.highest_close_since_entry + 1e-6 < self.entry_price:
            raise ValueError(
                f"highest_close_since_entry ({self.highest_close_since_entry}) cannot be below entry_price ({self.entry_price})."
            )
        return self

    def apply_chandelier_ratchet(
        self,
        bar_close: float,
        current_atr: float,
        k_stop_atr: float = 2.0,
        as_of_date: Optional[date] = None,
        profit_lock_trigger_r: Optional[float] = None,
        profit_lock_floor_r: float = 0.25,
    ) -> float:
        """
        Updates `current_price`, `highest_close_since_entry`, and ratchets `trailing_stop_price`
        strictly upward:
            Stop_t = max(Stop_{t-1}, HighestClose_{entry..t} - k_stop * ATR_14(t))
        When `profit_lock_trigger_r` is set and `highest_close_since_entry` reaches
        `entry_price + profit_lock_trigger_r * initial_R`, enforces a monotonic floor at
        `entry_price + profit_lock_floor_r * initial_R` (locking positive profit above entry).
        Returns the updated `trailing_stop_price`.
        """
        if bar_close <= 0.0 or current_atr <= 0.0:
            raise ValueError(
                "bar_close and current_atr must be strictly positive for Chandelier ratchet."
            )

        new_highest_close = max(self.highest_close_since_entry, bar_close)
        candidate_stop = round(new_highest_close - (k_stop_atr * current_atr), 4)
        ratcheted_stop = round(max(self.trailing_stop_price, candidate_stop), 4)

        if profit_lock_trigger_r is not None and profit_lock_trigger_r > 0.0:
            initial_risk_per_share = self.entry_price - self.initial_stop_price
            if initial_risk_per_share > 0.0 and (
                (new_highest_close - self.entry_price)
                >= (profit_lock_trigger_r * initial_risk_per_share)
            ):
                profit_lock_stop = round(
                    self.entry_price + (profit_lock_floor_r * initial_risk_per_share),
                    4,
                )
                ratcheted_stop = round(max(ratcheted_stop, profit_lock_stop), 4)

        self.current_price = round(bar_close, 4)
        self.highest_close_since_entry = round(new_highest_close, 4)
        self.trailing_stop_price = ratcheted_stop
        return self.trailing_stop_price


class ClosedTradeAuditSchema(BaseModel):
    """Immutable audit record of a closed Triple-Barrier virtual trade."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trade_id: UUID = Field(
        default_factory=uuid4,
        description="Unique closed trade audit ID",
    )
    position_id: UUID = Field(
        ...,
        description="Original position_id from TripleBarrierPositionSchema",
    )
    ticker: str = Field(
        ...,
        min_length=1,
        max_length=12,
        description="Equity ticker symbol",
    )
    index_id: str = Field(
        ...,
        min_length=2,
        max_length=32,
        description="Originating index identifier",
    )
    lens_id: Optional[StyleLensId] = Field(
        default=None,
        description="Optional Style Parliament lens identifier",
    )
    entry_date: date = Field(..., description="Position entry date")
    exit_date: date = Field(..., description="Position exit date")
    entry_price: float = Field(..., gt=0.0, description="Entry price per share")
    exit_price: float = Field(..., gt=0.0, description="Realized exit price per share")
    shares: int = Field(..., ge=1, description="Closed share quantity")
    bars_held: int = Field(..., ge=0, description="Total trading bars held")
    exit_reason: ExitReason = Field(
        ..., description="Triple-Barrier trigger that closed the position"
    )
    realized_pnl_dollars: float = Field(
        ..., description="Net realized profit/loss in USD"
    )
    realized_pnl_pct: float = Field(
        ..., description="Net realized return as a decimal ratio"
    )
    realized_r_multiple: float = Field(
        ..., description="Realized profit/loss expressed in initial R-multiples"
    )

    @model_validator(mode="after")
    def validate_chronology(self) -> ClosedTradeAuditSchema:
        if self.exit_date < self.entry_date:
            raise ValueError(
                f"exit_date ({self.exit_date}) cannot precede entry_date ({self.entry_date})."
            )
        return self


class VirtualPortfolioLedgerSchema(BaseModel):
    """
    Tenant-specific virtual shadow portfolio state.
    Enforces strict risk caps:
    - Single position risk <= 1.0% of total equity
    - Total portfolio heat <= `max_portfolio_heat_pct` (e.g. 5.0% for Sniper, 6.0% for Balanced/Trend Rider)
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    portfolio_id: UUID = Field(
        default_factory=uuid4,
        description="Unique virtual portfolio ledger ID",
    )
    user_id: UUID = Field(
        ...,
        description="Owning tenant user_id",
    )
    portfolio_name: str = Field(
        default="Primary Swing Shadow Portfolio",
        min_length=2,
        max_length=80,
        description="Display label for the tenant's shadow portfolio",
    )
    lens_id: Optional[StyleLensId] = Field(
        default=None,
        description="Optional Style Parliament lens identifier ('sniper', 'balanced', 'trend_rider')",
    )
    as_of_date: date = Field(
        ...,
        description="Last reconciled EOD trading session date",
    )
    cash_balance: float = Field(
        default=100_000.0,
        ge=0.0,
        description="Uninvested cash balance in USD (strictly non-negative, zero margin)",
    )
    total_equity: float = Field(
        default=100_000.0,
        gt=0.0,
        description="Total mark-to-market Net Asset Value (cash_balance + open positions market value)",
    )
    peak_equity: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Running all-time high-water mark equity in USD for Dynamic Drawdown Risk Throttle",
    )
    max_risk_per_trade_pct: float = Field(
        default=0.01,
        gt=0.0,
        le=0.025,
        description="Maximum initial risk per trade as a fraction of total_equity (1.0% default)",
    )
    max_portfolio_heat_pct: float = Field(
        default=0.06,
        gt=0.0,
        le=0.15,
        description="Maximum aggregate open risk across all active positions (fraction in (0.0, 0.15])",
    )
    max_concurrent_positions: int = Field(
        default=10,
        ge=1,
        le=25,
        description="Maximum simultaneous open positions allowed",
    )
    max_position_notional_pct: float = Field(
        default=1.0,
        gt=0.0,
        le=1.0,
        description="Maximum single-position notional concentration as a fraction of total_equity",
    )
    subscribed_indices: List[str] = Field(
        default_factory=lambda: ["RUT_2000", "SP_400"],
        description="List of active index_ids from the Index Registry tracked by this tenant",
    )
    open_positions: Dict[str, TripleBarrierPositionSchema] = Field(
        default_factory=dict,
        description="Map of ticker -> active TripleBarrierPositionSchema",
    )
    closed_trades_audit: List[ClosedTradeAuditSchema] = Field(
        default_factory=list,
        description="Chronological audit trail of closed virtual trades",
    )

    @field_validator("max_portfolio_heat_pct", mode="before")
    @classmethod
    def normalize_heat_pct_fraction(cls, v: Any) -> float:
        val = float(v)
        if 0.15 < val <= 15.0:
            return round(val / 100.0, 6)
        return val

    @property
    def open_positions_market_value(self) -> float:
        """Sum of current market values across all open positions."""
        return round(
            sum(pos.market_value for pos in self.open_positions.values()),
            2,
        )

    @property
    def total_open_risk_dollars(self) -> float:
        """Aggregate open downside risk in USD across all active positions."""
        return round(
            sum(pos.current_open_risk_dollars for pos in self.open_positions.values()),
            2,
        )

    @property
    def current_portfolio_heat_pct(self) -> float:
        """Current aggregate portfolio heat as a fraction of total_equity."""
        if self.total_equity <= 0.0:
            return 0.0
        return round(self.total_open_risk_dollars / self.total_equity, 6)

    @property
    def remaining_heat_capacity_dollars(self) -> float:
        """Remaining dollar risk budget before hitting max_portfolio_heat_pct."""
        max_heat_dollars = self.total_equity * self.max_portfolio_heat_pct
        return round(max(0.0, max_heat_dollars - self.total_open_risk_dollars), 2)

    def recalculate_equity(self, as_of_date: Optional[date] = None) -> float:
        """Recomputes and updates `total_equity = cash_balance + open_positions_market_value` and `peak_equity`."""
        if as_of_date is not None:
            self.as_of_date = as_of_date
        self.total_equity = round(
            self.cash_balance + self.open_positions_market_value, 2
        )
        prev_peak = self.peak_equity if self.peak_equity is not None else self.total_equity
        self.peak_equity = round(max(prev_peak, self.total_equity), 2)
        return self.total_equity
    def record_position_entry(
        self,
        position: TripleBarrierPositionSchema,
        total_cost: float,
    ) -> None:
        """Atomically deducts entry cost from cash, adds the position, and updates total_equity."""
        self.open_positions[position.ticker] = position
        self.cash_balance = round(self.cash_balance - float(total_cost), 2)
        self.recalculate_equity(as_of_date=position.entry_date)

    def record_position_exit(
        self,
        ticker: str,
        proceeds: float,
        audit_record: ClosedTradeAuditSchema,
    ) -> None:
        """Atomically closes an open position, credits proceeds to cash, records audit, and updates NAV."""
        self.open_positions.pop(ticker, None)
        self.cash_balance = round(self.cash_balance + float(proceeds), 2)
        self.closed_trades_audit.append(audit_record)
        self.recalculate_equity(as_of_date=audit_record.exit_date)

    @model_validator(mode="after")
    def validate_ledger_consistency(self) -> VirtualPortfolioLedgerSchema:
        import logging

        for key_ticker, pos in self.open_positions.items():
            if key_ticker != pos.ticker:
                raise ValueError(
                    f"open_positions key mismatch: key '{key_ticker}' does not match position.ticker '{pos.ticker}'."
                )
        expected_equity = round(
            self.cash_balance + self.open_positions_market_value, 2
        )
        if abs(self.total_equity - expected_equity) > 0.05:
            logging.getLogger("SwingQuantEngine.Schemas").warning(
                f"Auto-reconciling stale total_equity for '{self.portfolio_id}': "
                f"{self.total_equity} -> {expected_equity} "
                f"(cash_balance={self.cash_balance}, open_positions_market_value={self.open_positions_market_value})."
            )
            self.total_equity = expected_equity
        return self
class TenantPortfolioMap(dict):  # type: ignore[type-arg]
    """
    Dictionary subclass for `MultiTenantStateStoreSchema.tenant_portfolios` that
    supports lookup by `UUID` (`portfolio_id`), stringified UUID, or `StyleLensId`
    (`"sniper"`, `"balanced"`, `"trend_rider"`), preserving full backward compatibility
    with UUID-keyed callers and Style Parliament lens-id callers.
    """

    def _resolve_existing_key(self, key: Any) -> Any:
        if super().__contains__(key):
            return key
        if isinstance(key, str):
            norm = key.strip().lower()
            if norm in LENS_PORTFOLIO_IDS:
                target_uuid = LENS_PORTFOLIO_IDS[norm]  # type: ignore[index]
                if super().__contains__(target_uuid):
                    return target_uuid
                if super().__contains__(str(target_uuid)):
                    return str(target_uuid)
            try:
                parsed_uuid = UUID(key)
                if super().__contains__(parsed_uuid):
                    return parsed_uuid
            except (ValueError, TypeError):
                parsed_uuid = None
            for existing_k, ledger in super().items():
                if getattr(ledger, "lens_id", None) == norm:
                    return existing_k
                if str(getattr(ledger, "portfolio_id", "")) == key:
                    return existing_k
        elif isinstance(key, UUID):
            if super().__contains__(str(key)):
                return str(key)
            lens_alias = PORTFOLIO_ID_TO_LENS.get(key)
            if lens_alias is not None and super().__contains__(lens_alias):
                return lens_alias
            for existing_k, ledger in super().items():
                if getattr(ledger, "portfolio_id", None) == key:
                    return existing_k
        return None

    def __contains__(self, key: Any) -> bool:
        return self._resolve_existing_key(key) is not None

    def __getitem__(self, key: Any) -> VirtualPortfolioLedgerSchema:
        resolved = self._resolve_existing_key(key)
        if resolved is None:
            raise KeyError(key)
        return super().__getitem__(resolved)

    def get(
        self, key: Any, default: Any = None
    ) -> Optional[VirtualPortfolioLedgerSchema]:
        resolved = self._resolve_existing_key(key)
        if resolved is None:
            return default
        return super().__getitem__(resolved)


class MultiTenantStateStoreSchema(BaseModel):
    """
    Root JSON schema persisted to `data/virtual_portfolio.json` (and `data/state/virtual_portfolio.json`).
    Holds global system metadata, active Index Registry snapshot, and all tenant virtual portfolios
    (including the 3 Style Parliament lenses: `sniper`, `balanced`, `trend_rider`).
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(
        default="1.0.0",
        pattern=r"^\d+\.\d+\.\d+$",
        description="Semantic version of the state persistence format",
    )
    epoch_id: str = Field(
        default="EPOCH_001",
        min_length=1,
        max_length=64,
        description="Monotonically increasing or unique portfolio epoch identifier",
    )
    state_revision_id: Union[UUID, str] = Field(
        default_factory=uuid4,
        description="Unique state revision identifier regenerated on every atomic write or epoch reset",
    )
    last_updated_utc: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of the last atomic state write",
    )
    index_registry: Dict[str, IndexConfigSchema] = Field(
        default_factory=dict,
        description="Map of index_id -> IndexConfigSchema",
    )
    tenant_portfolios: Dict[Union[UUID, str], VirtualPortfolioLedgerSchema] = Field(
        default_factory=dict,
        description="Map of portfolio_id (UUID) or lens_id (str) -> VirtualPortfolioLedgerSchema",
    )

    @model_validator(mode="after")
    def validate_portfolio_keys(self) -> MultiTenantStateStoreSchema:
        for k, v in self.tenant_portfolios.items():
            key_matches_uuid = (k == v.portfolio_id) or (str(k) == str(v.portfolio_id))
            key_matches_lens = (v.lens_id is not None) and (str(k) == str(v.lens_id))
            if not (key_matches_uuid or key_matches_lens):
                raise ValueError(
                    f"tenant_portfolios key '{k}' does not match ledger.portfolio_id '{v.portfolio_id}' "
                    f"or ledger.lens_id '{v.lens_id}'."
                )
        for idx_key, idx_cfg in self.index_registry.items():
            if idx_key != idx_cfg.index_id:
                raise ValueError(
                    f"index_registry key '{idx_key}' does not match index_cfg.index_id '{idx_cfg.index_id}'."
                )
        if not isinstance(self.tenant_portfolios, TenantPortfolioMap):
            object.__setattr__(
                self, "tenant_portfolios", TenantPortfolioMap(self.tenant_portfolios)
            )
        return self

    def get_lens_portfolio(
        self, lens_id: Union[StyleLensId, str]
    ) -> Optional[VirtualPortfolioLedgerSchema]:
        """Retrieves the VirtualPortfolioLedgerSchema for a given Style Parliament lens ('sniper', 'balanced', 'trend_rider')."""
        return self.tenant_portfolios.get(str(lens_id).strip().lower())


# =============================================================================
# 5. CLOUD TELEMETRY & FRONTEND DTO SCHEMAS (Features F01 - F04)
# =============================================================================


class SystemHealthState(str, Enum):
    """Canonical pipeline health classification for the F01 Executive Dashboard."""

    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    STALE_EOD = "STALE_EOD"
    KILL_SWITCH_ACTIVE = "KILL_SWITCH_ACTIVE"


class PipelineHealthDTO(BaseModel):
    """
    Pipeline health & freshness telemetry badge rendered in the F01 Header
    and persisted inside `users/{user_id}/portfolio_state.json`.
    """

    model_config = ConfigDict(extra="forbid")

    state: SystemHealthState
    last_eod_run_utc: datetime
    last_eod_date: date
    data_freshness_hours: float = Field(ge=0.0)
    data_provider: Literal["alpaca", "yfinance_fallback", "synthetic_sandbox"] = (
        "alpaca"
    )
    kill_switch_active: bool = False
    status_message: str = Field(default="EOD Pipeline Nominal")


class EquityCurvePointDTO(BaseModel):
    """Daily historical NAV and benchmark comparison point for the F01 Equity Curve chart."""

    model_config = ConfigDict(extra="forbid")

    trading_date: date
    portfolio_nav: float = Field(..., gt=0)
    cash_balance: float = Field(..., ge=0)
    daily_return_pct: float
    cumulative_return_pct: float
    drawdown_pct: float = Field(..., le=0.0)
    benchmark_iwm_cum_pct: float
    benchmark_mdy_cum_pct: float
    open_positions_count: int = Field(..., ge=0)
    portfolio_heat_pct: float = Field(..., ge=0.0, le=100.0)


class PortfolioStateSnapshotDTO(BaseModel):
    """
    Feature F01: Primary read-only executive snapshot read by the Streamlit UI
    from `users/{user_id}/portfolio_state.json`.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(
        default="1.0.0",
        pattern=r"^\d+\.\d+\.\d+$",
        description="Semantic version of the F01 snapshot contract",
    )
    epoch_id: str = Field(
        default="EPOCH_001",
        min_length=1,
        max_length=64,
        description="Portfolio epoch identifier synchronized with virtual_portfolio.json",
    )
    state_revision_id: Union[UUID, str] = Field(
        default_factory=uuid4,
        description="Unique state revision identifier synchronized with virtual_portfolio.json",
    )
    user_id: str
    generated_at_utc: datetime
    health: PipelineHealthDTO

    # --- Top-Level KPI Metrics ---
    total_equity_nav: float = Field(..., gt=0)
    cash_balance: float = Field(..., ge=0)
    cash_allocation_pct: float = Field(..., ge=0.0, le=100.0)
    day_change_usd: float
    day_change_pct: float
    cumulative_return_pct: float
    max_drawdown_pct: float = Field(..., le=0.0)

    # --- Risk & Heat Gauge ---
    current_portfolio_heat_pct: float = Field(..., ge=0.0, le=100.0)
    max_portfolio_heat_limit_pct: float = Field(default=6.0, gt=0.0, le=15.0)
    total_dollar_risk_at_stop: float = Field(..., ge=0.0)
    active_positions_count: int = Field(..., ge=0)
    max_concurrent_positions: int = Field(default=10, ge=1)

    # --- Historical Time-Series ---
    equity_curve: List[EquityCurvePointDTO] = Field(default_factory=list)


class DailyPositionOHLCVBarDTO(BaseModel):
    """Daily candlestick + dynamic trailing stop trajectory bar for Feature F02."""

    model_config = ConfigDict(extra="forbid")

    bar_date: date
    open: float = Field(..., gt=0)
    high: float = Field(..., gt=0)
    low: float = Field(..., gt=0)
    close: float = Field(..., gt=0)
    volume: int = Field(..., ge=0)
    atr_14: float = Field(..., ge=0)
    trailing_stop_level: Optional[float] = Field(default=None)


class ActivePositionDTO(BaseModel):
    """
    Feature F02: Complete Triple-Barrier & Chandelier Exit anatomy for an open position.
    Persisted inside `users/{user_id}/positions_detail.json`.
    """

    model_config = ConfigDict(extra="forbid")

    position_id: str
    ticker: str
    company_name: str
    index_universe: Literal["RUT_2000", "SP_400", "SP_500"]
    entry_date: date
    entry_price: float = Field(..., gt=0)
    current_price: float = Field(..., gt=0)
    shares: int = Field(..., gt=0)
    market_value_usd: float = Field(..., gt=0)
    weight_of_nav_pct: float = Field(..., ge=0.0, le=100.0)
    unrealized_pnl_usd: float
    unrealized_pnl_pct: float
    current_r_multiple: float

    # --- Triple-Barrier & Chandelier Ratchet Parameters ---
    entry_atr_14: float = Field(..., gt=0)
    current_atr_14: float = Field(..., gt=0)
    initial_stop_price: float = Field(..., gt=0)
    current_chandelier_stop_price: float = Field(..., gt=0)
    highest_close_since_entry: float = Field(..., gt=0)
    take_profit_price: Optional[float] = Field(default=None, gt=0)
    days_held: int = Field(..., ge=0, le=252)
    max_holding_days: int = Field(default=14, ge=1, le=252)
    dollar_risk_at_stop: float = Field(..., ge=0.0)
    portfolio_heat_contribution_pct: float = Field(..., ge=0.0, le=100.0)

    # --- Quantitative Conviction Scores at Entry ---
    primary_composite_score: float = Field(..., ge=0.0, le=100.0)
    meta_labeling_probability: float = Field(..., ge=0.0, le=1.0)
    historical_500d_ev_r: float

    # --- Charting Time-Series (Last 45 Trading Days) ---
    recent_bars: List[DailyPositionOHLCVBarDTO] = Field(default_factory=list)

    @model_validator(mode="after")
    def enforce_chandelier_monotonic_floor(self) -> ActivePositionDTO:
        if self.current_chandelier_stop_price + 1e-6 < self.initial_stop_price:
            raise ValueError(
                f"Invariant Violation on {self.ticker}: current_chandelier_stop_price "
                f"({self.current_chandelier_stop_price}) < initial_stop_price ({self.initial_stop_price})"
            )
        return self


class ClosedPositionRecordDTO(BaseModel):
    """Historical closed trade summary rendered in the F02 Closed Positions table."""

    model_config = ConfigDict(extra="forbid")

    position_id: str
    ticker: str
    index_universe: str
    entry_date: date
    exit_date: date
    days_held: int = Field(..., ge=0)
    entry_price: float = Field(..., gt=0)
    exit_price: float = Field(..., gt=0)
    shares: int = Field(..., gt=0)
    realized_pnl_usd: float
    realized_pnl_pct: float
    realized_r_multiple: float
    exit_reason: Literal[
        "TAKE_PROFIT_BARRIER",
        "CHANDELIER_TRAILING_STOP",
        "INITIAL_STOP_LOSS",
        "VERTICAL_TIME_BARRIER_14D",
        "SYSTEM_LIQUIDATION",
    ]


class AuditEventType(str, Enum):
    """Event category filter enum for the F03 Quantitative Audit Trail."""

    POSITION_ENTRY = "POSITION_ENTRY"
    POSITION_EXIT = "POSITION_EXIT"
    STOP_RATCHET_UP = "STOP_RATCHET_UP"
    META_LABEL_VETO = "META_LABEL_VETO"
    LIQUIDITY_REJECTION = "LIQUIDITY_REJECTION"
    CORPORATE_ACTION_REBUILD = "CORPORATE_ACTION_REBUILD"
    HEAT_CAP_THROTTLE = "HEAT_CAP_THROTTLE"


class QuantAuditLogEntryDTO(BaseModel):
    """
    Feature F03: Immutable decision log entry persisted inside `users/{user_id}/audit_log.json`.
    """

    model_config = ConfigDict(extra="forbid")

    event_id: str
    timestamp_utc: datetime
    trading_date: date
    event_type: AuditEventType
    ticker: str
    index_universe: str
    summary_he: str
    primary_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    meta_probability: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    backtest_500d_win_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    backtest_500d_ev_r: Optional[float] = None
    backtest_500d_sample_trades: Optional[int] = Field(default=None, ge=0)
    old_stop_price: Optional[float] = None
    new_stop_price: Optional[float] = None
    atr_14_at_event: Optional[float] = None
    volume_z_score: Optional[float] = None
    rs_vs_benchmark_z: Optional[float] = None
    rejection_or_veto_reason: Optional[str] = None


class DailyScanRejectionSummaryDTO(BaseModel):
    """
    Feature F03: Daily scan funnel breakdown persisted inside `users/{user_id}/scan_rejections.json`.
    """

    model_config = ConfigDict(extra="forbid")

    trading_date: date
    total_universe_scanned: int = Field(..., ge=0)
    rejected_price_or_volume: int = Field(..., ge=0)
    rejected_spread_filter: int = Field(..., ge=0)
    rejected_trend_alignment: int = Field(..., ge=0)
    rejected_primary_score_threshold: int = Field(..., ge=0)
    vetoed_by_500d_meta_labeling: int = Field(..., ge=0)
    throttled_by_portfolio_heat_cap: int = Field(..., ge=0)
    executed_entries: int = Field(..., ge=0)
    top_vetoed_candidates: List[QuantAuditLogEntryDTO] = Field(default_factory=list)


class UserNotificationPreferencesDTO(BaseModel):
    """Telegram notification preferences for Feature F04."""

    model_config = ConfigDict(extra="forbid")

    telegram_enabled: bool = True
    telegram_chat_id: str = ""
    notify_on_eod_summary: bool = True
    notify_on_stop_ratchet: bool = True
    notify_on_meta_veto: bool = False
    ui_language: Literal["he", "en"] = "he"


class SystemGuardrailsReadOnlyDTO(BaseModel):
    """
    Feature F04: System guardrails read by the headless EOD worker and displayed in the UI.
    Enforces the Zero-Override Rule (`zero_override_enforced=True`).
    """

    model_config = ConfigDict(extra="forbid")

    kill_switch_active: bool = False
    kill_switch_updated_at_utc: Optional[datetime] = None
    kill_switch_reason: Optional[str] = None
    active_indices: List[Literal["RUT_2000", "SP_400", "SP_500"]] = Field(
        default_factory=lambda: ["RUT_2000", "SP_400"]
    )
    max_risk_per_trade_pct: float = 1.0
    max_portfolio_heat_pct: float = 6.0
    atr_stop_multiplier: float = 2.0
    atr_take_profit_multiplier: float = 6.0
    max_holding_trading_days: int = 14
    meta_labeling_lookback_days: int = 500
    zero_override_enforced: Literal[True] = True


class UserPreferencesDocumentDTO(BaseModel):
    """
    Feature F04: Complete preferences & kill-switch document persisted to
    `users/{user_id}/preferences.json`.
    """

    model_config = ConfigDict(extra="forbid")

    user_id: str
    updated_at_utc: datetime
    notifications: UserNotificationPreferencesDTO
    guardrails: SystemGuardrailsReadOnlyDTO


# ==============================================================================
# API / Telemetry DTO Schemas (for src/api.py & PWA Dashboard)
# ==============================================================================

AuditTradeExitReasonLiteral = ExitReason
IndexSourceLiteral = Literal["SP_500", "SP_400", "RUT_2000"]

class EODExecutionStatus(str, Enum):
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    DRY_RUN = "DRY_RUN"

class EquityHistoryPointSchema(BaseModel):
    model_config = ConfigDict(extra="allow")
    as_of_date: str
    total_equity: float
    cash_balance: float = 0.0
    open_positions_value: float = 0.0
    daily_return_pct: float = 0.0
    drawdown_pct: float = 0.0

class AuditTradeDTO(BaseModel):
    model_config = ConfigDict(extra="allow")
    trade_id: str
    position_id: str
    ticker: str
    index_id: str = ""
    lens_id: Optional[str] = None
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    shares: int
    bars_held: int
    exit_reason: str
    realized_pnl_dollars: float
    realized_pnl_pct: float
    realized_r_multiple: float = 0.0

class AuditLedgerResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    lens_id: Optional[str] = None
    total_trades: int = 0
    trades: List[AuditTradeDTO] = Field(default_factory=list)

class PortfolioSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    lens_id: Optional[str] = None
    total_equity: float = 100000.0
    cash_balance: float = 100000.0
    open_positions_value: float = 0.0
    realized_pnl_dollars: float = 0.0
    unrealized_pnl_dollars: float = 0.0
    active_positions: List[ActivePositionDTO] = Field(default_factory=list)
    equity_curve: List[EquityCurvePointDTO] = Field(default_factory=list)

class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    username: Optional[str] = None
    password: str

class LoginResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    authenticated: bool = True
    role: str = "ADMIN"
    message: str = "Authenticated"

class AuthSessionStatusResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    authenticated: bool
    role: Optional[str] = None
    expires_at_utc: Optional[str] = None

class InternalTriggerEODResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: str
    as_of_date: str
    message: str = ""
    details: Dict[str, Any] = Field(default_factory=dict)

class SystemHealthTelemetry(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: str = "HEALTHY"
    timestamp_utc: str = ""
    last_eod_date: Optional[str] = None
    last_eod_status: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)

class EpochMarkerSchema(BaseModel):
    model_config = ConfigDict(extra="allow")
    epoch_id: str
    label: str
    created_at_utc: str
    initial_capital: float = 100000.0

class PortfolioEpochsStoreSchema(BaseModel):
    model_config = ConfigDict(extra="allow")
    epochs: List[EpochMarkerSchema] = Field(default_factory=list)
