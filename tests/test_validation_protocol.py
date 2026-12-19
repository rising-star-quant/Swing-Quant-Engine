from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import shutil
from typing import Any, Dict, List

import pytest

from scripts.validation_protocol import (
    _parse_arm_spec,
    build_ablation_validation_report,
    build_go_no_go_recommendation,
    compute_calendar_year_breakdown,
    detect_bear_year_drawdown_flags,
    load_experiment_artifacts,
    main as protocol_cli_main,
    select_best_throttle_variant,
    verify_zero_drift,
    ZeroDriftReport,
)
from src.config import SystemSettings, load_index_registry
from src.data_ingestion import CompositeMarketDataProvider
from src.main import QuantPipelineOrchestrator
from src.notifier import TelegramNotifier
from src.replay_runner import HistoricalReplayRunner
from src.sandbox_runner import (
    SyntheticMarketDataProvider,
    _SyntheticSlidingWindowProvider,
)
from src.storage import JsonPortfolioStateRepository, ParquetMarketDataRepository


# =============================================================================
# HELPERS FOR SYNTHETIC EXPERIMENT ARTIFACT FIXTURES
# =============================================================================


def _write_mock_artifact(
    out_dir: Path,
    *,
    epoch_id: str,
    lens_equities: Dict[str, float],
    equity_points: List[Dict[str, Any]],
    cash_yield_by_lens: Dict[str, float] | None = None,
    days_throttled_by_lens: Dict[str, int] | None = None,
    trades_by_lens: Dict[str, List[Dict[str, Any]]] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "state").mkdir(parents=True, exist_ok=True)
    portfolios: Dict[str, Any] = {}
    for idx, (lid, eq) in enumerate(lens_equities.items(), start=1):
        cy = float((cash_yield_by_lens or {}).get(lid, 0.0))
        dt = int((days_throttled_by_lens or {}).get(lid, 0))
        trades = (trades_by_lens or {}).get(lid, [])
        portfolios[f"00000000-0000-4000-8000-00000000020{idx}"] = {
            "lens_id": lid,
            "total_equity": eq,
            "cash_balance": eq,
            "cumulative_cash_yield_dollars": cy,
            "days_spent_throttled": dt,
            "active_throttle_scalar": 1.0,
            "closed_trades_audit": trades,
            "open_positions": {},
        }
    vp = {"epoch_id": epoch_id, "tenant_portfolios": portfolios}
    (out_dir / "virtual_portfolio.json").write_text(json.dumps(vp), encoding="utf-8")
    (out_dir / "state" / "equity_history.json").write_text(
        json.dumps({"points": equity_points}), encoding="utf-8"
    )
    return out_dir


def _build_multi_year_points(
    *,
    epoch_id: str,
    sniper_path: List[float],
    balanced_path: List[float],
    trend_path: List[float],
    iwm_path: List[float],
    spy_path: List[float],
) -> List[Dict[str, Any]]:
    # 7 dates: genesis (2020-12-31) + 2 points per year across 2021 (BULL), 2022 (BEAR), 2023 (RECOVERY)
    dates = [
        "2020-12-31",
        "2021-06-30",
        "2021-12-31",
        "2022-06-30",
        "2022-12-30",
        "2023-06-30",
        "2023-12-29",
    ]
    pts: List[Dict[str, Any]] = []
    for i, d_str in enumerate(dates):
        pts.append(
            {
                "date": d_str,
                "sniper_nav": sniper_path[i],
                "balanced_nav": balanced_path[i],
                "trend_rider_nav": trend_path[i],
                "portfolio_nav": balanced_path[i],
                "sniper_cash": sniper_path[i] * 0.65,
                "balanced_cash": balanced_path[i] * 0.55,
                "trend_rider_cash": trend_path[i] * 0.50,
                "benchmark_iwm_norm": iwm_path[i],
                "benchmark_mdy_norm": (iwm_path[i] + spy_path[i]) / 2.0,
                "benchmark_spy_norm": spy_path[i],
                "epoch_id": epoch_id,
            }
        )
    return pts


# =============================================================================
# 1. PHASE 1.2: REAL REPLAY RUNNER ZERO-DRIFT REGRESSION PARITY
# =============================================================================


