from __future__ import annotations

from datetime import date, datetime, time
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, FrozenSet, List, Literal, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    import pandas_market_calendars as mcal
except ImportError:
    mcal = None  # type: ignore[assignment]

try:
    from src.schemas import (
        BALANCED_PORTFOLIO_ID,
        DEFAULT_STYLE_POLICIES,
        EXPERIMENT_ETF_ASSET_CLASS_WHITELIST,
        EXPERIMENT_ETF_PRUNED_WHITELIST,
        LENS_PORTFOLIO_IDS,
        PORTFOLIO_ID_TO_LENS,
        SNIPER_PORTFOLIO_ID,
        STYLE_LENS_ORDER,
        TREND_RIDER_PORTFOLIO_ID,
        IndexConfigSchema,
        IndexTier,
        ProgressiveExposureConfig,
        RocketPolicyConfig,
        StyleLensId,
        StylePolicyConfig,
        ThrottleMode,
        get_style_policy,
    )
except ImportError:
    from schemas import (  # type: ignore[no-redef]
        BALANCED_PORTFOLIO_ID,
        DEFAULT_STYLE_POLICIES,
        EXPERIMENT_ETF_ASSET_CLASS_WHITELIST,
        EXPERIMENT_ETF_PRUNED_WHITELIST,
        LENS_PORTFOLIO_IDS,
        PORTFOLIO_ID_TO_LENS,
        SNIPER_PORTFOLIO_ID,
        STYLE_LENS_ORDER,
        TREND_RIDER_PORTFOLIO_ID,
        IndexConfigSchema,
        IndexTier,
        ProgressiveExposureConfig,
        RocketPolicyConfig,
        StyleLensId,
        StylePolicyConfig,
        ThrottleMode,
        get_style_policy,
    )


# =============================================================================
# 1. SECRET-REDACTING LOG FILTER & STRUCTURED LOGGER
# =============================================================================


class SecretRedactingFilter(logging.Filter):
    """
    Logging filter that masks sensitive tokens, Alpaca API keys (PK.../AK...),
    Telegram bot tokens, Bearer JWTs, PostgreSQL URI passwords, and explicit
    runtime secrets before log records are emitted.
    """

    _ALPACA_KEY_RE = re.compile(r"\b(?:PK|AK)[A-Z0-9]{12,32}\b")
    _TELEGRAM_TOKEN_RE = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,50}\b")
    _BEARER_JWT_RE = re.compile(
        r"Bearer\s+[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    )
    _POSTGRES_URI_RE = re.compile(
        r"(postgresql(?:\+[a-z0-9]+)?://[^:\s]+:)([^@\s]+)(@)"
    )
    _GENERIC_KV_RE = re.compile(
        r"(?i)(jwt_secret_key|telegram_bot_token|password|alpaca_secret_key)\s*[=:]\s*([^\s,;\"']+)"
    )

    def __init__(self, explicit_secrets: Optional[Sequence[str]] = None) -> None:
        super().__init__()
        self.explicit_secrets: List[str] = [
            str(s) for s in (explicit_secrets or []) if s and len(str(s)) >= 6
        ]

    def _scrub_text(self, text: str) -> str:
        scrubbed = text
        for secret in self.explicit_secrets:
            if secret in scrubbed:
                scrubbed = scrubbed.replace(secret, "[REDACTED_SECRET]")
        scrubbed = self._ALPACA_KEY_RE.sub("[REDACTED_ALPACA_KEY]", scrubbed)
        scrubbed = self._TELEGRAM_TOKEN_RE.sub("[REDACTED_TELEGRAM_TOKEN]", scrubbed)
        scrubbed = self._BEARER_JWT_RE.sub("Bearer [REDACTED_JWT]", scrubbed)
        scrubbed = self._POSTGRES_URI_RE.sub(
            r"\1[REDACTED_DB_PASSWORD]\3", scrubbed
        )
        scrubbed = self._GENERIC_KV_RE.sub(r"\1=[REDACTED_SECRET]", scrubbed)
        return scrubbed

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)

        scrubbed = self._scrub_text(rendered)
        if scrubbed != rendered:
            record.msg = scrubbed
            record.args = ()
        elif isinstance(record.msg, str):
            record.msg = self._scrub_text(record.msg)
        return True


SecretScrubbingFilter = SecretRedactingFilter


