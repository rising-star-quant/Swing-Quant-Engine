from __future__ import annotations

from datetime import date
from unittest.mock import patch
from uuid import UUID

import numpy as np
import pandas as pd

from src.config import get_settings
from src.notifier import (
    NotificationHub,
    TelegramHTMLFormatter,
    TenantDailyReportPayload,
)
from src.quant_engine import PrimaryScreeningEngine
from src.schemas import (
    DirectionalSignalSchema,
    IndexConfigSchema,
    IndexTier,
    MetaLabeledSignalSchema,
    VirtualPortfolioLedgerSchema,
)


def _sample_ledger() -> VirtualPortfolioLedgerSchema:
    return VirtualPortfolioLedgerSchema(
        portfolio_id=UUID("00000000-0000-4000-8000-000000000101"),
        user_id=UUID("00000000-0000-4000-8000-000000000001"),
        portfolio_name="Primary Swing Shadow Portfolio",
        as_of_date=date(2026, 11, 25),
        cash_balance=100_000.0,
        total_equity=100_000.0,
        max_portfolio_heat_pct=0.06,
        max_concurrent_positions=10,
        subscribed_indices=["RUT_2000", "SP_400"],
        open_positions={},
        closed_trades_audit=[],
    )


def _sample_approved_signal(ticker: str = "GKOS") -> MetaLabeledSignalSchema:
    primary = DirectionalSignalSchema(
        as_of_date=date(2026, 11, 25),
        ticker=ticker,
        index_id="RUT_2000",
        side=1,
        close_price=145.5,
        atr_14=4.2,
        adv_30d=1_250_000.0,
        vol_adj_momentum=2.1,
        volume_zscore=2.4,
        norm_relative_strength=1.3,
        primary_score=88.5,
    )
    return MetaLabeledSignalSchema(
        primary_signal=primary,
        backtest_lookback_days=500,
        historical_win_rate=0.58,
        historical_ev_r_multiple=0.972,
        meta_conviction_scalar=1.25,
        is_approved=True,
        initial_stop_price=137.1,
        take_profit_price=170.7,
        max_holding_bars=14,
    )


def test_telegram_formatter_renders_all_three_funnel_counts() -> None:
    payload = TenantDailyReportPayload(
        as_of_date=date(2026, 11, 25),
        ledger=_sample_ledger(),
        approved_signals=[_sample_approved_signal("GKOS"), _sample_approved_signal("FROG")],
        dry_run=False,
        evaluated_count=1425,
        passed_tests_count=18,
        final_stage_count=2,
    )

    chunks = TelegramHTMLFormatter.format_tenant_report(payload)
    rendered = "\n".join(chunks)

    assert "PIPELINE SCAN FUNNEL" in rendered
    assert "<b>Tickers Evaluated:</b> <code>1,425</code>" in rendered
    assert "<b>Passed Screening Gates:</b> <code>18</code>" in rendered
    assert "<b>Reached Final Stage (Approved):</b> <code>2</code>" in rendered


def test_telegram_formatter_handles_zero_and_default_funnel_counts() -> None:
    zero_payload = TenantDailyReportPayload(
        as_of_date=date(2026, 11, 25),
        ledger=_sample_ledger(),
        evaluated_count=402,
        passed_tests_count=0,
        final_stage_count=0,
    )
    zero_html = "\n".join(TelegramHTMLFormatter.format_tenant_report(zero_payload))
    assert "<b>Tickers Evaluated:</b> <code>402</code>" in zero_html
    assert "<b>Passed Screening Gates:</b> <code>0</code>" in zero_html
    assert "<b>Reached Final Stage (Approved):</b> <code>0</code>" in zero_html

    # Backward-compatible omission of explicit funnel counts infers final_stage_count from approved_signals
    legacy_payload = TenantDailyReportPayload(
        as_of_date=date(2026, 11, 25),
        ledger=_sample_ledger(),
        approved_signals=[_sample_approved_signal("GKOS")],
    )
    legacy_html = "\n".join(TelegramHTMLFormatter.format_tenant_report(legacy_payload))
    assert "<b>Tickers Evaluated:</b> <code>0</code>" in legacy_html
    assert "<b>Passed Screening Gates:</b> <code>0</code>" in legacy_html
    assert "<b>Reached Final Stage (Approved):</b> <code>1</code>" in legacy_html


