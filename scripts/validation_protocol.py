"""
SIRIX Post-Implementation Validation & 2x2 Factorial Ablation Protocol.

Thin orchestration, zero-drift verification, regime-stability analysis, and
Go/No-Go reporting layer built strictly on top of the existing `HistoricalReplayRunner`
and `compute_portfolio_scorecard_metrics` pipeline (zero duplicated backtest logic,
zero hardcoded target equities/returns/metrics).

CLI subcommands:
- `verify-zero-drift`: Asserts exact numerical & trade parity between a disabled-flags
  regression run (`enable_cash_yield=False`, `throttle_mode="LEGACY_HWM"`) and a stored
  baseline artifact directory; exits non-zero on unexplained drift.
- `select-best-throttle`: Dynamically ranks Run 2 (`THROTTLE_LAB`) variants against
  Run 0 on risk-adjusted efficiency (Calmar, Sortino, Return, Max DD, bear-year flags)
  and emits the winning throttle configuration JSON for Run 3 (`COMBINED_CANDIDATE`).
- `report`: Aggregates Run 0, Run 1, Run 2 variants, Run 3, and optional Trailing-1Y
  OOS sanity check artifacts into a unified comparative Markdown + JSON report with
  Return Attribution, Throttle Telemetry, Calendar-Year Regime Breakdown, Bear-Year
  Drawdown Flags, and a structured quantitative Go/No-Go recommendation.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import date
import json
import math
from pathlib import Path
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    from src.replay_runner import (
        INITIAL_GENESIS_EQUITY,
        compute_portfolio_scorecard_metrics,
        load_champion_baseline_from_dir,
    )
    from src.schemas import STYLE_LENS_ORDER, StyleLensId
except ImportError:
    REPO_ROOT = Path(__file__).resolve().parent.parent
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from src.replay_runner import (
        INITIAL_GENESIS_EQUITY,
        compute_portfolio_scorecard_metrics,
        load_champion_baseline_from_dir,
    )
    from src.schemas import STYLE_LENS_ORDER, StyleLensId


_LENS_LABELS: Dict[StyleLensId, str] = {
    "sniper": "Sniper",
    "balanced": "Balanced",
    "trend_rider": "TrendRider",
}

BEAR_YEAR_DD_EXPANSION_TOLERANCE_PCT: float = 2.0


# =============================================================================
# 1. CANONICAL 2x2 FACTORIAL ABLATION MATRIX CONFIGURATION SPECS
# =============================================================================


@dataclass(frozen=True)
class AblationArmConfig:
    """Declarative config-flag specification for an experiment arm (reuses replay_runner)."""

    arm_id: str
    label: str
    enable_cash_yield: bool
    throttle_mode: str
    rolling_peak_lookback_bars: int = 60
    enable_recovery_release: bool = False
    recovery_trade_window: int = 15


CANONICAL_THROTTLE_VARIANTS: Dict[str, AblationArmConfig] = {
    "RUN2A_ROLLING_PEAK": AblationArmConfig(
        arm_id="RUN2A_ROLLING_PEAK",
        label="Run 2A — Throttle: ROLLING_PEAK (60d)",
        enable_cash_yield=False,
        throttle_mode="ROLLING_PEAK",
        rolling_peak_lookback_bars=60,
        enable_recovery_release=False,
    ),
    "RUN2B_ROLLING_PEAK_RECOVERY": AblationArmConfig(
        arm_id="RUN2B_ROLLING_PEAK_RECOVERY",
        label="Run 2B — Throttle: ROLLING_PEAK (60d) + Recovery",
        enable_cash_yield=False,
        throttle_mode="ROLLING_PEAK",
        rolling_peak_lookback_bars=60,
        enable_recovery_release=True,
    ),
    "RUN2C_SOFT_TIERED": AblationArmConfig(
        arm_id="RUN2C_SOFT_TIERED",
        label="Run 2C — Throttle: SOFT_TIERED",
        enable_cash_yield=False,
        throttle_mode="SOFT_TIERED",
        rolling_peak_lookback_bars=60,
        enable_recovery_release=False,
    ),
    "RUN2D_SOFT_TIERED_RECOVERY": AblationArmConfig(
        arm_id="RUN2D_SOFT_TIERED_RECOVERY",
        label="Run 2D — Throttle: SOFT_TIERED + Recovery",
        enable_cash_yield=False,
        throttle_mode="SOFT_TIERED",
        rolling_peak_lookback_bars=60,
        enable_recovery_release=True,
    ),
}

CANONICAL_MATRIX_BASE_ARMS: Tuple[AblationArmConfig, ...] = (
    AblationArmConfig(
        arm_id="RUN0_BASELINE",
        label="Run 0 — BASELINE (Yield=OFF, LEGACY_HWM)",
        enable_cash_yield=False,
        throttle_mode="LEGACY_HWM",
        enable_recovery_release=False,
    ),
    AblationArmConfig(
        arm_id="RUN1_CASH_YIELD_ONLY",
        label="Run 1 — CASH_YIELD_ONLY (Yield=ON, LEGACY_HWM)",
        enable_cash_yield=True,
        throttle_mode="LEGACY_HWM",
        enable_recovery_release=False,
    ),
    *CANONICAL_THROTTLE_VARIANTS.values(),
)


# =============================================================================
# 2. ARTIFACT LOADING (DYNAMIC, ZERO HARDCODED NUMBERS)
# =============================================================================


@dataclass
class LoadedExperimentRun:
    """Dynamically loaded experiment artifact bundle for a single ablation arm."""

    arm_id: str
    label: str
    artifact_dir: Path
    portfolio_payload: Dict[str, Any]
    equity_points: List[Dict[str, Any]]
    metrics: Dict[str, Any]
    calendar_years: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def load_experiment_artifacts(
    artifact_dir: Path,
    *,
    arm_id: str,
    label: Optional[str] = None,
) -> LoadedExperimentRun:
    """
    Loads `virtual_portfolio.json`, `equity_history.json`, and dynamically computes
    canonical scorecard KPIs + calendar-year regime breakdown from `artifact_dir`.
    """
    root = Path(artifact_dir).resolve()
    payload, points = load_champion_baseline_from_dir(root)
    if payload is None:
        raise FileNotFoundError(
            f"No virtual_portfolio.json found under experiment artifact directory '{root}'."
        )
    metrics = compute_portfolio_scorecard_metrics(payload, points)
    cal_years = compute_calendar_year_breakdown(points)
    return LoadedExperimentRun(
        arm_id=arm_id,
        label=label or arm_id,
        artifact_dir=root,
        portfolio_payload=payload,
        equity_points=points,
        metrics=metrics,
        calendar_years=cal_years,
    )


def _extract_lens_dict(payload: Dict[str, Any], lens_id: StyleLensId) -> Optional[Dict[str, Any]]:
    portfolios = payload.get("tenant_portfolios", {}) or {}
    for v in portfolios.values():
        if isinstance(v, dict) and v.get("lens_id") == lens_id:
            return v
    return None


# =============================================================================
# 3. PHASE 1.2: ZERO-DRIFT BASELINE REGRESSION CHECKER
# =============================================================================


@dataclass
class ZeroDriftReport:
    """Structured parity audit between a disabled-flags regression run and a baseline."""

    passed: bool
    candidate_epoch: str
    baseline_epoch: str
    lenses_checked: List[str] = field(default_factory=list)
    discrepancies: List[str] = field(default_factory=list)
    max_equity_diff_dollars: float = 0.0
    max_nav_point_diff_dollars: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def verify_zero_drift(
    candidate_dir: Path,
    baseline_dir: Path,
    *,
    equity_tol: float = 0.01,
    metric_tol: float = 0.01,
) -> ZeroDriftReport:
    """
    Dynamically asserts numerical and trade-level parity between a disabled-flags run
    (`enable_cash_yield=False`, `throttle_mode="LEGACY_HWM"`) and a stored baseline.
    Never uses hardcoded target metrics; derives all assertions from `baseline_dir`.
    """
    cand = load_experiment_artifacts(candidate_dir, arm_id="CANDIDATE")
    base = load_experiment_artifacts(baseline_dir, arm_id="BASELINE")

    discrepancies: List[str] = []
    lenses_checked: List[str] = []
    max_eq_diff = 0.0
    max_nav_diff = 0.0

    for lid in STYLE_LENS_ORDER:
        c_m = cand.metrics["lenses"].get(lid)
        b_m = base.metrics["lenses"].get(lid)
        if c_m is None or b_m is None:
            discrepancies.append(f"[{lid}] Missing lens metrics in candidate or baseline.")
            continue
        lenses_checked.append(lid)

        # 1. Zero cash yield strictly enforced when enable_cash_yield=False
        c_ledger = _extract_lens_dict(cand.portfolio_payload, lid) or {}
        b_ledger = _extract_lens_dict(base.portfolio_payload, lid) or {}
        c_yield = float(c_ledger.get("cumulative_cash_yield_dollars", 0.0) or 0.0)
        if abs(c_yield) > 1e-9:
            discrepancies.append(
                f"[{lid}] Non-zero cumulative_cash_yield_dollars={c_yield:.4f} when cash yield is disabled."
            )

        # 2. Final equity & KPI parity
        eq_diff = abs(float(c_m["final_equity"]) - float(b_m["final_equity"]))
        max_eq_diff = max(max_eq_diff, eq_diff)
        if eq_diff > equity_tol:
            discrepancies.append(
                f"[{lid}] final_equity drift: candidate=${c_m['final_equity']:,.2f} vs "
                f"baseline=${b_m['final_equity']:,.2f} (diff=${eq_diff:,.4f} > tol=${equity_tol})."
            )

        for key in (
            "return_pct",
            "max_drawdown_pct",
            "sortino",
            "calmar",
            "win_rate_pct",
            "expectancy_r",
            "profit_factor",
        ):
            diff = abs(float(c_m[key]) - float(b_m[key]))
            if diff > metric_tol:
                discrepancies.append(
                    f"[{lid}] {key} drift: candidate={c_m[key]} vs baseline={b_m[key]} "
                    f"(diff={diff:.4f} > tol={metric_tol})."
                )

        # 3. Closed trade ledger parity
        c_trades = c_ledger.get("closed_trades_audit", []) or []
        b_trades = b_ledger.get("closed_trades_audit", []) or []
        if len(c_trades) != len(b_trades):
            discrepancies.append(
                f"[{lid}] closed_trades count drift: candidate={len(c_trades)} vs baseline={len(b_trades)}."
            )
        else:
            for idx, (ct, bt) in enumerate(zip(c_trades, b_trades)):
                if (
                    ct.get("ticker") != bt.get("ticker")
                    or str(ct.get("entry_date"))[:10] != str(bt.get("entry_date"))[:10]
                    or str(ct.get("exit_date"))[:10] != str(bt.get("exit_date"))[:10]
                    or int(ct.get("shares", 0)) != int(bt.get("shares", 0))
                ):
                    discrepancies.append(
                        f"[{lid}] Trade #{idx} identity drift: candidate={ct.get('ticker')}@"
                        f"{ct.get('entry_date')}({ct.get('shares')}sh) vs baseline={bt.get('ticker')}@"
                        f"{bt.get('entry_date')}({bt.get('shares')}sh)."
                    )
                    break
                pnl_diff = abs(
                    float(ct.get("realized_pnl_dollars", 0.0))
                    - float(bt.get("realized_pnl_dollars", 0.0))
                )
                if pnl_diff > equity_tol:
                    discrepancies.append(
                        f"[{lid}] Trade #{idx} ({ct.get('ticker')}) PnL drift: "
                        f"candidate={ct.get('realized_pnl_dollars')} vs baseline={bt.get('realized_pnl_dollars')}."
                    )
                    break

        # 4. Daily equity curve NAV parity
        nav_key = f"{lid}_nav"
        c_by_date = {str(p.get("date", ""))[:10]: p for p in cand.equity_points}
        b_by_date = {str(p.get("date", ""))[:10]: p for p in base.equity_points}
        common_dates = sorted(set(c_by_date.keys()) & set(b_by_date.keys()))
        if len(c_by_date) != len(b_by_date):
            discrepancies.append(
                f"[{lid}] equity_points session count drift: candidate={len(c_by_date)} vs baseline={len(b_by_date)}."
            )
        for d_str in common_dates:
            c_nav = float(c_by_date[d_str].get(nav_key, INITIAL_GENESIS_EQUITY))
            b_nav = float(b_by_date[d_str].get(nav_key, INITIAL_GENESIS_EQUITY))
            nav_diff = abs(c_nav - b_nav)
            max_nav_diff = max(max_nav_diff, nav_diff)
            if nav_diff > equity_tol:
                discrepancies.append(
                    f"[{lid}] Daily NAV drift on {d_str}: candidate=${c_nav:,.2f} vs "
                    f"baseline=${b_nav:,.2f} (diff=${nav_diff:,.4f})."
                )
                break

    return ZeroDriftReport(
        passed=len(discrepancies) == 0 and len(lenses_checked) > 0,
        candidate_epoch=str(cand.metrics.get("epoch_id", "UNKNOWN")),
        baseline_epoch=str(base.metrics.get("epoch_id", "UNKNOWN")),
        lenses_checked=lenses_checked,
        discrepancies=discrepancies,
        max_equity_diff_dollars=round(max_eq_diff, 6),
        max_nav_point_diff_dollars=round(max_nav_diff, 6),
    )


# =============================================================================
# 4. PHASE 3: CALENDAR-YEAR REGIME BREAKDOWN & BEAR-YEAR DRAWDOWN FLAGS
# =============================================================================


def _compute_series_drawdown_pct(navs: Sequence[float]) -> float:
    if not navs:
        return 0.0
    peak = navs[0]
    max_dd = 0.0
    for val in navs:
        if val > peak:
            peak = val
        if peak > 0.0:
            dd = ((val - peak) / peak) * 100.0
            if dd < max_dd:
                max_dd = dd
    return round(max_dd, 2)


def _compute_series_sortino(navs: Sequence[float]) -> float:
    if len(navs) < 3:
        return 0.0
    rets = [
        (navs[i] - navs[i - 1]) / navs[i - 1]
        for i in range(1, len(navs))
        if navs[i - 1] > 0.0
    ]
    if not rets:
        return 0.0
    mean_ret = sum(rets) / len(rets)
    downside = [min(0.0, r) ** 2 for r in rets]
    dd_dev = math.sqrt(sum(downside) / len(downside))
    if dd_dev <= 1e-12:
        return 0.0
    return round((mean_ret / dd_dev) * math.sqrt(252.0), 2)


def classify_market_regime(iwm_return_pct: float, spy_return_pct: float) -> str:
    """Dynamically classifies a calendar year's market regime from benchmark returns."""
    if iwm_return_pct < 0.0 or spy_return_pct < 0.0:
        return "BEAR / HIGH-VOL"
    if iwm_return_pct >= 10.0 and spy_return_pct >= 10.0:
        return "BULL"
    return "SIDEWAYS / RECOVERY"


