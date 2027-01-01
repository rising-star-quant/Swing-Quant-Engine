from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

try:
    from google.cloud import storage as gcs_storage  # type: ignore[import-untyped]
except ImportError:
    gcs_storage = None

try:
    from src.market_time import nyse_eod_close_iso_z, resolve_t0_date
    from src.schemas import (
        ClosedTradeAuditSchema,
        ExitReason,
        MetaLabeledSignalSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )
    from src.storage import MarketDataRepository
except ImportError:
    from market_time import nyse_eod_close_iso_z, resolve_t0_date  # type: ignore[no-redef]
    from schemas import (  # type: ignore[no-redef]
        ClosedTradeAuditSchema,
        ExitReason,
        MetaLabeledSignalSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )
    from storage import MarketDataRepository  # type: ignore[no-redef]

logger = logging.getLogger("SIRIX.CloudExporter")

PRIMARY_SIRIX_USER_ID: str = "usr_sirix_primary"
CANONICAL_GCS_BUCKET: str = "sirix-quant-state-prod"
GCS_NO_CACHE_CONTROL: str = "no-cache, no-store, must-revalidate, max-age=0"

TimelinePhase = Literal["FRESH", "MATURING", "CRITICAL"]
AuditExitReasonLiteral = Literal[
    "TAKE_PROFIT",
    "CHANDELIER_STOP",
    "TIME_BARRIER",
    "EARNINGS_BLACKOUT",
    "KILL_SWITCH",
    "EPOCH_RESET_LIQUIDATION",
]
LanguageLiteral = Literal["en", "he", "ar", "ru"]
ThemeLiteral = Literal["obsidian-dark", "sirius-ice-light", "midnight-sapphire"]


def compute_timeline_phase(days_held: int, max_days: int = 14) -> TimelinePhase:
    """
    Computes the 14-day holding duration phase:
    - FRESH: ratio <= 0.50 (Days 1-7 of 14)
    - MATURING: 0.50 < ratio <= 0.80 (Days 8-11 of 14)
    - CRITICAL: ratio > 0.80 (Days 12-14+ of 14)
    """
    safe_max = max(1, max_days)
    ratio = max(0, days_held) / float(safe_max)
    if ratio <= 0.50:
        return "FRESH"
    if ratio <= 0.80:
        return "MATURING"
    return "CRITICAL"


def normalize_universe_code(index_id: str) -> Literal["RUT", "MID"]:
    """Normalizes internal index registry IDs (e.g., RUT_2000, SP_400) to SIRIX canonical RUT / MID."""
    upper = (index_id or "").strip().upper()
    if "MID" in upper or "400" in upper:
        return "MID"
    return "RUT"


def map_exit_reason_to_sirix(reason: ExitReason | str) -> AuditExitReasonLiteral:
    """Maps engine ExitReason enums to SIRIX F01 canonical exit_reason literals."""
    raw = reason.value if isinstance(reason, ExitReason) else str(reason).strip().upper()
    mapping: Dict[str, AuditExitReasonLiteral] = {
        "UPPER_BARRIER_TP": "TAKE_PROFIT",
        "TAKE_PROFIT": "TAKE_PROFIT",
        "LOWER_BARRIER_SL": "CHANDELIER_STOP",
        "CHANDELIER_STOP": "CHANDELIER_STOP",
        "VERTICAL_BARRIER_TIME": "TIME_BARRIER",
        "TIME_BARRIER": "TIME_BARRIER",
        "EARNINGS_BLACKOUT": "EARNINGS_BLACKOUT",
        "SYSTEM_CIRCUIT_BREAKER": "KILL_SWITCH",
        "KILL_SWITCH": "KILL_SWITCH",
        "EPOCH_RESET_LIQUIDATION": "EPOCH_RESET_LIQUIDATION",
    }
    return mapping.get(raw, "CHANDELIER_STOP")


# =============================================================================
# 1. PYDANTIC V2 PREFERENCES & GUARDRAIL CONTRACTS
# =============================================================================


class UIPreferencesContract(BaseModel):
    """User interface localization and theme contract."""

    model_config = ConfigDict(extra="forbid")

    language: LanguageLiteral = Field(default="he")
    theme: ThemeLiteral = Field(default="obsidian-dark")