def test_notification_hub_dispatches_funnel_counts_in_telegram_html() -> None:
    settings = get_settings().model_copy(
        update={
            "telegram_bot_token": "123456:TEST_TOKEN",
            "telegram_chat_id": "-1001234567890",
        }
    )
    hub = NotificationHub(settings=settings)
    sent_messages: list[str] = []

    payload = TenantDailyReportPayload(
        as_of_date=date(2026, 11, 25),
        ledger=_sample_ledger(),
        approved_signals=[_sample_approved_signal("GKOS")],
        dry_run=True,
        evaluated_count=425,
        passed_tests_count=12,
        final_stage_count=1,
    )

    with patch.object(
        hub,
        "_send_html_payload",
        side_effect=lambda chat_id, text: sent_messages.append(text) or True,
    ):
        ok = hub.dispatch_tenant_report(payload)

    assert ok is True
    assert len(sent_messages) == 1
    assert "<b>Tickers Evaluated:</b> <code>425</code>" in sent_messages[0]
    assert "<b>Passed Screening Gates:</b> <code>12</code>" in sent_messages[0]
    assert "<b>Reached Final Stage (Approved):</b> <code>1</code>" in sent_messages[0]


def test_primary_screening_engine_tracks_evaluated_and_passed_counts_before_top_n() -> None:
    dates = pd.bdate_range(end="2026-11-25", periods=230)
    as_of_date = dates[-1].date()

    # Flat benchmark
    bench_df = pd.DataFrame(
        {
            "Open": np.full(len(dates), 100.0),
            "High": np.full(len(dates), 101.0),
            "Low": np.full(len(dates), 99.0),
            "Close": np.full(len(dates), 100.0),
            "Volume": np.full(len(dates), 2_000_000.0),
        },
        index=dates,
    )

    def _make_breakout_df(final_close: float) -> pd.DataFrame:
        closes = np.linspace(50.0, final_close * 0.96, len(dates))
        closes[-1] = final_close
        vols = np.full(len(dates), 1_000_000.0)
        vols[-1] = 2_500_000.0
        return pd.DataFrame(
            {
                "Open": closes * 0.99,
                "High": closes * 1.01,
                "Low": closes * 0.98,
                "Close": closes,
                "Volume": vols,
            },
            index=dates,
        )

    # Failing ticker: below min_price ($2.00)
    failing_df = _make_breakout_df(2.0)

    ohlcv_map = {
        "PASS1": _make_breakout_df(120.0),
        "PASS2": _make_breakout_df(130.0),
        "PASS3": _make_breakout_df(140.0),
        "FAIL_PENNY": failing_df,
    }
    cfg = IndexConfigSchema(
        index_id="RUT_2000",
        display_name="Russell 2000",
        benchmark_ticker="IWM",
        tier=IndexTier.SMALL_CAP,
        min_price=5.0,
        min_adv_30d=500_000,
        max_relative_spread=0.005,
        volume_surge_multiplier=1.8,
        k_stop_atr=2.0,
        k_profit_atr=6.0,
    )

    engine = PrimaryScreeningEngine()
    # Set top_n=1 so returned shortlist is truncated to 1 while 3 actually passed all gates
    shortlist = engine.screen_index_universe(
        ohlcv_map=ohlcv_map,
        benchmark_df=bench_df,
        index_cfg=cfg,
        as_of_date=as_of_date,
        top_n=1,
    )

    assert len(shortlist) == 1
    assert engine.last_screen_evaluated_tickers == {"PASS1", "PASS2", "PASS3", "FAIL_PENNY"}
    assert engine.last_screen_passed_tickers == {"PASS1", "PASS2", "PASS3"}