def compute_calendar_year_breakdown(
    equity_points: Sequence[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """
    Segments daily equity curve points by calendar year (YYYY), anchoring each year's
    starting NAV & benchmark level at the prior year's final settled point (or genesis).
    """
    ordered = sorted(
        (p for p in equity_points if isinstance(p, dict) and str(p.get("date", ""))[:4].isdigit()),
        key=lambda p: str(p.get("date", "")),
    )
    if len(ordered) < 2:
        return {}

    # Detect whether ordered[0] is a pre-window genesis anchor (1 point on genesis_date before first year)
    by_year: Dict[str, List[Dict[str, Any]]] = {}
    for pt in ordered:
        yr = str(pt["date"])[:4]
        by_year.setdefault(yr, []).append(pt)

    years_sorted = sorted(by_year.keys())
    # If the very first point is a single genesis anchor in year Y0 before Y1 (e.g. 2020-12-31 before 2021)
    anchor_pt: Dict[str, Any] = ordered[0]
    active_years = list(years_sorted)
    if len(years_sorted) > 1 and len(by_year[years_sorted[0]]) == 1:
        active_years = years_sorted[1:]

    out: Dict[str, Dict[str, Any]] = {}
    for idx, yr in enumerate(active_years):
        pts = by_year[yr]
        if idx == 0 and len(pts) > 1 and str(anchor_pt["date"])[:4] == yr:
            # Genesis point falls inside the first active year (e.g. 2021-01-03 before 2021-01-04)
            yr_anchor = pts[0]
            yr_sessions = pts[1:]
        else:
            yr_anchor = anchor_pt
            yr_sessions = pts

        if not yr_sessions:
            continue

        def _bench_ret(field_name: str) -> float:
            start_v = float(yr_anchor.get(field_name) or 100.0)
            end_v = float(yr_sessions[-1].get(field_name) or start_v)
            if start_v <= 0.0:
                return 0.0
            return round(((end_v - start_v) / start_v) * 100.0, 2)

        iwm_ret = _bench_ret("benchmark_iwm_norm")
        mdy_ret = _bench_ret("benchmark_mdy_norm")
        spy_ret = _bench_ret("benchmark_spy_norm")
        regime = classify_market_regime(iwm_ret, spy_ret)

        lenses_yr: Dict[str, Dict[str, float]] = {}
        for lid in STYLE_LENS_ORDER:
            nav_key = f"{lid}_nav"
            start_nav = float(yr_anchor.get(nav_key) or yr_anchor.get("portfolio_nav") or INITIAL_GENESIS_EQUITY)
            nav_series = [start_nav] + [
                float(p.get(nav_key) or p.get("portfolio_nav") or start_nav)
                for p in yr_sessions
            ]
            end_nav = nav_series[-1]
            ret_pct = round(((end_nav - start_nav) / start_nav) * 100.0, 2) if start_nav > 0.0 else 0.0
            lenses_yr[lid] = {
                "start_equity": round(start_nav, 2),
                "end_equity": round(end_nav, 2),
                "return_pct": ret_pct,
                "alpha_vs_iwm_pct": round(ret_pct - iwm_ret, 2),
                "max_drawdown_pct": _compute_series_drawdown_pct(nav_series),
                "sortino": _compute_series_sortino(nav_series),
            }

        out[yr] = {
            "sessions": len(yr_sessions),
            "regime": regime,
            "iwm_return_pct": iwm_ret,
            "mdy_return_pct": mdy_ret,
            "spy_return_pct": spy_ret,
            "is_negative_benchmark_year": (iwm_ret < 0.0 or spy_ret < 0.0),
            "lenses": lenses_yr,
        }
        anchor_pt = yr_sessions[-1]

    return out


def detect_bear_year_drawdown_flags(
    run: LoadedExperimentRun,
    baseline: LoadedExperimentRun,
    *,
    dd_expansion_tolerance_pct: float = BEAR_YEAR_DD_EXPANSION_TOLERANCE_PCT,
) -> List[Dict[str, Any]]:
    """
    Flags any lens/year where `run` improves cumulative return over `baseline` while
    suffering disproportionate drawdown expansion (> `dd_expansion_tolerance_pct` worse)
    during a negative-benchmark calendar year.
    """
    flags: List[Dict[str, Any]] = []
    common_years = sorted(set(run.calendar_years.keys()) & set(baseline.calendar_years.keys()))
    for yr in common_years:
        base_yr = baseline.calendar_years[yr]
        run_yr = run.calendar_years[yr]
        if not base_yr.get("is_negative_benchmark_year"):
            continue
        for lid in STYLE_LENS_ORDER:
            r_cum = run.metrics["lenses"].get(lid)
            b_cum = baseline.metrics["lenses"].get(lid)
            r_y = run_yr["lenses"].get(lid)
            b_y = base_yr["lenses"].get(lid)
            if not (r_cum and b_cum and r_y and b_y):
                continue
            dd_delta = round(float(r_y["max_drawdown_pct"]) - float(b_y["max_drawdown_pct"]), 2)
            cum_ret_delta = round(float(r_cum["return_pct"]) - float(b_cum["return_pct"]), 2)
            # Negative dd_delta means deeper (worse) drawdown than baseline
            if dd_delta < -abs(dd_expansion_tolerance_pct) and cum_ret_delta > 0.0:
                flags.append(
                    {
                        "arm_id": run.arm_id,
                        "year": yr,
                        "lens_id": lid,
                        "regime": base_yr["regime"],
                        "baseline_year_max_dd_pct": b_y["max_drawdown_pct"],
                        "variant_year_max_dd_pct": r_y["max_drawdown_pct"],
                        "year_max_dd_delta_pct": dd_delta,
                        "cumulative_return_delta_pct": cum_ret_delta,
                        "flag": "BEAR_YEAR_DD_EXPANSION",
                    }
                )
    return flags


# =============================================================================
# 5. DYNAMIC RISK-ADJUSTED DELTA & TOP-THROTTLE SELECTION
# =============================================================================


def compute_run_deltas(
    run: LoadedExperimentRun,
    baseline: LoadedExperimentRun,
) -> Dict[str, Dict[str, Any]]:
    """Computes full risk-adjusted deltas for `run` relative to `baseline` (Run 0)."""
    deltas: Dict[str, Dict[str, Any]] = {}
    iwm_b = float(baseline.metrics.get("iwm_return_pct", 0.0))
    mdy_b = float(baseline.metrics.get("mdy_return_pct", 0.0))
    spy_b = float(baseline.metrics.get("spy_return_pct", 0.0))
    iwm_r = float(run.metrics.get("iwm_return_pct", iwm_b))
    mdy_r = float(run.metrics.get("mdy_return_pct", mdy_b))
    spy_r = float(run.metrics.get("spy_return_pct", spy_b))

    for lid in STYLE_LENS_ORDER:
        rm = run.metrics["lenses"].get(lid)
        bm = baseline.metrics["lenses"].get(lid)
        if not rm or not bm:
            continue
        r_alpha_mdy = round(float(rm["return_pct"]) - mdy_r, 2)
        b_alpha_mdy = round(float(bm["return_pct"]) - mdy_b, 2)
        r_alpha_spy = round(float(rm["return_pct"]) - spy_r, 2)
        b_alpha_spy = round(float(bm["return_pct"]) - spy_b, 2)

        deltas[lid] = {
            "return_pct": round(float(rm["return_pct"]) - float(bm["return_pct"]), 2),
            "trading_only_return_pct": round(
                float(rm.get("trading_only_return_pct", rm["return_pct"]))
                - float(bm.get("trading_only_return_pct", bm["return_pct"])),
                2,
            ),
            "cash_yield_dollars": round(
                float(rm.get("cash_yield_dollars", 0.0))
                - float(bm.get("cash_yield_dollars", 0.0)),
                2,
            ),
            "alpha_vs_iwm_pct": round(
                float(rm["alpha_vs_iwm_pct"]) - float(bm["alpha_vs_iwm_pct"]), 2
            ),
            "alpha_vs_mdy_pct": round(r_alpha_mdy - b_alpha_mdy, 2),
            "alpha_vs_spy_pct": round(r_alpha_spy - b_alpha_spy, 2),
            "max_drawdown_pct": round(
                float(rm["max_drawdown_pct"]) - float(bm["max_drawdown_pct"]), 2
            ),
            "sortino": round(float(rm["sortino"]) - float(bm["sortino"]), 2),
            "calmar": round(float(rm["calmar"]) - float(bm["calmar"]), 2),
            "expectancy_r": round(float(rm["expectancy_r"]) - float(bm["expectancy_r"]), 2),
            "profit_factor": round(float(rm["profit_factor"]) - float(bm["profit_factor"]), 2),
            "pct_sessions_throttled": round(
                float(rm.get("pct_sessions_throttled", 0.0))
                - float(bm.get("pct_sessions_throttled", 0.0)),
                2,
            ),
            "avg_initial_risk_dollars": round(
                float(rm.get("avg_initial_risk_dollars", 0.0))
                - float(bm.get("avg_initial_risk_dollars", 0.0)),
                2,
            ),
        }
    return deltas


def _score_variant_vs_baseline(
    run: LoadedExperimentRun,
    baseline: LoadedExperimentRun,
) -> Dict[str, Any]:
    deltas = compute_run_deltas(run, baseline)
    flags = detect_bear_year_drawdown_flags(run, baseline)
    lenses = [deltas[lid] for lid in STYLE_LENS_ORDER if lid in deltas]
    if not lenses:
        return {
            "arm_id": run.arm_id,
            "label": run.label,
            "composite_score": -999.0,
            "mean_delta_return_pct": 0.0,
            "mean_delta_max_dd_pct": 0.0,
            "mean_delta_sortino": 0.0,
            "mean_delta_calmar": 0.0,
            "bear_year_dd_flags": flags,
        }
    mean_ret = sum(d["return_pct"] for d in lenses) / len(lenses)
    mean_dd = sum(d["max_drawdown_pct"] for d in lenses) / len(lenses)
    mean_sortino = sum(d["sortino"] for d in lenses) / len(lenses)
    mean_calmar = sum(d["calmar"] for d in lenses) / len(lenses)
    # Risk-adjusted composite: rewards Calmar, Sortino, shallower drawdown, and return; penalizes bear-year DD expansion
    score = (
        (2.0 * mean_calmar)
        + (1.5 * mean_sortino)
        + (0.05 * mean_ret)
        + (0.25 * mean_dd)
        - (0.75 * len(flags))
    )
    return {
        "arm_id": run.arm_id,
        "label": run.label,
        "composite_score": round(score, 4),
        "mean_delta_return_pct": round(mean_ret, 2),
        "mean_delta_max_dd_pct": round(mean_dd, 2),
        "mean_delta_sortino": round(mean_sortino, 2),
        "mean_delta_calmar": round(mean_calmar, 2),
        "bear_year_dd_flags": flags,
    }


def select_best_throttle_variant(
    baseline: LoadedExperimentRun,
    throttle_runs: Sequence[LoadedExperimentRun],
    *,
    arm_configs: Optional[Mapping[str, AblationArmConfig]] = None,
) -> Dict[str, Any]:
    """
    Dynamically selects the top risk-adjusted Run 2 throttle variant vs. Run 0.
    Falls back to `LEGACY_HWM` if no candidate achieves a positive risk-adjusted score.
    """
    configs = arm_configs or CANONICAL_THROTTLE_VARIANTS
    ranked = sorted(
        (_score_variant_vs_baseline(r, baseline) for r in throttle_runs),
        key=lambda item: float(item["composite_score"]),
        reverse=True,
    )
    if not ranked or float(ranked[0]["composite_score"]) <= 0.0:
        return {
            "selected_arm_id": "LEGACY_HWM",
            "throttle_mode": "LEGACY_HWM",
            "rolling_peak_lookback_bars": 60,
            "enable_recovery_release": False,
            "recovery_trade_window": 15,
            "reason": "No Run 2 throttle variant outperformed LEGACY_HWM on risk-adjusted composite score.",
            "rankings": ranked,
        }

    winner = ranked[0]
    win_id = str(winner["arm_id"])
    cfg = configs.get(win_id)
    if cfg is None:
        # Infer from arm_id naming convention if a custom arm_id was passed
        upper_id = win_id.upper()
        t_mode = "SOFT_TIERED" if "SOFT" in upper_id else ("ROLLING_PEAK" if "ROLLING" in upper_id else "LEGACY_HWM")
        rec_rel = "RECOVERY" in upper_id
        cfg = AblationArmConfig(
            arm_id=win_id,
            label=str(winner["label"]),
            enable_cash_yield=False,
            throttle_mode=t_mode,
            rolling_peak_lookback_bars=60,
            enable_recovery_release=rec_rel,
            recovery_trade_window=15,
        )

    return {
        "selected_arm_id": win_id,
        "throttle_mode": cfg.throttle_mode,
        "rolling_peak_lookback_bars": cfg.rolling_peak_lookback_bars,
        "enable_recovery_release": cfg.enable_recovery_release,
        "recovery_trade_window": cfg.recovery_trade_window,
        "reason": (
            f"Top risk-adjusted Run 2 variant ({win_id}): composite={winner['composite_score']:+.4f}, "
            f"mean ΔReturn={winner['mean_delta_return_pct']:+.2f}%, "
            f"mean ΔSortino={winner['mean_delta_sortino']:+.2f}, "
            f"mean ΔCalmar={winner['mean_delta_calmar']:+.2f}, "
            f"mean ΔMaxDD={winner['mean_delta_max_dd_pct']:+.2f}%, "
            f"bear_flags={len(winner['bear_year_dd_flags'])}."
        ),
        "rankings": ranked,
    }


# =============================================================================
# 6. PHASE 4: UNIFIED REPORT & QUANTITATIVE GO/NO-GO RECOMMENDATION
# =============================================================================


def build_go_no_go_recommendation(
    baseline: LoadedExperimentRun,
    candidates: Sequence[LoadedExperimentRun],
    *,
    zero_drift: Optional[ZeroDriftReport] = None,
    oos_run: Optional[LoadedExperimentRun] = None,
) -> Dict[str, Any]:
    """
    Dynamically produces a quantitative Go/No-Go promotion recommendation weighing
    Alpha gain, Max Drawdown expansion, bear-year stability, Sortino, and Calmar.
    """
    if zero_drift is not None and not zero_drift.passed:
        return {
            "verdict": "NO_GO_REGRESSION_FAILURE",
            "recommended_arm_id": baseline.arm_id,
            "recommended_label": baseline.label,
            "rationale": (
                f"HALTED: Zero-Drift Baseline Regression failed with {len(zero_drift.discrepancies)} "
                f"discrepancy(ies). Resolve baseline drift before promoting any challenger."
            ),
            "rankings": [],
        }

    scored = sorted(
        (_score_variant_vs_baseline(c, baseline) for c in candidates),
        key=lambda item: float(item["composite_score"]),
        reverse=True,
    )
    if not scored:
        return {
            "verdict": "NO_GO_NO_CANDIDATES",
            "recommended_arm_id": baseline.arm_id,
            "recommended_label": baseline.label,
            "rationale": "No challenger runs provided to evaluate against Run 0 baseline.",
            "rankings": [],
        }

    top = scored[0]
    has_bear_flags = len(top["bear_year_dd_flags"]) > 0
    sortino_ok = float(top["mean_delta_sortino"]) > 0.0
    calmar_ok = float(top["mean_delta_calmar"]) > 0.0
    ret_ok = float(top["mean_delta_return_pct"]) > 0.0
    dd_within_guard = float(top["mean_delta_max_dd_pct"]) >= -2.0

    oos_note = ""
    oos_healthy = True
    if oos_run is not None:
        oos_lenses = [
            oos_run.metrics["lenses"][lid]
            for lid in STYLE_LENS_ORDER
            if lid in oos_run.metrics["lenses"]
        ]
        if oos_lenses:
            oos_mean_ret = round(sum(float(m["return_pct"]) for m in oos_lenses) / len(oos_lenses), 2)
            oos_mean_sortino = round(sum(float(m["sortino"]) for m in oos_lenses) / len(oos_lenses), 2)
            oos_mean_dd = round(sum(float(m["max_drawdown_pct"]) for m in oos_lenses) / len(oos_lenses), 2)
            oos_healthy = oos_mean_sortino > 0.0 and oos_mean_dd > -25.0
            oos_note = (
                f" Trailing 1-year OOS sanity check ({oos_run.metrics['epoch_id']}): "
                f"mean Return={oos_mean_ret:+.2f}%, mean Sortino={oos_mean_sortino:.2f}, "
                f"mean MaxDD={oos_mean_dd:.2f}% ({'ALIGNED' if oos_healthy else 'CAUTION'})."
            )

    if ret_ok and sortino_ok and calmar_ok and dd_within_guard and not has_bear_flags and oos_healthy:
        verdict = "GO_PROMOTE_CHAMPION"
        rationale = (
            f"Promote `{top['arm_id']}` ({top['label']}): positive risk-adjusted gains across "
            f"mean ΔReturn ({top['mean_delta_return_pct']:+.2f}%), mean ΔSortino ({top['mean_delta_sortino']:+.2f}), "
            f"and mean ΔCalmar ({top['mean_delta_calmar']:+.2f}), with controlled drawdown "
            f"(mean ΔMaxDD {top['mean_delta_max_dd_pct']:+.2f}%, 0 bear-year DD flags).{oos_note}"
        )
    elif float(top["composite_score"]) > 0.0 and (sortino_ok or calmar_ok):
        verdict = "CONDITIONAL_GO_REVIEW"
        rationale = (
            f"Conditional Go for `{top['arm_id']}` ({top['label']}): improves composite score "
            f"({top['composite_score']:+.4f}, mean ΔReturn {top['mean_delta_return_pct']:+.2f}%, "
            f"mean ΔSortino {top['mean_delta_sortino']:+.2f}, mean ΔCalmar {top['mean_delta_calmar']:+.2f}), "
            f"but flagged trade-offs exist (mean ΔMaxDD {top['mean_delta_max_dd_pct']:+.2f}%, "
            f"bear-year DD flags={len(top['bear_year_dd_flags'])}).{oos_note}"
        )
    else:
        verdict = "NO_GO_KEEP_BASELINE"
        rationale = (
            f"Keep `{baseline.arm_id}` baseline: top challenger `{top['arm_id']}` did not achieve "
            f"sufficient risk-adjusted improvement (composite={top['composite_score']:+.4f}, "
            f"mean ΔSortino={top['mean_delta_sortino']:+.2f}, mean ΔCalmar={top['mean_delta_calmar']:+.2f}, "
            f"mean ΔMaxDD={top['mean_delta_max_dd_pct']:+.2f}%).{oos_note}"
        )

    return {
        "verdict": verdict,
        "recommended_arm_id": top["arm_id"] if verdict != "NO_GO_KEEP_BASELINE" else baseline.arm_id,
        "recommended_label": top["label"] if verdict != "NO_GO_KEEP_BASELINE" else baseline.label,
        "rationale": rationale,
        "rankings": scored,
    }


def build_ablation_validation_report(
    *,
    baseline: LoadedExperimentRun,
    challengers: Sequence[LoadedExperimentRun],
    zero_drift: Optional[ZeroDriftReport] = None,
    oos_run: Optional[LoadedExperimentRun] = None,
    pytest_summary: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """
    Builds both a machine-readable JSON dict and a unified comparative Markdown report
    across Run 0 (baseline), Run 1 (cash yield), Run 2 (throttle variants), Run 3 (combined),
    and optional Trailing-1Y OOS sanity check.
    """
    all_runs: List[LoadedExperimentRun] = [baseline, *challengers]
    deltas_by_arm: Dict[str, Dict[str, Any]] = {
        r.arm_id: compute_run_deltas(r, baseline) for r in challengers
    }
    bear_flags_by_arm: Dict[str, List[Dict[str, Any]]] = {
        r.arm_id: detect_bear_year_drawdown_flags(r, baseline) for r in challengers
    }
    recommendation = build_go_no_go_recommendation(
        baseline, challengers, zero_drift=zero_drift, oos_run=oos_run
    )

    report_json: Dict[str, Any] = {
        "protocol": "SIRIX_POST_IMPLEMENTATION_VALIDATION_V1",
        "baseline_arm_id": baseline.arm_id,
        "zero_drift_verification": zero_drift.to_dict() if zero_drift is not None else None,
        "pytest_summary": pytest_summary,
        "runs": {
            r.arm_id: {
                "label": r.label,
                "metrics": r.metrics,
                "calendar_years": r.calendar_years,
            }
            for r in all_runs
        },
        "deltas_vs_run0": deltas_by_arm,
        "bear_year_drawdown_flags": bear_flags_by_arm,
        "oos_trailing_1y": (
            {
                "arm_id": oos_run.arm_id,
                "label": oos_run.label,
                "metrics": oos_run.metrics,
                "calendar_years": oos_run.calendar_years,
            }
            if oos_run is not None
            else None
        ),
        "recommendation": recommendation,
    }

    lines: List[str] = [
        "# SIRIX Post-Implementation Validation & Ablation Report",
        "",
        f"- **Baseline Reference (Run 0):** `{baseline.arm_id}` (`{baseline.metrics['epoch_id']}`, {baseline.metrics['sessions']} sessions)",
        f"- **Benchmarks (Run 0):** `IWM {baseline.metrics['iwm_return_pct']:+.2f}%` | `MDY {baseline.metrics['mdy_return_pct']:+.2f}%` | `SPY {baseline.metrics['spy_return_pct']:+.2f}%`",
        f"- **Go/No-Go Verdict:** **`{recommendation['verdict']}`** → `{recommendation['recommended_arm_id']}`",
        "",
    ]

    if pytest_summary:
        lines.extend(
            [
                "## Phase 1.1 — Unit & Integration Test Summary (`pytest`)",
                "",
                "```text",
                pytest_summary.strip(),
                "```",
                "",
            ]
        )

    if zero_drift is not None:
        status_badge = "PASS (EXACT PARITY)" if zero_drift.passed else "FAIL (DRIFT DETECTED)"
        lines.extend(
            [
                "## Phase 1.2 — Zero-Drift Baseline Regression Gate",
                "",
                f"- **Status:** `{status_badge}`",
                f"- **Comparison:** `{zero_drift.candidate_epoch}` vs. `{zero_drift.baseline_epoch}`",
                f"- **Max Final Equity Diff:** `${zero_drift.max_equity_diff_dollars:,.4f}` | **Max Daily NAV Diff:** `${zero_drift.max_nav_point_diff_dollars:,.4f}`",
                "",
            ]
        )
        if zero_drift.discrepancies:
            for item in zero_drift.discrepancies:
                lines.append(f"- Discrepancy: {item}")
            lines.append("")

    # Section 2: Unified Comparison Matrix (Attribution + Throttle Telemetry + Risk-Adjusted)
    lines.extend(
        [
            "## Phase 2 & 3 — Unified Ablation Comparison Matrix",
            "",
            "| Arm | Lens | Final Equity | Total Return % | Trading-Only % | Cash Yield $ | Cash Yield % | Avg Idle Cash % | Max DD % | Sortino | Calmar | Exp R | PF | % Throttled | Avg Scalar | Avg Init Risk $ |",
            "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for r in all_runs:
        for lid in STYLE_LENS_ORDER:
            m = r.metrics["lenses"].get(lid)
            if not m:
                continue
            util = m.get("avg_cash_utilization_pct")
            util_str = f"{util:.1f}%" if util is not None else "N/A"
            sc = m.get("avg_risk_scalar")
            sc_str = f"{sc:.2f}x" if sc is not None else "N/A"
            lines.append(
                f"| `{r.arm_id}` | **{_LENS_LABELS[lid]}** | ${m['final_equity']:,.2f} | "
                f"{m['total_return_pct']:+.2f}% | {m['trading_only_return_pct']:+.2f}% | "
                f"${m['cash_yield_dollars']:,.2f} | {m['cash_yield_contribution_pct']:+.2f}% | "
                f"{util_str} | {m['max_drawdown_pct']:.2f}% | {m['sortino']:.2f} | "
                f"{m['calmar']:.2f} | {m['expectancy_r']:+.2f}R | {m['profit_factor']:.2f} | "
                f"{m.get('pct_sessions_throttled', 0.0):.1f}% | {sc_str} | "
                f"${m.get('avg_initial_risk_dollars', 0.0):,.2f} |"
            )

    # Section 3: Delta Matrix vs Run 0
    if challengers:
        lines.extend(
            [
                "",
                f"## Deltas vs. Run 0 (`{baseline.arm_id}`)",
                "",
                "| Arm | Lens | Δ Return % | Δ Alpha vs IWM | Δ Alpha vs SPY | Δ Max DD % (+ = better) | Δ Sortino | Δ Calmar | Δ Exp R | Δ PF | Δ % Throttled | Δ Avg Init Risk $ |",
                "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for r in challengers:
            arm_d = deltas_by_arm.get(r.arm_id, {})
            for lid in STYLE_LENS_ORDER:
                d = arm_d.get(lid)
                if not d:
                    continue
                lines.append(
                    f"| `{r.arm_id}` | **{_LENS_LABELS[lid]}** | {d['return_pct']:+.2f}% | "
                    f"{d['alpha_vs_iwm_pct']:+.2f}% | {d['alpha_vs_spy_pct']:+.2f}% | "
                    f"{d['max_drawdown_pct']:+.2f}% | {d['sortino']:+.2f} | "
                    f"{d['calmar']:+.2f} | {d['expectancy_r']:+.2f}R | {d['profit_factor']:+.2f} | "
                    f"{d['pct_sessions_throttled']:+.1f}% | ${d['avg_initial_risk_dollars']:+,.2f} |"
                )

    # Section 4: Calendar-Year Regime Breakdown
    all_years = sorted({yr for r in all_runs for yr in r.calendar_years.keys()})
    if all_years:
        lines.extend(
            [
                "",
                "## Calendar-Year Regime Stability Breakdown",
                "",
                "| Year | Regime | IWM % | SPY % | Arm | Sniper Ret / DD | Balanced Ret / DD | TrendRider Ret / DD |",
                "| :--- | :--- | ---: | ---: | :--- | ---: | ---: | ---: |",
            ]
        )
        for yr in all_years:
            ref_yr = baseline.calendar_years.get(yr) or next(
                (r.calendar_years[yr] for r in all_runs if yr in r.calendar_years), None
            )
            if ref_yr is None:
                continue
            for r in all_runs:
                ry = r.calendar_years.get(yr)
                if not ry:
                    continue
                segs = []
                for lid in STYLE_LENS_ORDER:
                    lm = ry["lenses"].get(lid)
                    if lm:
                        segs.append(f"{lm['return_pct']:+.1f}% / {lm['max_drawdown_pct']:.1f}%")
                    else:
                        segs.append("N/A")
                lines.append(
                    f"| {yr} | {ref_yr['regime']} | {ref_yr['iwm_return_pct']:+.2f}% | "
                    f"{ref_yr['spy_return_pct']:+.2f}% | `{r.arm_id}` | "
                    f"{segs[0]} | {segs[1]} | {segs[2]} |"
                )

    # Bear-Year Drawdown Flags
    all_flags = [f for fl in bear_flags_by_arm.values() for f in fl]
    lines.extend(["", "### Negative-Benchmark-Year Drawdown Flags", ""])
    if all_flags:
        for f in all_flags:
            lines.append(
                f"- **FLAG (`{f['flag']}`):** `{f['arm_id']}` / **{_LENS_LABELS[f['lens_id']]}** in "
                f"`{f['year']}` ({f['regime']}): year Max DD expanded from "
                f"{f['baseline_year_max_dd_pct']:.2f}% → {f['variant_year_max_dd_pct']:.2f}% "
                f"(Δ {f['year_max_dd_delta_pct']:+.2f}%) despite cumulative ΔReturn {f['cumulative_return_delta_pct']:+.2f}%."
            )
    else:
        lines.append("- None detected (no variant expanded negative-benchmark-year Max DD by > 2.0pp vs. Run 0).")

    # Out-of-Sample Trailing Single-Year Sanity Check
    if oos_run is not None:
        lines.extend(
            [
                "",
                f"## Out-of-Sample Trailing Single-Year Sanity Check (`{oos_run.metrics['epoch_id']}`)",
                "",
                f"- **Sessions:** {oos_run.metrics['sessions']} | **Benchmarks:** `IWM {oos_run.metrics['iwm_return_pct']:+.2f}%` | `MDY {oos_run.metrics['mdy_return_pct']:+.2f}%` | `SPY {oos_run.metrics['spy_return_pct']:+.2f}%`",
                "",
                "| Lens | Final Equity | Total Return % | Trading-Only % | Cash Yield $ | Max DD % | Sortino | Calmar | % Throttled | Avg Scalar |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for lid in STYLE_LENS_ORDER:
            m = oos_run.metrics["lenses"].get(lid)
            if not m:
                continue
            sc = m.get("avg_risk_scalar")
            sc_str = f"{sc:.2f}x" if sc is not None else "N/A"
            lines.append(
                f"| **{_LENS_LABELS[lid]}** | ${m['final_equity']:,.2f} | {m['total_return_pct']:+.2f}% | "
                f"{m['trading_only_return_pct']:+.2f}% | ${m['cash_yield_dollars']:,.2f} | "
                f"{m['max_drawdown_pct']:.2f}% | {m['sortino']:.2f} | {m['calmar']:.2f} | "
                f"{m.get('pct_sessions_throttled', 0.0):.1f}% | {sc_str} |"
            )

    # Go/No-Go Recommendation
    lines.extend(
        [
            "",
            "## Phase 4 — Quantitative Go/No-Go Recommendation",
            "",
            f"- **Verdict:** `{recommendation['verdict']}`",
            f"- **Recommended Configuration:** `{recommendation['recommended_arm_id']}` ({recommendation['recommended_label']})",
            f"- **Rationale:** {recommendation['rationale']}",
            "",
        ]
    )
    if recommendation.get("rankings"):
        lines.extend(
            [
                "| Rank | Arm | Composite Score | Mean Δ Return % | Mean Δ Max DD % | Mean Δ Sortino | Mean Δ Calmar | Bear-Year Flags |",
                "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for rank_idx, row in enumerate(recommendation["rankings"], start=1):
            lines.append(
                f"| {rank_idx} | `{row['arm_id']}` | {row['composite_score']:+.4f} | "
                f"{row['mean_delta_return_pct']:+.2f}% | {row['mean_delta_max_dd_pct']:+.2f}% | "
                f"{row['mean_delta_sortino']:+.2f} | {row['mean_delta_calmar']:+.2f} | "
                f"{len(row['bear_year_dd_flags'])} |"
            )

    return report_json, "\n".join(lines) + "\n"


# =============================================================================
# 7. CLI ENTRYPOINT
# =============================================================================


def _parse_arm_spec(raw: str) -> Tuple[str, str, Path]:
    """Parses `ARM_ID=PATH` or `ARM_ID:Label=PATH` CLI arguments (handles '=' inside Label)."""
    if "=" not in raw:
        raise ValueError(f"Expected ARM_ID[:Label]=PATH, got '{raw}'.")
    lhs, rhs = raw.rsplit("=", 1)
    if ":" in lhs:
        arm_id, label = lhs.split(":", 1)
    else:
        arm_id, label = lhs, lhs
    return arm_id.strip(), label.strip(), Path(rhs.strip())


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="SIRIX Post-Implementation Validation & 2x2 Ablation Protocol CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_drift = sub.add_parser("verify-zero-drift", help="Verify exact parity vs baseline artifact dir.")
    p_drift.add_argument("--candidate-dir", required=True, type=Path)
    p_drift.add_argument("--baseline-dir", required=True, type=Path)
    p_drift.add_argument("--equity-tol", type=float, default=0.01)
    p_drift.add_argument("--metric-tol", type=float, default=0.01)
    p_drift.add_argument("--out-json", type=Path, default=None)

    p_sel = sub.add_parser("select-best-throttle", help="Select top risk-adjusted Run 2 throttle variant.")
    p_sel.add_argument("--run0-dir", required=True, type=Path)
    p_sel.add_argument("--variant", action="append", required=True, help="ARM_ID[:Label]=DIR")
    p_sel.add_argument("--out-json", type=Path, default=None)

    p_rep = sub.add_parser("report", help="Generate unified comparative Markdown + JSON validation report.")
    p_rep.add_argument("--run0", required=True, help="RUN0_ID[:Label]=DIR")
    p_rep.add_argument("--run", action="append", default=[], help="ARM_ID[:Label]=DIR (repeatable)")
    p_rep.add_argument("--oos-dir", type=Path, default=None, help="Optional Trailing 1Y OOS artifact dir")
    p_rep.add_argument("--zero-drift-json", type=Path, default=None, help="Optional zero-drift JSON report")
    p_rep.add_argument("--pytest-summary-file", type=Path, default=None)
    p_rep.add_argument("--out-md", required=True, type=Path)
    p_rep.add_argument("--out-json", required=True, type=Path)

    args = parser.parse_args(argv)

    if args.command == "verify-zero-drift":
        res = verify_zero_drift(
            args.candidate_dir,
            args.baseline_dir,
            equity_tol=args.equity_tol,
            metric_tol=args.metric_tol,
        )
        payload = json.dumps(res.to_dict(), indent=2)
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(payload, encoding="utf-8")
        print(payload)
        return 0 if res.passed else 1

    if args.command == "select-best-throttle":
        run0 = load_experiment_artifacts(args.run0_dir, arm_id="RUN0_BASELINE")
        variants = []
        for raw_v in args.variant:
            aid, lbl, path = _parse_arm_spec(raw_v)
            variants.append(load_experiment_artifacts(path, arm_id=aid, label=lbl))
        selected = select_best_throttle_variant(run0, variants)
        payload = json.dumps(selected, indent=2)
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(payload, encoding="utf-8")
        print(payload)
        return 0

    if args.command == "report":
        r0_id, r0_lbl, r0_path = _parse_arm_spec(args.run0)
        run0 = load_experiment_artifacts(r0_path, arm_id=r0_id, label=r0_lbl)
        challengers = []
        for raw_r in args.run:
            aid, lbl, path = _parse_arm_spec(raw_r)
            challengers.append(load_experiment_artifacts(path, arm_id=aid, label=lbl))
        oos_run = (
            load_experiment_artifacts(args.oos_dir, arm_id="OOS_TRAILING_1Y", label="Trailing 1Y OOS")
            if args.oos_dir is not None
            else None
        )
        zd_report: Optional[ZeroDriftReport] = None
        if args.zero_drift_json is not None and args.zero_drift_json.is_file():
            zd_raw = json.loads(args.zero_drift_json.read_text(encoding="utf-8"))
            zd_report = ZeroDriftReport(**zd_raw)
        pytest_text = (
            args.pytest_summary_file.read_text(encoding="utf-8")
            if args.pytest_summary_file is not None and args.pytest_summary_file.is_file()
            else None
        )
        rep_json, rep_md = build_ablation_validation_report(
            baseline=run0,
            challengers=challengers,
            zero_drift=zd_report,
            oos_run=oos_run,
            pytest_summary=pytest_text,
        )
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_md.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(rep_json, indent=2), encoding="utf-8")
        args.out_md.write_text(rep_md, encoding="utf-8")
        print(rep_md)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