def configure_logging(
    level: str = "INFO",
    explicit_secrets: Optional[Sequence[str]] = None,
) -> logging.Logger:
    """Configures root and application loggers with idempotent secret redaction."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    redactor = SecretRedactingFilter(explicit_secrets=explicit_secrets)

    root_logger = logging.getLogger()
    root_logger.filters = [
        f for f in root_logger.filters if not isinstance(f, SecretRedactingFilter)
    ]
    root_logger.addFilter(redactor)

    logger = logging.getLogger("SwingQuantEngine")
    logger.setLevel(numeric_level)

    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(numeric_level)
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%SZ",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    logger.filters = [
        f for f in logger.filters if not isinstance(f, SecretRedactingFilter)
    ]
    logger.addFilter(redactor)
    logger.propagate = False
    return logger


# =============================================================================
# 2. SYSTEM SETTINGS & ENGINE SETTINGS (Pydantic BaseSettings)
# =============================================================================


class SystemSettings(BaseSettings):
    """
    Centralized runtime configuration for the Headless Daily Quantitative Engine,
    Alpaca Primary Data Ingestion (`iex` / `sip`), Dynamic Universe Funnel,
    Triple-Barrier Risk Engine, Style Parliament Lenses, and Multi-Tenant SaaS UI.
    Reads environment variables and optional `.env` file.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Runtime Environment ---
    environment: Literal[
        "development", "staging", "production", "sandbox", "test"
    ] = Field(
        default="production",
        description="Execution environment mode",
    )
    quant_env: Optional[
        Literal["development", "staging", "production", "sandbox", "test"]
    ] = Field(
        default=None,
        description="Optional alias for execution environment mode",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Structured logging verbosity level",
    )
    dry_run: bool = Field(
        default=False,
        description="If True, executes full quant pipeline without mutating production virtual_portfolio.json or GCS",
    )

    # --- Alpaca Markets Primary Data Provider & Dynamic Universe Funnel ---
    alpaca_api_key: Optional[SecretStr] = Field(
        default=None,
        description="Alpaca Markets API Key ID (injected via GitHub Secrets / Cloud Run env)",
    )
    alpaca_secret_key: Optional[SecretStr] = Field(
        default=None,
        description="Alpaca Markets API Secret Key (injected via GitHub Secrets / Cloud Run env)",
    )
    alpaca_data_feed: Literal["iex", "sip"] = Field(
        default="iex",
        description="Alpaca market data subscription feed ('iex' free tier default or 'sip' full tape)",
    )
    alpaca_adjustment: Literal["all", "split", "dividend", "raw"] = Field(
        default="all",
        description="Corporate action adjustment mode for Alpaca historical bars ('all' adjusts splits + dividends)",
    )
    alpaca_batch_size: int = Field(
        default=200,
        ge=1,
        le=500,
        description="Multi-symbol batch size per Alpaca StockHistoricalDataClient request",
    )
    enable_yfinance_fallback: bool = Field(
        default=True,
        description="Automatically fall back to Yahoo Finance if Alpaca credentials are unset or API fails",
    )
    universe_min_price: float = Field(
        default=5.0,
        ge=1.0,
        le=500.0,
        description="Stage-1/2 Dynamic Universe minimum share price filter ($5.00 default)",
    )
    universe_min_adv_30d: float = Field(
        default=500_000.0,
        ge=50_000.0,
        description="Stage-2 Dynamic Universe minimum 30-day average daily share volume (500,000 shares default)",
    )
    universe_target_size: int = Field(
        default=400,
        ge=20,
        le=1500,
        description="Target size of the liquid Mid/Small-Cap dynamic trading universe ranked by Dollar Volume",
    )
    universe_refresh_days: int = Field(
        default=7,
        ge=1,
        le=30,
        description="Maximum age in calendar days before data/cache/active_universe.json is refreshed",
    )
    enable_etf_asset_class_whitelist: bool = Field(
        default=True,
        description=(
            "Production V3 Default (ON): Activates the pruned 6-ticker liquid hard-asset & "
            "defensive macro ETF whitelist (DBC, USO, COPX, SLV, XLF, XLU) and exempts "
            "whitelisted symbols from single-stock Universe Hygiene & 0.50% MMF ATR/Close "
            "filters while preserving standard OHLCV liquidity & continuity checks."
        ),
    )
    etf_asset_class_whitelist: Tuple[str, ...] = Field(
        default=EXPERIMENT_ETF_PRUNED_WHITELIST,
        description=(
            "Active ETF/commodity asset-class whitelist symbols (Production V3 C2 default: "
            "DBC, USO, COPX, SLV, XLF, XLU)."
        ),
    )
    etf_sleeve_bear_regime_only: bool = Field(
        default=False,
        description=(
            "Production V3 C2 Default (False): When True, restricts MACRO_ETF entries to "
            "equity macro-regime veto days only; False keeps the dedicated ETF sleeve active across all regimes."
        ),
    )
    etf_sleeve_dedicated_slots: int = Field(
        default=2,
        ge=0,
        le=10,
        description=(
            "Production V3 C2 Default (2): Isolates whitelisted MACRO_ETF positions in a "
            "dedicated 2-slot & isolated sleeve risk-heat budget (allocated after equities) "
            "so ETFs never displace single-stock equity slots in max_concurrent_positions."
        ),
    )

    # --- Filesystem & Persistence Paths ---
    base_dir: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent.parent,
        description="Repository root directory",
    )
    data_dir: Optional[Path] = Field(
        default=None,
        description="Optional override for data directory",
    )
    state_file_path: Optional[Path] = Field(
        default=None,
        description="Optional alias for virtual_portfolio_path",
    )
    index_registry_path: Path = Field(
        default=Path("config/index_registry.json"),
        description="Path to the modular Index Registry JSON configuration",
    )
    parquet_storage_dir: Path = Field(
        default=Path("data/ohlcv_parquet"),
        description="Directory storing per-ticker 500-day rolling OHLCV Parquet files",
    )
    parquet_data_dir: Optional[Path] = Field(
        default=None,
        description="Optional alias for parquet_storage_dir used by ParquetMarketDataRepository",
    )
    virtual_portfolio_path: Path = Field(
        default=Path("data/virtual_portfolio.json"),
        description="Path to the multi-tenant Triple-Barrier virtual portfolio state JSON",
    )
    active_universe_cache_path: Path = Field(
        default=Path("data/cache/active_universe.json"),
        description="Path to the cached dynamic liquid Mid/Small-Cap universe JSON",
    )

    # --- Cloud Persistence & UI Sync ---
    gcs_bucket_name: str = Field(
        default="",
        description="Optional GCS bucket name for cloud state synchronization",
    )
    gcs_state_prefix: str = Field(
        default="state",
        description="Object key prefix for GCS state files",
    )
    gcp_project_id: str = Field(
        default="",
        description="Optional GCP Project ID for GCS client initialization",
    )
    database_url: Optional[str] = Field(
        default=None,
        description="Optional PostgreSQL connection URI for Phase 2 RLS storage",
    )

    # --- Quantitative Pipeline & 500-Day Meta-Labeling Parameters ---
    backtest_lookback_days: int = Field(
        default=500,
        ge=250,
        le=2000,
        description="Rolling trading-day window for walk-forward Meta-Labeling backtests (500 days default)",
    )
    parquet_max_bars: Optional[int] = Field(
        default=None,
        ge=250,
        le=3500,
        description=(
            "Maximum trading-day bars retained per ticker in local Parquet cache. "
            "Defaults to backtest_lookback_days (500) for daily EOD runs; set higher "
            "(e.g. 2100) for multi-year historical replays so 500d rolling lookbacks "
            "remain intact from day 1."
        ),
    )
    screening_lookback_days: int = Field(
        default=65,
        ge=30,
        le=252,
        description="Minimum daily bars required for Stage-1 vectorized feature calculation",
    )
    corporate_action_mismatch_threshold: float = Field(
        default=0.0005,
        gt=0.0,
        le=0.05,
        description="Relative Close_{t-1} discrepancy threshold (>0.05% = 0.0005) triggering a full 500-day Parquet rebuild",
    )
    split_detection_tolerance: float = Field(
        default=0.15,
        gt=0.0,
        le=0.50,
        description="Relative t-1 close divergence tolerance triggering CorporateActionSplitDetectedError",
    )
    min_primary_score_percentile: float = Field(
        default=75.0,
        ge=50.0,
        le=99.0,
        description="Minimum composite primary score percentile required to advance to Stage-2 Meta-Labeling",
    )
    top_n_candidates_per_index: int = Field(
        default=15,
        ge=1,
        le=50,
        description="Maximum shortlisted candidates per active index evaluated by the 500-day Meta-Labeling backtester",
    )
    round_trip_slippage_bps: float = Field(
        default=15.0,
        ge=0.0,
        le=100.0,
        description="Conservative round-trip execution slippage + commission estimate in basis points",
    )
    execution_fill_mode: Literal["next_day_open", "same_day_close"] = Field(
        default="next_day_open",
        description=(
            "Execution fill model for EOD signals in backtests and historical replay: "
            "'next_day_open' fills at Open[t+1] (realistic EOD execution); "
            "'same_day_close' fills at Close[t] (legacy comparison mode)."
        ),
    )
    apply_execution_slippage: bool = Field(
        default=True,
        description=(
            "Production V3 Default (ON): Deducts half of round_trip_slippage_bps on entry and "
            "half on exit directly inside portfolio reconciliation."
        ),
    )
    enable_meta_labeling: bool = Field(
        default=True,
        description=(
            "When True, runs the Stage-2 500-day per-asset walk-forward EV veto. "
            "Set to False in Ablation experiments to measure pure Stage-1 screening edge."
        ),
    )

    # --- Cash Yield Stacking (Promoted to Production V3: SGOV / 13-week T-Bill parking) ---
    enable_cash_yield: bool = Field(
        default=True,
        description=(
            "Production V3 Default (ON): Accrues daily point-in-time (t-1) 13-week T-Bill (^IRX) "
            "interest (net of 9 bps SGOV expense ratio) on each lens' beginning-of-day idle cash_balance."
        ),
    )
    default_cash_yield_annual_pct: float = Field(
        default=0.0,
        ge=0.0,
        le=20.0,
        description="Fallback annualized cash yield in percent (e.g. 4.5) used only when no rate data is available",
    )
    sgov_expense_ratio_annual: float = Field(
        default=0.0009,
        ge=0.0,
        le=0.01,
        description="Annual expense ratio (decimal) subtracted from the T-Bill yield (SGOV = 0.0009 = 9 bps)",
    )
    cash_yield_rate_cache_path: Path = Field(
        default=Path("data/reference/irx_daily.csv"),
        description="Local CSV cache of daily ^IRX annualized yields (decimal) for reproducible replays",
    )

    # --- Macro Regime & Choppiness Gate (Promoted to Production V2) ---
    enable_macro_regime_gate: bool = Field(
        default=True,
        description=(
            "When True, pauses new buy entries (DEFENSIVE_CASH) for an index if its "
            "benchmark closes below SMA_N or its 14-day Choppiness Index exceeds threshold. "
            "Existing open positions always continue normal Triple-Barrier/Chandelier management."
        ),
    )
    macro_regime_sma_period: int = Field(
        default=50,
        ge=10,
        le=250,
        description="Benchmark Simple Moving Average period for macro trend gate (default: 50)",
    )
    macro_regime_choppiness_max: float = Field(
        default=61.8,
        ge=38.2,
        le=90.0,
        description="Maximum 14-day Choppiness Index above which new entries are vetoed as sideways/choppy (default: 61.8)",
    )

    # --- Phase 3: Entry Quality & Anti-Chasing Guards ---
    enable_anti_chasing_guard: bool = Field(
        default=False,
        description=(
            "Disabled by default (scientifically rejected in Q3/Q4 A/B testing). "
            "When True, rejects overextended breakout entries with RSI_14 > anti_chasing_max_rsi_14 "
            "or (Close - SMA_20) / ATR_14 > anti_chasing_max_sma20_atr_ext."
        ),
    )
    anti_chasing_max_rsi_14: float = Field(
        default=75.0,
        ge=50.0,
        le=95.0,
        description="Maximum allowed 14-day RSI on entry when enable_anti_chasing_guard is True (default: 75.0)",
    )
    anti_chasing_max_sma20_atr_ext: float = Field(
        default=2.5,
        ge=0.5,
        le=10.0,
        description="Maximum allowed (Close - SMA_20) / ATR_14 extension on entry when enable_anti_chasing_guard is True (default: 2.5)",
    )
    enable_calibrated_style_policies: bool = Field(
        default=True,
        description=(
            "Promoted to Production V2: Balanced min_primary_score=82.0, min_ev_r_multiple=0.20, "
            "max_open_positions=6, chandelier=3.0x; Sniper and Trend Rider at proven original baselines."
        ),
    )

    # --- Phase 3: Sniper-Only Selectivity Ablation Overrides (strictly isolated to lens_id='sniper') ---
    sniper_min_primary_score: Optional[float] = Field(
        default=None,
        ge=50.0,
        le=100.0,
        description="Optional override for Sniper min_primary_score (None preserves baseline 88.0)",
    )
    sniper_min_ev_r_multiple: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=5.0,
        description="Optional override for Sniper min_ev_r_multiple (None preserves baseline 0.35)",
    )
    sniper_min_meta_probability: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Optional minimum Stage-2 meta_probability gate for Sniper only (None disables)",
    )
    sniper_max_holding_bars: Optional[int] = Field(
        default=None,
        ge=1,
        le=252,
        description="Optional override for Sniper max_holding_bars (None preserves baseline 10)",
    )
    sniper_enable_trend_regime_filter: bool = Field(
        default=False,
        description=(
            "When True, applies higher-timeframe trend/RS & macro-regime alignment filter "
            "to Sniper entries only (Balanced and TrendRider remain untouched)."
        ),
    )
    sniper_min_rs_norm: float = Field(
        default=0.75,
        ge=0.0,
        le=10.0,
        description="Minimum normalized relative strength (RS_norm) for Sniper when trend/regime filter is enabled",
    )
    sniper_max_benchmark_chop: float = Field(
        default=52.0,
        ge=20.0,
        le=90.0,
        description="Maximum benchmark 14-day Choppiness Index allowed for Sniper when trend/regime filter is enabled",
    )
    sniper_require_benchmark_above_sma200: bool = Field(
        default=True,
        description="When True (and trend/regime filter enabled), requires index benchmark Close > SMA_200 for Sniper entries",
    )
    sniper_require_rising_sma: bool = Field(
        default=True,
        description="When True (and trend/regime filter enabled), requires symbol SMA_50 (10d) and SMA_200 (20d) to be rising",
    )

    @field_validator(
        "sniper_min_primary_score",
        "sniper_min_ev_r_multiple",
        "sniper_min_meta_probability",
        "sniper_max_holding_bars",
        mode="before",
    )
    @classmethod
    def _coerce_empty_sniper_override_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    # --- Challenger V3 (Promoted to Production V2): Dynamic Drawdown Risk Throttle & Profit-Lock Ratchet ---
    enable_drawdown_risk_throttle: bool = Field(
        default=True,
        description=(
            "When True, halves per-trade risk and aggregate portfolio heat cap whenever "
            "a lens portfolio's drawdown from peak_equity reaches drawdown_throttle_threshold_pct."
        ),
    )
    drawdown_throttle_threshold_pct: float = Field(
        default=0.06,
        gt=0.01,
        le=0.30,
        description="Drawdown magnitude from peak_equity (e.g. 0.06 = -6.0%) that activates half-risk throttle",
    )
    drawdown_throttle_risk_scalar: float = Field(
        default=0.50,
        gt=0.10,
        le=1.0,
        description="Risk multiplier applied to per-trade risk and heat budget during drawdown throttle (default: 0.50)",
    )
    throttle_mode: ThrottleMode = Field(
        default="LEGACY_HWM",
        description=(
            "Dynamic Drawdown Throttle governor mode: "
            "'LEGACY_HWM' (all-time peak_equity, -6% -> 0.5x baseline), "
            "'ROLLING_PEAK' (trailing rolling_peak_lookback_bars sessions peak), "
            "'SOFT_TIERED' (gradual 1.0x / 0.75x / 0.5x / 0.35x tiers), "
            "'THREE_TIER_HYSTERESIS' (three-tier hysteresis drawdown governor), "
            "'REGIME_GATED_3TIER' (1.0x when causal t-1 SPY > SMA200, 3-tier when SPY <= SMA200), "
            "'PROGRESSIVE_EXPOSURE' (bottom-up progressive exposure state machine for Rocket Lens), or "
            "'DISABLED' (fixed 1.0x risk scalar)."
        ),
    )
    # --- STAGING-Only Shadow Candidate: Frozen Unified 30/35/35 (Opt-In, Default False) ---
    staging_unified_30_35_35_enabled: bool = Field(
        default=False,
        description=(
            "STAGING-only opt-in shadow flag activating the frozen Unified 30/35/35 candidate: "
            "balanced=30% (3-Tier), trend_rider=35% (Regime-Gated 3-Tier), "
            "rocket=35% (V3 +3.5% stop buffer / -10.5% cap). Never enabled in production."
        ),
    )
    regime_gated_throttle_lenses: str = Field(
        default="",
        description=(
            "Optional comma-separated lens IDs (e.g. 'trend_rider') that use REGIME_GATED_3TIER "
            "throttle (bypass when causal t-1 SPY > SMA200, 3-tier when SPY <= SMA200)."
        ),
    )
    rocket_initial_stop_extra_buffer_pct: float = Field(
        default=0.0,
        ge=0.0,
        le=10.0,
        description="Optional STAGING extra initial stop buffer % for Rocket V3 (0.0 in production; 3.5 in STAGING Unified 30/35/35).",
    )
    rocket_max_initial_stop_pct: float = Field(
        default=7.0,
        ge=3.0,
        le=20.0,
        description="Maximum initial hard stop % cap for Rocket V3 (7.0 in production; 10.5 in STAGING Unified 30/35/35).",
    )
    bull_cash_parking_mode: str = Field(
        default="SGOV_ONLY",
        description=(
            "STAGING-only opt-in bull-market idle cash parking mode when causal t-1 SPY > SMA(200): "
            "'SGOV_ONLY' (default/production), '50_SPY_50_SGOV', '100_SPY', or '50_QQQ_50_SGOV'. "
            "Always reverts to 100% SGOV when SPY <= SMA(200)."
        ),
    )
    rolling_peak_lookback_bars: int = Field(
        default=60,
        ge=5,
        le=500,
        description="Trailing NYSE trading sessions window used to compute rolling_peak_equity (default: 60)",
    )
    enable_recovery_release: bool = Field(
        default=False,
        description=(
            "When True and a lens is throttled (scalar < 1.0), promotes risk scalar back to 1.0x "
            "once the last recovery_trade_window settled closed trades achieve sum(R) > +1.5R and PF >= 1.15."
        ),
    )
    recovery_trade_window: int = Field(
        default=15,
        ge=3,
        le=100,
        description="Trailing number of settled closed trades evaluated for Asymmetric Recovery Release (default: 15)",
    )
    recovery_min_cumulative_r: float = Field(
        default=1.5,
        ge=0.0,
        le=20.0,
        description="Minimum strict cumulative realized R-multiple required for recovery release (default: 1.5R)",
    )
    recovery_min_profit_factor: float = Field(
        default=1.15,
        ge=1.0,
        le=10.0,
        description="Minimum profit factor required over recovery_trade_window for recovery release (default: 1.15)",
    )
    enable_profit_lock_ratchet: bool = Field(
        default=True,
        description=(
            "When True, once a position's highest_close_since_entry reaches +profit_lock_trigger_r * initial_R, "
            "ratchets trailing_stop_price to at least entry_price + profit_lock_floor_r * initial_R (guaranteed profit lock)."
        ),
    )
    profit_lock_trigger_r: float = Field(
        default=1.5,
        ge=0.5,
        le=5.0,
        description="Unrealized R-multiple peak required to trigger the Profit-Lock Ratchet (default: 1.5R)",
    )
    profit_lock_floor_r: float = Field(
        default=0.25,
        ge=0.0,
        le=2.0,
        description="Minimum locked R-multiple above entry_price once profit_lock_trigger_r is reached (default: +0.25R)",
    )

    # --- Lever 3 / Phase 4 (Promoted Per-Lens to Production V2): Point-in-Time Real Earnings Blackout Guard ---
    enable_earnings_blackout_guard: bool = Field(
        default=True,
        description=(
            "When True, enforces Point-in-Time Earnings Blackout (5 trading days prior to earnings) "
            "for every Style Lens whose policy has enable_earnings_blackout=True (Trend Rider in Production V2)."
        ),
    )
    earnings_blackout_trading_days: int = Field(
        default=5,
        ge=1,
        le=15,
        description="Number of trading days prior to an earnings report during which new entries are vetoed (default: 5)",
    )
    earnings_calendar_cache_path: Path = Field(
        default=Path("data/cache/earnings_calendar.json"),
        description="Persistent JSON cache path for Point-in-Time corporate earnings dates",
    )

    # --- Risk Engine & Portfolio Heat Guardrails ---
    default_initial_equity: float = Field(
        default=100_000.0,
        gt=1_000.0,
        description="Default initial virtual portfolio equity in USD",
    )
    default_max_risk_per_trade_pct: float = Field(
        default=0.01,
        gt=0.0,
        le=0.025,
        description="Default single-trade risk cap (1.0% of total portfolio equity)",
    )
    default_max_portfolio_heat_pct: float = Field(
        default=0.06,
        gt=0.0,
        le=0.15,
        description="Default aggregate portfolio heat ceiling (6.0% of total portfolio equity)",
    )

    # --- Security & JWT Authentication ---
    jwt_secret_key: SecretStr = Field(
        default=SecretStr("dev-fallback-jwt-secret-key-change-in-production-32chars"),
        description="HMAC-SHA256 secret key for signing multi-tenant JWT session tokens",
    )
    jwt_algorithm: Literal["HS256"] = Field(
        default="HS256",
        description="JWT signing algorithm",
    )
    jwt_expiration_minutes: int = Field(
        default=1440,
        ge=15,
        le=43200,
        description="JWT session validity duration in minutes (24 hours default)",
    )
    jwt_access_token_expire_minutes: int = Field(
        default=1440,
        ge=15,
        le=43200,
        description="JWT access token expiration duration in minutes",
    )

    # --- Telegram Notification Configuration ---
    telegram_bot_token: Optional[SecretStr] = Field(
        default=None,
        description="Telegram Bot API token from @BotFather (injected via GitHub Secrets)",
    )
    telegram_chat_id: Optional[str] = Field(
        default=None,
        description="Default admin Telegram chat/channel ID for daily EOD HTML reports",
    )
    telegram_timeout_seconds: float = Field(
        default=10.0,
        ge=2.0,
        le=60.0,
        description="HTTP timeout for Telegram Bot API requests",
    )
    telegram_max_retries: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Maximum exponential backoff retries for transient Telegram HTTP errors",
    )

    # --- Market Data Ingestion Resilience ---
    yfinance_batch_size: int = Field(
        default=50,
        ge=1,
        le=250,
        description="Number of tickers downloaded per batch request to respect rate limits",
    )
    yfinance_max_retries: int = Field(
        default=3,
        ge=1,
        le=6,
        description="Exponential backoff retry count for Yahoo Finance API requests",
    )
    yfinance_base_backoff_sec: float = Field(
        default=1.5,
        ge=0.0,
        le=30.0,
        description="Base exponential backoff interval in seconds for Yahoo Finance retries",
    )

    @field_validator("alpaca_data_feed", mode="before")
    @classmethod
    def normalize_alpaca_feed(cls, v: Any) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return str(v)

    @field_validator("throttle_mode", mode="before")
    @classmethod
    def normalize_throttle_mode_field(cls, v: Any) -> str:
        if isinstance(v, str):
            cleaned = v.strip().upper()
            return cleaned or "LEGACY_HWM"
        return str(v).strip().upper()

    @field_validator(
        "index_registry_path",
        "parquet_storage_dir",
        "virtual_portfolio_path",
        "active_universe_cache_path",
        "cash_yield_rate_cache_path",
        mode="after",
    )
    @classmethod
    def resolve_relative_paths(cls, v: Path) -> Path:
        if v.is_absolute():
            return v
        repo_root = Path(__file__).resolve().parent.parent
        return (repo_root / v).resolve()

    @model_validator(mode="after")
    def sync_aliases_and_paths(self) -> SystemSettings:
        if self.quant_env is not None and self.environment == "production":
            object.__setattr__(self, "environment", self.quant_env)
        if self.state_file_path is not None:
            object.__setattr__(
                self, "virtual_portfolio_path", Path(self.state_file_path).resolve()
            )
        elif self.data_dir is not None:
            resolved_data = Path(self.data_dir).resolve()
            object.__setattr__(
                self,
                "virtual_portfolio_path",
                resolved_data / "virtual_portfolio.json",
            )

        base = self.base_dir.resolve()
        repo_root = Path(__file__).resolve().parent.parent
        if self.parquet_data_dir is not None:
            p_dir = Path(self.parquet_data_dir)
            resolved_parquet = (
                p_dir.resolve() if p_dir.is_absolute() else (base / p_dir).resolve()
            )
            object.__setattr__(self, "parquet_data_dir", resolved_parquet)
            object.__setattr__(self, "parquet_storage_dir", resolved_parquet)
        elif self.data_dir is not None:
            resolved_parquet = (Path(self.data_dir).resolve() / "ohlcv_parquet").resolve()
            object.__setattr__(self, "parquet_data_dir", resolved_parquet)
            object.__setattr__(self, "parquet_storage_dir", resolved_parquet)
        else:
            p_storage = self.parquet_storage_dir
            if base != repo_root:
                try:
                    rel = p_storage.relative_to(repo_root)
                    p_storage = (base / rel).resolve()
                except ValueError:
                    p_storage = p_storage.resolve()
            object.__setattr__(self, "parquet_data_dir", p_storage)
            object.__setattr__(self, "parquet_storage_dir", p_storage)
        return self

    @property
    def has_alpaca_credentials(self) -> bool:
        """Returns True if non-empty Alpaca API Key and Secret Key are configured."""
        api_k = (
            self.alpaca_api_key.get_secret_value().strip()
            if self.alpaca_api_key is not None
            else ""
        )
        sec_k = (
            self.alpaca_secret_key.get_secret_value().strip()
            if self.alpaca_secret_key is not None
            else ""
        )
        return bool(api_k and sec_k)

    @property
    def effective_parquet_max_bars(self) -> int:
        """
        Returns the effective Parquet OHLCV bar retention ceiling:
        `max(backtest_lookback_days, parquet_max_bars or backtest_lookback_days)`.
        """
        if self.parquet_max_bars is None:
            return int(self.backtest_lookback_days)
        return max(int(self.backtest_lookback_days), int(self.parquet_max_bars))

    @property
    def style_policies(self) -> Dict[StyleLensId, StylePolicyConfig]:
        """Returns the immutable Style Parliament policy configurations (`sniper`, `balanced`, `trend_rider`)."""
        return dict(DEFAULT_STYLE_POLICIES)

    @property
    def active_asset_class_whitelist(self) -> FrozenSet[str]:
        """
        Returns the normalized set of whitelisted ETF/commodity symbols when
        `enable_etf_asset_class_whitelist=True` (Production V3 default: pruned 6-ETF C2 sleeve),
        or an empty frozenset when `enable_etf_asset_class_whitelist=False`.
        """
        if not self.enable_etf_asset_class_whitelist:
            return frozenset()
        raw_items: Sequence[str] = (
            self.etf_asset_class_whitelist
            if self.etf_asset_class_whitelist
            else EXPERIMENT_ETF_PRUNED_WHITELIST
        )
        return frozenset(
            str(sym).strip().upper().replace(".", "-").replace("/", "-")
            for sym in raw_items
            if str(sym).strip()
        )

    @property
    def effective_unified_sleeve_weights(self) -> Dict[str, float]:
        """Returns STAGING Unified 30/35/35 weights when enabled, else production 45/40/15 weights."""
        if self.staging_unified_30_35_35_enabled:
            return {
                "balanced": 0.30,
                "trend_rider": 0.35,
                "rocket": 0.35,
                "sniper": 0.0,
            }
        return {
            "balanced": 0.45,
            "trend_rider": 0.40,
            "rocket": 0.15,
            "sniper": 0.0,
        }

    @property
    def effective_regime_gated_throttle_lenses(self) -> FrozenSet[str]:
        """Returns lens IDs using REGIME_GATED_3TIER throttle (default: trend_rider when STAGING 30/35/35 enabled)."""
        lenses = {
            tok.strip().lower()
            for tok in str(self.regime_gated_throttle_lenses or "").split(",")
            if tok.strip()
        }
        if self.staging_unified_30_35_35_enabled:
            lenses.add("trend_rider")
        return frozenset(lenses)

    @property
    def effective_rocket_policy_config(self) -> Any:
        """Returns RocketPolicyConfig with STAGING +3.5% stop buffer (-10.5% cap) when enabled, else production defaults."""
        try:
            from src.schemas import ProgressiveExposureConfig, RocketPolicyConfig
        except ImportError:
            from schemas import ProgressiveExposureConfig, RocketPolicyConfig  # type: ignore[no-redef]

        if self.staging_unified_30_35_35_enabled:
            extra_buf = (
                float(self.rocket_initial_stop_extra_buffer_pct)
                if float(self.rocket_initial_stop_extra_buffer_pct) > 0.0
                else 3.5
            )
            max_stop = (
                float(self.rocket_max_initial_stop_pct)
                if float(self.rocket_max_initial_stop_pct) > 7.0
                else 10.5
            )
        else:
            extra_buf = float(self.rocket_initial_stop_extra_buffer_pct)
            max_stop = float(self.rocket_max_initial_stop_pct)

        return RocketPolicyConfig(
            runner_trailing_sma=20,
            min_adr_pct_20d=3.0,
            max_initial_stop_pct=max_stop,
            initial_stop_extra_buffer_pct=extra_buf,
            progressive_exposure=ProgressiveExposureConfig(
                pilot_risk_scalar=0.75,
                full_risk_scalar=1.75,
            ),
        )

    @property
    def effective_bull_cash_parking_mode(self) -> str:
        """Normalized bull-market idle cash parking mode (default SGOV_ONLY)."""
        raw = str(getattr(self, "bull_cash_parking_mode", "SGOV_ONLY") or "SGOV_ONLY").strip().upper()
        if raw in ("50_SPY_50_SGOV", "100_SPY", "50_QQQ_50_SGOV"):
            return raw
        return "SGOV_ONLY"

    def get_explicit_secrets(self) -> List[str]:
        """Returns raw secret values for log redaction initialization."""
        secrets: List[str] = []
        if self.jwt_secret_key:
            val = (
                self.jwt_secret_key.get_secret_value()
                if isinstance(self.jwt_secret_key, SecretStr)
                else str(self.jwt_secret_key)
            )
            if val:
                secrets.append(val)
        if self.telegram_bot_token:
            val = (
                self.telegram_bot_token.get_secret_value()
                if isinstance(self.telegram_bot_token, SecretStr)
                else str(self.telegram_bot_token)
            )
            if val:
                secrets.append(val)
        if self.alpaca_api_key:
            val = (
                self.alpaca_api_key.get_secret_value()
                if isinstance(self.alpaca_api_key, SecretStr)
                else str(self.alpaca_api_key)
            )
            if val:
                secrets.append(val)
        if self.alpaca_secret_key:
            val = (
                self.alpaca_secret_key.get_secret_value()
                if isinstance(self.alpaca_secret_key, SecretStr)
                else str(self.alpaca_secret_key)
            )
            if val:
                secrets.append(val)
        return secrets

    def ensure_directories(self) -> None:
        """
        Idempotently creates all required runtime directories for Parquet storage,
        virtual portfolio state (`data/` and `data/state/`), and universe cache (`data/cache/`).
        Resolves relative paths against `self.base_dir` when customized in tests.
        """
        base = self.base_dir.resolve()
        repo_root = Path(__file__).resolve().parent.parent

        def _anchor(target: Path) -> Path:
            if not target.is_absolute():
                return (base / target).resolve()
            if base != repo_root:
                try:
                    rel = target.relative_to(repo_root)
                    return (base / rel).resolve()
                except ValueError:
                    return target
            return target

        parquet_target = self.parquet_data_dir or self.parquet_storage_dir
        parquet_dir = _anchor(parquet_target)
        vp_path = _anchor(self.virtual_portfolio_path)
        cache_path = _anchor(self.active_universe_cache_path)
        data_dir = vp_path.parent
        state_dir = data_dir / "state"
        cache_dir = cache_path.parent

        for directory in (parquet_dir, data_dir, state_dir, cache_dir):
            directory.mkdir(parents=True, exist_ok=True)

