from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import UUID

import pandas as pd
import pytest

from src.config import get_settings
from src.replay_runner import (
    HistoricalReplayRunner,
    ReplaySafetyInterlockError,
    execute_with_rate_limit_retry,
    format_replay_progress_line,
    resolve_nyse_trading_days,
)
from src.schemas import (
    DEFAULT_STYLE_POLICIES,
    LENS_PORTFOLIO_IDS,
    STYLE_LENS_ORDER,
    IndexConfigSchema,
    MultiTenantStateStoreSchema,
    VirtualPortfolioLedgerSchema,
)
from src.storage import DEFAULT_ADMIN_USER_ID, JsonPortfolioStateRepository


class _InMemoryGCSReader:
    """Fake GCS reader/writer recording all atomic reads & writes for AC-1 verification."""

    def __init__(self, initial_objects: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self.bucket_name = "test-sirix-bucket"
        self.objects: Dict[str, Dict[str, Any]] = dict(initial_objects or {})
        self.write_order: List[str] = []

    def _fetch_raw_bytes(self, blob_name: str) -> Optional[bytes]:
        payload = self.objects.get(blob_name)
        if payload is None:
            return None
        return json.dumps(payload).encode("utf-8")

    def write_json_atomically(
        self,
        blob_name: str,
        payload: Any,
        local_path: Optional[Path] = None,
    ) -> str:
        self.objects[blob_name] = json.loads(json.dumps(payload))
        self.write_order.append(blob_name)
        return "GCS"


class _FakeNotifier:
    """Records all Telegram dispatches to verify intermediate suppression & final summary."""

    def __init__(self) -> None:
        self.messages: List[str] = []

    def send_html_message(self, html_text: str) -> bool:
        self.messages.append(html_text)
        return True


class _FakeMarketRepo:
    """Provides deterministic point-in-time IWM/MDY benchmark closes."""

    def __init__(self, closes_by_ticker: Dict[str, Dict[date, float]]) -> None:
        self._closes = closes_by_ticker

    def load_ohlcv(
        self,
        ticker: str,
        lookback_days: Optional[int] = None,
        max_bars: Optional[int] = None,
        as_of_date: Optional[date] = None,
    ) -> Optional[pd.DataFrame]:
        series = self._closes.get(ticker.upper())
        if not series:
            return None
        rows = [
            {"date": pd.Timestamp(d), "Close": px}
            for d, px in sorted(series.items())
            if as_of_date is None or d <= as_of_date
        ]
        if not rows:
            return None
        df = pd.DataFrame(rows).set_index("date")
        return df


class _FakeOrchestrator:
    """Deterministic orchestrator stub simulating daily equity progression per lens."""

    def __init__(
        self,
        state_repo: JsonPortfolioStateRepository,
        market_repo: _FakeMarketRepo,
    ) -> None:
        self.state_repo = state_repo
        self.market_repo = market_repo
        self.called_dates: List[date] = []
        self.skip_telegram_flags: List[bool] = []
        self.skip_ingestion_flags: List[bool] = []
        self.prewarm_dates: List[date] = []
        self.cache_invalidated: bool = False

    def run_ingest_stage(
        self,
        as_of_date: Optional[date] = None,
        retry_attempts: int = 2,
        retry_backoff_sec: int = 30,
    ) -> Dict[str, List[str]]:
        if as_of_date is not None:
            self.prewarm_dates.append(as_of_date)
        return {"RUT_2000": ["AAA"], "SP_400": ["BBB"]}

    def run_daily_cycle(
        self,
        as_of_date: Optional[date] = None,
        retry_attempts: int = 3,
        retry_backoff_sec: int = 600,
        skip_telegram: bool = False,
        skip_ingestion: bool = False,
        preloaded_constituents_map: Optional[Dict[str, List[str]]] = None,
    ) -> Dict[str, Any]:
        assert as_of_date is not None
        self.called_dates.append(as_of_date)
        self.skip_telegram_flags.append(skip_telegram)
        self.skip_ingestion_flags.append(skip_ingestion)

        state = self.state_repo.load_state()
        deltas = {"sniper": 500.0, "balanced": 250.0, "trend_rider": 350.0}
        updated_portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}
        for pid, ledger in state.tenant_portfolios.items():
            bump = deltas.get(ledger.lens_id, 0.0)
            new_eq = round(ledger.total_equity + bump, 2)
            updated_portfolios[pid] = ledger.model_copy(
                update={
                    "as_of_date": as_of_date,
                    "cash_balance": new_eq,
                    "total_equity": new_eq,
                }
            )
        updated_state = state.model_copy(
            update={
                "last_updated_utc": datetime.now(timezone.utc),
                "tenant_portfolios": updated_portfolios,
            }
        )
        self.state_repo.save_state(updated_state)
        return {
            "as_of_date": as_of_date,
            "active_data_provider": "alpaca",
            "evaluated_count": 2500,
            "passed_tests_count": 30,
            "final_stage_count": 8,
            "opened_count": 1,
            "closed_count": 0,
        }

    def trigger_cloud_run_cache_invalidation(self, strict: bool = False) -> bool:
        self.cache_invalidated = True
        return True


