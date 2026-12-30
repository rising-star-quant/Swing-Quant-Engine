from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import gc
import json
import logging
import math
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

try:
    from src.config import SystemSettings, get_settings, load_index_registry
    from src.drawdown_throttle import evaluate_progressive_exposure
    from src.main import (
        HEARTBEAT_RUN_TYPE_EOD,
        QuantPipelineOrchestrator,
        atomic_write_json,
        configure_logging,
        is_nyse_trading_day,
    )
    from src.notifier import TelegramNotifier
    from src.cash_yield import RiskFreeRateProvider, compute_daily_interest
    from src.quant_engine import RocketLensEngine, RocketPositionState
    from src.schemas import (
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        MultiTenantStateStoreSchema,
        ProgressiveExposureConfig,
        RocketPolicyConfig,
        StyleLensId,
        VirtualPortfolioLedgerSchema,
        get_style_policy,
    )
    from src.storage import (
        DEFAULT_ADMIN_USER_ID,
        StatelessGCSStateReader,
    )
except ImportError:
    from config import SystemSettings, get_settings, load_index_registry  # type: ignore[no-redef]
    from drawdown_throttle import evaluate_progressive_exposure  # type: ignore[no-redef]
    from main import (  # type: ignore[no-redef]
        HEARTBEAT_RUN_TYPE_EOD,
        QuantPipelineOrchestrator,
        atomic_write_json,
        configure_logging,
        is_nyse_trading_day,
    )
    from notifier import TelegramNotifier  # type: ignore[no-redef]
    from cash_yield import RiskFreeRateProvider, compute_daily_interest  # type: ignore[no-redef]
    from quant_engine import RocketLensEngine, RocketPositionState  # type: ignore[no-redef]
    from schemas import (  # type: ignore[no-redef]
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        MultiTenantStateStoreSchema,
        ProgressiveExposureConfig,
        RocketPolicyConfig,
        StyleLensId,
        VirtualPortfolioLedgerSchema,
        get_style_policy,
    )
    from storage import (  # type: ignore[no-redef]
        DEFAULT_ADMIN_USER_ID,
        StatelessGCSStateReader,
    )


logger = logging.getLogger("SwingQuantEngine.ReplayRunner")

INITIAL_GENESIS_EQUITY: float = 100_000.0
DEFAULT_EPOCH_ID: str = "EPOCH_REPLAY_3M"
DEFAULT_INTER_DAY_SLEEP_SEC: float = 4.0
DEFAULT_MAX_RATE_LIMIT_RETRIES: int = 4

ROCKET_COMPARISON_ARMS: Tuple[str, ...] = (
    "rocket",
    "qqqm_smh_sma200",
    "trend_rider_2pct",
)
ROCKET_NASDAQ_100_UNIVERSE: Tuple[str, ...] = (
    "AAPL", "MSFT", "NVDA", "AVGO", "AMZN", "META", "TSLA", "GOOGL", "GOOG", "COST",
    "NFLX", "AMD", "PLTR", "APP", "LIN", "TMUS", "CSCO", "ISRG", "PEP", "INTU",
    "QCOM", "TXN", "AMGN", "AMAT", "BKNG", "ADBE", "MU", "LRCX", "KLAC", "PANW",
    "CRWD", "SNPS", "CDNS", "MELI", "ADP", "GILD", "VRTX", "REGN", "MRVL", "FTNT",
    "ASML", "INTC", "CMCSA", "SBUX", "MDLZ", "HON", "ADI", "PYPL", "ABNB", "CEG",
    "CTAS", "ORLY", "MAR", "CSX", "NXPI", "WDAY", "PCAR", "ROP", "MNST", "AEP",
    "PAYX", "CPRT", "FAST", "ROST", "KDP", "DDOG", "ZS", "TEAM", "TTD", "MDB",
    "DASH", "COIN", "ARM", "SMCI", "MSTR", "AXON", "FANG", "BKR", "EXC", "XEL",
    "EA", "TTWO", "CSGP", "CTSH", "IDXX", "DXCM", "GEHC", "BIIB", "ON", "MPWR",
    "MCHP", "CDW", "FSLR", "ENPH", "ODFL", "LULU", "CHTR", "KHC", "AZN", "PDD",
    "GFS", "ALNY", "RKLB", "HOOD", "SOFI",
)
SGOV_EXPENSE_RATIO_ANNUAL: float = 0.0009  # 9 bps
DEFAULT_ROUND_TRIP_SLIPPAGE_BPS: float = 15.0

_LENS_DISPLAY_LABELS: Dict[StyleLensId, str] = {
    "sniper": "Sniper",
    "balanced": "Balanced",
    "trend_rider": "TrendRider",
}


class ReplaySafetyInterlockError(RuntimeError):
    """Raised when a destructive replay is attempted without explicit confirm_overwrite=True."""


def resolve_nyse_trading_days(start_date: date, end_date: date) -> List[date]:
    """
    Resolves the strictly ascending list of valid NYSE regular-session trading dates
    between `start_date` and `end_date` (inclusive), filtering out weekends and
    official NYSE market holidays (e.g., Thanksgiving 2026-11-26).
    """
    if end_date < start_date:
        raise ValueError(
            f"Invalid replay window: end_date ({end_date.isoformat()}) "
            f"precedes start_date ({start_date.isoformat()})."
        )

    trading_days: List[date] = []
    cursor = start_date
    while cursor <= end_date:
        is_open, _ = is_nyse_trading_day(cursor)
        if is_open:
            trading_days.append(cursor)
        cursor += timedelta(days=1)
    return trading_days


def _is_retryable_rate_limit_error(exc: Exception) -> bool:
    """Identifies HTTP 429 rate-limit or transient network/timeout errors."""
    msg = str(exc).lower()
    retry_tokens = (
        "429",
        "too many requests",
        "rate limit",
        "timed out",
        "timeout",
        "temporarily unavailable",
        "connection reset",
        "502",
        "503",
        "504",
    )
    return any(tok in msg for tok in retry_tokens)