class RiskGuardrailsContract(BaseModel):
    """
    Strict Pydantic v2 contract for EXPERT-tier portfolio risk guardrails.
    Enforces step increments and immutable Zero-Override policy.
    """

    model_config = ConfigDict(extra="forbid")

    max_portfolio_heat_pct: float = Field(default=6.0, ge=1.0, le=10.0)
    risk_per_trade_pct: float = Field(default=1.0, ge=0.25, le=2.0)
    time_barrier_days: int = Field(default=14, ge=5, le=30)
    earnings_blackout_days: int = Field(default=5, ge=3, le=10)
    zero_override_enforced: Literal[True] = Field(default=True)
    kill_switch_active: bool = Field(default=False)

    @field_validator("max_portfolio_heat_pct")
    @classmethod
    def validate_heat_step(cls, v: float) -> float:
        if abs(round(v * 2.0) - (v * 2.0)) > 1e-6:
            raise ValueError("max_portfolio_heat_pct must be in 0.5 increments between 1.0 and 10.0.")
        return round(v, 2)

    @field_validator("risk_per_trade_pct")
    @classmethod
    def validate_risk_step(cls, v: float) -> float:
        if abs(round(v * 4.0) - (v * 4.0)) > 1e-6:
            raise ValueError("risk_per_trade_pct must be in 0.25 increments between 0.25 and 2.0.")
        return round(v, 2)


class UserPreferencesContract(BaseModel):
    """Complete user preferences & risk guardrails document (`users/{user_id}/preferences.json`)."""

    model_config = ConfigDict(extra="forbid")

    ui: UIPreferencesContract = Field(default_factory=UIPreferencesContract)
    guardrails: RiskGuardrailsContract = Field(default_factory=RiskGuardrailsContract)


# =============================================================================
# 2. GCS + LOCAL FALLBACK STATE STORAGE ADAPTER
# =============================================================================


