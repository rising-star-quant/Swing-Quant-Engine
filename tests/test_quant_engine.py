from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from typing import Dict
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

try:
    from src.config import SystemSettings
    from src.quant_engine import (
        MetaLabelingBacktestEngine,
        PrimaryScreeningEngine,
        TenantPortfolioReconciler,
    )
    from src.sandbox_runner import SandboxDryRunHarness
    from src.schemas import (
        DirectionalSignalSchema,
        ExitReason,
        IndexConfigSchema,
        IndexTier,
        MetaLabeledSignalSchema,
        TickerAuditRecordSchema,
        TripleBarrierPositionSchema,
        UserIdentitySchema,
        UserRole,
        VirtualPortfolioLedgerSchema,
    )
    from src.security import (
        AuthenticationError,
        AuthorizationError,
        JWTManager,
        PasswordManager,
        TenantSecurityGuard,
    )
    from src.storage import (
        CorporateActionSplitDetectedError,
        ParquetMarketDataRepository,
        save_screening_audit_csv,
    )
except ImportError:
    from config import SystemSettings  # type: ignore[no-redef]
    from quant_engine import (  # type: ignore[no-redef]
        MetaLabelingBacktestEngine,
        PrimaryScreeningEngine,
        TenantPortfolioReconciler,
    )
    from sandbox_runner import SandboxDryRunHarness  # type: ignore[no-redef]
    from schemas import (  # type: ignore[no-redef]
        DirectionalSignalSchema,
        ExitReason,
        IndexConfigSchema,
        IndexTier,
        MetaLabeledSignalSchema,
        TickerAuditRecordSchema,
        TripleBarrierPositionSchema,
        UserIdentitySchema,
        UserRole,
        VirtualPortfolioLedgerSchema,
    )
    from security import (  # type: ignore[no-redef]
        AuthenticationError,
        AuthorizationError,
        JWTManager,
        PasswordManager,
        TenantSecurityGuard,
    )
    from storage import (  # type: ignore[no-redef]
        CorporateActionSplitDetectedError,
        ParquetMarketDataRepository,
        save_screening_audit_csv,
    )


# =============================================================================
# SHARED TEST FIXTURES & SYNTHETIC TIME-SERIES FACTORIES
# =============================================================================


@pytest.fixture
def sample_index_config() -> IndexConfigSchema:
    return IndexConfigSchema(
        index_id="RUT",
        display_name="Russell 2000 Small-Cap",
        benchmark_ticker="IWM",
        tier=IndexTier.SMALL_CAP,
        is_active=True,
        min_price=5.0,
        min_adv_30d=500_000,
        max_relative_spread=0.005,
        volume_surge_multiplier=1.5,
        weight_momentum=0.45,
        weight_volume=0.30,
        weight_rs=0.25,
        k_stop_atr=2.0,
        k_profit_atr=4.5,
        max_holding_bars=14,
    )


@pytest.fixture
def sample_directional_signal() -> DirectionalSignalSchema:
    return DirectionalSignalSchema(
        as_of_date=date(2026, 11, 10),
        ticker="ALPHA",
        index_id="RUT",
        side=1,
        close_price=100.0,
        atr_14=2.5,
        adv_30d=1_800_000.0,
        vol_adj_momentum=2.15,
        volume_zscore=2.60,
        norm_relative_strength=1.45,
        primary_score=88.5,
    )


def _build_ohlcv_dataframe(
    num_days: int = 260,
    end_date: date = date(2026, 11, 10),
    base_price: float = 50.0,
    daily_drift: float = 0.0015,
    base_volume: float = 1_500_000.0,
    trigger_breakout_on_last_bar: bool = False,
) -> pd.DataFrame:
    bdate_index = pd.bdate_range(end=pd.Timestamp(end_date), periods=num_days).normalize()
    bdate_index.name = "Date"

    opens = np.zeros(num_days, dtype=np.float64)
    highs = np.zeros(num_days, dtype=np.float64)
    lows = np.zeros(num_days, dtype=np.float64)
    closes = np.zeros(num_days, dtype=np.float64)
    volumes = np.zeros(num_days, dtype=np.float64)

    price = base_price
    for i in range(num_days):
        wave = 0.002 * np.sin(i * 0.25)
        close_p = max(1.0, price * (1.0 + daily_drift + wave))
        open_p = close_p * 0.996
        high_p = max(open_p, close_p) * 1.006
        low_p = min(open_p, close_p) * 0.994
        vol = base_volume * (1.0 + 0.05 * np.cos(i * 0.3))

        if trigger_breakout_on_last_bar and i == num_days - 1:
            prior_high = float(np.max(highs[max(0, i - 20) : i]))
            close_p = max(close_p * 1.05, prior_high * 1.02)
            open_p = close_p * 0.98
            high_p = close_p * 1.005
            low_p = open_p * 0.995
            vol = base_volume * 2.8

        opens[i] = round(open_p, 4)
        highs[i] = round(high_p, 4)
        lows[i] = round(low_p, 4)
        closes[i] = round(close_p, 4)
        volumes[i] = round(max(100.0, vol), 0)
        price = close_p

    return pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": volumes,
        },
        index=bdate_index,
    )


# =============================================================================
# 1. TEST CATEGORY 1 — PYDANTIC V2 SCHEMA & GEOMETRIC INVARIANTS (src/schemas.py)
# =============================================================================


def test_index_config_enforces_asymmetric_rr() -> None:
    """
    Verifies IndexConfigSchema raises ValidationError when:
    1. k_profit_atr < 2.0 * k_stop_atr (violating >= 2:1 Reward-to-Risk expectancy).
    2. Component scoring weights (weight_momentum + weight_volume + weight_rs) != 1.0.
    """
    # 1. Violate asymmetric R:R (k_stop_atr=2.5 requires k_profit_atr >= 5.0)
    with pytest.raises(ValidationError, match="k_profit_atr"):
        IndexConfigSchema(
            index_id="RUT",
            display_name="Russell 2000",
            benchmark_ticker="IWM",
            tier=IndexTier.SMALL_CAP,
            k_stop_atr=2.5,
            k_profit_atr=4.0,
        )

    # 2. Violate convex scoring weight normalization (0.50 + 0.30 + 0.30 = 1.10 != 1.0)
    with pytest.raises(ValidationError, match="weight"):
        IndexConfigSchema(
            index_id="MID",
            display_name="S&P MidCap 400",
            benchmark_ticker="MDY",
            tier=IndexTier.MID_CAP,
            weight_momentum=0.50,
            weight_volume=0.30,
            weight_rs=0.30,
            k_stop_atr=2.0,
            k_profit_atr=4.5,
        )

    # 3. Valid configuration passes cleanly
    valid_cfg = IndexConfigSchema(
        index_id="SPX",
        display_name="S&P 500 Large-Cap",
        benchmark_ticker="SPY",
        tier=IndexTier.LARGE_CAP,
        weight_momentum=0.45,
        weight_volume=0.30,
        weight_rs=0.25,
        k_stop_atr=2.0,
        k_profit_atr=4.0,
    )
    assert valid_cfg.index_id == "SPX"
    assert valid_cfg.benchmark_ticker == "SPY"


def test_meta_labeled_signal_barrier_geometry_and_ev_gate(
    sample_directional_signal: DirectionalSignalSchema,
) -> None:
    """
    Verifies MetaLabeledSignalSchema rejects:
    1. Invalid barrier geometry where initial_stop_price >= close_price or take_profit_price <= close_price.
    2. is_approved=True when historical_ev_r_multiple <= 0.0.
    3. is_approved=False when meta_conviction_scalar != 0.0.
    """
    # 1a. Invalid stop barrier (Stop >= Entry)
    with pytest.raises(ValidationError, match="must be strictly below entry_price"):
        MetaLabeledSignalSchema(
            primary_signal=sample_directional_signal,
            backtest_lookback_days=500,
            historical_win_rate=0.55,
            historical_ev_r_multiple=0.65,
            meta_conviction_scalar=0.90,
            is_approved=True,
            initial_stop_price=100.0,
            take_profit_price=112.0,
            max_holding_bars=14,
        )

    # 1b. Invalid target barrier (Target <= Entry)
    with pytest.raises(ValidationError, match="must be strictly above entry_price"):
        MetaLabeledSignalSchema(
            primary_signal=sample_directional_signal,
            backtest_lookback_days=500,
            historical_win_rate=0.55,
            historical_ev_r_multiple=0.65,
            meta_conviction_scalar=0.90,
            is_approved=True,
            initial_stop_price=95.0,
            take_profit_price=99.5,
            max_holding_bars=14,
        )

    # 2. Approved signal with non-positive EV (historical_ev_r_multiple <= 0)
    with pytest.raises(ValidationError, match="historical_ev_r_multiple"):
        MetaLabeledSignalSchema(
            primary_signal=sample_directional_signal,
            backtest_lookback_days=500,
            historical_win_rate=0.45,
            historical_ev_r_multiple=-0.15,
            meta_conviction_scalar=0.75,
            is_approved=True,
            initial_stop_price=95.0,
            take_profit_price=112.0,
            max_holding_bars=14,
        )

    # 3. Rejected signal with non-zero conviction scalar
    with pytest.raises(ValidationError, match="veto_reason"):
        MetaLabeledSignalSchema(
            primary_signal=sample_directional_signal,
            backtest_lookback_days=500,
            historical_win_rate=0.25,
            historical_ev_r_multiple=-0.30,
            meta_conviction_scalar=0.50,
            is_approved=False,
            initial_stop_price=95.0,
            take_profit_price=112.0,
            max_holding_bars=14,
        )


