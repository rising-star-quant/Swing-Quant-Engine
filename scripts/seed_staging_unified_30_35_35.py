#!/usr/bin/env python3
"""
Generates a fresh, schema-valid EPOCH_STAGING_UNIFIED_30_35_35_LIVE genesis state
directory (balanced=$30k, trend_rider=$35k, rocket=$35k) for isolated STAGING GCS
publishing via scripts/publish_to_staging_gcs.py.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict


def build_staging_unified_genesis_files(as_of_date: str) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    epoch_id = "EPOCH_STAGING_UNIFIED_30_35_35_LIVE"
    revision_id = f"{epoch_id}_{as_of_date}"

    virtual_portfolio = {
        "schema_version": "2.0.0",
        "epoch_id": epoch_id,
        "state_revision_id": revision_id,
        "last_updated_utc": now_iso,
        "regime_state": "BULL / NORMAL",
        "cash_parking_mode": "50_SPY_50_SGOV",
        "tenant_portfolios": {
            "00000000-0000-4000-8000-000000000101": {
                "portfolio_id": "00000000-0000-4000-8000-000000000101",
                "lens_id": "balanced",
                "as_of_date": as_of_date,
                "initial_equity_usd": 30000.0,
                "cash_balance": 30000.0,
                "total_equity": 30000.0,
                "open_positions": {},
                "closed_trades_audit": [],
            },
            "00000000-0000-4000-8000-000000000203": {
                "portfolio_id": "00000000-0000-4000-8000-000000000203",
                "lens_id": "trend_rider",
                "as_of_date": as_of_date,
                "initial_equity_usd": 35000.0,
                "cash_balance": 35000.0,
                "total_equity": 35000.0,
                "open_positions": {},
                "closed_trades_audit": [],
            },
        },
        "rocket": {
            "equity": 35000.0,
            "cash": 35000.0,
            "initial_equity_usd": 35000.0,
            "exposure_state": "PILOT",
            "as_of_date": as_of_date,
            "satellite_weight": 0.35,
            "params_version": "rocket_v3",
            "open_positions": {},
            "open_positions_count": 0,
            "closed_trades_count": 0,
        },
    }

    equity_points = [
        {
            "date": as_of_date,
            "raw_portfolio_value": 100000.0,
            "portfolio_nav": 100000.0,
            "balanced_nav": 30000.0,
            "trend_rider_nav": 35000.0,
            "rocket_nav": 35000.0,
            "spy_norm": 100.0,
            "benchmark_iwm_norm": 100.0,
            "cumulative_algo_return_pct": 0.0,
            "epoch_id": 1,
        }
    ]

    heartbeat = {
        "status": "OK",
        "as_of_date": as_of_date,
        "last_updated_utc": now_iso,
        "epoch_id": epoch_id,
        "regime_state": "BULL / NORMAL",
        "cash_parking_mode": "50_SPY_50_SGOV",
    }

    portfolio_epochs = {
        "active_epoch_id": 1,
        "active_epoch_alias": epoch_id,
        "state_revision_id": revision_id,
        "epochs": [
            {
                "epoch_id": 1,
                "epoch_alias": epoch_id,
                "reset_timestamp_utc": now_iso,
                "closing_equity_before_reset": None,
                "starting_equity": 100000.0,
                "positions_liquidated_count": 0,
                "triggered_by": "STAGING_UNIFIED_30_35_35_GENESIS",
                "closed_at_utc": None,
                "epoch_return_pct": 0.0,
            }
        ],
    }

    return {
        "virtual_portfolio.json": virtual_portfolio,
        "equity_history.json": {"points": equity_points},
        "equity_curve.json": equity_points,
        "eod_heartbeat.json": heartbeat,
        "eod_telemetry.json": heartbeat,
        "portfolio_epochs.json": portfolio_epochs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Seed fresh EPOCH_STAGING_UNIFIED_30_35_35_LIVE genesis state files."
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        help="Output directory where state/*.json files will be written.",
    )
    parser.add_argument(
        "--as-of-date",
        default=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        help="Settlement date YYYY-MM-DD (default: today UTC).",
    )
    args = parser.parse_args()

    out_state = Path(args.output_dir) / "state"
    out_state.mkdir(parents=True, exist_ok=True)
    files = build_staging_unified_genesis_files(args.as_of_date)
    for name, payload in files.items():
        (out_state / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Seeded {len(files)} EPOCH_STAGING_UNIFIED_30_35_35_LIVE files in {out_state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
