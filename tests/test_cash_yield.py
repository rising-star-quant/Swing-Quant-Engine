from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from uuid import uuid4

import pandas as pd
import pytest

from src.cash_yield import (
    RiskFreeRateProvider,
    accrue_ledger_cash_yield,
    compute_daily_interest,
    compute_daily_rate,
)
from src.replay_runner import (
    build_experiment_scorecard,
    compute_portfolio_scorecard_metrics,
    load_champion_baseline_from_dir,
    parse_replay_cli_args,
)
from src.schemas import VirtualPortfolioLedgerSchema


def _ledger(cash: float = 100_000.0) -> VirtualPortfolioLedgerSchema:
    return VirtualPortfolioLedgerSchema(
        user_id=uuid4(),
        lens_id="sniper",
        as_of_date=date(2024, 1, 2),
        cash_balance=cash,
        total_equity=cash,
    )


# ---------------------------------------------------------------- math


@pytest.mark.parametrize("annual", [0.0, 0.02, 0.05])
def test_daily_rate_compounds_to_annual_yield_over_252_sessions(annual: float) -> None:
    daily = compute_daily_rate(annual)
    assert (1.0 + daily) ** 252 - 1.0 == pytest.approx(annual, abs=1e-12)


def test_zero_yield_and_negative_cash_produce_zero_interest() -> None:
    assert compute_daily_rate(0.0) == 0.0
    assert compute_daily_interest(100_000.0, 0.0) == 0.0
    assert compute_daily_interest(-500.0, 0.05) == 0.0


def test_expense_ratio_is_subtracted_and_floored_at_zero() -> None:
    assert compute_daily_rate(0.05, 0.0009) == pytest.approx(compute_daily_rate(0.0491))
    assert compute_daily_rate(0.0005, 0.0009) == 0.0


@pytest.mark.parametrize("annual", [0.0, 0.02, 0.05])
def test_ledger_accrual_over_252_sessions_matches_compounded_yield(annual: float) -> None:
    ledger = _ledger(100_000.0)
    d = date(2024, 1, 2)
    for i in range(252):
        accrue_ledger_cash_yield(ledger, session_date=d + timedelta(days=i), annual_yield_decimal=annual)
    expected = 100_000.0 * annual
    # cent rounding per session -> tolerance of ~ 252 * $0.005
    assert ledger.cumulative_cash_yield_dollars == pytest.approx(expected, abs=1.3)
    assert ledger.cash_balance == pytest.approx(100_000.0 + ledger.cumulative_cash_yield_dollars, abs=0.01)
    assert ledger.total_equity == pytest.approx(ledger.cash_balance, abs=0.01)


def test_accrual_is_idempotent_per_session() -> None:
    ledger = _ledger(50_000.0)
    d = date(2024, 3, 1)
    first = accrue_ledger_cash_yield(ledger, session_date=d, annual_yield_decimal=0.05)
    second = accrue_ledger_cash_yield(ledger, session_date=d, annual_yield_decimal=0.05)
    assert first > 0.0
    assert second == 0.0
    assert ledger.last_cash_yield_date == d.isoformat()


# ---------------------------------------------------------------- point-in-time


def _series(values: dict) -> pd.Series:
    return pd.Series(list(values.values()), index=pd.to_datetime(list(values.keys())))


def test_point_in_time_yield_strictly_uses_t_minus_1_observation() -> None:
    provider = RiskFreeRateProvider(
        series=_series({"2024-01-02": 0.050, "2024-01-03": 0.051, "2024-01-04": 0.099})
    )
    # session 2024-01-04 must NOT see its own same-day 0.099 print
    assert provider.get_point_in_time_yield(date(2024, 1, 4)) == pytest.approx(0.051)
    assert provider.get_point_in_time_yield(date(2024, 1, 3)) == pytest.approx(0.050)


def test_point_in_time_yield_forward_fills_weekends_and_holidays() -> None:
    provider = RiskFreeRateProvider(series=_series({"2024-07-03": 0.052, "2024-07-08": 0.053}))
    # Monday 2024-07-08 uses Wednesday 07-03 (07-04 holiday, 07-05 missing, weekend)
    assert provider.get_point_in_time_yield(date(2024, 7, 8)) == pytest.approx(0.052)


