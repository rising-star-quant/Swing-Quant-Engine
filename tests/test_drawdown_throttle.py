from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import List
from uuid import uuid4

import pytest

from src.config import SystemSettings, get_settings
from src.drawdown_throttle import (
    compute_soft_tiered_scalar,
    evaluate_drawdown_throttle,
    evaluate_recovery_release,
    record_session_throttle_telemetry,
)
from src.quant_engine import TenantPortfolioReconciler
from src.replay_runner import (
    build_experiment_scorecard,
    compute_portfolio_scorecard_metrics,
)
from src.schemas import (
    ClosedTradeAuditSchema,
    DirectionalSignalSchema,
    ExitReason,
    MetaLabeledSignalSchema,
    MultiTenantStateStoreSchema,
    TripleBarrierPositionSchema,
    VirtualPortfolioLedgerSchema,
)


def _make_ledger(
    equity: float = 100_000.0,
    peak: float | None = None,
    as_of: date = date(2024, 6, 3),
    tail: List[float] | None = None,
    closed_trades: List[ClosedTradeAuditSchema] | None = None,
) -> VirtualPortfolioLedgerSchema:
    return VirtualPortfolioLedgerSchema(
        user_id=uuid4(),
        lens_id="balanced",
        as_of_date=as_of,
        cash_balance=equity,
        total_equity=equity,
        peak_equity=peak if peak is not None else equity,
        equity_history_tail=list(tail) if tail is not None else [],
        closed_trades_audit=list(closed_trades) if closed_trades is not None else [],
        subscribed_indices=["RUT_2000", "SP_400"],
    )


def _make_closed_trade(
    exit_date: date,
    pnl_dollars: float,
    r_multiple: float,
    initial_risk: float = 1000.0,
    throttle_scalar: float = 0.5,
) -> ClosedTradeAuditSchema:
    entry_date = exit_date - timedelta(days=3)
    exit_price = 55.0 if pnl_dollars >= 0 else 45.0
    return ClosedTradeAuditSchema(
        position_id=uuid4(),
        ticker="TEST",
        index_id="RUT_2000",
        lens_id="balanced",
        entry_date=entry_date,
        exit_date=exit_date,
        entry_price=50.0,
        exit_price=exit_price,
        shares=100,
        bars_held=3,
        exit_reason=ExitReason.UPPER_BARRIER_TP if pnl_dollars >= 0 else ExitReason.LOWER_BARRIER_SL,
        realized_pnl_dollars=pnl_dollars,
        realized_pnl_pct=(exit_price - 50.0) / 50.0,
        realized_r_multiple=r_multiple,
        initial_risk_dollars=initial_risk,
        throttle_risk_scalar=throttle_scalar,
    )


def _sample_meta_signal(as_of: date = date(2024, 6, 3)) -> MetaLabeledSignalSchema:
    primary = DirectionalSignalSchema(
        as_of_date=as_of,
        ticker="NVAX",
        index_id="RUT_2000",
        close_price=50.0,
        atr_14=2.0,
        adv_30d=2_000_000.0,
        vol_adj_momentum=2.1,
        volume_zscore=2.5,
        norm_relative_strength=1.4,
        primary_score=92.0,
    )
    return MetaLabeledSignalSchema(
        primary_signal=primary,
        historical_ev_r_multiple=0.60,
        historical_win_rate=0.55,
        historical_sample_size=20,
        initial_stop_price=46.0,
        take_profit_price=59.0,
        max_holding_bars=14,
        meta_conviction_scalar=1.0,
        is_approved=True,
    )


# =============================================================================
# 1. CONFIG DEFAULTS & MODES
# =============================================================================


def test_default_settings_preserve_legacy_hwm_and_disable_recovery_release() -> None:
    s = get_settings()
    assert s.enable_drawdown_risk_throttle is True
    assert s.throttle_mode == "LEGACY_HWM"
    assert s.rolling_peak_lookback_bars == 60
    assert s.enable_recovery_release is False
    assert s.recovery_trade_window == 15
    assert s.enable_cash_yield is False

    # Case-insensitive normalization
    cfg = SystemSettings(throttle_mode="rolling_peak")  # type: ignore[arg-type]
    assert cfg.throttle_mode == "ROLLING_PEAK"