def _build_test_settings(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return get_settings().model_copy(
        update={
            "base_dir": tmp_path,
            "data_dir": data_dir,
            "state_file_path": data_dir / "virtual_portfolio.json",
            "virtual_portfolio_path": data_dir / "virtual_portfolio.json",
            "environment": "test",
            "dry_run": False,
        }
    )


def _seed_production_portfolio(epoch_id: str = "EPOCH_001", equity: float = 97500.0) -> Dict[str, Any]:
    portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}
    for lid in STYLE_LENS_ORDER:
        policy = DEFAULT_STYLE_POLICIES[lid]
        pid = LENS_PORTFOLIO_IDS[lid]
        portfolios[pid] = VirtualPortfolioLedgerSchema(
            portfolio_id=pid,
            user_id=DEFAULT_ADMIN_USER_ID,
            portfolio_name=f"SIRIX {policy.display_name}",
            lens_id=lid,
            as_of_date=date(2026, 12, 11),
            cash_balance=equity,
            total_equity=equity,
            max_portfolio_heat_pct=policy.max_portfolio_heat_fraction,
            max_concurrent_positions=policy.max_open_positions,
            subscribed_indices=["RUT_2000", "SP_400"],
            open_positions={},
            closed_trades_audit=[],
        )
    store = MultiTenantStateStoreSchema(
        schema_version="1.0.0",
        epoch_id=epoch_id,
        last_updated_utc=datetime(2026, 12, 11, 21, 50, tzinfo=timezone.utc),
        index_registry={
            "RUT_2000": IndexConfigSchema(
                index_id="RUT_2000",
                display_name="Russell 2000",
                benchmark_ticker="IWM",
                tier="SMALL_CAP",
                is_active=True,
            ),
            "SP_400": IndexConfigSchema(
                index_id="SP_400",
                display_name="S&P MidCap 400",
                benchmark_ticker="MDY",
                tier="MID_CAP",
                is_active=True,
            ),
        },
        tenant_portfolios=portfolios,
    )
    return json.loads(store.model_dump_json())


# =============================================================================
# AC-1: CALENDAR RESOLUTION, SAFETY INTERLOCK, BACKUP, SILENT LOOP & RESUME
# =============================================================================


def test_resolve_nyse_trading_days_excludes_weekends_and_thanksgiving() -> None:
    # 2026-11-25 (Wed), 2026-11-26 (Thu Thanksgiving HOLIDAY), 2026-11-27 (Fri),
    # 2026-11-28 (Sat), 2026-11-29 (Sun), 2026-11-30 (Mon)
    days = resolve_nyse_trading_days(date(2026, 11, 25), date(2026, 11, 30))
    assert days == [date(2026, 11, 25), date(2026, 11, 27), date(2026, 11, 30)]
    assert date(2026, 11, 26) not in days
    assert date(2026, 11, 28) not in days
    assert date(2026, 11, 29) not in days


