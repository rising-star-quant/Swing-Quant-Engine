from __future__ import annotations

from datetime import date
from typing import Dict, get_args

import numpy as np
import pandas as pd
import pytest

from src.drawdown_throttle import evaluate_progressive_exposure
from src.quant_engine import RocketLensEngine, RocketPositionState
from src.schemas import ProgressiveExposureConfig, RocketPolicyConfig, ThrottleMode

N_BARS = 260
DATES = pd.bdate_range("2025-01-02", periods=N_BARS)
AS_OF = DATES[-1].date()


# ---------------------------------------------------------------------------
# Synthetic data helpers
# ---------------------------------------------------------------------------


def _make_df(
    start: float,
    end: float,
    *,
    spread: float = 0.045,
    vol: float = 500_000.0,
    breakout: bool = False,
    last_close_override: float | None = None,
) -> pd.DataFrame:
    closes = np.linspace(start, end, N_BARS)
    if breakout:
        closes[-11:-1] = end * 0.99
        closes[-1] = end * 1.04
    if last_close_override is not None:
        closes[-1] = last_close_override
    highs = closes * (1.0 + spread / 2.0)
    lows = closes * (1.0 - spread / 2.0)
    opens = closes * 0.995
    vols = np.full(N_BARS, vol, dtype=float)
    if breakout:
        vols[-1] = vol * 1.5
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols},
        index=DATES,
    )


def _qqq() -> pd.DataFrame:
    return _make_df(400.0, 450.0, spread=0.015, vol=30_000_000.0)


def _laggards(n: int = 9) -> Dict[str, pd.DataFrame]:
    return {
        f"LAG{i}": _make_df(100.0, 110.0 + i, spread=0.02) for i in range(1, n + 1)
    }


def _screen(leader: pd.DataFrame, cfg: RocketPolicyConfig | None = None):
    engine = RocketLensEngine(cfg)
    universe = {"LEAD": leader, **_laggards()}
    return engine.screen_nasdaq_universe(
        universe, as_of_date=AS_OF, benchmark_qqq_df=_qqq()
    )


# ---------------------------------------------------------------------------
# 1. Schema & defaults (Step 1)
# ---------------------------------------------------------------------------


def test_progressive_exposure_config_defaults() -> None:
    pe = ProgressiveExposureConfig()
    assert pe.regime_symbols == ["QQQ", "SPY"]
    assert pe.regime_sma_period == 200
    assert pe.regime_confirm_days == 3
    assert (pe.pilot_max_slots, pe.pilot_risk_scalar) == (2, 0.75)
    assert (pe.full_max_slots, pe.full_risk_scalar) == (4, 1.75)
    assert pe.consecutive_losses_to_pilot == 2
    assert pe.consecutive_wins_to_full == 2


def test_rocket_policy_config_defaults() -> None:
    cfg = RocketPolicyConfig()
    assert cfg.lens_id == "rocket"
    assert cfg.throttle_mode == "PROGRESSIVE_EXPOSURE"
    assert cfg.etf_sleeve_dedicated_slots == 0
    assert cfg.enable_cash_yield is True
    assert cfg.min_adv_usd_30d == 20_000_000.0
    assert cfg.min_adr_pct_20d == 3.0
    assert cfg.rs_percentile_min == 85.0
    assert cfg.max_pct_from_52w_high == 15.0
    assert cfg.max_initial_stop_pct == 7.0
    assert cfg.partial_take_profit_r == 2.0
    assert cfg.partial_take_profit_fraction == pytest.approx(1 / 3)
    assert cfg.partial_time_stop_days == 5
    assert cfg.runner_trailing_sma == 20
    assert cfg.progressive_exposure == ProgressiveExposureConfig()


def test_throttle_mode_includes_progressive_exposure() -> None:
    modes = get_args(ThrottleMode)
    assert "PROGRESSIVE_EXPOSURE" in modes
    assert "LEGACY_HWM" in modes
    assert "THREE_TIER_HYSTERESIS" in modes