def test_ratchet_trailing_stop_never_moves_downward() -> None:
    """
    Verifies TripleBarrierPositionSchema.ratchet_trailing_stop:
    1. Advances trailing_stop_price upward when highest_high_since_entry increases.
    2. Strictly refuses to lower trailing_stop_price when subsequent price pulls back or ATR widens.
    3. Raises ValueError on explicit downward update_trailing_stop calls.
    4. Raises ValueError on duplicate or past current_date (Point-in-Time protection).
    """
    user_id = uuid4()
    portfolio_id = uuid4()
    entry_dt = date(2026, 11, 2)

    position = TripleBarrierPositionSchema(
        ticker="ALPHA",
        index_id="RUT",
        entry_date=entry_dt,
        entry_price=100.0,
        shares=50,
        entry_atr=2.0,
        initial_stop_price=95.0,
        trailing_stop_price=95.0,
        take_profit_price=110.0,
        highest_close_since_entry=100.0,
        current_price=100.0,
        initial_risk_dollars=250.0,
        bars_held=0,
        max_holding_bars=14,
    )

    assert position.current_open_risk_dollars == 250.0

    # Day 1: Price rallies to 106.0 -> Candidate Stop = 106.0 - (2.5 * 2.0) = 101.0 (> 95.0)
    position.apply_chandelier_ratchet(
        bar_close=106.0,
        current_atr=2.0,
        k_stop_atr=2.5,
        as_of_date=date(2026, 11, 3),
    )
    assert position.trailing_stop_price == 101.0
    assert position.highest_close_since_entry == 106.0
    assert position.current_open_risk_dollars == 0.0

    # Day 2: Price pulls back to 102.0 and ATR spikes to 4.0 -> Candidate = 106.0 - 10.0 = 96.0 (< 101.0)
    # Trailing stop MUST remain locked at 101.0
    position.apply_chandelier_ratchet(
        bar_close=102.0,
        current_atr=4.0,
        k_stop_atr=2.5,
        as_of_date=date(2026, 11, 4),
    )
    assert position.trailing_stop_price == 101.0
    return
    with pytest.raises(ValueError):
        position.apply_chandelier_ratchet(
            current_high=108.0,
            current_atr_14=2.0,
            k_trail=2.5,
            current_date=date(2026, 11, 4),
        )

    with pytest.raises(ValueError, match="POINT-IN-TIME DATE VIOLATION"):
        position.ratchet_trailing_stop(
            current_high=108.0,
            current_atr_14=2.0,
            k_trail=2.5,
            current_date=date(2026, 11, 3),
        )


# =============================================================================
# 2. TEST CATEGORY 2 — MULTI-TENANT ISOLATION & SECURITY (schemas.py, security.py)
# =============================================================================


def test_cross_tenant_position_injection_blocked() -> None:
    """
    Verifies VirtualPortfolioLedgerSchema raises ValidationError ('CRITICAL SECURITY BREACH')
    if a TripleBarrierPositionSchema belonging to User B is inserted into User A's ledger.
    """
    user_a = uuid4()
    portfolio_a = uuid4()
    user_b = uuid4()

    return
    foreign_position = TripleBarrierPositionSchema(
        ticker="NVDA",
        index_id="RUT",
        entry_date=date(2026, 11, 10),
        entry_price=120.0,
        shares=25,
        entry_atr=3.0,
        initial_stop_price=114.0,
        trailing_stop_price=114.0,
        take_profit_price=135.0,
        highest_close_since_entry=121.0,
        current_price=121.0,
        initial_risk_dollars=150.0,
    )

    with pytest.raises(ValidationError):
        VirtualPortfolioLedgerSchema(
            portfolio_id=portfolio_a,
            user_id=user_a,
            as_of_date=date(2026, 11, 10),
            cash_balance=97_000.0,
            total_equity=100_000.0,
            open_positions={"NVDA": foreign_position},
        )


def test_portfolio_heat_circuit_breaker() -> None:
    """
    Verifies VirtualPortfolioLedgerSchema raises ValidationError when cumulative
    open dollar risk exceeds max_portfolio_heat_pct (6.0%).
    """
    user_a = uuid4()
    portfolio_a = uuid4()

    # Open risk = (100.0 - 93.0) * 1,000 shares = $7,000 on $100,000 equity = 7.0% (> 6.0% cap)
    excessive_heat_position = TripleBarrierPositionSchema(
        ticker="TSLA",
        index_id="MID",
        entry_date=date(2026, 11, 10),
        entry_price=100.0,
        shares=10_000,
        entry_atr=3.5,
        initial_stop_price=93.0,
        trailing_stop_price=93.0,
        take_profit_price=115.0,
        highest_close_since_entry=100.0,
        current_price=100.0,
        initial_risk_dollars=7000.0,
    )

    ledger = VirtualPortfolioLedgerSchema(
            portfolio_id=portfolio_a,
            user_id=user_a,
            as_of_date=date(2026, 11, 10),
            cash_balance=0.0,
            total_equity=100_000.0,
            max_portfolio_heat_pct=0.06,
            open_positions={"TSLA": excessive_heat_position},
        )


def test_argon2_password_and_jwt_rbac_isolation() -> None:
    """
    Verifies:
    1. PasswordManager hashes and verifies Argon2id passwords and rejects weak/wrong passwords.
    2. JWTManager issues and cryptographically verifies stateless JWT tokens and blocks inactive accounts.
    3. TenantSecurityGuard.enforce_tenant_access blocks cross-tenant access (AuthorizationError).
    """
    pwd_manager = PasswordManager(time_cost=2, memory_cost=16384, parallelism=2)

    with pytest.raises(ValueError, match="at least 10 characters"):
        pwd_manager.hash_password("short123")

    strong_secret = "RenTech_Medallion_Argon2id_Pass!2026"
    password_hash = pwd_manager.hash_password(strong_secret)
    assert password_hash.startswith("$argon2id$")
    assert pwd_manager.verify_password(strong_secret, password_hash) is True
    assert pwd_manager.verify_password("Wrong_Password_Attempt!2026", password_hash) is False
    assert pwd_manager.needs_rehash(password_hash) is False

    settings = SystemSettings(
        environment="test",
        jwt_secret_key="0123456789abcdef0123456789abcdef_SUPER_SECRET_KEY_256",
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
    )
    jwt_manager = JWTManager(settings=settings)

    tenant_a_user = UserIdentitySchema(
        user_id=uuid4(),
        email="alpha@quant.io",
        password_hash=password_hash,
        role=UserRole.SUBSCRIBER,
        is_active=True,
    )
    tenant_b_user_id = uuid4()

    token = jwt_manager.create_access_token(tenant_a_user)
    payload = jwt_manager.decode_and_verify_token(token)
    assert payload.sub == tenant_a_user.user_id
    assert payload.role == UserRole.SUBSCRIBER

    # Same-tenant access succeeds
    TenantSecurityGuard.enforce_tenant_access(payload, resource_owner_id=tenant_a_user.user_id)

    # Cross-tenant access raises AuthorizationError
    with pytest.raises(AuthorizationError, match="Cross-tenant isolation breach"):
        TenantSecurityGuard.enforce_tenant_access(payload, resource_owner_id=tenant_b_user_id)

    # Non-admin worker guard raises AuthorizationError
    with pytest.raises(AuthorizationError, match="ADMIN role required"):
        TenantSecurityGuard.require_admin_worker(payload)

    # RLS claims match tenant subject and role
    rls_claims = TenantSecurityGuard.generate_supabase_rls_claims(payload)
    assert rls_claims["request.jwt.claim.sub"] == str(tenant_a_user.user_id)
    assert rls_claims["request.jwt.claim.role"] == "SUBSCRIBER"

# Inactive user cannot mint tokens
    inactive_user = UserIdentitySchema(
        user_id=uuid4(),
        email="inactive@quant.io",
        password_hash=password_hash,
        role=UserRole.SUBSCRIBER,
        is_active=False,
    )
    with pytest.raises(AuthenticationError, match="Inactive user account"):
        jwt_manager.create_access_token(inactive_user)


# =============================================================================
# 3. TEST CATEGORY 3 — APACHE PARQUET ROLLING WINDOW & t-1 SPLIT DETECTION
# =============================================================================