def test_point_in_time_yield_falls_back_to_default_without_prior_data() -> None:
    provider = RiskFreeRateProvider(series=_series({"2024-01-05": 0.05}), default_annual_yield_decimal=0.03)
    assert provider.get_point_in_time_yield(date(2024, 1, 5)) == pytest.approx(0.03)
    empty = RiskFreeRateProvider(series=pd.Series(dtype=float), default_annual_yield_decimal=0.0)
    assert empty.get_point_in_time_yield(date(2024, 1, 5)) == 0.0


def test_provider_load_uses_fetchers_then_constant_fallback(tmp_path: Path) -> None:
    calls = []

    def bad_fetcher(s: date, e: date):
        calls.append("bad")
        return None

    def good_fetcher(s: date, e: date):
        calls.append("good")
        return _series({"2024-01-02": 0.05, "2024-01-03": 0.05})

    cache = tmp_path / "irx.csv"
    prov = RiskFreeRateProvider.load(
        start_date=date(2024, 1, 3), end_date=date(2024, 1, 4), cache_path=cache,
        fetchers=[bad_fetcher, good_fetcher],
    )
    assert calls == ["bad", "good"] and cache.exists()
    assert prov.get_point_in_time_yield(date(2024, 1, 4)) == pytest.approx(0.05)

    # Cached CSV now covers the window -> no fetchers called
    calls.clear()
    RiskFreeRateProvider.load(
        start_date=date(2024, 1, 3), end_date=date(2024, 1, 4), cache_path=cache, fetchers=[bad_fetcher]
    )
    assert calls == []

    fb = RiskFreeRateProvider.load(
        start_date=date(2024, 1, 3), end_date=date(2024, 1, 4), cache_path=None,
        default_annual_yield_decimal=0.045, fetchers=[bad_fetcher],
    )
    assert fb.source == "CONSTANT_FALLBACK"
    assert fb.get_point_in_time_yield(date(2024, 1, 4)) == pytest.approx(0.045)


def test_committed_irx_reference_cache_covers_chained_window() -> None:
    prov = RiskFreeRateProvider.from_csv(Path("data/reference/irx_daily.csv"))
    assert prov.covers(date(2021, 1, 4)) and prov.covers(date(2026, 12, 21))
    assert 0.0 <= prov.get_point_in_time_yield(date(2021, 1, 4)) < 0.01
    assert 0.04 < prov.get_point_in_time_yield(date(2023, 10, 2)) < 0.06


# ---------------------------------------------------------------- flag & schema


def test_cash_yield_enabled_by_default_in_production_v3() -> None:
    from src.config import get_settings

    assert get_settings().enable_cash_yield is True


def test_cash_yield_rate_cache_path_resolves_from_any_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.config import SystemSettings

    monkeypatch.chdir(tmp_path)
    cfg = SystemSettings()
    assert cfg.cash_yield_rate_cache_path.is_absolute()
    assert cfg.cash_yield_rate_cache_path.is_file()


def test_legacy_ledger_payload_without_new_fields_loads() -> None:
    legacy = json.loads(_ledger(80_000.0).model_dump_json())
    legacy.pop("cumulative_cash_yield_dollars")
    legacy.pop("last_cash_yield_date")
    restored = VirtualPortfolioLedgerSchema.model_validate(legacy)
    assert restored.cumulative_cash_yield_dollars == 0.0
    assert restored.last_cash_yield_date is None


def _fake_orchestrator(enable: bool, annual: float = 0.05):
    from types import SimpleNamespace

    import src.main as main_mod

    calls: list = []
    fake = SimpleNamespace(
        settings=SimpleNamespace(enable_cash_yield=enable, sgov_expense_ratio_annual=0.0009),
        logger=main_mod.logging.getLogger("test"),
        _resolve_cash_yield_annual=lambda d: calls.append(d) or annual,
    )
    apply = lambda state, d: main_mod.QuantPipelineOrchestrator._apply_cash_yield_stacking(fake, state, d)
    return apply, calls


def test_orchestrator_cash_yield_disabled_is_strict_noop() -> None:
    from types import SimpleNamespace

    ledger = _ledger(100_000.0)
    before = ledger.model_dump_json()
    apply, calls = _fake_orchestrator(enable=False)
    assert apply(SimpleNamespace(tenant_portfolios={"p": ledger}), date(2024, 1, 3)) == {}
    assert calls == []
    assert ledger.model_dump_json() == before


