from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest

from src.api import _compute_next_scheduled_run_utc
from src.api_exporter import SirixCloudExporter, StateStorageAdapter
from src.config import get_settings
from src.market_time import (
    NY_TIMEZONE,
    compute_next_eod_run_utc,
    now_ny,
    nyse_eod_close_iso_z,
    nyse_eod_close_utc,
    resolve_scheduled_eod_date,
    resolve_t0_date,
    resolve_t0_iso,
    utc_iso_z,
)
from src.schemas import VirtualPortfolioLedgerSchema


# =============================================================================
# 1. STANDARD TRADING DAY & EXPLICIT OVERRIDE RESOLUTION
# =============================================================================


def test_resolve_t0_standard_trading_day_est_and_edt() -> None:
    # Standard winter EST trading day (2026-11-19 16:05 EST == 2026-11-19 21:05 UTC)
    est_close_utc = datetime(2026, 11, 19, 21, 5, 0, tzinfo=timezone.utc)
    assert resolve_t0_date(reference_dt=est_close_utc) == date(2026, 11, 19)
    assert resolve_t0_iso(reference_dt=est_close_utc) == "2026-11-19"

    # Standard summer EDT trading day (2026-07-14 16:05 EDT == 2026-07-14 20:05 UTC)
    edt_close_utc = datetime(2026, 7, 14, 20, 5, 0, tzinfo=timezone.utc)
    assert resolve_t0_date(reference_dt=edt_close_utc) == date(2026, 7, 14)
    assert resolve_t0_iso(reference_dt=edt_close_utc) == "2026-07-14"


def test_resolve_t0_preserves_explicit_date_and_parses_iso_strings() -> None:
    assert resolve_t0_date(date(2026, 11, 18)) == date(2026, 11, 18)
    assert resolve_t0_date("2026-11-18") == date(2026, 11, 18)
    # Full UTC timestamp passed as string converts to America/New_York date
    assert resolve_t0_date("2026-11-20T00:30:00Z") == date(2026, 11, 19)
    assert resolve_t0_date("2026-07-15T03:59:59Z") == date(2026, 7, 14)


def test_naive_datetime_is_rejected() -> None:
    naive = datetime(2026, 11, 19, 16, 30, 0)
    with pytest.raises(ValueError, match="Naive datetime"):
        now_ny(naive)
    with pytest.raises(ValueError, match="Naive datetime"):
        resolve_t0_date(reference_dt=naive)
    with pytest.raises(ValueError, match="Naive datetime"):
        resolve_t0_date(target_date=naive)
    with pytest.raises(ValueError, match="Naive datetime"):
        utc_iso_z(naive)
    with pytest.raises(ValueError, match="lacks timezone offset"):
        resolve_t0_date("2026-11-19T16:30:00")


# =============================================================================
# 2. LATE-EVENING UTC ROLLOVER (UTC IS T+1 WHILE NEW YORK IS STILL T_0)
# =============================================================================


@pytest.mark.parametrize(
    ("utc_instant", "expected_ny_t0"),
    [
        # Winter EST (UTC-5): 00:01 UTC -> 19:01 EST previous calendar day
        (datetime(2026, 11, 20, 0, 1, 0, tzinfo=timezone.utc), date(2026, 11, 19)),
        # Winter EST (UTC-5): 04:59:59 UTC -> 23:59:59 EST previous calendar day
        (datetime(2026, 11, 20, 4, 59, 59, tzinfo=timezone.utc), date(2026, 11, 19)),
        # Winter EST (UTC-5): 05:00:00 UTC -> 00:00:00 EST new NY calendar day
        (datetime(2026, 11, 20, 5, 0, 0, tzinfo=timezone.utc), date(2026, 11, 20)),
        # Summer EDT (UTC-4): 00:01 UTC -> 20:01 EDT previous calendar day
        (datetime(2026, 7, 15, 0, 1, 0, tzinfo=timezone.utc), date(2026, 7, 14)),
        # Summer EDT (UTC-4): 03:59:59 UTC -> 23:59:59 EDT previous calendar day
        (datetime(2026, 7, 15, 3, 59, 59, tzinfo=timezone.utc), date(2026, 7, 14)),
        # Summer EDT (UTC-4): 04:00:00 UTC -> 00:00:00 EDT new NY calendar day
        (datetime(2026, 7, 15, 4, 0, 0, tzinfo=timezone.utc), date(2026, 7, 15)),
    ],
)
def test_late_evening_utc_rollover_resolves_to_ny_t0(
    utc_instant: datetime, expected_ny_t0: date
) -> None:
    assert resolve_t0_date(reference_dt=utc_instant) == expected_ny_t0
    assert resolve_t0_date(target_date=utc_instant) == expected_ny_t0