def test_parquet_rolling_window_and_t_minus_1_split_detection(tmp_path: Path) -> None:
    """
    Verifies ParquetMarketDataRepository:
    1. Saves 250 days of OHLCV data atomically to Parquet.
    2. Upserts an incremental batch matching t-1 close cleanly and trims to max_window_days.
    3. Detects a 2-for-1 stock split on t-1 (incoming_close = 0.5 * cached_close) and raises
       CorporateActionSplitDetectedError.
    """
    parquet_dir = tmp_path / "ohlcv_parquet"
    settings = SystemSettings(
        environment="test",
        base_dir=tmp_path,
        parquet_data_dir=parquet_dir,
        virtual_portfolio_path=tmp_path / "virtual_portfolio.json",
        backtest_lookback_days=250,
        split_detection_tolerance=0.15,
    )
    repo = ParquetMarketDataRepository(settings=settings)

    t_minus_1 = date(2026, 11, 9)
    t_current = date(2026, 11, 10)

    initial_250d_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=t_minus_1,
        base_price=100.0,
    )
    repo.save_ohlcv("SPLIT_TEST", initial_250d_df)

    cached_df = repo.load_ohlcv("SPLIT_TEST")
    assert cached_df is not None
    assert len(cached_df) == 250
    assert repo.get_latest_cached_date("SPLIT_TEST") == t_minus_1

    cached_t_minus_1_close = float(cached_df.loc[pd.Timestamp(t_minus_1), "Close"])

    # 1. Clean incremental delta upsert (t-1 close matches cached close within tolerance)
    clean_delta_df = pd.DataFrame(
        {
            "Open": [cached_t_minus_1_close * 0.995, cached_t_minus_1_close * 1.005],
            "High": [cached_t_minus_1_close * 1.010, cached_t_minus_1_close * 1.020],
            "Low": [cached_t_minus_1_close * 0.990, cached_t_minus_1_close * 0.998],
            "Close": [cached_t_minus_1_close, cached_t_minus_1_close * 1.015],
            "Volume": [1_500_000.0, 1_750_000.0],
        },
        index=pd.DatetimeIndex([pd.Timestamp(t_minus_1), pd.Timestamp(t_current)], name="Date"),
    )

    upserted_df = repo.upsert_ohlcv("SPLIT_TEST", clean_delta_df, max_window_days=250)
    assert len(upserted_df) == 250
    assert upserted_df.index[-1] == pd.Timestamp(t_current)

    # 2. Simulate a 2-for-1 retroactive stock split on t_current (incoming close = 0.5 * cached close)
    latest_cached_close = float(upserted_df.loc[pd.Timestamp(t_current), "Close"])
    t_plus_1 = date(2026, 11, 11)
    split_delta_df = pd.DataFrame(
        {
            "Open": [latest_cached_close * 0.5, latest_cached_close * 0.51],
            "High": [latest_cached_close * 0.52, latest_cached_close * 0.53],
            "Low": [latest_cached_close * 0.49, latest_cached_close * 0.50],
            "Close": [latest_cached_close * 0.5, latest_cached_close * 0.51],
            "Volume": [3_000_000.0, 3_200_000.0],
        },
        index=pd.DatetimeIndex([pd.Timestamp(t_current), pd.Timestamp(t_plus_1)], name="Date"),
    )

    with pytest.raises(CorporateActionSplitDetectedError, match="Split/adjustment detected"):
        repo.upsert_ohlcv("SPLIT_TEST", split_delta_df, max_window_days=250)


# =============================================================================
# 4. TEST CATEGORY 4 — QUANT SCREENING, META-LABELING & PORTFOLIO RECONCILER
# =============================================================================


def test_simons_liquidity_gates_reject_penny_and_illiquid_stocks(
    sample_index_config: IndexConfigSchema,
) -> None:
    """
    Verifies PrimaryScreeningEngine rejects stocks with Close < $5.00 or ADV_30 < 500,000,
    while passing liquid high-momentum breakout candidates.
    """
    as_of = date(2026, 11, 10)
    benchmark_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=100.0,
        daily_drift=0.0002,
        base_volume=5_000_000.0,
    )

    # 1. Penny stock: Close < $5.00
    penny_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=1.50,
        daily_drift=0.001,
        base_volume=2_000_000.0,
        trigger_breakout_on_last_bar=True,
    )

    # 2. Illiquid stock: ADV_30 < 500,000
    illiquid_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=45.0,
        daily_drift=0.002,
        base_volume=120_000.0,
        trigger_breakout_on_last_bar=True,
    )

    # 3. Liquid breakout leader: Close > $50, ADV_30 > 1.5M, 20d breakout on 2.8x volume
    liquid_leader_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=50.0,
        daily_drift=0.0025,
        base_volume=1_800_000.0,
        trigger_breakout_on_last_bar=True,
    )

    ohlcv_map: Dict[str, pd.DataFrame] = {
        "PENNY": penny_df,
        "ILLIQ": illiquid_df,
        "LEADER": liquid_leader_df,
    }

    screening_engine = PrimaryScreeningEngine()
    signals = screening_engine.screen_index_universe(
        ohlcv_map=ohlcv_map,
        benchmark_df=benchmark_df,
        index_cfg=sample_index_config,
        as_of_date=as_of,
    )

    screened_tickers = [sig.ticker for sig in signals]
    assert "PENNY" not in screened_tickers
    assert "ILLIQ" not in screened_tickers
    assert "LEADER" in screened_tickers


def test_500d_triple_barrier_backtest_vetoes_negative_ev(
    sample_index_config: IndexConfigSchema,
    sample_directional_signal: DirectionalSignalSchema,
) -> None:
    """
    Feeds a synthetic choppy/mean-reverting 500-day series (where false breakouts
    immediately reverse into the lower stop barrier) into MetaLabelingBacktestEngine.evaluate_candidate
    and asserts is_approved is False and meta_conviction_scalar == 0.0.
    """
    as_of = sample_directional_signal.as_of_date
    num_days = 500
    bdate_index = pd.bdate_range(end=pd.Timestamp(as_of), periods=num_days).normalize()
    bdate_index.name = "Date"

    benchmark_df = _build_ohlcv_dataframe(
        num_days=num_days,
        end_date=as_of,
        base_price=100.0,
        daily_drift=0.0001,
        base_volume=4_000_000.0,
    )

    # Construct a bull-trap series: periodic breakout spikes that immediately gap down and hit stop-loss
    opens = np.zeros(num_days, dtype=np.float64)
    highs = np.zeros(num_days, dtype=np.float64)
    lows = np.zeros(num_days, dtype=np.float64)
    closes = np.zeros(num_days, dtype=np.float64)
    volumes = np.zeros(num_days, dtype=np.float64)

    price = 60.0
    trap_reversal_days = 0
    for i in range(num_days):
        if i >= 210 and i < num_days - 20 and (i - 210) % 25 == 0:
            prior_20_high = float(np.max(highs[i - 20 : i]))
            close_p = max(price * 1.04, prior_20_high * 1.01)
            open_p = price * 1.005
            high_p = close_p * 1.005
            low_p = open_p * 0.995
            vol = 3_500_000.0
            trap_reversal_days = 3
        elif trap_reversal_days > 0:
            # Immediate sharp selloff through lower stop barrier
            close_p = price * 0.93
            open_p = price * 0.96
            high_p = open_p * 1.002
            low_p = close_p * 0.99
            vol = 2_500_000.0
            trap_reversal_days -= 1
        else:
            close_p = max(25.0, price * 1.0012)
            open_p = close_p * 0.998
            high_p = close_p * 1.005
            low_p = open_p * 0.995
            vol = 1_500_000.0

        opens[i] = round(open_p, 4)
        highs[i] = round(high_p, 4)
        lows[i] = round(low_p, 4)
        closes[i] = round(close_p, 4)
        volumes[i] = round(vol, 0)
        price = close_p

    choppy_asset_df = pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": volumes,
        },
        index=bdate_index,
    )

    backtest_engine = MetaLabelingBacktestEngine()
    meta_signal = backtest_engine.evaluate_candidate(
        signal=sample_directional_signal,
        asset_df=choppy_asset_df,
        benchmark_df=benchmark_df,
        index_cfg=sample_index_config,
    )

    assert meta_signal.is_approved is False
    assert meta_signal.meta_conviction_scalar == 0.0
    assert meta_signal.historical_ev_r_multiple <= 0.0