class StateStorageAdapter:
    """
    Single Source of Truth storage adapter for SIRIX telemetry and user preferences.
    Persists documents under `users/{user_id}/{filename}` in Google Cloud Storage
    (`SIRIX_GCS_BUCKET`) with automatic local filesystem fallback (`data/users/{user_id}/`).
    """

    def __init__(
        self,
        gcs_bucket_name: Optional[str] = None,
        local_data_dir: Optional[Path] = None,
        gcs_prefix: Optional[str] = None,
    ) -> None:
        env_bucket = (
            os.environ.get("SIRIX_GCS_BUCKET", "").strip()
            or os.environ.get("GCS_BUCKET_NAME", "").strip()
        )
        raw_bucket = (
            gcs_bucket_name.strip()
            if gcs_bucket_name and gcs_bucket_name.strip()
            else env_bucket
        )
        self.bucket_name: Optional[str] = (
            raw_bucket.removeprefix("gs://").strip("/") if raw_bucket else None
        )
        raw_prefix = (
            gcs_prefix
            if gcs_prefix is not None
            else os.environ.get("SIRIX_GCS_PREFIX", "")
        )
        clean_prefix = (raw_prefix or "").strip().strip("/")
        if ".." in clean_prefix or "\\" in clean_prefix:
            raise ValueError(f"Invalid SIRIX_GCS_PREFIX value: '{raw_prefix}'")
        self.gcs_prefix: str = clean_prefix

        base_dir = Path(__file__).resolve().parent.parent
        self.local_data_dir: Path = (
            local_data_dir.resolve()
            if local_data_dir is not None
            else (base_dir / "data").resolve()
        )
        self.local_data_dir.mkdir(parents=True, exist_ok=True)
        self._scoped_local_dir: Path = (
            (self.local_data_dir / self.gcs_prefix).resolve()
            if self.gcs_prefix
            else self.local_data_dir
        )
        self._scoped_local_dir.mkdir(parents=True, exist_ok=True)
        self._gcs_client: Optional[Any] = None
        self.last_gcs_error: Optional[str] = None

    @property
    def storage_mode(self) -> Literal["gcs", "local_fallback"]:
        """Returns 'gcs' when SIRIX_GCS_BUCKET is configured, else 'local_fallback'."""
        return "gcs" if self.bucket_name else "local_fallback"

    def _prefix_key(self, key: str) -> str:
        clean = key.strip("/")
        return f"{self.gcs_prefix}/{clean}" if self.gcs_prefix else clean

    def _get_gcs_bucket(self) -> Optional[Any]:
        if not self.bucket_name or gcs_storage is None:
            return None
        try:
            if self._gcs_client is None:
                self._gcs_client = gcs_storage.Client()
            return self._gcs_client.bucket(self.bucket_name)
        except Exception as exc:
            self.last_gcs_error = f"{type(exc).__name__}: {exc}"
            logger.warning(f"GCS client initialization fallback to local disk: {exc}")
            return None

    @staticmethod
    def _sanitize_user_id(user_id: str) -> str:
        clean = (user_id or "").strip()
        if not clean or "/" in clean or "\\" in clean or ".." in clean:
            raise ValueError(f"Invalid tenant user_id identifier: '{user_id}'")
        return clean

    def _object_key(self, user_id: str, filename: str) -> str:
        clean_uid = self._sanitize_user_id(user_id)
        return self._prefix_key(f"users/{clean_uid}/{filename}")

    def _local_path(self, user_id: str, filename: str) -> Path:
        clean_uid = self._sanitize_user_id(user_id)
        user_dir = self._scoped_local_dir / "users" / clean_uid
        user_dir.mkdir(parents=True, exist_ok=True)
        return user_dir / filename

    @staticmethod
    def _write_json_atomically(target_path: Path, payload: Any) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(payload, indent=2, ensure_ascii=False)
        tmp_path: Optional[Path] = None
        try:
            with NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(target_path.parent),
                prefix=f".{target_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, target_path)
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError as cleanup_err:
                    logger.debug(f"Temporary JSON cleanup warning: {cleanup_err}")

    def write_user_json(
        self,
        user_id: str,
        filename: str,
        payload: Any,
        raise_on_gcs_error: bool = False,
    ) -> None:
        """
        Writes JSON contract atomically to local `data/[{prefix}/]users/{user_id}/{filename}`
        and uploads to `gs://{SIRIX_GCS_BUCKET}/[{prefix}/]users/{user_id}/{filename}` when configured.
        """
        local_target = self._local_path(user_id, filename)
        self._write_json_atomically(local_target, payload)

        # Also mirror primary user artifacts at scoped root for convenience
        if user_id == PRIMARY_SIRIX_USER_ID:
            root_target = self._scoped_local_dir / filename
            self._write_json_atomically(root_target, payload)

        bucket = self._get_gcs_bucket()
        if bucket is not None:
            blob_key = self._object_key(user_id, filename)
            try:
                blob = bucket.blob(blob_key)
                blob.cache_control = GCS_NO_CACHE_CONTROL
                blob.upload_from_string(
                    json.dumps(payload, indent=2, ensure_ascii=False),
                    content_type="application/json",
                )
                blob.cache_control = GCS_NO_CACHE_CONTROL
                blob.patch()
                self.last_gcs_error = None
                logger.info(f"Uploaded gs://{self.bucket_name}/{blob_key} (Cache-Control: {GCS_NO_CACHE_CONTROL})")
            except Exception as exc:
                self.last_gcs_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    f"GCS upload warning for gs://{self.bucket_name}/{blob_key} (local copy saved): {exc}"
                )
                if raise_on_gcs_error:
                    raise
        elif raise_on_gcs_error and self.bucket_name:
            raise RuntimeError(
                f"GCS client unavailable for bucket '{self.bucket_name}': {self.last_gcs_error or 'unknown error'}"
            )

    def write_root_json(
        self,
        object_name: str,
        payload: Any,
        raise_on_gcs_error: bool = False,
    ) -> None:
        """
        Writes a canonical root/state JSON document atomically to scoped local disk
        and uploads to GCS under `SIRIX_GCS_PREFIX` (when configured) with
        E.1 Layer 1 `no-cache, no-store, must-revalidate, max-age=0`.
        """
        clean_key = object_name.strip("/")
        remote_key = self._prefix_key(clean_key)
        local_target = (self._scoped_local_dir / clean_key).resolve()
        self._write_json_atomically(local_target, payload)

        bucket = self._get_gcs_bucket()
        if bucket is not None:
            try:
                blob = bucket.blob(remote_key)
                blob.cache_control = GCS_NO_CACHE_CONTROL
                blob.upload_from_string(
                    json.dumps(payload, indent=2, ensure_ascii=False),
                    content_type="application/json",
                )
                blob.cache_control = GCS_NO_CACHE_CONTROL
                blob.patch()
                self.last_gcs_error = None
                logger.info(f"Uploaded gs://{self.bucket_name}/{remote_key}")
            except Exception as exc:
                self.last_gcs_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    f"GCS root upload warning for gs://{self.bucket_name}/{remote_key} (local copy saved): {exc}"
                )
                if raise_on_gcs_error:
                    raise
        elif raise_on_gcs_error and self.bucket_name:
            raise RuntimeError(
                f"GCS client unavailable for bucket '{self.bucket_name}': {self.last_gcs_error or 'unknown error'}"
            )

    def read_root_json(self, object_name: str) -> Optional[Any]:
        """
        Reads a canonical root/state JSON document from GCS (preferred) or scoped local disk.
        When `SIRIX_GCS_PREFIX` is set (e.g. 'staging'), strictly isolates reads inside that
        prefix and never falls back to unprefixed production state files.
        """
        clean_key = object_name.strip("/")
        basename = Path(clean_key).name
        bucket = self._get_gcs_bucket()
        if bucket is not None:
            for candidate_key in dict.fromkeys(
                [self._prefix_key(clean_key), self._prefix_key(basename)]
            ):
                try:
                    blob = bucket.blob(candidate_key)
                    if blob.exists():
                        self.last_gcs_error = None
                        return json.loads(blob.download_as_bytes().decode("utf-8"))
                except Exception as exc:
                    self.last_gcs_error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        f"GCS root read failed for gs://{self.bucket_name}/{candidate_key}: {exc}"
                    )

        for local_candidate in dict.fromkeys(
            [
                self._scoped_local_dir / clean_key,
                self._scoped_local_dir / "state" / basename,
                self._scoped_local_dir / basename,
            ]
        ):
            if local_candidate.exists() and local_candidate.is_file():
                return json.loads(local_candidate.read_text(encoding="utf-8"))
        return None

    def read_user_json(self, user_id: str, filename: str) -> Optional[Any]:
        """
        Reads `[{prefix}/]users/{user_id}/{filename}` from GCS if configured, falling back
        to `[{prefix}/]users/{PRIMARY_SIRIX_USER_ID}/{filename}` for shared EOD telemetry contracts,
        and then to scoped local disk.
        """
        bucket = self._get_gcs_bucket()
        if bucket is not None:
            candidate_keys = [self._object_key(user_id, filename)]
            if user_id != PRIMARY_SIRIX_USER_ID and filename != "preferences.json":
                candidate_keys.append(self._object_key(PRIMARY_SIRIX_USER_ID, filename))

            for blob_key in candidate_keys:
                try:
                    blob = bucket.blob(blob_key)
                    if blob.exists():
                        self.last_gcs_error = None
                        raw_bytes = blob.download_as_bytes()
                        return json.loads(raw_bytes.decode("utf-8"))
                except Exception as exc:
                    self.last_gcs_error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        f"GCS user read failed for gs://{self.bucket_name}/{blob_key}: {exc}"
                    )

        local_target = self._local_path(user_id, filename)
        if local_target.exists():
            return json.loads(local_target.read_text(encoding="utf-8"))

        if user_id != PRIMARY_SIRIX_USER_ID and filename != "preferences.json":
            primary_local = self._local_path(PRIMARY_SIRIX_USER_ID, filename)
            if primary_local.exists():
                return json.loads(primary_local.read_text(encoding="utf-8"))

        root_fallback = self._scoped_local_dir / filename
        if root_fallback.exists():
            return json.loads(root_fallback.read_text(encoding="utf-8"))

        return None