def test_replay_aborts_before_gcs_mutation_when_confirm_overwrite_false(tmp_path: Path) -> None:
    settings = _build_test_settings(tmp_path)
    prod_payload = _seed_production_portfolio("EPOCH_001", equity=97500.0)
    gcs = _InMemoryGCSReader({"state/virtual_portfolio.json": prod_payload})
    state_repo = JsonPortfolioStateRepository(settings=settings)
    orch = _FakeOrchestrator(state_repo=state_repo, market_repo=_FakeMarketRepo({}))
    notifier = _FakeNotifier()

    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orch,  # type: ignore[arg-type]
        gcs_reader=gcs,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )

    with pytest.raises(ReplaySafetyInterlockError, match="confirm_overwrite"):
        runner.run_replay(
            start_date=date(2026, 12, 7),
            end_date=date(2026, 12, 11),
            confirm_overwrite=False,
        )

    assert gcs.write_order == []
    assert gcs.objects["state/virtual_portfolio.json"]["epoch_id"] == "EPOCH_001"
    assert orch.called_dates == []
    assert notifier.messages == []


def test_replay_backs_up_before_genesis_suppresses_intermediate_telegram_and_tracks_equity(
    tmp_path: Path,
) -> None:
    settings = _build_test_settings(tmp_path)
    prod_payload = _seed_production_portfolio("EPOCH_001", equity=97500.0)
    gcs = _InMemoryGCSReader({"state/virtual_portfolio.json": prod_payload})
    state_repo = JsonPortfolioStateRepository(settings=settings)
    market_repo = _FakeMarketRepo(
        {
            "IWM": {
                date(2026, 12, 7): 200.0,
                date(2026, 12, 8): 202.0,
                date(2026, 12, 9): 204.0,
            },
            "MDY": {
                date(2026, 12, 7): 500.0,
                date(2026, 12, 8): 505.0,
                date(2026, 12, 9): 510.0,
            },
        }
    )
    orch = _FakeOrchestrator(state_repo=state_repo, market_repo=market_repo)
    notifier = _FakeNotifier()

    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orch,  # type: ignore[arg-type]
        gcs_reader=gcs,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )

    result = runner.run_replay(
        start_date=date(2026, 12, 7),
        end_date=date(2026, 12, 9),
        epoch_id="EPOCH_REPLAY_3M",
        confirm_overwrite=True,
        resume_mode=False,
        send_final_telegram_summary=True,
        inter_day_sleep_sec=0.0,
        prewarm_cache=True,
    )

    # 1. Pre-replay backup written FIRST before any active state mutation
    assert result["backup_key"] is not None
    assert result["backup_key"].startswith("backups/virtual_portfolio_pre_replay_")
    assert gcs.write_order[0] == result["backup_key"]
    assert gcs.objects[result["backup_key"]]["epoch_id"] == "EPOCH_001"

    # 2. Strictly chronological execution with silent intermediate Telegram
    assert orch.called_dates == [date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)]
    assert orch.skip_telegram_flags == [True, True, True]
    assert orch.skip_ingestion_flags == [True, True, True]
    assert orch.prewarm_dates == [date(2026, 12, 9)]

    # 3. Single consolidated final Telegram summary
    assert len(notifier.messages) == 1
    assert "EPOCH_REPLAY_3M" in notifier.messages[0]
    assert "Sniper" in notifier.messages[0]
    assert "Balanced" in notifier.messages[0]
    assert "TrendRider" in notifier.messages[0]

    # 4. Final portfolio & equity history persisted cleanly to GCS with IWM normalization
    final_vp = gcs.objects["state/virtual_portfolio.json"]
    assert final_vp["epoch_id"] == "EPOCH_REPLAY_3M"
    eq_hist = gcs.objects["state/equity_history.json"]["points"]
    assert eq_hist[-1]["date"] == "2026-12-09"
    assert eq_hist[-1]["sniper_nav"] == 101500.0
    assert eq_hist[-1]["balanced_nav"] == 100750.0
    assert eq_hist[-1]["trend_rider_nav"] == 101050.0
    assert eq_hist[-1]["benchmark_iwm_norm"] == 102.0
    assert orch.cache_invalidated is True


