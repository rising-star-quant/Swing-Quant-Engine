from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import html
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence
from urllib import error as urllib_error, request as urllib_request
from uuid import UUID

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.config import SystemSettings, configure_logging, get_settings, load_index_registry
from src.main import (
    DEFAULT_ADMIN_PORTFOLIO_ID,
    DEFAULT_ADMIN_USER_ID,
    PRIMARY_SIRIX_USER_ID,
    SirixCloudExporter,
    _extract_secret_str,
    load_user_guardrails,
)
from src.market_time import resolve_t0_date
from src.notifier import TelegramNotifier
from src.schemas import (
    DEFAULT_STYLE_POLICIES,
    LENS_PORTFOLIO_IDS,
    STYLE_LENS_ORDER,
    IndexConfigSchema,
    MultiTenantStateStoreSchema,
    StyleLensId,
    TripleBarrierPositionSchema,
    VirtualPortfolioLedgerSchema,
)
from src.storage import (
    GCSStateStorageManager,
    JsonPortfolioStateRepository,
    MalformedStateError,
)

logger = logging.getLogger("SwingQuantEngine.EpochReset")

VALID_RESET_CONFIRMATIONS = ("RESET", "RESET_PORTFOLIO_100K")


# =============================================================================
# 1. CONTINUOUS TIME-WEIGHTED RETURN (TWR) & EPOCH LEDGER HELPERS
# =============================================================================