# ---------------------------------------------------------------------------
# 2. PROGRESSIVE_EXPOSURE state machine (Step 2)
# ---------------------------------------------------------------------------


def test_to_cash_after_three_sessions_below_sma_qqq_or_spy() -> None:
    # QQQ below SMA(200) for 3 sessions, SPY healthy -> CASH from any state.
    for start in ("PILOT", "FULL"):
        res = evaluate_progressive_exposure(
            current_state=start,
            regime_symbol_closes={"QQQ": [99.0, 98.0, 97.0], "SPY": [105.0, 106.0, 107.0]},
            regime_symbol_smas={"QQQ": [100.0] * 3, "SPY": [100.0] * 3},
        )
        assert (res.state, res.max_slots, res.risk_scalar) == ("CASH", 0, 0.0)

    # Same for SPY alone.
    res = evaluate_progressive_exposure(
        current_state="FULL",
        regime_symbol_closes={"QQQ": [105.0] * 3, "SPY": [99.0, 98.0, 97.0]},
        regime_symbol_smas={"QQQ": [100.0] * 3, "SPY": [100.0] * 3},
    )
    assert res.state == "CASH"


def test_two_sessions_below_sma_does_not_trigger_cash() -> None:
    res = evaluate_progressive_exposure(
        current_state="FULL",
        regime_symbol_closes={"QQQ": [105.0, 99.0, 98.0], "SPY": [105.0] * 3},
        regime_symbol_smas={"QQQ": [100.0] * 3, "SPY": [100.0] * 3},
    )
    assert res.state == "FULL"


def test_cash_to_pilot_requires_both_symbols_above_sma() -> None:
    only_spy = evaluate_progressive_exposure(
        current_state="CASH",
        regime_symbol_closes={"QQQ": [100.0], "SPY": [105.0]},
        regime_symbol_smas={"QQQ": [100.0], "SPY": [100.0]},
    )
    assert only_spy.state == "CASH"

    both = evaluate_progressive_exposure(
        current_state="CASH",
        regime_symbol_closes={"QQQ": [101.0], "SPY": [105.0]},
        regime_symbol_smas={"QQQ": [100.0], "SPY": [100.0]},
    )
    assert (both.state, both.max_slots, both.risk_scalar) == ("PILOT", 2, 0.75)


def test_pilot_to_full_on_breakeven_open_trade() -> None:
    res = evaluate_progressive_exposure(
        current_state="PILOT",
        bear_regime_triggered=False,
        regime_open=True,
        has_breakeven_open_trade=True,
    )
    assert (res.state, res.max_slots, res.risk_scalar) == ("FULL", 4, 1.75)


def test_pilot_to_full_on_two_consecutive_closed_wins() -> None:
    res = evaluate_progressive_exposure(
        current_state="PILOT",
        bear_regime_triggered=False,
        regime_open=True,
        as_of_date=date(2026, 6, 10),
        closed_trades=[
            {"exit_date": date(2026, 6, 1), "realized_pnl_dollars": -100.0},
            {"exit_date": date(2026, 6, 3), "realized_pnl_dollars": 250.0},
            {"exit_date": date(2026, 6, 5), "realized_pnl_dollars": 300.0},
        ],
    )
    assert (res.state, res.max_slots, res.risk_scalar) == ("FULL", 4, 1.75)


def test_pilot_holds_without_cushion() -> None:
    res = evaluate_progressive_exposure(
        current_state="PILOT",
        bear_regime_triggered=False,
        regime_open=True,
        as_of_date=date(2026, 6, 10),
        closed_trades=[
            {"exit_date": date(2026, 6, 3), "realized_pnl_dollars": -50.0},
            {"exit_date": date(2026, 6, 5), "realized_pnl_dollars": 300.0},
        ],
    )
    assert res.state == "PILOT"


