"""
Cash Yield Stacking (Idle Cash Interest Accrual).

Models an automatic `SGOV` / 3-month US Treasury Bill parking mechanism for the
uninvested `cash_balance` of every Style Parliament lens ledger.

Design guarantees:
- Point-in-Time (zero look-ahead): the annualized yield applied on session `t`
  is the latest 13-week T-Bill (`^IRX`) observation STRICTLY BEFORE `t`
  (i.e. `t-1`, forward-filled across weekends / market holidays).
- Daily compounding once per NYSE session on beginning-of-day settled cash:
      daily_rate     = (1 + max(0, y - expense_ratio)) ** (1/252) - 1
      daily_interest = max(0, cash_balance) * daily_rate
- Idempotent per ledger via `last_cash_yield_date` (never accrues twice for the
  same session), and fully isolated from signals / barriers / sizing logic.
- Feature-flagged (`enable_cash_yield=False` by default) -> zero accrual.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

logger = logging.getLogger("SwingQuantEngine.CashYield")

TRADING_SESSIONS_PER_YEAR: float = 252.0
IRX_TICKER: str = "^IRX"
FRED_DTB3_CSV_URL: str = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3"
DEFAULT_RATE_CACHE_PATH: Path = Path("data/reference/irx_daily.csv")
# Max allowed staleness (calendar days) between the latest cached observation and `t-1`
MAX_RATE_STALENESS_DAYS: int = 7


# =============================================================================
# 1. PURE MATH
# =============================================================================


def compute_daily_rate(
    annual_yield_decimal: float,
    expense_ratio_annual: float = 0.0,
    sessions_per_year: float = TRADING_SESSIONS_PER_YEAR,
) -> float:
    """Converts an annualized yield (decimal) into a per-session compounding rate, net of expenses."""
    net_annual = max(0.0, float(annual_yield_decimal) - max(0.0, float(expense_ratio_annual)))
    if net_annual <= 0.0:
        return 0.0
    return (1.0 + net_annual) ** (1.0 / float(sessions_per_year)) - 1.0


def compute_daily_interest(
    cash_balance: float,
    annual_yield_decimal: float,
    expense_ratio_annual: float = 0.0,
) -> float:
    """Daily interest on non-negative idle cash (unrounded)."""
    return max(0.0, float(cash_balance)) * compute_daily_rate(annual_yield_decimal, expense_ratio_annual)


# =============================================================================
# 2. POINT-IN-TIME RISK-FREE RATE PROVIDER
# =============================================================================


def _normalize_rate_series(raw: pd.Series) -> pd.Series:
    """Normalizes a percent-quoted yield series (e.g. 4.50) into a sorted decimal series (0.045)."""
    s = pd.to_numeric(raw, errors="coerce").dropna()
    s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return (s / 100.0).astype(float)


def fetch_irx_from_yfinance(start: date, end: date) -> Optional[pd.Series]:
    """Downloads daily ^IRX closes (percent) via yfinance. Returns decimal series or None."""
    try:
        import yfinance as yf  # type: ignore

        df = yf.download(
            IRX_TICKER,
            start=start.isoformat(),
            end=(end + timedelta(days=1)).isoformat(),
            progress=False,
            auto_adjust=False,
        )
        if df is None or df.empty:
            return None
        close = df["Close"]
        if isinstance(close, pd.DataFrame):
            close = close.iloc[:, 0]
        series = _normalize_rate_series(close)
        return series if not series.empty else None
    except Exception as exc:  # pragma: no cover - network dependent
        logger.warning("^IRX yfinance fetch failed: %s", exc)
        return None


def fetch_dtb3_from_fred(start: date, end: date) -> Optional[pd.Series]:
    """Fallback: FRED DTB3 (3-Month T-Bill secondary market rate, percent). Returns decimal series or None."""
    try:
        import requests

        resp = requests.get(FRED_DTB3_CSV_URL, timeout=20)
        resp.raise_for_status()
        df = pd.read_csv(io.StringIO(resp.text))
        date_col, val_col = df.columns[0], df.columns[1]
        df[date_col] = pd.to_datetime(df[date_col])
        df = df[(df[date_col] >= pd.Timestamp(start)) & (df[date_col] <= pd.Timestamp(end))]
        series = _normalize_rate_series(df.set_index(date_col)[val_col])
        return series if not series.empty else None
    except Exception as exc:  # pragma: no cover - network dependent
        logger.warning("FRED DTB3 fetch failed: %s", exc)
        return None


@dataclass
class RiskFreeRateProvider:
    """
    Point-in-time annualized risk-free yield lookup (decimal).

    `get_point_in_time_yield(t)` returns the latest observation with
    `observation_date < t` (strict `t-1` alignment, forward-filled). If no
    observation exists, returns `default_annual_yield_decimal`.
    """

    series: pd.Series
    default_annual_yield_decimal: float = 0.0
    source: str = "NONE"

    def get_point_in_time_yield(self, session_date: date) -> float:
        if self.series is None or self.series.empty:
            return float(self.default_annual_yield_decimal)
        cutoff = pd.Timestamp(session_date)
        eligible = self.series.loc[self.series.index < cutoff]
        if eligible.empty:
            return float(self.default_annual_yield_decimal)
        val = float(eligible.iloc[-1])
        return val if val == val else float(self.default_annual_yield_decimal)  # NaN guard

    def covers(self, session_date: date) -> bool:
        """True if the latest observation before `session_date` is fresh (<= MAX_RATE_STALENESS_DAYS)."""
        if self.series is None or self.series.empty:
            return False
        cutoff = pd.Timestamp(session_date)
        if self.series.index.min() >= cutoff:
            return False
        eligible = self.series.loc[self.series.index < cutoff]
        if eligible.empty:
            return False
        return (cutoff - eligible.index[-1]).days <= MAX_RATE_STALENESS_DAYS

    @classmethod
    def from_csv(cls, path: Path, default_annual_yield_decimal: float = 0.0) -> "RiskFreeRateProvider":
        df = pd.read_csv(path)
        series = pd.Series(
            df["annual_yield_decimal"].astype(float).values,
            index=pd.to_datetime(df["date"]),
        ).sort_index()
        return cls(series=series, default_annual_yield_decimal=default_annual_yield_decimal, source=f"CSV:{path}")

    def to_csv(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        out = pd.DataFrame(
            {
                "date": [d.date().isoformat() for d in self.series.index],
                "annual_yield_decimal": [round(float(v), 6) for v in self.series.values],
            }
        )
        out.to_csv(path, index=False)

    @classmethod
    def load(
        cls,
        *,
        start_date: date,
        end_date: date,
        default_annual_yield_decimal: float = 0.0,
        cache_path: Optional[Path] = DEFAULT_RATE_CACHE_PATH,
        fetchers: Optional[list[Callable[[date, date], Optional[pd.Series]]]] = None,
    ) -> "RiskFreeRateProvider":
        """
        Resolution order: local CSV cache (if it covers `start_date` and `end_date`)
        -> `^IRX` via yfinance -> FRED `DTB3` -> constant fallback.
        """
        cached: Optional[RiskFreeRateProvider] = None
        if cache_path is not None and Path(cache_path).exists():
            try:
                cached = cls.from_csv(Path(cache_path), default_annual_yield_decimal)
                if cached.covers(start_date) and cached.covers(end_date):
                    logger.info("Cash yield rate source: %s (%d obs)", cached.source, len(cached.series))
                    return cached
            except Exception as exc:
                logger.warning("Rate cache read failed (%s): %s", cache_path, exc)

        fetch_start = start_date - timedelta(days=30)
        for fetcher in fetchers if fetchers is not None else [fetch_irx_from_yfinance, fetch_dtb3_from_fred]:
            series = fetcher(fetch_start, end_date)
            if series is not None and not series.empty:
                if cached is not None and not cached.series.empty:
                    series = pd.concat([cached.series, series])
                    series = series[~series.index.duplicated(keep="last")].sort_index()
                provider = cls(
                    series=series,
                    default_annual_yield_decimal=default_annual_yield_decimal,
                    source=getattr(fetcher, "__name__", "FETCHER"),
                )
                if cache_path is not None:
                    try:
                        provider.to_csv(Path(cache_path))
                    except Exception as exc:  # pragma: no cover
                        logger.debug("Rate cache write skipped: %s", exc)
                logger.info("Cash yield rate source: %s (%d obs)", provider.source, len(series))
                return provider

        if cached is not None and not cached.series.empty:
            logger.warning("Using stale rate cache %s (no fresh source reachable).", cached.source)
            return cached
        logger.warning(
            "No risk-free rate data available; using constant fallback %.4f.",
            default_annual_yield_decimal,
        )
        return cls(
            series=pd.Series(dtype=float),
            default_annual_yield_decimal=default_annual_yield_decimal,
            source="CONSTANT_FALLBACK",
        )


# =============================================================================
# 3. LEDGER ACCRUAL
# =============================================================================


def accrue_ledger_cash_yield(
    ledger: "VirtualPortfolioLedgerSchema",  # noqa: F821 - forward ref, avoids import cycle
    *,
    session_date: date,
    annual_yield_decimal: float,
    expense_ratio_annual: float = 0.0,
    equity_parking_weight: float = 0.0,
    equity_daily_return: float = 0.0,
) -> float:
    """
    Accrues one session of idle-cash return on the ledger's beginning-of-day settled cash.
    Idempotent per `session_date` via `ledger.last_cash_yield_date`. Mutates the
    ledger in-place and returns the credited (cent-rounded) dollars.

    When `equity_parking_weight > 0.0` (STAGING bull-market cash parking), splits settled
    cash between `SGOV` (`1 - equity_parking_weight`) and equity proxy (`equity_parking_weight`
    earning `equity_daily_return`). When `0.0`, preserves exact production SGOV behavior.
    """
    session_iso = session_date.isoformat()
    last = getattr(ledger, "last_cash_yield_date", None)
    if last is not None and str(last) >= session_iso:
        return 0.0

    w_eq = max(0.0, min(1.0, float(equity_parking_weight)))
    cash_bal = float(ledger.cash_balance)
    if w_eq > 0.0 and cash_bal > 0.0:
        sgov_part = compute_daily_interest(
            cash_bal * (1.0 - w_eq), annual_yield_decimal, expense_ratio_annual
        )
        eq_part = (cash_bal * w_eq) * float(equity_daily_return)
        delta = sgov_part + eq_part
        new_cash = max(0.0, round(cash_bal + delta, 2))
        credited = round(new_cash - cash_bal, 2)
        if credited != 0.0:
            ledger.cash_balance = new_cash
            ledger.cumulative_cash_yield_dollars = round(
                float(ledger.cumulative_cash_yield_dollars) + credited, 2
            )
            ledger.recalculate_equity()
        ledger.last_cash_yield_date = session_iso
        return credited

    interest = compute_daily_interest(cash_bal, annual_yield_decimal, expense_ratio_annual)
    new_cash = round(cash_bal + interest, 2)
    credited = round(new_cash - cash_bal, 2)
    if credited > 0.0:
        ledger.cash_balance = new_cash
        ledger.cumulative_cash_yield_dollars = round(
            float(ledger.cumulative_cash_yield_dollars) + credited, 2
        )
        ledger.recalculate_equity()
    ledger.last_cash_yield_date = session_iso
    return credited if credited > 0.0 else 0.0