@pytest.mark.parametrize(
    ("equity", "peak", "expected_scalar"),
    [
        (100_000.0, 100_000.0, 1.0),
        (94_010.0, 100_000.0, 1.0),  # -5.99% > -6.0%
        (94_000.0, 100_000.0, 0.5),  # -6.00% <= -6.0%
        (80_000.0, 100_000.0, 0.5),  # -20.0% <= -6.0%
    ],
)
def test_legacy_hwm_matches_baseline_binary_cliff_at_6pct(
    equity: float, peak: float, expected_scalar: float
) -> None:
    ledger = _make_ledger(equity=equity, peak=peak)
    ev = evaluate_drawdown_throttle(
        ledger,
        as_of_date=date(2024, 6, 3),
        enable_drawdown_risk_throttle=True,
        throttle_mode="LEGACY_HWM",
    )
    assert ev.effective_scalar == pytest.approx(expected_scalar)
    assert ev.base_scalar == pytest.approx(expected_scalar)


def test_disabled_mode_always_returns_full_risk_even_in_deep_drawdown() -> None:
    ledger = _make_ledger(equity=70_000.0, peak=100_000.0)
    ev = evaluate_drawdown_throttle(
        ledger,
        as_of_date=date(2024, 6, 3),
        enable_drawdown_risk_throttle=True,
        throttle_mode="DISABLED",
    )
    assert ev.effective_scalar == 1.0


# =============================================================================
# 2. ROLLING_PEAK (60-SESSION WINDOW & ZERO LOOK-AHEAD)
# =============================================================================


def test_rolling_peak_resets_reference_once_stale_peak_ages_past_60_sessions() -> None:
    ledger = _make_ledger(equity=120_000.0, peak=120_000.0, as_of=date(2024, 1, 1))
    start = date(2024, 1, 2)

    # Session 1 closes at $120,000 (sets all-time peak & starts tail)
    record_session_throttle_telemetry(
        ledger, session_date=start, prev_as_of_date=date(2024, 1, 1), lookback_bars=60
    )
    ledger.as_of_date = start

    # Sessions 2..60 drop to $95,000 and trade flat at $95,000 (-20.8% below $120k)
    for i in range(1, 60):
        d = start + timedelta(days=i)
        prev_d = ledger.as_of_date
        ledger.cash_balance = 95_000.0
        ledger.total_equity = 95_000.0
        ev = evaluate_drawdown_throttle(
            ledger,
            as_of_date=d,
            throttle_mode="ROLLING_PEAK",
            rolling_peak_lookback_bars=60,
            pre_session_equity=ledger.equity_history_tail[-1],
        )
        # While $120k is still inside the trailing 60 bars (bars 2..60), session 2 uses t-1=$120k (not throttled yet),
        # sessions 3..60 see t-1=$95k vs rolling_peak=$120k -> throttled to 0.5x
        if i >= 2:
            assert ev.reference_peak_equity == 120_000.0
            assert ev.effective_scalar == 0.5
        record_session_throttle_telemetry(
            ledger, session_date=d, prev_as_of_date=prev_d, lookback_bars=60, active_scalar=ev.effective_scalar
        )
        ledger.as_of_date = d

    assert len(ledger.equity_history_tail) == 60
    assert ledger.equity_history_tail[0] == 120_000.0

    # Session 61: $120k is STILL the 60th trailing bar -> still throttled on session 61
    d61 = start + timedelta(days=60)
    ev61 = evaluate_drawdown_throttle(
        ledger,
        as_of_date=d61,
        throttle_mode="ROLLING_PEAK",
        rolling_peak_lookback_bars=60,
        pre_session_equity=95_000.0,
    )
    assert ev61.reference_peak_equity == 120_000.0
    assert ev61.effective_scalar == 0.5
    record_session_throttle_telemetry(
        ledger, session_date=d61, prev_as_of_date=ledger.as_of_date, lookback_bars=60, active_scalar=ev61.effective_scalar
    )
    ledger.as_of_date = d61

    # Session 62: $120k has now aged past 60 trailing sessions!
    # All-time peak_equity is still $120k, but rolling 60d peak is now $95k -> unthrottled (1.0x)!
    d62 = start + timedelta(days=61)
    assert ledger.peak_equity == 120_000.0
    assert ledger.rolling_peak_equity == 95_000.0
    ev62 = evaluate_drawdown_throttle(
        ledger,
        as_of_date=d62,
        throttle_mode="ROLLING_PEAK",
        rolling_peak_lookback_bars=60,
        pre_session_equity=95_000.0,
    )
    assert ev62.reference_peak_equity == 95_000.0
    assert ev62.effective_scalar == 1.0

    # Contrast: LEGACY_HWM would STILL throttle at 0.5x on session 62
    ev_legacy = evaluate_drawdown_throttle(
        ledger, as_of_date=d62, throttle_mode="LEGACY_HWM"
    )
    assert ev_legacy.effective_scalar == 0.5