def test_full_downgrades_to_pilot_on_two_consecutive_losses() -> None:
    res = evaluate_progressive_exposure(
        current_state="FULL",
        bear_regime_triggered=False,
        regime_open=True,
        as_of_date=date(2026, 6, 10),
        closed_trades=[
            {"exit_date": date(2026, 6, 1), "realized_pnl_dollars": 200.0},
            {"exit_date": date(2026, 6, 3), "realized_pnl_dollars": -150.0},
            {"exit_date": date(2026, 6, 5), "realized_pnl_dollars": -120.0},
        ],
    )
    assert (res.state, res.max_slots, res.risk_scalar) == ("PILOT", 2, 0.75)


# ---------------------------------------------------------------------------
# 3. Rocket screening (Step 3)
# ---------------------------------------------------------------------------


def test_screening_passes_valid_leader() -> None:
    cands = _screen(_make_df(100.0, 220.0, breakout=True))
    assert [c.ticker for c in cands] == ["LEAD"]
    c = cands[0]
    assert c.rs_rank_pct >= 85.0
    assert c.adr_pct_20d >= 3.0
    assert c.adv_usd_30d >= 20_000_000.0
    assert c.close_price > c.pivot_high
    assert c.close_price > c.sma_50 > c.sma_200


def test_screening_rejects_low_adv() -> None:
    # ~$30k/day dollar volume << $20M
    assert _screen(_make_df(100.0, 220.0, breakout=True, vol=1_000.0)) == []


def test_screening_rejects_low_adr() -> None:
    assert _screen(_make_df(100.0, 220.0, breakout=True, spread=0.02)) == []


def test_screening_rejects_trend_template_failure() -> None:
    # Declining stock: Close < SMA(50) < SMA(200) and far from highs.
    assert _screen(_make_df(220.0, 100.0, breakout=True)) == []


def test_screening_rejects_far_from_52w_high() -> None:
    # Breakout bar spikes then close is overridden to < 0.85 * High_52w while still above SMAs.
    leader = _make_df(100.0, 220.0, breakout=True)
    leader.iloc[-120, leader.columns.get_loc("High")] = 600.0  # 52w high far above close
    assert _screen(leader) == []


def test_screening_rejects_low_rs_rank() -> None:
    # Leader weaker than every laggard -> RS rank below 85.
    engine = RocketLensEngine()
    universe = {"WEAK": _make_df(100.0, 105.0, breakout=True)}
    for i in range(1, 10):
        universe[f"STR{i}"] = _make_df(100.0, 200.0 + i * 5.0, spread=0.045)
    cands = engine.screen_nasdaq_universe(
        universe, as_of_date=AS_OF, benchmark_qqq_df=_qqq()
    )
    assert "WEAK" not in [c.ticker for c in cands]


def test_screening_requires_breakout_trigger() -> None:
    # Strong leader but no breakout above pivot / no volume surge.
    assert _screen(_make_df(100.0, 220.0, breakout=False)) == []


def test_engine_rejects_etf_sleeve() -> None:
    with pytest.raises(ValueError):
        RocketLensEngine(RocketPolicyConfig(etf_sleeve_dedicated_slots=2))


# ---------------------------------------------------------------------------
# 3b. Initial hard stop
# ---------------------------------------------------------------------------


def test_initial_stop_lower_of_breakout_low_and_adr() -> None:
    # breakout low 96 vs ADR stop 95 -> lower (95)
    assert RocketLensEngine.compute_initial_hard_stop(100.0, 96.0, 5.0) == 95.0
    # breakout low 94 vs ADR stop 96 -> lower (94)
    assert RocketLensEngine.compute_initial_hard_stop(100.0, 94.0, 4.0) == 94.0


def test_initial_stop_capped_at_seven_percent() -> None:
    assert RocketLensEngine.compute_initial_hard_stop(100.0, 90.0, 8.0) == 93.0
    assert RocketLensEngine.compute_initial_hard_stop(100.0, 99.0, 20.0) == 93.0