def _run_sandbox_replay_arm(
    tmp_root: Path,
    *,
    epoch_id: str,
    enable_cash_yield: bool,
    throttle_mode: str,
    default_cash_yield_annual_pct: float = 0.0,
) -> Path:
    """Executes the REAL HistoricalReplayRunner + QuantPipelineOrchestrator in an isolated tmp dir."""
    arm_root = tmp_root / epoch_id
    parquet_dir = arm_root / "ohlcv_parquet"
    state_file = arm_root / "virtual_portfolio.json"
    cfg_dir = arm_root / "config"
    cache_dir = arm_root / "data" / "cache"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    repo_root = Path(__file__).resolve().parent.parent
    registry_path = cfg_dir / "index_registry.json"
    shutil.copy2(repo_root / "config" / "index_registry.json", registry_path)
    index_registry = load_index_registry(registry_path)

    sim_start = date(2026, 11, 9)
    sim_end = date(2026, 11, 12)
    synthetic = SyntheticMarketDataProvider(
        seed=42, tickers_per_index=16, total_trading_days=520, final_sim_date=sim_end
    )
    (cache_dir / "active_universe.json").write_text(
        json.dumps(synthetic.build_universe_tiers(index_registry)), encoding="utf-8"
    )

    rate_cache_path = arm_root / "irx_test.csv"
    rate_decimal = default_cash_yield_annual_pct / 100.0
    rate_cache_path.write_text(
        "date,annual_yield_decimal\n"
        f"2026-11-06,{rate_decimal:.6f}\n"
        f"2026-11-09,{rate_decimal:.6f}\n"
        f"2026-11-10,{rate_decimal:.6f}\n"
        f"2026-11-11,{rate_decimal:.6f}\n"
        f"2026-11-12,{rate_decimal:.6f}\n",
        encoding="utf-8",
    )

    settings = SystemSettings(
        environment="sandbox",
        dry_run=False,
        base_dir=arm_root,
        index_registry_path=registry_path,
        parquet_data_dir=parquet_dir,
        virtual_portfolio_path=state_file,
        enable_cash_yield=enable_cash_yield,
        default_cash_yield_annual_pct=default_cash_yield_annual_pct,
        cash_yield_rate_cache_path=rate_cache_path,
        throttle_mode=throttle_mode,  # type: ignore[arg-type]
        enable_earnings_blackout_guard=False,
    )
    market_repo = ParquetMarketDataRepository(settings=settings)
    state_repo = JsonPortfolioStateRepository(
        settings=settings, state_path=state_file, index_registry_path=registry_path
    )
    base_provider = _SyntheticSlidingWindowProvider(synthetic, index_registry)
    composite = CompositeMarketDataProvider(primary=base_provider, fallback=base_provider)
    orchestrator = QuantPipelineOrchestrator(
        settings=settings,
        provider=synthetic,
        market_repo=market_repo,
        state_repo=state_repo,
        notifier=TelegramNotifier(settings=settings),
        data_provider=composite,
    )
    runner = HistoricalReplayRunner(
        settings=settings,
        orchestrator=orchestrator,
        notifier=TelegramNotifier(settings=settings),
        sleep_fn=lambda _: None,
    )
    exp_dir = arm_root / "exp_out"
    runner.run_replay(
        start_date=sim_start,
        end_date=sim_end,
        epoch_id=epoch_id,
        experiment_mode=True,
        experiment_output_dir=exp_dir,
        inter_day_sleep_sec=0.0,
        prewarm_cache=True,
        send_final_telegram_summary=False,
        execution_fill_mode="next_day_open",
        apply_execution_slippage=True,
    )
    return exp_dir


