from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Optional, Union
from zoneinfo import ZoneInfo

NY_TIMEZONE: ZoneInfo = ZoneInfo("America/New_York")
NYSE_REGULAR_CLOSE_TIME_ET: dt_time = dt_time(hour=16, minute=0)
EOD_PIPELINE_SCHEDULE_TIME_ET: dt_time = dt_time(hour=16, minute=45)


def now_utc() -> datetime:
    """Returns the current timezone-aware UTC instant."""
    return datetime.now(timezone.utc)


def utc_iso_z(reference_dt: Optional[datetime] = None) -> str:
    """
    Formats an exact instant as an ISO-8601 UTC timestamp ending with `Z`.
    Requires timezone-aware `reference_dt` when supplied.
    """
    if reference_dt is None:
        dt_utc = now_utc()
    else:
        if reference_dt.tzinfo is None or reference_dt.utcoffset() is None:
            raise ValueError(
                "Naive datetime is forbidden in SIRIX market time utilities; "
                "supply a timezone-aware datetime."
            )
        dt_utc = reference_dt.astimezone(timezone.utc)
    return dt_utc.isoformat().replace("+00:00", "Z")


def now_ny(reference_dt: Optional[datetime] = None) -> datetime:
    """
    Returns the timezone-aware `America/New_York` wall-clock datetime for `reference_dt`
    (or the current instant when `reference_dt` is None).
    Rejects naive `datetime` objects to prevent accidental local-clock leakage.
    """
    if reference_dt is None:
        return datetime.now(timezone.utc).astimezone(NY_TIMEZONE)
    if reference_dt.tzinfo is None or reference_dt.utcoffset() is None:
        raise ValueError(
            "Naive datetime is forbidden when resolving America/New_York market time; "
            "supply a timezone-aware datetime."
        )
    return reference_dt.astimezone(NY_TIMEZONE)


def resolve_t0_date(
    target_date: Optional[Union[date, datetime, str]] = None,
    reference_dt: Optional[datetime] = None,
) -> date:
    """
    Canonical SIRIX trading date (`T_0`) resolver strictly anchored to `America/New_York`.

    Resolution precedence:
    1. Explicit `date` (not `datetime`): returned verbatim.
    2. Explicit timezone-aware `datetime`: converted to `America/New_York` before taking `.date()`.
    3. Explicit `str`:
       - Pure ISO calendar date (`YYYY-MM-DD`): parsed via `date.fromisoformat`.
       - ISO-8601 timestamp with timezone/offset or `Z`: parsed and converted to `America/New_York`
         before extracting `.date()`.
    4. `None`: resolves `now_ny(reference_dt).date()` (NEVER raw UTC `.date()` or naive local clock).
    """
    if target_date is None:
        return now_ny(reference_dt).date()

    if isinstance(target_date, datetime):
        return now_ny(target_date).date()

    if isinstance(target_date, date):
        return target_date

    raw = str(target_date).strip()
    if not raw:
        return now_ny(reference_dt).date()

    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        return date.fromisoformat(raw)

    normalized = f"{raw[:-1]}+00:00" if raw.endswith(("Z", "z")) else raw
    parsed_dt = datetime.fromisoformat(normalized)
    if parsed_dt.tzinfo is None or parsed_dt.utcoffset() is None:
        raise ValueError(
            f"Timestamp string '{raw}' lacks timezone offset; supply YYYY-MM-DD or timezone-aware ISO-8601."
        )
    return parsed_dt.astimezone(NY_TIMEZONE).date()

EOD_SESSION_SETTLED_TIME_ET: dt_time = dt_time(hour=16, minute=15)
EOD_WEEKEND_ROLLBACK_CUTOFF_ET: dt_time = dt_time(hour=9, minute=30)


def resolve_scheduled_eod_date(
    target_date: Optional[Union[date, datetime, str]] = None,
    reference_dt: Optional[datetime] = None,
) -> date:
    """
    Resolves the EOD business date (`BIZDATE`) for scheduled/unparameterized EOD runs.

    Explicit `target_date` is honored verbatim. Otherwise, on the NY wall clock:
    - `>= 16:15 ET`: the current NY calendar date (session settled).
    - `< 16:15 ET`: the PRIOR CALENDAR day (a delayed overnight cron belongs to the
      session that already closed). Exception: on Saturday/Sunday at or after 09:30 ET
      the run is not a delayed cron, so the weekend date is kept (gate skips it).
      This function NEVER skips over weekends or
      holidays: the NYSE calendar gate must see the true calendar date so that
      weekend / holiday runs are skipped rather than silently replaying the last
      session. Only intended for the EOD flow (never for `reset`, exporter, API).
    """
    if target_date is not None and str(target_date).strip():
        return resolve_t0_date(target_date=target_date, reference_dt=reference_dt)

    ny_dt = now_ny(reference_dt)
    candidate = ny_dt.date()
    ny_time = ny_dt.timetz().replace(tzinfo=None)
    if ny_time < EOD_SESSION_SETTLED_TIME_ET:
        is_weekend_daytime = (
            candidate.weekday() >= 5 and ny_time >= EOD_WEEKEND_ROLLBACK_CUTOFF_ET
        )
        if not is_weekend_daytime:
            candidate -= timedelta(days=1)
    return candidate


def resolve_t0_iso(
    target_date: Optional[Union[date, datetime, str]] = None,
    reference_dt: Optional[datetime] = None,
) -> str:
    """Returns canonical `T_0` trading date formatted as `YYYY-MM-DD` in `America/New_York`."""
    return resolve_t0_date(target_date=target_date, reference_dt=reference_dt).isoformat()


def nyse_eod_close_utc(trading_date: date) -> datetime:
    """
    Converts NYSE regular session close (`16:00 America/New_York`) on `trading_date`
    into the exact DST-aware UTC instant (`20:00:00Z` during EDT, `21:00:00Z` during EST).
    """
    ny_close = datetime.combine(trading_date, NYSE_REGULAR_CLOSE_TIME_ET, tzinfo=NY_TIMEZONE)
    return ny_close.astimezone(timezone.utc)


def nyse_eod_close_iso_z(trading_date: date) -> str:
    """Returns ISO-8601 UTC (`Z`) timestamp for NYSE 16:00 America/New_York close on `trading_date`."""
    return utc_iso_z(nyse_eod_close_utc(trading_date))


def compute_next_eod_run_utc(
    reference_dt: Optional[datetime] = None,
    schedule_time_et: dt_time = EOD_PIPELINE_SCHEDULE_TIME_ET,
) -> datetime:
    """
    Computes the next scheduled weekday EOD pipeline run (`16:45 America/New_York` by default)
    and returns it as a timezone-aware UTC `datetime`.
    Handles US Daylight Saving Time transitions automatically without hardcoded UTC offsets.
    """
    current_ny = now_ny(reference_dt)
    candidate_date = current_ny.date()
    candidate_ny = datetime.combine(candidate_date, schedule_time_et, tzinfo=NY_TIMEZONE)

    if current_ny >= candidate_ny or candidate_date.weekday() >= 5:
        candidate_date = candidate_date + timedelta(days=1)
        while candidate_date.weekday() >= 5:
            candidate_date = candidate_date + timedelta(days=1)
        candidate_ny = datetime.combine(candidate_date, schedule_time_et, tzinfo=NY_TIMEZONE)

    return candidate_ny.astimezone(timezone.utc)