# ---------------------------------------------------------------------------
# 3c. Two-leg hybrid exit
# ---------------------------------------------------------------------------


def _position(**overrides) -> RocketPositionState:
    base = dict(
        ticker="LEAD",
        entry_date=date(2026, 1, 2),
        entry_price=100.0,
        initial_shares=90,
        remaining_shares=90,
        initial_stop_price=95.0,
        active_stop_price=95.0,
        bars_held=1,
        leg1_taken=False,
    )
    base.update(overrides)
    return RocketPositionState(**base)


def test_leg1_partial_at_plus_2r_moves_stop_to_breakeven() -> None:
    d = RocketLensEngine().evaluate_two_leg_exit(
        _position(),
        bar_open=105.0,
        bar_high=110.5,  # >= 100 + 2 * 5
        bar_low=104.0,
        bar_close=109.0,
        runner_sma=104.0,
    )
    assert d.action == "PARTIAL_EXIT_LEG1"
    assert d.shares_to_sell == 30
    assert d.remaining_shares == 60
    assert d.new_active_stop_price == 100.0
    assert d.stop_at_breakeven is True
    assert d.leg1_taken is True


def test_leg1_time_stop_after_five_sessions_in_profit() -> None:
    d = RocketLensEngine().evaluate_two_leg_exit(
        _position(bars_held=4),
        bar_open=101.0,
        bar_high=103.0,  # below +2R
        bar_low=100.5,
        bar_close=102.0,  # profitable
        runner_sma=99.0,
    )
    assert d.action == "PARTIAL_EXIT_LEG1"
    assert (d.shares_to_sell, d.remaining_shares) == (30, 60)
    assert d.new_active_stop_price == 100.0


def test_leg1_time_stop_skipped_when_not_profitable() -> None:
    d = RocketLensEngine().evaluate_two_leg_exit(
        _position(bars_held=4),
        bar_open=99.0,
        bar_high=100.5,
        bar_low=97.0,
        bar_close=98.0,  # unrealized loss
        runner_sma=99.0,
    )
    assert d.action == "HOLD"
    assert d.shares_to_sell == 0


def test_initial_hard_stop_exit_before_leg1() -> None:
    d = RocketLensEngine().evaluate_two_leg_exit(
        _position(),
        bar_open=96.0,
        bar_high=96.5,
        bar_low=94.0,
        bar_close=94.5,
        runner_sma=99.0,
    )
    assert d.action == "FULL_EXIT_STOP"
    assert d.shares_to_sell == 90
    assert d.remaining_shares == 0


def test_leg2_runner_exits_on_close_below_sma10() -> None:
    pos = _position(remaining_shares=60, active_stop_price=100.0, bars_held=4, leg1_taken=True)
    d = RocketLensEngine().evaluate_two_leg_exit(
        pos,
        bar_open=112.0,
        bar_high=113.0,
        bar_low=107.0,
        bar_close=108.0,
        runner_sma=109.5,
    )
    assert d.action == "FULL_EXIT_RUNNER_SMA"
    assert (d.shares_to_sell, d.remaining_shares) == (60, 0)


def test_leg2_runner_has_no_upper_target() -> None:
    pos = _position(remaining_shares=60, active_stop_price=100.0, bars_held=4, leg1_taken=True)
    d = RocketLensEngine().evaluate_two_leg_exit(
        pos,
        bar_open=300.0,
        bar_high=320.0,  # huge run, far beyond any fixed target
        bar_low=295.0,
        bar_close=315.0,  # above SMA(10)
        runner_sma=250.0,
    )
    assert d.action == "HOLD"
    assert d.remaining_shares == 60
    assert d.leg1_taken is True


# ---------------------------------------------------------------------------
# 4. Isolated STAGING Replay Wiring Smoke Tests (PRD E.3 Section 8)
# ---------------------------------------------------------------------------