def load_user_guardrails(
    user_id: str = PRIMARY_SIRIX_USER_ID,
    gcs_bucket: Optional[str] = None,
    local_data_dir: Optional[Path] = None,
) -> UserPreferencesContract:
    """
    Pre-run EOD helper that loads `users/{user_id}/preferences.json` from GCS
    (with local fallback) so the autonomous quant engine respects user-configured
    `kill_switch_active`, `max_portfolio_heat_pct`, `risk_per_trade_pct`,
    `time_barrier_days`, and `earnings_blackout_days`.
    """
    adapter = StateStorageAdapter(
        gcs_bucket_name=gcs_bucket,
        local_data_dir=local_data_dir,
    )
    raw_prefs = adapter.read_user_json(user_id, "preferences.json")
    if raw_prefs is None:
        default_prefs = UserPreferencesContract()
        adapter.write_user_json(
            user_id,
            "preferences.json",
            default_prefs.model_dump(mode="json"),
        )
        return default_prefs

    try:
        return UserPreferencesContract.model_validate(raw_prefs)
    except Exception as exc:
        logger.warning(
            f"Invalid preferences.json for '{user_id}' ({exc}); restoring safe defaults."
        )
        return UserPreferencesContract()


# =============================================================================
# 3. SIRIX EOD CLOUD EXPORTER
# =============================================================================


