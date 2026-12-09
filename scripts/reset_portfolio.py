"""Portfolio Epoch Reset utility for SIRIX (Swing-Quant-Engine)."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.config import EngineSettings
from src.market_time import resolve_t0_date
from src.schemas import MultiTenantStateStoreSchema, VirtualPortfolioLedgerSchema


def execute_portfolio_epoch_reset(
    *,
    epoch_alias: str,
    confirm_reset: str,
    target_date: str | None = None,
    dry_run: bool = True,
    settings: EngineSettings | None = None,
) -> dict[str, Any]:
    """Execute or preview a clean portfolio epoch reset anchored to NY T_0."""
    if confirm_reset != "RESET":
        raise ValueError("Confirmation token must be exact string 'RESET'.")

    active_settings = settings or EngineSettings()
    now_utc = datetime.now(timezone.utc)
    reset_timestamp_utc = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    as_of_date_str = resolve_t0_date(target_date=target_date, reference_dt=now_utc).isoformat()
    as_of_date_obj = date.fromisoformat(as_of_date_str)

    state_file = (
        getattr(active_settings, "state_file_path", None)
        or getattr(active_settings, "portfolio_state_path", None)
        or "data/virtual_portfolio.json"
    )
    initial_cash = float(getattr(active_settings, "initial_capital", 100_000.0))

    profiles_spec = [
        ("sniper", "Sniper Shadow Portfolio", 0.05),
        ("balanced", "Balanced Shadow Portfolio", 0.06),
        ("trend_rider", "Pure Trend Rider Shadow Portfolio", 0.06),
    ]
    reset_profiles = [p[0] for p in profiles_spec]

    if not dry_run:
        tenant_portfolios: dict[str, VirtualPortfolioLedgerSchema] = {}
        for lens_id, display_name, heat_cap in profiles_spec:
            tenant_portfolios[lens_id] = VirtualPortfolioLedgerSchema(
                user_id=uuid4(),
                portfolio_name=display_name,
                lens_id=lens_id,
                as_of_date=as_of_date_obj,
                cash_balance=initial_cash,
                total_equity=initial_cash,
                max_portfolio_heat_pct=heat_cap,
            )

        clean_epoch_id = epoch_alias.strip()[:64] or "EPOCH_001"
        state_store = MultiTenantStateStoreSchema(
            epoch_id=clean_epoch_id,
            last_updated_utc=now_utc,
            tenant_portfolios=tenant_portfolios,
        )

        target_path = Path(state_file)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(state_store.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(target_path)

        summary_state_path = Path("data/state/state.json")
        summary_state_path.parent.mkdir(parents=True, exist_ok=True)
        summary_state_path.write_text(
            json.dumps(
                {
                    "epoch_id": state_store.epoch_id,
                    "epoch_alias": epoch_alias,
                    "state_revision_id": str(state_store.state_revision_id),
                    "cash_balance": initial_cash,
                    "open_positions_count": 0,
                    "portfolio_heat_pct": 0.0,
                    "kill_switch_status": "ARMED_READY",
                    "last_updated_utc": reset_timestamp_utc,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    return {
        "epoch_alias": epoch_alias,
        "reset_timestamp_utc": reset_timestamp_utc,
        "as_of_date": as_of_date_str,
        "dry_run": dry_run,
        "profiles_reset": reset_profiles,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset SIRIX portfolio epoch.")
    parser.add_argument("--epoch-alias", required=True, help="Human-readable epoch label")
    parser.add_argument("--confirm", required=True, help="Must be RESET to execute")
    parser.add_argument("--target-date", default=None, help="Optional YYYY-MM-DD NY T_0 date")
    parser.add_argument("--execute", action="store_true", help="Apply reset (default is dry-run)")
    args = parser.parse_args()

    result = execute_portfolio_epoch_reset(
        epoch_alias=args.epoch_alias,
        confirm_reset=args.confirm,
        target_date=args.target_date,
        dry_run=not args.execute,
    )
    print(result)


if __name__ == "__main__":
    main()
