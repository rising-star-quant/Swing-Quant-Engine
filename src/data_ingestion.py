from __future__ import annotations

from abc import ABC, abstractmethod
import csv
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta
from html.parser import HTMLParser
from io import StringIO
import json
import logging
import os
from pathlib import Path
import random
import re
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pandas as pd
import requests
import yfinance as yf

try:
    from src.config import SystemSettings, get_settings
    from src.schemas import IndexConfigSchema, IndexTier, MultiTenantStateStoreSchema
    from src.storage import (
        CorporateActionSplitDetectedError,
        MarketDataRepository,
        ParquetMarketDataRepository,
        StorageError,
    )
except ImportError:
    from config import SystemSettings, get_settings  # type: ignore[no-redef]
    from schemas import IndexConfigSchema, IndexTier, MultiTenantStateStoreSchema  # type: ignore[no-redef]
    from storage import (  # type: ignore[no-redef]
        CorporateActionSplitDetectedError,
        MarketDataRepository,
        ParquetMarketDataRepository,
        StorageError,
    )

logger = logging.getLogger("SwingQuantEngine.DataIngestion")
NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = ZoneInfo("UTC")


def _configure_yfinance_tz_cache() -> None:
    """
    Safely relocates the yfinance SQLite timezone cache to an isolated temporary directory
    to prevent `[Errno 17] File exists: '/home/runner/.cache/py-yfinance'` race conditions
    on ephemeral GitHub Actions runners.
    """
    try:
        tz_cache_dir = os.path.join(tempfile.gettempdir(), "py-yfinance")
        os.makedirs(tz_cache_dir, exist_ok=True)
        if hasattr(yf, "set_tz_cache_location"):
            yf.set_tz_cache_location(tz_cache_dir)
    except Exception as exc:
        logger.debug(f"yfinance timezone cache setup skipped: {exc}")


_configure_yfinance_tz_cache()

CANONICAL_OHLCV_COLS: tuple[str, ...] = ("Open", "High", "Low", "Close", "Volume")


# =============================================================================
# 1. CUSTOM INGESTION EXCEPTIONS
# =============================================================================


class DataIngestionError(Exception):
    """Base exception for provider failures, rate-limiting exhaustion, or invalid market data feeds."""


@dataclass(frozen=True)
class ETFConstituentHolding:
    """Normalized constituent holding parsed from a live ETF holdings table (e.g. StockAnalysis IWM)."""

    symbol: str
    name: str = ""
    rank: Optional[int] = None
    weight_pct: Optional[float] = None
    shares: Optional[float] = None
    price: Optional[float] = None
    market_value: Optional[float] = None