def test_rolling_peak_zero_lookahead_uses_t_minus_1_settled_state() -> None:
    # Trailing closed equity through t-1 is stable at $100k (no drawdown)
    ledger = _make_ledger(equity=90_000.0, peak=100_000.0, tail=[100_000.0] * 10)
    # Even though ledger.total_equity already reflects session-t mark-to-market drop to $90k,
    # ROLLING_PEAK strictly uses t-1 settled equity ($100k) -> zero look-ahead bias
    ev = evaluate_drawdown_throttle(
        ledger,
        as_of_date=date(2024, 6, 4),
        throttle_mode="ROLLING_PEAK",
        rolling_peak_lookback_bars=60,
    )
    assert ev.reference_equity == 100_000.0
    assert ev.reference_peak_equity == 100_000.0
    assert ev.effective_scalar == 1.0


# =============================================================================
# 3. SOFT_TIERED BOUNDARIES
# =============================================================================


@pytest.mark.parametrize(
    ("dd", "expected"),
    [
        (0.00, 1.0),
        (-0.0499, 1.0),
        (-0.05, 0.75),
        (-0.0999, 0.75),
        (-0.10, 0.50),
        (-0.1499, 0.50),
        (-0.15, 0.35),
        (-0.30, 0.35),
    ],
)
def test_soft_tiered_exact_tier_boundaries(dd: float, expected: float) -> None:
    assert compute_soft_tiered_scalar(dd) == pytest.approx(expected)

    equity = round(100_000.0 * (1.0 + dd), 2)
    ledger = _make_ledger(equity=equity, peak=100_000.0)
    ev = evaluate_drawdown_throttle(
        ledger,
        as_of_date=date(2024, 6, 3),
        throttle_mode="SOFT_TIERED",
    )
    assert ev.effective_scalar == pytest.approx(expected)


# =============================================================================
# 4. ASYMMETRIC RECOVERY RELEASE (STRICT > +1.5R AND PF >= 1.15, ZERO LOOK-AHEAD)
# =============================================================================