def test_anti_outlier_removes_top_two_winning_trades() -> None:
    from src.replay_runner import compute_anti_outlier_metrics

    trades = [
        {"realized_pnl_dollars": 12_000.0},
        {"realized_pnl_dollars": 8_000.0},
        {"realized_pnl_dollars": 3_500.0},
        {"realized_pnl_dollars": -1_500.0},
    ]
    res = compute_anti_outlier_metrics(
        trades,
        initial_equity=100_000.0,
        final_equity=122_000.0,
        top_n=2,
    )
    assert res["winners_removed_count"] == 2
    assert res["top_winners_pnl_dollars"] == 20_000.0
    assert res["net_pnl_ex_top_winners_dollars"] == 2_000.0
    assert res["total_return_ex_top_winners_pct"] == 2.0
    assert res["profitable_ex_top_winners"] is True


def test_rocket_staging_replay_wiring_and_cli_flags(tmp_path) -> None:
    from src.cash_yield import RiskFreeRateProvider
    from src.config import get_settings
    from src.replay_runner import (
        ROCKET_COMPARISON_ARMS,
        HistoricalReplayRunner,
        parse_replay_cli_args,
    )

    # Backward-compatible default CLI args vs opt-in --rocket-staging-arms
    default_args = parse_replay_cli_args(
        ["--start-date", "2025-12-01", "--end-date", "2025-12-10", "--experiment-mode"]
    )
    assert default_args.rocket_staging_arms is None

    staging_args = parse_replay_cli_args(
        [
            "--start-date",
            "2025-12-01",
            "--end-date",
            "2025-12-10",
            "--rocket-staging-arms",
        ]
    )
    assert staging_args.rocket_staging_arms == ",".join(ROCKET_COMPARISON_ARMS)
    assert staging_args.execution_fill_mode == "next_day_open"
    assert staging_args.no_execution_slippage is False

    # Isolated staging comparison smoke run on synthetic data (no network/disk repo)
    ohlcv = {
        "QQQ": _make_df(100.0, 130.0),
        "SPY": _make_df(100.0, 125.0),
        "QQQM": _make_df(100.0, 132.0),
        "SMH": _make_df(100.0, 145.0),
        "LDR": _make_df(100.0, 220.0, breakout=True),
    }
    rate_provider = RiskFreeRateProvider(
        series=pd.Series(dtype=float),
        default_annual_yield_decimal=0.045,
        source="TEST_CONSTANT",
    )
    runner = HistoricalReplayRunner(
        settings=get_settings(),
        orchestrator=object(),  # type: ignore[arg-type]
    )
    runner.data_dir = tmp_path

    with pytest.raises(ValueError, match="next_day_open"):
        runner.run_rocket_staging_comparison(
            start_date=DATES[-10].date(),
            end_date=DATES[-1].date(),
            arms=("rocket",),
            experiment_output_dir=tmp_path / "bad_fill",
            execution_fill_mode="same_day_close",
            ohlcv_by_ticker=ohlcv,
            rate_provider=rate_provider,
        )

    summary = runner.run_rocket_staging_comparison(
        start_date=DATES[-10].date(),
        end_date=DATES[-1].date(),
        epoch_id="EPOCH_ROCKET_SMOKE",
        arms=("rocket", "qqqm_smh_sma200"),
        experiment_output_dir=tmp_path / "staging_out",
        ohlcv_by_ticker=ohlcv,
        rate_provider=rate_provider,
    )
    assert summary["execution_fill_mode"] == "next_day_open"
    assert summary["apply_execution_slippage"] is True
    assert set(summary["arms"].keys()) == {"rocket", "qqqm_smh_sma200"}
    assert summary["arms"]["rocket"]["etf_sleeve_dedicated_slots"] == 0
    assert summary["arms"]["rocket"]["throttle_mode"] == "PROGRESSIVE_EXPOSURE"
    assert summary["arms"]["rocket"]["cash_yield_dollars"] > 0.0
    assert "anti_outlier" in summary["arms"]["rocket"]
    assert (tmp_path / "staging_out" / "rocket_comparison.json").is_file()
    assert (tmp_path / "staging_out" / "rocket_comparison.md").is_file()

    ndx_tickers = set(runner._resolve_rocket_nasdaq_tickers())
    assert {"NVDA", "AAPL", "MSFT", "AVGO"}.issubset(ndx_tickers)
    assert len(ndx_tickers) >= 90


