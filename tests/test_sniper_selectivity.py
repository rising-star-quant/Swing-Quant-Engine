from __future__ import annotations

from datetime import date
from uuid import UUID

import numpy as np
import pandas as pd
import pytest

from src.config import SystemSettings
from src.quant_engine import FeatureEngineer, TenantPortfolioReconciler
from src.schemas import (
    DirectionalSignalSchema,
    MetaLabeledSignalSchema,
    VirtualPortfolioLedgerSchema,
    LENS_PORTFOLIO_IDS,
)


def _make_signal(
    *,
    ticker: str = "ACME",
    index_id: str = "RUT_2000",
    primary_score: float = 90.0,
    ev_r: float = 0.45,
    meta_probability: float = 0.74,
    rs_norm: float = 0.40,
    sma_50_rising: bool | None = True,
    sma_200_rising: bool | None = True,
    as_of: date = date(2024, 6, 10),
) -> MetaLabeledSignalSchema:
    primary = DirectionalSignalSchema(
        as_of_date=as_of,
        ticker=ticker,
        index_id=index_id,
        side=1,
        close_price=50.0,
        atr_14=1.5,
        adv_30d=1_000_000.0,
        estimated_relative_spread=0.001,
        vol_adj_momentum=2.0,
        volume_zscore=2.2,
        norm_relative_strength=rs_norm,
        primary_score=primary_score,
        sma_50_rising=sma_50_rising,
        sma_200_rising=sma_200_rising,
    )
    return MetaLabeledSignalSchema(
        primary_signal=primary,
        backtest_lookback_days=500,
        historical_sample_size=20,
        historical_win_rate=0.45,
        avg_win_r_multiple=2.1,
        avg_loss_r_multiple=0.9,
        round_trip_cost_r_multiple=0.05,
        historical_ev_r_multiple=ev_r,
        meta_probability=meta_probability,
        meta_conviction_scalar=1.0,
        is_approved=True,
        veto_reason=None,
        initial_stop_price=47.0,
        take_profit_price=56.0,
        max_holding_bars=14,
    )


def _make_ledger(lens_id: str, as_of: date = date(2024, 6, 10)) -> VirtualPortfolioLedgerSchema:
    return VirtualPortfolioLedgerSchema(
        portfolio_id=LENS_PORTFOLIO_IDS[lens_id],  # type: ignore[index]
        user_id=UUID("00000000-0000-4000-8000-000000000001"),
        lens_id=lens_id,  # type: ignore[arg-type]
        as_of_date=as_of,
        total_equity=100_000.0,
        peak_equity=100_000.0,
        cash_balance=100_000.0,
        subscribed_indices=["RUT_2000", "SP_400"],
    )


def test_sniper_sel_a_conviction_gate_isolated_to_sniper_only() -> None:
    """SNIPER_SEL_A blocks moderate-conviction entries on Sniper while Balanced & TrendRider remain untouched."""
    settings = SystemSettings(
        environment="sandbox",
        sniper_min_primary_score=94.0,
        sniper_min_ev_r_multiple=0.65,
        sniper_min_meta_probability=0.80,
    )
    reconciler = TenantPortfolioReconciler(settings=settings)

    # Passes baseline Sniper (88.0 / 0.35), Balanced (82.0 / 0.20), TrendRider (75.0 / 0.0),
    # but fails SNIPER_SEL_A (94.0 / 0.65 / 0.80)
    mid_sig = _make_signal(primary_score=91.0, ev_r=0.50, meta_probability=0.76)

    sniper_ledger = _make_ledger("sniper")
    balanced_ledger = _make_ledger("balanced")
    trend_ledger = _make_ledger("trend_rider")

    opened_sniper = reconciler.allocate_new_signals(sniper_ledger, [mid_sig], date(2024, 6, 10))
    opened_balanced = reconciler.allocate_new_signals(balanced_ledger, [mid_sig], date(2024, 6, 10))
    opened_trend = reconciler.allocate_new_signals(trend_ledger, [mid_sig], date(2024, 6, 10))

    assert len(opened_sniper) == 0
    assert len(opened_balanced) == 1
    assert len(opened_trend) == 1

    # High-conviction signal passes SNIPER_SEL_A
    elite_sig = _make_signal(ticker="ELITE", primary_score=95.5, ev_r=0.80, meta_probability=0.86)
    opened_sniper_elite = reconciler.allocate_new_signals(
        sniper_ledger, [elite_sig], date(2024, 6, 10)
    )
    assert len(opened_sniper_elite) == 1
    assert opened_sniper_elite[0].max_holding_bars == 10  # unchanged in SEL_A