def test_zero_drift_regression_real_replay_runner_bit_exact_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Phase 1.2 End-to-End Integration Check through REAL HistoricalReplayRunner:
    - Two independent runs with flags disabled (enable_cash_yield=False, throttle_mode=LEGACY_HWM)
      must pass verify_zero_drift with $0.00 equity & NAV discrepancy.
    - Enabling cash yield produces strictly positive cash_yield_dollars and fails zero-drift check.
    """
    # CI workflows (e.g. daily_quant_pipeline Gate 1) run pytest with DRY_RUN=true.
    # This sandbox replay runs in an isolated tmp_path and must persist replay state between days.
    monkeypatch.setenv("DRY_RUN", "false")

    base_dir = _run_sandbox_replay_arm(
        tmp_path,
        epoch_id="RUN0_REF",
        enable_cash_yield=False,
        throttle_mode="LEGACY_HWM",
    )
    repro_dir = _run_sandbox_replay_arm(
        tmp_path,
        epoch_id="RUN0_REPRO",
        enable_cash_yield=False,
        throttle_mode="LEGACY_HWM",
    )
    drift_ok = verify_zero_drift(repro_dir, base_dir, equity_tol=0.01, metric_tol=0.01)
    assert drift_ok.passed is True, f"Unexpected baseline drift: {drift_ok.discrepancies}"
    assert drift_ok.max_equity_diff_dollars == 0.0
    assert drift_ok.max_nav_point_diff_dollars == 0.0
    assert set(drift_ok.lenses_checked) == {"sniper", "balanced", "trend_rider"}

    # Now enable cash yield (5.0% constant fallback) -> must accrue positive yield and trigger drift detector
    yield_dir = _run_sandbox_replay_arm(
        tmp_path,
        epoch_id="RUN1_YIELD",
        enable_cash_yield=True,
        throttle_mode="LEGACY_HWM",
        default_cash_yield_annual_pct=5.0,
    )
    drift_yield = verify_zero_drift(yield_dir, base_dir, equity_tol=0.01, metric_tol=0.01)
    assert drift_yield.passed is False
    assert any("cumulative_cash_yield_dollars" in msg for msg in drift_yield.discrepancies)

    base_loaded = load_experiment_artifacts(base_dir, arm_id="RUN0")
    yield_loaded = load_experiment_artifacts(yield_dir, arm_id="RUN1")
    for lid in ("sniper", "balanced", "trend_rider"):
        assert yield_loaded.metrics["lenses"][lid]["cash_yield_dollars"] > 0.0
        assert (
            yield_loaded.metrics["lenses"][lid]["final_equity"]
            >= base_loaded.metrics["lenses"][lid]["final_equity"]
        )


# =============================================================================
# 2. PHASE 3: CALENDAR-YEAR REGIME BREAKDOWN & BEAR-YEAR DD FLAGS
# =============================================================================


def test_calendar_year_regime_breakdown_and_bear_year_dd_flag(tmp_path: Path) -> None:
    iwm = [100.0, 112.0, 118.0, 96.0, 92.0, 102.0, 106.0]  # 2021 BULL (+18%), 2022 BEAR (-22%), 2023 RECOVERY (+15%)
    spy = [100.0, 114.0, 125.0, 105.0, 101.0, 110.0, 115.0]  # 2021 BULL (+25%), 2022 BEAR (-19%), 2023 RECOVERY (+14%)

    base_pts = _build_multi_year_points(
        epoch_id="RUN0",
        sniper_path=[100_000, 105_000, 110_000, 102_000, 104_000, 107_000, 110_000],
        balanced_path=[100_000, 106_000, 112_000, 105_000, 107_000, 112_000, 116_000],
        trend_path=[100_000, 104_000, 108_000, 102_000, 103_000, 108_000, 112_000],
        iwm_path=iwm,
        spy_path=spy,
    )
    # Reckless variant gains higher final equity in 2023 ONLY by expanding 2022 bear-year DD sharply
    reckless_pts = _build_multi_year_points(
        epoch_id="RUN2_RECKLESS",
        sniper_path=[100_000, 105_000, 110_000, 88_000, 92_000, 108_000, 122_000],
        balanced_path=[100_000, 106_000, 112_000, 104_000, 107_000, 114_000, 120_000],
        trend_path=[100_000, 104_000, 108_000, 101_000, 103_000, 109_000, 115_000],
        iwm_path=iwm,
        spy_path=spy,
    )

    cal = compute_calendar_year_breakdown(base_pts)
    assert set(cal.keys()) == {"2021", "2022", "2023"}
    assert cal["2021"]["regime"] == "BULL"
    assert cal["2022"]["regime"] == "BEAR / HIGH-VOL"
    assert cal["2022"]["is_negative_benchmark_year"] is True

    d_base = _write_mock_artifact(
        tmp_path / "run0",
        epoch_id="RUN0",
        lens_equities={"sniper": 110_000.0, "balanced": 116_000.0, "trend_rider": 112_000.0},
        equity_points=base_pts,
    )
    d_reckless = _write_mock_artifact(
        tmp_path / "run2_reckless",
        epoch_id="RUN2_RECKLESS",
        lens_equities={"sniper": 122_000.0, "balanced": 120_000.0, "trend_rider": 115_000.0},
        equity_points=reckless_pts,
    )
    r0 = load_experiment_artifacts(d_base, arm_id="RUN0_BASELINE")
    r2 = load_experiment_artifacts(d_reckless, arm_id="RUN2_RECKLESS")

    flags = detect_bear_year_drawdown_flags(r2, r0)
    assert len(flags) == 1
    assert flags[0]["year"] == "2022"
    assert flags[0]["lens_id"] == "sniper"
    assert flags[0]["flag"] == "BEAR_YEAR_DD_EXPANSION"


# =============================================================================
# 3. DYNAMIC TOP-THROTTLE SELECTION, REPORT GENERATION & GO/NO-GO VERDICTS
# =============================================================================


def test_select_best_throttle_and_build_report_end_to_end(tmp_path: Path) -> None:
    iwm = [100.0, 112.0, 118.0, 96.0, 92.0, 102.0, 106.0]
    spy = [100.0, 114.0, 125.0, 105.0, 101.0, 110.0, 115.0]

    base_pts = _build_multi_year_points(
        epoch_id="RUN0",
        sniper_path=[100_000, 104_000, 106_000, 98_000, 99_000, 102_000, 105_000],
        balanced_path=[100_000, 105_000, 110_000, 102_000, 103_000, 108_000, 112_000],
        trend_path=[100_000, 103_000, 107_000, 100_000, 101_000, 105_000, 109_000],
        iwm_path=iwm,
        spy_path=spy,
    )
    # Clean improved throttle variant (higher return + higher Sortino/Calmar + shallower DD)
    good_pts = _build_multi_year_points(
        epoch_id="RUN2A",
        sniper_path=[100_000, 105_000, 110_000, 104_000, 106_000, 112_000, 118_000],
        balanced_path=[100_000, 106_000, 114_000, 108_000, 111_000, 118_000, 126_000],
        trend_path=[100_000, 105_000, 111_000, 105_000, 108_000, 114_000, 121_000],
        iwm_path=iwm,
        spy_path=spy,
    )
    # Inferior variant (degrades both return and DD)
    worse_pts = _build_multi_year_points(
        epoch_id="RUN2C",
        sniper_path=[100_000, 102_000, 103_000, 90_000, 91_000, 95_000, 98_000],
        balanced_path=[100_000, 103_000, 105_000, 94_000, 95_000, 99_000, 102_000],
        trend_path=[100_000, 101_000, 102_000, 92_000, 93_000, 96_000, 99_000],
        iwm_path=iwm,
        spy_path=spy,
    )

    d0 = _write_mock_artifact(
        tmp_path / "run0",
        epoch_id="RUN0",
        lens_equities={"sniper": 105_000.0, "balanced": 112_000.0, "trend_rider": 109_000.0},
        equity_points=base_pts,
        days_throttled_by_lens={"sniper": 4, "balanced": 3, "trend_rider": 2},
    )
    d2a = _write_mock_artifact(
        tmp_path / "run2a",
        epoch_id="RUN2A",
        lens_equities={"sniper": 118_000.0, "balanced": 126_000.0, "trend_rider": 121_000.0},
        equity_points=good_pts,
        days_throttled_by_lens={"sniper": 1, "balanced": 1, "trend_rider": 1},
    )
    d2c = _write_mock_artifact(
        tmp_path / "run2c",
        epoch_id="RUN2C",
        lens_equities={"sniper": 98_000.0, "balanced": 102_000.0, "trend_rider": 99_000.0},
        equity_points=worse_pts,
        days_throttled_by_lens={"sniper": 5, "balanced": 5, "trend_rider": 5},
    )
    d3 = _write_mock_artifact(
        tmp_path / "run3",
        epoch_id="RUN3_COMBINED",
        lens_equities={"sniper": 124_000.0, "balanced": 132_000.0, "trend_rider": 126_000.0},
        equity_points=good_pts,
        cash_yield_by_lens={"sniper": 6_000.0, "balanced": 6_000.0, "trend_rider": 5_000.0},
        days_throttled_by_lens={"sniper": 1, "balanced": 1, "trend_rider": 1},
    )

    r0 = load_experiment_artifacts(d0, arm_id="RUN0_BASELINE")
    r2a = load_experiment_artifacts(d2a, arm_id="RUN2A_ROLLING_PEAK")
    r2c = load_experiment_artifacts(d2c, arm_id="RUN2C_SOFT_TIERED")
    r3 = load_experiment_artifacts(d3, arm_id="RUN3_COMBINED")

    selected = select_best_throttle_variant(r0, [r2a, r2c])
    assert selected["selected_arm_id"] == "RUN2A_ROLLING_PEAK"
    assert selected["throttle_mode"] == "ROLLING_PEAK"
    assert selected["enable_recovery_release"] is False

    # Report generation + GO verdict
    zd_pass = ZeroDriftReport(
        passed=True,
        candidate_epoch="RUN0",
        baseline_epoch="RUN0",
        lenses_checked=["sniper", "balanced", "trend_rider"],
    )
    rep_json, rep_md = build_ablation_validation_report(
        baseline=r0,
        challengers=[r2a, r2c, r3],
        zero_drift=zd_pass,
        oos_run=r3,
        pytest_summary="176 passed in 20s",
    )
    assert rep_json["recommendation"]["verdict"] == "GO_PROMOTE_CHAMPION"
    assert rep_json["recommendation"]["recommended_arm_id"] == "RUN3_COMBINED"
    assert "Unified Ablation Comparison Matrix" in rep_md
    assert "Calendar-Year Regime Stability Breakdown" in rep_md
    assert "Out-of-Sample Trailing Single-Year Sanity Check" in rep_md
    assert "Phase 4 — Quantitative Go/No-Go Recommendation" in rep_md

    # Regression failure MUST override verdict to NO_GO_REGRESSION_FAILURE
    zd_fail = ZeroDriftReport(
        passed=False,
        candidate_epoch="RUN0",
        baseline_epoch="REF",
        discrepancies=["[sniper] final_equity drift"],
    )
    rec_halt = build_go_no_go_recommendation(r0, [r3], zero_drift=zd_fail)
    assert rec_halt["verdict"] == "NO_GO_REGRESSION_FAILURE"

    # CLI end-to-end exit codes
    assert protocol_cli_main(["verify-zero-drift", "--candidate-dir", str(d0), "--baseline-dir", str(d0)]) == 0
    assert protocol_cli_main(["verify-zero-drift", "--candidate-dir", str(d2a), "--baseline-dir", str(d0)]) == 1
    out_sel = tmp_path / "sel.json"
    assert (
        protocol_cli_main(
            [
                "select-best-throttle",
                "--run0-dir",
                str(d0),
                "--variant",
                f"RUN2A_ROLLING_PEAK={d2a}",
                "--variant",
                f"RUN2C_SOFT_TIERED={d2c}",
                "--out-json",
                str(out_sel),
            ]
        )
        == 0
    )
    assert json.loads(out_sel.read_text(encoding="utf-8"))["selected_arm_id"] == "RUN2A_ROLLING_PEAK"

    out_md = tmp_path / "val.md"
    out_json = tmp_path / "val.json"
    assert (
        protocol_cli_main(
            [
                "report",
                "--run0",
                f"RUN0_BASELINE={d0}",
                "--run",
                f"RUN3_COMBINED={d3}",
                "--oos-dir",
                str(d3),
                "--out-md",
                str(out_md),
                "--out-json",
                str(out_json),
            ]
        )
        == 0
    )
    assert out_md.is_file() and out_json.is_file()


def test_parse_arm_spec_allows_equals_in_label() -> None:
    arm_id, label, path = _parse_arm_spec(
        "RUN0_BASELINE:Run 0 (Yield=OFF, LEGACY_HWM)=/tmp/artifacts/run0"
    )
    assert arm_id == "RUN0_BASELINE"
    assert label == "Run 0 (Yield=OFF, LEGACY_HWM)"
    assert path == Path("/tmp/artifacts/run0")