class EngineSettings(SystemSettings):
    """
    Strict EngineSettings subclass enforcing production JWT secret length
    validation (>= 32 characters in production).
    """

    @model_validator(mode="after")
    def validate_production_jwt_secret(self) -> EngineSettings:
        effective_env = (self.quant_env or self.environment or "production").lower()
        jwt_raw = (
            self.jwt_secret_key.get_secret_value()
            if isinstance(self.jwt_secret_key, SecretStr)
            else str(self.jwt_secret_key or "")
        )
        if effective_env == "production" and len(jwt_raw.strip()) < 32:
            raise ValueError(
                "JWT_SECRET_KEY must be at least 32 characters in production."
            )
        return self


def get_style_parliament_policies() -> Dict[StyleLensId, StylePolicyConfig]:
    """Returns a copy of the canonical 3-lens Style Parliament policies (`sniper`, `balanced`, `trend_rider`)."""
    return dict(DEFAULT_STYLE_POLICIES)


# =============================================================================
# 3. MODULAR INDEX REGISTRY LOADER & DEFAULT FALLBACKS
# =============================================================================


DEFAULT_INDEX_CONFIGS: Dict[str, Dict[str, Any]] = {
    "RUT_2000": {
        "index_id": "RUT_2000",
        "display_name": "US Secondary-Liquidity Equities (Small-Cap Tier)",
        "benchmark_ticker": "IWM",
        "tier": IndexTier.SMALL_CAP.value,
        "is_active": True,
        "min_price": 5.0,
        "min_adv_30d": 500_000,
        "max_relative_spread": 0.005,
        "volume_surge_multiplier": 1.8,
        "weight_momentum": 0.45,
        "weight_volume": 0.35,
        "weight_rs": 0.20,
        "k_stop_atr": 2.0,
        "k_profit_atr": 6.0,
        "max_holding_bars": 14,
        "static_tickers": [
            "AEHR",
            "ALKT",
            "AMBA",
            "ARWR",
            "ASPN",
            "ATEN",
            "AVAV",
            "AXNX",
            "BALY",
            "BCPC",
            "BEAM",
            "BGC",
            "BOOT",
            "BOX",
            "BRZE",
            "CALX",
            "CARG",
            "CATY",
            "CELH",
            "CENTA",
            "CEVA",
            "CHEF",
            "CLSK",
            "COHU",
            "CORT",
            "CPRX",
            "CRGY",
            "CRK",
            "CRSR",
            "CRVL",
            "CSWI",
            "CTRE",
            "CVBF",
            "CVCO",
            "CWST",
            "CYTK",
            "DIOD",
            "DORM",
            "DRH",
            "DUOL",
            "DY",
            "EAT",
            "ELF",
            "ENOV",
            "ENSG",
            "ENVA",
            "EPRT",
            "ESE",
            "EVTC",
            "EXLS",
            "EXPI",
            "EXTR",
            "FBP",
            "FELE",
            "FHB",
            "FIVE",
            "FIZZ",
            "FLGT",
            "FLNC",
            "FORM",
            "FOUR",
            "FROG",
            "FRPT",
            "FSS",
            "FTAI",
            "FTDR",
            "FUL",
            "FWRD",
            "GATX",
            "GBCI",
            "GFF",
            "GIII",
            "GKOS",
            "GMS",
            "GOLF",
            "GPI",
            "GSHD",
            "GTLS",
            "GTY",
            "GVA",
            "HAE",
            "HALO",
            "HASI",
            "HBI",
            "HCC",
            "HCSG",
            "HEES",
            "HIMS",
            "HLIO",
            "HLIT",
            "HNI",
            "HOMB",
            "HP",
            "HQY",
            "HRMY",
            "HSTM",
            "HTH",
            "HTLD",
            "HUBG",
            "HURN",
            "HWKN",
            "IBOC",
            "IBP",
            "ICFI",
            "ICUI",
            "IDCC",
            "IESC",
            "IGT",
            "IIIN",
            "INDB",
            "INSM",
            "INTA",
            "IOSP",
            "IPAR",
            "IRMD",
            "IRTC",
            "ITGR",
            "ITRI",
            "JACK",
            "JAMF",
            "JBSS",
            "JBT",
            "JJSF",
            "JOBY",
            "JOE",
            "KAI",
            "KALU",
            "KAR",
            "KBH",
            "KFRC",
            "KFY",
            "KLIC",
            "KMT",
            "KNF",
            "KNX",
            "KOP",
            "KREF",
            "KRG",
            "KRYS",
            "KSS",
            "KTB",
            "KTOS",
            "KWR",
            "LANC",
            "LAUR",
            "LAZR",
            "LBRT",
            "LCII",
            "LEGH",
            "LFUS",
            "LGIH",
            "LGND",
            "LIVN",
            "LMAT",
            "LNN",
            "LNTH",
            "LOB",
            "LOCO",
            "LPG",
            "LPSN",
            "LPX",
            "LQDT",
            "LRN",
            "LSPD",
            "LSTR",
            "LTH",
            "LUMN",
            "LXP",
            "LYTS",
            "MARA",
            "MATW",
            "MATX",
            "MBC",
            "MC",
            "MCB",
            "MCRI",
            "MCS",
            "MCW",
            "MD",
            "MDGL",
            "MDRX",
            "MEDP",
            "MEI",
            "MGEE",
            "MGNI",
            "MGRC",
            "MGY",
            "MHO",
            "MIR",
            "MITK",
            "MKTW",
            "MLAB",
            "MLI",
            "MLKN",
            "MLNK",
            "MMI",
            "MMS",
            "MMSI",
            "MNRO",
            "MOD",
            "MODN",
            "MOG-A",
            "MOV",
            "MP",
            "MPB",
            "MPW",
            "MRCY",
            "MRTN",
            "MRVI",
            "MSEX",
            "MSGE",
            "MTH",
            "MTRN",
            "MTSI",
            "MTX",
            "MUSA",
            "MWA",
            "MXL",
            "MYE",
            "MYGN",
            "MYRG",
            "NABL",
            "NARI",
            "NATL",
            "NAVI",
            "NBHC",
            "NBR",
            "NBTB",
            "NCNO",
            "NDLS",
            "NE",
            "NEO",
            "NEOG",
            "NEU",
            "NEXT",
            "NFBK",
            "NGVT",
            "NHC",
            "NJR",
            "NMIH",
            "NMRK",
            "NNOX",
            "NNI",
            "NODK",
            "NOVT",
            "NPK",
            "NPO",
            "NR",
            "NRDS",
            "NRGV",
            "NSSC",
            "NSIT",
            "NTCT",
            "NTGR",
            "NTLA",
            "NTST",
            "NUVB",
            "NVCR",
            "NVEE",
            "NVRI",
            "NVRO",
            "NVST",
            "NVTS",
            "NWBI",
            "NWE",
            "NWFL",
            "NWN",
            "NWPX",
            "NX",
            "NXRT",
            "NXT",
            "OBK",
            "OCFC",
            "OCUL",
            "ODP",
            "OFG",
            "OFIX",
            "OGN",
            "OGS",
            "OII",
            "OIS",
            "OLMA",
            "OLN",
            "OLPX",
            "OMCL",
            "OMER",
            "OMF",
            "ONB",
            "ONL",
            "ONTO",
            "OOMA",
            "OPCH",
            "OPEN",
            "OPK",
            "ORA",
            "ORGO",
            "ORIC",
            "ORRF",
            "OSBC",
            "OSIS",
            "OSPN",
            "OSUR",
            "OSW",
            "OTTR",
            "OUT",
            "OVLY",
            "OVV",
            "OXM",
            "PACB",
            "PACK",
            "PAGP",
            "PAGS",
            "PAHC",
            "PAR",
            "PARR",
            "PATK",
            "PAYO",
            "PBFS",
            "PBH",
            "PBF",
            "PBI",
            "PCRX",
            "PCT",
            "PCTY",
            "PCVX",
            "PD",
            "PDCO",
            "PDFS",
            "PDLI",
            "PDM",
            "PEB",
            "PEBO",
            "PECO",
            "PEN",
            "PENG",
            "PFBC",
            "PFC",
            "PFGC",
            "PFIS",
            "PFS",
            "PFSI",
            "PGC",
            "PGNY",
            "PGTI",
            "PHAT",
            "PHIN",
            "PHR",
            "PI",
            "PII",
            "PINC",
            "PIPR",
            "PJT",
            "PK",
            "PKBK",
            "PKOH",
            "PKST",
            "PL",
            "PLAB",
            "PLAY",
            "PLBC",
            "PLCE",
            "PLMR",
            "PLNT",
            "PLOW",
            "PLPC",
            "PLRX",
            "PLSE",
            "PLUS",
            "PLXS",
            "PLYM",
            "PMT",
            "PMTS",
            "PNFP",
            "PNM",
            "PNTG",
            "POWI",
            "POWL",
            "PPBI",
            "PPG",
            "PPTA",
            "PR",
            "PRA",
            "PRAA",
            "PRCT",
            "PRDO",
            "PRFT",
            "PRG",
            "PRGS",
            "PRI",
            "PRIM",
            "PRK",
            "PRLB",
            "PRM",
            "PRMW",
            "PRO",
            "PROF",
            "PROV",
            "PRPL",
            "PRST",
            "PRTA",
            "PRTH",
            "PRTS",
            "PRVA",
        ],
    },
    "SP_400": {
        "index_id": "SP_400",
        "display_name": "US High-Liquidity Equities (Large & Mid-Cap Tier)",
        "benchmark_ticker": "MDY",
        "tier": IndexTier.MID_CAP.value,
        "is_active": True,
        "min_price": 5.0,
        "min_adv_30d": 500_000,
        "max_relative_spread": 0.005,
        "volume_surge_multiplier": 1.8,
        "weight_momentum": 0.45,
        "weight_volume": 0.35,
        "weight_rs": 0.20,
        "k_stop_atr": 2.0,
        "k_profit_atr": 6.0,
        "max_holding_bars": 14,
        "static_tickers": [
            "AA",
            "AAL",
            "AAON",
            "AAP",
            "ABCB",
            "ABG",
            "ABM",
            "ACHC",
            "ACI",
            "ACIW",
            "ACLS",
            "ACM",
            "ADNT",
            "ADUS",
            "AEIS",
            "AFG",
            "AGCO",
            "AGO",
            "AIT",
            "ALE",
            "ALGM",
            "ALK",
            "ALLY",
            "ALSN",
            "ALTR",
            "ALV",
            "AM",
            "AMED",
            "AMG",
            "AMKR",
            "AMN",
            "AMR",
            "AMTM",
            "AN",
            "ANF",
            "ANSS",
            "AOS",
            "APA",
            "APAM",
            "APG",
            "APLE",
            "APPF",
            "AR",
            "ARMK",
            "ARW",
            "ASB",
            "ASGN",
            "ASH",
            "ASO",
            "ATI",
            "ATR",
            "AUB",
            "AVNT",
            "AVT",
            "AVTR",
            "AWI",
            "AXS",
            "AXTA",
            "AYI",
            "AZEK",
            "AZPN",
            "AZTA",
            "B",
            "BC",
            "BCO",
            "BDC",
            "BERY",
            "BHF",
            "BILL",
            "BIO",
            "BJ",
            "BKD",
            "BKH",
            "BKU",
            "BL",
            "BLD",
            "BLDR",
            "BLKB",
            "BMI",
            "BOKF",
            "BRBR",
            "BRKR",
            "BRX",
            "BSIG",
            "BURL",
            "BWA",
            "BWXT",
            "BYD",
            "CACI",
            "CADE",
            "CAR",
            "CASY",
            "CATY",
            "CBSH",
            "CBT",
            "CBZ",
            "CC",
            "CCCS",
            "CCK",
            "CDP",
            "CELH",
            "CFR",
            "CG",
            "CGNX",
            "CHDN",
            "CHE",
            "CHH",
            "CHRD",
            "CHWY",
            "CHX",
            "CIEN",
            "CIVI",
            "CLF",
            "CLH",
            "CLVT",
            "CMC",
            "CMA",
            "CNH",
            "CNK",
            "CNM",
            "CNO",
            "CNX",
            "CNXC",
            "COHR",
            "COKE",
            "COLB",
            "COLM",
            "COTY",
            "CPRI",
            "CR",
            "CRI",
            "CROX",
            "CRS",
            "CRUS",
            "CSAN",
            "CSL",
            "CUBE",
            "CUZ",
            "CVLT",
            "CW",
            "CWEN",
            "CWH",
            "CXT",
            "CYTK",
            "DAR",
            "DBX",
            "DCI",
            "KMX",
            "M",
            "MAN",
            "MANH",
            "MAS",
            "MASI",
            "MAT",
            "MDU",
            "MEDP",
            "MIDD",
            "MKSI",
            "MLI",
            "MMS",
            "MP",
            "MPW",
            "MSA",
            "MSM",
            "MTDR",
            "MTG",
            "MTN",
            "MTSI",
            "MTZ",
            "MUR",
            "MUSA",
            "NATI",
            "NBIX",
            "NCLH",
            "NCNO",
            "NEOG",
            "NEU",
            "NFG",
            "NJR",
            "NLY",
            "NMRK",
            "NNN",
            "NOV",
            "NOVT",
            "NSA",
            "NSIT",
            "NTCT",
            "NTNX",
            "NTR",
            "NUVL",
            "NVST",
            "NVT",
            "NWE",
            "NWL",
            "NXST",
            "NXT",
            "NYT",
            "OC",
            "OGE",
            "OGN",
            "OGS",
            "OHI",
            "OII",
            "OLN",
            "OMCL",
            "OMF",
            "ONB",
            "ONTO",
            "OPCH",
            "ORA",
            "ORI",
            "OSK",
            "OVV",
            "OZK",
            "PAG",
            "PATK",
            "PAYC",
            "PB",
            "PBF",
            "PCH",
            "PCTY",
            "PEB",
            "PEN",
            "PFGC",
            "PFSI",
            "PII",
            "PIPR",
            "PK",
            "PLNT",
            "PLXS",
            "PNFP",
            "PNM",
            "POST",
            "POWI",
            "POWL",
            "PPC",
            "PR",
            "PRGO",
            "PRI",
            "PRM",
            "PRO",
            "PSMT",
            "PSN",
            "PSTG",
            "PVH",
            "PXD",
            "QLYS",
            "QRVO",
            "R",
            "RAMP",
            "RBC",
            "RCM",
            "RDN",
            "REG",
            "REXR",
            "REYN",
            "RGA",
            "RGEN",
            "RGLD",
            "RH",
            "RHI",
            "RIG",
            "RLI",
            "RMBS",
            "RNR",
            "ROIC",
            "ROIV",
            "RPM",
            "RRC",
            "RRX",
            "RS",
            "RUN",
            "RUSHA",
            "RVMD",
            "RXO",
            "RYAN",
            "RYN",
            "SAIA",
            "SAIC",
            "SAM",
            "SANM",
            "SBRA",
            "SCCO",
            "SCI",
            "SEIC",
            "SF",
            "SFM",
            "SGI",
            "SHC",
            "SIG",
            "SIGI",
            "SITE",
            "SITM",
            "SKX",
            "SLAB",
            "SLGN",
            "SLM",
            "SM",
            "SMAR",
            "SMCI",
            "SMG",
            "SNDR",
            "SNV",
            "SNX",
            "SON",
            "SPB",
            "SPXC",
            "SR",
            "SRC",
            "SRCL",
            "SRPT",
            "SSB",
            "SSD",
            "SSNC",
            "ST",
            "STAG",
            "STE",
            "STLD",
            "STVN",
            "STWD",
            "SWI",
            "SWN",
            "SWX",
            "SYNA",
            "SYNH",
            "SYY",
            "TDC",
            "TDW",
            "TECH",
            "TER",
            "TEX",
            "TFSL",
            "THC",
            "THG",
            "THO",
            "THRM",
            "TKR",
            "TMHC",
            "TNDM",
            "TNL",
            "TOL",
            "TPC",
            "TPH",
            "TPX",
            "TREX",
            "TRGP",
            "TRMB",
            "TRN",
            "TRNO",
            "TROW",
            "TRU",
            "TTC",
            "TTEK",
            "TTMI",
            "TWLO",
            "TXNM",
            "TXRH",
            "UAA",
            "UFPI",
            "UGI",
            "UHAL",
            "UMB",
            "UMBF",
            "UNFI",
            "UNM",
            "URBN",
            "USFD",
            "UTHR",
            "VAC",
            "VAL",
            "VC",
            "VCTR",
            "VECO",
            "VFC",
            "VIAV",
            "VICR",
            "VIRT",
            "VLY",
            "VMI",
            "VNO",
            "VNT",
            "VONT",
            "VOYA",
            "VRNS",
            "VRRM",
            "VRTS",
            "VSH",
            "VST",
            "VVV",
            "W",
            "WABC",
            "WAL",
            "WBS",
            "WCC",
            "WEN",
            "WEX",
            "WFRD",
            "WH",
            "WHR",
            "WING",
            "WK",
            "WLK",
            "WMG",
            "WMS",
            "WOLF",
            "WOR",
            "WPC",
            "WRB",
            "WRK",
            "WSC",
            "WSM",
            "WSO",
            "WTFC",
            "WTRG",
            "WU",
            "WWD",
            "X",
            "XPO",
            "XRAY",
            "YETI",
            "ZBRA",
            "ZI",
            "ZION",
        ],
    },
    "SP_500": {
        "index_id": "SP_500",
        "display_name": "S&P 500 Large-Cap Expansion Universe",
        "benchmark_ticker": "SPY",
        "tier": IndexTier.LARGE_CAP.value,
        "is_active": False,
        "min_price": 10.0,
        "min_adv_30d": 1_000_000,
        "max_relative_spread": 0.003,
        "volume_surge_multiplier": 1.8,
        "weight_momentum": 0.45,
        "weight_volume": 0.35,
        "weight_rs": 0.20,
        "k_stop_atr": 2.0,
        "k_profit_atr": 6.0,
        "max_holding_bars": 14,
        "static_tickers": [
            "AAPL",
            "MSFT",
            "NVDA",
            "AMZN",
            "META",
            "GOOGL",
            "BRK-B",
            "LLY",
            "AVGO",
            "JPM",
            "TSLA",
            "UNH",
            "XOM",
            "V",
            "PG",
            "MA",
            "COST",
            "JNJ",
            "HD",
            "MRK",
        ],
    },
}


