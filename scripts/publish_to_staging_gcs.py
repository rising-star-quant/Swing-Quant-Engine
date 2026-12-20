#!/usr/bin/env python3
"""
Publishes a completed Alpha-Test / Chained Multi-Year Replay artifact directory
into an isolated GCS prefix (default: 'staging') for preview on sirix-platform-staging.

SAFETY INVARIANT:
- Refuses to run with an empty prefix so unprefixed Production state can NEVER be overwritten.
- Validates virtual_portfolio.json and equity_history.json before uploading.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple

from src.api_exporter import PRIMARY_SIRIX_USER_ID, StateStorageAdapter
from src.schemas import LENS_PORTFOLIO_IDS, STYLE_LENS_ORDER

STATE_FILES: Tuple[str, ...] = (
    "virtual_portfolio.json",
    "equity_history.json",
    "equity_curve.json",
    "eod_telemetry.json",
    "eod_heartbeat.json",
    "portfolio_epochs.json",
)

USER_AUX_FILES: Tuple[str, ...] = (
    "positions_detail.json",
    "positions_detail_sniper.json",
    "positions_detail_balanced.json",
    "positions_detail_trend_rider.json",
    "scan_rejections.json",
)


def _find_json_file(source_dir: Path, filename: str) -> Optional[Path]:
    for candidate in (
        source_dir / "state" / filename,
        source_dir / "users" / PRIMARY_SIRIX_USER_ID / filename,
        source_dir / filename,
    ):
        if candidate.is_file():
            return candidate
    return None


def publish_directory_to_staging(
    source_dir: Path,
    bucket_name: Optional[str],
    gcs_prefix: str = "staging",
    local_data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    clean_prefix = (gcs_prefix or "").strip().strip("/")
    if not clean_prefix or ".." in clean_prefix or "\\" in clean_prefix:
        raise ValueError(
            f"Refusing to publish without a safe non-empty staging prefix (got: {gcs_prefix!r})."
        )

    vp_path = _find_json_file(source_dir, "virtual_portfolio.json")
    if vp_path is None:
        raise FileNotFoundError(
            f"virtual_portfolio.json not found in {source_dir} or {source_dir / 'state'}"
        )
    vp_payload = json.loads(vp_path.read_text(encoding="utf-8"))
    if not isinstance(vp_payload, dict) or not vp_payload.get("tenant_portfolios"):
        raise ValueError("virtual_portfolio.json must contain a non-empty tenant_portfolios map.")

    eh_path = _find_json_file(source_dir, "equity_history.json") or _find_json_file(
        source_dir, "equity_curve.json"
    )
    if eh_path is None:
        raise FileNotFoundError(
            f"equity_history.json (or equity_curve.json) not found in {source_dir}"
        )
    eh_payload = json.loads(eh_path.read_text(encoding="utf-8"))
    points = (
        eh_payload.get("points", [])
        if isinstance(eh_payload, dict)
        else (eh_payload if isinstance(eh_payload, list) else [])
    )
    if not points:
        raise ValueError("equity_history.json contains zero data points.")

    clean_bucket = bucket_name.strip() if bucket_name and bucket_name.strip() else None
    adapter = StateStorageAdapter(
        gcs_bucket_name=clean_bucket,
        local_data_dir=local_data_dir,
        gcs_prefix=clean_prefix,
    )
    strict_gcs = bool(clean_bucket)

    uploaded: List[str] = []
    for filename in STATE_FILES:
        src = _find_json_file(source_dir, filename)
        if src is None:
            continue
        payload = json.loads(src.read_text(encoding="utf-8"))
        adapter.write_root_json(f"state/{filename}", payload, raise_on_gcs_error=strict_gcs)
        uploaded.append(f"{clean_prefix}/state/{filename}")

    # Ensure state/equity_history.json exists even if artifact only had equity_curve.json
    if f"{clean_prefix}/state/equity_history.json" not in uploaded:
        adapter.write_root_json("state/equity_history.json", eh_payload, raise_on_gcs_error=strict_gcs)
        uploaded.append(f"{clean_prefix}/state/equity_history.json")

    # Upload optional primary-user auxiliary contracts (7d OHLC details & scan rejections)
    for aux_name in USER_AUX_FILES:
        aux_src = _find_json_file(source_dir, aux_name)
        if aux_src is None:
            continue
        aux_payload = json.loads(aux_src.read_text(encoding="utf-8"))
        adapter.write_user_json(
            PRIMARY_SIRIX_USER_ID,
            aux_name,
            aux_payload,
            raise_on_gcs_error=strict_gcs,
        )
        uploaded.append(f"{clean_prefix}/users/{PRIMARY_SIRIX_USER_ID}/{aux_name}")

    # Round-trip verification so silent upload failures can never pass
    verified = adapter.read_root_json("state/virtual_portfolio.json")
    if not isinstance(verified, dict) or not verified.get("tenant_portfolios"):
        raise RuntimeError(
            f"Post-upload verification failed for {clean_prefix}/state/virtual_portfolio.json "
            f"(bucket={adapter.bucket_name or 'local_fallback'}, error={adapter.last_gcs_error})"
        )

    first_date = str(points[0].get("date", ""))[:10]
    last_date = str(points[-1].get("date", ""))[:10]
    tenants = vp_payload.get("tenant_portfolios", {})
    lens_summary: Dict[str, Dict[str, Any]] = {}
    for lid in STYLE_LENS_ORDER:
        pid = str(LENS_PORTFOLIO_IDS[lid])
        ledger = tenants.get(pid) or tenants.get(lid)
        if isinstance(ledger, dict):
            eq = float(ledger.get("total_equity") or 100000.0)
            lens_summary[lid] = {
                "return_pct": round(((eq / 100000.0) - 1.0) * 100.0, 2),
                "open_positions": len(ledger.get("open_positions") or {}),
                "closed_trades": len(ledger.get("closed_trades_audit") or []),
            }

    return {
        "bucket": adapter.bucket_name or "local_fallback",
        "gcs_prefix": clean_prefix,
        "epoch_id": str(vp_payload.get("epoch_id") or "UNKNOWN"),
        "date_range": f"{first_date} -> {last_date}",
        "bars_count": len(points),
        "uploaded_keys": uploaded,
        "lenses": lens_summary,
    }


def _format_markdown_summary(result: Dict[str, Any]) -> str:
    lines = [
        "## SIRIX Staging Alpha-Test State Published",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **Bucket** | `{result['bucket']}` |",
        f"| **Prefix** | `{result['gcs_prefix']}/state/` |",
        f"| **Epoch ID** | `{result['epoch_id']}` |",
        f"| **Date Span** | `{result['date_range']}` (`{result['bars_count']}` bars) |",
        f"| **Uploaded Files** | `{len(result['uploaded_keys'])}` |",
        "",
        "| Lens | Cumulative Return % | Open Positions | Closed Trades |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for lid, stats in result["lenses"].items():
        lines.append(
            f"| `{lid}` | `{stats['return_pct']:+.2f}%` | `{stats['open_positions']}` | `{stats['closed_trades']}` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(name)s | %(message)s")
    parser = argparse.ArgumentParser(
        description="Publish replay experiment state files strictly into a GCS staging prefix."
    )
    parser.add_argument(
        "--source-dir",
        required=True,
        type=Path,
        help="Directory containing replay output JSONs (virtual_portfolio.json, equity_history.json, ...).",
    )
    parser.add_argument(
        "--gcs-prefix",
        default="staging",
        help="Non-empty GCS key prefix (default: staging).",
    )
    parser.add_argument(
        "--bucket",
        default=os.environ.get("SIRIX_GCS_BUCKET") or os.environ.get("GCS_BUCKET_NAME") or "",
        help="Target GCS bucket name (defaults to SIRIX_GCS_BUCKET env var).",
    )
    parser.add_argument(
        "--summary-file",
        type=Path,
        default=None,
        help="Optional Markdown file path (e.g. $GITHUB_STEP_SUMMARY) to append summary.",
    )
    args = parser.parse_args(argv)

    result = publish_directory_to_staging(
        source_dir=args.source_dir.resolve(),
        bucket_name=args.bucket.strip() or None,
        gcs_prefix=args.gcs_prefix,
    )
    md = _format_markdown_summary(result)
    print(md)
    if args.summary_file is not None:
        with args.summary_file.open("a", encoding="utf-8") as fh:
            fh.write(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