def test_sniper_sel_b_trend_regime_filter_blocks_choppy_and_bear_setups_only_for_sniper() -> None:
    """SNIPER_SEL_B enforces rising SMAs, RS_norm >= 0.75, benchmark > SMA_200, and CHOP <= 52 for Sniper only."""
    settings = SystemSettings(
        environment="sandbox",
        sniper_enable_trend_regime_filter=True,
        sniper_min_rs_norm=0.75,
        sniper_max_benchmark_chop=52.0,
        sniper_require_benchmark_above_sma200=True,
        sniper_require_rising_sma=True,
    )
    reconciler = TenantPortfolioReconciler(settings=settings)
    good_macro = {
        "RUT_2000": {
            "benchmark_close": 210.0,
            "benchmark_sma": 200.0,
            "benchmark_sma_200": 195.0,
            "benchmark_chop_14": 45.0,
        }
    }
    bear_macro = {
        "RUT_2000": {
            "benchmark_close": 185.0,
            "benchmark_sma": 180.0,
            "benchmark_sma_200": 195.0,  # Bear-market rally below SMA_200
            "benchmark_chop_14": 45.0,
        }
    }
    choppy_macro = {
        "RUT_2000": {
            "benchmark_close": 210.0,
            "benchmark_sma": 200.0,
            "benchmark_sma_200": 195.0,
            "benchmark_chop_14": 58.0,  # Above 52.0 chop ceiling
        }
    }

    # 1. Weak RS blocked for Sniper, allowed for Balanced
    weak_rs_sig = _make_signal(ticker="WEAKRS", primary_score=95.0, ev_r=0.80, rs_norm=0.40)
    assert len(reconciler.allocate_new_signals(_make_ledger("sniper"), [weak_rs_sig], date(2024, 6, 10), macro_metrics_by_index=good_macro)) == 0
    assert len(reconciler.allocate_new_signals(_make_ledger("balanced"), [weak_rs_sig], date(2024, 6, 10), macro_metrics_by_index=good_macro)) == 1

    # 2. Non-rising SMA blocked for Sniper
    flat_sma_sig = _make_signal(ticker="FLATSMA", primary_score=95.0, ev_r=0.80, rs_norm=1.20, sma_50_rising=False)
    assert len(reconciler.allocate_new_signals(_make_ledger("sniper"), [flat_sma_sig], date(2024, 6, 10), macro_metrics_by_index=good_macro)) == 0

    # 3. Bear-market benchmark (< SMA_200) blocked for Sniper, allowed for TrendRider
    strong_sig = _make_signal(ticker="STRONG", primary_score=95.0, ev_r=0.80, rs_norm=1.20)
    assert len(reconciler.allocate_new_signals(_make_ledger("sniper"), [strong_sig], date(2024, 6, 10), macro_metrics_by_index=bear_macro)) == 0
    assert len(reconciler.allocate_new_signals(_make_ledger("trend_rider"), [strong_sig], date(2024, 6, 10), macro_metrics_by_index=bear_macro)) == 1

    # 4. Choppy benchmark (CHOP > 52) blocked for Sniper
    assert len(reconciler.allocate_new_signals(_make_ledger("sniper"), [strong_sig], date(2024, 6, 10), macro_metrics_by_index=choppy_macro)) == 0

    # 5. Clean alignment passes Sniper
    assert len(reconciler.allocate_new_signals(_make_ledger("sniper"), [strong_sig], date(2024, 6, 10), macro_metrics_by_index=good_macro)) == 1


def test_sniper_sel_d_holding_bars_override_isolated_to_sniper() -> None:
    """SNIPER_SEL_D widens Sniper max_holding_bars from 10 to 14 without altering Balanced or TrendRider."""
    settings = SystemSettings(environment="sandbox", sniper_max_holding_bars=14)
    reconciler = TenantPortfolioReconciler(settings=settings)
    sig = _make_signal(primary_score=95.0, ev_r=0.80, meta_probability=0.88, rs_norm=1.5)

    sniper_pos = reconciler.allocate_new_signals(_make_ledger("sniper"), [sig], date(2024, 6, 10))
    balanced_pos = reconciler.allocate_new_signals(_make_ledger("balanced"), [sig], date(2024, 6, 10))
    trend_pos = reconciler.allocate_new_signals(_make_ledger("trend_rider"), [sig], date(2024, 6, 10))

    assert sniper_pos[0].max_holding_bars == 14
    assert balanced_pos[0].max_holding_bars == 14
    assert trend_pos[0].max_holding_bars == 60


def test_empty_string_env_vars_coerce_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Workflow env vars left blank ('') must safely resolve to None (baseline)."""
    monkeypatch.setenv("SNIPER_MIN_PRIMARY_SCORE", "")
    monkeypatch.setenv("SNIPER_MIN_EV_R_MULTIPLE", "")
    monkeypatch.setenv("SNIPER_MIN_META_PROBABILITY", "")
    monkeypatch.setenv("SNIPER_MAX_HOLDING_BARS", "")
    settings = SystemSettings(environment="sandbox")
    assert settings.sniper_min_primary_score is None
    assert settings.sniper_min_ev_r_multiple is None
    assert settings.sniper_min_meta_probability is None
    assert settings.sniper_max_holding_bars is None
    assert settings.sniper_enable_trend_regime_filter is False


def test_evaluate_macro_regime_gate_exposes_causal_benchmark_sma_200() -> None:
    """evaluate_macro_regime_gate includes benchmark_sma_200 strictly using bars <= as_of_date."""
    idx = pd.bdate_range("2023-01-02", periods=250)
    closes = np.linspace(100.0, 200.0, len(idx))
    df = pd.DataFrame(
        {
            "Open": closes - 0.1,
            "High": closes + 0.15,
            "Low": closes - 0.15,
            "Close": closes,
            "Volume": np.full(len(idx), 1_000_000.0),
        },
        index=idx,
    )
    ok, _, metrics = FeatureEngineer.evaluate_macro_regime_gate(
        benchmark_df=df,
        as_of_date=idx[-1].date(),
    )
    assert ok is True
    assert "benchmark_sma_200" in metrics
    assert metrics["benchmark_close"] > metrics["benchmark_sma_200"]