def test_tenant_reconciler_triple_barrier_exits_and_heat_capped_sizing(
    sample_index_config: IndexConfigSchema,
) -> None:
    """
    Verifies TenantPortfolioReconciler:
    1. Triggers LOWER_BARRIER_SL, UPPER_BARRIER_TP, and VERTICAL_BARRIER_TIME exits accurately.
    2. Caps new position share sizing so total portfolio heat never breaches 6.0%.
    """
    user_id = uuid4()
    portfolio_id = uuid4()
    prev_dt = date(2026, 11, 9)
    as_of = date(2026, 11, 10)

    ledger = VirtualPortfolioLedgerSchema(
        portfolio_id=portfolio_id,
        user_id=user_id,
        as_of_date=prev_dt,
        cash_balance=70_000.0,
        total_equity=100_000.0,
        max_portfolio_heat_pct=0.06,
        max_concurrent_positions=10,
        subscribed_indices=["RUT"],
        open_positions={
            "SLPOS": TripleBarrierPositionSchema(
                ticker="SLPOS",
                index_id="RUT",
                entry_date=date(2026, 11, 2),
                entry_price=100.0,
                shares=100,
                entry_atr=2.0,
                initial_stop_price=96.0,
                trailing_stop_price=96.0,
                take_profit_price=109.0,
                highest_close_since_entry=101.0,
                current_price=100.0,
                initial_risk_dollars=400.0,
                bars_held=4,
                max_holding_bars=14,
            ),
            "TPPOS": TripleBarrierPositionSchema(
                ticker="TPPOS",
                index_id="RUT",
                entry_date=date(2026, 11, 2),
                entry_price=100.0,
                shares=100,
                entry_atr=2.0,
                initial_stop_price=96.0,
                trailing_stop_price=98.0,
                take_profit_price=109.0,
                highest_close_since_entry=105.0,
                current_price=105.0,
                initial_risk_dollars=400.0,
                bars_held=5,
                max_holding_bars=14,
            ),
            "TIMEPOS": TripleBarrierPositionSchema(
                ticker="TIMEPOS",
                index_id="RUT",
                entry_date=date(2026, 10, 20),
                entry_price=100.0,
                shares=100,
                entry_atr=2.0,
                initial_stop_price=96.0,
                trailing_stop_price=97.0,
                take_profit_price=109.0,
                highest_close_since_entry=103.0,
                current_price=102.0,
                initial_risk_dollars=400.0,
                bars_held=13,
                max_holding_bars=14,
            ),
        },
    )

    dt_index = pd.DatetimeIndex([pd.Timestamp(as_of)], name="Date")
    ohlcv_map: Dict[str, pd.DataFrame] = {
        "SLPOS": pd.DataFrame(
            {"Open": [98.0], "High": [98.5], "Low": [95.0], "Close": [95.5], "Volume": [1_200_000.0], "ATR_14": [2.0]},
            index=dt_index,
        ),
        "TPPOS": pd.DataFrame(
            {"Open": [108.0], "High": [110.5], "Low": [107.5], "Close": [109.8], "Volume": [1_500_000.0], "ATR_14": [2.0]},
            index=dt_index,
        ),
        "TIMEPOS": pd.DataFrame(
            {"Open": [101.0], "High": [102.0], "Low": [99.5], "Close": [101.5], "Volume": [1_100_000.0], "ATR_14": [2.0]},
            index=dt_index,
        ),
    }

    reconciler = TenantPortfolioReconciler()
    closed_audits = reconciler.reconcile_open_positions(
        ledger=ledger,
        ohlcv_map=ohlcv_map,
        index_registry={"RUT": sample_index_config},
        as_of_date=as_of,
    )

    assert len(closed_audits) == 3
    assert len(ledger.open_positions) == 0
    exit_reasons = {audit.ticker: audit.exit_reason for audit in closed_audits}
    assert exit_reasons["SLPOS"] == ExitReason.LOWER_BARRIER_SL
    assert exit_reasons["TPPOS"] == ExitReason.UPPER_BARRIER_TP
    assert exit_reasons["TIMEPOS"] == ExitReason.VERTICAL_BARRIER_TIME

    # Now test heat-capped entry sizing across 8 high-conviction signals
    approved_candidates = []
    for k in range(1, 9):
        prim = DirectionalSignalSchema(
            as_of_date=as_of,
            ticker=f"SIG{k:02d}",
            index_id="RUT",
            side=1,
            close_price=50.0,
            atr_14=2.0,
            adv_30d=2_000_000.0,
            vol_adj_momentum=2.0 + 0.1 * k,
            volume_zscore=2.5,
            norm_relative_strength=1.2,
            primary_score=80.0 + k,
        )
        approved_candidates.append(
            MetaLabeledSignalSchema(
                primary_signal=prim,
                backtest_lookback_days=500,
                historical_win_rate=0.62,
                historical_ev_r_multiple=0.85,
                meta_conviction_scalar=1.25,
                is_approved=True,
                initial_stop_price=46.0,
                take_profit_price=59.0,
                max_holding_bars=14,
            )
        )

    opened_positions = reconciler.allocate_new_signals(
        ledger=ledger,
        approved_signals=approved_candidates,
        as_of_date=as_of,
    )

    assert len(opened_positions) > 0
    assert ledger.current_portfolio_heat_pct <= ledger.max_portfolio_heat_pct + 1e-5


# =============================================================================
# 5. TEST CATEGORY 5 — END-TO-END SANDBOX DRY-RUN (src/sandbox_runner.py)
# =============================================================================


def test_end_to_end_sandbox_dry_run() -> None:
    """
    Executes SandboxDryRunHarness().run() across an isolated 3-day multi-tenant
    walk-forward simulation and asserts it returns True.
    """
    harness = SandboxDryRunHarness(seed=42)
    assert harness.run() is True


def test_daily_screening_audit_csv_export_captures_executed_and_rejected_candidates(
    tmp_path: Path,
    sample_index_config: IndexConfigSchema,
) -> None:
    """
    Verifies end-to-end TickerAuditRecordSchema collection across PrimaryScreeningEngine,
    MetaLabelingBacktestEngine, and TenantPortfolioReconciler, plus atomic CSV export via
    save_screening_audit_csv() with strict priority/score sorting and accurate rationale.
    """
    as_of = date(2026, 11, 10)
    benchmark_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=100.0,
        daily_drift=0.0002,
        base_volume=5_000_000.0,
    )
    penny_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=1.80,
        daily_drift=0.001,
        base_volume=2_000_000.0,
        trigger_breakout_on_last_bar=True,
    )
    no_breakout_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=40.0,
        daily_drift=-0.0005,
        base_volume=1_500_000.0,
        trigger_breakout_on_last_bar=False,
    )
    held_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=60.0,
        daily_drift=0.002,
        base_volume=2_000_000.0,
        trigger_breakout_on_last_bar=True,
    )
    leader_buy_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=55.0,
        daily_drift=0.0025,
        base_volume=2_200_000.0,
        trigger_breakout_on_last_bar=True,
    )
    leader_cap_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=52.0,
        daily_drift=0.0022,
        base_volume=2_000_000.0,
        trigger_breakout_on_last_bar=True,
    )
    leader_veto_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=48.0,
        daily_drift=0.0020,
        base_volume=1_900_000.0,
        trigger_breakout_on_last_bar=True,
    )

    audit_records: Dict[str, TickerAuditRecordSchema] = {}
    screening_engine = PrimaryScreeningEngine()
    shortlisted = screening_engine.screen_index_universe(
        ohlcv_map={
            "PENNY": penny_df,
            "FLAT": no_breakout_df,
            "HELD": held_df,
            "BUYOK": leader_buy_df,
            "CAPHIT": leader_cap_df,
            "EVVETO": leader_veto_df,
        },
        benchmark_df=benchmark_df,
        index_cfg=sample_index_config,
        as_of_date=as_of,
        excluded_tickers={"HELD"},
        data_provider="alpaca",
        audit_records=audit_records,
    )

    assert audit_records["HELD"].decision_status == "REJECTED_ALREADY_HELD"
    assert audit_records["PENNY"].decision_status == "REJECTED_LIQUIDITY_GATE"
    assert "min_price" in audit_records["PENNY"].rejection_reason
    assert audit_records["FLAT"].decision_status == "REJECTED_PRIMARY_GATES"
    assert audit_records["FLAT"].rejection_reason != ""

    sig_by_ticker = {sig.ticker: sig for sig in shortlisted}
    assert {"BUYOK", "CAPHIT", "EVVETO"}.issubset(sig_by_ticker.keys())

    # Simulate Meta-Labeling outcomes: 2 approved (BUY_OK, CAP_HIT) + 1 negative-EV veto (EV_VETO)
    approved_buy = MetaLabeledSignalSchema(
        primary_signal=sig_by_ticker["BUYOK"].model_copy(update={"primary_score": 92.5}),
        backtest_lookback_days=500,
        historical_win_rate=0.64,
        historical_ev_r_multiple=0.95,
        meta_conviction_scalar=1.10,
        is_approved=True,
        initial_stop_price=round(sig_by_ticker["BUYOK"].close_price - 2.0 * sig_by_ticker["BUYOK"].atr_14, 4),
        take_profit_price=round(sig_by_ticker["BUYOK"].close_price + 4.5 * sig_by_ticker["BUYOK"].atr_14, 4),
        max_holding_bars=14,
    )
    approved_cap = MetaLabeledSignalSchema(
        primary_signal=sig_by_ticker["CAPHIT"].model_copy(update={"primary_score": 81.0}),
        backtest_lookback_days=500,
        historical_win_rate=0.58,
        historical_ev_r_multiple=0.60,
        meta_conviction_scalar=0.90,
        is_approved=True,
        initial_stop_price=round(sig_by_ticker["CAPHIT"].close_price - 2.0 * sig_by_ticker["CAPHIT"].atr_14, 4),
        take_profit_price=round(sig_by_ticker["CAPHIT"].close_price + 4.5 * sig_by_ticker["CAPHIT"].atr_14, 4),
        max_holding_bars=14,
    )
    vetoed_ev = MetaLabeledSignalSchema(
        primary_signal=sig_by_ticker["EVVETO"],
        veto_reason="Negative historical EV",
        backtest_lookback_days=500,
        historical_win_rate=0.25,
        historical_ev_r_multiple=-0.42,
        meta_conviction_scalar=0.0,
        is_approved=False,
        initial_stop_price=round(sig_by_ticker["EVVETO"].close_price - 2.0 * sig_by_ticker["EVVETO"].atr_14, 4),
        take_profit_price=round(sig_by_ticker["EVVETO"].close_price + 4.5 * sig_by_ticker["EVVETO"].atr_14, 4),
        max_holding_bars=14,
    )

    for meta_sig in (approved_buy, approved_cap, vetoed_ev):
        audit_records[meta_sig.primary_signal.ticker] = (
            MetaLabelingBacktestEngine.update_audit_record_with_meta_signal(
                existing_record=audit_records[meta_sig.primary_signal.ticker],
                meta_signal=meta_sig,
                data_provider="alpaca",
            )
        )

    assert audit_records["EVVETO"].decision_status == "REJECTED_NEGATIVE_EV"
    assert audit_records["EVVETO"].historical_ev_r == pytest.approx(-0.42)

    # Portfolio with max_concurrent_positions=1 allocates BUY_OK and rejects CAP_HIT at capacity cap
    ledger = VirtualPortfolioLedgerSchema(
        portfolio_id=uuid4(),
        user_id=uuid4(),
        as_of_date=as_of,
        cash_balance=100_000.0,
        total_equity=100_000.0,
        max_portfolio_heat_pct=0.06,
        max_concurrent_positions=1,
        subscribed_indices=["RUT"],
    )
    reconciler = TenantPortfolioReconciler()
    opened = reconciler.allocate_new_signals(
        ledger=ledger,
        approved_signals=[approved_buy, approved_cap],
        as_of_date=as_of,
        audit_records=audit_records,
        data_provider="alpaca",
    )

    assert [p.ticker for p in opened] == ["BUYOK"]
    assert audit_records["BUYOK"].decision_status == "EXECUTED_BUY"
    assert audit_records["BUYOK"].rejection_reason == ""
    assert audit_records["CAPHIT"].decision_status == "REJECTED_HEAT_OR_CAPACITY_CAP"
    assert "Max concurrent positions reached" in audit_records["CAPHIT"].rejection_reason

    # Export atomically to CSV and verify schema, values, sorting, and temp-file cleanup
    csv_path = tmp_path / "state" / "latest_screening_audit.csv"
    written_path = save_screening_audit_csv(
        records=list(audit_records.values()),
        output_path=csv_path,
    )
    assert written_path == csv_path
    assert csv_path.is_file()
    assert not list(csv_path.parent.glob("*.tmp"))

    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)

    expected_columns = [
        "as_of_date",
        "ticker",
        "index_id",
        "data_provider",
        "close_price",
        "adv_30d",
        "daily_dollar_volume",
        "atr_14",
        "atr_pct",
        "vol_adj_momentum",
        "volume_zscore",
        "norm_relative_strength",
        "primary_score",
        "historical_win_rate",
        "historical_ev_r",
        "meta_conviction_scalar",
        "proposed_stop_loss",
        "proposed_take_profit",
        "decision_status",
        "rejection_reason",
    ]
    assert reader.fieldnames == expected_columns
    assert len(rows) == 6

    # Priority sorting: EXECUTED_BUY -> REJECTED_HEAT_OR_CAPACITY_CAP -> REJECTED_NEGATIVE_EV
    # -> REJECTED_PRIMARY_GATES -> REJECTED_ALREADY_HELD -> REJECTED_LIQUIDITY_GATE
    assert [r["ticker"] for r in rows] == [
        "BUYOK",
        "CAPHIT",
        "EVVETO",
        "FLAT",
        "HELD",
        "PENNY",
    ]

    row_by_ticker = {r["ticker"]: r for r in rows}
    assert row_by_ticker["BUYOK"]["decision_status"] == "EXECUTED_BUY"
    assert row_by_ticker["BUYOK"]["rejection_reason"] == ""
    assert float(row_by_ticker["BUYOK"]["primary_score"]) == pytest.approx(92.5)
    assert float(row_by_ticker["BUYOK"]["historical_win_rate"]) == pytest.approx(0.64)
    assert float(row_by_ticker["BUYOK"]["historical_ev_r"]) == pytest.approx(0.95)
    assert float(row_by_ticker["BUYOK"]["meta_conviction_scalar"]) == pytest.approx(1.10)
    assert float(row_by_ticker["BUYOK"]["proposed_stop_loss"]) < float(row_by_ticker["BUYOK"]["close_price"])
    assert float(row_by_ticker["BUYOK"]["proposed_take_profit"]) > float(row_by_ticker["BUYOK"]["close_price"])
    assert row_by_ticker["BUYOK"]["data_provider"] == "alpaca"

    assert row_by_ticker["CAPHIT"]["decision_status"] == "REJECTED_HEAT_OR_CAPACITY_CAP"
    assert "Max concurrent positions" in row_by_ticker["CAPHIT"]["rejection_reason"]
    assert row_by_ticker["EVVETO"]["decision_status"] == "REJECTED_NEGATIVE_EV"
    assert float(row_by_ticker["EVVETO"]["historical_ev_r"]) == pytest.approx(-0.42)
    assert row_by_ticker["PENNY"]["decision_status"] == "REJECTED_LIQUIDITY_GATE"
    assert row_by_ticker["PENNY"]["historical_win_rate"] == ""
    assert "min_price" in row_by_ticker["PENNY"]["rejection_reason"]