def load_index_registry(
    registry_path: Optional[Path] = None,
) -> Dict[str, IndexConfigSchema]:
    """
    Loads and validates the modular Index Registry from `config/index_registry.json`.
    Falls back to `DEFAULT_INDEX_CONFIGS` if the file does not exist yet.
    """
    settings = get_settings()
    target_path = (
        registry_path if registry_path is not None else settings.index_registry_path
    )

    raw_data: Dict[str, Any]
    if target_path.exists() and target_path.is_file():
        with target_path.open("r", encoding="utf-8") as fh:
            loaded = json.load(fh)
            if not isinstance(loaded, dict):
                raise ValueError(
                    f"Index Registry at '{target_path}' must be a JSON object mapping index_id -> config."
                )
            raw_data = loaded
    else:
        raw_data = DEFAULT_INDEX_CONFIGS

    validated_registry: Dict[str, IndexConfigSchema] = {}
    for idx_key, cfg_payload in raw_data.items():
        if not isinstance(cfg_payload, dict):
            raise ValueError(
                f"Invalid configuration payload for index '{idx_key}': expected dict."
            )
        payload = dict(cfg_payload)
        payload.setdefault("index_id", idx_key)
        schema_obj = IndexConfigSchema.model_validate(payload)
        if schema_obj.index_id != idx_key:
            raise ValueError(
                f"Index Registry key '{idx_key}' does not match inner index_id '{schema_obj.index_id}'."
            )
        validated_registry[idx_key] = schema_obj

    return validated_registry


