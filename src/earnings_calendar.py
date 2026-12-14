"""
Point-in-Time Earnings Calendar & Blackout Guard Service (SIRIX Phase 4 / Lever 3).

Provides deterministic, disk-cached earnings announcement lookups so the engine can
veto new buy entries within `earnings_blackout_trading_days` (default: 5) of an
upcoming corporate earnings report — preventing unhedgeable overnight gap-throughs
(-1.5R to -3.0R) during earnings seasons.

Architecture Invariants:
- Fail-Open Resilience: network timeouts, rate limits, or missing tickers NEVER
  crash an EOD or Replay cycle; they log a warning and return `(False, None, None)`.
- Point-in-Time Correctness: given `as_of_date`, only checks whether an upcoming
  earnings date `E >= as_of_date` falls within `[0, blackout_trading_days]` business days.
- Disk Cache Persistence: caches all historical + upcoming earnings dates per ticker
  in `data/cache/earnings_calendar.json` (shared across GitHub Actions cache runs).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("SwingQuantEngine.EarningsCalendar")


class EarningsCalendarService:
    """
    Disk-cached Point-in-Time corporate earnings calendar provider.
    Uses `yfinance` lazily on shortlisted candidates only, with atomic JSON caching.
    """

    def __init__(
        self,
        cache_path: Path = Path("data/cache/earnings_calendar.json"),
        *,
        allow_network: bool = True,
        cache_ttl_days: int = 7,
        fetcher: Optional[Callable[[str], List[date]]] = None,
    ) -> None:
        self.cache_path: Path = Path(cache_path)
        self.allow_network: bool = allow_network
        self.cache_ttl_days: int = max(1, int(cache_ttl_days))
        self._fetcher = fetcher
        self._cache: Dict[str, Dict[str, object]] = {}
        self._dirty: bool = False
        self._load_cache()

    def _load_cache(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._cache = raw
        except Exception as exc:
            logger.warning(
                "Failed to load earnings calendar cache %s: %s (starting fresh)",
                self.cache_path,
                exc,
            )
            self._cache = {}

    def save_cache(self) -> None:
        if not self._dirty:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.cache_path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(self._cache, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            os.replace(tmp_path, self.cache_path)
            self._dirty = False
        except Exception as exc:
            logger.warning(
                "Failed to persist earnings calendar cache %s: %s",
                self.cache_path,
                exc,
            )

    def _is_entry_fresh(self, entry: Dict[str, object], as_of_date: Optional[date]) -> bool:
        """
        Determines whether a cached ticker entry can be served without a network refresh.
        For historical replay dates (older than 14 days from today), any cached entry
        is valid since historical earnings dates are immutable.
        """
        if as_of_date is not None and as_of_date < (date.today() - timedelta(days=14)):
            return True
        fetched_raw = entry.get("fetched_at_utc")
        if not isinstance(fetched_raw, str):
            return False
        try:
            fetched_dt = datetime.fromisoformat(fetched_raw.replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - fetched_dt
            return age <= timedelta(days=self.cache_ttl_days)
        except Exception:
            return False

    @staticmethod
    def _default_yfinance_fetch(ticker: str) -> List[date]:
        """Fetches up to 24 historical + upcoming earnings dates via yfinance (fail-open)."""
        import yfinance as yf  # lazy import so tests/offline environments stay fast

        dates: set[date] = set()
        yf_ticker = yf.Ticker(ticker)

        # Primary source: get_earnings_dates returns both upcoming and ~16-24 historical quarters
        try:
            ed_df = yf_ticker.get_earnings_dates(limit=24)
            if ed_df is not None and not ed_df.empty:
                for idx_val in ed_df.index:
                    try:
                        if hasattr(idx_val, "date"):
                            dates.add(idx_val.date())
                        else:
                            dates.add(date.fromisoformat(str(idx_val)[:10]))
                    except Exception:
                        continue
        except Exception as exc:
            logger.debug("yfinance get_earnings_dates failed for %s: %s", ticker, exc)

        # Secondary fallback: ticker.calendar upcoming earnings date
        if not dates:
            try:
                cal = yf_ticker.calendar
                if isinstance(cal, dict):
                    cal_dates = cal.get("Earnings Date") or []
                    if not isinstance(cal_dates, list):
                        cal_dates = [cal_dates]
                    for val in cal_dates:
                        try:
                            if hasattr(val, "date"):
                                dates.add(val.date())
                            elif isinstance(val, date):
                                dates.add(val)
                            else:
                                dates.add(date.fromisoformat(str(val)[:10]))
                        except Exception:
                            continue
            except Exception as exc:
                logger.debug("yfinance calendar fallback failed for %s: %s", ticker, exc)

        return sorted(dates)

    def get_earnings_dates(
        self,
        ticker: str,
        *,
        as_of_date: Optional[date] = None,
    ) -> List[date]:
        """Returns sorted list of known earnings announcement dates for `ticker`."""
        sym = ticker.strip().upper()
        if not sym:
            return []

        cached = self._cache.get(sym)
        if isinstance(cached, dict) and self._is_entry_fresh(cached, as_of_date):
            raw_dates = cached.get("dates", [])
            if isinstance(raw_dates, list):
                parsed: List[date] = []
                for d_str in raw_dates:
                    try:
                        parsed.append(date.fromisoformat(str(d_str)[:10]))
                    except Exception:
                        continue
                return sorted(parsed)

        if not self.allow_network and self._fetcher is None:
            return []

        try:
            fetch_fn = self._fetcher or self._default_yfinance_fetch
            fetched_dates = sorted(set(fetch_fn(sym)))
            self._cache[sym] = {
                "dates": [d.isoformat() for d in fetched_dates],
                "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            self._dirty = True
            return fetched_dates
        except Exception as exc:
            logger.warning(
                "Earnings calendar lookup failed for %s (fail-open): %s", sym, exc
            )
            return []

    def check_earnings_blackout(
        self,
        ticker: str,
        as_of_date: date,
        *,
        blackout_trading_days: int = 5,
    ) -> Tuple[bool, Optional[date], Optional[int]]:
        """
        Point-in-Time check: returns `(is_blackout, next_earnings_date, trading_days_until)`.
        `is_blackout` is True when an upcoming earnings date `E >= as_of_date` is within
        `[0, blackout_trading_days]` business days of `as_of_date`.
        """
        dates = self.get_earnings_dates(ticker, as_of_date=as_of_date)
        if not dates:
            return False, None, None

        upcoming = [d for d in dates if d >= as_of_date]
        if not upcoming:
            return False, None, None

        next_ed = upcoming[0]
        trading_days_until = int(
            np.busday_count(as_of_date.isoformat(), next_ed.isoformat())
        )
        is_blackout = 0 <= trading_days_until <= max(0, int(blackout_trading_days))
        return is_blackout, next_ed, trading_days_until