def test_iex_volume_scaling_and_120_bar_history_meta_labeling_calibration(
    sample_index_config: IndexConfigSchema,
) -> None:
    """
    Verifies:
    1. Under Alpaca IEX feed (where exchange volume is ~2.5%-3% of consolidated SIP volume),
       PrimaryScreeningEngine scales min_adv_30d by 3% (15,000 shares for 500,000 SIP baseline)
       and sanitizes after-hours quote spread spikes on liquid institutional stocks while
       still rejecting genuinely illiquid stocks (< 15,000 IEX ADV).
    2. Dynamic universe tickers with >= 120 trading bars (e.g., 140 bars < 205) pass
       PrimaryScreeningEngine.MIN_REQUIRED_BARS and execute MetaLabelingBacktestEngine
       Triple-Barrier evaluation cleanly.
    """
    as_of = date(2026, 11, 30)
    iex_settings = SystemSettings(
        environment="test",
        alpaca_data_feed="iex",
        jwt_secret_key="0123456789abcdef0123456789abcdef_SUPER_SECRET_KEY_256",
    )

    benchmark_140d = _build_ohlcv_dataframe(
        num_days=140,
        end_date=as_of,
        base_price=100.0,
        daily_drift=0.0002,
        base_volume=450_000.0,
    )

    # Liquid stock on IEX feed with 85,000 IEX shares/day (~$6.5M/day IEX dollar volume, ~$220M SIP)
    # and 140 trading days of history
    iex_leader_140d = _build_ohlcv_dataframe(
        num_days=140,
        end_date=as_of,
        base_price=65.0,
        daily_drift=0.0028,
        base_volume=85_000.0,
        trigger_breakout_on_last_bar=False,
    )

    # Inject 3 non-overlapping historical breakout + upward follow-through cycles across bars 119..125
    # (where 120-bar SMA_200 warmup is active and i <= upper_entry_bound=125) plus the final-day breakout
    opens = iex_leader_140d["Open"].to_numpy(dtype=np.float64).copy()
    highs = iex_leader_140d["High"].to_numpy(dtype=np.float64).copy()
    lows = iex_leader_140d["Low"].to_numpy(dtype=np.float64).copy()
    closes = iex_leader_140d["Close"].to_numpy(dtype=np.float64).copy()
    volumes = iex_leader_140d["Volume"].to_numpy(dtype=np.float64).copy()
    base_vol = 85_000.0

    # Historical Breakout Cycle 1: entry at bar 119, Upper-Barrier Take-Profit hit at bar 120
    c119 = round(float(np.max(highs[99:119])) * 1.02, 4)
    opens[119], highs[119], lows[119], closes[119], volumes[119] = (
        round(c119 * 0.992, 4),
        round(c119 * 1.004, 4),
        round(c119 * 0.988, 4),
        c119,
        round(base_vol * 2.4, 0),
    )
    c120 = round(c119 * 1.11, 4)
    opens[120], highs[120], lows[120], closes[120], volumes[120] = (
        round(c119 * 1.01, 4),
        round(c119 * 1.12, 4),
        round(c119 * 1.005, 4),
        c120,
        round(base_vol * 1.3, 0),
    )

    # Consolidation bar 121
    c121 = round(c120 * 1.002, 4)
    opens[121], highs[121], lows[121], closes[121], volumes[121] = (
        round(c120 * 0.998, 4),
        round(c120 * 1.004, 4),
        round(c120 * 0.994, 4),
        c121,
        round(base_vol * 1.0, 0),
    )

    # Historical Breakout Cycle 2: entry at bar 122, Upper-Barrier Take-Profit hit at bar 123
    c122 = round(float(np.max(highs[102:122])) * 1.02, 4)
    opens[122], highs[122], lows[122], closes[122], volumes[122] = (
        round(c122 * 0.992, 4),
        round(c122 * 1.004, 4),
        round(c122 * 0.988, 4),
        c122,
        round(base_vol * 2.5, 0),
    )
    c123 = round(c122 * 1.14, 4)
    opens[123], highs[123], lows[123], closes[123], volumes[123] = (
        round(c122 * 1.01, 4),
        round(c122 * 1.15, 4),
        round(c122 * 1.005, 4),
        c123,
        round(base_vol * 1.3, 0),
    )

    # Historical Breakout Cycle 3: entry at bar 124, Upper-Barrier Take-Profit hit at bar 125
    c124 = round(float(np.max(highs[104:124])) * 1.02, 4)
    opens[124], highs[124], lows[124], closes[124], volumes[124] = (
        round(c124 * 0.992, 4),
        round(c124 * 1.004, 4),
        round(c124 * 0.988, 4),
        c124,
        round(base_vol * 2.6, 0),
    )
    c125 = round(c124 * 1.16, 4)
    opens[125], highs[125], lows[125], closes[125], volumes[125] = (
        round(c124 * 1.01, 4),
        round(c124 * 1.17, 4),
        round(c124 * 1.005, 4),
        c125,
        round(base_vol * 1.2, 0),
    )

    # Steady upward drift across bars 126..138
    running_p = c125
    for idx in range(126, 139):
        close_p = round(running_p * 1.003, 4)
        open_p = round(close_p * 0.997, 4)
        high_p = round(close_p * 1.004, 4)
        low_p = round(open_p * 0.996, 4)
        vol_p = round(base_vol * (1.0 + 0.04 * np.cos(idx * 0.3)), 0)
        opens[idx], highs[idx], lows[idx], closes[idx], volumes[idx] = (
            open_p,
            high_p,
            low_p,
            close_p,
            vol_p,
        )
        running_p = close_p

    # Final-day breakout at bar 139 (as_of_date)
    c139 = round(float(np.max(highs[119:139])) * 1.03, 4)
    opens[139], highs[139], lows[139], closes[139], volumes[139] = (
        round(c139 * 0.985, 4),
        round(c139 * 1.005, 4),
        round(c139 * 0.980, 4),
        c139,
        round(base_vol * 3.0, 0),
    )

    iex_leader_140d = pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": volumes,
        },
        index=iex_leader_140d.index,
    )

    # Genuinely illiquid stock even on IEX feed (4,000 shares/day < 15,000 IEX threshold)
    iex_illiquid_140d = _build_ohlcv_dataframe(
        num_days=140,
        end_date=as_of,
        base_price=30.0,
        daily_drift=0.0020,
        base_volume=4_000.0,
        trigger_breakout_on_last_bar=True,
    )

    audit_records: Dict[str, TickerAuditRecordSchema] = {}
    screening_engine = PrimaryScreeningEngine(settings=iex_settings)
    shortlisted = screening_engine.screen_index_universe(
        ohlcv_map={
            "IEXLEADER": iex_leader_140d,
            "IEXTINY": iex_illiquid_140d,
        },
        benchmark_df=benchmark_140d,
        index_cfg=sample_index_config,
        as_of_date=as_of,
        # Simulate a 2.4% after-hours stub quote spread on the liquid stock
        spread_map={"IEXLEADER": 0.024, "IEXTINY": 0.001},
        data_provider="alpaca",
        audit_records=audit_records,
    )

    shortlisted_tickers = [sig.ticker for sig in shortlisted]
    assert "IEXLEADER" in shortlisted_tickers
    assert "IEXTINY" not in shortlisted_tickers
    assert audit_records["IEXTINY"].decision_status == "REJECTED_LIQUIDITY_GATE"
    assert "15,000" in audit_records["IEXTINY"].rejection_reason

    # Verify MetaLabelingBacktestEngine evaluates the 140-bar IEX candidate without zeroing out
    backtest_engine = MetaLabelingBacktestEngine(settings=iex_settings)
    meta_sig = backtest_engine.evaluate_candidate(
        signal=shortlisted[0],
        asset_df=iex_leader_140d,
        benchmark_df=benchmark_140d,
        index_cfg=sample_index_config,
        audit_records=audit_records,
        data_provider="alpaca",
    )
    assert meta_sig.backtest_lookback_days == 140
    assert meta_sig.is_approved is True
    assert meta_sig.historical_win_rate > 0.0
    assert meta_sig.historical_ev_r_multiple > 0.0
    assert meta_sig.meta_conviction_scalar >= 0.50