def execute_with_rate_limit_retry(
    fn: Callable[[], Any],
    *,
    max_retries: int = DEFAULT_MAX_RATE_LIMIT_RETRIES,
    base_backoff_sec: float = 5.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Any:
    """
    Executes `fn` with exponential backoff retry on HTTP 429 / transient network failures.
    Non-retryable exceptions propagate immediately.
    """
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:
            attempt += 1
            if attempt > max_retries or not _is_retryable_rate_limit_error(exc):
                raise
            delay = base_backoff_sec * (2 ** (attempt - 1))
            logger.warning(
                "Transient rate-limit/network error on attempt %d/%d (%s); sleeping %.1fs before retry.",
                attempt,
                max_retries,
                exc,
                delay,
            )
            sleep_fn(delay)


def _extract_lens_ledgers(
    state: MultiTenantStateStoreSchema,
) -> Dict[StyleLensId, VirtualPortfolioLedgerSchema]:
    """Extracts the 3 Style Parliament lens ledgers keyed by StyleLensId."""
    found: Dict[StyleLensId, VirtualPortfolioLedgerSchema] = {}
    for ledger in state.tenant_portfolios.values():
        lid = ledger.lens_id
        if lid in _LENS_DISPLAY_LABELS:
            found[lid] = ledger
    return found


def format_replay_progress_line(
    day_index: int,
    total_days: int,
    trading_day: date,
    state: MultiTenantStateStoreSchema,
) -> str:
    """
    Formats the single-line structured progress telemetry required by NFR-2:
    `[REPLAY 15/63] 2026-10-05 | Sniper: $101,420.50 (4 pos) | Balanced: $100,890.10 (7 pos) | TrendRider: $101,150.00 (6 pos)`
    """
    lenses = _extract_lens_ledgers(state)
    segments: List[str] = []
    for lid in STYLE_LENS_ORDER:
        label = _LENS_DISPLAY_LABELS[lid]
        ledger = lenses.get(lid)
        if ledger is not None:
            segments.append(
                f"{label}: ${ledger.total_equity:,.2f} ({len(ledger.open_positions)} pos)"
            )
        else:
            segments.append(f"{label}: N/A")
    return f"[REPLAY {day_index}/{total_days}] {trading_day.isoformat()} | " + " | ".join(segments)


def _compute_lens_drawdown_pct(equity_points: Sequence[Dict[str, Any]], lens_id: StyleLensId) -> float:
    """Computes peak-to-trough max drawdown percentage (negative or 0.0) for a lens."""
    nav_key = f"{lens_id}_nav"
    peak = INITIAL_GENESIS_EQUITY
    max_dd = 0.0
    for pt in equity_points:
        val = float(pt.get(nav_key) or pt.get("portfolio_nav") or INITIAL_GENESIS_EQUITY)
        if val > peak:
            peak = val
        if peak > 0:
            dd_pct = ((val - peak) / peak) * 100.0
            if dd_pct < max_dd:
                max_dd = dd_pct
    return round(max_dd, 2)


def _compute_lens_sortino(equity_points: Sequence[Dict[str, Any]], lens_id: StyleLensId) -> float:
    """Computes annualized Sortino ratio from daily replay equity curve points."""
    nav_key = f"{lens_id}_nav"
    navs = [
        float(pt.get(nav_key) or pt.get("portfolio_nav") or INITIAL_GENESIS_EQUITY)
        for pt in equity_points
    ]
    if len(navs) < 3:
        return 0.0
    returns = [
        (navs[i] - navs[i - 1]) / navs[i - 1]
        for i in range(1, len(navs))
        if navs[i - 1] > 0
    ]
    if not returns:
        return 0.0
    mean_ret = sum(returns) / len(returns)
    downside = [min(0.0, r) ** 2 for r in returns]
    downside_dev = math.sqrt(sum(downside) / len(downside))
    if downside_dev <= 1e-12:
        return 0.0
    return round((mean_ret / downside_dev) * math.sqrt(252.0), 2)


def _compute_lens_avg_cash_utilization_pct(
    equity_points: Sequence[Dict[str, Any]], lens_id: StyleLensId
) -> Optional[float]:
    """Average % of lens equity parked in idle cash across sessions (None if cash telemetry absent)."""
    nav_key, cash_key = f"{lens_id}_nav", f"{lens_id}_cash"
    ratios = [
        float(pt[cash_key]) / float(pt[nav_key])
        for pt in equity_points
        if pt.get(cash_key) is not None and float(pt.get(nav_key) or 0.0) > 0.0
    ]
    if not ratios:
        return None
    return round((sum(ratios) / len(ratios)) * 100.0, 2)


def build_final_replay_summary_html(
    *,
    epoch_id: str,
    start_date: date,
    end_date: date,
    days_executed: int,
    state: MultiTenantStateStoreSchema,
    equity_points: Sequence[Dict[str, Any]],
) -> str:
    """Renders a consolidated HTML summary report for Telegram dispatch."""
    lenses = _extract_lens_ledgers(state)
    lines: List[str] = [
        f"<b>SIRIX Chronological Historical EOD Replay Complete</b>",
        f"Epoch: <code>{epoch_id}</code>",
        f"Window: <code>{start_date.isoformat()}</code> → <code>{end_date.isoformat()}</code> ({days_executed} NYSE sessions)",
        "",
    ]
    for lid in STYLE_LENS_ORDER:
        label = _LENS_DISPLAY_LABELS[lid]
        ledger = lenses.get(lid)
        if ledger is None:
            continue
        ret_pct = ((ledger.total_equity - INITIAL_GENESIS_EQUITY) / INITIAL_GENESIS_EQUITY) * 100.0
        closed = ledger.closed_trades_audit
        wins = [t for t in closed if t.realized_pnl_dollars > 0]
        win_rate = (len(wins) / len(closed) * 100.0) if closed else 0.0
        r_vals = [
            float(val)
            for t in closed
            for val in (getattr(t, "realized_r_multiple", None),)
            if val is not None
        ]
        exp_r = (sum(r_vals) / len(r_vals)) if r_vals else 0.0
        max_dd = _compute_lens_drawdown_pct(equity_points, lid)
        sortino = _compute_lens_sortino(equity_points, lid)
        lines.append(
            f"<b>{label}</b>: ${ledger.total_equity:,.2f} ({ret_pct:+.2f}%) | "
            f"Open: {len(ledger.open_positions)} | Closed: {len(closed)} "
            f"(WR {win_rate:.1f}%, Exp {exp_r:+.2f}R) | MaxDD {max_dd:.2f}% | Sortino {sortino:.2f}"
        )
    return "\n".join(lines)


def compute_portfolio_scorecard_metrics(
    portfolio_payload: Dict[str, Any],
    equity_points: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Computes standardized quantitative KPIs per Style Parliament lens from a
    persisted `virtual_portfolio.json` dict and `equity_history.json` points list.
    """
    iwm_end = float(equity_points[-1].get("benchmark_iwm_norm", 100.0)) if equity_points else 100.0
    mdy_end = float(equity_points[-1].get("benchmark_mdy_norm", 100.0)) if equity_points else 100.0
    spy_end = float(equity_points[-1].get("benchmark_spy_norm", 100.0)) if equity_points else 100.0
    iwm_return_pct = round(iwm_end - 100.0, 2)
    mdy_return_pct = round(mdy_end - 100.0, 2)
    spy_return_pct = round(spy_end - 100.0, 2)

    portfolios_raw = portfolio_payload.get("tenant_portfolios", {})
    lenses_out: Dict[str, Dict[str, Any]] = {}

    for lid in STYLE_LENS_ORDER:
        ledger = next(
            (v for v in portfolios_raw.values() if isinstance(v, dict) and v.get("lens_id") == lid),
            None,
        )
        if ledger is None:
            continue
        eq = round(float(ledger.get("total_equity", INITIAL_GENESIS_EQUITY)), 2)
        ret_pct = round(((eq - INITIAL_GENESIS_EQUITY) / INITIAL_GENESIS_EQUITY) * 100.0, 2)
        alpha_iwm = round(ret_pct - iwm_return_pct, 2)
        closed = ledger.get("closed_trades_audit", []) or []
        opens = ledger.get("open_positions", {}) or {}
        wins = [t for t in closed if float(t.get("realized_pnl_dollars", 0.0)) > 0.0]
        win_rate = round((len(wins) / len(closed)) * 100.0, 1) if closed else 0.0
        r_vals = [
            float(t["realized_r_multiple"])
            for t in closed
            if t.get("realized_r_multiple") is not None
        ]
        exp_r = round(sum(r_vals) / len(r_vals), 2) if r_vals else 0.0
        gross_win = sum(
            float(t.get("realized_pnl_dollars", 0.0))
            for t in closed
            if float(t.get("realized_pnl_dollars", 0.0)) > 0.0
        )
        gross_loss = abs(
            sum(
                float(t.get("realized_pnl_dollars", 0.0))
                for t in closed
                if float(t.get("realized_pnl_dollars", 0.0)) < 0.0
            )
        )
        profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        max_dd = _compute_lens_drawdown_pct(equity_points, lid)
        sortino = _compute_lens_sortino(equity_points, lid)
        n_sessions = max(1, len(equity_points) - 1)
        ann_ret = (((eq / INITIAL_GENESIS_EQUITY) ** (252.0 / n_sessions)) - 1.0) * 100.0 if eq > 0 else -100.0
        calmar = round(ann_ret / abs(max_dd), 2) if abs(max_dd) > 1e-6 else 0.0
        cash_yield_dollars = round(float(ledger.get("cumulative_cash_yield_dollars", 0.0) or 0.0), 2)
        cash_yield_contrib = round((cash_yield_dollars / INITIAL_GENESIS_EQUITY) * 100.0, 2)

        # Dynamic Drawdown Throttle diagnostics
        scalar_key = f"{lid}_throttle_scalar"
        if ledger.get("days_spent_throttled") is not None:
            days_throttled = int(ledger.get("days_spent_throttled") or 0)
        else:
            days_throttled = sum(
                1
                for pt in equity_points
                if pt.get(scalar_key) is not None and float(pt[scalar_key]) < 1.0
            )
        pct_sessions_throttled = (
            round((days_throttled / float(n_sessions)) * 100.0, 2)
            if len(equity_points) > 1
            else 0.0
        )

        trade_scalars: List[float] = [
            float(t["throttle_risk_scalar"])
            for t in closed
            if isinstance(t, dict) and t.get("throttle_risk_scalar") is not None
        ]
        trade_scalars.extend(
            float(p["throttle_risk_scalar"])
            for p in opens.values()
            if isinstance(p, dict) and p.get("throttle_risk_scalar") is not None
        )
        if trade_scalars:
            avg_risk_scalar: Optional[float] = round(
                sum(trade_scalars) / len(trade_scalars), 4
            )
        else:
            session_scalars = [
                float(pt[scalar_key])
                for pt in equity_points
                if pt.get(scalar_key) is not None
            ]
            avg_risk_scalar = (
                round(sum(session_scalars) / len(session_scalars), 4)
                if session_scalars
                else None
            )

        trade_initial_risks: List[float] = []
        for t in closed:
            if not isinstance(t, dict):
                continue
            explicit_risk = t.get("initial_risk_dollars")
            if explicit_risk is not None and float(explicit_risk) > 0.0:
                trade_initial_risks.append(float(explicit_risk))
            else:
                r_mult = t.get("realized_r_multiple")
                pnl_d = t.get("realized_pnl_dollars")
                if (
                    r_mult is not None
                    and pnl_d is not None
                    and abs(float(r_mult)) >= 0.05
                ):
                    inferred_risk = abs(float(pnl_d) / float(r_mult))
                    if inferred_risk > 0.0:
                        trade_initial_risks.append(inferred_risk)
        for p in opens.values():
            if isinstance(p, dict) and p.get("initial_risk_dollars") is not None:
                val_r = float(p["initial_risk_dollars"])
                if val_r > 0.0:
                    trade_initial_risks.append(val_r)
        avg_initial_risk_dollars = (
            round(sum(trade_initial_risks) / len(trade_initial_risks), 2)
            if trade_initial_risks
            else 0.0
        )
        active_throttle_scalar = round(
            float(ledger.get("active_throttle_scalar", 1.0) or 1.0), 4
        )

        lenses_out[lid] = {
            "final_equity": eq,
            "return_pct": ret_pct,
            "total_return_pct": ret_pct,
            "cash_yield_dollars": cash_yield_dollars,
            "cash_yield_contribution_pct": cash_yield_contrib,
            "trading_only_return_pct": round(ret_pct - cash_yield_contrib, 2),
            "avg_cash_utilization_pct": _compute_lens_avg_cash_utilization_pct(equity_points, lid),
            "alpha_vs_iwm_pct": alpha_iwm,
            "max_drawdown_pct": max_dd,
            "sortino": sortino,
            "calmar": calmar,
            "open_positions": len(opens),
            "closed_trades": len(closed),
            "win_rate_pct": win_rate,
            "expectancy_r": exp_r,
            "profit_factor": profit_factor,
            "days_spent_throttled": days_throttled,
            "pct_sessions_throttled": pct_sessions_throttled,
            "avg_risk_scalar": avg_risk_scalar,
            "avg_initial_risk_dollars": avg_initial_risk_dollars,
            "active_throttle_scalar": active_throttle_scalar,
        }

    return {
        "epoch_id": portfolio_payload.get("epoch_id", "UNKNOWN"),
        "sessions": max(0, len(equity_points) - 1),
        "iwm_return_pct": iwm_return_pct,
        "mdy_return_pct": mdy_return_pct,
        "spy_return_pct": spy_return_pct,
        "lenses": lenses_out,
    }


def build_experiment_scorecard(
    *,
    challenger_payload: Dict[str, Any],
    challenger_equity_points: Sequence[Dict[str, Any]],
    champion_payload: Optional[Dict[str, Any]],
    champion_equity_points: Sequence[Dict[str, Any]],
    start_date: date,
    end_date: date,
) -> Tuple[Dict[str, Any], str]:
    """
    Builds both a machine-readable JSON dict and a Markdown Champion vs. Challenger
    Scorecard comparing every Style Parliament lens against the active Production Champion.
    """
    challenger_metrics = compute_portfolio_scorecard_metrics(
        challenger_payload, challenger_equity_points
    )
    champion_metrics = (
        compute_portfolio_scorecard_metrics(champion_payload, champion_equity_points)
        if champion_payload is not None
        else None
    )

    deltas: Dict[str, Dict[str, float]] = {}
    if champion_metrics is not None:
        for lid in STYLE_LENS_ORDER:
            ch = challenger_metrics["lenses"].get(lid)
            cp = champion_metrics["lenses"].get(lid)
            if ch and cp:
                deltas[lid] = {
                    "return_pct": round(ch["return_pct"] - cp["return_pct"], 2),
                    "max_drawdown_pct": round(ch["max_drawdown_pct"] - cp["max_drawdown_pct"], 2),
                    "sortino": round(ch["sortino"] - cp["sortino"], 2),
                    "calmar": round(ch["calmar"] - cp["calmar"], 2),
                    "expectancy_r": round(ch["expectancy_r"] - cp["expectancy_r"], 2),
                    "closed_trades": int(ch["closed_trades"] - cp["closed_trades"]),
                    "cash_yield_dollars": round(
                        ch.get("cash_yield_dollars", 0.0) - cp.get("cash_yield_dollars", 0.0), 2
                    ),
                    "trading_only_return_pct": round(
                        ch.get("trading_only_return_pct", ch["return_pct"])
                        - cp.get("trading_only_return_pct", cp["return_pct"]),
                        2,
                    ),
                    "pct_sessions_throttled": round(
                        ch.get("pct_sessions_throttled", 0.0)
                        - cp.get("pct_sessions_throttled", 0.0),
                        2,
                    ),
                    "avg_initial_risk_dollars": round(
                        ch.get("avg_initial_risk_dollars", 0.0)
                        - cp.get("avg_initial_risk_dollars", 0.0),
                        2,
                    ),
                }

    scorecard_json = {
        "mode": "EXPERIMENT_SANDBOX",
        "window": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
        "challenger": challenger_metrics,
        "champion": champion_metrics,
        "deltas": deltas,
    }

    lines: List[str] = [
        f"# SIRIX Experiment Scorecard — `{challenger_metrics['epoch_id']}`",
        "",
        f"- **Window:** `{start_date.isoformat()}` → `{end_date.isoformat()}` ({challenger_metrics['sessions']} NYSE sessions)",
        f"- **Benchmarks:** `IWM {challenger_metrics['iwm_return_pct']:+.2f}%` | `MDY {challenger_metrics['mdy_return_pct']:+.2f}%` | `SPY {challenger_metrics['spy_return_pct']:+.2f}%`",
        f"- **Champion Baseline:** `{champion_metrics['epoch_id']}`" if champion_metrics else "- **Champion Baseline:** _Not available (standalone experiment)_",
        "",
        "## Challenger Performance",
        "",
        "| Lens | Final Equity | Return % | Alpha vs IWM | Max DD % | Sortino | Calmar | Closed | Win Rate | Exp R | PF |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for lid in STYLE_LENS_ORDER:
        m = challenger_metrics["lenses"].get(lid)
        if not m:
            continue
        lines.append(
            f"| **{_LENS_DISPLAY_LABELS[lid]}** | ${m['final_equity']:,.2f} | {m['return_pct']:+.2f}% | "
            f"{m['alpha_vs_iwm_pct']:+.2f}% | {m['max_drawdown_pct']:.2f}% | {m['sortino']:.2f} | "
            f"{m['calmar']:.2f} | {m['closed_trades']} | {m['win_rate_pct']:.1f}% | "
            f"{m['expectancy_r']:+.2f}R | {m['profit_factor']:.2f} |"
        )

    lines.extend(
        [
            "",
            "## Dynamic Drawdown Throttle Diagnostics",
            "",
            "| Lens | % Sessions Throttled | Days Throttled | Avg Risk Scalar | Avg Initial Risk $ | Active Scalar |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for lid in STYLE_LENS_ORDER:
        m = challenger_metrics["lenses"].get(lid)
        if not m:
            continue
        avg_sc = m.get("avg_risk_scalar")
        avg_sc_str = f"{avg_sc:.2f}x" if avg_sc is not None else "N/A"
        lines.append(
            f"| **{_LENS_DISPLAY_LABELS[lid]}** | {m['pct_sessions_throttled']:.1f}% | "
            f"{m['days_spent_throttled']} | {avg_sc_str} | "
            f"${m['avg_initial_risk_dollars']:,.2f} | {m['active_throttle_scalar']:.2f}x |"
        )

    lines.extend(
        [
            "",
            "## Return Attribution (Strategy Alpha vs. Cash Yield)",
            "",
            "| Lens | Total Return % | Cash Yield $ | Cash Yield Contribution % | Trading-Only Return % | Avg Idle Cash % |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for lid in STYLE_LENS_ORDER:
        m = challenger_metrics["lenses"].get(lid)
        if not m:
            continue
        util = m.get("avg_cash_utilization_pct")
        lines.append(
            f"| **{_LENS_DISPLAY_LABELS[lid]}** | {m['total_return_pct']:+.2f}% | "
            f"${m['cash_yield_dollars']:,.2f} | {m['cash_yield_contribution_pct']:+.2f}% | "
            f"{m['trading_only_return_pct']:+.2f}% | "
            f"{(f'{util:.1f}%' if util is not None else 'N/A')} |"
        )

    if champion_metrics and deltas:
        lines.extend(
            [
                "",
                f"## Delta vs. Champion (`{champion_metrics['epoch_id']}`)",
                "",
                "| Lens | Δ Return % | Δ Trading-Only % | Δ Cash Yield $ | Δ Max DD % (+ = better) | Δ Sortino | Δ Calmar | % Sessions Throttled | Δ Exp R | Δ Trades |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for lid in STYLE_LENS_ORDER:
            d = deltas.get(lid)
            m = challenger_metrics["lenses"].get(lid)
            if not d or not m:
                continue
            lines.append(
                f"| **{_LENS_DISPLAY_LABELS[lid]}** | {d['return_pct']:+.2f}% | "
                f"{d['trading_only_return_pct']:+.2f}% | ${d['cash_yield_dollars']:+,.2f} | "
                f"{d['max_drawdown_pct']:+.2f}% | {d['sortino']:+.2f} | "
                f"{d['calmar']:+.2f} | {m['pct_sessions_throttled']:.1f}% | "
                f"{d['expectancy_r']:+.2f}R | {d['closed_trades']:+d} |"
            )

    return scorecard_json, "\n".join(lines) + "\n"



def load_champion_baseline_from_dir(
    baseline_dir: Path,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Loads a read-only Champion baseline (`virtual_portfolio.json`, `equity_history.json`) from a directory."""
    payload: Optional[Dict[str, Any]] = None
    points: List[Dict[str, Any]] = []
    for rel in ("virtual_portfolio.json", "state/virtual_portfolio.json"):
        fp = baseline_dir / rel
        if fp.exists():
            payload = json.loads(fp.read_text(encoding="utf-8"))
            break
    for rel in ("state/equity_history.json", "equity_history.json", "state/equity_curve.json", "equity_curve.json"):
        fp = baseline_dir / rel
        if fp.exists():
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw = raw.get("points") or raw.get("equity_history") or raw.get("history") or []
            points = [p for p in raw if isinstance(p, dict)]
            break
    if payload is None:
        logger.warning("Champion baseline dir %s has no virtual_portfolio.json; scorecard will be standalone.", baseline_dir)
    elif "epoch_id" not in payload:
        payload["epoch_id"] = (points[-1].get("epoch_id") if points else None) or baseline_dir.name
    return payload, points


class HistoricalReplayRunner:
    """
    Autonomous Chronological Historical EOD Replay Engine (`historical-replay-v1`).

    Compresses multi-month NYSE EOD execution into a deterministic sequential pass
    with strict point-in-time isolation, pre-replay GCS backup, per-day checkpointing,
    fault-tolerant resume, and consolidated final Telegram reporting.
    """

    def __init__(
        self,
        *,
        settings: Optional[SystemSettings] = None,
        orchestrator: Optional[QuantPipelineOrchestrator] = None,
        gcs_reader: Optional[StatelessGCSStateReader] = None,
        notifier: Optional[TelegramNotifier] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings or get_settings()
        self.orchestrator = orchestrator or QuantPipelineOrchestrator(settings=self.settings)
        bucket_name = (
            os.environ.get("SIRIX_GCS_BUCKET", "").strip()
            or os.environ.get("GCS_BUCKET_NAME", "").strip()
            or None
        )
        self.gcs_reader = gcs_reader or StatelessGCSStateReader(
            settings=self.settings,
            bucket_name=bucket_name,
        )
        self.notifier = notifier or TelegramNotifier(settings=self.settings)
        self.sleep_fn = sleep_fn
        self.data_dir = self.settings.virtual_portfolio_path.parent
        self.state_dir = self.data_dir / "state"
        self.backups_dir = self.data_dir / "backups"

    def _read_existing_portfolio_payload(self) -> Optional[Dict[str, Any]]:
        """Reads existing production virtual_portfolio.json from GCS first, then local disk."""
        try:
            raw_bytes = self.gcs_reader._fetch_raw_bytes("state/virtual_portfolio.json")
            if raw_bytes:
                return json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            logger.debug("GCS pre-replay read skipped/fallback to local: %s", exc)

        for local_candidate in (
            self.state_dir / "virtual_portfolio.json",
            self.settings.virtual_portfolio_path,
        ):
            if local_candidate.is_file():
                try:
                    return json.loads(local_candidate.read_text(encoding="utf-8"))
                except Exception:
                    continue
        return None

    def _read_existing_equity_history(self) -> List[Dict[str, Any]]:
        """Loads persisted equity_history points (for resume_mode) from GCS or local disk."""
        for remote_key in ("state/equity_history.json", "state/equity_curve.json"):
            try:
                raw_bytes = self.gcs_reader._fetch_raw_bytes(remote_key)
                if raw_bytes:
                    parsed = json.loads(raw_bytes.decode("utf-8"))
                    if isinstance(parsed, list):
                        return parsed
                    if isinstance(parsed, dict) and isinstance(parsed.get("points"), list):
                        return list(parsed["points"])
            except Exception:
                continue

        for local_candidate in (
            self.state_dir / "equity_history.json",
            self.state_dir / "equity_curve.json",
            self.data_dir / "equity_curve.json",
        ):
            if local_candidate.is_file():
                try:
                    parsed = json.loads(local_candidate.read_text(encoding="utf-8"))
                    if isinstance(parsed, list):
                        return parsed
                    if isinstance(parsed, dict) and isinstance(parsed.get("points"), list):
                        return list(parsed["points"])
                except Exception:
                    continue
        return []

    def backup_production_state(self) -> Optional[str]:
        """
        Snapshots existing `virtual_portfolio.json` to
        `backups/virtual_portfolio_pre_replay_{utc_timestamp}.json` in GCS & local disk
        before any Genesis reset mutation occurs.
        """
        existing = self._read_existing_portfolio_payload()
        if existing is None:
            logger.info("No existing virtual_portfolio.json found; skipping pre-replay backup snapshot.")
            return None

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        rel_backup_key = f"backups/virtual_portfolio_pre_replay_{ts}.json"
        local_backup_path = self.backups_dir / f"virtual_portfolio_pre_replay_{ts}.json"
        atomic_write_json(local_backup_path, existing)

        try:
            backend = self.gcs_reader.write_json_atomically(
                rel_backup_key,
                existing,
                local_path=local_backup_path,
            )
            logger.info(
                "Pre-replay backup snapshot saved to %s (backend=%s).",
                rel_backup_key,
                backend,
            )
        except Exception as exc:
            logger.warning(
                "GCS backup upload warning (local backup preserved at %s): %s",
                local_backup_path,
                exc,
            )
        return rel_backup_key

    def initialize_genesis_state(
        self,
        *,
        epoch_id: str,
        genesis_date: date,
        initial_equity: float = INITIAL_GENESIS_EQUITY,
        sync_to_gcs: bool = True,
        lens_risk_overrides: Optional[Dict[StyleLensId, float]] = None,
    ) -> MultiTenantStateStoreSchema:
        """
        Initializes clean Genesis shadow portfolios ($100,000 cash, 0 open positions,
        0 closed trades) for all 3 Style Parliament lenses under `epoch_id`.
        """
        if self.settings.index_registry_path.is_file():
            registry = load_index_registry(self.settings.index_registry_path)
        else:
            existing_state = self.orchestrator.state_repo.load_state()
            registry = dict(existing_state.index_registry)

        active_index_ids = [
            idx_id for idx_id, cfg in registry.items() if cfg.is_active
        ] or ["RUT_2000", "SP_400"]

        clean_equity = round(float(initial_equity), 2)
        use_partitioned_live = bool(
            getattr(self.settings, "staging_unified_30_35_35_enabled", False)
        ) and ("LIVE" in str(epoch_id).upper())
        eff_weights = (
            getattr(self.settings, "effective_unified_sleeve_weights", {})
            if use_partitioned_live
            else {}
        )
        genesis_portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}
        for lid in STYLE_LENS_ORDER:
            policy = get_style_policy(
                lid,
                calibrated=bool(
                    getattr(self.settings, "enable_calibrated_style_policies", False)
                ),
            )
            pid = LENS_PORTFOLIO_IDS[lid]
            lens_eq = (
                round(clean_equity * float(eff_weights.get(lid, 0.0)), 2)
                if use_partitioned_live
                else clean_equity
            )
            ledger_kwargs: Dict[str, Any] = {
                "portfolio_id": pid,
                "user_id": DEFAULT_ADMIN_USER_ID,
                "portfolio_name": f"SIRIX {policy.display_name} ({epoch_id})",
                "lens_id": lid,
                "as_of_date": genesis_date,
                "cash_balance": lens_eq,
                "total_equity": lens_eq,
                "max_portfolio_heat_pct": policy.max_portfolio_heat_fraction,
                "max_concurrent_positions": policy.max_open_positions,
                "subscribed_indices": list(active_index_ids),
                "open_positions": {},
                "closed_trades_audit": [],
            }
            if lens_risk_overrides and lid in lens_risk_overrides:
                ledger_kwargs["max_risk_per_trade_pct"] = float(lens_risk_overrides[lid])
            genesis_portfolios[pid] = VirtualPortfolioLedgerSchema(**ledger_kwargs)

        rocket_genesis_payload: Optional[Dict[str, Any]] = None
        if use_partitioned_live:
            rocket_w = float(eff_weights.get("rocket", 0.35))
            rocket_eq = round(clean_equity * rocket_w, 2)
            rocket_genesis_payload = {
                "lens_id": "rocket",
                "as_of_date": genesis_date.isoformat(),
                "epoch_id": epoch_id,
                "params_version": "rocket_v3_staging_35pct",
                "satellite_weight": rocket_w,
                "initial_equity": rocket_eq,
                "cash_balance": rocket_eq,
                "total_equity": rocket_eq,
                "peak_equity": rocket_eq,
                "progressive_state": "PILOT",
                "max_slots": 2,
                "risk_scalar": 0.75,
                "open_positions": {},
                "closed_trades_audit": [],
                "cumulative_cash_yield_dollars": 0.0,
            }

        genesis_state = MultiTenantStateStoreSchema(
            schema_version="1.0.0",
            epoch_id=epoch_id,
            last_updated_utc=datetime.now(timezone.utc),
            index_registry=registry,
            tenant_portfolios=genesis_portfolios,
            rocket=rocket_genesis_payload,
        )

        self.orchestrator.state_repo.save_state(genesis_state)
        vp_dict = json.loads(genesis_state.model_dump_json())
        atomic_write_json(self.data_dir / "virtual_portfolio.json", vp_dict)
        atomic_write_json(self.state_dir / "virtual_portfolio.json", vp_dict)

        genesis_point = {
            "date": genesis_date.isoformat(),
            "raw_portfolio_value": clean_equity,
            "portfolio_nav": clean_equity,
            "sniper_nav": round(clean_equity * float(eff_weights.get("sniper", 0.0)), 2) if use_partitioned_live else clean_equity,
            "balanced_nav": round(clean_equity * float(eff_weights.get("balanced", 0.30)), 2) if use_partitioned_live else clean_equity,
            "trend_rider_nav": round(clean_equity * float(eff_weights.get("trend_rider", 0.35)), 2) if use_partitioned_live else clean_equity,
            "rocket_nav": round(clean_equity * float(eff_weights.get("rocket", 0.35)), 2) if use_partitioned_live else 0.0,
            "sniper_return_pct": 0.0,
            "balanced_return_pct": 0.0,
            "trend_rider_return_pct": 0.0,
            "rocket_return_pct": 0.0,
            "benchmark_iwm_norm": 100.0,
            "benchmark_mdy_norm": 100.0,
            "epoch_id": epoch_id,
        }
        self._persist_equity_history([genesis_point], sync_to_gcs=sync_to_gcs)
        logger.info(
            "Initialized clean Genesis state for epoch='%s' (genesis_date=%s, equity=$%.2f per lens).",
            epoch_id,
            genesis_date.isoformat(),
            clean_equity,
        )
        return genesis_state

    def _get_benchmark_close(self, ticker: str, as_of_date: date) -> Optional[float]:
        """Reads point-in-time close price for a benchmark ticker on or before `as_of_date`."""
        try:
            df = self.orchestrator.market_repo.load_ohlcv(
                ticker,
                lookback_days=10,
                as_of_date=as_of_date,
            )
            if df is not None and not df.empty:
                for col in ("Close", "close", "Adj Close", "adj_close"):
                    if col in df.columns:
                        return float(df[col].iloc[-1])
        except Exception:
            return None
        return None

    def _upsert_equity_point(
        self,
        equity_points: List[Dict[str, Any]],
        *,
        trading_day: date,
        epoch_id: str,
        state: MultiTenantStateStoreSchema,
        iwm_base: Optional[float],
        mdy_base: Optional[float],
        spy_base: Optional[float] = None,
    ) -> None:
        """Appends or updates the daily multi-lens equity & benchmark point."""
        lenses = _extract_lens_ledgers(state)
        sniper_nav = round(
            float(lenses["sniper"].total_equity if "sniper" in lenses else INITIAL_GENESIS_EQUITY),
            2,
        )
        balanced_nav = round(
            float(lenses["balanced"].total_equity if "balanced" in lenses else INITIAL_GENESIS_EQUITY),
            2,
        )
        trend_nav = round(
            float(
                lenses["trend_rider"].total_equity
                if "trend_rider" in lenses
                else INITIAL_GENESIS_EQUITY
            ),
            2,
        )

        iwm_close = self._get_benchmark_close("IWM", trading_day)
        mdy_close = self._get_benchmark_close("MDY", trading_day)
        spy_close = self._get_benchmark_close("SPY", trading_day)
        iwm_norm = (
            round((iwm_close / iwm_base) * 100.0, 2)
            if (iwm_close and iwm_base and iwm_base > 0)
            else 100.0
        )
        mdy_norm = (
            round((mdy_close / mdy_base) * 100.0, 2)
            if (mdy_close and mdy_base and mdy_base > 0)
            else 100.0
        )
        spy_norm = (
            round((spy_close / spy_base) * 100.0, 2)
            if (spy_close and spy_base and spy_base > 0)
            else 100.0
        )

        point: Dict[str, Any] = {
            "date": trading_day.isoformat(),
            "raw_portfolio_value": balanced_nav,
            "portfolio_nav": balanced_nav,
            "sniper_nav": sniper_nav,
            "balanced_nav": balanced_nav,
            "trend_rider_nav": trend_nav,
            "sniper_return_pct": round(
                ((sniper_nav - INITIAL_GENESIS_EQUITY) / INITIAL_GENESIS_EQUITY) * 100.0, 4
            ),
            "balanced_return_pct": round(
                ((balanced_nav - INITIAL_GENESIS_EQUITY) / INITIAL_GENESIS_EQUITY) * 100.0, 4
            ),
            "trend_rider_return_pct": round(
                ((trend_nav - INITIAL_GENESIS_EQUITY) / INITIAL_GENESIS_EQUITY) * 100.0, 4
            ),
            "benchmark_iwm_norm": iwm_norm,
            "benchmark_mdy_norm": mdy_norm,
            "benchmark_spy_norm": spy_norm,
            "epoch_id": epoch_id,
        }
        # Cash Yield Stacking & Drawdown Throttle telemetry per lens
        for lid, ledger in lenses.items():
            point[f"{lid}_cash"] = round(float(ledger.cash_balance), 2)
            point[f"{lid}_cash_yield_cum"] = round(
                float(getattr(ledger, "cumulative_cash_yield_dollars", 0.0) or 0.0), 2
            )
            point[f"{lid}_throttle_scalar"] = round(
                float(getattr(ledger, "active_throttle_scalar", 1.0) or 1.0), 4
            )

        day_str = trading_day.isoformat()
        for idx, existing in enumerate(equity_points):
            if str(existing.get("date", ""))[:10] == day_str:
                equity_points[idx] = point
                return
        equity_points.append(point)
        equity_points.sort(key=lambda item: str(item.get("date", "")))

    def _build_next_day_open_index(
        self,
        trading_days: Sequence[date],
        tickers: Sequence[str],
    ) -> Dict[date, Dict[str, float]]:
        """
        Builds a compact in-memory `{trading_day -> {ticker -> Open}}` lookup table
        in a single pass over the Parquet cache (1 file open per ticker instead of
        `N_days * N_tickers` reads). Used strictly for fill pricing of already-approved
        EOD orders under `execution_fill_mode="next_day_open"` (zero look-ahead into
        signal generation).
        """
        import pandas as pd

        if not trading_days or not tickers:
            return {}

        start_d = min(trading_days)
        end_d = max(trading_days)
        wanted_dates = set(trading_days)
        lookback_bars = max(len(trading_days) + 30, 60)
        open_by_date: Dict[date, Dict[str, float]] = {}

        for sym in tickers:
            clean_sym = str(sym).strip().upper()
            if not clean_sym:
                continue
            try:
                df = self.orchestrator.market_repo.load_ohlcv(
                    clean_sym,
                    lookback_days=lookback_bars,
                    as_of_date=end_d,
                )
                if df is None or df.empty or "Open" not in df.columns:
                    continue
                open_series = df["Open"]
                for ts, raw_val in open_series.items():
                    bar_d = pd.Timestamp(ts).date()
                    if bar_d < start_d or bar_d > end_d or bar_d not in wanted_dates:
                        continue
                    val = float(raw_val)
                    if val > 0.0 and not pd.isna(val):
                        open_by_date.setdefault(bar_d, {})[clean_sym] = round(val, 4)
            except Exception:
                continue

        logger.info(
            "Built one-shot Next-Day Open fill index across %d trading day(s) and %d ticker(s).",
            len(open_by_date),
            len(tickers),
        )
        return open_by_date

    def _get_next_day_open_map(
        self,
        next_trading_day: date,
        tickers: List[str],
    ) -> Dict[str, float]:
        """
        Reads the next trading day's Open price from the local Parquet cache for
        realistic EOD -> Next-Day Open fill pricing in historical replay.
        Never used for signal generation (strictly fill pricing of approved orders).
        """
        return self._build_next_day_open_index([next_trading_day], tickers).get(
            next_trading_day, {}
        )

    def _persist_equity_history(
        self,
        equity_points: List[Dict[str, Any]],
        *,
        sync_to_gcs: bool = True,
    ) -> None:
        """Writes equity_history.json and equity_curve.json locally and optionally to GCS."""
        payload = {"points": equity_points}
        atomic_write_json(self.data_dir / "equity_curve.json", payload)
        atomic_write_json(self.state_dir / "equity_curve.json", payload)
        atomic_write_json(self.state_dir / "equity_history.json", payload)

        if not sync_to_gcs:
            return

        try:
            self.gcs_reader.write_json_atomically(
                "state/equity_history.json",
                payload,
                local_path=self.state_dir / "equity_history.json",
            )
            self.gcs_reader.write_json_atomically(
                "state/equity_curve.json",
                payload,
                local_path=self.state_dir / "equity_curve.json",
            )
        except Exception as exc:
            logger.debug("GCS equity history checkpoint warning: %s", exc)

    def _persist_checkpoint(
        self,
        *,
        state: MultiTenantStateStoreSchema,
        epoch_id: str,
        trading_day: date,
        equity_points: List[Dict[str, Any]],
        cycle_result: Dict[str, Any],
        sync_to_gcs: bool = True,
    ) -> None:
        """
        Stamps `epoch_id` on state, updates heartbeat with `run_type=EOD`, and persists
        virtual_portfolio, equity_history, equity_curve, and heartbeat atomically to disk
        (and to GCS when `sync_to_gcs=True`).
        """
        if state.epoch_id != epoch_id:
            state = state.model_copy(update={"epoch_id": epoch_id})
            self.orchestrator.state_repo.save_state(state)

        vp_dict = json.loads(state.model_dump_json())
        atomic_write_json(self.data_dir / "virtual_portfolio.json", vp_dict)
        atomic_write_json(self.state_dir / "virtual_portfolio.json", vp_dict)

        self._persist_equity_history(equity_points, sync_to_gcs=sync_to_gcs)

        lenses = _extract_lens_ledgers(state)
        balanced = lenses.get("balanced")
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        telemetry_payload: Dict[str, Any] = {
            "last_successful_eod_timestamp": now_iso,
            "last_updated_utc": now_iso,
            "eod_status": "HEALTHY",
            "epoch_id": epoch_id,
            "run_type": HEARTBEAT_RUN_TYPE_EOD,
            "trading_date": trading_day.isoformat(),
            "last_trading_date_processed": trading_day.isoformat(),
            "active_data_provider": str(cycle_result.get("active_data_provider", "alpaca")),
            "open_positions_count": sum(len(l.open_positions) for l in lenses.values()),
            "total_equity": round(
                float(balanced.total_equity if balanced is not None else INITIAL_GENESIS_EQUITY),
                2,
            ),
            "evaluated_count": int(cycle_result.get("evaluated_count", 0) or 0),
            "passed_tests_count": int(cycle_result.get("passed_tests_count", 0) or 0),
            "final_stage_count": int(cycle_result.get("final_stage_count", 0) or 0),
            "opened_count": int(cycle_result.get("opened_count", 0) or 0),
            "closed_count": int(cycle_result.get("closed_count", 0) or 0),
        }
        atomic_write_json(self.data_dir / "eod_heartbeat.json", telemetry_payload)
        atomic_write_json(self.state_dir / "eod_heartbeat.json", telemetry_payload)
        atomic_write_json(self.data_dir / "eod_telemetry.json", telemetry_payload)
        atomic_write_json(self.state_dir / "eod_telemetry.json", telemetry_payload)

        if not sync_to_gcs:
            return

        try:
            self.gcs_reader.write_json_atomically(
                "state/virtual_portfolio.json",
                vp_dict,
                local_path=self.state_dir / "virtual_portfolio.json",
            )
            self.gcs_reader.write_json_atomically(
                "state/eod_heartbeat.json",
                telemetry_payload,
                local_path=self.state_dir / "eod_heartbeat.json",
            )
            self.gcs_reader.write_json_atomically(
                "state/eod_telemetry.json",
                telemetry_payload,
                local_path=self.state_dir / "eod_telemetry.json",
            )
        except Exception as exc:
            logger.warning("GCS checkpoint sync warning on %s: %s", trading_day.isoformat(), exc)

    def _prewarm_ohlcv_window(
        self,
        end_date: date,
        start_date: Optional[date] = None,
    ) -> Optional[Dict[str, List[str]]]:
        """
        Pre-warms the local Parquet OHLCV cache once through `end_date` so subsequent
        replay days slice strictly point-in-time (`date <= trading_day`) from Parquet
        with zero redundant upstream HTTP calls and zero look-ahead bias.

        Fast-path: if the restored Parquet cache already has >= 90% of `active_universe.json`
        constituents and core benchmarks (`IWM`, `MDY`) settled through `>= end_date`
        (and covering `<= start_date` when specified), skip upstream network ingestion.
        """
        try:
            cached_universe = self.orchestrator.ingestion_pipeline._load_active_universe_cache()
        except Exception:
            cached_universe = None

        if cached_universe:
            cached_universe = dict(cached_universe)
            try:
                idx_reg = self.orchestrator.state_repo.load_index_registry()
                for idx_id, cfg in idx_reg.items():
                    if (
                        cfg.is_active
                        and getattr(cfg, "is_asset_class_whitelist", False)
                        and cfg.static_tickers
                    ):
                        cached_universe[idx_id] = list(cfg.static_tickers)
            except Exception:
                pass

            all_tickers = sorted(
                {
                    str(t).strip().upper()
                    for bucket in cached_universe.values()
                    for t in bucket
                    if str(t).strip()
                }
            )
            if all_tickers:
                bench_ready = all(
                    (self.orchestrator.market_repo.get_latest_cached_date(b) or date.min) >= end_date
                    for b in ("IWM", "MDY")
                )
                depth_ready = True
                if bench_ready and start_date is not None:
                    for b in ("IWM", "MDY"):
                        try:
                            bdf = self.orchestrator.market_repo.load_ohlcv(
                                b,
                                lookback_days=3500,
                                as_of_date=end_date,
                            )
                            if bdf is None or bdf.empty:
                                depth_ready = False
                                break
                            earliest = bdf.index.min().date()
                            if earliest > start_date:
                                depth_ready = False
                                break
                        except Exception:
                            depth_ready = True
                settled = sum(
                    1
                    for t in all_tickers
                    if (self.orchestrator.market_repo.get_latest_cached_date(t) or date.min) >= end_date
                )
                coverage = settled / float(len(all_tickers))
                if bench_ready and depth_ready and coverage >= 0.90:
                    logger.info(
                        "Parquet cache already warm through %s (coverage=%.1f%%, %d/%d tickers + IWM/MDY); "
                        "skipping upstream network ingestion.",
                        end_date.isoformat(),
                        coverage * 100.0,
                        settled,
                        len(all_tickers),
                    )
                    self._ensure_spy_benchmark_cached(start_date=start_date, end_date=end_date)
                    return cached_universe

        logger.info(
            "Pre-warming OHLCV Parquet cache once through end_date=%s for point-in-time replay...",
            end_date.isoformat(),
        )
        is_historical_past = end_date < (date.today() - timedelta(days=30))
        min_cov = 0.80 if is_historical_past else None

        def _invoke_ingest() -> Optional[Dict[str, List[str]]]:
            if min_cov is not None:
                try:
                    return self.orchestrator.run_ingest_stage(
                        as_of_date=end_date,
                        retry_attempts=2,
                        retry_backoff_sec=30,
                        min_settlement_coverage=min_cov,
                    )
                except TypeError:
                    pass
            return self.orchestrator.run_ingest_stage(
                as_of_date=end_date,
                retry_attempts=2,
                retry_backoff_sec=30,
            )

        universe_result = execute_with_rate_limit_retry(
            _invoke_ingest,
            sleep_fn=self.sleep_fn,
        )
        self._ensure_spy_benchmark_cached(start_date=start_date, end_date=end_date)
        return universe_result

    def _ensure_spy_benchmark_cached(
        self,
        *,
        start_date: Optional[date],
        end_date: date,
    ) -> None:
        """Best-effort hydration of SPY OHLCV so replay scorecards always report real SPY return."""
        try:
            latest_spy = self.orchestrator.market_repo.get_latest_cached_date("SPY")
            needs_spy = latest_spy is None or latest_spy < end_date
            if not needs_spy and start_date is not None:
                sdf = self.orchestrator.market_repo.load_ohlcv(
                    "SPY", lookback_days=3500, as_of_date=end_date
                )
                if sdf is None or sdf.empty or sdf.index.min().date() > start_date:
                    needs_spy = True
            if not needs_spy:
                return
            candidates = [
                getattr(getattr(self.orchestrator, "ingestion_pipeline", None), "provider", None),
                getattr(self.orchestrator, "provider", None),
                getattr(self.orchestrator, "data_provider", None),
            ]
            provider = next(
                (p for p in candidates if p is not None and hasattr(p, "fetch_daily_ohlcv_batch")),
                None,
            )
            if provider is None:
                logger.warning("SPY benchmark hydration skipped: no provider with fetch_daily_ohlcv_batch found.")
                return
            fetch_start = (
                (start_date - timedelta(days=30))
                if start_date is not None
                else (end_date - timedelta(days=750))
            )
            frames = provider.fetch_daily_ohlcv_batch(
                tickers=["SPY"], start_date=fetch_start, end_date=end_date
            )
            spy_df = frames.get("SPY") if isinstance(frames, dict) else None
            if spy_df is not None and not spy_df.empty:
                self.orchestrator.market_repo.save_ohlcv("SPY", spy_df)
                logger.info(
                    "Hydrated SPY benchmark OHLCV (%d bars through %s).",
                    len(spy_df),
                    end_date.isoformat(),
                )
        except Exception as exc:
            logger.warning("Optional SPY benchmark hydration warning: %s", exc)

    def run_replay(
        self,
        *,
        start_date: date,
        end_date: date,
        epoch_id: str = DEFAULT_EPOCH_ID,
        confirm_overwrite: bool = False,
        resume_mode: bool = False,
        send_final_telegram_summary: bool = True,
        inter_day_sleep_sec: float = DEFAULT_INTER_DAY_SLEEP_SEC,
        prewarm_cache: bool = True,
        experiment_mode: bool = False,
        experiment_output_dir: Optional[Path] = None,
        execution_fill_mode: str = "next_day_open",
        apply_execution_slippage: bool = True,
        champion_baseline_dir: Optional[Path] = None,
        max_days_per_run: Optional[int] = None,
        lens_risk_overrides: Optional[Dict[StyleLensId, float]] = None,
    ) -> Dict[str, Any]:
        """
        Executes the full chronological historical EOD replay from `start_date` to `end_date`.

        `champion_baseline_dir` (optional, experiment_mode only): directory holding a prior
        experiment's `virtual_portfolio.json` + `equity_history.json` (e.g. the
        `EPOCH_CHAINED_2021_2026` artifact) used as the A/B Champion instead of production state.

        When `experiment_mode=True` (Champion vs. Challenger sandbox):
        - `confirm_overwrite` is NOT required because active production state is never mutated.
        - All state writes are isolated under `experiment_output_dir` (default: `data/experiments/{epoch_id}`).
        - Zero GCS writes, zero pre-replay backup overwrites, and zero Cloud Run cache invalidations.
        - Emits `scorecard.json` and `scorecard.md` comparing Challenger vs. active Champion baseline.
        """
        if not experiment_mode and not confirm_overwrite:
            raise ReplaySafetyInterlockError(
                "REPLAY_ABORTED: confirm_overwrite must be explicitly set to True "
                "before mutating active portfolio state."
            )

        fill_mode = str(execution_fill_mode or "next_day_open").strip().lower()
        if fill_mode not in ("next_day_open", "same_day_close"):
            raise ValueError(
                f"Invalid execution_fill_mode '{execution_fill_mode}'. "
                "Expected 'next_day_open' or 'same_day_close'."
            )
        if hasattr(self.orchestrator, "settings"):
            object.__setattr__(self.orchestrator.settings, "execution_fill_mode", fill_mode)
            object.__setattr__(
                self.orchestrator.settings,
                "apply_execution_slippage",
                bool(apply_execution_slippage),
            )

        trading_days = resolve_nyse_trading_days(start_date, end_date)
        if not trading_days:
            raise ValueError(
                f"No valid NYSE trading days found between {start_date.isoformat()} "
                f"and {end_date.isoformat()}."
            )

        if hasattr(self.orchestrator, "settings"):
            backtest_lb = int(
                getattr(self.orchestrator.settings, "backtest_lookback_days", 500) or 500
            )
            required_parquet_bars = min(3500, len(trading_days) + backtest_lb + 40)
            current_max = int(
                getattr(
                    self.orchestrator.settings,
                    "effective_parquet_max_bars",
                    backtest_lb,
                )
            )
            if required_parquet_bars > current_max:
                object.__setattr__(
                    self.orchestrator.settings,
                    "parquet_max_bars",
                    required_parquet_bars,
                )
                logger.info(
                    "Auto-expanded parquet_max_bars=%d (replay_days=%d + lookback=%d + buffer) "
                    "while keeping rolling backtest_lookback_days=%d.",
                    required_parquet_bars,
                    len(trading_days),
                    backtest_lb,
                    backtest_lb,
                )

        # Snapshot Champion baseline read-only BEFORE redirecting data_dir in experiment_mode
        champion_payload: Optional[Dict[str, Any]] = None
        champion_equity_points: List[Dict[str, Any]] = []
        if experiment_mode:
            if champion_baseline_dir is not None:
                champion_payload, champion_equity_points = load_champion_baseline_from_dir(
                    Path(champion_baseline_dir)
                )
            else:
                champion_payload = self._read_existing_portfolio_payload()
                champion_equity_points = self._read_existing_equity_history()
            exp_root = (
                Path(experiment_output_dir)
                if experiment_output_dir is not None
                else (self.data_dir / "experiments" / epoch_id)
            )
            exp_root.mkdir(parents=True, exist_ok=True)
            self.data_dir = exp_root
            self.state_dir = exp_root / "state"
            self.state_dir.mkdir(parents=True, exist_ok=True)
            cloud_exporter = getattr(self.orchestrator, "cloud_exporter", None)
            if cloud_exporter is not None and getattr(cloud_exporter, "storage", None) is not None:
                cloud_exporter.storage.local_data_dir = exp_root
                cloud_exporter.storage.gcs_bucket_name = ""

        sync_to_gcs = not experiment_mode
        backup_key: Optional[str] = None
        equity_points: List[Dict[str, Any]] = []
        remaining_days = list(trading_days)

        if resume_mode:
            existing_payload = self._read_existing_portfolio_payload()
            if existing_payload is None:
                raise RuntimeError(
                    "REPLAY_RESUME_FAILED: resume_mode=True requested but no existing "
                    "virtual_portfolio.json found in GCS or local storage."
                )
            atomic_write_json(self.data_dir / "virtual_portfolio.json", existing_payload)
            atomic_write_json(self.state_dir / "virtual_portfolio.json", existing_payload)
            resumed_state = self.orchestrator.state_repo.load_state()
            lenses = _extract_lens_ledgers(resumed_state)
            last_completed = max(
                (l.as_of_date for l in lenses.values()),
                default=start_date - timedelta(days=1),
            )
            remaining_days = [d for d in trading_days if d > last_completed]
            equity_points = self._read_existing_equity_history()
            logger.info(
                "Resume mode active: last_completed=%s, %d/%d trading days remaining.",
                last_completed.isoformat(),
                len(remaining_days),
                len(trading_days),
            )
        else:
            if not experiment_mode:
                backup_key = self.backup_production_state()
            genesis_anchor = trading_days[0] - timedelta(days=1)
            self.initialize_genesis_state(
                epoch_id=epoch_id,
                genesis_date=genesis_anchor,
                sync_to_gcs=sync_to_gcs,
                lens_risk_overrides=lens_risk_overrides,
            )
            equity_points = [
                {
                    "date": genesis_anchor.isoformat(),
                    "raw_portfolio_value": INITIAL_GENESIS_EQUITY,
                    "portfolio_nav": INITIAL_GENESIS_EQUITY,
                    "sniper_nav": INITIAL_GENESIS_EQUITY,
                    "balanced_nav": INITIAL_GENESIS_EQUITY,
                    "trend_rider_nav": INITIAL_GENESIS_EQUITY,
                    "sniper_return_pct": 0.0,
                    "balanced_return_pct": 0.0,
                    "trend_rider_return_pct": 0.0,
                    "benchmark_iwm_norm": 100.0,
                    "benchmark_mdy_norm": 100.0,
                    "benchmark_spy_norm": 100.0,
                    "epoch_id": epoch_id,
                }
            ]

        preloaded_universe: Optional[Dict[str, List[str]]] = None
        if prewarm_cache and remaining_days:
            preloaded_universe = self._prewarm_ohlcv_window(
                end_date=trading_days[-1],
                start_date=trading_days[0],
            )

        cash_yield_source: Optional[str] = None
        if bool(getattr(getattr(self.orchestrator, "settings", None), "enable_cash_yield", False)):
            o_settings = self.orchestrator.settings
            rate_provider = RiskFreeRateProvider.load(
                start_date=trading_days[0],
                end_date=trading_days[-1],
                default_annual_yield_decimal=float(
                    getattr(o_settings, "default_cash_yield_annual_pct", 0.0)
                ) / 100.0,
                cache_path=Path(
                    getattr(o_settings, "cash_yield_rate_cache_path", "data/reference/irx_daily.csv")
                ),
            )
            self.orchestrator.cash_yield_rate_provider = rate_provider
            cash_yield_source = rate_provider.source
            logger.info(
                "Cash Yield Stacking ENABLED (source=%s, expense_ratio=%.4f, first-session PIT yield=%.4f).",
                rate_provider.source,
                float(getattr(o_settings, "sgov_expense_ratio_annual", 0.0009)),
                rate_provider.get_point_in_time_yield(trading_days[0]),
            )

        iwm_base = self._get_benchmark_close("IWM", trading_days[0])
        mdy_base = self._get_benchmark_close("MDY", trading_days[0])
        spy_base = self._get_benchmark_close("SPY", trading_days[0])

        universe_tickers: List[str] = sorted(
            {
                t
                for syms in (preloaded_universe or {}).values()
                for t in syms
                if isinstance(t, str) and t.strip()
            }
        )

        # Build O(1) Next-Day Open fill index ONCE across all tickers (~250x fewer Parquet reads)
        next_day_open_index: Dict[date, Dict[str, float]] = {}
        if fill_mode == "next_day_open" and len(remaining_days) > 1 and universe_tickers:
            next_day_open_index = self._build_next_day_open_index(
                trading_days=remaining_days[1:],
                tickers=universe_tickers,
            )

        total_days = len(trading_days)
        completed_before = total_days - len(remaining_days)
        days_executed = 0
        latest_state = self.orchestrator.state_repo.load_state()

        paused_at_checkpoint = False
        for offset, trading_day in enumerate(remaining_days, start=1):
            day_index = completed_before + offset
            is_final_day = offset == len(remaining_days)
            is_batch_stop = (
                max_days_per_run is not None
                and max_days_per_run > 0
                and offset >= max_days_per_run
                and not is_final_day
            )
            use_fast_intermediate = bool(
                experiment_mode and prewarm_cache and not is_final_day and not is_batch_stop
            )
            next_day_open_map: Optional[Dict[str, float]] = None
            if fill_mode == "next_day_open" and not is_final_day:
                next_trading_day = remaining_days[offset]
                next_day_open_map = next_day_open_index.get(next_trading_day)

            def _run_day(
                d: date = trading_day,
                fill_map: Optional[Dict[str, float]] = next_day_open_map,
                fast_step: bool = use_fast_intermediate,
            ) -> Any:
                kwargs: Dict[str, Any] = {
                    "as_of_date": d,
                    "retry_attempts": 2,
                    "retry_backoff_sec": 30,
                    "skip_telegram": True,
                    "skip_ingestion": prewarm_cache,
                    "preloaded_constituents_map": preloaded_universe,
                }
                if fast_step:
                    kwargs["fast_intermediate_replay"] = True
                if fill_map is not None:
                    kwargs["entry_price_override_map"] = fill_map
                if apply_execution_slippage:
                    kwargs["apply_slippage"] = True
                try:
                    return self.orchestrator.run_daily_cycle(**kwargs)
                except TypeError:
                    # Fallback for test fakes with minimal run_daily_cycle signature
                    kwargs.pop("fast_intermediate_replay", None)
                    try:
                        return self.orchestrator.run_daily_cycle(**kwargs)
                    except TypeError:
                        kwargs.pop("entry_price_override_map", None)
                        kwargs.pop("apply_slippage", None)
                        return self.orchestrator.run_daily_cycle(**kwargs)

            cycle_result = execute_with_rate_limit_retry(
                _run_day,
                sleep_fn=self.sleep_fn,
            )

            latest_state = self.orchestrator.state_repo.load_state()
            if iwm_base is None:
                iwm_base = self._get_benchmark_close("IWM", trading_day)
            if mdy_base is None:
                mdy_base = self._get_benchmark_close("MDY", trading_day)
            if spy_base is None:
                spy_base = self._get_benchmark_close("SPY", trading_day)

            self._upsert_equity_point(
                equity_points,
                trading_day=trading_day,
                epoch_id=epoch_id,
                state=latest_state,
                iwm_base=iwm_base,
                mdy_base=mdy_base,
                spy_base=spy_base,
            )
            should_checkpoint = (not use_fast_intermediate) or (offset % 150 == 0)
            if should_checkpoint:
                if use_fast_intermediate:
                    self.orchestrator.state_repo.save_state(latest_state)
                self._persist_checkpoint(
                    state=latest_state,
                    epoch_id=epoch_id,
                    trading_day=trading_day,
                    equity_points=equity_points,
                    cycle_result=cycle_result if isinstance(cycle_result, dict) else {},
                    sync_to_gcs=sync_to_gcs,
                )

            if should_checkpoint or not experiment_mode or offset % 50 == 0:
                progress_line = format_replay_progress_line(
                    day_index=day_index,
                    total_days=total_days,
                    trading_day=trading_day,
                    state=latest_state,
                )
                print(progress_line, flush=True)
                logger.info(progress_line)

            days_executed += 1
            if not use_fast_intermediate or offset % 150 == 0:
                gc.collect()

            if is_batch_stop:
                paused_at_checkpoint = True
                logger.info(
                    "Reached max_days_per_run=%d at %s (%d/%d days); clean checkpoint flushed for resume.",
                    max_days_per_run,
                    trading_day.isoformat(),
                    day_index,
                    total_days,
                )
                break

            if inter_day_sleep_sec > 0 and not is_final_day:
                self.sleep_fn(inter_day_sleep_sec)

        if paused_at_checkpoint:
            return {
                "status": "PAUSED_CHECKPOINT",
                "mode": "EXPERIMENT_SANDBOX" if experiment_mode else "PRODUCTION_CUTOVER",
                "epoch_id": epoch_id,
                "start_date": trading_days[0].isoformat(),
                "end_date": trading_days[-1].isoformat(),
                "total_trading_days": total_days,
                "days_executed": days_executed,
                "days_completed_total": completed_before + days_executed,
                "resume_mode": resume_mode,
                "experiment_mode": experiment_mode,
                "equity_points_count": len(equity_points),
            }

        scorecard_json_path: Optional[str] = None
        scorecard_md_path: Optional[str] = None
        if experiment_mode:
            challenger_payload = json.loads(latest_state.model_dump_json())
            challenger_payload["epoch_id"] = epoch_id
            sc_json, sc_md = build_experiment_scorecard(
                challenger_payload=challenger_payload,
                challenger_equity_points=equity_points,
                champion_payload=champion_payload,
                champion_equity_points=champion_equity_points,
                start_date=trading_days[0],
                end_date=trading_days[-1],
            )
            sc_json_file = self.data_dir / "scorecard.json"
            sc_md_file = self.data_dir / "scorecard.md"
            atomic_write_json(sc_json_file, sc_json)
            sc_md_file.write_text(sc_md, encoding="utf-8")
            scorecard_json_path = str(sc_json_file)
            scorecard_md_path = str(sc_md_file)
            print("\n" + sc_md, flush=True)

        telegram_sent = False
        if send_final_telegram_summary and not experiment_mode:
            summary_html = build_final_replay_summary_html(
                epoch_id=epoch_id,
                start_date=trading_days[0],
                end_date=trading_days[-1],
                days_executed=days_executed,
                state=latest_state,
                equity_points=equity_points,
            )
            try:
                telegram_sent = bool(self.notifier.send_html_message(summary_html))
            except Exception as exc:
                logger.warning("Final replay Telegram summary dispatch warning: %s", exc)

        if not experiment_mode:
            try:
                self.orchestrator.trigger_cloud_run_cache_invalidation(strict=False)
            except Exception as exc:
                logger.debug("Cloud Run cache invalidation skipped: %s", exc)

        return {
            "status": "COMPLETED",
            "mode": "EXPERIMENT_SANDBOX" if experiment_mode else "PRODUCTION_CUTOVER",
            "epoch_id": epoch_id,
            "start_date": trading_days[0].isoformat(),
            "end_date": trading_days[-1].isoformat(),
            "total_trading_days": total_days,
            "days_executed": days_executed,
            "resume_mode": resume_mode,
            "experiment_mode": experiment_mode,
            "execution_fill_mode": fill_mode,
            "apply_execution_slippage": bool(apply_execution_slippage),
            "enable_cash_yield": cash_yield_source is not None,
            "cash_yield_rate_source": cash_yield_source,
            "throttle_mode": str(
                getattr(getattr(self.orchestrator, "settings", None), "throttle_mode", "LEGACY_HWM")
            ),
            "rolling_peak_lookback_bars": int(
                getattr(getattr(self.orchestrator, "settings", None), "rolling_peak_lookback_bars", 60)
            ),
            "enable_recovery_release": bool(
                getattr(getattr(self.orchestrator, "settings", None), "enable_recovery_release", False)
            ),
            "recovery_trade_window": int(
                getattr(getattr(self.orchestrator, "settings", None), "recovery_trade_window", 15)
            ),
            "backup_key": backup_key,
            "telegram_summary_sent": telegram_sent,
            "equity_points_count": len(equity_points),
            "scorecard_json_path": scorecard_json_path,
            "scorecard_md_path": scorecard_md_path,
        }

    def _resolve_rocket_nasdaq_tickers(self) -> List[str]:
        """
        Resolves the Nasdaq-100 / High-Liquidity Nasdaq constituent universe for
        the PRD E.3 Rocket staging arm. Checks `config/index_registry.json` (for
        `NASDAQ_100` / `NDX` static_tickers) and `config/constituents/{NDX,NASDAQ_100}.csv`,
        then uses the curated `ROCKET_NASDAQ_100_UNIVERSE`. Never falls back to
        `RUT_2000` or `SP_400`.
        """
        index_registry_path = Path(
            getattr(self.settings, "index_registry_path", Path("config/index_registry.json"))
        )
        config_dir = index_registry_path.parent

        if index_registry_path.is_file():
            try:
                raw_reg = json.loads(index_registry_path.read_text(encoding="utf-8"))
                if isinstance(raw_reg, dict):
                    for key in ("NASDAQ_100", "NDX", "QQQ_100"):
                        entry = raw_reg.get(key)
                        if isinstance(entry, dict) and entry.get("static_tickers"):
                            tickers = sorted(
                                {
                                    str(t).strip().upper()
                                    for t in entry["static_tickers"]
                                    if str(t).strip()
                                }
                            )
                            if tickers:
                                return tickers
            except Exception as exc:
                logger.warning("Failed reading Nasdaq registry entry: %s", exc)

        for csv_name in ("NDX.csv", "NASDAQ_100.csv", "nasdaq_100.csv"):
            csv_path = config_dir / "constituents" / csv_name
            if csv_path.is_file():
                try:
                    import csv

                    tickers_found: set[str] = set()
                    with csv_path.open("r", encoding="utf-8") as fh:
                        reader = csv.reader(fh)
                        for row in reader:
                            if not row:
                                continue
                            sym = str(row[0]).strip().upper()
                            if sym and sym not in ("TICKER", "SYMBOL") and sym.replace(".", "").replace("-", "").isalnum():
                                tickers_found.add(sym)
                    if tickers_found:
                        return sorted(tickers_found)
                except Exception as exc:
                    logger.warning("Failed reading %s: %s", csv_path, exc)

        return sorted({t.strip().upper() for t in ROCKET_NASDAQ_100_UNIVERSE if t.strip()})

    def _ensure_rocket_benchmarks_cached(
        self,
        *,
        start_date: date,
        end_date: date,
        symbols: Sequence[str] = ("QQQ", "SPY", "QQQM", "SMH"),
        batch_size: int = 50,
    ) -> None:
        """Best-effort batched hydration of Rocket Nasdaq-100 equities & benchmark ETFs with >= 1y warmup."""
        warmup_start = start_date - timedelta(days=365)
        missing: List[str] = []
        for raw_sym in symbols:
            sym = str(raw_sym).strip().upper()
            if not sym:
                continue
            try:
                latest = self.orchestrator.market_repo.get_latest_cached_date(sym)
                if latest is None or latest < end_date:
                    missing.append(sym)
                    continue
                df = self.orchestrator.market_repo.load_ohlcv(
                    sym, lookback_days=3500, as_of_date=end_date
                )
                if df is None or df.empty or df.index.min().date() > (start_date - timedelta(days=200)):
                    missing.append(sym)
            except Exception:
                missing.append(sym)

        if not missing:
            return

        candidates = [
            getattr(getattr(self.orchestrator, "ingestion_pipeline", None), "provider", None),
            getattr(self.orchestrator, "provider", None),
            getattr(self.orchestrator, "data_provider", None),
        ]
        provider = next(
            (p for p in candidates if p is not None and hasattr(p, "fetch_daily_ohlcv_batch")),
            None,
        )
        if provider is None:
            logger.warning(
                "Rocket OHLCV hydration skipped for %d symbol(s): no provider with fetch_daily_ohlcv_batch.",
                len(missing),
            )
            return

        chunk_sz = max(1, int(batch_size))
        hydrated_count = 0
        for idx in range(0, len(missing), chunk_sz):
            batch = missing[idx : idx + chunk_sz]
            try:
                frames = provider.fetch_daily_ohlcv_batch(
                    tickers=batch,
                    start_date=warmup_start,
                    end_date=end_date,
                )
                if isinstance(frames, dict):
                    for sym, df in frames.items():
                        if df is not None and not df.empty:
                            self.orchestrator.market_repo.save_ohlcv(sym, df)
                            hydrated_count += 1
            except Exception as exc:
                logger.warning("Rocket OHLCV hydration warning for batch %d: %s", idx // chunk_sz, exc)

        logger.info(
            "Hydrated %d/%d Rocket Nasdaq/benchmark OHLCV symbol(s) through %s.",
            hydrated_count,
            len(missing),
            end_date.isoformat(),
        )

    def _load_rocket_ohlcv_universe(
        self,
        *,
        start_date: date,
        end_date: date,
        tickers: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """
        Loads OHLCV DataFrames strictly for the Rocket Nasdaq-100 universe plus
        regime/benchmark ETFs (`QQQ`, `SPY`, `QQQM`, `SMH`). Never falls back to
        `RUT_2000` or `SP_400` parquet caches.
        """
        symbol_set = {"QQQ", "SPY", "QQQM", "SMH"}
        source_tickers = (
            list(tickers) if tickers is not None else self._resolve_rocket_nasdaq_tickers()
        )
        for sym in source_tickers:
            clean = str(sym).strip().upper()
            if clean:
                symbol_set.add(clean)

        trading_days = resolve_nyse_trading_days(start_date, end_date)
        lookback_bars = max(len(trading_days) + 320, 350)
        loaded: Dict[str, Any] = {}
        for sym in sorted(symbol_set):
            try:
                df = self.orchestrator.market_repo.load_ohlcv(
                    sym,
                    lookback_days=lookback_bars,
                    as_of_date=end_date,
                )
                if df is not None and not df.empty:
                    loaded[sym] = df
            except Exception:
                continue
        return loaded

    def run_rocket_staging_comparison(
        self,
        *,
        start_date: date,
        end_date: date,
        epoch_id: str = "EPOCH_ROCKET_STAGING",
        arms: Sequence[str] = ROCKET_COMPARISON_ARMS,
        experiment_output_dir: Optional[Path] = None,
        execution_fill_mode: str = "next_day_open",
        apply_execution_slippage: bool = True,
        rocket_config: Optional[RocketPolicyConfig] = None,
        ohlcv_by_ticker: Optional[Dict[str, Any]] = None,
        rate_provider: Optional[RiskFreeRateProvider] = None,
        initial_equity: float = INITIAL_GENESIS_EQUITY,
        prewarm_cache: bool = True,
        inter_day_sleep_sec: float = 0.0,
    ) -> Dict[str, Any]:
        """
        Opt-in isolated STAGING validation for PRD E.3 Section 8 comparing up to 3 arms:
        - `rocket`: `RocketPolicyConfig` + `RocketLensEngine` + `PROGRESSIVE_EXPOSURE` +
          PIT `^IRX` cash yield net of 9 bps SGOV ER (`etf_sleeve_dedicated_slots=0`).
        - `qqqm_smh_sma200`: 50/50 `QQQM` / `SMH` with `SMA(200)` regime gate to PIT `^IRX` cash.
        - `trend_rider_2pct`: existing `trend_rider` (`THREE_TIER_HYSTERESIS` -5.0% / -8.0%)
          running at `2.0%` risk per trade.

        Strictly preserves `execution_fill_mode="next_day_open"` and
        `apply_execution_slippage=True` and never mutates production state.
        """
        fill_mode = str(execution_fill_mode or "next_day_open").strip().lower()
        if fill_mode != "next_day_open":
            raise ValueError(
                "Rocket staging validation strictly requires execution_fill_mode='next_day_open'."
            )
        if not apply_execution_slippage:
            raise ValueError(
                "Rocket staging validation strictly requires apply_execution_slippage=True."
            )

        selected_arms = [str(a).strip().lower() for a in arms if str(a).strip()]
        invalid_arms = [a for a in selected_arms if a not in ROCKET_COMPARISON_ARMS]
        if not selected_arms or invalid_arms:
            raise ValueError(
                f"Invalid Rocket comparison arm(s): {invalid_arms}. "
                f"Valid arms: {list(ROCKET_COMPARISON_ARMS)}."
            )

        trading_days = resolve_nyse_trading_days(start_date, end_date)
        if not trading_days:
            raise ValueError(
                f"No valid NYSE trading days found between {start_date.isoformat()} "
                f"and {end_date.isoformat()}."
            )

        exp_root = (
            Path(experiment_output_dir).resolve()
            if experiment_output_dir is not None
            else (self.data_dir / "experiments" / epoch_id / "rocket_staging").resolve()
        )
        exp_root.mkdir(parents=True, exist_ok=True)

        slippage_bps = float(
            getattr(self.settings, "round_trip_slippage_bps", DEFAULT_ROUND_TRIP_SLIPPAGE_BPS)
            or DEFAULT_ROUND_TRIP_SLIPPAGE_BPS
        )
        sgov_er = float(
            getattr(self.settings, "sgov_expense_ratio_annual", SGOV_EXPENSE_RATIO_ANNUAL)
        )

        if rate_provider is None:
            rate_provider = RiskFreeRateProvider.load(
                start_date=trading_days[0],
                end_date=trading_days[-1],
                default_annual_yield_decimal=float(
                    getattr(self.settings, "default_cash_yield_annual_pct", 0.0)
                ) / 100.0,
                cache_path=Path(
                    getattr(
                        self.settings,
                        "cash_yield_rate_cache_path",
                        "data/reference/irx_daily.csv",
                    )
                ),
            )

        market_data: Optional[Dict[str, Any]] = ohlcv_by_ticker
        if market_data is None and any(a in ("rocket", "qqqm_smh_sma200") for a in selected_arms):
            if hasattr(self.orchestrator, "settings"):
                required_bars = min(3500, len(trading_days) + 320)
                current_max = int(
                    getattr(self.orchestrator.settings, "effective_parquet_max_bars", 500)
                )
                if required_bars > current_max:
                    object.__setattr__(
                        self.orchestrator.settings,
                        "parquet_max_bars",
                        required_bars,
                    )
            rocket_tickers = self._resolve_rocket_nasdaq_tickers() if "rocket" in selected_arms else []
            hydrate_symbols = sorted({"QQQ", "SPY", "QQQM", "SMH", *rocket_tickers})
            if prewarm_cache:
                self._ensure_rocket_benchmarks_cached(
                    start_date=trading_days[0],
                    end_date=trading_days[-1],
                    symbols=hydrate_symbols,
                )
            market_data = self._load_rocket_ohlcv_universe(
                start_date=trading_days[0],
                end_date=trading_days[-1],
                tickers=rocket_tickers,
            )

        arm_results: Dict[str, Dict[str, Any]] = {}
        if "rocket" in selected_arms:
            staging_rocket_cfg = (
                rocket_config
                if rocket_config is not None
                else RocketPolicyConfig(idle_cash_park_symbol="QQQM")
            )
            arm_results["rocket"] = simulate_rocket_arm(
                ohlcv_by_ticker=market_data or {},
                trading_days=trading_days,
                rate_provider=rate_provider,
                rocket_config=staging_rocket_cfg,
                initial_equity=initial_equity,
                round_trip_slippage_bps=slippage_bps,
                sgov_expense_ratio_annual=sgov_er,
                execution_fill_mode=fill_mode,
                apply_execution_slippage=True,
            )

        if "qqqm_smh_sma200" in selected_arms:
            arm_results["qqqm_smh_sma200"] = simulate_qqqm_smh_sma200_arm(
                ohlcv_by_ticker=market_data or {},
                trading_days=trading_days,
                rate_provider=rate_provider,
                initial_equity=initial_equity,
                round_trip_slippage_bps=slippage_bps,
                sgov_expense_ratio_annual=sgov_er,
                execution_fill_mode=fill_mode,
                apply_execution_slippage=True,
            )

        if "trend_rider_2pct" in selected_arms:
            tr_dir = exp_root / "trend_rider_2pct"
            tr_dir.mkdir(parents=True, exist_ok=True)
            tr_settings = self.settings.model_copy(
                update={
                    "virtual_portfolio_path": tr_dir / "virtual_portfolio.json",
                    "state_file_path": tr_dir / "virtual_portfolio.json",
                    "throttle_mode": "THREE_TIER_HYSTERESIS",
                    "enable_cash_yield": True,
                    "execution_fill_mode": "next_day_open",
                    "apply_execution_slippage": True,
                }
            )
            tr_runner = HistoricalReplayRunner(settings=tr_settings)
            tr_runner.run_replay(
                start_date=start_date,
                end_date=end_date,
                epoch_id=f"{epoch_id}_TR2PCT",
                confirm_overwrite=False,
                resume_mode=False,
                send_final_telegram_summary=False,
                inter_day_sleep_sec=inter_day_sleep_sec,
                prewarm_cache=prewarm_cache,
                experiment_mode=True,
                experiment_output_dir=tr_dir,
                execution_fill_mode="next_day_open",
                apply_execution_slippage=True,
                lens_risk_overrides={"trend_rider": 0.02},
            )
            tr_vp_path = tr_dir / "virtual_portfolio.json"
            tr_eq_path = tr_dir / "equity_curve.json"
            tr_vp = json.loads(tr_vp_path.read_text(encoding="utf-8")) if tr_vp_path.is_file() else {}
            tr_eq_loaded = json.loads(tr_eq_path.read_text(encoding="utf-8")) if tr_eq_path.is_file() else []
            tr_eq_raw = (
                tr_eq_loaded.get("points", [])
                if isinstance(tr_eq_loaded, dict)
                else (tr_eq_loaded if isinstance(tr_eq_loaded, list) else [])
            )
            tr_ledger = next(
                (
                    v
                    for v in (tr_vp.get("tenant_portfolios", {}) or {}).values()
                    if isinstance(v, dict) and v.get("lens_id") == "trend_rider"
                ),
                {},
            )
            tr_curve = [
                {
                    "date": str(pt.get("date", ""))[:10],
                    "nav": round(float(pt.get("trend_rider_nav", initial_equity)), 2),
                }
                for pt in tr_eq_raw
                if isinstance(pt, dict)
            ]
            tr_closed = tr_ledger.get("closed_trades_audit", []) or []
            tr_cash_yield = round(
                float(tr_ledger.get("cumulative_cash_yield_dollars", 0.0) or 0.0), 2
            )
            arm_results["trend_rider_2pct"] = _compute_arm_summary(
                arm_id="trend_rider_2pct",
                label="Trend Rider 2.0% Baseline",
                equity_curve=tr_curve,
                closed_trades=tr_closed,
                initial_equity=initial_equity,
                cash_yield_dollars=tr_cash_yield,
                extra={
                    "throttle_mode": "THREE_TIER_HYSTERESIS",
                    "three_tier_hysteresis_thresholds_pct": [-5.0, -8.0],
                    "risk_per_trade_pct": 0.02,
                    "cash_yield_source": rate_provider.source,
                },
            )

        comparison = {
            "epoch_id": epoch_id,
            "start_date": trading_days[0].isoformat(),
            "end_date": trading_days[-1].isoformat(),
            "trading_days": len(trading_days),
            "execution_fill_mode": "next_day_open",
            "apply_execution_slippage": True,
            "round_trip_slippage_bps": slippage_bps,
            "sgov_expense_ratio_annual": sgov_er,
            "cash_yield_source": rate_provider.source,
            "arms": arm_results,
        }

        comparison_json_path = exp_root / "rocket_comparison.json"
        comparison_md_path = exp_root / "rocket_comparison.md"
        atomic_write_json(comparison_json_path, comparison)
        comparison_md_path.write_text(
            build_rocket_comparison_markdown(comparison),
            encoding="utf-8",
        )
        comparison["comparison_json_path"] = str(comparison_json_path)
        comparison["comparison_md_path"] = str(comparison_md_path)
        return comparison


def compute_anti_outlier_metrics(
    closed_trades: Sequence[Any],
    *,
    initial_equity: float = INITIAL_GENESIS_EQUITY,
    final_equity: float = INITIAL_GENESIS_EQUITY,
    top_n: int = 2,
) -> Dict[str, Any]:
    """
    Computes PRD E.3 Section 8 anti-outlier profitability after removing the
    top `top_n` (default 2) winning closed trades.
    """
    pnls: List[float] = []
    for trade in closed_trades:
        if isinstance(trade, dict):
            raw = trade.get("realized_pnl_dollars", 0.0)
        else:
            raw = getattr(trade, "realized_pnl_dollars", 0.0)
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = 0.0
        if math.isfinite(val):
            pnls.append(val)

    n_remove = max(0, int(top_n))
    winners_sorted = sorted((p for p in pnls if p > 0.0), reverse=True)
    removed = winners_sorted[:n_remove]
    removed_pnl = sum(removed)
    raw_net_pnl = float(final_equity) - float(initial_equity)
    adjusted_net_pnl = raw_net_pnl - removed_pnl
    adjusted_return_pct = (
        (adjusted_net_pnl / float(initial_equity)) * 100.0
        if float(initial_equity) > 0.0
        else 0.0
    )
    return {
        "top_n_removed": n_remove,
        "winners_removed_count": len(removed),
        "top_winners_pnl_dollars": round(removed_pnl, 2),
        "net_pnl_ex_top_winners_dollars": round(adjusted_net_pnl, 2),
        "total_return_ex_top_winners_pct": round(adjusted_return_pct, 2),
        "profitable_ex_top_winners": bool(adjusted_net_pnl > 0.0),
    }


def _compute_arm_summary(
    *,
    arm_id: str,
    label: str,
    equity_curve: Sequence[Dict[str, Any]],
    closed_trades: Sequence[Dict[str, Any]],
    initial_equity: float,
    cash_yield_dollars: float,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    navs = [float(pt["nav"]) for pt in equity_curve if pt.get("nav") is not None]
    final_equity = round(navs[-1], 2) if navs else round(float(initial_equity), 2)
    total_return_pct = (
        round(((final_equity - initial_equity) / initial_equity) * 100.0, 2)
        if initial_equity > 0.0
        else 0.0
    )

    peak = float(initial_equity)
    max_dd = 0.0
    for nav in navs:
        if nav > peak:
            peak = nav
        if peak > 0.0:
            dd = ((nav - peak) / peak) * 100.0
            if dd < max_dd:
                max_dd = dd

    daily_rets: List[float] = []
    for i in range(1, len(navs)):
        if navs[i - 1] > 0.0:
            daily_rets.append((navs[i] - navs[i - 1]) / navs[i - 1])
    if len(daily_rets) >= 2:
        mean_r = sum(daily_rets) / len(daily_rets)
        downside_sq = [min(0.0, r) ** 2 for r in daily_rets]
        downside_dev = math.sqrt(sum(downside_sq) / len(daily_rets))
        sortino = (
            round((mean_r / downside_dev) * math.sqrt(252.0), 2)
            if downside_dev > 1e-12
            else (99.0 if mean_r > 0.0 else 0.0)
        )
    else:
        sortino = 0.0

    wins = [t for t in closed_trades if float(t.get("realized_pnl_dollars", 0.0)) > 0.0]
    win_rate_pct = round((len(wins) / len(closed_trades)) * 100.0, 1) if closed_trades else 0.0

    summary: Dict[str, Any] = {
        "arm_id": arm_id,
        "label": label,
        "initial_equity": round(float(initial_equity), 2),
        "final_equity": final_equity,
        "total_return_pct": total_return_pct,
        "max_drawdown_pct": round(max_dd, 2),
        "sortino_ratio": sortino,
        "closed_trades_count": len(closed_trades),
        "win_rate_pct": win_rate_pct,
        "cash_yield_dollars": round(float(cash_yield_dollars), 2),
        "execution_fill_mode": "next_day_open",
        "apply_execution_slippage": True,
        "anti_outlier": compute_anti_outlier_metrics(
            closed_trades,
            initial_equity=initial_equity,
            final_equity=final_equity,
            top_n=2,
        ),
    }
    if extra:
        summary.update(extra)
    return summary


def _extract_bar_on_date(df: Any, target_date: date) -> Optional[Dict[str, float]]:
    import pandas as pd

    if df is None or getattr(df, "empty", True):
        return None
    if isinstance(df.index, pd.DatetimeIndex):
        cutoff = pd.Timestamp(target_date)
        if df.index.tz is not None:
            cutoff = cutoff.tz_localize(df.index.tz)
        sub = df.loc[df.index.normalize() == cutoff.normalize()]
    else:
        sub = df.loc[[idx == target_date for idx in df.index]]
    if sub.empty:
        return None
    row = sub.iloc[-1]
    return {
        "open": float(row["Open"]),
        "high": float(row["High"]),
        "low": float(row["Low"]),
        "close": float(row["Close"]),
        "volume": float(row.get("Volume", 0.0)),
    }


def _extract_latest_close(df: Any, as_of_date: date) -> Optional[float]:
    sliced = RocketLensEngine._slice_as_of(df, as_of_date)
    if sliced.empty:
        return None
    val = float(sliced["Close"].iloc[-1])
    return val if math.isfinite(val) and val > 0.0 else None


def simulate_rocket_arm(
    *,
    ohlcv_by_ticker: Dict[str, Any],
    trading_days: Sequence[date],
    rate_provider: RiskFreeRateProvider,
    rocket_config: Optional[RocketPolicyConfig] = None,
    initial_equity: float = INITIAL_GENESIS_EQUITY,
    base_risk_per_trade_pct: float = 0.01,
    round_trip_slippage_bps: float = DEFAULT_ROUND_TRIP_SLIPPAGE_BPS,
    sgov_expense_ratio_annual: float = SGOV_EXPENSE_RATIO_ANNUAL,
    execution_fill_mode: str = "next_day_open",
    apply_execution_slippage: bool = True,
) -> Dict[str, Any]:
    """
    Isolated historical simulator for the PRD E.3 `rocket` arm using
    `RocketPolicyConfig`, `RocketLensEngine`, `PROGRESSIVE_EXPOSURE`,
    `next_day_open` fills with slippage, and PIT `^IRX` cash yield net of 9 bps SGOV ER.
    """
    if str(execution_fill_mode).strip().lower() != "next_day_open":
        raise ValueError("simulate_rocket_arm requires execution_fill_mode='next_day_open'.")
    if not apply_execution_slippage:
        raise ValueError("simulate_rocket_arm requires apply_execution_slippage=True.")

    cfg = rocket_config if rocket_config is not None else RocketPolicyConfig()
    engine = RocketLensEngine(config=cfg)
    slip_frac = (max(0.0, float(round_trip_slippage_bps)) / 2.0) / 10_000.0
    park_sym: Optional[str] = (
        str(cfg.idle_cash_park_symbol).strip().upper()
        if cfg.idle_cash_park_symbol and str(cfg.idle_cash_park_symbol).strip()
        else None
    )

    cash = float(initial_equity)
    total_cash_yield = 0.0
    progressive_state = "PILOT"
    positions: Dict[str, RocketPositionState] = {}
    leg1_pnl_by_ticker: Dict[str, float] = {}
    pending_entries: List[Tuple[Any, float, float]] = []  # (RocketPlannedEntry, breakout_day_low, adr_20_dollars)
    park_shares: int = 0
    park_days_held: int = 0
    pending_park_action: Optional[str] = None  # "INVEST" | "EXIT"
    closed_trades: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    qqq_df = ohlcv_by_ticker.get("QQQ")

    for idx, day in enumerate(trading_days):
        # 1. Accrue PIT ^IRX cash yield net of SGOV ER on beginning-of-day idle cash
        if cfg.enable_cash_yield and cash > 0.0:
            pit_yield = rate_provider.get_point_in_time_yield(day)
            interest = compute_daily_interest(cash, pit_yield, sgov_expense_ratio_annual)
            cash += interest
            total_cash_yield += interest

        # 1B. Execute pending CASH-regime full exit from idle-cash park symbol at next_day_open
        park_bar = _extract_bar_on_date(ohlcv_by_ticker.get(park_sym), day) if park_sym else None
        if park_sym and pending_park_action == "EXIT" and park_shares > 0:
            if park_bar is not None and park_bar["open"] > 0.0:
                net_park_sell = round(park_bar["open"] * (1.0 - slip_frac), 4)
                cash += park_shares * net_park_sell
                park_shares = 0

        # 2. Execute pending next_day_open entries planned at EOD t-1
        entered_today: set[str] = set()
        if pending_entries:
            for plan, b_low, adr_20 in pending_entries:
                if plan.ticker in positions:
                    continue
                bar = _extract_bar_on_date(ohlcv_by_ticker.get(plan.ticker), day)
                if bar is None or bar["open"] <= 0.0:
                    continue
                fill_px = round(bar["open"] * (1.0 + slip_frac), 4)
                stop_px = engine.compute_initial_hard_stop(
                    entry_price=fill_px,
                    breakout_day_low=b_low,
                    adr_20_dollars=adr_20,
                    cfg=cfg,
                )
                needed_notional = int(plan.shares) * fill_px
                # Liquidate only the park_sym shares needed to fund this Rocket entry
                if (
                    park_sym
                    and park_shares > 0
                    and needed_notional > cash
                    and park_bar is not None
                    and park_bar["open"] > 0.0
                ):
                    net_park_sell = round(park_bar["open"] * (1.0 - slip_frac), 4)
                    if net_park_sell > 0.0:
                        shortfall = needed_notional - cash
                        shares_to_sell = min(
                            park_shares, int(math.ceil(shortfall / net_park_sell))
                        )
                        if shares_to_sell > 0:
                            cash += shares_to_sell * net_park_sell
                            park_shares -= shares_to_sell

                affordable_shares = int(math.floor(cash / fill_px)) if fill_px > 0.0 else 0
                shares = min(int(plan.shares), affordable_shares)
                if shares < 1:
                    continue
                cash -= shares * fill_px
                positions[plan.ticker] = RocketPositionState(
                    ticker=plan.ticker,
                    entry_date=day,
                    entry_price=fill_px,
                    initial_shares=shares,
                    remaining_shares=shares,
                    initial_stop_price=stop_px,
                    active_stop_price=stop_px,
                    bars_held=0,
                    leg1_taken=False,
                )
                leg1_pnl_by_ticker[plan.ticker] = 0.0
                entered_today.add(plan.ticker)
            pending_entries = []

        # 2B. Park remaining unallocated cash in park_sym at next_day_open when in PILOT/FULL
        if (
            park_sym
            and pending_park_action == "INVEST"
            and cash > 0.0
            and park_bar is not None
            and park_bar["open"] > 0.0
        ):
            park_buy_px = round(park_bar["open"] * (1.0 + slip_frac), 4)
            add_shares = int(math.floor(cash / park_buy_px)) if park_buy_px > 0.0 else 0
            if add_shares >= 1:
                cash -= add_shares * park_buy_px
                park_shares += add_shares
        pending_park_action = None

        # 3. Evaluate Two-Leg Hybrid Exits on open positions
        for ticker in list(positions.keys()):
            pos = positions[ticker]
            df_t = ohlcv_by_ticker.get(ticker)
            bar = _extract_bar_on_date(df_t, day)
            if bar is None:
                continue
            sliced = RocketLensEngine._slice_as_of(df_t, day)
            runner_sma: Optional[float] = None
            runner_period = max(2, int(cfg.runner_trailing_sma))
            if len(sliced) >= runner_period:
                sma_val = float(sliced["Close"].astype(float).tail(runner_period).mean())
                if math.isfinite(sma_val):
                    runner_sma = sma_val

            next_bars = 1 if ticker in entered_today else pos.bars_held + 1
            decision = engine.evaluate_two_leg_exit(
                pos,
                bar_open=bar["open"],
                bar_high=bar["high"],
                bar_low=bar["low"],
                bar_close=bar["close"],
                runner_sma=runner_sma,
                bars_held=next_bars,
            )

            if decision.action == "PARTIAL_EXIT_LEG1" and decision.exit_price is not None:
                net_exit = round(decision.exit_price * (1.0 - slip_frac), 4)
                cash += decision.shares_to_sell * net_exit
                part_pnl = (net_exit - pos.entry_price) * decision.shares_to_sell
                leg1_pnl_by_ticker[ticker] = leg1_pnl_by_ticker.get(ticker, 0.0) + part_pnl
                if decision.remaining_shares <= 0:
                    closed_trades.append(
                        {
                            "ticker": ticker,
                            "entry_date": pos.entry_date.isoformat(),
                            "exit_date": day.isoformat(),
                            "shares": pos.initial_shares,
                            "entry_price": pos.entry_price,
                            "exit_price": net_exit,
                            "realized_pnl_dollars": round(leg1_pnl_by_ticker.pop(ticker, 0.0), 2),
                            "exit_reason": decision.exit_reason,
                        }
                    )
                    del positions[ticker]
                else:
                    positions[ticker] = RocketPositionState(
                        ticker=pos.ticker,
                        entry_date=pos.entry_date,
                        entry_price=pos.entry_price,
                        initial_shares=pos.initial_shares,
                        remaining_shares=decision.remaining_shares,
                        initial_stop_price=pos.initial_stop_price,
                        active_stop_price=decision.new_active_stop_price,
                        bars_held=next_bars,
                        leg1_taken=True,
                    )
            elif decision.action in ("FULL_EXIT_STOP", "FULL_EXIT_RUNNER_SMA") and decision.exit_price is not None:
                net_exit = round(decision.exit_price * (1.0 - slip_frac), 4)
                cash += decision.shares_to_sell * net_exit
                final_pnl = (net_exit - pos.entry_price) * decision.shares_to_sell
                total_trade_pnl = leg1_pnl_by_ticker.pop(ticker, 0.0) + final_pnl
                closed_trades.append(
                    {
                        "ticker": ticker,
                        "entry_date": pos.entry_date.isoformat(),
                        "exit_date": day.isoformat(),
                        "shares": pos.initial_shares,
                        "entry_price": pos.entry_price,
                        "exit_price": net_exit,
                        "realized_pnl_dollars": round(total_trade_pnl, 2),
                        "exit_reason": decision.exit_reason,
                    }
                )
                del positions[ticker]
            else:
                positions[ticker] = RocketPositionState(
                    ticker=pos.ticker,
                    entry_date=pos.entry_date,
                    entry_price=pos.entry_price,
                    initial_shares=pos.initial_shares,
                    remaining_shares=pos.remaining_shares,
                    initial_stop_price=pos.initial_stop_price,
                    active_stop_price=decision.new_active_stop_price,
                    bars_held=next_bars,
                    leg1_taken=decision.leg1_taken,
                )

        # 4. Mark-to-market daily NAV (including idle-cash beta park position if held)
        invested_val = 0.0
        for ticker, pos in positions.items():
            px = _extract_latest_close(ohlcv_by_ticker.get(ticker), day) or pos.entry_price
            invested_val += pos.remaining_shares * px
        park_mkt_val = 0.0
        if park_sym and park_shares > 0:
            park_days_held += 1
            park_px = _extract_latest_close(ohlcv_by_ticker.get(park_sym), day) or (
                park_bar["close"] if park_bar is not None else 0.0
            )
            park_mkt_val = park_shares * park_px
        nav = round(cash + invested_val + park_mkt_val, 2)
        equity_curve.append({"date": day.isoformat(), "nav": nav, "state": progressive_state})

        # 5. Evaluate PROGRESSIVE_EXPOSURE state machine
        pe_cfg = cfg.progressive_exposure
        sma_p = int(pe_cfg.regime_sma_period)
        confirm_d = int(pe_cfg.regime_confirm_days)
        regime_closes: Dict[str, List[float]] = {}
        regime_smas: Dict[str, List[float]] = {}
        for sym in pe_cfg.regime_symbols:
            sdf = ohlcv_by_ticker.get(sym)
            sliced = RocketLensEngine._slice_as_of(sdf, day)
            if len(sliced) >= sma_p:
                c_ser = sliced["Close"].astype(float)
                s_ser = c_ser.rolling(window=sma_p, min_periods=sma_p).mean()
                tail_n = max(confirm_d, 1)
                c_tail = [float(v) for v in c_ser.tail(tail_n).tolist()]
                s_tail = [float(v) for v in s_ser.tail(tail_n).tolist()]
                if all(math.isfinite(v) for v in c_tail + s_tail):
                    regime_closes[sym] = c_tail
                    regime_smas[sym] = s_tail

        prog_eval = evaluate_progressive_exposure(
            current_state=progressive_state,  # type: ignore[arg-type]
            config=pe_cfg,
            regime_symbol_closes=regime_closes or None,
            regime_symbol_smas=regime_smas or None,
            closed_trades=closed_trades,
            as_of_date=day + timedelta(days=1),
            open_positions=list(positions.values()),
        )
        progressive_state = prog_eval.state

        # 5B. Schedule next_day_open idle-cash park action for day t+1
        if park_sym and idx + 1 < len(trading_days):
            if progressive_state == "CASH":
                pending_park_action = "EXIT" if park_shares > 0 else None
            else:
                pending_park_action = "INVEST"

        # 6. Screen universe & plan next_day_open entries for day t+1
        if idx + 1 < len(trading_days) and prog_eval.max_slots > len(positions):
            next_day = trading_days[idx + 1]
            exclude_syms = {"QQQ", "SPY", "QQQM", "SMH"}
            if park_sym:
                exclude_syms.add(park_sym)
            candidates = engine.screen_nasdaq_universe(
                ohlcv_by_ticker,
                as_of_date=day,
                benchmark_qqq_df=qqq_df,
                held_tickers=set(positions.keys()),
                exclude_symbols=exclude_syms,
            )
            if candidates:
                next_opens: Dict[str, float] = {}
                cand_meta: Dict[str, Tuple[float, float]] = {}
                for cand in candidates:
                    next_bar = _extract_bar_on_date(ohlcv_by_ticker.get(cand.ticker), next_day)
                    if next_bar is not None and next_bar["open"] > 0.0:
                        next_opens[cand.ticker] = next_bar["open"]
                        cand_meta[cand.ticker] = (cand.breakout_day_low, cand.adr_20_dollars)
                planned = engine.plan_next_day_open_entries(
                    candidates,
                    current_open_positions=len(positions),
                    progressive_eval=prog_eval,
                    next_day_opens=next_opens,
                    portfolio_equity=nav,
                    base_risk_per_trade_pct=base_risk_per_trade_pct,
                    available_cash=cash + park_mkt_val,
                )
                pending_entries = [
                    (p, cand_meta[p.ticker][0], cand_meta[p.ticker][1])
                    for p in planned
                    if p.ticker in cand_meta
                ]

    return _compute_arm_summary(
        arm_id="rocket",
        label="Rocket Lens (Progressive Exposure)",
        equity_curve=equity_curve,
        closed_trades=closed_trades,
        initial_equity=initial_equity,
        cash_yield_dollars=total_cash_yield,
        extra={
            "lens_id": cfg.lens_id,
            "throttle_mode": cfg.throttle_mode,
            "etf_sleeve_dedicated_slots": cfg.etf_sleeve_dedicated_slots,
            "idle_cash_park_symbol": park_sym,
            "final_park_shares": park_shares,
            "park_days_held": park_days_held,
            "final_progressive_state": progressive_state,
            "cash_yield_source": rate_provider.source,
        },
    )


def simulate_qqqm_smh_sma200_arm(
    *,
    ohlcv_by_ticker: Dict[str, Any],
    trading_days: Sequence[date],
    rate_provider: RiskFreeRateProvider,
    initial_equity: float = INITIAL_GENESIS_EQUITY,
    round_trip_slippage_bps: float = DEFAULT_ROUND_TRIP_SLIPPAGE_BPS,
    sgov_expense_ratio_annual: float = SGOV_EXPENSE_RATIO_ANNUAL,
    execution_fill_mode: str = "next_day_open",
    apply_execution_slippage: bool = True,
    sma_period: int = 200,
) -> Dict[str, Any]:
    """
    Simple Benchmark (`qqqm_smh_sma200`): 50/50 `QQQM` / `SMH` with an `SMA(200)`
    regime gate exiting to PIT `^IRX` cash (net of 9 bps SGOV ER), filled at
    `next_day_open` with execution slippage.
    """
    if str(execution_fill_mode).strip().lower() != "next_day_open":
        raise ValueError("simulate_qqqm_smh_sma200_arm requires execution_fill_mode='next_day_open'.")
    if not apply_execution_slippage:
        raise ValueError("simulate_qqqm_smh_sma200_arm requires apply_execution_slippage=True.")

    sleeves = ("QQQM", "SMH")
    slip_frac = (max(0.0, float(round_trip_slippage_bps)) / 2.0) / 10_000.0
    cash = float(initial_equity)
    total_cash_yield = 0.0
    holdings: Dict[str, Dict[str, Any]] = {}
    pending_orders: Dict[str, str] = {}  # ticker -> "BUY" | "SELL"
    closed_trades: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []

    for idx, day in enumerate(trading_days):
        if cash > 0.0:
            pit_yield = rate_provider.get_point_in_time_yield(day)
            interest = compute_daily_interest(cash, pit_yield, sgov_expense_ratio_annual)
            cash += interest
            total_cash_yield += interest

        # Execute pending next_day_open orders (sells first, then buys)
        if pending_orders:
            for sym in sleeves:
                if pending_orders.get(sym) == "SELL" and sym in holdings:
                    bar = _extract_bar_on_date(ohlcv_by_ticker.get(sym), day)
                    if bar is not None and bar["open"] > 0.0:
                        pos = holdings.pop(sym)
                        net_exit = round(bar["open"] * (1.0 - slip_frac), 4)
                        cash += pos["shares"] * net_exit
                        pnl = (net_exit - pos["entry_price"]) * pos["shares"]
                        closed_trades.append(
                            {
                                "ticker": sym,
                                "entry_date": pos["entry_date"],
                                "exit_date": day.isoformat(),
                                "shares": pos["shares"],
                                "entry_price": pos["entry_price"],
                                "exit_price": net_exit,
                                "realized_pnl_dollars": round(pnl, 2),
                                "exit_reason": f"BENCHMARK_CLOSE_BELOW_SMA{sma_period}",
                            }
                        )

            # Compute equity before buys for 50/50 sizing
            pre_buy_nav = cash + sum(
                pos["shares"] * (_extract_latest_close(ohlcv_by_ticker.get(sym), day) or pos["entry_price"])
                for sym, pos in holdings.items()
            )
            sleeve_target = 0.5 * pre_buy_nav
            for sym in sleeves:
                if pending_orders.get(sym) == "BUY" and sym not in holdings:
                    bar = _extract_bar_on_date(ohlcv_by_ticker.get(sym), day)
                    if bar is not None and bar["open"] > 0.0:
                        fill_px = round(bar["open"] * (1.0 + slip_frac), 4)
                        budget = min(sleeve_target, cash)
                        shares = int(math.floor(budget / fill_px)) if fill_px > 0.0 else 0
                        if shares >= 1:
                            cash -= shares * fill_px
                            holdings[sym] = {
                                "entry_date": day.isoformat(),
                                "entry_price": fill_px,
                                "shares": shares,
                            }
            pending_orders = {}

        invested_val = sum(
            pos["shares"] * (_extract_latest_close(ohlcv_by_ticker.get(sym), day) or pos["entry_price"])
            for sym, pos in holdings.items()
        )
        nav = round(cash + invested_val, 2)
        equity_curve.append({"date": day.isoformat(), "nav": nav})

        # Evaluate SMA(200) regime gate at EOD t for next_day_open execution on t+1
        if idx + 1 < len(trading_days):
            for sym in sleeves:
                sliced = RocketLensEngine._slice_as_of(ohlcv_by_ticker.get(sym), day)
                if len(sliced) < sma_period:
                    continue
                close_t = float(sliced["Close"].iloc[-1])
                sma_t = float(sliced["Close"].astype(float).tail(sma_period).mean())
                if not (math.isfinite(close_t) and math.isfinite(sma_t)):
                    continue
                if close_t > sma_t and sym not in holdings:
                    pending_orders[sym] = "BUY"
                elif close_t <= sma_t and sym in holdings:
                    pending_orders[sym] = "SELL"

    return _compute_arm_summary(
        arm_id="qqqm_smh_sma200",
        label="50/50 QQQM/SMH + SMA(200) Cash Gate",
        equity_curve=equity_curve,
        closed_trades=closed_trades,
        initial_equity=initial_equity,
        cash_yield_dollars=total_cash_yield,
        extra={
            "sleeves": list(sleeves),
            "regime_sma_period": int(sma_period),
            "cash_yield_source": rate_provider.source,
        },
    )


def build_rocket_comparison_markdown(comparison: Dict[str, Any]) -> str:
    """Renders a concise Markdown comparison table including the anti-outlier top-2 metric."""
    lines = [
        f"# SIRIX Rocket Lens STAGING Comparison — `{comparison.get('epoch_id', '')}`",
        "",
        f"- Window: `{comparison.get('start_date')}` -> `{comparison.get('end_date')}` ({comparison.get('trading_days', 0)} sessions)",
        f"- Execution: `execution_fill_mode={comparison.get('execution_fill_mode')}`, `apply_execution_slippage={comparison.get('apply_execution_slippage')}` ({comparison.get('round_trip_slippage_bps', 15.0):.1f} bps RT)",
        f"- Cash Yield: PIT `^IRX` (`{comparison.get('cash_yield_source', 'UNKNOWN')}`) net of `{comparison.get('sgov_expense_ratio_annual', SGOV_EXPENSE_RATIO_ANNUAL) * 10_000:.1f}` bps SGOV ER",
        "",
        "| Arm | Final Equity | Total Return | Max DD | Sortino | Trades | Return Ex-Top2 | Profitable Ex-Top2 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for arm_id, arm in (comparison.get("arms", {}) or {}).items():
        ao = arm.get("anti_outlier", {}) or {}
        lines.append(
            f"| `{arm_id}` | ${arm.get('final_equity', 0.0):,.2f} | "
            f"{arm.get('total_return_pct', 0.0):+.2f}% | "
            f"{arm.get('max_drawdown_pct', 0.0):.2f}% | "
            f"{arm.get('sortino_ratio', 0.0):.2f} | "
            f"{arm.get('closed_trades_count', 0)} | "
            f"{ao.get('total_return_ex_top_winners_pct', 0.0):+.2f}% | "
            f"{'YES' if ao.get('profitable_ex_top_winners') else 'NO'} |"
        )
    lines.append("")
    return "\n".join(lines)


def parse_replay_cli_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="SIRIX Autonomous Chronological Historical EOD Replay Engine (historical-replay-v1)"
    )
    parser.add_argument(
        "--start-date",
        required=True,
        type=str,
        help="First trading day of replay window (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--end-date",
        required=True,
        type=str,
        help="Final trading day of replay window (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--epoch-id",
        type=str,
        default=DEFAULT_EPOCH_ID,
        help=f"Target replay epoch identifier (default: {DEFAULT_EPOCH_ID}).",
    )
    parser.add_argument(
        "--confirm-overwrite",
        action="store_true",
        help="Required safety interlock authorizing pre-replay backup and active state overwrite.",
    )
    parser.add_argument(
        "--experiment-mode",
        action="store_true",
        help="Run in isolated Champion vs. Challenger sandbox (zero GCS/Git production mutations; emits Scorecard).",
    )
    parser.add_argument(
        "--experiment-output-dir",
        type=str,
        default=None,
        help="Optional directory for isolated experiment outputs (default: data/experiments/<epoch_id>).",
    )
    parser.add_argument(
        "--resume-mode",
        action="store_true",
        help="Bypass Genesis reset and resume from the next trading day after virtual_portfolio.as_of_date.",
    )
    parser.add_argument(
        "--no-final-telegram-summary",
        action="store_true",
        help="Suppress the consolidated end-of-replay Telegram summary message.",
    )
    parser.add_argument(
        "--inter-day-sleep-sec",
        type=float,
        default=0.5,
        help="Cool-down sleep in seconds between simulated trading days (default: 0.5s with prewarm, 4.0s with --no-prewarm-cache).",
    )
    parser.add_argument(
        "--no-prewarm-cache",
        action="store_true",
        help="Disable one-shot OHLCV pre-warming and run full daily ingestion on every simulated day.",
    )
    parser.add_argument(
        "--execution-fill-mode",
        type=str,
        choices=("next_day_open", "same_day_close"),
        default="next_day_open",
        help="Entry fill pricing model: 'next_day_open' (realistic Open[t+1]) or 'same_day_close' (legacy Close[t]).",
    )
    parser.add_argument(
        "--no-execution-slippage",
        action="store_true",
        help="Disable round-trip execution slippage deduction during replay (enabled by default).",
    )
    parser.add_argument(
        "--champion-baseline-dir",
        type=str,
        default=None,
        help="Optional directory with a prior experiment's virtual_portfolio.json + equity_history.json used as A/B Champion.",
    )
    parser.add_argument(
        "--rocket-staging-arms",
        nargs="?",
        const=",".join(ROCKET_COMPARISON_ARMS),
        default=None,
        type=str,
        help=(
            "Opt-in PRD E.3 Section 8 isolated STAGING comparison. "
            "Pass flag alone for all 3 arms (rocket,qqqm_smh_sma200,trend_rider_2pct) "
            "or a comma-separated subset. Forces isolated experiment mode, next_day_open fills, and slippage."
        ),
    )
    parser.add_argument(
        "--staging-unified-30-35-35",
        action="store_true",
        help=(
            "STAGING-only opt-in shadow candidate: activates Unified 30/35/35 weights "
            "(balanced=30%% 3-Tier, trend_rider=35%% Regime-Gated 3-Tier, rocket=35%% V3 +3.5%% stop/-10.5%% cap) "
            "and forces isolated experiment_mode."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_replay_cli_args(argv)
    settings = get_settings()
    if bool(getattr(args, "staging_unified_30_35_35", False)):
        object.__setattr__(settings, "staging_unified_30_35_35_enabled", True)
    configure_logging(
        settings.log_level,
        explicit_secrets=settings.get_explicit_secrets(),
    )

    try:
        start_d = date.fromisoformat(args.start_date.strip())
        end_d = date.fromisoformat(args.end_date.strip())
    except ValueError as exc:
        logger.error("Invalid ISO date argument: %s", exc)
        return 1

    epoch_id = args.epoch_id.strip() or DEFAULT_EPOCH_ID
    rocket_arms_raw = getattr(args, "rocket_staging_arms", None)
    experiment_mode = (
        bool(args.experiment_mode)
        or bool(rocket_arms_raw)
        or bool(getattr(args, "staging_unified_30_35_35", False))
    )
    exp_dir: Optional[Path] = None
    if experiment_mode:
        exp_dir = (
            Path(args.experiment_output_dir).resolve()
            if args.experiment_output_dir
            else (settings.virtual_portfolio_path.parent / "experiments" / epoch_id).resolve()
        )
        exp_dir.mkdir(parents=True, exist_ok=True)
        # Isolate orchestrator state writes inside exp_dir while preserving read-only OHLCV/universe cache
        os.environ.pop("SIRIX_GCS_BUCKET", None)
        os.environ.pop("GCS_BUCKET_NAME", None)
        settings = settings.model_copy(
            update={
                "virtual_portfolio_path": exp_dir / "virtual_portfolio.json",
                "state_file_path": exp_dir / "virtual_portfolio.json",
            }
        )

    prewarm = not args.no_prewarm_cache
    sleep_sec = (
        DEFAULT_INTER_DAY_SLEEP_SEC
        if (args.no_prewarm_cache and args.inter_day_sleep_sec == 0.5)
        else max(0.0, float(args.inter_day_sleep_sec))
    )

    runner = HistoricalReplayRunner(settings=settings)
    if experiment_mode:
        # Point initial read-only Champion lookup at the real repo data/ before run_replay isolates data_dir
        repo_data_dir = get_settings().virtual_portfolio_path.parent
        runner.data_dir = repo_data_dir
        runner.state_dir = repo_data_dir / "state"

    if rocket_arms_raw:
        requested_arms = [
            a.strip().lower() for a in str(rocket_arms_raw).split(",") if a.strip()
        ]
        try:
            summary = runner.run_rocket_staging_comparison(
                start_date=start_d,
                end_date=end_d,
                epoch_id=epoch_id,
                arms=requested_arms,
                experiment_output_dir=exp_dir,
                execution_fill_mode=str(args.execution_fill_mode),
                apply_execution_slippage=not bool(args.no_execution_slippage),
                prewarm_cache=prewarm,
                inter_day_sleep_sec=sleep_sec,
            )
        except ValueError as exc:
            logger.error("%s", exc)
            return 1
        logger.info("Rocket STAGING Comparison Summary: %s", json.dumps(summary))
        return 0

    try:
        summary = runner.run_replay(
            start_date=start_d,
            end_date=end_d,
            epoch_id=epoch_id,
            confirm_overwrite=bool(args.confirm_overwrite),
            resume_mode=bool(args.resume_mode),
            send_final_telegram_summary=not bool(args.no_final_telegram_summary),
            inter_day_sleep_sec=sleep_sec,
            prewarm_cache=prewarm,
            experiment_mode=experiment_mode,
            experiment_output_dir=exp_dir,
            execution_fill_mode=str(args.execution_fill_mode),
            apply_execution_slippage=not bool(args.no_execution_slippage),
            champion_baseline_dir=(
                Path(args.champion_baseline_dir).resolve() if args.champion_baseline_dir else None
            ),
        )
    except ReplaySafetyInterlockError as exc:
        logger.error("%s", exc)
        return 1

    logger.info("Historical EOD Replay Summary: %s", json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