def test_recovery_release_requires_window_cum_r_and_profit_factor() -> None:
    as_of = date(2024, 6, 20)
    base_d = date(2024, 5, 1)

    # 1. Fewer than 15 trades -> False even with great performance
    few_trades = [_make_closed_trade(base_d + timedelta(days=i), 500.0, 1.0) for i in range(14)]
    released, cum_r, pf = evaluate_recovery_release(few_trades, as_of_date=as_of, trade_window=15)
    assert released is False and cum_r is None and pf is None

    # 2. Exactly 15 trades with sum(R) == +1.50 (not strictly > +1.5) -> False
    boundary_r = (
        [_make_closed_trade(base_d + timedelta(days=i), 100.0, 0.1) for i in range(15)]
    )
    released, cum_r, pf = evaluate_recovery_release(boundary_r, as_of_date=as_of, trade_window=15)
    assert cum_r == pytest.approx(1.5)
    assert released is False

    # 3. 15 trades with sum(R) > +1.5R (+2.0R) but PF < 1.15 (gross_win=1100, gross_loss=1000 -> PF=1.10) -> False
    low_pf_trades = (
        [_make_closed_trade(base_d + timedelta(days=i), 110.0, 0.7) for i in range(10)]
        + [_make_closed_trade(base_d + timedelta(days=10 + i), -200.0, -1.0) for i in range(5)]
    )
    released, cum_r, pf = evaluate_recovery_release(low_pf_trades, as_of_date=as_of, trade_window=15)
    assert cum_r == pytest.approx(2.0)
    assert pf == pytest.approx(1.1)
    assert released is False

    # 4. 15 trades with PF >= 1.15 (gross_win=1500, gross_loss=1000 -> PF=1.5) but sum(R) <= +1.5R (+1.0R) -> False
    low_r_trades = (
        [_make_closed_trade(base_d + timedelta(days=i), 150.0, 0.6) for i in range(10)]
        + [_make_closed_trade(base_d + timedelta(days=10 + i), -200.0, -1.0) for i in range(5)]
    )
    released, cum_r, pf = evaluate_recovery_release(low_r_trades, as_of_date=as_of, trade_window=15)
    assert cum_r == pytest.approx(1.0)
    assert pf == pytest.approx(1.5)
    assert released is False

    # 5. 15 trades with sum(R) == +2.5R (> +1.5R) AND PF == 1.25 (>= 1.15) -> True!
    qualifying = (
        [_make_closed_trade(base_d + timedelta(days=i), 500.0, 0.75) for i in range(10)]
        + [_make_closed_trade(base_d + timedelta(days=10 + i), -800.0, -1.0) for i in range(5)]
    )
    released, cum_r, pf = evaluate_recovery_release(qualifying, as_of_date=as_of, trade_window=15)
    assert cum_r == pytest.approx(2.5)
    assert pf == pytest.approx(1.25)
    assert released is True

    # Verify full throttle evaluation promotes throttled SOFT_TIERED (-12% DD -> 0.5x) back to 1.0x
    ledger = _make_ledger(equity=88_000.0, peak=100_000.0, closed_trades=qualifying)
    ev_off = evaluate_drawdown_throttle(
        ledger, as_of_date=as_of, throttle_mode="SOFT_TIERED", enable_recovery_release=False
    )
    ev_on = evaluate_drawdown_throttle(
        ledger, as_of_date=as_of, throttle_mode="SOFT_TIERED", enable_recovery_release=True
    )
    assert ev_off.base_scalar == 0.5 and ev_off.effective_scalar == 0.5 and ev_off.recovery_released is False
    assert ev_on.base_scalar == 0.5 and ev_on.effective_scalar == 1.0 and ev_on.recovery_released is True


def test_recovery_release_zero_lookahead_excludes_same_day_exits() -> None:
    as_of = date(2024, 6, 20)
    base_d = date(2024, 5, 1)
    # 14 trades settled strictly before as_of, plus 15th trade closing ON as_of
    trades = [_make_closed_trade(base_d + timedelta(days=i), 500.0, 0.5) for i in range(14)]
    trades.append(_make_closed_trade(as_of, 2000.0, 2.0))

    # On as_of: only 14 settled trades (< 15) -> MUST NOT release
    rel_same_day, _, _ = evaluate_recovery_release(trades, as_of_date=as_of, trade_window=15)
    assert rel_same_day is False

    # Next trading session (as_of + 1 day): all 15 trades settled -> releases!
    rel_next_day, cum_r, _ = evaluate_recovery_release(
        trades, as_of_date=as_of + timedelta(days=1), trade_window=15
    )
    assert rel_next_day is True
    assert cum_r == pytest.approx(9.0)


# =============================================================================
# 5. TELEMETRY IDEMPOTENCY, RECONCILER SIZING & BACKWARD COMPATIBILITY
# =============================================================================