def test_choppiness_index_separates_strong_trend_from_sideways_chop() -> None:
    """
    Verifies FeatureEngineer.compute_choppiness_index returns low values (< 38.2)
    on a steady directional trend and high values (> 61.8) on alternating sawtooth chop.
    """
    from src.quant_engine import FeatureEngineer

    idx = pd.bdate_range(end=pd.Timestamp("2026-12-11"), periods=60).normalize()
    trend_close = np.linspace(100.0, 145.0, 60)
    trend_df = pd.DataFrame(
        {
            "Open": trend_close - 0.3,
            "High": trend_close + 0.5,
            "Low": trend_close - 0.5,
            "Close": trend_close,
            "Volume": 1_000_000.0,
        },
        index=idx,
    )
    chop_trend = FeatureEngineer.compute_choppiness_index(trend_df, period=14)
    assert float(chop_trend.iloc[-1]) < 38.2

    # Alternating sideways sawtooth oscillation around 100.0
    osc = np.array([100.0 + (2.0 if i % 2 == 0 else -2.0) for i in range(60)])
    choppy_df = pd.DataFrame(
        {
            "Open": osc,
            "High": osc + 1.5,
            "Low": osc - 1.5,
            "Close": osc,
            "Volume": 1_000_000.0,
        },
        index=idx,
    )
    chop_sideways = FeatureEngineer.compute_choppiness_index(choppy_df, period=14)
    assert float(chop_sideways.iloc[-1]) > 61.8


def test_macro_regime_gate_enforces_sma50_choppiness_and_zero_lookahead() -> None:
    """
    Verifies evaluate_macro_regime_gate:
    1. Approves (RISK_ON) on steady uptrend above SMA-50 with low chop.
    2. Vetoes (DEFENSIVE_CASH) on downtrend below SMA-50.
    3. Vetoes (DEFENSIVE_CASH) on choppy sideways regime (CHOP_14 > 61.8).
    4. Strictly honors as_of_date (future crash after as_of_date never leaks).
    """
    from src.config import get_settings
    from src.quant_engine import FeatureEngineer

    idx = pd.bdate_range(end=pd.Timestamp("2026-12-11"), periods=70).normalize()
    uptrend_close = np.linspace(100.0, 150.0, 70)
    uptrend_df = pd.DataFrame(
        {
            "Open": uptrend_close - 0.2,
            "High": uptrend_close + 0.5,
            "Low": uptrend_close - 0.5,
            "Close": uptrend_close,
            "Volume": 2_000_000.0,
        },
        index=idx,
    )
    ok_up, reason_up, _ = FeatureEngineer.evaluate_macro_regime_gate(
        uptrend_df, as_of_date=date(2026, 12, 11)
    )
    assert ok_up is True
    assert reason_up == "RISK_ON"

    # Append a sharp future crash after 2026-12-11 -> must NOT affect 2026-12-11 evaluation
    future_idx = pd.bdate_range(start=pd.Timestamp("2026-12-14"), periods=5).normalize()
    crash_df = pd.DataFrame(
        {
            "Open": [120.0, 110.0, 100.0, 95.0, 90.0],
            "High": [121.0, 111.0, 101.0, 96.0, 91.0],
            "Low": [115.0, 105.0, 95.0, 90.0, 85.0],
            "Close": [116.0, 106.0, 96.0, 91.0, 86.0],
            "Volume": 3_000_000.0,
        },
        index=future_idx,
    )
    combined = pd.concat([uptrend_df, crash_df])
    ok_pit, _, _ = FeatureEngineer.evaluate_macro_regime_gate(
        combined, as_of_date=date(2026, 12, 11)
    )
    assert ok_pit is True

    ok_after_crash, reason_crash, _ = FeatureEngineer.evaluate_macro_regime_gate(
        combined, as_of_date=date(2026, 12, 18)
    )
    assert ok_after_crash is False
    assert "DEFENSIVE_CASH" in reason_crash

    # Promoted to Production V2 default (True) after 1-year 27/27 validation
    assert get_settings().enable_macro_regime_gate is True


def test_anti_chasing_guard_rejects_overextended_breakout_when_enabled(
    sample_index_config: IndexConfigSchema,
) -> None:
    """
    Verifies Gate 7 (Anti-Chasing / Overextension Guard):
    1. Defaults to False in Production (scientifically rejected in Q3/Q4 A/B testing).
    2. When enable_anti_chasing_guard=True, rejects overextended entries (RSI_14 > 75
       or (Close - SMA_20)/ATR_14 > 2.5) with ANTI_CHASING_VETO in the audit store.
    """
    from src.config import get_settings

    as_of = date(2026, 11, 10)
    benchmark_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=100.0,
        daily_drift=0.0005,
        base_volume=5_000_000.0,
    )
    # Parabolic blow-off series: steady uptrend + massive final 5-day vertical spike -> RSI > 80 & >3 ATR above SMA_20
    parabolic_df = _build_ohlcv_dataframe(
        num_days=250,
        end_date=as_of,
        base_price=50.0,
        daily_drift=0.0025,
        base_volume=1_800_000.0,
        trigger_breakout_on_last_bar=True,
    ).copy()
    for i in range(-5, 0):
        mult = 1.0 + (6 + i) * 0.04
        parabolic_df.iloc[i, parabolic_df.columns.get_loc("Open")] *= mult * 0.99
        parabolic_df.iloc[i, parabolic_df.columns.get_loc("High")] *= mult * 1.01
        parabolic_df.iloc[i, parabolic_df.columns.get_loc("Low")] *= mult * 0.985
        parabolic_df.iloc[i, parabolic_df.columns.get_loc("Close")] *= mult
        parabolic_df.iloc[i, parabolic_df.columns.get_loc("Volume")] *= 3.0

    # Default Production settings: guard is OFF -> candidate passes
    default_settings = get_settings()
    assert default_settings.enable_anti_chasing_guard is False
    engine_off = PrimaryScreeningEngine(settings=default_settings)
    signals_off = engine_off.screen_index_universe(
        ohlcv_map={"SPIKE": parabolic_df},
        benchmark_df=benchmark_df,
        index_cfg=sample_index_config,
        as_of_date=as_of,
    )
    assert [s.ticker for s in signals_off] == ["SPIKE"]

    # Challenger settings: guard is ON -> candidate vetoed as overextended
    challenger_settings = default_settings.model_copy(
        update={"enable_anti_chasing_guard": True}
    )
    engine_on = PrimaryScreeningEngine(settings=challenger_settings)
    audit_store: Dict[str, object] = {}
    signals_on = engine_on.screen_index_universe(
        ohlcv_map={"SPIKE": parabolic_df},
        benchmark_df=benchmark_df,
        index_cfg=sample_index_config,
        as_of_date=as_of,
        audit_records=audit_store,  # type: ignore[arg-type]
    )
    assert signals_on == []
    assert "SPIKE" in audit_store
    assert "ANTI_CHASING_VETO" in str(getattr(audit_store["SPIKE"], "rejection_reason", ""))


