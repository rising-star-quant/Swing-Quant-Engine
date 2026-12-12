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
    from src.main import (
        HEARTBEAT_RUN_TYPE_EOD,
        QuantPipelineOrchestrator,
        atomic_write_json,
        configure_logging,
        is_nyse_trading_day,
    )
    from src.notifier import TelegramNotifier
    from src.schemas import (
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        MultiTenantStateStoreSchema,
        StyleLensId,
        VirtualPortfolioLedgerSchema,
    )
    from src.storage import (
        DEFAULT_ADMIN_USER_ID,
        StatelessGCSStateReader,
    )
except ImportError:
    from config import SystemSettings, get_settings, load_index_registry  # type: ignore[no-redef]
    from main import (  # type: ignore[no-redef]
        HEARTBEAT_RUN_TYPE_EOD,
        QuantPipelineOrchestrator,
        atomic_write_json,
        configure_logging,
        is_nyse_trading_day,
    )
    from notifier import TelegramNotifier  # type: ignore[no-redef]
    from schemas import (  # type: ignore[no-redef]
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        MultiTenantStateStoreSchema,
        StyleLensId,
        VirtualPortfolioLedgerSchema,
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
        genesis_portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}
        for lid in STYLE_LENS_ORDER:
            policy = DEFAULT_STYLE_POLICIES[lid]
            pid = LENS_PORTFOLIO_IDS[lid]
            genesis_portfolios[pid] = VirtualPortfolioLedgerSchema(
                portfolio_id=pid,
                user_id=DEFAULT_ADMIN_USER_ID,
                portfolio_name=f"SIRIX {policy.display_name} ({epoch_id})",
                lens_id=lid,
                as_of_date=genesis_date,
                cash_balance=clean_equity,
                total_equity=clean_equity,
                max_portfolio_heat_pct=policy.max_portfolio_heat_fraction,
                max_concurrent_positions=policy.max_open_positions,
                subscribed_indices=list(active_index_ids),
                open_positions={},
                closed_trades_audit=[],
            )

        genesis_state = MultiTenantStateStoreSchema(
            schema_version="1.0.0",
            epoch_id=epoch_id,
            last_updated_utc=datetime.now(timezone.utc),
            index_registry=registry,
            tenant_portfolios=genesis_portfolios,
        )

        self.orchestrator.state_repo.save_state(genesis_state)
        vp_dict = json.loads(genesis_state.model_dump_json())
        atomic_write_json(self.data_dir / "virtual_portfolio.json", vp_dict)
        atomic_write_json(self.state_dir / "virtual_portfolio.json", vp_dict)

        genesis_point = {
            "date": genesis_date.isoformat(),
            "raw_portfolio_value": clean_equity,
            "portfolio_nav": clean_equity,
            "sniper_nav": clean_equity,
            "balanced_nav": clean_equity,
            "trend_rider_nav": clean_equity,
            "sniper_return_pct": 0.0,
            "balanced_return_pct": 0.0,
            "trend_rider_return_pct": 0.0,
            "benchmark_iwm_norm": 100.0,
            "benchmark_mdy_norm": 100.0,
            "epoch_id": epoch_id,
        }
        self._persist_equity_history([genesis_point])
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
            "epoch_id": epoch_id,
        }

        day_str = trading_day.isoformat()
        for idx, existing in enumerate(equity_points):
            if str(existing.get("date", ""))[:10] == day_str:
                equity_points[idx] = point
                return
        equity_points.append(point)
        equity_points.sort(key=lambda item: str(item.get("date", "")))

    def _persist_equity_history(self, equity_points: List[Dict[str, Any]]) -> None:
        """Writes equity_history.json and equity_curve.json locally and atomically to GCS."""
        payload = {"points": equity_points}
        atomic_write_json(self.data_dir / "equity_curve.json", payload)
        atomic_write_json(self.state_dir / "equity_curve.json", payload)
        atomic_write_json(self.state_dir / "equity_history.json", payload)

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
    ) -> None:
        """
        Stamps `epoch_id` on state, updates heartbeat with `run_type=EOD`, and persists
        virtual_portfolio, equity_history, equity_curve, and heartbeat atomically to disk & GCS.
        """
        if state.epoch_id != epoch_id:
            state = state.model_copy(update={"epoch_id": epoch_id})
            self.orchestrator.state_repo.save_state(state)

        vp_dict = json.loads(state.model_dump_json())
        atomic_write_json(self.data_dir / "virtual_portfolio.json", vp_dict)
        atomic_write_json(self.state_dir / "virtual_portfolio.json", vp_dict)

        self._persist_equity_history(equity_points)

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
    ) -> Optional[Dict[str, List[str]]]:
        """
        Pre-warms the local Parquet OHLCV cache once through `end_date` so subsequent
        replay days slice strictly point-in-time (`date <= trading_day`) from Parquet
        with zero redundant upstream HTTP calls and zero look-ahead bias.

        Fast-path: if the restored Parquet cache already has >= 90% of `active_universe.json`
        constituents and core benchmarks (`IWM`, `MDY`) settled through `>= end_date`,
        skip upstream network ingestion completely (resilient to weekend API maintenance).
        """
        try:
            cached_universe = self.orchestrator.ingestion_pipeline._load_active_universe_cache()
        except Exception:
            cached_universe = None

        if cached_universe:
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
                settled = sum(
                    1
                    for t in all_tickers
                    if (self.orchestrator.market_repo.get_latest_cached_date(t) or date.min) >= end_date
                )
                coverage = settled / float(len(all_tickers))
                if bench_ready and coverage >= 0.90:
                    logger.info(
                        "Parquet cache already warm through %s (coverage=%.1f%%, %d/%d tickers + IWM/MDY); "
                        "skipping upstream network ingestion.",
                        end_date.isoformat(),
                        coverage * 100.0,
                        settled,
                        len(all_tickers),
                    )
                    return cached_universe

        logger.info(
            "Pre-warming OHLCV Parquet cache once through end_date=%s for point-in-time replay...",
            end_date.isoformat(),
        )
        return execute_with_rate_limit_retry(
            lambda: self.orchestrator.run_ingest_stage(
                as_of_date=end_date,
                retry_attempts=2,
                retry_backoff_sec=30,
            ),
            sleep_fn=self.sleep_fn,
        )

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
    ) -> Dict[str, Any]:
        """
        Executes the full chronological historical EOD replay from `start_date` to `end_date`.
        """
        if not confirm_overwrite:
            raise ReplaySafetyInterlockError(
                "REPLAY_ABORTED: confirm_overwrite must be explicitly set to True "
                "before mutating active portfolio state."
            )

        trading_days = resolve_nyse_trading_days(start_date, end_date)
        if not trading_days:
            raise ValueError(
                f"No valid NYSE trading days found between {start_date.isoformat()} "
                f"and {end_date.isoformat()}."
            )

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
            backup_key = self.backup_production_state()
            genesis_anchor = trading_days[0] - timedelta(days=1)
            self.initialize_genesis_state(
                epoch_id=epoch_id,
                genesis_date=genesis_anchor,
            )
            equity_points = self._read_existing_equity_history()

        preloaded_universe: Optional[Dict[str, List[str]]] = None
        if prewarm_cache and remaining_days:
            preloaded_universe = self._prewarm_ohlcv_window(end_date=trading_days[-1])

        iwm_base = self._get_benchmark_close("IWM", trading_days[0])
        mdy_base = self._get_benchmark_close("MDY", trading_days[0])

        total_days = len(trading_days)
        completed_before = total_days - len(remaining_days)
        days_executed = 0
        latest_state = self.orchestrator.state_repo.load_state()

        for offset, trading_day in enumerate(remaining_days, start=1):
            day_index = completed_before + offset
            cycle_result = execute_with_rate_limit_retry(
                lambda d=trading_day: self.orchestrator.run_daily_cycle(
                    as_of_date=d,
                    retry_attempts=2,
                    retry_backoff_sec=30,
                    skip_telegram=True,
                    skip_ingestion=prewarm_cache,
                    preloaded_constituents_map=preloaded_universe,
                ),
                sleep_fn=self.sleep_fn,
            )

            latest_state = self.orchestrator.state_repo.load_state()
            if iwm_base is None:
                iwm_base = self._get_benchmark_close("IWM", trading_day)
            if mdy_base is None:
                mdy_base = self._get_benchmark_close("MDY", trading_day)

            self._upsert_equity_point(
                equity_points,
                trading_day=trading_day,
                epoch_id=epoch_id,
                state=latest_state,
                iwm_base=iwm_base,
                mdy_base=mdy_base,
            )
            self._persist_checkpoint(
                state=latest_state,
                epoch_id=epoch_id,
                trading_day=trading_day,
                equity_points=equity_points,
                cycle_result=cycle_result if isinstance(cycle_result, dict) else {},
            )

            progress_line = format_replay_progress_line(
                day_index=day_index,
                total_days=total_days,
                trading_day=trading_day,
                state=latest_state,
            )
            print(progress_line, flush=True)
            logger.info(progress_line)

            days_executed += 1
            gc.collect()

            if inter_day_sleep_sec > 0 and offset < len(remaining_days):
                self.sleep_fn(inter_day_sleep_sec)

        telegram_sent = False
        if send_final_telegram_summary:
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

        try:
            self.orchestrator.trigger_cloud_run_cache_invalidation(strict=False)
        except Exception as exc:
            logger.debug("Cloud Run cache invalidation skipped: %s", exc)

        return {
            "status": "COMPLETED",
            "epoch_id": epoch_id,
            "start_date": trading_days[0].isoformat(),
            "end_date": trading_days[-1].isoformat(),
            "total_trading_days": total_days,
            "days_executed": days_executed,
            "resume_mode": resume_mode,
            "backup_key": backup_key,
            "telegram_summary_sent": telegram_sent,
            "equity_points_count": len(equity_points),
        }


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
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_replay_cli_args(argv)
    settings = get_settings()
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

    prewarm = not args.no_prewarm_cache
    sleep_sec = (
        DEFAULT_INTER_DAY_SLEEP_SEC
        if (args.no_prewarm_cache and args.inter_day_sleep_sec == 0.5)
        else max(0.0, float(args.inter_day_sleep_sec))
    )

    runner = HistoricalReplayRunner(settings=settings)
    try:
        summary = runner.run_replay(
            start_date=start_d,
            end_date=end_d,
            epoch_id=args.epoch_id.strip() or DEFAULT_EPOCH_ID,
            confirm_overwrite=bool(args.confirm_overwrite),
            resume_mode=bool(args.resume_mode),
            send_final_telegram_summary=not bool(args.no_final_telegram_summary),
            inter_day_sleep_sec=sleep_sec,
            prewarm_cache=prewarm,
        )
    except ReplaySafetyInterlockError as exc:
        logger.error("%s", exc)
        return 1

    logger.info("Historical EOD Replay Summary: %s", json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