def test_record_session_throttle_telemetry_is_idempotent_per_session() -> None:
    ledger = _make_ledger(equity=92_000.0, peak=100_000.0, as_of=date(2024, 6, 3))
    d = date(2024, 6, 4)
    record_session_throttle_telemetry(
        ledger, session_date=d, prev_as_of_date=date(2024, 6, 3), lookback_bars=60, active_scalar=0.75
    )
    assert ledger.days_spent_throttled == 1
    assert ledger.equity_history_tail == [92_000.0]
    assert ledger.active_throttle_scalar == 0.75

    # Re-running the same session does NOT double-count days_spent_throttled or duplicate tail entry
    ledger.cash_balance = 92_500.0
    ledger.recalculate_equity()
    record_session_throttle_telemetry(
        ledger, session_date=d, prev_as_of_date=d, lookback_bars=60, active_scalar=0.75
    )
    assert ledger.days_spent_throttled == 1
    assert ledger.equity_history_tail == [92_500.0]


def test_reconciler_sizing_applies_soft_tiered_and_recovery_release() -> None:
    as_of = date(2024, 6, 20)
    sig = _sample_meta_signal(as_of)
    base_d = date(2024, 5, 1)
    qualifying = [_make_closed_trade(base_d + timedelta(days=i), 500.0, 0.5) for i in range(15)]

    # -8% DD ($92k / $100k): SOFT_TIERED -> 0.75x => $920 * 0.75 / $4 = 172 shares
    ledger_soft = _make_ledger(equity=92_000.0, peak=100_000.0, as_of=as_of)
    rec_soft = TenantPortfolioReconciler(
        settings=get_settings().model_copy(
            update={"throttle_mode": "SOFT_TIERED", "enable_recovery_release": False}
        )
    )
    pos_soft = rec_soft.allocate_new_signals(ledger_soft, [sig], as_of_date=as_of)
    assert len(pos_soft) == 1
    assert pos_soft[0].shares == 172
    assert pos_soft[0].throttle_risk_scalar == pytest.approx(0.75)
    assert ledger_soft.active_throttle_scalar == pytest.approx(0.75)

    # Same -8% DD with recovery release active & qualifying 15 trades -> promoted to 1.0x => $920 / $4 = 230 shares
    ledger_rel = _make_ledger(equity=92_000.0, peak=100_000.0, as_of=as_of, closed_trades=qualifying)
    rec_rel = TenantPortfolioReconciler(
        settings=get_settings().model_copy(
            update={"throttle_mode": "SOFT_TIERED", "enable_recovery_release": True}
        )
    )
    pos_rel = rec_rel.allocate_new_signals(ledger_rel, [sig], as_of_date=as_of)
    assert len(pos_rel) == 1
    assert pos_rel[0].shares == 230
    assert pos_rel[0].throttle_risk_scalar == pytest.approx(1.0)
    assert ledger_rel.active_throttle_scalar == pytest.approx(1.0)


def test_legacy_virtual_portfolio_json_deserializes_cleanly() -> None:
    ledger = _make_ledger(equity=95_000.0, peak=100_000.0)
    trade = _make_closed_trade(date(2024, 6, 1), 400.0, 0.8)
    pos = TripleBarrierPositionSchema(
        ticker="AAPL",
        index_id="SP_400",
        lens_id="balanced",
        entry_date=date(2024, 6, 2),
        entry_price=100.0,
        shares=10,
        entry_atr=2.0,
        initial_stop_price=96.0,
        trailing_stop_price=96.0,
        highest_close_since_entry=100.0,
        take_profit_price=109.0,
        current_price=100.0,
        initial_risk_dollars=40.0,
    )
    ledger.open_positions["AAPL"] = pos
    ledger.cash_balance = 94_000.0
    ledger.closed_trades_audit.append(trade)

    raw = json.loads(ledger.model_dump_json())
    for k in ("active_throttle_scalar", "rolling_peak_equity", "equity_history_tail", "days_spent_throttled"):
        raw.pop(k, None)
    raw["open_positions"]["AAPL"].pop("throttle_risk_scalar", None)
    raw["closed_trades_audit"][0].pop("initial_risk_dollars", None)
    raw["closed_trades_audit"][0].pop("throttle_risk_scalar", None)

    restored = VirtualPortfolioLedgerSchema.model_validate(raw)
    assert restored.active_throttle_scalar == 1.0
    assert restored.rolling_peak_equity is None
    assert restored.equity_history_tail == []
    assert restored.days_spent_throttled == 0
    assert restored.open_positions["AAPL"].throttle_risk_scalar == 1.0
    assert restored.closed_trades_audit[0].initial_risk_dollars is None
    assert restored.closed_trades_audit[0].throttle_risk_scalar is None

    # Also verify live production snapshot on disk loads without validation errors
    prod_path = Path("data/virtual_portfolio.json")
    if prod_path.is_file():
        MultiTenantStateStoreSchema.model_validate(json.loads(prod_path.read_text(encoding="utf-8")))