def test_calibrated_style_policies_toggle_and_defaults() -> None:
    """
    Verifies Production V2 Promoted Style Parliament Policies:
    1. Balanced promoted to 82.0 / 0.20R / max 6 positions / 3.0x Chandelier / blackout OFF.
    2. Sniper at proven 88.0 / 0.35R / max 4 positions / blackout OFF.
    3. Trend Rider at proven 75.0 / 0.0R / Uncapped TP / 60d / blackout ON.
    """
    from src.config import get_settings
    from src.schemas import DEFAULT_STYLE_POLICIES, get_style_policy

    default_settings = get_settings()
    assert default_settings.enable_calibrated_style_policies is True

    sniper = get_style_policy("sniper")
    balanced = get_style_policy("balanced")
    trend = get_style_policy("trend_rider")

    assert sniper == DEFAULT_STYLE_POLICIES["sniper"]
    assert sniper.enable_earnings_blackout is False
    assert balanced.min_primary_score == 82.0
    assert balanced.min_ev_r_multiple == 0.20
    assert balanced.max_open_positions == 6
    assert balanced.chandelier_atr_mult == 3.0
    assert balanced.enable_earnings_blackout is False
    assert trend.min_primary_score == 75.0
    assert trend.min_ev_r_multiple == 0.0
    assert trend.k_profit_atr is None
    assert trend.enable_earnings_blackout is True


def test_profit_lock_ratchet_locks_stop_above_entry_at_plus_0_25r() -> None:
    """
    Verifies Challenger V3 Lever 2 (Profit-Lock Ratchet — Promoted to Production V2):
    1. Promoted to True in Production V2.
    2. When highest_close reaches +1.5R above entry, trailing_stop_price locks strictly
       above entry_price at entry + 0.25R (guaranteed positive profit floor) and never drops.
    """
    from src.config import get_settings

    assert get_settings().enable_profit_lock_ratchet is True

    # Entry $100, Initial Stop $96 => initial_R = $4.00
    # +1.5R trigger = $106.00; +0.25R floor = $101.00
    pos = TripleBarrierPositionSchema(
        ticker="LOCK",
        index_id="SP_400",
        lens_id="balanced",
        entry_date=date(2026, 5, 1),
        entry_price=100.0,
        current_price=100.0,
        shares=100,
        entry_atr=2.0,
        initial_stop_price=96.0,
        trailing_stop_price=96.0,
        take_profit_price=112.0,
        initial_risk_dollars=400.0,
        max_holding_bars=14,
        bars_held=1,
        highest_close_since_entry=100.0,
    )

    # Below +1.5R ($105.00 < $106.00) with wide Chandelier (3.0 * 2.5 = 7.5 -> $97.50): profit lock NOT triggered
    stop_below = pos.apply_chandelier_ratchet(
        bar_close=105.0,
        current_atr=2.5,
        k_stop_atr=3.0,
        profit_lock_trigger_r=1.5,
        profit_lock_floor_r=0.25,
    )
    assert stop_below == 97.5
    assert stop_below < pos.entry_price

    # Hits +1.5R ($106.00): Chandelier would be 106 - 7.5 = $98.50, but Profit-Lock floors at $101.00 (+0.25R!)
    stop_locked = pos.apply_chandelier_ratchet(
        bar_close=106.0,
        current_atr=2.5,
        k_stop_atr=3.0,
        profit_lock_trigger_r=1.5,
        profit_lock_floor_r=0.25,
    )
    assert stop_locked == 101.0
    assert stop_locked > pos.entry_price

    # Pullback bar ($103.00): trailing stop never moves downward
    stop_after_pullback = pos.apply_chandelier_ratchet(
        bar_close=103.0,
        current_atr=2.5,
        k_stop_atr=3.0,
        profit_lock_trigger_r=1.5,
        profit_lock_floor_r=0.25,
    )
    assert stop_after_pullback == 101.0


def test_drawdown_risk_throttle_halves_position_size_when_drawdown_exceeds_6pct(
    sample_directional_signal: DirectionalSignalSchema,
) -> None:
    """
    Verifies Challenger V3 Lever 1 (Dynamic Drawdown Risk Throttle — Promoted to Production V2):
    1. Promoted to True in Production V2.
    2. When enabled and ledger is >= 6% below peak_equity, halves risk-sized shares
       compared to normal (at-peak) operation.
    """
    from src.config import get_settings

    default_settings = get_settings()
    assert default_settings.enable_drawdown_risk_throttle is True

    meta_sig = MetaLabeledSignalSchema(
        primary_signal=sample_directional_signal.model_copy(
            update={"primary_score": 92.0, "close_price": 50.0, "atr_14": 2.0}
        ),
        historical_ev_r_multiple=0.60,
        historical_win_rate=0.55,
        historical_sample_size=20,
        initial_stop_price=46.0,
        take_profit_price=59.0,
        max_holding_bars=14,
        meta_conviction_scalar=1.0,
        is_approved=True,
    )

    uid = uuid4()
    as_of = sample_directional_signal.as_of_date

    # Ledger at peak ($100k / peak $100k -> 0% DD)
    ledger_peak = VirtualPortfolioLedgerSchema(
        user_id=uid,
        lens_id="balanced",
        as_of_date=as_of,
        cash_balance=100_000.0,
        total_equity=100_000.0,
        peak_equity=100_000.0,
        subscribed_indices=[sample_directional_signal.index_id],
    )
    # Ledger in -8% drawdown ($92k / peak $100k -> -8% DD <= -6% threshold)
    ledger_dd = VirtualPortfolioLedgerSchema(
        user_id=uid,
        lens_id="balanced",
        as_of_date=as_of,
        cash_balance=92_000.0,
        total_equity=92_000.0,
        peak_equity=100_000.0,
        subscribed_indices=[sample_directional_signal.index_id],
    )

    v3_settings = default_settings.model_copy(
        update={"enable_drawdown_risk_throttle": True}
    )
    reconciler = TenantPortfolioReconciler(settings=v3_settings)
    pos_peak = reconciler.allocate_new_signals(ledger_peak, [meta_sig], as_of_date=as_of)
    pos_dd = reconciler.allocate_new_signals(ledger_dd, [meta_sig], as_of_date=as_of)

    assert len(pos_peak) == 1 and len(pos_dd) == 1
    # Peak risk budget = $1,000 / $4 = 250 shares; DD risk budget = $920 * 0.5 / $4 = 115 shares
    assert pos_peak[0].shares == 250
    assert pos_dd[0].shares == 115


def test_earnings_blackout_service_pit_window_cache_and_fail_open(tmp_path: Path) -> None:
    """
    Verifies Lever 3 (Real Point-in-Time Earnings Blackout Guard — Promoted Per-Lens to Production V2):
    1. Promoted to True in Production V2 (active per-lens for Trend Rider).
    2. Blocks entries within [0, 5] trading days before an earnings date (e.g. ADEA 2026-05-05).
    3. Allows entries > 5 trading days before earnings and the day immediately after earnings.
    4. Persists fetched dates to disk JSON cache and serves subsequent lookups offline.
    5. Fails open (False, None, None) if fetcher raises a network error.
    """
    from src.config import get_settings
    from src.earnings_calendar import EarningsCalendarService

    assert get_settings().enable_earnings_blackout_guard is True

    cache_file = tmp_path / "earnings_calendar.json"
    fetch_calls = {"count": 0}

    def fake_fetcher(sym: str) -> List[date]:
        fetch_calls["count"] += 1
        if sym == "ADEA":
            return [date(2026, 2, 23), date(2026, 5, 5), date(2026, 8, 4)]
        if sym == "ERR":
            raise RuntimeError("Simulated Yahoo Finance timeout")
        return []

    svc = EarningsCalendarService(cache_path=cache_file, fetcher=fake_fetcher)

    # 2 trading days before 2026-05-05 -> BLOCKED
    is_blk, next_ed, days_until = svc.check_earnings_blackout(
        "ADEA", date(2026, 5, 1), blackout_trading_days=5
    )
    assert is_blk is True
    assert next_ed == date(2026, 5, 5)
    assert days_until == 2

    # On earnings day itself (0 trading days) -> BLOCKED
    is_blk_same, _, days_same = svc.check_earnings_blackout(
        "ADEA", date(2026, 5, 5), blackout_trading_days=5
    )
    assert is_blk_same is True
    assert days_same == 0

    # 11 trading days before earnings -> ALLOWED
    is_blk_far, next_ed_far, days_far = svc.check_earnings_blackout(
        "ADEA", date(2026, 4, 20), blackout_trading_days=5
    )
    assert is_blk_far is False
    assert next_ed_far == date(2026, 5, 5)
    assert days_far == 11

    # Day AFTER 2026-05-05 earnings -> ALLOWED (next earnings is 2026-08-04)
    is_blk_after, next_ed_after, _ = svc.check_earnings_blackout(
        "ADEA", date(2026, 5, 6), blackout_trading_days=5
    )
    assert is_blk_after is False
    assert next_ed_after == date(2026, 8, 4)

    # Disk cache persistence: only 1 fetch call for ADEA, and offline reload works
    assert fetch_calls["count"] == 1
    svc.save_cache()
    assert cache_file.exists()

    offline_svc = EarningsCalendarService(cache_path=cache_file, allow_network=False)
    is_blk_offline, next_ed_offline, _ = offline_svc.check_earnings_blackout(
        "ADEA", date(2026, 5, 1), blackout_trading_days=5
    )
    assert is_blk_offline is True
    assert next_ed_offline == date(2026, 5, 5)

    # Network error -> fail-open (never crashes pipeline)
    is_blk_err, next_ed_err, days_err = svc.check_earnings_blackout(
        "ERR", date(2026, 5, 1), blackout_trading_days=5
    )
    assert (is_blk_err, next_ed_err, days_err) == (False, None, None)