def test_orchestrator_cash_yield_enabled_accrues_every_lens_once() -> None:
    from types import SimpleNamespace

    ledger = _ledger(100_000.0)
    apply, calls = _fake_orchestrator(enable=True, annual=0.05)
    state = SimpleNamespace(tenant_portfolios={"p": ledger})
    credited = apply(state, date(2024, 1, 3))
    apply(state, date(2024, 1, 3))  # same session again -> idempotent
    expected = round(100_000.0 * compute_daily_rate(0.05, 0.0009), 2)
    assert credited == {"sniper": pytest.approx(expected)}
    assert ledger.cumulative_cash_yield_dollars == pytest.approx(expected)
    assert calls == [date(2024, 1, 3), date(2024, 1, 3)]


# ---------------------------------------------------------------- scorecard attribution


def _payload(epoch: str, equity: float, cash: float, yield_cum: float) -> dict:
    return {
        "epoch_id": epoch,
        "tenant_portfolios": {
            "p1": {
                "lens_id": "sniper",
                "total_equity": equity,
                "cash_balance": cash,
                "cumulative_cash_yield_dollars": yield_cum,
                "closed_trades_audit": [],
                "open_positions": {},
            }
        },
    }


def _points(final_nav: float, cash: float | None) -> list:
    pts = []
    for i, nav in enumerate([100_000.0, (100_000.0 + final_nav) / 2, final_nav]):
        pt = {"date": f"2024-01-0{i + 2}", "sniper_nav": nav, "benchmark_spy_norm": 100.0}
        if cash is not None:
            pt["sniper_cash"] = cash
        pts.append(pt)
    return pts


def test_scorecard_reports_cash_yield_attribution_and_deltas() -> None:
    ch = _payload("CASH_YIELD", 110_000.0, 55_000.0, 4_000.0)
    cp = _payload("BASELINE", 106_000.0, 53_000.0, 0.0)
    metrics = compute_portfolio_scorecard_metrics(ch, _points(110_000.0, 55_000.0))
    m = metrics["lenses"]["sniper"]
    assert m["total_return_pct"] == pytest.approx(10.0)
    assert m["cash_yield_dollars"] == pytest.approx(4_000.0)
    assert m["cash_yield_contribution_pct"] == pytest.approx(4.0)
    assert m["trading_only_return_pct"] == pytest.approx(6.0)
    assert m["avg_cash_utilization_pct"] is not None and 45.0 < m["avg_cash_utilization_pct"] < 56.0

    sc_json, sc_md = build_experiment_scorecard(
        challenger_payload=ch,
        challenger_equity_points=_points(110_000.0, 55_000.0),
        champion_payload=cp,
        champion_equity_points=_points(106_000.0, None),
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 4),
    )
    d = sc_json["deltas"]["sniper"]
    assert d["return_pct"] == pytest.approx(4.0)
    assert d["cash_yield_dollars"] == pytest.approx(4_000.0)
    assert d["trading_only_return_pct"] == pytest.approx(0.0)
    assert sc_json["champion"]["lenses"]["sniper"]["avg_cash_utilization_pct"] is None
    assert "Return Attribution" in sc_md and "Δ Cash Yield $" in sc_md


def test_scorecard_without_cash_yield_keeps_trading_only_equal_to_total() -> None:
    metrics = compute_portfolio_scorecard_metrics(
        _payload("BASE", 105_000.0, 50_000.0, 0.0), _points(105_000.0, None)
    )
    m = metrics["lenses"]["sniper"]
    assert m["cash_yield_dollars"] == 0.0
    assert m["trading_only_return_pct"] == m["total_return_pct"] == m["return_pct"]


def test_load_champion_baseline_from_dir(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "virtual_portfolio.json").write_text(json.dumps({"tenant_portfolios": {}}))
    (tmp_path / "state" / "equity_history.json").write_text(
        json.dumps([{"date": "2024-01-02", "epoch_id": "EPOCH_X"}])
    )
    payload, points = load_champion_baseline_from_dir(tmp_path)
    assert payload is not None and payload["epoch_id"] == "EPOCH_X"
    assert len(points) == 1


def test_cli_accepts_champion_baseline_dir() -> None:
    args = parse_replay_cli_args(
        ["--start-date", "2021-01-04", "--end-date", "2021-12-31", "--champion-baseline-dir", "/tmp/b"]
    )
    assert args.champion_baseline_dir == "/tmp/b"