def get_active_indices(
    settings: Optional[SystemSettings] = None,
) -> Dict[str, IndexConfigSchema]:
    """Returns only the enabled (`is_active=True`) indices from the Index Registry."""
    cfg = settings if settings is not None else get_settings()
    registry = load_index_registry(cfg.index_registry_path)
    return {idx_id: idx_cfg for idx_id, idx_cfg in registry.items() if idx_cfg.is_active}


@lru_cache(maxsize=1)
def get_settings() -> SystemSettings:
    """Singleton accessor for validated SystemSettings."""
    settings = SystemSettings()
    configure_logging(
        level=settings.log_level,
        explicit_secrets=settings.get_explicit_secrets(),
    )
    return settings


# =============================================================================
# 4. US MARKET CALENDAR & EOD SETTLEMENT GATE (NYSE)
# =============================================================================


class MarketCalendarService:
    """
    NYSE trading calendar & EOD settlement verification service.
    Prevents wasted executions on US market holidays/weekends and guarantees
    that `T_0` resolves strictly to the latest settled NYSE trading session.
    """

    NYSE_TZ = ZoneInfo("America/New_York")
    EOD_SETTLEMENT_CUTOFF_ET = time(16, 15)  # 16:15 ET (15 mins after 16:00 close)

    def __init__(self) -> None:
        self._nyse = mcal.get_calendar("NYSE")

    def is_nyse_trading_day(self, target_date: date) -> bool:
        """Returns True if `target_date` is an official NYSE open trading session."""
        schedule = self._nyse.schedule(
            start_date=target_date.isoformat(),
            end_date=target_date.isoformat(),
        )
        return not schedule.empty

    def resolve_latest_settled_trading_date(
        self,
        reference_dt: Optional[datetime] = None,
    ) -> date:
        """
        Resolves `T_0` to the most recent completed NYSE trading day.
        If invoked on a trading day before 16:15 ET, returns the previous NYSE session.
        """
        now_et = (
            reference_dt.astimezone(self.NYSE_TZ)
            if reference_dt is not None
            else datetime.now(self.NYSE_TZ)
        )
        end_date = now_et.date()
        start_date = date.fromordinal(end_date.toordinal() - 20)

        schedule = self._nyse.schedule(
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
        )
        if schedule.empty:
            return end_date

        valid_dates: List[date] = [ts.date() for ts in schedule.index]
        latest_session = valid_dates[-1]

        if (
            latest_session == end_date
            and now_et.time() < self.EOD_SETTLEMENT_CUTOFF_ET
            and len(valid_dates) >= 2
        ):
            return valid_dates[-2]

        return latest_session


__all__ = [
    "BALANCED_PORTFOLIO_ID",
    "DEFAULT_INDEX_CONFIGS",
    "DEFAULT_STYLE_POLICIES",
    "EngineSettings",
    "LENS_PORTFOLIO_IDS",
    "MarketCalendarService",
    "PORTFOLIO_ID_TO_LENS",
    "ProgressiveExposureConfig",
    "RocketPolicyConfig",
    "SNIPER_PORTFOLIO_ID",
    "STYLE_LENS_ORDER",
    "SecretRedactingFilter",
    "SecretScrubbingFilter",
    "StyleLensId",
    "StylePolicyConfig",
    "SystemSettings",
    "TREND_RIDER_PORTFOLIO_ID",
    "ThrottleMode",
    "configure_logging",
    "get_active_indices",
    "get_settings",
    "get_style_parliament_policies",
    "get_style_policy",
    "load_index_registry",
]