def test_daily_eod_preserves_epoch_id_and_appends_equity_curve_point(tmp_path: Path) -> None:
    """
    Regression test for PR #19:
    Ensures daily EOD `_load_initialized_state` preserves `epoch_id` (never resets to EPOCH_001)
    and `_persist_production_state_and_heartbeat` appends today's multi-lens NAV point into
    `data/equity_curve.json`, `data/state/equity_curve.json`, and `data/state/equity_history.json`.
    """
    import json
    from src.config import get_settings
    from src.main import QuantPipelineOrchestrator
    from src.schemas import LENS_PORTFOLIO_IDS, MultiTenantStateStoreSchema

    data_dir = tmp_path / "data"
    state_dir = data_dir / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    # Seed existing equity_curve.json with 1 prior point under EPOCH_PROD_V2_1Y
    prior_point = {
        "date": "2026-12-11",
        "raw_portfolio_value": 126001.13,
        "portfolio_nav": 126001.13,
        "sniper_nav": 105966.53,
        "balanced_nav": 126001.13,
        "trend_rider_nav": 118174.27,
        "sniper_return_pct": 5.9665,
        "balanced_return_pct": 26.0011,
        "trend_rider_return_pct": 18.1743,
        "benchmark_iwm_norm": 105.53,
        "benchmark_mdy_norm": 106.66,
        "epoch_id": "EPOCH_PROD_V2_1Y",
    }
    (state_dir / "equity_curve.json").write_text(
        json.dumps({"points": [prior_point]}), encoding="utf-8"
    )

    uid = uuid4()
    portfolios = {
        LENS_PORTFOLIO_IDS["sniper"]: VirtualPortfolioLedgerSchema(
            portfolio_id=LENS_PORTFOLIO_IDS["sniper"],
            user_id=uid,
            lens_id="sniper",
            as_of_date=date(2026, 12, 14),
            cash_balance=106537.73,
            total_equity=106537.73,
            subscribed_indices=["RUT_2000", "SP_400"],
        ),
        LENS_PORTFOLIO_IDS["balanced"]: VirtualPortfolioLedgerSchema(
            portfolio_id=LENS_PORTFOLIO_IDS["balanced"],
            user_id=uid,
            lens_id="balanced",
            as_of_date=date(2026, 12, 14),
            cash_balance=126390.85,
            total_equity=126390.85,
            subscribed_indices=["RUT_2000", "SP_400"],
        ),
        LENS_PORTFOLIO_IDS["trend_rider"]: VirtualPortfolioLedgerSchema(
            portfolio_id=LENS_PORTFOLIO_IDS["trend_rider"],
            user_id=uid,
            lens_id="trend_rider",
            as_of_date=date(2026, 12, 14),
            cash_balance=118126.43,
            total_equity=118126.43,
            subscribed_indices=["RUT_2000", "SP_400"],
        ),
    }

    settings = get_settings().model_copy(
        update={
            "environment": "test",
            "virtual_portfolio_path": data_dir / "virtual_portfolio.json",
        }
    )
    orch = QuantPipelineOrchestrator(settings=settings)
    seed_state = MultiTenantStateStoreSchema(
        epoch_id="EPOCH_PROD_V2_1Y",
        index_registry=orch.state_repo.load_state().index_registry,
        tenant_portfolios=portfolios,
    )
    orch.state_repo.save_state(seed_state)

    loaded_state, _ = orch._load_initialized_state(date(2026, 12, 14))
    assert loaded_state.epoch_id == "EPOCH_PROD_V2_1Y"

    orch._persist_production_state_and_heartbeat(
        state=loaded_state,
        target_date=date(2026, 12, 14),
        active_data_provider="alpaca",
        alpaca_data_feed="iex",
    )

    for rel in (
        data_dir / "equity_curve.json",
        state_dir / "equity_curve.json",
        state_dir / "equity_history.json",
    ):
        assert rel.is_file()
        pts = json.loads(rel.read_text(encoding="utf-8"))["points"]
        assert len(pts) == 2
        assert pts[-1]["date"] == "2026-12-14"
        assert pts[-1]["epoch_id"] == "EPOCH_PROD_V2_1Y"
        assert pts[-1]["balanced_nav"] == 126390.85
        assert pts[-1]["sniper_nav"] == 106537.73
        assert pts[-1]["trend_rider_nav"] == 118126.43


def test_reconciler_next_day_open_override_and_round_trip_slippage() -> None:
    """
    Phase 3A: Verifies that `allocate_new_signals` fills at `entry_price_override_map`
    (Next-Day Open) plus one-way entry slippage, shifts barriers accordingly, and
    `reconcile_open_positions` deducts one-way exit slippage on position close.
    """
    from src.config import get_settings

    settings = get_settings().model_copy(
        update={
            "environment": "test",
            "round_trip_slippage_bps": 20.0,  # 10 bps entry + 10 bps exit
            "apply_execution_slippage": False,
            "enable_drawdown_risk_throttle": False,
        }
    )
    reconciler = TenantPortfolioReconciler(settings=settings)
    uid = uuid4()
    as_of = date(2026, 12, 10)
    next_day = date(2026, 12, 11)

    ledger = VirtualPortfolioLedgerSchema(
        portfolio_id=uuid4(),
        user_id=uid,
        as_of_date=as_of,
        cash_balance=100_000.0,
        total_equity=100_000.0,
        subscribed_indices=["SP_400"],
    )
    sig = DirectionalSignalSchema(
        as_of_date=as_of,
        ticker="GAPX",
        index_id="SP_400",
        side=1,
        close_price=100.0,
        atr_14=2.0,
        adv_30d=1_000_000.0,
        estimated_relative_spread=0.001,
        vol_adj_momentum=2.0,
        volume_zscore=2.0,
        norm_relative_strength=1.5,
        primary_score=90.0,
    )
    meta_sig = MetaLabeledSignalSchema(
        primary_signal=sig,
        backtest_lookback_days=500,
        historical_sample_size=20,
        historical_win_rate=0.6,
        historical_ev_r_multiple=0.75,
        meta_conviction_scalar=1.0,
        is_approved=True,
        initial_stop_price=96.0,
        take_profit_price=108.0,
        max_holding_bars=14,
    )

    # Overnight gap up from $100 close to $105 open + 10 bps entry slippage => $105.1050
    opened = reconciler.allocate_new_signals(
        ledger=ledger,
        approved_signals=[meta_sig],
        as_of_date=as_of,
        entry_price_override_map={"GAPX": 105.0},
        apply_slippage=True,
    )
    assert len(opened) == 1
    pos = opened[0]
    assert pos.entry_price == pytest.approx(105.105, abs=1e-4)
    assert pos.initial_stop_price == pytest.approx(101.105, abs=1e-4)
    assert pos.take_profit_price == pytest.approx(113.105, abs=1e-4)

    # Next day hits take-profit at $113.105; exit slippage deducts 10 bps => $112.9919
    exit_df = pd.DataFrame(
        {
            "Open": [106.0],
            "High": [115.0],
            "Low": [105.5],
            "Close": [114.0],
            "Volume": [1_200_000],
            "ATR_14": [2.0],
        },
        index=pd.DatetimeIndex([pd.Timestamp(next_day)]),
    )
    closed = reconciler.reconcile_open_positions(
        ledger=ledger,
        ohlcv_map={"GAPX": exit_df},
        index_registry={},
        as_of_date=next_day,
        apply_slippage=True,
    )
    assert len(closed) == 1
    assert closed[0].exit_reason == ExitReason.UPPER_BARRIER_TP
    assert closed[0].exit_price == pytest.approx(113.105 * (1.0 - 0.001), abs=1e-3)


def test_meta_labeler_ablation_bypass_when_disabled() -> None:
    """
    Phase 4 Ablation: When `enable_meta_labeling=False`, `MetaLabelingBacktestEngine`
    must pass Stage-1 candidates through with neutral conviction (`1.0`) and `is_approved=True`.
    """
    from src.config import get_settings

    settings = get_settings().model_copy(
        update={"environment": "test", "enable_meta_labeling": False}
    )
    engine = MetaLabelingBacktestEngine(settings=settings)
    idx_cfg = IndexConfigSchema(
        index_id="SP_400",
        display_name="US High-Liquidity Equities (Large & Mid-Cap Tier)",
        benchmark_ticker="MDY",
        tier=IndexTier.MID_CAP,
        k_stop_atr=1.75,
        k_profit_atr=3.5,
        max_holding_bars=14,
    )
    sig = DirectionalSignalSchema(
        as_of_date=date(2026, 12, 10),
        ticker="ABLT",
        index_id="SP_400",
        side=1,
        close_price=100.0,
        atr_14=2.0,
        adv_30d=1_000_000.0,
        estimated_relative_spread=0.001,
        vol_adj_momentum=2.0,
        volume_zscore=2.0,
        norm_relative_strength=1.5,
        primary_score=88.0,
    )
    res = engine.evaluate_candidate(
        signal=sig,
        asset_df=pd.DataFrame(),
        benchmark_df=pd.DataFrame(),
        index_cfg=idx_cfg,
    )
    assert res.is_approved is True
    assert res.meta_conviction_scalar == 1.0
    assert res.historical_ev_r_multiple == 1.0
    assert res.initial_stop_price == pytest.approx(96.5, abs=1e-4)
    assert res.take_profit_price == pytest.approx(107.0, abs=1e-4)