class _HTMLTableExtractor(HTMLParser):
    """Lightweight stdlib HTML table parser used as a zero-dependency fallback when lxml is absent."""

    def __init__(self) -> None:
        super().__init__()
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._current_cell_parts: List[str] = []
        self._current_row: List[str] = []
        self._current_table: List[List[str]] = []
        self.tables: List[List[List[str]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag_l = tag.lower()
        if tag_l == "table":
            self._in_table = True
            self._current_table = []
        elif self._in_table and tag_l == "tr":
            self._in_row = True
            self._current_row = []
        elif self._in_row and tag_l in ("td", "th"):
            self._in_cell = True
            self._current_cell_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._current_cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in ("td", "th") and self._in_cell:
            self._current_row.append("".join(self._current_cell_parts).strip())
            self._in_cell = False
        elif tag_l == "tr" and self._in_row:
            if self._current_row:
                self._current_table.append(self._current_row)
            self._in_row = False
        elif tag_l == "table" and self._in_table:
            if self._current_table:
                self.tables.append(self._current_table)
            self._in_table = False


# =============================================================================
# 2. ABSTRACT MARKET DATA PROVIDER INTERFACE
# =============================================================================


class MarketDataProvider(ABC):
    """
    Abstract contract decoupling external market data APIs (yfinance in Phase 1;
    FMP, Polygon.io, or IBKR in Phase 2) from the quantitative engine core.
    """

    @abstractmethod
    def fetch_daily_ohlcv_batch(
        self,
        tickers: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        """
        Fetches daily adjusted OHLCV bars for a sequence of tickers between
        start_date and end_date (inclusive), returning a mapping of
        `ticker -> DataFrame` with columns `["Open", "High", "Low", "Close", "Volume"]`.
        """

    @abstractmethod
    def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        """Resolves and returns the normalized constituent ticker roster for an index."""

    @abstractmethod
    def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
        """
        Returns the relative bid-ask spread `(Ask - Bid) / Mid` per ticker,
        or `0.0` if unavailable in EOD-only fallback mode.
        """


# =============================================================================
# 3. RESILIENT YFINANCE MARKET DATA PROVIDER IMPLEMENTATION
# =============================================================================


class YFinanceMarketDataProvider(MarketDataProvider):
    """
    Production Yahoo Finance market data provider featuring:
    - Chunked batch downloading (`settings.yfinance_batch_size`) with SLA-optimized
      inter-batch jitter (`0.15s - 0.35s`).
    - Exponential backoff retry loops.
    - Point-in-Time (PiT) date boundary truncation and OHLCV bar sanity checks.
    - Dynamic live web constituent resolution (StockAnalysis live `IWM` ETF holdings table for
      `RUT_2000` with zero local CSV fallback; Wikipedia HTML tables for `SP_400` and `SP_500`).
    """

    provider_name: str = "yfinance"
    WIKIPEDIA_SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    WIKIPEDIA_SP400_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"
    STOCKANALYSIS_IWM_HOLDINGS_URL = "https://stockanalysis.com/etf/iwm/holdings/"
    STOCKANALYSIS_IWM_DATA_URL = "https://stockanalysis.com/etf/iwm/holdings/__data.json"
    ISHARES_IWM_HOLDINGS_CSV_URL = (
        "https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/latest-holdings.csv"
    )
    MIN_RUT_2000_CONSTITUENTS: int = 1500
    HTTP_USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )

    FORBIDDEN_TICKER_TOKENS: Set[str] = {
        "-",
        "--",
        "USD",
        "MARGIN",
        "CASH",
        "FUTURES",
        "SWAP",
        "N/A",
        "NAN",
        "NONE",
    }

    _SPACE_SHARE_CLASS_RE = re.compile(r"^([A-Z]{1,4})\s+([A-Z])$")

    def __init__(self, settings: Optional[SystemSettings] = None) -> None:
        self.settings: SystemSettings = settings or get_settings()
        self._stockanalysis_iwm_cache: Optional[List[ETFConstituentHolding]] = None

    @classmethod
    def _normalize_symbol(cls, symbol: str) -> str:
        """
        Normalizes an equity ticker symbol for Alpaca, Yahoo Finance, and SIRIX compatibility:
        - Strips whitespace and leading `$` prefixes (as emitted by StockAnalysis JSON payloads).
        - Converts space-separated single-letter share classes (`MOG A` -> `MOG-A`, as emitted by iShares CSV).
        - Converts share-class separators `.` and `/` to `-` (e.g., `$MOG.A` -> `MOG-A`, `BRK.B` -> `BRK-B`).
        """
        cleaned = symbol.strip().lstrip("$").upper()
        space_match = cls._SPACE_SHARE_CLASS_RE.match(cleaned)
        if space_match:
            cleaned = f"{space_match.group(1)}-{space_match.group(2)}"
        return cleaned.replace(".", "-").replace("/", "-")

    @classmethod
    def _is_valid_equity_symbol(cls, raw_symbol: str) -> bool:
        """
        Validates that a raw ticker string represents a legitimate US equity symbol:
        - Non-empty, no internal spaces (other than single-letter share classes like `MOG A`),
          no exchange colon prefixes (e.g., `OTCPK:`), starts with a letter, not digits-only
        - Not in FORBIDDEN_TICKER_TOKENS ('-', 'USD', 'MARGIN', 'N/A', etc.)
        - Length <= 6 characters after stripping leading `$`
        - Alphanumeric (allowing hyphen for share classes like `MOG-A` / `BRK-B`)
        """
        s = raw_symbol.strip().lstrip("$").upper()
        space_match = cls._SPACE_SHARE_CLASS_RE.match(s)
        if space_match:
            s = f"{space_match.group(1)}-{space_match.group(2)}"
        if not s or " " in s or ":" in s or len(s) > 6:
            return False
        if s in cls.FORBIDDEN_TICKER_TOKENS or s.isdigit():
            return False
        if "USD" in s or "MARGIN" in s:
            return False
        normalized = cls._normalize_symbol(s)
        if not normalized or not normalized[0].isalpha():
            return False
        if normalized.startswith("-") or normalized.endswith("-"):
            return False
        alnum_part = normalized.replace("-", "")
        return bool(alnum_part) and alnum_part.isalnum()

    @staticmethod
    def _deduplicate_preserving_order(symbols: Sequence[str]) -> List[str]:
        return list(dict.fromkeys(symbols))

    def _sanitize_ohlcv_frame(
        self,
        ticker: str,
        df: pd.DataFrame,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> Optional[pd.DataFrame]:
        """
        Enforces strict OHLCV structural and Point-in-Time invariants:
        - Columns exact: ["Open", "High", "Low", "Close", "Volume"]
        - Timezone-naive UTC date-normalized DatetimeIndex, sorted ascending, unique
        - High >= Low, High >= Open, High >= Close, Low <= Open, Low <= Close
        - Close > 0, Open > 0, Low > 0, Volume >= 0
        - Returns None if fewer than 5 valid trading bars remain.
        """
        if df is None or not isinstance(df, pd.DataFrame) or df.empty:
            return None

        working = df.copy()

        col_map: Dict[str, str] = {}
        lower_lookup = {c.lower(): c for c in CANONICAL_OHLCV_COLS}
        for col in working.columns:
            col_lower = str(col).strip().lower()
            if col_lower in lower_lookup:
                col_map[col] = lower_lookup[col_lower]
        if col_map:
            working = working.rename(columns=col_map)

        if any(c not in working.columns for c in CANONICAL_OHLCV_COLS):
            return None

        working = working.loc[:, list(CANONICAL_OHLCV_COLS)].copy()

        try:
            dt_idx = pd.to_datetime(working.index)
        except Exception:
            return None

        if not isinstance(dt_idx, pd.DatetimeIndex):
            return None

        if dt_idx.tz is not None:
            dt_idx = dt_idx.tz_convert("UTC").tz_localize(None)

        working.index = dt_idx.normalize()
        working.index.name = "Date"

        working = working.loc[~working.index.isna()]
        if working.index.has_duplicates:
            working = working[~working.index.duplicated(keep="last")]
        working = working.sort_index(ascending=True)

        if start_date is not None:
            working = working.loc[working.index >= pd.Timestamp(start_date)]
        if end_date is not None:
            working = working.loc[working.index <= pd.Timestamp(end_date)]

        if working.empty:
            return None

        for col in CANONICAL_OHLCV_COLS:
            working[col] = pd.to_numeric(working[col], errors="coerce")

        working = working.replace([np.inf, -np.inf], np.nan).dropna(
            subset=list(CANONICAL_OHLCV_COLS)
        )
        if working.empty:
            return None

        working = working.astype(np.float64)

        sanity_mask = (
            (working["Close"] > 0.0)
            & (working["Open"] > 0.0)
            & (working["High"] > 0.0)
            & (working["Low"] > 0.0)
            & (working["Volume"] >= 0.0)
            & (working["High"] >= working["Low"])
            & (working["High"] >= working["Open"])
            & (working["High"] >= working["Close"])
            & (working["Low"] <= working["Open"])
            & (working["Low"] <= working["Close"])
        )
        working = working.loc[sanity_mask].copy()

        if len(working) < 5:
            logger.debug(
                f"Ticker '{ticker}' discarded by sanity check: only {len(working)} valid bars (< 5 required)."
            )
            return None

        return working

    def _extract_ticker_frames_from_yf_download(
        self,
        raw_df: pd.DataFrame,
        batch_tickers: List[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        """
        Normalizes both single-ticker and multi-ticker `yfinance.download` DataFrames
        into clean per-ticker DataFrames keyed by ticker symbol.
        """
        extracted: Dict[str, pd.DataFrame] = {}
        if raw_df is None or raw_df.empty:
            return extracted

        if isinstance(raw_df.columns, pd.MultiIndex):
            level_0_values = {str(v).upper() for v in raw_df.columns.get_level_values(0)}
            level_1_values = {str(v).upper() for v in raw_df.columns.get_level_values(1)}

            for ticker in batch_tickers:
                ticker_upper = ticker.upper()
                sub_df: Optional[pd.DataFrame] = None

                if ticker_upper in level_0_values:
                    sub_df = raw_df[ticker].copy()
                elif ticker_upper in level_1_values:
                    sub_df = raw_df.xs(ticker, axis=1, level=1).copy()

                if sub_df is not None:
                    clean_df = self._sanitize_ohlcv_frame(
                        ticker=ticker_upper,
                        df=sub_df,
                        start_date=start_date,
                        end_date=end_date,
                    )
                    if clean_df is not None:
                        extracted[ticker_upper] = clean_df
        else:
            if len(batch_tickers) == 1:
                only_ticker = batch_tickers[0].upper()
                clean_df = self._sanitize_ohlcv_frame(
                    ticker=only_ticker,
                    df=raw_df,
                    start_date=start_date,
                    end_date=end_date,
                )
                if clean_df is not None:
                    extracted[only_ticker] = clean_df

        return extracted

    def fetch_daily_ohlcv_batch(
        self,
        tickers: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        """
        Downloads daily adjusted OHLCV data in chunks of `settings.yfinance_batch_size` (default 50)
        with SLA-optimized inter-batch sleep jitter (`random.uniform(0.15, 0.35)` seconds) and
        exponential backoff retries (`settings.yfinance_max_retries`).
        """
        if start_date > end_date:
            raise DataIngestionError(
                f"Invalid date range: start_date ({start_date}) > end_date ({end_date})."
            )

        normalized_tickers = self._deduplicate_preserving_order(
            [self._normalize_symbol(t) for t in tickers if t and t.strip()]
        )
        if not normalized_tickers:
            return {}

        batch_size = max(1, self.settings.yfinance_batch_size)
        max_retries = max(1, self.settings.yfinance_max_retries)
        base_backoff = self.settings.yfinance_base_backoff_sec

        # yfinance `end` is exclusive; add 1 calendar day to include `end_date` EOD bar
        yf_end_exclusive = end_date + timedelta(days=1)

        batches: List[List[str]] = [
            normalized_tickers[i : i + batch_size]
            for i in range(0, len(normalized_tickers), batch_size)
        ]

        results: Dict[str, pd.DataFrame] = {}

        for batch_idx, batch in enumerate(batches):
            if batch_idx > 0:
                time.sleep(random.uniform(0.15, 0.35))

            batch_success = False
            last_error: Optional[Exception] = None

            for attempt in range(max_retries):
                try:
                    raw_df = yf.download(
                        tickers=batch,
                        start=start_date.isoformat(),
                        end=yf_end_exclusive.isoformat(),
                        interval="1d",
                        auto_adjust=True,
                        group_by="ticker",
                        threads=True,
                        progress=False,
                    )
                    batch_frames = self._extract_ticker_frames_from_yf_download(
                        raw_df=raw_df,
                        batch_tickers=batch,
                        start_date=start_date,
                        end_date=end_date,
                    )
                    results.update(batch_frames)
                    batch_success = True
                    break
                except Exception as exc:
                    last_error = exc
                    delay = base_backoff * (2**attempt) + random.uniform(0.0, 0.35)
                    logger.warning(
                        f"yfinance batch {batch_idx + 1}/{len(batches)} failed on attempt "
                        f"{attempt + 1}/{max_retries}: {exc}. Retrying in {delay:.2f}s..."
                    )
                    if attempt < max_retries - 1:
                        time.sleep(delay)

            if not batch_success and last_error is not None:
                raise DataIngestionError(
                    f"Exhausted {max_retries} retries fetching OHLCV batch {batch_idx + 1}/{len(batches)}: {last_error}"
                ) from last_error

        return results

    @staticmethod
    def _is_iwm_small_cap_index(index_config: IndexConfigSchema) -> bool:
        index_id = index_config.index_id.strip().upper()
        return index_id in ("RUT_2000", "RUT", "IWM") or index_config.tier == IndexTier.SMALL_CAP

    def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        """
        Resolves constituent tickers for `index_config.index_id`:
        - `RUT_2000` / `IWM` (Small-Cap): Fetches live holdings from StockAnalysis with
          automatic live secondary fallback to the official iShares IWM CSV holdings endpoint
          (`ISHARES_IWM_HOLDINGS_CSV_URL`) whenever StockAnalysis is blocked, unreachable, or
          returns a truncated/paginated table (< `MIN_RUT_2000_CONSTITUENTS`). Enforces a hard
          minimum constituent count (`>= 1500`) and never reads or falls back to a local CSV file.
        - `SP_400` / `SP_500`: Fetches live Wikipedia constituent tables, with optional local
          fallback only for non-IWM indices when Wikipedia is unreachable.
        """
        index_id = index_config.index_id.strip().upper()

        if self._is_iwm_small_cap_index(index_config):
            holdings = self.fetch_iwm_holdings_from_stockanalysis(
                min_constituents=self.MIN_RUT_2000_CONSTITUENTS,
            )
            live_tickers = self._deduplicate_preserving_order([h.symbol for h in holdings])
            if len(live_tickers) < self.MIN_RUT_2000_CONSTITUENTS:
                error_msg = (
                    f"CRITICAL: Live IWM/RUT_2000 constituent fetch returned only {len(live_tickers)} "
                    f"valid equity symbols for '{index_id}' (minimum required: "
                    f"{self.MIN_RUT_2000_CONSTITUENTS}; local CSV fallback is disabled)."
                )
                logger.error(error_msg)
                raise DataIngestionError(error_msg)
            logger.info(
                f"Loaded {len(live_tickers)} live constituents for '{index_id}' "
                f"(minimum threshold {self.MIN_RUT_2000_CONSTITUENTS} verified)."
            )
            return live_tickers

        try:
            if index_id in ("SP_400", "MID", "MDY") or index_config.tier == IndexTier.MID_CAP:
                live_tickers = self._fetch_wikipedia_table_tickers(
                    self.WIKIPEDIA_SP400_URL, "Symbol"
                )
                logger.info(
                    f"Loaded {len(live_tickers)} live constituents for '{index_id}' from Wikipedia S&P 400 table."
                )
                return live_tickers

            if index_id in ("SP_500", "SPX", "SPY") or index_config.tier == IndexTier.LARGE_CAP:
                live_tickers = self._fetch_wikipedia_table_tickers(
                    self.WIKIPEDIA_SP500_URL, "Symbol"
                )
                logger.info(
                    f"Loaded {len(live_tickers)} live constituents for '{index_id}' from Wikipedia S&P 500 table."
                )
                return live_tickers

            raise DataIngestionError(
                f"Unrecognized index_id '{index_id}' and tier '{index_config.tier}' for live HTTP fetch."
            )
        except Exception as live_exc:
            logger.warning(
                f"Live HTTP constituent fetch for index '{index_id}' failed ({live_exc}). "
                f"Searching for local fallback file..."
            )

        fallback_tickers = self._load_local_fallback_constituents(index_config)
        if fallback_tickers:
            return fallback_tickers

        error_msg = (
            f"CRITICAL: Live constituent fetch failed for index '{index_id}' and no valid local "
            f"fallback file was found under '{self.settings.base_dir / 'config'}'."
        )
        logger.error(error_msg)
        raise DataIngestionError(error_msg)

    def _load_local_fallback_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        """
        Searches for local constituent fallback files under `config/constituents/` and `config/`
        strictly for non-IWM indices (`SP_400`, `SP_500`). Local CSV fallback is explicitly
        disabled for `IWM` / `RUT_2000`.
        """
        if self._is_iwm_small_cap_index(index_config):
            raise DataIngestionError(
                f"Local CSV fallback is disabled for '{index_config.index_id}'; "
                f"IWM holdings must be retrieved live from StockAnalysis."
            )

        index_id = index_config.index_id.strip().upper()
        alias_prefix = index_id.split("_")[0]
        tier_alias = "MID" if index_config.tier == IndexTier.MID_CAP else "SPX"
        base_dir = self.settings.base_dir

        csv_candidates: List[Path] = [
            base_dir / "config" / "constituents" / f"{index_id}.csv",
            base_dir / "config" / "constituents" / f"{alias_prefix}.csv",
            base_dir / "config" / "constituents" / f"{tier_alias}.csv",
        ]
        for csv_path in csv_candidates:
            if csv_path.is_file():
                try:
                    df_csv = pd.read_csv(csv_path)
                    if not df_csv.empty:
                        col_name = (
                            "ticker" if "ticker" in df_csv.columns else str(df_csv.columns[0])
                        )
                        tickers = self._deduplicate_preserving_order(
                            [
                                self._normalize_symbol(str(val))
                                for val in df_csv[col_name].dropna().tolist()
                                if self._is_valid_equity_symbol(str(val))
                            ]
                        )
                        if tickers:
                            logger.info(
                                f"Loaded {len(tickers)} fallback constituents for '{index_id}' from {csv_path}."
                            )
                            return tickers
                except Exception as csv_exc:
                    logger.warning(f"Failed reading local fallback CSV {csv_path}: {csv_exc}")

        txt_candidates: List[Path] = [
            base_dir / "config" / f"constituents_{index_id.lower()}.txt",
            base_dir / "config" / f"constituents_{alias_prefix.lower()}.txt",
            base_dir / "config" / "constituents" / f"{index_id.lower()}.txt",
            base_dir / "config" / "constituents" / f"{alias_prefix.lower()}.txt",
        ]
        for txt_path in txt_candidates:
            if txt_path.is_file():
                try:
                    raw_lines = txt_path.read_text(encoding="utf-8").splitlines()
                    tickers = self._deduplicate_preserving_order(
                        [
                            self._normalize_symbol(line)
                            for line in raw_lines
                            if line.strip()
                            and not line.strip().startswith("#")
                            and self._is_valid_equity_symbol(line)
                        ]
                    )
                    if tickers:
                        logger.info(
                            f"Loaded {len(tickers)} fallback constituents for '{index_id}' from {txt_path}."
                        )
                        return tickers
                except Exception as txt_exc:
                    logger.warning(f"Failed reading local fallback TXT {txt_path}: {txt_exc}")

        return []

    @staticmethod
    def _parse_numeric_field(raw_val: Any) -> Optional[float]:
        """Parses formatted numeric values such as `0.53%`, `$264.06`, `1,513,486`, or floats."""
        if raw_val is None or isinstance(raw_val, bool):
            return None
        if isinstance(raw_val, (int, float)):
            if np.isnan(raw_val) or np.isinf(raw_val):
                return None
            return float(raw_val)
        cleaned = (
            str(raw_val)
            .strip()
            .replace(",", "")
            .replace("%", "")
            .replace("$", "")
            .strip()
        )
        if not cleaned or cleaned in ("-", "--", "N/A", "n/a", "nan", "None"):
            return None
        try:
            parsed = float(cleaned)
            return None if (np.isnan(parsed) or np.isinf(parsed)) else parsed
        except ValueError:
            return None

    @classmethod
    def _decode_sveltekit_devalue(cls, pool: Sequence[Any], value: Any, depth: int = 0) -> Any:
        """
        Recursively resolves SvelteKit `__data.json` devalue index-encoded structures
        into plain Python dicts, lists, and primitives.
        """
        if depth > 25:
            return None
        resolved = value
        if isinstance(value, int):
            if value < 0 or value >= len(pool):
                return None
            resolved = pool[value]
        if isinstance(resolved, list):
            return [cls._decode_sveltekit_devalue(pool, item, depth + 1) for item in resolved]
        if isinstance(resolved, dict):
            return {
                str(k): cls._decode_sveltekit_devalue(pool, v, depth + 1)
                for k, v in resolved.items()
            }
        return resolved

    @classmethod
    def _parse_stockanalysis_data_json(cls, payload: Dict[str, Any]) -> List[ETFConstituentHolding]:
        """
        Extracts and normalizes `IWM` holdings records from StockAnalysis's SvelteKit
        `https://stockanalysis.com/etf/iwm/holdings/__data.json` response.
        """
        nodes = payload.get("nodes")
        if not isinstance(nodes, list):
            raise DataIngestionError("StockAnalysis __data.json missing top-level 'nodes' list.")

        raw_rows: Optional[List[Dict[str, Any]]] = None
        for node in nodes:
            if not isinstance(node, dict):
                continue
            data_pool = node.get("data")
            if not isinstance(data_pool, list) or not data_pool:
                continue
            decoded_root = cls._decode_sveltekit_devalue(data_pool, 0)
            if not isinstance(decoded_root, dict):
                continue
            holdings_table = decoded_root.get("holdingsTable")
            if isinstance(holdings_table, dict) and isinstance(holdings_table.get("data"), list):
                raw_rows = holdings_table["data"]
                break
            if isinstance(holdings_table, list):
                raw_rows = holdings_table
                break

        if not raw_rows:
            raise DataIngestionError(
                "StockAnalysis __data.json did not contain a populated 'holdingsTable.data' array."
            )

        holdings: List[ETFConstituentHolding] = []
        seen_symbols: Set[str] = set()
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            raw_symbol = str(row.get("s") or row.get("symbol") or row.get("ticker") or "").strip()
            if not cls._is_valid_equity_symbol(raw_symbol):
                continue
            normalized_symbol = cls._normalize_symbol(raw_symbol)
            if normalized_symbol in seen_symbols:
                continue
            seen_symbols.add(normalized_symbol)

            rank_num = cls._parse_numeric_field(row.get("no"))
            weight_pct = cls._parse_numeric_field(row.get("holdingWeight") or row.get("weight"))
            shares = cls._parse_numeric_field(row.get("holdingShares") or row.get("shares"))
            price = cls._parse_numeric_field(row.get("price"))
            market_value = (
                round(shares * price, 2)
                if (shares is not None and price is not None)
                else cls._parse_numeric_field(row.get("marketValue"))
            )
            holdings.append(
                ETFConstituentHolding(
                    symbol=normalized_symbol,
                    name=str(row.get("n") or row.get("name") or "").strip(),
                    rank=int(rank_num) if rank_num is not None else None,
                    weight_pct=weight_pct,
                    shares=shares,
                    price=price,
                    market_value=market_value,
                )
            )

        if not holdings:
            raise DataIngestionError(
                "StockAnalysis __data.json parsed 0 valid equity holdings after symbol validation."
            )
        return holdings

    @classmethod
    def _parse_stockanalysis_holdings_html(cls, html_text: str) -> List[ETFConstituentHolding]:
        """
        Extracts and normalizes `IWM` holdings records from the HTML holdings table at
        `https://stockanalysis.com/etf/iwm/holdings/` using pandas `read_html` with a
        stdlib `HTMLParser` fallback.
        """
        candidate_rows: List[Dict[str, Any]] = []

        try:
            tables = pd.read_html(StringIO(html_text))
            for tbl in tables:
                cols_lower = {str(c).strip().lower(): c for c in tbl.columns}
                symbol_col = next(
                    (
                        cols_lower[key]
                        for key in ("symbol", "ticker", "ticker symbol")
                        if key in cols_lower
                    ),
                    None,
                )
                if symbol_col is None:
                    continue
                name_col = cols_lower.get("name")
                rank_col = cols_lower.get("no.") or cols_lower.get("no")
                weight_col = next(
                    (cols_lower[k] for k in cols_lower if "weight" in k),
                    None,
                )
                shares_col = next(
                    (cols_lower[k] for k in cols_lower if "shares" in k),
                    None,
                )
                price_col = next(
                    (cols_lower[k] for k in cols_lower if "price" in k),
                    None,
                )
                for _, rec in tbl.iterrows():
                    candidate_rows.append(
                        {
                            "symbol": rec.get(symbol_col),
                            "name": rec.get(name_col) if name_col is not None else "",
                            "rank": rec.get(rank_col) if rank_col is not None else None,
                            "weight": rec.get(weight_col) if weight_col is not None else None,
                            "shares": rec.get(shares_col) if shares_col is not None else None,
                            "price": rec.get(price_col) if price_col is not None else None,
                        }
                    )
                if candidate_rows:
                    break
        except Exception as pd_exc:
            logger.debug(
                f"pandas.read_html fallback to stdlib HTMLParser for StockAnalysis HTML: {pd_exc}"
            )

        if not candidate_rows:
            extractor = _HTMLTableExtractor()
            extractor.feed(html_text)
            for table in extractor.tables:
                if len(table) < 2:
                    continue
                headers = [h.strip().lower() for h in table[0]]
                symbol_idx = next(
                    (
                        idx
                        for idx, h in enumerate(headers)
                        if h in ("symbol", "ticker", "ticker symbol")
                    ),
                    None,
                )
                if symbol_idx is None:
                    continue
                name_idx = next((idx for idx, h in enumerate(headers) if "name" in h), None)
                rank_idx = next((idx for idx, h in enumerate(headers) if h in ("no.", "no")), None)
                weight_idx = next((idx for idx, h in enumerate(headers) if "weight" in h), None)
                shares_idx = next((idx for idx, h in enumerate(headers) if "shares" in h), None)
                price_idx = next((idx for idx, h in enumerate(headers) if "price" in h), None)

                for raw_cells in table[1:]:
                    if symbol_idx >= len(raw_cells):
                        continue
                    candidate_rows.append(
                        {
                            "symbol": raw_cells[symbol_idx],
                            "name": raw_cells[name_idx] if (name_idx is not None and name_idx < len(raw_cells)) else "",
                            "rank": raw_cells[rank_idx] if (rank_idx is not None and rank_idx < len(raw_cells)) else None,
                            "weight": raw_cells[weight_idx] if (weight_idx is not None and weight_idx < len(raw_cells)) else None,
                            "shares": raw_cells[shares_idx] if (shares_idx is not None and shares_idx < len(raw_cells)) else None,
                            "price": raw_cells[price_idx] if (price_idx is not None and price_idx < len(raw_cells)) else None,
                        }
                    )
                if candidate_rows:
                    break

        holdings: List[ETFConstituentHolding] = []
        seen_symbols: Set[str] = set()
        for row in candidate_rows:
            raw_symbol = str(row.get("symbol") or "").strip()
            if not cls._is_valid_equity_symbol(raw_symbol):
                continue
            normalized_symbol = cls._normalize_symbol(raw_symbol)
            if normalized_symbol in seen_symbols:
                continue
            seen_symbols.add(normalized_symbol)

            rank_num = cls._parse_numeric_field(row.get("rank"))
            weight_pct = cls._parse_numeric_field(row.get("weight"))
            shares = cls._parse_numeric_field(row.get("shares"))
            price = cls._parse_numeric_field(row.get("price"))
            market_value = (
                round(shares * price, 2) if (shares is not None and price is not None) else None
            )
            holdings.append(
                ETFConstituentHolding(
                    symbol=normalized_symbol,
                    name=str(row.get("name") or "").strip(),
                    rank=int(rank_num) if rank_num is not None else None,
                    weight_pct=weight_pct,
                    shares=shares,
                    price=price,
                    market_value=market_value,
                )
            )

        if not holdings:
            raise DataIngestionError(
                "StockAnalysis IWM HTML holdings page parsed 0 valid equity holdings."
            )
        return holdings

    def _http_get_with_retry(
        self,
        url: str,
        headers: Dict[str, str],
        timeout_sec: float = 20.0,
        max_retries: Optional[int] = None,
        base_backoff_sec: Optional[float] = None,
    ) -> httpx.Response:
        """Executes an HTTP GET with exponential backoff + jitter for transient network/429/5xx failures."""
        attempts = max(1, int(max_retries if max_retries is not None else min(3, self.settings.yfinance_max_retries)))
        backoff = float(base_backoff_sec if base_backoff_sec is not None else min(1.0, self.settings.yfinance_base_backoff_sec))
        last_exc: Optional[Exception] = None

        with httpx.Client(timeout=timeout_sec, follow_redirects=True, headers=headers) as client:
            for attempt in range(attempts):
                try:
                    response = client.get(url)
                    if response.status_code in (429, 500, 502, 503, 504):
                        raise httpx.HTTPStatusError(
                            f"Transient HTTP {response.status_code} from {url}",
                            request=response.request,
                            response=response,
                        )
                    response.raise_for_status()
                    return response
                except Exception as exc:
                    last_exc = exc
                    if attempt < attempts - 1:
                        sleep_sec = backoff * (2**attempt) + random.uniform(0.0, 0.25)
                        logger.warning(
                            f"HTTP GET {url} failed on attempt {attempt + 1}/{attempts} ({exc}); "
                            f"retrying in {sleep_sec:.2f}s..."
                        )
                        time.sleep(sleep_sec)

        raise DataIngestionError(
            f"HTTP GET failed for '{url}' after {attempts} attempt(s): {last_exc}"
        ) from last_exc

    @classmethod
    def _parse_ishares_holdings_csv(cls, csv_text: str) -> List[ETFConstituentHolding]:
        """
        Parses the official iShares IWM CSV holdings download
        (`https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/latest-holdings.csv`),
        skipping the BlackRock metadata preamble, filtering strictly to `Asset Class == "Equity"`,
        normalizing space-separated share classes (`MOG A` -> `MOG-A`), and excluding cash,
        futures, CUSIPs, and trailing legal disclaimers.
        """
        cleaned_text = csv_text.lstrip("\ufeff")
        head_sample = cleaned_text[:512].lstrip().lower()
        if head_sample.startswith("<!doctype html") or head_sample.startswith("<html"):
            raise DataIngestionError(
                "Official iShares IWM holdings endpoint returned an HTML page instead of CSV."
            )

        lines = cleaned_text.splitlines()
        header_idx: Optional[int] = None
        for idx, line in enumerate(lines[:40]):
            stripped = line.strip()
            if stripped.startswith("Ticker,") or stripped.startswith('"Ticker",'):
                header_idx = idx
                break

        if header_idx is None:
            raise DataIngestionError(
                "Official iShares IWM CSV response missing canonical 'Ticker,...' header row."
            )

        reader = csv.DictReader(StringIO("\n".join(lines[header_idx:])))
        holdings: List[ETFConstituentHolding] = []
        seen_symbols: Set[str] = set()
        rank_counter = 0

        for row in reader:
            if not isinstance(row, dict):
                continue
            asset_class = str(row.get("Asset Class") or "").strip().lower()
            if asset_class and asset_class != "equity":
                continue

            raw_symbol = str(row.get("Ticker") or "").strip()
            if not cls._is_valid_equity_symbol(raw_symbol):
                continue

            # If Asset Class column exists in the CSV, require it to be explicitly "equity"
            # so trailing disclaimer paragraphs with no Asset Class are always skipped.
            if "Asset Class" in row and asset_class != "equity":
                continue

            normalized_symbol = cls._normalize_symbol(raw_symbol)
            if normalized_symbol in seen_symbols:
                continue
            seen_symbols.add(normalized_symbol)
            rank_counter += 1

            weight_pct = cls._parse_numeric_field(row.get("Weight (%)") or row.get("Weight"))
            shares = cls._parse_numeric_field(row.get("Quantity") or row.get("Shares"))
            price = cls._parse_numeric_field(row.get("Price"))
            market_value = cls._parse_numeric_field(row.get("Market Value"))
            if market_value is None and shares is not None and price is not None:
                market_value = round(shares * price, 2)

            holdings.append(
                ETFConstituentHolding(
                    symbol=normalized_symbol,
                    name=str(row.get("Name") or "").strip(),
                    rank=rank_counter,
                    weight_pct=weight_pct,
                    shares=shares,
                    price=price,
                    market_value=market_value,
                )
            )

        if not holdings:
            raise DataIngestionError(
                "Official iShares IWM CSV parsed 0 valid equity holdings."
            )
        return holdings

    def fetch_iwm_holdings_from_stockanalysis(
        self,
        force_refresh: bool = False,
        min_constituents: Optional[int] = None,
    ) -> List[ETFConstituentHolding]:
        """
        Live-fetches full `IWM` (Russell 2000) equity holdings with zero local CSV lookup:
        1. Primary: StockAnalysis SvelteKit structured payload (`STOCKANALYSIS_IWM_DATA_URL`).
        2. Primary HTML fallback: StockAnalysis HTML holdings table (`STOCKANALYSIS_IWM_HOLDINGS_URL`).
        3. Official Secondary Fallback: iShares official IWM CSV holdings endpoint
           (`ISHARES_IWM_HOLDINGS_CSV_URL`) whenever StockAnalysis is blocked, unreachable,
           or returns a truncated/paginated table (< `min_constituents`, default 1,500).
        Caches validated holdings in memory for the current run unless `force_refresh=True`.
        Raises `DataIngestionError` loudly if all live endpoints fail or yield fewer than
        `min_constituents` valid equity tickers.
        """
        required_min = (
            self.MIN_RUT_2000_CONSTITUENTS
            if min_constituents is None
            else max(1, int(min_constituents))
        )
        if (
            not force_refresh
            and self._stockanalysis_iwm_cache
            and len(self._stockanalysis_iwm_cache) >= required_min
        ):
            return list(self._stockanalysis_iwm_cache)

        errors: List[str] = []

        json_headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "application/json, text/javascript, */*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": self.STOCKANALYSIS_IWM_HOLDINGS_URL,
        }
        try:
            json_resp = self._http_get_with_retry(
                url=self.STOCKANALYSIS_IWM_DATA_URL,
                headers=json_headers,
            )
            payload = json.loads(json_resp.text)
            if not isinstance(payload, dict):
                raise DataIngestionError("StockAnalysis __data.json root payload is not a JSON object.")
            holdings = self._parse_stockanalysis_data_json(payload)
            if len(holdings) >= required_min:
                self._stockanalysis_iwm_cache = list(holdings)
                logger.info(
                    f"Loaded {len(holdings)} live IWM/RUT_2000 holdings from StockAnalysis __data.json."
                )
                return holdings
            trunc_msg = (
                f"StockAnalysis __data.json returned only {len(holdings)} equity holdings "
                f"(< minimum {required_min}; upstream table is paginated/truncated)."
            )
            errors.append(f"__data.json: {trunc_msg}")
            logger.warning(f"{trunc_msg} Trying fallback live endpoints...")
        except Exception as json_exc:
            errors.append(f"__data.json: {json_exc}")
            logger.warning(
                f"StockAnalysis IWM __data.json fetch/parse failed ({json_exc}); "
                f"trying live StockAnalysis HTML holdings table..."
            )

        html_headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            html_resp = self._http_get_with_retry(
                url=self.STOCKANALYSIS_IWM_HOLDINGS_URL,
                headers=html_headers,
            )
            holdings = self._parse_stockanalysis_holdings_html(html_resp.text)
            if len(holdings) >= required_min:
                self._stockanalysis_iwm_cache = list(holdings)
                logger.info(
                    f"Loaded {len(holdings)} live IWM/RUT_2000 holdings from StockAnalysis HTML table."
                )
                return holdings
            trunc_msg = (
                f"StockAnalysis HTML table returned only {len(holdings)} equity holdings "
                f"(< minimum {required_min}; upstream table is paginated/truncated)."
            )
            errors.append(f"html: {trunc_msg}")
            logger.warning(
                f"{trunc_msg} Falling back to official iShares IWM CSV holdings endpoint..."
            )
        except Exception as html_exc:
            errors.append(f"html: {html_exc}")
            logger.warning(
                f"StockAnalysis IWM HTML fetch/parse failed ({html_exc}); "
                f"falling back to official iShares IWM CSV holdings endpoint..."
            )

        ishares_headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "text/csv,text/plain,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            csv_resp = self._http_get_with_retry(
                url=self.ISHARES_IWM_HOLDINGS_CSV_URL,
                headers=ishares_headers,
                timeout_sec=30.0,
            )
            ishares_holdings = self._parse_ishares_holdings_csv(csv_resp.text)
            if len(ishares_holdings) >= required_min:
                self._stockanalysis_iwm_cache = list(ishares_holdings)
                logger.info(
                    f"Loaded {len(ishares_holdings)} live IWM/RUT_2000 equity constituents "
                    f"from official iShares CSV fallback ({self.ISHARES_IWM_HOLDINGS_CSV_URL})."
                )
                return ishares_holdings
            shortfall_msg = (
                f"Official iShares IWM CSV returned only {len(ishares_holdings)} equity holdings "
                f"(< minimum {required_min})."
            )
            errors.append(f"ishares_csv: {shortfall_msg}")
            logger.error(shortfall_msg)
        except Exception as ishares_exc:
            errors.append(f"ishares_csv: {ishares_exc}")
            logger.error(
                f"Official iShares IWM CSV fallback failed ({ishares_exc})."
            )

        error_msg = (
            f"CRITICAL: Live IWM/RUT_2000 holdings retrieval failed to meet minimum threshold "
            f"({required_min} equity tickers) across StockAnalysis and official iShares CSV "
            f"(local CSV fallback is disabled). Diagnostics: {' | '.join(errors)}"
        )
        logger.error(error_msg)
        raise DataIngestionError(error_msg)

    def _fetch_wikipedia_table_tickers(self, url: str, symbol_column: str) -> List[str]:
        headers = {
            "User-Agent": self.HTTP_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        with httpx.Client(timeout=20.0, follow_redirects=True, headers=headers) as client:
            response = client.get(url)
            response.raise_for_status()
            html_text = response.text

        tables = pd.read_html(StringIO(html_text))
        for tbl in tables:
            cols_map = {str(c).strip().lower(): c for c in tbl.columns}
            for target_col in (symbol_column.lower(), "symbol", "ticker", "ticker symbol"):
                if target_col in cols_map:
                    raw_series = tbl[cols_map[target_col]].dropna().astype(str).tolist()
                    cleaned = self._deduplicate_preserving_order(
                        [
                            self._normalize_symbol(val)
                            for val in raw_series
                            if self._is_valid_equity_symbol(val)
                        ]
                    )
                    if cleaned:
                        return cleaned

        raise DataIngestionError(f"No valid constituent symbol table found at {url}.")

    def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
        """
        Queries `yf.Ticker(t).fast_info` / `.info` for `bid` and `ask` prices,
        computing relative spread `(ask - bid) / ((ask + bid) / 2)`.
        Gracefully returns `0.0` if EOD/after-hours quote fields are zero, missing, or unreachable.
        """
        spreads: Dict[str, float] = {}
        for raw_ticker in tickers:
            ticker = self._normalize_symbol(raw_ticker)
            if not ticker:
                continue

            spread_val = 0.0
            try:
                yf_obj = yf.Ticker(ticker)
                bid = 0.0
                ask = 0.0

                fast_info = getattr(yf_obj, "fast_info", None)
                if fast_info is not None:
                    try:
                        bid = float(fast_info.get("bid", 0.0) or 0.0)
                        ask = float(fast_info.get("ask", 0.0) or 0.0)
                    except Exception:
                        bid, ask = 0.0, 0.0

                if (bid <= 0.0 or ask <= 0.0) and hasattr(yf_obj, "info"):
                    info_dict = yf_obj.info or {}
                    bid = float(info_dict.get("bid", 0.0) or 0.0)
                    ask = float(info_dict.get("ask", 0.0) or 0.0)

                if bid > 0.0 and ask >= bid:
                    mid = 0.5 * (ask + bid)
                    if mid > 0.0:
                        spread_val = round((ask - bid) / mid, 6)
            except Exception as exc:
                logger.debug(f"Spread proxy fallback to 0.0 for '{ticker}': {exc}")
                spread_val = 0.0

            spreads[ticker] = spread_val

        return spreads


# =============================================================================
# 4. POINT-IN-TIME INCREMENTAL INGESTION PIPELINE
# =============================================================================


class DataIngestionPipeline:
    """
    Orchestrates Point-in-Time (PiT) incremental OHLCV synchronization:
    1. Resolves active index rosters + mandatory benchmark ETF tickers.
    2. Applies Pre-Filtering Portfolio Exclusion Gate (while never excluding benchmarks).
    3. Routes tickers into Cold-Start Full Pull (~750 calendar days) vs Delta Rolling Pull (~10 calendar days).
    4. Automatically catches `CorporateActionSplitDetectedError` at `t-1`, purges stale cache,
       and re-hydrates a clean full 500-trading-day history.
    """

    FULL_LOOKBACK_CALENDAR_DAYS = 750
    DELTA_LOOKBACK_CALENDAR_DAYS = 10
    STALE_CACHE_THRESHOLD_DAYS = 15

    def __init__(
        self,
        provider: Optional[MarketDataProvider] = None,
        repository: Optional[MarketDataRepository] = None,
        settings: Optional[SystemSettings] = None,
    ) -> None:
        self.settings: SystemSettings = settings or get_settings()
        self.provider: MarketDataProvider = provider or build_market_data_provider(
            settings=self.settings
        )
        self.repository: MarketDataRepository = repository or ParquetMarketDataRepository(
            settings=self.settings
        )

    def _load_excluded_tickers_denylist(self) -> Set[str]:
        """
        Loads optional operator-managed ticker exclusions (e.g., recently delisted or
        acquired symbols that lag in upstream index tables) from `config/excluded_tickers.txt`.
        """
        denylist_path = self.settings.base_dir / "config" / "excluded_tickers.txt"
        if not denylist_path.is_file():
            return set()

        excluded: Set[str] = set()
        try:
            for raw_line in denylist_path.read_text(encoding="utf-8").splitlines():
                token = raw_line.split("#", 1)[0].strip().upper()
                if token:
                    excluded.add(token.replace(".", "-").replace("/", "-"))
        except OSError as exc:
            logger.warning(f"Unable to read ticker exclusion denylist '{denylist_path}': {exc}")
        return excluded

    def sync_universe_ohlcv(
        self,
        active_indices: Dict[str, IndexConfigSchema],
        excluded_tickers: Set[str],
        as_of_date: date,
    ) -> Dict[str, List[str]]:
        """
        Synchronizes rolling Parquet caches for all eligible constituents and benchmarks up to `as_of_date`.
        Returns a dictionary mapping `index_id -> List[str]` of synced, valid constituent tickers.
        """
        if not active_indices:
            return {}

        denylist_excluded = self._load_excluded_tickers_denylist()
        normalized_excluded = {
            t.strip().upper() for t in excluded_tickers if t and t.strip()
        } | denylist_excluded
        if denylist_excluded:
            logger.info(
                f"Applied {len(denylist_excluded)} operator-excluded tickers from config/excluded_tickers.txt."
            )

        benchmark_tickers = {
            cfg.benchmark_ticker.strip().upper()
            for cfg in active_indices.values()
            if cfg.is_active
        }

        index_to_candidate_tickers: Dict[str, List[str]] = {}
        all_required_tickers: Set[str] = set(benchmark_tickers)

        for idx_id, cfg in active_indices.items():
            if not cfg.is_active:
                continue
            raw_constituents = self.provider.fetch_index_constituents(cfg)
            filtered_constituents = [
                t.strip().upper()
                for t in raw_constituents
                if t.strip().upper() not in normalized_excluded
            ]
            deduped_constituents = list(dict.fromkeys(filtered_constituents))
            if not deduped_constituents:
                error_msg = (
                    f"CRITICAL: Active index '{idx_id}' returned 0 eligible constituents "
                    f"(raw={len(raw_constituents)}, excluded={len(normalized_excluded)}). "
                    f"Refusing to proceed with an empty index universe."
                )
                logger.error(error_msg)
                raise DataIngestionError(error_msg)
            index_to_candidate_tickers[idx_id] = deduped_constituents
            all_required_tickers.update(deduped_constituents)

        # Categorize into Full Cold-Start vs Delta Rolling-Window buckets
        cold_start_tickers: List[str] = []
        delta_tickers: List[str] = []

        for ticker in sorted(all_required_tickers):
            latest_cached = self.repository.get_latest_cached_date(ticker)
            if (
                latest_cached is None
                or (as_of_date - latest_cached).days > self.STALE_CACHE_THRESHOLD_DAYS
            ):
                cold_start_tickers.append(ticker)
            else:
                delta_tickers.append(ticker)

        synced_tickers: Set[str] = set()

        # 1. Execute Cold-Start Full Pull (~500 trading days / ~750 calendar days)
        if cold_start_tickers:
            full_start = as_of_date - timedelta(days=self.FULL_LOOKBACK_CALENDAR_DAYS)
            logger.info(
                f"Executing full cold-start OHLCV pull ({full_start} -> {as_of_date}) "
                f"for {len(cold_start_tickers)} tickers."
            )
            full_frames = self.provider.fetch_daily_ohlcv_batch(
                tickers=cold_start_tickers,
                start_date=full_start,
                end_date=as_of_date,
            )
            for ticker, df in full_frames.items():
                try:
                    self._upsert_to_repository(ticker, df)
                    synced_tickers.add(ticker)
                except StorageError as exc:
                    logger.warning(f"Failed to persist cold-start history for '{ticker}': {exc}")

        # 2. Execute Delta Rolling-Window Pull (~10 calendar days overlap for t-1 split guard)
        if delta_tickers:
            delta_start = as_of_date - timedelta(days=self.DELTA_LOOKBACK_CALENDAR_DAYS)
            logger.info(
                f"Executing incremental delta OHLCV pull ({delta_start} -> {as_of_date}) "
                f"for {len(delta_tickers)} cached tickers."
            )
            delta_frames = self.provider.fetch_daily_ohlcv_batch(
                tickers=delta_tickers,
                start_date=delta_start,
                end_date=as_of_date,
            )

            split_recovery_queue: List[str] = []
            for ticker, df in delta_frames.items():
                try:
                    self._upsert_to_repository(ticker, df)
                    synced_tickers.add(ticker)
                except CorporateActionSplitDetectedError as split_exc:
                    logger.warning(
                        f"Corporate action / split detected at t-1 for '{ticker}' ({split_exc}). "
                        f"Purging stale Parquet cache and queuing full 500-day re-fetch."
                    )
                    self.repository.purge_ticker_history(ticker)
                    split_recovery_queue.append(ticker)
                except StorageError as exc:
                    logger.warning(f"Storage error during delta upsert for '{ticker}': {exc}")

            # 3. Automatic t-1 Split Recovery Full Pull
            if split_recovery_queue:
                full_start = as_of_date - timedelta(days=self.FULL_LOOKBACK_CALENDAR_DAYS)
                recovered_frames = self.provider.fetch_daily_ohlcv_batch(
                    tickers=split_recovery_queue,
                    start_date=full_start,
                    end_date=as_of_date,
                )
                for ticker, clean_df in recovered_frames.items():
                    try:
                        self.repository.save_ohlcv(ticker, clean_df)
                        synced_tickers.add(ticker)
                    except StorageError as exc:
                        logger.error(
                            f"Failed to save post-split re-hydrated history for '{ticker}': {exc}"
                        )

        unfetched_tickers = sorted(all_required_tickers - synced_tickers)
        if unfetched_tickers:
            sample = ", ".join(unfetched_tickers[:15])
            suffix = (
                f" (+{len(unfetched_tickers) - 15} more)"
                if len(unfetched_tickers) > 15
                else ""
            )
            logger.warning(
                f"Universe sync skipped {len(unfetched_tickers)} ticker(s) with no valid OHLCV "
                f"bars (possibly delisted/acquired/invalid): {sample}{suffix}. "
                f"Add permanently delisted symbols to config/excluded_tickers.txt to silence."
            )

        # Build verified per-index constituent lists
        verified_index_constituents: Dict[str, List[str]] = {}
        for idx_id, candidates in index_to_candidate_tickers.items():
            verified_index_constituents[idx_id] = [
                t for t in candidates if t in synced_tickers
            ]

        return verified_index_constituents

    def _upsert_to_repository(self, ticker: str, df: pd.DataFrame) -> None:
        if isinstance(self.repository, ParquetMarketDataRepository):
            self.repository.upsert_ohlcv(
                ticker=ticker,
                incoming_df=df,
                max_window_days=self.settings.backtest_lookback_days,
            )
        else:
            self.repository.save_ohlcv(ticker, df)


# =============================================================================
# 5. STEP C.1 MULTI-INDEX PROVIDERS (ALPACA V2 + COMPOSITE FAILOVER + YFINANCE)
#    AND SMART SLIDING WINDOW ORCHESTRATOR
# =============================================================================


class BaseMarketDataProvider(ABC):
    """
    Abstract contract for market data vendors (Alpaca Data API v2, yfinance).
    Enforces strict Point-in-Time (PiT) upper bounds and adjusted OHLCV schemas
    keyed by MultiIndex `(date, ticker)`.
    """

    provider_name: str = "base"

    @abstractmethod
    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        """Fetches MultiIndex `(date, ticker)` OHLCV DataFrame for a batch of tickers."""

    @abstractmethod
    def fetch_index_constituents(self, index_id: str) -> List[str]:
        """Returns constituent symbols for the given index identifier."""


class AlpacaDataProvider(BaseMarketDataProvider):
    """
    Institutional-grade Market Data provider using Alpaca Data API v2 (`/v2/stocks/bars`).
    Supports multi-symbol chunking (up to 200 symbols/request), cursor pagination
    (`next_page_token`), symbol format normalization (`BRK-B` <-> `BRK.B`),
    America/New_York market-date conversion, and jittered backoff on HTTP 429/5xx.
    """

    provider_name: str = "alpaca"
    BASE_URL: str = "https://data.alpaca.markets/v2/stocks/bars"
    MAX_CHUNK_SIZE: int = 200
    VALID_FEEDS: Tuple[str, str] = ("iex", "sip")

    def __init__(
        self,
        api_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        feed: Optional[str] = None,
        chunk_size: int = 200,
        max_retries: int = 4,
        base_backoff_sec: float = 1.5,
        constituent_fetcher: Optional[BaseMarketDataProvider] = None,
        settings: Optional[SystemSettings] = None,
        timeout_sec: float = 30.0,
    ) -> None:
        settings_api_key = ""
        settings_secret_key = ""
        settings_feed = ""
        if settings is not None:
            if settings.alpaca_api_key is not None:
                settings_api_key = settings.alpaca_api_key.get_secret_value().strip()
            if settings.alpaca_secret_key is not None:
                settings_secret_key = settings.alpaca_secret_key.get_secret_value().strip()
            settings_feed = str(getattr(settings, "alpaca_data_feed", "") or "").strip()

        resolved_api_key = (
            api_key.strip()
            if isinstance(api_key, str) and api_key.strip()
            else (settings_api_key or os.getenv("ALPACA_API_KEY", "").strip())
        )
        resolved_secret_key = (
            secret_key.strip()
            if isinstance(secret_key, str) and secret_key.strip()
            else (settings_secret_key or os.getenv("ALPACA_SECRET_KEY", "").strip())
        )
        resolved_feed = (
            (feed or settings_feed or os.getenv("ALPACA_DATA_FEED", "iex")).strip().lower()
        )
        if resolved_feed not in self.VALID_FEEDS:
            raise ValueError(
                f"Invalid Alpaca data feed '{resolved_feed}'. Supported values: {self.VALID_FEEDS}."
            )

        if not resolved_api_key or not resolved_secret_key:
            raise ValueError(
                "ALPACA_API_KEY and ALPACA_SECRET_KEY must be set for AlpacaDataProvider."
            )

        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be a positive integer, got {chunk_size}.")
        if max_retries <= 0:
            raise ValueError(f"max_retries must be a positive integer, got {max_retries}.")

        self.api_key: str = resolved_api_key
        self.secret_key: str = resolved_secret_key
        self.feed: str = resolved_feed
        self.chunk_size: int = min(int(chunk_size), self.MAX_CHUNK_SIZE)
        self.max_retries: int = int(max_retries)
        self.base_backoff_sec: float = float(base_backoff_sec)
        self.timeout_sec: float = float(timeout_sec)
        self._settings: Optional[SystemSettings] = settings
        self.constituent_fetcher: Optional[BaseMarketDataProvider] = constituent_fetcher

        self.session: requests.Session = requests.Session()
        self.session.headers.update(
            {
                "APCA-API-KEY-ID": self.api_key,
                "APCA-API-SECRET-KEY": self.secret_key,
                "Accept": "application/json",
            }
        )

    def fetch_index_constituents(self, index_id: str) -> List[str]:
        if self.constituent_fetcher is None:
            self.constituent_fetcher = YFinanceDataProvider(settings=self._settings)
        return self.constituent_fetcher.fetch_index_constituents(index_id)

    @staticmethod
    def _to_alpaca_symbol(canonical_ticker: str) -> str:
        """Converts canonical hyphenated share classes (`BRK-B`, `BF-B`) to Alpaca dot format (`BRK.B`, `BF.B`)."""
        return canonical_ticker.strip().lstrip("$").upper().replace("-", ".").replace("/", ".")

    @staticmethod
    def _to_canonical_symbol(alpaca_symbol: str) -> str:
        """Converts Alpaca dot-separated share classes (`BRK.B`, `BF.B`) back to canonical hyphenated format."""
        return alpaca_symbol.strip().lstrip("$").upper().replace(".", "-").replace("/", "-")

    @staticmethod
    def _parse_bar_ny_date(raw_timestamp: Any) -> date:
        """Converts an Alpaca UTC bar timestamp to its America/New_York calendar trading date."""
        ts = pd.Timestamp(raw_timestamp)
        if ts.tzinfo is None:
            ts = ts.tz_localize(UTC_TZ)
        return ts.tz_convert(NY_TZ).date()

    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        if start_date > end_date_inclusive:
            raise DataIngestionError(
                f"Invalid date range: start_date ({start_date}) > end_date_inclusive ({end_date_inclusive})."
            )

        cleaned_canonical = [
            self._to_canonical_symbol(t) for t in tickers if isinstance(t, str) and t.strip()
        ]
        if not cleaned_canonical:
            return pd.DataFrame()

        canonical_to_alpaca: Dict[str, str] = {
            t: self._to_alpaca_symbol(t) for t in dict.fromkeys(cleaned_canonical)
        }
        alpaca_to_canonical: Dict[str, str] = {v: k for k, v in canonical_to_alpaca.items()}
        alpaca_symbols: List[str] = sorted(set(canonical_to_alpaca.values()))

        start_dt_utc = datetime.combine(start_date, dt_time(0, 0), tzinfo=NY_TZ).astimezone(UTC_TZ)
        end_dt_utc = datetime.combine(
            end_date_inclusive, dt_time(23, 59, 59), tzinfo=NY_TZ
        ).astimezone(UTC_TZ)
        start_iso = start_dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = end_dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        chunks: List[List[str]] = [
            alpaca_symbols[i : i + self.chunk_size]
            for i in range(0, len(alpaca_symbols), self.chunk_size)
        ]

        all_records: List[Dict[str, Any]] = []
        for idx, chunk in enumerate(chunks, start=1):
            chunk_records = self._fetch_chunk_paginated(
                symbols=chunk,
                start_iso=start_iso,
                end_iso=end_iso,
                alpaca_to_canonical=alpaca_to_canonical,
                chunk_index=idx,
                total_chunks=len(chunks),
            )
            all_records.extend(chunk_records)

            if idx < len(chunks):
                time.sleep(random.uniform(0.15, 0.35))

        if not all_records:
            return pd.DataFrame()

        df = pd.DataFrame.from_records(all_records)
        df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None).dt.normalize()
        df = df.loc[df["date"] <= pd.Timestamp(end_date_inclusive)].copy()

        numeric_cols = ["open", "high", "low", "close", "volume", "dividends", "splits"]
        for col in numeric_cols:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        df = df.replace([np.inf, -np.inf], np.nan)
        df = df.dropna(subset=["open", "high", "low", "close", "volume"])
        if df.empty:
            return pd.DataFrame()

        for col in numeric_cols:
            df[col] = df[col].astype(np.float64)

        df = df.drop_duplicates(subset=["date", "ticker"], keep="last")
        return (
            df.set_index(["date", "ticker"])
            .loc[:, ["open", "high", "low", "close", "volume", "dividends", "splits"]]
            .sort_index()
        )

    def _fetch_chunk_paginated(
        self,
        symbols: List[str],
        start_iso: str,
        end_iso: str,
        alpaca_to_canonical: Dict[str, str],
        chunk_index: int,
        total_chunks: int,
    ) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        page_token: Optional[str] = None
        symbols_param = ",".join(symbols)

        while True:
            params: Dict[str, Any] = {
                "symbols": symbols_param,
                "timeframe": "1Day",
                "start": start_iso,
                "end": end_iso,
                "adjustment": "all",
                "feed": self.feed,
                "limit": 10000,
            }
            if page_token:
                params["page_token"] = page_token

            payload = self._get_with_backoff(params, chunk_index, total_chunks)
            if not payload:
                break

            bars_by_symbol = payload.get("bars") or {}
            if isinstance(bars_by_symbol, dict):
                for alpaca_sym, bar_list in bars_by_symbol.items():
                    if not isinstance(bar_list, list):
                        continue
                    canonical_ticker = alpaca_to_canonical.get(
                        alpaca_sym, self._to_canonical_symbol(alpaca_sym)
                    )
                    for bar in bar_list:
                        if not isinstance(bar, dict) or "t" not in bar:
                            continue
                        try:
                            ny_date = self._parse_bar_ny_date(bar["t"])
                            records.append(
                                {
                                    "date": ny_date,
                                    "ticker": canonical_ticker,
                                    "open": float(bar["o"]) if bar.get("o") is not None else np.nan,
                                    "high": float(bar["h"]) if bar.get("h") is not None else np.nan,
                                    "low": float(bar["l"]) if bar.get("l") is not None else np.nan,
                                    "close": float(bar["c"]) if bar.get("c") is not None else np.nan,
                                    "volume": float(bar["v"]) if bar.get("v") is not None else np.nan,
                                    "dividends": 0.0,
                                    "splits": 0.0,
                                }
                            )
                        except (KeyError, TypeError, ValueError) as parse_exc:
                            logger.debug(
                                f"[Alpaca Chunk {chunk_index}/{total_chunks}] Skipping malformed bar "
                                f"for '{canonical_ticker}': {parse_exc}"
                            )

            next_token = payload.get("next_page_token")
            if not next_token:
                break
            page_token = str(next_token)

        return records

    def _get_with_backoff(
        self,
        params: Dict[str, Any],
        chunk_index: int,
        total_chunks: int,
    ) -> Optional[Dict[str, Any]]:
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(
                    self.BASE_URL,
                    params=params,
                    timeout=self.timeout_sec,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    return data if isinstance(data, dict) else None
                if resp.status_code in (401, 403):
                    raise PermissionError(
                        f"Alpaca API authentication/permission error ({resp.status_code}): {resp.text[:200]}"
                    )
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise RuntimeError(
                        f"Transient HTTP {resp.status_code}: {resp.text[:200]}"
                    )
                logger.error(
                    f"[Alpaca Chunk {chunk_index}/{total_chunks}] Non-retryable HTTP "
                    f"{resp.status_code}: {resp.text[:200]}"
                )
                return None
            except PermissionError:
                raise
            except Exception as exc:
                wait_time = (self.base_backoff_sec**attempt) + random.uniform(0.1, 0.7)
                logger.warning(
                    f"[Alpaca Chunk {chunk_index}/{total_chunks}] Attempt {attempt}/{self.max_retries} "
                    f"failed ({exc}). Retrying in {wait_time:.2f}s..."
                )
                if attempt < self.max_retries:
                    time.sleep(wait_time)

        logger.error(
            f"[Alpaca Chunk {chunk_index}/{total_chunks}] Exhausted all {self.max_retries} retries."
        )
        return None


class YFinanceProvider(BaseMarketDataProvider):
    """
    Adapter bridging `YFinanceMarketDataProvider` to the `(date, ticker)` MultiIndex
    contract expected by `SmartSlidingWindowOrchestrator` and `CompositeMarketDataProvider`.
    """

    provider_name: str = "yfinance"

    def __init__(
        self,
        chunk_size: int = 50,
        max_retries: int = 4,
        base_backoff_sec: float = 1.5,
        constituent_lists_dir: Path = Path("config/constituents"),
        settings: Optional[SystemSettings] = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.max_retries = max_retries
        self.base_backoff_sec = base_backoff_sec
        self.constituent_lists_dir = constituent_lists_dir
        self._delegate = YFinanceMarketDataProvider(settings=settings)

    def fetch_index_constituents(self, index_id: str) -> List[str]:
        idx_upper = index_id.strip().upper()
        tier = (
            IndexTier.LARGE_CAP
            if idx_upper in ("SP_500", "SPX", "SPY")
            else (
                IndexTier.MID_CAP
                if idx_upper in ("SP_400", "MID", "MDY")
                else IndexTier.SMALL_CAP
            )
        )
        bench = (
            "SPY"
            if tier == IndexTier.LARGE_CAP
            else ("MDY" if tier == IndexTier.MID_CAP else "IWM")
        )
        cfg = IndexConfigSchema(
            index_id=idx_upper,
            display_name=idx_upper,
            benchmark_ticker=bench,
            tier=tier,
            k_stop_atr=2.0,
            k_profit_atr=4.5,
        )
        return self._delegate.fetch_index_constituents(cfg)

    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        per_ticker = self._delegate.fetch_daily_ohlcv_batch(
            tickers=tickers,
            start_date=start_date,
            end_date=end_date_inclusive,
        )
        if not per_ticker:
            return pd.DataFrame()

        frames: List[pd.DataFrame] = []
        for ticker, df in per_ticker.items():
            sub = df.rename(
                columns={
                    "Open": "open",
                    "High": "high",
                    "Low": "low",
                    "Close": "close",
                    "Volume": "volume",
                }
            ).copy()
            sub.index.name = "date"
            sub = sub.reset_index()
            sub["ticker"] = ticker
            sub["dividends"] = 0.0
            sub["splits"] = 0.0
            frames.append(sub)

        combined = pd.concat(frames, axis=0)
        return (
            combined.set_index(["date", "ticker"])
            .loc[:, ["open", "high", "low", "close", "volume", "dividends", "splits"]]
            .sort_index()
        )


YFinanceDataProvider = YFinanceProvider


class CompositeMarketDataProvider(BaseMarketDataProvider):
    """
    Fault-tolerant composite market data provider per Step C.1:
    Routes OHLCV requests to `AlpacaDataProvider` (primary) when configured and healthy,
    seamlessly failing over to `YFinanceDataProvider` (fallback) when credentials are
    missing, primary raises an exception, or primary returns an empty DataFrame.
    """

    provider_name: str = "composite"

    def __init__(
        self,
        primary: Optional[BaseMarketDataProvider],
        fallback: BaseMarketDataProvider,
    ) -> None:
        self.primary: Optional[BaseMarketDataProvider] = primary
        self.fallback: BaseMarketDataProvider = fallback
        self.active_provider_name: str = (
            primary.provider_name if primary is not None else fallback.provider_name
        )

    def fetch_index_constituents(self, index_id: str) -> List[str]:
        constituents = self.fallback.fetch_index_constituents(index_id)
        if not constituents:
            error_msg = (
                f"CRITICAL: CompositeMarketDataProvider resolved 0 constituents for '{index_id}' "
                f"via fallback provider '{self.fallback.provider_name}'."
            )
            logger.error(error_msg)
            raise DataIngestionError(error_msg)
        return constituents

    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        if self.primary is not None:
            try:
                df = self.primary.fetch_ohlcv_batch(tickers, start_date, end_date_inclusive)
                if df is not None and not df.empty:
                    self.active_provider_name = self.primary.provider_name
                    return df
                logger.warning(
                    f"Primary provider ({self.primary.provider_name}) returned empty DataFrame; "
                    f"failing over to fallback provider ({self.fallback.provider_name})."
                )
            except Exception as exc:
                logger.error(
                    f"Primary provider ({self.primary.provider_name}) failed: {exc}. "
                    f"Falling over to {self.fallback.provider_name}."
                )

        self.active_provider_name = self.fallback.provider_name
        return self.fallback.fetch_ohlcv_batch(tickers, start_date, end_date_inclusive)


class AlpacaCompositeMarketDataAdapter(MarketDataProvider):
    """
    Production `MarketDataProvider` adapter wrapping `CompositeMarketDataProvider`
    (`AlpacaDataProvider` -> `YFinanceDataProvider`) so `DataIngestionPipeline` and
    `QuantPipelineOrchestrator` execute sub-15-second Alpaca v2 OHLCV syncs while
    preserving live StockAnalysis/Wikipedia constituent resolution and yfinance failover.
    """

    def __init__(
        self,
        settings: Optional[SystemSettings] = None,
        composite_provider: Optional[CompositeMarketDataProvider] = None,
        yfinance_provider: Optional[YFinanceMarketDataProvider] = None,
    ) -> None:
        self.settings: SystemSettings = settings or get_settings()
        self.yfinance_provider: YFinanceMarketDataProvider = (
            yfinance_provider or YFinanceMarketDataProvider(settings=self.settings)
        )
        self.composite: CompositeMarketDataProvider = (
            composite_provider
            or build_composite_market_data_provider(settings=self.settings)
        )

    @property
    def active_provider_name(self) -> str:
        return self.composite.active_provider_name

    @staticmethod
    def _split_multiindex_to_ticker_frames(
        multi_df: pd.DataFrame,
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        if multi_df is None or multi_df.empty:
            return {}

        frames: Dict[str, pd.DataFrame] = {}
        rename_map = {
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }

        for ticker, group in multi_df.groupby(level="ticker"):
            ticker_str = str(ticker).strip().upper()
            sub = group.droplevel("ticker").rename(columns=rename_map).copy()
            if any(col not in sub.columns for col in CANONICAL_OHLCV_COLS):
                continue

            sub = sub.loc[:, list(CANONICAL_OHLCV_COLS)].copy()
            dt_idx = pd.to_datetime(sub.index)
            if dt_idx.tz is not None:
                dt_idx = dt_idx.tz_convert("UTC").tz_localize(None)
            sub.index = dt_idx.normalize()
            sub.index.name = "Date"
            sub = sub[~sub.index.duplicated(keep="last")].sort_index(ascending=True)
            sub = sub.loc[
                (sub.index >= pd.Timestamp(start_date)) & (sub.index <= pd.Timestamp(end_date))
            ]
            if sub.empty:
                continue

            for col in CANONICAL_OHLCV_COLS:
                sub[col] = pd.to_numeric(sub[col], errors="coerce")
            sub = sub.replace([np.inf, -np.inf], np.nan).dropna(subset=list(CANONICAL_OHLCV_COLS))
            if sub.empty:
                continue

            sub = sub.astype(np.float64)
            sanity_mask = (
                (sub["Close"] > 0.0)
                & (sub["Open"] > 0.0)
                & (sub["High"] > 0.0)
                & (sub["Low"] > 0.0)
                & (sub["Volume"] >= 0.0)
                & (sub["High"] >= sub["Low"])
                & (sub["High"] >= sub["Open"])
                & (sub["High"] >= sub["Close"])
                & (sub["Low"] <= sub["Open"])
                & (sub["Low"] <= sub["Close"])
            )
            sub = sub.loc[sanity_mask].copy()
            if not sub.empty:
                frames[ticker_str] = sub

        return frames

    def fetch_daily_ohlcv_batch(
        self,
        tickers: Sequence[str],
        start_date: date,
        end_date: date,
    ) -> Dict[str, pd.DataFrame]:
        if start_date > end_date:
            raise DataIngestionError(
                f"Invalid date range: start_date ({start_date}) > end_date ({end_date})."
            )
        normalized = list(
            dict.fromkeys(
                YFinanceMarketDataProvider._normalize_symbol(t)
                for t in tickers
                if isinstance(t, str) and t.strip()
            )
        )
        if not normalized:
            return {}

        multi_df = self.composite.fetch_ohlcv_batch(
            tickers=normalized,
            start_date=start_date,
            end_date_inclusive=end_date,
        )
        return self._split_multiindex_to_ticker_frames(
            multi_df=multi_df,
            start_date=start_date,
            end_date=end_date,
        )

    def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
        return self.yfinance_provider.fetch_index_constituents(index_config)

    def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
        return self.yfinance_provider.fetch_current_quotes_spread_proxy(tickers)


def build_composite_market_data_provider(
    settings: Optional[SystemSettings] = None,
) -> CompositeMarketDataProvider:
    """
    Constructs a Step C.1 `CompositeMarketDataProvider` wired with `AlpacaDataProvider`
    as primary whenever `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` are provisioned, and
    `YFinanceDataProvider` as automatic fallback.
    """
    cfg = settings or get_settings()
    fallback = YFinanceDataProvider(settings=cfg)

    has_env_creds = bool(
        os.getenv("ALPACA_API_KEY", "").strip() and os.getenv("ALPACA_SECRET_KEY", "").strip()
    )
    primary: Optional[BaseMarketDataProvider] = None
    if cfg.has_alpaca_credentials or has_env_creds:
        try:
            primary = AlpacaDataProvider(
                settings=cfg,
                constituent_fetcher=fallback,
            )
        except ValueError as exc:
            logger.warning(
                f"AlpacaDataProvider initialization skipped ({exc}); using yfinance fallback."
            )
            primary = None

    return CompositeMarketDataProvider(primary=primary, fallback=fallback)


def build_market_data_provider(
    settings: Optional[SystemSettings] = None,
    composite_provider: Optional[CompositeMarketDataProvider] = None,
) -> MarketDataProvider:
    """
    Returns the default `MarketDataProvider` for `DataIngestionPipeline` and
    `QuantPipelineOrchestrator`, always backed by `CompositeMarketDataProvider`
    (`AlpacaDataProvider` primary when credentials are provisioned, with automatic
    `YFinanceDataProvider` fallback).
    """
    cfg = settings or get_settings()
    resolved_composite = composite_provider or build_composite_market_data_provider(settings=cfg)
    return AlpacaCompositeMarketDataAdapter(
        settings=cfg,
        composite_provider=resolved_composite,
    )


class SmartSlidingWindowOrchestrator:
    """
    Maintains a rolling W-day historical OHLCV window (default 500 trading days)
    stored in Apache Parquet with daily 2-day Delta Fetches, `t-1` Corporate Action
    Overlap Guard (`|C_delta(i, t-1) - C_cache(i, t-1)| / C_cache(i, t-1) > 1e-4`),
    and `config/excluded_tickers.txt` hygiene denylist filtering.
    """

    def __init__(
        self,
        provider: BaseMarketDataProvider,
        cache_path: Path = Path("data/cache/market_data_window.parquet"),
        max_window_bars: int = 500,
        min_required_bars: int = 250,
        reconciliation_tolerance: float = 1e-4,
        excluded_tickers_path: Optional[Path] = Path("config/excluded_tickers.txt"),
    ) -> None:
        self.provider = provider
        self.cache_path = cache_path
        self.max_window_bars = max_window_bars
        self.min_required_bars = min_required_bars
        self.reconciliation_tolerance = reconciliation_tolerance
        self.excluded_tickers_path = excluded_tickers_path
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def filter_candidate_universe(
        constituent_tickers: List[str],
        active_portfolio_tickers: Set[str],
    ) -> List[str]:
        held_upper = {t.upper() for t in active_portfolio_tickers}
        return [t for t in constituent_tickers if t.upper() not in held_upper]

    def _load_excluded_tickers_denylist(self) -> Set[str]:
        if self.excluded_tickers_path is None or not self.excluded_tickers_path.is_file():
            return set()
        excluded: Set[str] = set()
        try:
            for raw_line in self.excluded_tickers_path.read_text(encoding="utf-8").splitlines():
                token = raw_line.split("#", 1)[0].strip().upper()
                if token:
                    excluded.add(token.replace(".", "-").replace("/", "-"))
        except OSError as exc:
            logger.warning(
                f"Unable to read excluded tickers denylist '{self.excluded_tickers_path}': {exc}"
            )
        return excluded

    def sync_daily_market_window(
        self,
        state_store: MultiTenantStateStoreSchema,
        as_of_date: date,
    ) -> Tuple[pd.DataFrame, Set[str]]:
        active_indices: Dict[str, IndexConfigSchema] = {
            idx_id: cfg
            for idx_id, cfg in state_store.index_registry.items()
            if cfg.is_active
        }

        denylist = self._load_excluded_tickers_denylist()

        held_tickers: Set[str] = set()
        for portfolio in state_store.tenant_portfolios.values():
            held_tickers.update(t.strip().upper() for t in portfolio.open_positions.keys())

        universe_tickers: Set[str] = set(held_tickers)
        for idx_id, cfg in active_indices.items():
            universe_tickers.add(cfg.benchmark_ticker.strip().upper())
            constituents = self.provider.fetch_index_constituents(idx_id)
            for sym in constituents:
                normalized = sym.strip().upper().replace(".", "-").replace("/", "-")
                if normalized and normalized not in denylist:
                    universe_tickers.add(normalized)

        sorted_universe = sorted(universe_tickers)
        cached_df = self._load_cached_window(as_of_date)

        if cached_df.empty:
            updated_df = self._hydrate_full_history(sorted_universe, as_of_date)
        else:
            updated_df = self._incremental_delta_sync(cached_df, sorted_universe, as_of_date)

        sanitized_df = self._sanitize_and_trim_window(updated_df, as_of_date)
        self._save_cached_window(sanitized_df)

        return sanitized_df, held_tickers

    def _hydrate_full_history(self, tickers: List[str], as_of_date: date) -> pd.DataFrame:
        if not tickers:
            return pd.DataFrame()
        calendar_lookback = int(self.max_window_bars * 1.52)
        start_date = as_of_date - timedelta(days=calendar_lookback)
        return self.provider.fetch_ohlcv_batch(
            tickers=tickers,
            start_date=start_date,
            end_date_inclusive=as_of_date,
        )

    def _incremental_delta_sync(
        self,
        cached_df: pd.DataFrame,
        universe_tickers: List[str],
        as_of_date: date,
    ) -> pd.DataFrame:
        cached_tickers = set(cached_df.index.get_level_values("ticker").unique())
        missing_tickers = sorted(set(universe_tickers) - cached_tickers)
        existing_tickers = sorted(set(universe_tickers) & cached_tickers)

        if existing_tickers:
            delta_start = as_of_date - timedelta(days=7)
            delta_df = self.provider.fetch_ohlcv_batch(
                tickers=existing_tickers,
                start_date=delta_start,
                end_date_inclusive=as_of_date,
            )
        else:
            delta_df = pd.DataFrame()

        corrupted_tickers = self._detect_corporate_actions(cached_df, delta_df)
        rehydrate_list = sorted(set(missing_tickers) | corrupted_tickers)

        if rehydrate_list:
            rehydrated_df = self._hydrate_full_history(rehydrate_list, as_of_date)
        else:
            rehydrated_df = pd.DataFrame()

        clean_cached = cached_df.loc[
            ~cached_df.index.get_level_values("ticker").isin(rehydrate_list)
        ]
        clean_delta = (
            delta_df.loc[~delta_df.index.get_level_values("ticker").isin(rehydrate_list)]
            if not delta_df.empty
            else pd.DataFrame()
        )

        frames = [f for f in (clean_cached, clean_delta, rehydrated_df) if not f.empty]
        if not frames:
            return pd.DataFrame()

        merged = pd.concat(frames, axis=0)
        merged = merged[~merged.index.duplicated(keep="last")].sort_index()
        return merged

    def _detect_corporate_actions(
        self,
        cached_df: pd.DataFrame,
        delta_df: pd.DataFrame,
    ) -> Set[str]:
        if delta_df.empty:
            return set()

        flagged_tickers: Set[str] = set()

        if "splits" in delta_df.columns and "dividends" in delta_df.columns:
            action_mask = (delta_df["splits"] != 0.0) | (delta_df["dividends"] != 0.0)
            if action_mask.any():
                flagged_tickers.update(
                    delta_df.loc[action_mask].index.get_level_values("ticker").unique()
                )

        common_index = cached_df.index.intersection(delta_df.index)
        if len(common_index) > 0:
            cached_closes = cached_df.loc[common_index, "close"]
            delta_closes = delta_df.loc[common_index, "close"]
            rel_diff = (delta_closes - cached_closes).abs() / cached_closes.replace(0, np.nan)
            discrepancy_mask = rel_diff > self.reconciliation_tolerance
            if discrepancy_mask.any():
                flagged_tickers.update(
                    rel_diff.loc[discrepancy_mask].index.get_level_values("ticker").unique()
                )

        return flagged_tickers

    def _sanitize_and_trim_window(self, df: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
        if df.empty:
            return df

        df = df.loc[df.index.get_level_values("date") <= pd.Timestamp(as_of_date)]

        valid_bar_mask = (
            (df["close"] > 0.0)
            & (df["open"] > 0.0)
            & (df["low"] > 0.0)
            & (df["high"] >= df["low"])
            & (df["high"] >= df["open"])
            & (df["high"] >= df["close"])
            & (df["low"] <= df["open"])
            & (df["low"] <= df["close"])
            & (df["volume"] >= 0)
        )
        df = df.loc[valid_bar_mask].sort_index()
        df = df.groupby(level="ticker", group_keys=False).tail(self.max_window_bars)
        return df

    def _load_cached_window(self, as_of_date: date) -> pd.DataFrame:
        if not self.cache_path.exists():
            return pd.DataFrame()
        df = pd.read_parquet(self.cache_path)
        df = df.loc[df.index.get_level_values("date") <= pd.Timestamp(as_of_date)]
        return df.sort_index()

    def _save_cached_window(self, df: pd.DataFrame) -> None:
        if not df.empty:
            df.to_parquet(self.cache_path, engine="pyarrow", compression="snappy")