def test_idle_cash_park_default_none_and_activates_in_pilot() -> None:
    from src.cash_yield import RiskFreeRateProvider
    from src.replay_runner import simulate_rocket_arm

    assert RocketPolicyConfig().idle_cash_park_symbol is None

    ohlcv = {
        "QQQ": _make_df(100.0, 140.0),
        "SPY": _make_df(100.0, 130.0),
        "QQQM": _make_df(100.0, 160.0),
    }
    rate_provider = RiskFreeRateProvider(
        series=pd.Series(dtype=float),
        default_annual_yield_decimal=0.045,
        source="TEST_CONSTANT",
    )
    window = [d.date() for d in DATES[-15:]]

    unparked = simulate_rocket_arm(
        ohlcv_by_ticker=ohlcv,
        trading_days=window,
        rate_provider=rate_provider,
        rocket_config=RocketPolicyConfig(idle_cash_park_symbol=None),
    )
    parked = simulate_rocket_arm(
        ohlcv_by_ticker=ohlcv,
        trading_days=window,
        rate_provider=rate_provider,
        rocket_config=RocketPolicyConfig(idle_cash_park_symbol="QQQM"),
    )
    assert unparked["idle_cash_park_symbol"] is None
    assert unparked["final_park_shares"] == 0
    assert parked["idle_cash_park_symbol"] == "QQQM"
    assert parked["final_park_shares"] > 0
    assert parked["park_days_held"] > 0
    assert parked["final_equity"] > unparked["final_equity"]
    assert parked["cash_yield_dollars"] < unparked["cash_yield_dollars"]


def test_idle_cash_park_exits_to_irx_cash_on_bear_regime() -> None:
    from src.cash_yield import RiskFreeRateProvider
    from src.replay_runner import simulate_rocket_arm

    qqq_df = _make_df(100.0, 140.0)
    # Force QQQ sharply below SMA(200) for the final 6 sessions to trigger CASH
    qqq_df.iloc[-6:, qqq_df.columns.get_loc("Close")] = 80.0
    qqq_df.iloc[-6:, qqq_df.columns.get_loc("Open")] = 80.0
    qqq_df.iloc[-6:, qqq_df.columns.get_loc("High")] = 81.0
    qqq_df.iloc[-6:, qqq_df.columns.get_loc("Low")] = 79.0

    ohlcv = {
        "QQQ": qqq_df,
        "SPY": _make_df(100.0, 130.0),
        "QQQM": _make_df(100.0, 150.0),
    }
    rate_provider = RiskFreeRateProvider(
        series=pd.Series(dtype=float),
        default_annual_yield_decimal=0.045,
        source="TEST_CONSTANT",
    )
    window = [d.date() for d in DATES[-15:]]

    res = simulate_rocket_arm(
        ohlcv_by_ticker=ohlcv,
        trading_days=window,
        rate_provider=rate_provider,
        rocket_config=RocketPolicyConfig(idle_cash_park_symbol="QQQM"),
    )
    assert res["park_days_held"] > 0
    assert res["final_progressive_state"] == "CASH"
    assert res["final_park_shares"] == 0
    assert res["cash_yield_dollars"] > 0.0


# ---------------------------------------------------------------------------
# 5. Phase 1 EOD Promotion & GCS Payload Persistence Tests (Rocket V3)
# ---------------------------------------------------------------------------