def test_replay_resume_mode_skips_completed_days_and_preserves_state(tmp_path: Path) -> None:
    settings = _build_test_settings(tmp_path)
    # Seed state as if 2026-12-07 and 2026-12-08 were already completed
    partial_payload = _seed_production_portfolio("EPOCH_REPLAY_3M", equity=100500.0)
    for pid_str, ledger in partial_payload["tenant_portfolios"].items():
        ledger["as_of_date"] = "2026-12-08"

    gcs = _InMemoryGCSReader(
        {
            "state/virtual_portfolio.json": partial_payload,
            "state/equity_history.json": {
                "points": [
                    {
                        "date": "2026-12-07",
                        "sniper_nav": 100250.0,
                        "balanced_nav": 100250.0,
                        "trend_rider_nav": 100250.0,
                        "benchmark_iwm_norm": 100.0,
                    },
                    {
                        "date": "2026-12-08",
                        "sniper_nav": 100500.0,
                        "balanced_nav": 100500.0,
                        "trend_rider_nav": 100500.0,
                        "benchmark_iwm_norm": 101.0,
                    },
                ]
            },
        }
    )
    state_repo = JsonPortfolioStateRepository(settings=settings)
    orch = _FakeOrchestrator(state_repo=state_repo, market_repo=_FakeMarketRepo({}))
    notifier = _FakeNotifier()

    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orch,  # type: ignore[arg-type]
        gcs_reader=gcs,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )

    result = runner.run_replay(
        start_date=date(2026, 12, 7),
        end_date=date(2026, 12, 10),
        epoch_id="EPOCH_REPLAY_3M",
        confirm_overwrite=True,
        resume_mode=True,
        send_final_telegram_summary=False,
        inter_day_sleep_sec=0.0,
        prewarm_cache=True,
    )

    # No pre-replay backup overwrite in resume mode; only Dec 9 & Dec 10 executed
    assert result["backup_key"] is None
    assert orch.called_dates == [date(2026, 12, 9), date(2026, 12, 10)]
    assert result["days_executed"] == 2
    assert notifier.messages == []


def test_rate_limit_retry_backs_off_exponentially() -> None:
    attempts = {"count": 0}
    sleeps: List[float] = []

    def _flaky():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("HTTP 429 Too Many Requests from Alpaca")
        return "OK"

    res = execute_with_rate_limit_retry(
        _flaky,
        max_retries=4,
        base_backoff_sec=2.0,
        sleep_fn=sleeps.append,
    )
    assert res == "OK"
    assert sleeps == [2.0, 4.0]


def test_format_replay_progress_line_matches_nfr_format() -> None:
    payload = _seed_production_portfolio("EPOCH_REPLAY_3M", equity=101420.50)
    state = MultiTenantStateStoreSchema.model_validate(payload)
    line = format_replay_progress_line(15, 63, date(2026, 10, 5), state)
    assert line.startswith("[REPLAY 15/63] 2026-10-05 | ")
    assert "Sniper: $101,420.50 (0 pos)" in line
    assert "Balanced: $101,420.50 (0 pos)" in line
    assert "TrendRider: $101,420.50 (0 pos)" in line


def test_final_summary_uses_realized_r_multiple_from_closed_trades() -> None:
    from uuid import uuid4
    from src.replay_runner import build_final_replay_summary_html
    from src.schemas import ClosedTradeAuditSchema, ExitReason

    payload = _seed_production_portfolio("EPOCH_REPLAY_SMOKE_5D", equity=101200.0)
    state = MultiTenantStateStoreSchema.model_validate(payload)
    sniper_pid = LENS_PORTFOLIO_IDS["sniper"]
    trade = ClosedTradeAuditSchema(
        position_id=uuid4(),
        ticker="NVDA",
        index_id="SP_400",
        lens_id="sniper",
        entry_date=date(2026, 12, 7),
        exit_date=date(2026, 12, 11),
        entry_price=100.0,
        exit_price=112.0,
        shares=100,
        bars_held=4,
        exit_reason=ExitReason.UPPER_BARRIER_TP,
        realized_pnl_dollars=1200.0,
        realized_pnl_pct=0.12,
        realized_r_multiple=2.4,
    )
    updated_sniper = state.tenant_portfolios[sniper_pid].model_copy(
        update={"closed_trades_audit": [trade]}
    )
    updated_state = state.model_copy(
        update={"tenant_portfolios": {**state.tenant_portfolios, sniper_pid: updated_sniper}}
    )
    html_msg = build_final_replay_summary_html(
        epoch_id="EPOCH_REPLAY_SMOKE_5D",
        start_date=date(2026, 12, 7),
        end_date=date(2026, 12, 11),
        days_executed=5,
        state=updated_state,
        equity_points=[{"date": "2026-12-11", "sniper_nav": 101200.0}],
    )
    assert "Exp +2.40R" in html_msg
    assert "WR 100.0%" in html_msg


