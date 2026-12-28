from datetime import date
from types import SimpleNamespace

from src.config import SystemSettings
from src.drawdown_throttle import evaluate_drawdown_throttle
from src.main import STAGING_UNIFIED_30_35_35_WEIGHTS, UNIFIED_SLEEVE_WEIGHTS
from src.quant_engine import RocketLensEngine
from src.replay_runner import parse_replay_cli_args


def test_production_defaults_unchanged():
    settings = SystemSettings()
    assert settings.staging_unified_30_35_35_enabled is False
    assert settings.effective_unified_sleeve_weights == {
        "balanced": 0.45,
        "trend_rider": 0.40,
        "rocket": 0.15,
        "sniper": 0.0,
    }
    assert UNIFIED_SLEEVE_WEIGHTS == settings.effective_unified_sleeve_weights
    assert settings.effective_regime_gated_throttle_lenses == frozenset()
    rk = settings.effective_rocket_policy_config
    assert rk.initial_stop_extra_buffer_pct == 0.0
    assert rk.max_initial_stop_pct == 7.0
    assert rk.runner_trailing_sma == 20
    assert rk.min_adr_pct_20d == 3.0
    assert rk.progressive_exposure.pilot_risk_scalar == 0.75
    assert rk.progressive_exposure.full_risk_scalar == 1.75


def test_staging_unified_30_35_35_flag_config():
    settings = SystemSettings(staging_unified_30_35_35_enabled=True)
    assert settings.effective_unified_sleeve_weights == STAGING_UNIFIED_30_35_35_WEIGHTS
    assert settings.effective_unified_sleeve_weights == {
        "balanced": 0.30,
        "trend_rider": 0.35,
        "rocket": 0.35,
        "sniper": 0.0,
    }
    assert "trend_rider" in settings.effective_regime_gated_throttle_lenses
    assert "balanced" not in settings.effective_regime_gated_throttle_lenses
    rk = settings.effective_rocket_policy_config
    assert rk.runner_trailing_sma == 20
    assert rk.min_adr_pct_20d == 3.0
    assert rk.progressive_exposure.pilot_risk_scalar == 0.75
    assert rk.progressive_exposure.full_risk_scalar == 1.75
    assert rk.initial_stop_extra_buffer_pct == 3.5
    assert rk.max_initial_stop_pct == 10.5


def test_regime_gated_3tier_throttle_behavior():
    ledger = SimpleNamespace(
        total_equity=88_000.0,
        peak_equity=100_000.0,
        equity_history_tail=[100_000.0, 88_000.0],
        rolling_peak_equity=100_000.0,
        closed_trades_audit=[],
    )
    # Bull regime (SPY > SMA200): bypasses drawdown throttle -> 1.0x
    ev_bull = evaluate_drawdown_throttle(
        ledger,
        as_of_date=date(2024, 6, 3),
        enable_drawdown_risk_throttle=True,
        throttle_mode="REGIME_GATED_3TIER",
        pre_session_equity=88_000.0,
        pre_session_peak_equity=100_000.0,
        spy_above_sma200=True,
    )
    assert ev_bull.effective_scalar == 1.0

    # Bear regime (SPY <= SMA200): 3-tier throttle active (-12% DD -> 0.50x)
    ev_bear = evaluate_drawdown_throttle(
        ledger,
        as_of_date=date(2022, 6, 3),
        enable_drawdown_risk_throttle=True,
        throttle_mode="REGIME_GATED_3TIER",
        pre_session_equity=88_000.0,
        pre_session_peak_equity=100_000.0,
        spy_above_sma200=False,
    )
    assert ev_bear.effective_scalar == 0.50


def test_rocket_v3_wider_stop_buffer_and_proportional_risk_cap():
    prod_cfg = SystemSettings().effective_rocket_policy_config
    stg_cfg = SystemSettings(staging_unified_30_35_35_enabled=True).effective_rocket_policy_config

    fill = 100.0
    # Baseline stop: min(96.0, 100 - 4.0) = 96.0 (4.0% stop)
    base_stop = RocketLensEngine.compute_initial_hard_stop(
        entry_price=fill, breakout_day_low=96.0, adr_20_dollars=4.0, cfg=prod_cfg
    )
    assert base_stop == 96.0

    # STAGING +3.5% buffer: 96.0 - 3.5 = 92.5 (7.5% stop, within -10.5% cap)
    stg_stop = RocketLensEngine.compute_initial_hard_stop(
        entry_price=fill, breakout_day_low=96.0, adr_20_dollars=4.0, cfg=stg_cfg
    )
    assert stg_stop == 92.5

    # Hard cap check: baseline hits -7.0% (93.0), STAGING widens to 93.0 - 3.5 = 89.5 (-10.5% cap)
    capped_stop = RocketLensEngine.compute_initial_hard_stop(
        entry_price=fill, breakout_day_low=85.0, adr_20_dollars=10.0, cfg=stg_cfg
    )
    assert capped_stop == 89.5

    # Constant dollar risk proportional sizing check
    risk_dollars = 150.0
    base_shares = int(risk_dollars // (fill - base_stop))
    stg_shares = int(risk_dollars // (fill - stg_stop))
    assert stg_shares < base_shares
    assert abs(stg_shares * (fill - stg_stop) - risk_dollars) <= (fill - stg_stop)


def test_replay_cli_staging_unified_flag():
    args = parse_replay_cli_args(
        ["--start-date", "2021-01-04", "--end-date", "2026-12-14", "--staging-unified-30-35-35"]
    )
    assert args.staging_unified_30_35_35 is True