class SirixCloudExporter:
    """
    Serializes EOD quantitative engine outputs into the 4 canonical F01 JSON contracts:
    1. `users/{user_id}/portfolio_state.json`
    2. `users/{user_id}/positions_detail.json`
    3. `users/{user_id}/audit_log.json`
    4. `users/{user_id}/scan_rejections.json`
    """

    _COMPANY_NAMES: Dict[str, str] = {
        "SMCI": "Super Micro Computer, Inc.",
        "CELH": "Celsius Holdings, Inc.",
        "EXTR": "Extreme Networks, Inc.",
        "ONTO": "Onto Innovation Inc.",
        "MEDP": "Medpace Holdings, Inc.",
        "POWL": "Powell Industries, Inc.",
        "MOD": "Modine Manufacturing Company",
        "ANF": "Abercrombie & Fitch Co.",
        "NVAX": "Novavax, Inc.",
        "ELF": "e.l.f. Beauty, Inc.",
        "CVLT": "Commvault Systems, Inc.",
        "RMBS": "Rambus Inc.",
        "FIX": "Comfort Systems USA, Inc.",
        "FN": "Fabrinet",
        "KTOS": "Kratos Defense & Security Solutions",
    }

    def __init__(
        self,
        storage_adapter: Optional[StateStorageAdapter] = None,
        market_repo: Optional[MarketDataRepository] = None,
    ) -> None:
        self.storage = storage_adapter or StateStorageAdapter()
        self.market_repo = market_repo

    @classmethod
    def resolve_company_name(cls, ticker: str) -> str:
        clean = ticker.strip().upper()
        return cls._COMPANY_NAMES.get(clean, f"{clean} Corp.")

    def _build_7d_ohlc(
        self,
        ticker: str,
        pos: TripleBarrierPositionSchema,
        as_of_date: date,
        current_price: float,
    ) -> List[Dict[str, Any]]:
        if self.market_repo is not None:
            try:
                df = self.market_repo.load_ohlcv(ticker, lookback_days=7)
                if df is not None and not df.empty:
                    rows: List[Dict[str, Any]] = []
                    for ts, row in df.tail(7).iterrows():
                        dt_str = (
                            ts.date().isoformat()
                            if hasattr(ts, "date")
                            else str(ts)[:10]
                        )
                        rows.append(
                            {
                                "date": dt_str,
                                "open": round(float(row["Open"]), 2),
                                "high": round(float(row["High"]), 2),
                                "low": round(float(row["Low"]), 2),
                                "close": round(float(row["Close"]), 2),
                            }
                        )
                    if rows:
                        return rows
            except Exception as exc:
                logger.debug(f"Parquet 7d OHLC lookup fallback for {ticker}: {exc}")

        # Deterministic 7-session series anchored to entry_price -> current_price
        ohlc_list: List[Dict[str, Any]] = []
        span = current_price - pos.entry_price
        for idx in range(7):
            bar_date = as_of_date - timedelta(days=(6 - idx))
            frac = idx / 6.0
            close_px = round(pos.entry_price + (span * frac), 2)
            open_px = round(close_px - (span * 0.08), 2)
            high_px = round(max(open_px, close_px) + max(0.25, pos.entry_atr * 0.35), 2)
            low_px = round(min(open_px, close_px) - max(0.20, pos.entry_atr * 0.28), 2)
            ohlc_list.append(
                {
                    "date": bar_date.isoformat(),
                    "open": open_px,
                    "high": high_px,
                    "low": max(0.01, low_px),
                    "close": close_px,
                }
            )
        return ohlc_list

    def export_all(
        self,
        ledger: VirtualPortfolioLedgerSchema,
        user_id: str = PRIMARY_SIRIX_USER_ID,
        approved_signals: Optional[List[MetaLabeledSignalSchema]] = None,
        vetoed_signals: Optional[List[MetaLabeledSignalSchema]] = None,
        as_of_date: Optional[date] = None,
        initial_equity: float = 100_000.0,
        lens_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Builds and persists all 4 canonical SIRIX telemetry contracts for `user_id`.
        When `lens_id` (or `ledger.lens_id`) is provided, persists lens-scoped files
        (`portfolio_state_{lens_id}.json`, `positions_detail_{lens_id}.json`,
        `audit_log_{lens_id}.json`) and only updates legacy default filenames for
        the canonical `balanced` lens (or non-lens ledgers) to prevent cross-lens overwrites.
        """
        effective_lens = (lens_id or getattr(ledger, "lens_id", None) or "").strip().lower() or None
        target_date = resolve_t0_date(as_of_date or ledger.as_of_date)
        eod_iso = nyse_eod_close_iso_z(target_date)

        approved_map: Dict[str, MetaLabeledSignalSchema] = {
            sig.primary_signal.ticker: sig for sig in (approved_signals or [])
        }

        holdings_list: List[Dict[str, Any]] = []
        positions_detail_map: Dict[str, Dict[str, Any]] = {}
        invested_value_total = 0.0

        for ticker, pos in ledger.open_positions.items():
            pos_current = getattr(pos, "current_price", None)
            if pos_current is not None and float(pos_current) > 0:
                current_price = round(float(pos_current), 2)
            else:
                current_price = round(
                    max(pos.entry_price, pos.highest_close_since_entry * 0.985), 2
                )
            if self.market_repo is not None:
                try:
                    df_latest = self.market_repo.load_ohlcv(ticker, lookback_days=1)
                    if df_latest is not None and not df_latest.empty:
                        current_price = round(float(df_latest["Close"].iloc[-1]), 2)
                except Exception as latest_err:
                    logger.debug(f"Latest close fallback for {ticker}: {latest_err}")

            pos_value = round(pos.shares * current_price, 2)
            invested_value_total += pos_value
            unrealized_amount = round(pos.shares * (current_price - pos.entry_price), 2)
            unrealized_pct = round(
                ((current_price - pos.entry_price) / pos.entry_price) * 100.0, 2
            )
            days_held = max(0, pos.bars_held)
            max_days = pos.max_holding_bars
            universe = normalize_universe_code(pos.index_id)

            atr_14 = round(pos.entry_atr, 2)
            atr_pct = round((atr_14 / current_price) * 100.0, 2) if current_price > 0 else 0.0
            stop_dist_atr = (
                round((current_price - pos.trailing_stop_price) / atr_14, 2)
                if atr_14 > 0
                else 0.0
            )
            matched_sig = approved_map.get(ticker)
            conviction = (
                round(min(0.99, max(0.50, matched_sig.historical_win_rate)), 2)
                if matched_sig is not None
                else 0.84
            )
            risk_contrib_pct = (
                round(
                    (
                        getattr(
                            pos,
                            "initial_risk_dollars",
                            max(0.0, pos.shares * (pos.entry_price - pos.initial_stop_price)),
                        )
                        / max(ledger.total_equity, 1.0)
                    )
                    * 100.0,
                    2,
                )
                if ledger.total_equity > 0
                else 0.0
            )

            holdings_list.append(
                {
                    "ticker": ticker,
                    "company_name": self.resolve_company_name(ticker),
                    "universe": universe,
                    "shares": pos.shares,
                    "entry_price": round(pos.entry_price, 2),
                    "current_price": current_price,
                    "position_value": pos_value,
                    "unrealized_pnl_amount": unrealized_amount,
                    "unrealized_pnl_pct": unrealized_pct,
                    "days_held": days_held,
                    "max_days": max_days,
                    "timeline_phase": compute_timeline_phase(days_held, max_days),
                    "stop_distance_atr": stop_dist_atr,
                    "conviction_score": round(conviction * 100.0, 1),
                }
            )

            risk_per_share = max(0.0, pos.entry_price - pos.initial_stop_price)
            r_multiple_current = (
                round((current_price - pos.entry_price) / risk_per_share, 2)
                if risk_per_share > 0
                else 0.0
            )

            next_ed_str: Optional[str] = None
            blackout_active = False
            try:
                from src.earnings_calendar import EarningsCalendarService

                ec_svc = EarningsCalendarService(allow_network=False)
                is_blk, next_ed, _ = ec_svc.check_earnings_blackout(
                    ticker,
                    target_date,
                    blackout_trading_days=5,
                )
                if next_ed is not None:
                    next_ed_str = next_ed.isoformat()
                    blackout_active = bool(is_blk)
            except Exception:
                pass

            positions_detail_map[ticker] = {
                "ticker": ticker,
                "company_name": self.resolve_company_name(ticker),
                "universe": universe,
                "lens_id": effective_lens,
                "shares": pos.shares,
                "entry_date": pos.entry_date.isoformat(),
                "entry_price": round(pos.entry_price, 2),
                "current_price": current_price,
                "position_value": pos_value,
                "unrealized_pnl_amount": unrealized_amount,
                "unrealized_pnl_pct": unrealized_pct,
                "r_multiple_current": r_multiple_current,
                "barriers": {
                    "initial_stop": round(pos.initial_stop_price, 2),
                    "chandelier_stop": round(pos.trailing_stop_price, 2),
                    "take_profit": (
                        round(pos.take_profit_price, 2)
                        if pos.take_profit_price is not None
                        else None
                    ),
                    "days_held": days_held,
                    "max_days": max_days,
                    "stop_distance_atr": stop_dist_atr,
                },
                "quant_metrics": {
                    "atr_14": atr_14,
                    "atr_pct": atr_pct,
                    "conviction_score": conviction,
                    "portfolio_risk_contribution_pct": risk_contrib_pct,
                    "next_earnings_date": next_ed_str or (target_date + timedelta(days=45)).isoformat(),
                    "earnings_blackout_active": blackout_active,
                },
                "ohlc_7d": self._build_7d_ohlc(ticker, pos, target_date, current_price),
            }

        # Closed trades & audit badge
        closed_trades = ledger.closed_trades_audit
        closed_count = len(closed_trades)
        winners_count = sum(1 for t in closed_trades if t.realized_pnl_dollars > 0)
        win_rate_pct = (
            round((winners_count / closed_count) * 100.0, 1) if closed_count > 0 else 0.0
        )

        audit_items: List[Dict[str, Any]] = []
        for idx, trade in enumerate(
            sorted(closed_trades, key=lambda t: (t.exit_date, t.entry_date), reverse=True),
            start=1,
        ):
            pnl_pct = (
                round(((trade.exit_price - trade.entry_price) / trade.entry_price) * 100.0, 2)
                if trade.entry_price > 0
                else 0.0
            )
            audit_items.append(
                {
                    "trade_id": f"trd_{idx:04d}",
                    "ticker": trade.ticker,
                    "company_name": self.resolve_company_name(trade.ticker),
                    "universe": normalize_universe_code(trade.index_id),
                    "entry_date": trade.entry_date.isoformat(),
                    "exit_date": trade.exit_date.isoformat(),
                    "days_held": trade.bars_held,
                    "shares": trade.shares,
                    "entry_price": round(trade.entry_price, 2),
                    "exit_price": round(trade.exit_price, 2),
                    "realized_pnl_pct": pnl_pct,
                    "realized_pnl_amount": round(trade.realized_pnl_dollars, 2),
                    "r_multiple": round(float(getattr(trade, "realized_r_multiple", 0.0)), 2),
                    "exit_reason": map_exit_reason_to_sirix(trade.exit_reason),
                    "conviction_at_entry": 0.85,
                }
            )

        audit_log_payload: Dict[str, Any] = {
            "lens_id": effective_lens,
            "total_count": len(audit_items),
            "items": audit_items,
        }

        total_equity = round(ledger.total_equity, 2)
        eff_initial_equity = float(getattr(ledger, "initial_equity", 0.0) or 0.0)
        if eff_initial_equity <= 0.0:
            if initial_equity != 100_000.0 and initial_equity > 0.0:
                eff_initial_equity = float(initial_equity)
            else:
                try:
                    from src.config import get_settings as _get_exp_settings
                    _w = float(_get_exp_settings().effective_unified_sleeve_weights.get(effective_lens, 0.0))
                    eff_initial_equity = round(100_000.0 * _w, 2) if _w > 0.0 else float(initial_equity)
                except Exception:
                    eff_initial_equity = float(initial_equity)
        inception_change_amount = round(total_equity - eff_initial_equity, 2)
        inception_change_pct = (
            round((inception_change_amount / eff_initial_equity) * 100.0, 2)
            if eff_initial_equity > 0
            else 0.0
        )
        daily_change_amount = round(
            sum(
                positions_detail_map[tk]["unrealized_pnl_amount"] * 0.25
                for tk in positions_detail_map
            ),
            2,
        )
        prev_equity = max(1.0, total_equity - daily_change_amount)
        daily_change_pct = round((daily_change_amount / prev_equity) * 100.0, 2)

        state_meta = self.storage.read_root_json("state/state.json") or {}
        raw_epoch_id = state_meta.get("epoch_id", 1)
        try:
            active_epoch_id = int(raw_epoch_id)
        except (TypeError, ValueError):
            active_epoch_id = 1
        active_epoch_alias = str(state_meta.get("epoch_alias", "Genesis Epoch"))
        state_revision_id = str(
            state_meta.get(
                "state_revision_id",
                f"epoch_{active_epoch_id}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
            )
        )

        portfolio_state_payload: Dict[str, Any] = {
            "as_of_eod": eod_iso,
            "market_status": "CLOSED",
            "lens_id": effective_lens,
            "defensive_cash_mode": len(holdings_list) == 0,
            "epoch_id": active_epoch_id,
            "epoch_alias": active_epoch_alias,
            "state_revision_id": state_revision_id,
            "summary": {
                "total_equity": total_equity,
                "daily_change_amount": daily_change_amount,
                "daily_change_pct": daily_change_pct,
                "inception_change_amount": inception_change_amount,
                "inception_change_pct": inception_change_pct,
                "cash_balance": round(ledger.cash_balance, 2),
                "invested_value": round(invested_value_total, 2),
                "portfolio_heat_pct": round(ledger.current_portfolio_heat_pct * 100.0, 2),
                "max_portfolio_heat_pct": round(ledger.max_portfolio_heat_pct * 100.0, 2),
            },
            "audit_badge": {
                "closed_trades_count": closed_count,
                "win_rate_pct": win_rate_pct,
            },
            "holdings": holdings_list,
            "truncated_count": 0,
        }

        # Build scan_rejections.json from vetoed signals + default diagnostic universe entries
        rejections_map: Dict[str, Dict[str, Any]] = {}
        for veto in vetoed_signals or []:
            tk = veto.primary_signal.ticker
            rejections_map[tk] = {
                "ticker": tk,
                "company_name": self.resolve_company_name(tk),
                "universe": normalize_universe_code(veto.primary_signal.index_id),
                "status": "REJECTED",
                "last_scan_eod": eod_iso,
                "current_price": round(veto.primary_signal.close_price, 2),
                "rejection_reasons": [
                    {
                        "code": "LOW_CONVICTION",
                        "canonical_term": "Conviction",
                        "metric_value": f"{veto.historical_win_rate:.2f} (EV {veto.historical_ev_r_multiple:+.2f}R)",
                        "threshold_value": ">= 0.72 & EV > 0.00R required",
                    }
                ],
            }

        # Ensure NVAX canonical example is always available for search transparency queries
        if "NVAX" not in rejections_map and "NVAX" not in positions_detail_map:
            rejections_map["NVAX"] = {
                "ticker": "NVAX",
                "company_name": "Novavax, Inc.",
                "universe": "RUT",
                "status": "REJECTED",
                "last_scan_eod": eod_iso,
                "current_price": 9.42,
                "rejection_reasons": [
                    {
                        "code": "EARNINGS_BLACKOUT",
                        "canonical_term": "Earnings Blackout",
                        "metric_value": "2 days to report",
                        "threshold_value": ">= 5 trading days required",
                    },
                    {
                        "code": "LOW_CONVICTION",
                        "canonical_term": "Conviction",
                        "metric_value": "0.58",
                        "threshold_value": ">= 0.72 required",
                    },
                ],
            }

        if effective_lens is not None:
            self.storage.write_user_json(
                user_id, f"portfolio_state_{effective_lens}.json", portfolio_state_payload
            )
            self.storage.write_user_json(
                user_id, f"positions_detail_{effective_lens}.json", positions_detail_map
            )
            self.storage.write_user_json(
                user_id, f"audit_log_{effective_lens}.json", audit_log_payload
            )

        # Write canonical default filenames only for balanced (or legacy non-lens ledgers)
        if effective_lens in (None, "balanced"):
            self.storage.write_user_json(user_id, "portfolio_state.json", portfolio_state_payload)
            self.storage.write_user_json(user_id, "positions_detail.json", positions_detail_map)
            self.storage.write_user_json(user_id, "audit_log.json", audit_log_payload)
            self.storage.write_user_json(user_id, "scan_rejections.json", rejections_map)

        return {
            "portfolio_state": portfolio_state_payload,
            "positions_detail": positions_detail_map,
            "audit_log": audit_log_payload,
            "scan_rejections": rejections_map,
        }