def test_prewarm_skips_network_ingestion_when_parquet_cache_is_already_warm(tmp_path: Path) -> None:
    from src.schemas import EXPERIMENT_ETF_PRUNED_WHITELIST

    settings = _build_test_settings(tmp_path)
    state_repo = JsonPortfolioStateRepository(settings=settings)
    warm_symbols = ("IWM", "MDY", "AAA", "BBB", *EXPERIMENT_ETF_PRUNED_WHITELIST)
    market_repo = _FakeMarketRepo(
        {sym: {date(2026, 12, 11): 50.0} for sym in warm_symbols}
    )
    market_repo.get_latest_cached_date = lambda t: (  # type: ignore[attr-defined]
        date(2026, 12, 11) if t.upper() in warm_symbols else None
    )
    orch = _FakeOrchestrator(state_repo=state_repo, market_repo=market_repo)
    orch.ingestion_pipeline = type(  # type: ignore[attr-defined]
        "_StubPipeline",
        (),
        {"_load_active_universe_cache": staticmethod(lambda: {"RUT_2000": ["AAA"], "SP_400": ["BBB"]})},
    )()

    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orch,  # type: ignore[arg-type]
        gcs_reader=_InMemoryGCSReader(),  # type: ignore[arg-type]
        notifier=_FakeNotifier(),  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )
    universe = runner._prewarm_ohlcv_window(end_date=date(2026, 12, 11))
    assert universe == {
        "RUT_2000": ["AAA"],
        "SP_400": ["BBB"],
        "MACRO_ETF": list(EXPERIMENT_ETF_PRUNED_WHITELIST),
    }
    assert orch.prewarm_dates == []


def test_telegram_notifier_send_html_message_chunks_and_dispatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.notifier import TelegramNotifier

    sent: List[tuple[str, str]] = []
    settings = get_settings().model_copy(update={"telegram_chat_id": "123456"})
    notifier = TelegramNotifier(settings=settings)
    monkeypatch.setattr(
        notifier,
        "_send_html_payload",
        lambda chat_id, text: sent.append((chat_id, text)) or True,
    )
    ok = notifier.send_html_message("<b>SIRIX Replay Summary</b>\nAll 3 lenses complete.")
    assert ok is True
    assert len(sent) == 1
    assert sent[0][0] == "123456"
    assert "SIRIX Replay Summary" in sent[0][1]