# =============================================================================
# 6. SCORECARD DIAGNOSTICS
# =============================================================================


def test_scorecard_reports_throttle_diagnostics_and_deltas() -> None:
    ch_payload = {
        "epoch_id": "THROTTLE_LAB_A",
        "tenant_portfolios": {
            "p1": {
                "lens_id": "balanced",
                "total_equity": 135_000.0,
                "cash_balance": 70_000.0,
                "days_spent_throttled": 1,
                "active_throttle_scalar": 1.0,
                "closed_trades_audit": [
                    {
                        "realized_pnl_dollars": 1200.0,
                        "realized_r_multiple": 1.2,
                        "initial_risk_dollars": 1000.0,
                        "throttle_risk_scalar": 1.0,
                    },
                    {
                        "realized_pnl_dollars": -375.0,
                        "realized_r_multiple": -0.5,
                        "initial_risk_dollars": 750.0,
                        "throttle_risk_scalar": 0.75,
                    },
                ],
                "open_positions": {},
            }
        },
    }
    cp_payload = {
        "epoch_id": "EPOCH_CHAINED_2021_2026",
        "tenant_portfolios": {
            "p1": {
                "lens_id": "balanced",
                "total_equity": 120_000.0,
                "cash_balance": 60_000.0,
                "closed_trades_audit": [
                    # Legacy trade without initial_risk_dollars or throttle_risk_scalar
                    {"realized_pnl_dollars": 500.0, "realized_r_multiple": 1.0},
                ],
                "open_positions": {},
            }
        },
    }
    ch_pts = [
        {"date": "2024-01-01", "balanced_nav": 100_000.0, "benchmark_iwm_norm": 100.0},
        {"date": "2024-01-02", "balanced_nav": 110_000.0, "balanced_throttle_scalar": 0.75, "benchmark_iwm_norm": 101.0},
        {"date": "2024-01-03", "balanced_nav": 135_000.0, "balanced_throttle_scalar": 1.0, "benchmark_iwm_norm": 102.0},
    ]
    cp_pts = [
        {"date": "2024-01-01", "balanced_nav": 100_000.0, "benchmark_iwm_norm": 100.0},
        {"date": "2024-01-02", "balanced_nav": 105_000.0, "benchmark_iwm_norm": 101.0},
        {"date": "2024-01-03", "balanced_nav": 120_000.0, "benchmark_iwm_norm": 102.0},
    ]

    metrics = compute_portfolio_scorecard_metrics(ch_payload, ch_pts)
    m = metrics["lenses"]["balanced"]
    assert m["days_spent_throttled"] == 1
    assert m["pct_sessions_throttled"] == pytest.approx(50.0)
    assert m["avg_risk_scalar"] == pytest.approx(0.875)
    assert m["avg_initial_risk_dollars"] == pytest.approx(875.0)

    sc_json, sc_md = build_experiment_scorecard(
        challenger_payload=ch_payload,
        challenger_equity_points=ch_pts,
        champion_payload=cp_payload,
        champion_equity_points=cp_pts,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 3),
    )
    # Champion inferred initial_risk_dollars from PnL / R = 500 / 1.0 = $500
    assert sc_json["champion"]["lenses"]["balanced"]["avg_initial_risk_dollars"] == pytest.approx(500.0)
    assert sc_json["deltas"]["balanced"]["avg_initial_risk_dollars"] == pytest.approx(375.0)
    assert "Dynamic Drawdown Throttle Diagnostics" in sc_md
    assert "% Sessions Throttled" in sc_md
    assert "0.88x" in sc_md
    assert "$875.00" in sc_md