def test_eod_persistence_includes_rocket_v3_in_portfolio_and_telemetry(tmp_path) -> None:
    import json
    from src.config import get_settings
    from src.main import QuantPipelineOrchestrator
    from src.schemas import MultiTenantStateStoreSchema

    class _FakeMarketRepo:
        def __init__(self, frames: Dict[str, pd.DataFrame]) -> None:
            self._frames = frames

        def load_ohlcv(self, ticker: str, lookback_days: int = 300, as_of_date=None):
            return self._frames.get(str(ticker).upper())

    class _FakeStateRepo:
        def __init__(self) -> None:
            self.saved = None

        def save_state(self, state) -> None:
            self.saved = state

    frames = {
        "QQQ": _make_df(100.0, 140.0),
        "SPY": _make_df(100.0, 130.0),
        "NVDA": _make_df(100.0, 220.0, breakout=True),
    }
    vp_path = tmp_path / "virtual_portfolio.json"
    settings = get_settings().model_copy(
        update={
            "virtual_portfolio_path": vp_path,
            "state_file_path": vp_path,
        }
    )
    orch = QuantPipelineOrchestrator(
        settings=settings,
        market_repo=_FakeMarketRepo(frames),  # type: ignore[arg-type]
        state_repo=_FakeStateRepo(),  # type: ignore[arg-type]
    )
    state = MultiTenantStateStoreSchema(epoch_id="EPOCH_TEST_ROCKET_EOD")

    orch._persist_production_state_and_heartbeat(
        state=state,
        target_date=AS_OF,
    )

    state_vp = json.loads((tmp_path / "state" / "virtual_portfolio.json").read_text(encoding="utf-8"))
    telemetry = json.loads((tmp_path / "state" / "eod_telemetry.json").read_text(encoding="utf-8"))

    for payload in (state_vp, telemetry):
        assert "rocket" in payload
        r = payload["rocket"]
        assert r["params_version"] == "rocket_v3"
        assert r["satellite_weight"] == 0.15
        assert r["exposure_state"] in ("CASH", "PILOT", "FULL")
        assert isinstance(r["equity"], float) and r["equity"] > 0.0
        assert isinstance(r["cash"], float) and r["cash"] >= 0.0
        assert isinstance(r["open_positions"], dict)

    assert state_vp["rocket"]["idle_cash_park_symbol"] is None
    assert state_vp["rocket"]["runner_trailing_sma"] == 20
    assert state_vp["rocket"]["pilot_risk_scalar"] == 0.75
    assert state_vp["rocket"]["full_risk_scalar"] == 1.75
    assert state_vp["rocket"]["min_adr_pct_20d"] == 3.0


def test_eod_rocket_failure_does_not_abort_core_persistence(tmp_path, monkeypatch) -> None:
    import json
    from src.config import get_settings
    from src.main import QuantPipelineOrchestrator
    from src.schemas import MultiTenantStateStoreSchema

    class _FakeStateRepo:
        def __init__(self) -> None:
            self.saved = False

        def save_state(self, state) -> None:
            self.saved = True

    vp_path = tmp_path / "virtual_portfolio.json"
    settings = get_settings().model_copy(
        update={
            "virtual_portfolio_path": vp_path,
            "state_file_path": vp_path,
        }
    )
    fake_repo = _FakeStateRepo()
    orch = QuantPipelineOrchestrator(
        settings=settings,
        state_repo=fake_repo,  # type: ignore[arg-type]
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated rocket crash")

    monkeypatch.setattr(orch, "_resolve_rocket_v3_nasdaq_tickers", _boom)

    state = MultiTenantStateStoreSchema(epoch_id="EPOCH_TEST_FAILSAFE")
    orch._persist_production_state_and_heartbeat(state=state, target_date=AS_OF)

    assert fake_repo.saved is True
    telemetry = json.loads((tmp_path / "state" / "eod_telemetry.json").read_text(encoding="utf-8"))
    assert telemetry["eod_status"] == "HEALTHY"
    assert "rocket" not in telemetry