def test_experiment_mode_is_non_destructive_and_generates_scorecard(tmp_path: Path) -> None:
    """
    AC-4: Verifies experiment_mode=True runs without confirm_overwrite, performs
    ZERO GCS/Telegram/Cloud Run/Production mutations, and emits Champion vs.
    Challenger scorecard.json + scorecard.md in the isolated experiment directory.
    """
    settings = _build_test_settings(tmp_path)
    champion_payload = _seed_production_portfolio("EPOCH_REPLAY_3M", equity=96000.0)
    champion_equity = {
        "points": [
            {"date": "2026-12-06", "sniper_nav": 100000.0, "balanced_nav": 100000.0, "trend_rider_nav": 100000.0, "benchmark_iwm_norm": 100.0},
            {"date": "2026-12-09", "sniper_nav": 96000.0, "balanced_nav": 96000.0, "trend_rider_nav": 96000.0, "benchmark_iwm_norm": 98.0},
        ]
    }
    gcs = _InMemoryGCSReader(
        {
            "state/virtual_portfolio.json": champion_payload,
            "state/equity_history.json": champion_equity,
        }
    )

    exp_dir = tmp_path / "exp_challenger_01"
    exp_settings = settings.model_copy(
        update={
            "virtual_portfolio_path": exp_dir / "virtual_portfolio.json",
            "state_file_path": exp_dir / "virtual_portfolio.json",
        }
    )
    exp_state_repo = JsonPortfolioStateRepository(settings=exp_settings)
    market_repo = _FakeMarketRepo(
        {
            "IWM": {date(2026, 12, 7): 200.0, date(2026, 12, 8): 201.0, date(2026, 12, 9): 202.0},
            "MDY": {date(2026, 12, 7): 500.0, date(2026, 12, 8): 502.0, date(2026, 12, 9): 505.0},
        }
    )
    orch = _FakeOrchestrator(state_repo=exp_state_repo, market_repo=market_repo)
    notifier = _FakeNotifier()

    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orch,  # type: ignore[arg-type]
        gcs_reader=gcs,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )

    result = runner.run_replay(
        start_date=date(2026, 12, 7),
        end_date=date(2026, 12, 9),
        epoch_id="EXP_REGIME_TEST",
        confirm_overwrite=False,
        experiment_mode=True,
        experiment_output_dir=exp_dir,
        send_final_telegram_summary=True,
        inter_day_sleep_sec=0.0,
        prewarm_cache=True,
    )

    # Zero mutations to GCS, Telegram, Cloud Run, or Production Champion
    assert result["mode"] == "EXPERIMENT_SANDBOX"
    assert result["experiment_mode"] is True
    assert result["backup_key"] is None
    assert result["telegram_summary_sent"] is False
    assert gcs.write_order == []
    assert gcs.objects["state/virtual_portfolio.json"]["epoch_id"] == "EPOCH_REPLAY_3M"
    assert notifier.messages == []
    assert orch.cache_invalidated is False

    # Scorecard files generated cleanly inside isolated experiment directory
    sc_json_path = Path(result["scorecard_json_path"])
    sc_md_path = Path(result["scorecard_md_path"])
    assert sc_json_path.is_file()
    assert sc_md_path.is_file()

    sc_data = json.loads(sc_json_path.read_text(encoding="utf-8"))
    assert sc_data["challenger"]["epoch_id"] == "EXP_REGIME_TEST"
    assert sc_data["champion"]["epoch_id"] == "EPOCH_REPLAY_3M"
    # Challenger Sniper ended at $101,500 (+1.5%) vs Champion $96,000 (-4.0%) -> +5.5% delta
    assert sc_data["deltas"]["sniper"]["return_pct"] == 5.5
    sc_md_text = sc_md_path.read_text(encoding="utf-8")
    assert "SIRIX Experiment Scorecard" in sc_md_text
    assert "Delta vs. Champion" in sc_md_text
    assert result["execution_fill_mode"] == "next_day_open"
    assert result["apply_execution_slippage"] is True


def test_replay_cli_execution_fill_mode_flags() -> None:
    """Phase 3A: Verifies realistic execution defaults and CLI overrides."""
    from src.replay_runner import parse_replay_cli_args

    default_args = parse_replay_cli_args(
        ["--start-date", "2026-01-02", "--end-date", "2026-01-30", "--experiment-mode"]
    )
    assert default_args.execution_fill_mode == "next_day_open"
    assert default_args.no_execution_slippage is False

    legacy_args = parse_replay_cli_args(
        [
            "--start-date",
            "2026-01-02",
            "--end-date",
            "2026-01-30",
            "--execution-fill-mode",
            "same_day_close",
            "--no-execution-slippage",
        ]
    )
    assert legacy_args.execution_fill_mode == "same_day_close"
    assert legacy_args.no_execution_slippage is True


def test_parquet_max_bars_decoupled_from_backtest_lookback() -> None:
    """Verifies Parquet retention can hold multi-year history while rolling backtest stays 500d."""
    from src.config import get_settings

    base = get_settings().model_copy(update={"environment": "test", "parquet_max_bars": None})
    assert base.backtest_lookback_days == 500
    assert base.effective_parquet_max_bars == 500

    multi_yr = base.model_copy(update={"parquet_max_bars": 2100})
    assert multi_yr.backtest_lookback_days == 500
    assert multi_yr.effective_parquet_max_bars == 2100