def compute_twr_continuity_point(
    existing_history: Sequence[Dict[str, Any]],
    trading_date: date,
    starting_equity: float,
    epoch_id: int,
    closing_equity_before_reset: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """
    Appends an Epoch Reset boundary point to `equity_history.json` while preserving
    continuous Time-Weighted Return (`cumulative_twr_pct`) across the capital rebase.

    Mathematical Invariant:
    When capital is re-indexed to `starting_equity` ($100,000.00) at an epoch boundary,
    the rebase itself has 0.0% sub-period return (`r_t = 0.0`), so `cumulative_twr_pct`
    carry-forwards continuously from the prior session without an artificial jump or drop.
    """
    history_list: List[Dict[str, Any]] = [
        dict(pt) for pt in existing_history if isinstance(pt, dict)
    ]

    last_cum_twr_pct = 0.0
    last_iwm_norm = 100.0
    last_mdy_norm = 100.0
    if history_list:
        last_pt = history_list[-1]
        if "cumulative_twr_pct" in last_pt and last_pt["cumulative_twr_pct"] is not None:
            last_cum_twr_pct = float(last_pt["cumulative_twr_pct"])
        elif "portfolio_nav" in last_pt and last_pt["portfolio_nav"]:
            first_nav = float(history_list[0].get("portfolio_nav", starting_equity) or starting_equity)
            if first_nav > 0:
                last_nav = (
                    float(closing_equity_before_reset)
                    if closing_equity_before_reset is not None
                    else float(last_pt["portfolio_nav"])
                )
                last_cum_twr_pct = round(((last_nav / first_nav) - 1.0) * 100.0, 4)
        last_iwm_norm = float(last_pt.get("benchmark_iwm_norm", 100.0) or 100.0)
        last_mdy_norm = float(last_pt.get("benchmark_mdy_norm", 100.0) or 100.0)

    boundary_point: Dict[str, Any] = {
        "date": trading_date.isoformat(),
        "epoch_id": int(epoch_id),
        "is_epoch_reset_boundary": True,
        "closing_equity_before_reset": (
            round(float(closing_equity_before_reset), 2)
            if closing_equity_before_reset is not None
            else None
        ),
        "portfolio_nav": round(float(starting_equity), 2),
        "cash_balance": round(float(starting_equity), 2),
        "sub_period_return_pct": 0.0,
        "cumulative_twr_pct": round(float(last_cum_twr_pct), 4),
        "benchmark_iwm_norm": round(float(last_iwm_norm), 4),
        "benchmark_mdy_norm": round(float(last_mdy_norm), 4),
        "heat_pct": 0.0,
    }
    history_list.append(boundary_point)
    return history_list


def format_epoch_reset_telegram_html(
    epoch_id: int,
    epoch_alias: str,
    reset_timestamp_utc: str,
    trading_date: date,
    closing_equity_before_reset: Optional[float],
    starting_equity: float,
    liquidated_positions: Sequence[TripleBarrierPositionSchema],
    triggered_by: str,
    dry_run: bool = False,
) -> str:
    """
    Formats the E.1/E.2 Portfolio Epoch Reset executive notification in strict
    Telegram HTML (`parse_mode="HTML"`).
    """
    safe_alias = html.escape(epoch_alias, quote=True)
    safe_trigger = html.escape(triggered_by, quote=True)
    dry_badge = "[DRY-RUN] " if dry_run else ""
    prev_eq_str = (
        f"${closing_equity_before_reset:,.2f}"
        if closing_equity_before_reset is not None
        else "N/A (Genesis)"
    )

    lines: List[str] = [
        f"🔄 <b>{dry_badge}SIRIX PORTFOLIO EPOCH RESET — EPOCH #{epoch_id} ({safe_alias})</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"<b>Epoch ID:</b> <code>#{epoch_id}</code> — <b>{safe_alias}</b>",
        f"<b>UTC Timestamp:</b> <code>{html.escape(reset_timestamp_utc, quote=True)}</code>",
        f"<b>Settlement Date (T_0):</b> <code>{trading_date.isoformat()}</code>",
        f"<b>Triggered By:</b> <code>{safe_trigger}</code>",
        f"<b>Closing Equity (Prior Epoch):</b> <code>{prev_eq_str}</code>",
        f"<b>New Baseline Equity:</b> <code>${starting_equity:,.2f} (100.0% Cash)</code>",
        f"<b>Style Parliament Lenses Reset:</b> <code>🎯 Sniper | ⚖️ Balanced | 🌊 Trend Rider ($100,000.00 each)</code>",
        f"<b>Positions Liquidated:</b> <code>{len(liquidated_positions)} (SYSTEM_LIQUIDATION)</code>",
        f"<b>Portfolio Heat:</b> <code>0.00%</code> | <b>Kill-Switch:</b> <code>ARMED_READY</code>",
    ]

    if liquidated_positions:
        lines.append("")
        lines.append("<b>📤 Liquidated Positions Audit (Prior Epoch):</b>")
        for pos in liquidated_positions:
            ticker_esc = html.escape(pos.ticker, quote=True)
            pnl_usd = pos.unrealized_pnl_dollars
            pnl_pct = pos.unrealized_pnl_pct * 100.0
            sign = "+" if pnl_usd >= 0 else ""
            lines.append(
                f"• <b>{ticker_esc}</b>: <code>{pos.shares} sh @ ${pos.current_price:.2f}</code> "
                f"(Entry <code>${pos.entry_price:.2f}</code> | PnL <code>{sign}${pnl_usd:,.2f} / {sign}{pnl_pct:.2f}%</code>)"
            )

    return "\n".join(lines)


def trigger_cache_invalidation_webhook(
    webhook_url: Optional[str] = None,
    internal_token: Optional[str] = None,
    epoch_id: Optional[int] = None,
    state_revision_id: Optional[str] = None,
    timeout_sec: float = 10.0,
    opener: Callable[..., Any] = urllib_request.urlopen,
) -> bool:
    """
    Dispatches an authenticated `POST /api/internal/invalidate-cache` (or
    `/api/internal/trigger-eod`) webhook to Cloud Run so Layer 2 & Layer 3 caches
    are invalidated immediately after an Epoch Reset.
    Strictly non-blocking: logs a warning and returns False if unconfigured or unreachable.
    """
    raw_url = (
        webhook_url
        or os.getenv("CLOUD_RUN_CACHE_INVALIDATION_URL", "").strip()
        or os.getenv("CLOUD_RUN_WEBHOOK_URL", "").strip()
        or os.getenv("SIRIX_CLOUD_RUN_URL", "").strip()
    )
    if not raw_url:
        logger.info("Cloud Run cache invalidation webhook URL not configured; skipping HTTP push.")
        return False

    if raw_url.endswith("/"):
        raw_url = raw_url.rstrip("/")
    if not raw_url.endswith("/api/internal/invalidate-cache") and not raw_url.endswith(
        "/api/internal/trigger-eod"
    ):
        target_url = f"{raw_url}/api/internal/invalidate-cache"
    else:
        target_url = raw_url

    token = (
        internal_token
        or os.getenv("INTERNAL_WEBHOOK_TOKEN", "").strip()
        or os.getenv("EOD_WEBHOOK_SECRET", "").strip()
    )

    headers: Dict[str, str] = {
        "Content-Type": "application/json",
        "Cache-Control": "no-cache, no-store, must-revalidate",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-Internal-Webhook-Token"] = token

    body_bytes = json.dumps(
        {
            "event": "PORTFOLIO_EPOCH_RESET",
            "epoch_id": epoch_id,
            "state_revision_id": state_revision_id,
            "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
    ).encode("utf-8")

    req = urllib_request.Request(
        target_url,
        data=body_bytes,
        headers=headers,
        method="POST",
    )
    try:
        with opener(req, timeout=timeout_sec) as resp:
            status_code = getattr(resp, "status", 200)
            logger.info(
                f"Cloud Run cache invalidation webhook succeeded ({target_url}, HTTP {status_code})."
            )
            return 200 <= int(status_code) < 300
    except (urllib_error.URLError, urllib_error.HTTPError, TimeoutError, OSError) as exc:
        logger.warning(
            f"Non-blocking Cloud Run cache invalidation webhook failed ({target_url}): {exc}"
        )
        return False


# =============================================================================
# 2. CORE PORTFOLIO EPOCH RESET ORCHESTRATOR (EXTENSIONS E.1 & E.2)
# =============================================================================


def execute_portfolio_epoch_reset(
    epoch_alias: str,
    confirm_reset: str,
    starting_equity: float = 100_000.0,
    triggered_by: str = "MANUAL_GHA_DISPATCH",
    target_date: Optional[date] = None,
    dry_run: bool = False,
    settings: Optional[SystemSettings] = None,
    storage_manager: Optional[GCSStateStorageManager] = None,
    notifier: Optional[TelegramNotifier] = None,
    webhook_opener: Callable[..., Any] = urllib_request.urlopen,
) -> Dict[str, Any]:
    """
    Executes the E.1/E.2 Portfolio Epoch Reset & Multi-Layer Cache Invalidation flow:
    1. Enforces explicit confirmation (`confirm_reset in ("RESET", "RESET_PORTFOLIO_100K")`)
       and non-empty `epoch_alias`.
    2. Captures pre-reset snapshot of all open positions across all portfolios/lenses
       (`SYSTEM_LIQUIDATION`), prior closing equity, and active epoch history.
    3. If `not dry_run`, backs up current state files to:
       - Local: `data/backups/pre_reset_epoch_{old_id}_{timestamp}/`
       - GCS: `backups/pre_reset_epoch_{old_id}_{timestamp}/`
    4. Increments `epoch_id = old_epoch_id + 1`, generates a new `state_revision_id`,
       closes the previous epoch entry, and appends the new Epoch record to
       `portfolio_epochs.json`.
    5. Simultaneously initializes/resets all three Style Parliament lenses
       (`sniper`, `balanced`, `trend_rider`) to `$100,000.00` cash & `$100,000.00`
       equity with `0` open positions and `0.0%` heat under the same synchronized
       `epoch_id` and `state_revision_id`.
    6. Appends a TWR-continuous epoch boundary point to `equity_history.json` and
       resets the active epoch curve `equity_curve.json` to a single `$100,000.00` point.
    7. Atomically writes all state artifacts with `Cache-Control: no-cache, no-store, must-revalidate, max-age=0`,
       triggers the Cloud Run `/api/internal/invalidate-cache` webhook, and dispatches
       the Telegram HTML notification.
    """
    normalized_confirm = (confirm_reset or "").strip()
    if normalized_confirm not in VALID_RESET_CONFIRMATIONS:
        raise ValueError(
            f"PORTFOLIO_EPOCH_RESET_ABORTED: Invalid confirmation token '{confirm_reset}'. "
            f"Expected 'RESET' or 'RESET_PORTFOLIO_100K'."
        )

    cleaned_alias = (epoch_alias or "").strip()
    if not cleaned_alias:
        raise ValueError("PORTFOLIO_EPOCH_RESET_ABORTED: epoch_alias must be a non-empty string.")

    if starting_equity <= 0.0:
        raise ValueError(f"starting_equity must be strictly positive (got {starting_equity}).")

    cfg = settings if settings is not None else get_settings()
    effective_dry_run = bool(dry_run) or bool(cfg.dry_run)
    target_t0 = resolve_t0_date(target_date)
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    compact_ts = now_utc.strftime("%Y%m%dT%H%M%SZ")

    data_dir = cfg.virtual_portfolio_path.parent
    state_dir = data_dir / "state"
    storage = (
        storage_manager
        if storage_manager is not None
        else GCSStateStorageManager(settings=cfg, local_data_dir=data_dir)
    )
    state_repo = JsonPortfolioStateRepository(
        state_file_path=cfg.virtual_portfolio_path,
        settings=cfg,
    )

    # 1. Load existing virtual portfolio state to inspect prior equity & open positions
    existing_state: Optional[MultiTenantStateStoreSchema] = None
    try:
        existing_state, _ = storage.read_virtual_portfolio()
    except MalformedStateError:
        try:
            existing_state = state_repo.load_state()
        except Exception:
            existing_state = None

    liquidated_positions: List[TripleBarrierPositionSchema] = []
    closing_equity_before_reset: Optional[float] = None
    seen_position_keys: set[tuple[str, str]] = set()
    primary_user_id: UUID = DEFAULT_ADMIN_USER_ID

    if existing_state is not None and existing_state.tenant_portfolios:
        balanced_ledger = existing_state.get_lens_portfolio("balanced")
        primary_ledger = (
            balanced_ledger
            if balanced_ledger is not None
            else next(iter(existing_state.tenant_portfolios.values()))
        )
        primary_user_id = primary_ledger.user_id
        closing_equity_before_reset = round(float(primary_ledger.total_equity), 2)
        for ledger in existing_state.tenant_portfolios.values():
            for pos in ledger.open_positions.values():
                pos_key = (str(ledger.lens_id or ledger.portfolio_id), pos.ticker)
                if pos_key not in seen_position_keys:
                    seen_position_keys.add(pos_key)
                    liquidated_positions.append(pos)

    # 2. Load existing portfolio_epochs.json to determine old_epoch_id and new_epoch_id
    epochs_doc, _ = storage.read_portfolio_epochs()
    raw_epochs_list = list(epochs_doc.get("epochs", []))
    if raw_epochs_list:
        old_epoch_id = max(int(ep.get("epoch_id", 1)) for ep in raw_epochs_list)
    else:
        old_epoch_id = int(epochs_doc.get("active_epoch_id", 1) or 1)

    new_epoch_id = old_epoch_id + 1 if existing_state is not None else max(1, old_epoch_id)
    if existing_state is not None and new_epoch_id <= old_epoch_id:
        new_epoch_id = old_epoch_id + 1

    state_revision_id = f"epoch_{new_epoch_id}_{compact_ts}"
    backup_folder_name = f"pre_reset_epoch_{old_epoch_id}_{compact_ts}"

    # 3. Close previous epoch metadata and append new Epoch entry
    updated_epochs: List[Dict[str, Any]] = []
    for ep in raw_epochs_list:
        ep_copy = dict(ep)
        if int(ep_copy.get("epoch_id", 0)) == old_epoch_id and ep_copy.get("closed_at_utc") is None:
            prior_start = float(ep_copy.get("starting_equity", 100_000.0) or 100_000.0)
            closing_eq = (
                closing_equity_before_reset
                if closing_equity_before_reset is not None
                else prior_start
            )
            ep_copy["closed_at_utc"] = now_iso
            ep_copy["closing_equity_before_reset"] = round(closing_eq, 2)
            ep_copy["epoch_return_pct"] = (
                round(((closing_eq / prior_start) - 1.0) * 100.0, 4)
                if prior_start > 0
                else 0.0
            )
        updated_epochs.append(ep_copy)

    new_epoch_record: Dict[str, Any] = {
        "epoch_id": new_epoch_id,
        "epoch_alias": cleaned_alias,
        "reset_timestamp_utc": now_iso,
        "as_of_date": target_t0.isoformat(),
        "closing_equity_before_reset": closing_equity_before_reset,
        "starting_equity": round(float(starting_equity), 2),
        "positions_liquidated_count": len(liquidated_positions),
        "liquidated_tickers": [pos.ticker for pos in liquidated_positions],
        "style_lenses_synchronized": list(STYLE_LENS_ORDER),
        "triggered_by": triggered_by,
        "closed_at_utc": None,
        "epoch_return_pct": 0.0,
    }
    updated_epochs.append(new_epoch_record)

    new_epochs_doc: Dict[str, Any] = {
        "active_epoch_id": new_epoch_id,
        "active_epoch_alias": cleaned_alias,
        "state_revision_id": state_revision_id,
        "last_reset_timestamp_utc": now_iso,
        "epochs": updated_epochs,
    }

    # 4. Build clean $100,000.00 MultiTenantStateStoreSchema for all 3 Style Parliament lenses
    if cfg.index_registry_path.is_file():
        registry = load_index_registry(cfg.index_registry_path)
    elif existing_state is not None and existing_state.index_registry:
        registry = dict(existing_state.index_registry)
    else:
        registry = load_index_registry(cfg.index_registry_path)

    rearmed_registry: Dict[str, IndexConfigSchema] = {}
    for idx_id, idx_cfg in registry.items():
        should_activate = True if idx_id in ("RUT_2000", "SP_400") else idx_cfg.is_active
        rearmed_registry[idx_id] = idx_cfg.model_copy(update={"is_active": should_activate})

    active_index_ids = [
        idx_id for idx_id, idx_cfg in rearmed_registry.items() if idx_cfg.is_active
    ] or ["RUT_2000", "SP_400"]

    clean_equity = round(float(starting_equity), 2)
    reset_portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}

    # Always synchronize and reset all 3 canonical Style Parliament lenses
    for lens_id in STYLE_LENS_ORDER:
        policy = DEFAULT_STYLE_POLICIES[lens_id]
        lens_uuid = LENS_PORTFOLIO_IDS[lens_id]
        existing_lens = (
            existing_state.get_lens_portfolio(lens_id)
            if existing_state is not None
            else None
        )
        owner_uid = (
            existing_lens.user_id if existing_lens is not None else primary_user_id
        )
        reset_portfolios[lens_uuid] = VirtualPortfolioLedgerSchema(
            portfolio_id=lens_uuid,
            user_id=owner_uid,
            portfolio_name=policy.display_name,
            lens_id=lens_id,
            as_of_date=target_t0,
            cash_balance=clean_equity,
            total_equity=clean_equity,
            max_portfolio_heat_pct=policy.max_portfolio_heat_fraction,
            max_concurrent_positions=policy.max_open_positions,
            max_position_notional_pct=policy.max_position_notional_pct,
            subscribed_indices=active_index_ids,
            open_positions={},
            closed_trades_audit=[],
        )

    # Preserve and reset any additional custom tenant portfolios not part of the 3 canonical lens UUIDs
    if existing_state is not None and existing_state.tenant_portfolios:
        canonical_lens_uuids = set(LENS_PORTFOLIO_IDS.values())
        for existing_ledger in existing_state.tenant_portfolios.values():
            if (
                existing_ledger.portfolio_id not in canonical_lens_uuids
                and existing_ledger.lens_id not in STYLE_LENS_ORDER
            ):
                reset_portfolios[existing_ledger.portfolio_id] = (
                    VirtualPortfolioLedgerSchema(
                        portfolio_id=existing_ledger.portfolio_id,
                        user_id=existing_ledger.user_id,
                        portfolio_name=existing_ledger.portfolio_name,
                        lens_id=existing_ledger.lens_id,
                        as_of_date=target_t0,
                        cash_balance=clean_equity,
                        total_equity=clean_equity,
                        max_portfolio_heat_pct=existing_ledger.max_portfolio_heat_pct,
                        max_concurrent_positions=existing_ledger.max_concurrent_positions,
                        max_position_notional_pct=existing_ledger.max_position_notional_pct,
                        subscribed_indices=active_index_ids,
                        open_positions={},
                        closed_trades_audit=[],
                    )
                )

    reset_state = MultiTenantStateStoreSchema(
        schema_version=existing_state.schema_version if existing_state is not None else "1.0.0",
        epoch_id=str(new_epoch_id),
        state_revision_id=state_revision_id,
        last_updated_utc=now_utc,
        index_registry=rearmed_registry,
        tenant_portfolios=reset_portfolios,
    )

    # 5. Compute active epoch equity_curve.json and continuous TWR equity_history.json
    existing_history, _ = storage.read_equity_history()
    updated_equity_history = compute_twr_continuity_point(
        existing_history=existing_history,
        trading_date=target_t0,
        starting_equity=clean_equity,
        epoch_id=new_epoch_id,
        closing_equity_before_reset=closing_equity_before_reset,
    )
    active_epoch_curve: List[Dict[str, Any]] = [
        {
            "date": target_t0.isoformat(),
            "epoch_id": new_epoch_id,
            "portfolio_nav": clean_equity,
            "cash_balance": clean_equity,
            "benchmark_iwm_norm": 100.0,
            "benchmark_mdy_norm": 100.0,
            "heat_pct": 0.0,
        }
    ]
    state_revision_manifest: Dict[str, Any] = {
        "epoch_id": new_epoch_id,
        "epoch_alias": cleaned_alias,
        "state_revision_id": state_revision_id,
        "reset_timestamp_utc": now_iso,
        "as_of_date": target_t0.isoformat(),
        "total_equity": clean_equity,
        "cash_balance": clean_equity,
        "open_positions_count": 0,
        "portfolio_heat_pct": 0.0,
        "kill_switch_status": "ARMED_READY",
        "kill_switch_active": False,
        "style_parliament": {
            lens_id: {
                "portfolio_id": str(LENS_PORTFOLIO_IDS[lens_id]),
                "display_name": DEFAULT_STYLE_POLICIES[lens_id].display_name,
                "cash_balance": clean_equity,
                "total_equity": clean_equity,
                "open_positions_count": 0,
                "portfolio_heat_pct": 0.0,
            }
            for lens_id in STYLE_LENS_ORDER
        },
    }
    reset_telemetry_payload: Dict[str, Any] = {
        "epoch_id": new_epoch_id,
        "epoch_alias": cleaned_alias,
        "state_revision_id": state_revision_id,
        "last_successful_eod_timestamp": now_iso,
        "last_updated_utc": now_iso,
        "eod_status": "HEALTHY",
        "kill_switch_status": "ARMED_READY",
        "kill_switch_active": False,
        "trading_date": target_t0.isoformat(),
        "last_trading_date_processed": target_t0.isoformat(),
        "current_portfolio_heat_pct": 0.0,
        "portfolio_heat_pct": 0.0,
        "open_positions_count": 0,
        "total_equity": clean_equity,
        "cash_balance": clean_equity,
        "failure_reason": None,
    }

    backups_created: List[str] = []
    webhook_notified = False
    telegram_notified = False

    if not effective_dry_run:
        # 6A. Create pre-reset backup snapshot locally and in GCS
        local_backup_dir = data_dir / "backups" / backup_folder_name
        local_backup_dir.mkdir(parents=True, exist_ok=True)
        candidate_files_to_backup = [
            cfg.virtual_portfolio_path,
            state_dir / "virtual_portfolio.json",
            state_dir / "state.json",
            state_dir / "portfolio_epochs.json",
            state_dir / "equity_curve.json",
            state_dir / "equity_history.json",
            state_dir / "eod_telemetry.json",
            state_dir / "eod_heartbeat.json",
        ]
        seen_paths: set[Path] = set()
        for src_file in candidate_files_to_backup:
            resolved_src = src_file.resolve()
            if resolved_src in seen_paths or not resolved_src.is_file():
                continue
            seen_paths.add(resolved_src)
            dest_file = local_backup_dir / resolved_src.name
            JsonPortfolioStateRepository._write_text_atomically(
                dest_file,
                resolved_src.read_text(encoding="utf-8"),
            )
            backups_created.append(str(dest_file))

        gcs_backed_up = storage.backup_objects_in_gcs(
            backup_prefix=f"backups/{backup_folder_name}",
            object_names=(
                "state/virtual_portfolio.json",
                "state/state.json",
                "state/portfolio_epochs.json",
                "state/equity_curve.json",
                "state/equity_history.json",
                "state/eod_telemetry.json",
                "state/eod_heartbeat.json",
            ),
        )
        backups_created.extend(gcs_backed_up)

        # 6B. Atomically persist canonical state files locally and to GCS with no-cache headers
        state_dir.mkdir(parents=True, exist_ok=True)
        state_repo.save_state(reset_state)
        if cfg.virtual_portfolio_path.resolve() != (state_dir / "virtual_portfolio.json").resolve():
            JsonPortfolioStateRepository(
                state_file_path=state_dir / "virtual_portfolio.json",
                settings=cfg,
            ).save_state(reset_state)

        virtual_portfolio_dict = json.loads(reset_state.model_dump_json())
        storage.write_json_atomically(
            "state/virtual_portfolio.json",
            virtual_portfolio_dict,
            local_path=state_dir / "virtual_portfolio.json",
        )
        storage.write_json_atomically(
            "state/state.json",
            state_revision_manifest,
            local_path=state_dir / "state.json",
        )
        storage.write_json_atomically(
            "state/portfolio_epochs.json",
            new_epochs_doc,
            local_path=state_dir / "portfolio_epochs.json",
        )
        storage.write_json_atomically(
            "portfolio_epochs.json",
            new_epochs_doc,
            local_path=data_dir / "portfolio_epochs.json",
        )
        storage.write_json_atomically(
            "state/equity_curve.json",
            active_epoch_curve,
            local_path=state_dir / "equity_curve.json",
        )
        storage.write_json_atomically(
            "state/equity_history.json",
            updated_equity_history,
            local_path=state_dir / "equity_history.json",
        )
        storage.write_json_atomically(
            "equity_history.json",
            updated_equity_history,
            local_path=data_dir / "equity_history.json",
        )
        storage.write_json_atomically(
            "state/eod_telemetry.json",
            reset_telemetry_payload,
            local_path=state_dir / "eod_telemetry.json",
        )
        state_repo.save_eod_heartbeat(
            state=reset_state,
            trading_date=target_t0,
            eod_status="HEALTHY",
        )
        storage.write_json_atomically(
            "state/eod_heartbeat.json",
            reset_telemetry_payload,
            local_path=state_dir / "eod_heartbeat.json",
        )

        # 6C. Synchronize user-scoped F01-F04 UI snapshots & re-arm Kill-Switch
        cloud_exporter = SirixCloudExporter(settings=cfg)
        target_user_ids = (PRIMARY_SIRIX_USER_ID, "usr_sirix_pro", "usr_sirix_free")
        for uid in target_user_ids:
            existing_prefs = load_user_guardrails(
                user_id=uid,
                local_data_dir=cloud_exporter.storage.local_data_dir,
            )
            rearmed_guardrails = existing_prefs.guardrails.model_copy(
                update={
                    "kill_switch_active": False,
                    "zero_override_enforced": True,
                }
            )
            rearmed_prefs = existing_prefs.model_copy(
                update={"guardrails": rearmed_guardrails}
            )
            cloud_exporter.storage.write_user_json(
                uid,
                "preferences.json",
                rearmed_prefs.model_dump(mode="json"),
            )

        balanced_reset_ledger = (
            reset_state.get_lens_portfolio("balanced")
            or next(iter(reset_state.tenant_portfolios.values()))
        )
        for uid in target_user_ids:
            cloud_exporter.export_all(
                ledger=balanced_reset_ledger,
                user_id=uid,
                approved_signals=[],
                vetoed_signals=[],
                as_of_date=target_t0,
                initial_equity=clean_equity,
            )

        storage.invalidate_cache()

        # 6D. Trigger Layer 2/3 Cloud Run cache invalidation webhook
        webhook_notified = trigger_cache_invalidation_webhook(
            epoch_id=new_epoch_id,
            state_revision_id=state_revision_id,
            opener=webhook_opener,
        )
    else:
        logger.info(
            f"[DRY-RUN] Portfolio Epoch Reset simulated for Epoch #{new_epoch_id} ('{cleaned_alias}') "
            f"across lenses {list(STYLE_LENS_ORDER)}. Zero files or GCS blobs mutated."
        )

    # 7. Dispatch Telegram Epoch Reset summary (non-blocking)
    active_notifier = notifier if notifier is not None else TelegramNotifier(settings=cfg)
    telegram_html = format_epoch_reset_telegram_html(
        epoch_id=new_epoch_id,
        epoch_alias=cleaned_alias,
        reset_timestamp_utc=now_iso,
        trading_date=target_t0,
        closing_equity_before_reset=closing_equity_before_reset,
        starting_equity=clean_equity,
        liquidated_positions=liquidated_positions,
        triggered_by=triggered_by,
        dry_run=effective_dry_run,
    )
    if active_notifier.is_configured and not effective_dry_run:
        try:
            chat_id = _extract_secret_str(getattr(cfg, "telegram_chat_id", None))
            telegram_notified = bool(
                active_notifier._send_html_payload(chat_id=chat_id, text=telegram_html)
            )
        except Exception as tg_exc:
            logger.warning(f"Non-blocking Telegram epoch reset notification failed: {tg_exc}")

    return {
        "epoch_id": new_epoch_id,
        "old_epoch_id": old_epoch_id,
        "epoch_alias": cleaned_alias,
        "state_revision_id": state_revision_id,
        "reset_timestamp_utc": now_iso,
        "as_of_date": target_t0.isoformat(),
        "closing_equity_before_reset": closing_equity_before_reset,
        "starting_equity": clean_equity,
        "positions_liquidated_count": len(liquidated_positions),
        "liquidated_tickers": [pos.ticker for pos in liquidated_positions],
        "backups_created": backups_created,
        "webhook_notified": webhook_notified,
        "telegram_notified": telegram_notified,
        "telegram_html": telegram_html,
        "dry_run": effective_dry_run,
        "portfolio_epochs": new_epochs_doc,
        "equity_history": updated_equity_history,
        "state": reset_state,
        "lens_portfolios": {
            lens_id: reset_state.get_lens_portfolio(lens_id)
            for lens_id in STYLE_LENS_ORDER
        },
    }


# =============================================================================
# 3. CLI ENTRYPOINT (scripts/reset_portfolio.py)
# =============================================================================


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="SIRIX E.1/E.2 — Portfolio Epoch Reset & Multi-Layer Cache Invalidation CLI"
    )
    parser.add_argument(
        "--epoch-alias",
        type=str,
        required=True,
        help="Human-readable label for the new portfolio epoch (e.g., 'Post-Audit Clean Launch').",
    )
    parser.add_argument(
        "--confirm-reset",
        type=str,
        required=True,
        help="Mandatory confirmation phrase ('RESET' or 'RESET_PORTFOLIO_100K').",
    )
    parser.add_argument(
        "--starting-equity",
        type=float,
        default=100_000.0,
        help="Starting baseline equity in USD for the new epoch ($100,000.00 default).",
    )
    parser.add_argument(
        "--triggered-by",
        type=str,
        default=os.getenv("GITHUB_ACTOR", "MANUAL_GHA_DISPATCH"),
        help="Operator or workflow actor identifier recorded in the epoch audit log.",
    )
    parser.add_argument(
        "--date",
        type=str,
        default=None,
        help="Optional ISO YYYY-MM-DD settlement date override.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate the epoch reset and print summary without mutating local files or GCS.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    configure_logging(
        settings.log_level,
        explicit_secrets=settings.get_explicit_secrets(),
    )

    raw_date = (args.date or "").strip()
    target_date: Optional[date] = date.fromisoformat(raw_date) if raw_date else None

    try:
        summary = execute_portfolio_epoch_reset(
            epoch_alias=args.epoch_alias,
            confirm_reset=args.confirm_reset,
            starting_equity=args.starting_equity,
            triggered_by=args.triggered_by,
            target_date=target_date,
            dry_run=bool(args.dry_run),
            settings=settings,
        )
    except ValueError as val_err:
        logger.error(str(val_err))
        return 1

    logger.info(
        f"Portfolio Epoch Reset complete: Epoch #{summary['epoch_id']} ('{summary['epoch_alias']}'), "
        f"rev={summary['state_revision_id']}, starting_equity=${summary['starting_equity']:,.2f}, "
        f"liquidated={summary['positions_liquidated_count']}, dry_run={summary['dry_run']}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
