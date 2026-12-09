"""Portfolio Epoch Reset utility for SIRIX (Swing-Quant-Engine)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import EngineSettings
from src.market_time import resolve_t0_date
from src.storage import JsonPortfolioStateRepository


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
    as_of_date = resolve_t0_date(target_date=target_date, reference_dt=now_utc).isoformat()

   state_file = (
        getattr(active_settings, "state_file_path", None)
        or getattr(active_settings, "portfolio_state_path", None)
        or "data/virtual_portfolio.json"
    )
    )
    reset_profiles: list[str] = []

    if not dry_run and state_file is not None:
        repo = JsonPortfolioStateRepository(state_file_path=Path(state_file))
        initial_cash = float(getattr(active_settings, "initial_capital", 100000.0))
        for profile in ("Sniper", "Balanced", "Pure Trend Rider"):
            repo.reset_portfolio(
                profile_name=profile,
                initial_cash=initial_cash,
                as_of_date=as_of_date,
                epoch_alias=epoch_alias,
            )
            reset_profiles.append(profile)

    return {
        "epoch_alias": epoch_alias,
        "reset_timestamp_utc": reset_timestamp_utc,
        "as_of_date": as_of_date,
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