def test_build_next_day_open_index_reads_each_ticker_once(tmp_path: Path) -> None:
    """Verifies one-shot Next-Day Open fill index performs 1 Parquet read per ticker across all days."""
    from src.config import get_settings

    call_counts: Dict[str, int] = {}

    class _CountingMarketRepo:
        def load_ohlcv(
            self,
            ticker: str,
            lookback_days: int = 500,
            as_of_date: Optional[date] = None,
        ) -> pd.DataFrame:
            call_counts[ticker] = call_counts.get(ticker, 0) + 1
            dates = pd.DatetimeIndex(
                [pd.Timestamp("2026-12-08"), pd.Timestamp("2026-12-09"), pd.Timestamp("2026-12-10")]
            )
            base_open = 100.0 if ticker == "AAA" else 200.0
            return pd.DataFrame(
                {"Open": [base_open, base_open + 1.0, base_open + 2.0]},
                index=dates,
            )

    settings = get_settings().model_copy(
        update={"environment": "test", "virtual_portfolio_path": tmp_path / "vp.json"}
    )
    orch = _FakeOrchestrator(
        state_repo=None,  # type: ignore[arg-type]
        market_repo=_CountingMarketRepo(),  # type: ignore[arg-type]
    )
    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orch,  # type: ignore[arg-type]
        gcs_reader=None,  # type: ignore[arg-type]
        notifier=_FakeNotifier(),  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )

    days = [date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)]
    idx = runner._build_next_day_open_index(trading_days=days, tickers=["AAA", "BBB"])

    # Exactly 1 load_ohlcv call per ticker across 3 trading days (not 3 * 2 = 6)
    assert call_counts == {"AAA": 1, "BBB": 1}
    assert idx[date(2026, 12, 8)] == {"AAA": 100.0, "BBB": 200.0}
    assert idx[date(2026, 12, 9)] == {"AAA": 101.0, "BBB": 201.0}
    assert idx[date(2026, 12, 10)] == {"AAA": 102.0, "BBB": 202.0}


def test_ensure_spy_benchmark_cached_uses_ingestion_pipeline_provider(tmp_path: Path) -> None:
    """Verifies _ensure_spy_benchmark_cached resolves ingestion_pipeline.provider and saves SPY."""
    from src.config import get_settings

    saved: Dict[str, pd.DataFrame] = {}

    class _SpyMarketRepo:
        def get_latest_cached_date(self, ticker: str) -> Optional[date]:
            return None

        def load_ohlcv(self, ticker: str, lookback_days: int = 500, as_of_date: Optional[date] = None) -> Optional[pd.DataFrame]:
            return saved.get(ticker)

        def save_ohlcv(self, ticker: str, df: pd.DataFrame) -> None:
            saved[ticker] = df

    class _PipelineProvider:
        def fetch_daily_ohlcv_batch(
            self, tickers: List[str], start_date: date, end_date: date
        ) -> Dict[str, pd.DataFrame]:
            idx = pd.bdate_range(start=pd.Timestamp(start_date), end=pd.Timestamp(end_date))
            return {
                "SPY": pd.DataFrame(
                    {"Open": 400.0, "High": 405.0, "Low": 395.0, "Close": 402.0, "Volume": 10_000_000},
                    index=idx,
                )
            }

    class _FakeIngestion:
        provider = _PipelineProvider()

    settings = get_settings().model_copy(
        update={"environment": "test", "virtual_portfolio_path": tmp_path / "vp.json"}
    )
    orch = _FakeOrchestrator(
        state_repo=None,  # type: ignore[arg-type]
        market_repo=_SpyMarketRepo(),  # type: ignore[arg-type]
    )
    orch.data_provider = object()  # CompositeMarketDataProvider without fetch_daily_ohlcv_batch
    orch.ingestion_pipeline = _FakeIngestion()  # type: ignore[assignment]

    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orch,  # type: ignore[arg-type]
        gcs_reader=None,  # type: ignore[arg-type]
        notifier=_FakeNotifier(),  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
    )
    runner._ensure_spy_benchmark_cached(
        start_date=date(2022, 1, 3),
        end_date=date(2022, 12, 30),
    )
    assert "SPY" in saved
    assert len(saved["SPY"]) > 200