# =============================================================================
# 3. US DAYLIGHT SAVING TIME (EST <-> EDT) BOUNDARY VERIFICATION
# =============================================================================


def test_spring_forward_dst_boundary_2026_03_08() -> None:
    # 2026 US Spring Forward occurs on Sunday 2026-03-08 at 02:00 EST -> 03:00 EDT.
    # Friday 2026-03-06 is EST (UTC-5): 16:00 ET == 21:00:00Z
    assert nyse_eod_close_iso_z(date(2026, 3, 6)) == "2026-03-06T21:00:00Z"
    assert nyse_eod_close_utc(date(2026, 3, 6)) == datetime(2026, 3, 6, 21, 0, tzinfo=timezone.utc)

    # Monday 2026-03-09 is EDT (UTC-4): 16:00 ET == 20:00:00Z
    assert nyse_eod_close_iso_z(date(2026, 3, 9)) == "2026-03-09T20:00:00Z"
    assert nyse_eod_close_utc(date(2026, 3, 9)) == datetime(2026, 3, 9, 20, 0, tzinfo=timezone.utc)

    # Midnight rollover shifts from 05:00Z (EST) to 04:00Z (EDT) after Spring Forward
    assert resolve_t0_date(
        reference_dt=datetime(2026, 3, 8, 4, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 3, 7)
    assert resolve_t0_date(
        reference_dt=datetime(2026, 3, 8, 5, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 3, 8)
    assert resolve_t0_date(
        reference_dt=datetime(2026, 3, 9, 3, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 3, 8)
    assert resolve_t0_date(
        reference_dt=datetime(2026, 3, 9, 4, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 3, 9)


def test_fall_back_dst_boundary_2026_11_01() -> None:
    # 2026 US Fall Back occurs on Sunday 2026-11-01 at 02:00 EDT -> 01:00 EST.
    # Friday 2026-10-30 is EDT (UTC-4): 16:00 ET == 20:00:00Z
    assert nyse_eod_close_iso_z(date(2026, 10, 30)) == "2026-10-30T20:00:00Z"

    # Monday 2026-11-02 is EST (UTC-5): 16:00 ET == 21:00:00Z
    assert nyse_eod_close_iso_z(date(2026, 11, 2)) == "2026-11-02T21:00:00Z"

    # Midnight rollover shifts from 04:00Z (EDT) to 05:00Z (EST) after Fall Back
    assert resolve_t0_date(
        reference_dt=datetime(2026, 11, 1, 3, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 10, 31)
    assert resolve_t0_date(
        reference_dt=datetime(2026, 11, 1, 4, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 11, 1)
    assert resolve_t0_date(
        reference_dt=datetime(2026, 11, 2, 4, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 11, 1)
    assert resolve_t0_date(
        reference_dt=datetime(2026, 11, 2, 5, 30, 0, tzinfo=timezone.utc)
    ) == date(2026, 11, 2)


def test_next_scheduled_eod_run_utc_is_dst_aware_and_weekend_safe() -> None:
    # Before EOD on EDT Thursday (2026-07-16 15:00 EDT == 19:00Z) -> same day 16:45 EDT (20:45Z)
    ref_edt = datetime(2026, 7, 16, 19, 0, 0, tzinfo=timezone.utc)
    assert compute_next_eod_run_utc(ref_edt) == datetime(2026, 7, 16, 20, 45, 0, tzinfo=timezone.utc)
    assert _compute_next_scheduled_run_utc(ref_edt) == datetime(
        2026, 7, 16, 20, 45, 0, tzinfo=timezone.utc
    )

    # After EOD on Friday just before Spring Forward (2026-03-06 18:00 EST == 23:00Z)
    # Next run is Monday 2026-03-09 16:45 EDT == 20:45Z (automatically shifts from EST to EDT!)
    ref_pre_spring = datetime(2026, 3, 6, 23, 0, 0, tzinfo=timezone.utc)
    assert compute_next_eod_run_utc(ref_pre_spring) == datetime(
        2026, 3, 9, 20, 45, 0, tzinfo=timezone.utc
    )

    # After EOD on Friday just before Fall Back (2026-10-30 18:00 EDT == 22:00Z)
    # Next run is Monday 2026-11-02 16:45 EST == 21:45Z (automatically shifts from EDT to EST!)
    ref_pre_fall = datetime(2026, 10, 30, 22, 0, 0, tzinfo=timezone.utc)
    assert compute_next_eod_run_utc(ref_pre_fall) == datetime(
        2026, 11, 2, 21, 45, 0, tzinfo=timezone.utc
    )

    # Late-evening UTC rollover on Monday (2026-11-17 01:00Z == 2026-11-16 20:00 EST)
    # Next run is Tuesday 2026-11-17 16:45 EST == 21:45Z (not Wednesday!)
    ref_late_mon = datetime(2026, 11, 17, 1, 0, 0, tzinfo=timezone.utc)
    next_run = compute_next_eod_run_utc(ref_late_mon)
    assert next_run == datetime(2026, 11, 17, 21, 45, 0, tzinfo=timezone.utc)
    assert next_run.astimezone(NY_TIMEZONE).date() == date(2026, 11, 17)


# =============================================================================
# 4. PIPELINE & EXPORTER INTEGRATION TESTS
# =============================================================================


def test_api_exporter_emits_dst_accurate_eod_close_timestamp(tmp_path: Path) -> None:
    storage = StateStorageAdapter(gcs_bucket_name=None, local_data_dir=tmp_path)
    exporter = SirixCloudExporter(storage_adapter=storage)

    edt_ledger = VirtualPortfolioLedgerSchema(
        portfolio_id=UUID("00000000-0000-4000-8000-000000000101"),
        user_id=UUID("00000000-0000-4000-8000-000000000001"),
        portfolio_name="EDT Test Portfolio",
        as_of_date=date(2026, 7, 14),
        cash_balance=100_000.0,
        total_equity=100_000.0,
        max_portfolio_heat_pct=0.06,
        max_concurrent_positions=10,
        subscribed_indices=["RUT_2000", "SP_400"],
        open_positions={},
        closed_trades_audit=[],
    )
    edt_export = exporter.export_all(ledger=edt_ledger, as_of_date=date(2026, 7, 14))
    assert edt_export["portfolio_state"]["as_of_eod"] == "2026-07-14T20:00:00Z"

    est_export = exporter.export_all(ledger=edt_ledger, as_of_date=date(2026, 11, 19))
    assert est_export["portfolio_state"]["as_of_eod"] == "2026-11-19T21:00:00Z"


def test_epoch_reset_uses_ny_t0_during_late_evening_utc_rollover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import reset_portfolio

    monkeypatch.delenv("SIRIX_GCS_BUCKET", raising=False)
    monkeypatch.delenv("GCS_BUCKET_NAME", raising=False)

    # Simulate 2026-11-20 00:30 UTC == 2026-11-19 19:30 EST
    late_evening_utc = datetime(2026, 11, 20, 0, 30, 0, tzinfo=timezone.utc)

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            if tz is None:
                return late_evening_utc.replace(tzinfo=None)
            return late_evening_utc.astimezone(tz)

    settings = get_settings().model_copy(
        update={
            "base_dir": tmp_path,
            "data_dir": tmp_path / "data",
            "state_file_path": tmp_path / "data" / "virtual_portfolio.json",
            "environment": "test",
            "dry_run": False,
        }
    )

    with patch.object(reset_portfolio, "datetime", _FrozenDateTime):
        summary = reset_portfolio.execute_portfolio_epoch_reset(
            epoch_alias="NY Midnight Verification",
            confirm_reset="RESET",
            target_date=None,
            dry_run=True,
            settings=settings,
        )

    # Audit timestamp stays exact UTC ISO-8601 Z, while trading date is NY T_0 (2026-11-19)
    assert summary["reset_timestamp_utc"] == "2026-11-20T00:30:00Z"
    assert summary["as_of_date"] == "2026-11-19"


# =============================================================================
# 5. PRODUCTION GHA FAILURE REGRESSION TESTS (src/main.py)
# =============================================================================


def _make_frozen_scheduled_resolver(utc_instant: datetime):
    def _resolver(target_date=None, reference_dt=None):
        return resolve_scheduled_eod_date(
            target_date=target_date,
            reference_dt=reference_dt if reference_dt is not None else utc_instant,
        )

    return _resolver


def _patch_clock(sirix_main, utc_instant: datetime):
    """Freezes BOTH clock seams used by main(): scheduled BIZDATE + canonical T_0."""
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(
        patch.object(
            sirix_main,
            "resolve_scheduled_eod_date",
            side_effect=_make_frozen_scheduled_resolver(utc_instant),
        )
    )
    stack.enter_context(
        patch.object(
            sirix_main, "resolve_t0_date", side_effect=_make_frozen_ny_resolver(utc_instant)
        )
    )
    return stack


def _make_frozen_ny_resolver(utc_instant: datetime):
    def _resolver(target_date=None, reference_dt=None):
        return resolve_t0_date(
            target_date=target_date,
            reference_dt=reference_dt if reference_dt is not None else utc_instant,
        )

    return _resolver


def test_gha_scenario_1_delayed_utc_rollover_0456z_resolves_tuesday_nov_24() -> None:
    from src import main as sirix_main

    # 2026-11-25 04:56 UTC == 2026-11-24 23:56 EST (Tuesday, regular NYSE session)
    delayed_utc = datetime(2026, 11, 25, 4, 56, 0, tzinfo=timezone.utc)
    captured_dates: list[date] = []

    with (
        _patch_clock(sirix_main, delayed_utc),
        patch.object(
            sirix_main.QuantPipelineOrchestrator,
            "run_daily_cycle",
            side_effect=lambda as_of_date=None, **kwargs: captured_dates.append(as_of_date) or {},
        ),
    ):
        rc = sirix_main.main(["--mode", "daily", "--dry-run"])

    assert rc == 0
    assert captured_dates == [date(2026, 11, 24)]


@pytest.mark.parametrize("cli_args", [["--mode", "daily"], ["--mode", "daily", "--dry-run"]])
def test_gha_scenario_2_thanksgiving_2026_11_26_exits_zero_without_ingestion(
    cli_args: list[str],
) -> None:
    from src import main as sirix_main

    # Thanksgiving Thursday 2026-11-26 21:45 UTC == 16:45 EST
    thanksgiving_utc = datetime(2026, 11, 26, 21, 45, 0, tzinfo=timezone.utc)
    cycle_called = False

    def _fail_if_called(*args, **kwargs):
        nonlocal cycle_called
        cycle_called = True
        raise AssertionError("run_daily_cycle must not execute on Thanksgiving holiday")

    with (
        _patch_clock(sirix_main, thanksgiving_utc),
        patch.object(sirix_main.QuantPipelineOrchestrator, "run_daily_cycle", side_effect=_fail_if_called),
    ):
        rc = sirix_main.main(cli_args)

    assert rc == 0
    assert cycle_called is False


@pytest.mark.parametrize("cli_args", [["--mode", "daily"], ["--mode", "daily", "--dry-run"]])
def test_gha_scenario_3_saturday_2026_11_28_skips_gracefully_without_override(
    cli_args: list[str],
) -> None:
    from src import main as sirix_main

    # Saturday 2026-11-28 18:00 UTC == 13:00 EST
    saturday_utc = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    cycle_called = False

    def _fail_if_called(*args, **kwargs):
        nonlocal cycle_called
        cycle_called = True
        raise AssertionError("run_daily_cycle must not execute on Saturday without valid override")

    with (
        _patch_clock(sirix_main, saturday_utc),
        patch.object(sirix_main.QuantPipelineOrchestrator, "run_daily_cycle", side_effect=_fail_if_called),
    ):
        rc = sirix_main.main(cli_args)

    assert rc == 0
    assert cycle_called is False


def test_gha_scenario_3_saturday_2026_11_28_honors_explicit_friday_2026_11_27_override() -> None:
    from src import main as sirix_main

    saturday_utc = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    captured_dates: list[date] = []

    with (
        _patch_clock(sirix_main, saturday_utc),
        patch.object(
            sirix_main.QuantPipelineOrchestrator,
            "run_daily_cycle",
            side_effect=lambda as_of_date=None, **kwargs: captured_dates.append(as_of_date) or {},
        ),
    ):
        rc = sirix_main.main(["--mode", "daily", "--dry-run", "--date", "2026-11-27"])

    assert rc == 0
    assert captured_dates == [date(2026, 11, 27)]



# =============================================================================
# 6. EOD BIZDATE RESOLUTION TRUTH TABLE, IDEMPOTENCY & FLOW ISOLATION
# =============================================================================


@pytest.mark.parametrize(
    ("utc_instant", "expected"),
    [
        # Delayed cron: Thu 2026-12-10 09:58Z == 04:58 EST -> Wed session (2026-12-09)
        (datetime(2026, 12, 10, 9, 58, tzinfo=timezone.utc), date(2026, 12, 9)),
        # Delayed cron: Fri 2026-12-11 11:11Z == 06:11 EST -> Thu session (2026-12-10)
        (datetime(2026, 12, 11, 11, 11, tzinfo=timezone.utc), date(2026, 12, 10)),
        # On-time cron: Thu 21:47Z == 16:47 EST -> same day
        (datetime(2026, 12, 10, 21, 47, tzinfo=timezone.utc), date(2026, 12, 10)),
        # 04:56Z next UTC day == 23:56 EST -> NY calendar day
        (datetime(2026, 11, 25, 4, 56, tzinfo=timezone.utc), date(2026, 11, 24)),
        # Saturday 13:00 EST -> Saturday (NYSE gate then skips; never replays Friday)
        (datetime(2026, 11, 28, 18, 0, tzinfo=timezone.utc), date(2026, 11, 28)),
        # Saturday 04:58 EST (Friday cron delayed overnight) -> Friday
        (datetime(2026, 11, 28, 9, 58, tzinfo=timezone.utc), date(2026, 11, 27)),
        # Monday 06:00 EST -> Sunday (weekend; gate skips, never silently replays Friday)
        (datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc), date(2026, 11, 29)),
        # Friday after Thanksgiving, morning -> Thursday holiday (gate skips)
        (datetime(2026, 11, 27, 11, 0, tzinfo=timezone.utc), date(2026, 11, 26)),
    ],
)
def test_scheduled_eod_bizdate_truth_table(utc_instant: datetime, expected: date) -> None:
    assert resolve_scheduled_eod_date(reference_dt=utc_instant) == expected


def test_scheduled_eod_bizdate_honors_explicit_date() -> None:
    ref = datetime(2026, 12, 11, 11, 11, tzinfo=timezone.utc)
    assert resolve_scheduled_eod_date("2026-11-27", reference_dt=ref) == date(2026, 11, 27)


def test_canonical_t0_is_not_rolled_back() -> None:
    ref = datetime(2026, 12, 11, 11, 11, tzinfo=timezone.utc)  # 06:11 EST Friday
    assert resolve_t0_date(reference_dt=ref) == date(2026, 12, 11)


def _live_settings():
    return get_settings().model_copy(update={"dry_run": False})


def _write_heartbeat(path: Path, **fields) -> None:
    import json

    path.write_text(json.dumps(fields), encoding="utf-8")


def test_idempotency_guard_detects_settled_eod(tmp_path: Path) -> None:
    from src.main import is_eod_already_processed

    hb = tmp_path / "hb.json"
    _write_heartbeat(
        hb,
        eod_status="HEALTHY",
        last_trading_date_processed="2026-12-10",
        run_type="EOD",
    )
    assert is_eod_already_processed(date(2026, 12, 10), [hb]) is True
    assert is_eod_already_processed(date(2026, 12, 11), [hb]) is False

    legacy = tmp_path / "legacy.json"
    _write_heartbeat(
        legacy,
        eod_status="HEALTHY",
        last_trading_date_processed="2026-12-10",
        evaluated_count=2548,
    )
    assert is_eod_already_processed(date(2026, 12, 10), [legacy]) is True


def test_idempotency_guard_ignores_baseline_reset_and_unhealthy(tmp_path: Path) -> None:
    from src.main import is_eod_already_processed

    reset_hb = tmp_path / "reset.json"
    _write_heartbeat(
        reset_hb,
        eod_status="HEALTHY",
        last_trading_date_processed="2026-12-10",
        run_type="BASELINE_RESET",
    )
    assert is_eod_already_processed(date(2026, 12, 10), [reset_hb]) is False

    failed_hb = tmp_path / "failed.json"
    _write_heartbeat(
        failed_hb,
        eod_status="FAILED",
        last_trading_date_processed="2026-12-10",
        run_type="EOD",
    )
    assert is_eod_already_processed(date(2026, 12, 10), [failed_hb]) is False
    assert is_eod_already_processed(date(2026, 12, 10), [tmp_path / "missing.json"]) is False


def test_main_skips_when_business_date_already_processed(monkeypatch: pytest.MonkeyPatch) -> None:
    from src import main as sirix_main

    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.setattr(sirix_main, "get_settings", _live_settings)
    delayed_utc = datetime(2026, 12, 11, 11, 11, 0, tzinfo=timezone.utc)  # -> 2026-12-10
    called = False

    def _fail(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("must not re-run an already settled business date")

    with (
        _patch_clock(sirix_main, delayed_utc),
        patch.object(sirix_main, "is_eod_already_processed", return_value=True),
        patch.object(sirix_main.QuantPipelineOrchestrator, "run_daily_cycle", side_effect=_fail),
    ):
        rc = sirix_main.main(["--mode", "eod"])

    assert rc == 0
    assert called is False


def test_main_runs_delayed_cron_for_prior_session_when_not_processed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src import main as sirix_main

    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.setattr(sirix_main, "get_settings", _live_settings)
    delayed_utc = datetime(2026, 12, 11, 11, 11, 0, tzinfo=timezone.utc)
    captured: list[date] = []

    with (
        _patch_clock(sirix_main, delayed_utc),
        patch.object(sirix_main, "is_eod_already_processed", return_value=False),
        patch.object(
            sirix_main.QuantPipelineOrchestrator,
            "run_daily_cycle",
            side_effect=lambda as_of_date=None, **kwargs: captured.append(as_of_date) or {},
        ),
    ):
        rc = sirix_main.main(["--mode", "eod"])

    assert rc == 0
    assert captured == [date(2026, 12, 10)]


def test_reset_flow_is_not_rolled_back_to_prior_day(monkeypatch: pytest.MonkeyPatch) -> None:
    from src import main as sirix_main

    delayed_utc = datetime(2026, 12, 11, 11, 11, 0, tzinfo=timezone.utc)
    captured: list = []

    with (
        _patch_clock(sirix_main, delayed_utc),
        patch.object(
            sirix_main.QuantPipelineOrchestrator,
            "reset_portfolio_baseline_and_rearm_kill_switch",
            side_effect=lambda as_of_date=None, **kwargs: captured.append(as_of_date) or {},
        ),
    ):
        rc = sirix_main.main(["--mode", "reset", "--confirm-reset", "RESET_PORTFOLIO_100K"])

    assert rc == 0
    assert captured == [None]
