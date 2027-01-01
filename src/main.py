from __future__ import annotations

import argparse
from contextlib import suppress
from datetime import date, datetime, timedelta, timezone
import html
import inspect
import json
import logging
import math
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import time
from typing import Any, Dict, IO, List, Optional, Set, Tuple
import urllib.error
import urllib.request
from uuid import UUID

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

import pandas as pd

try:
    from src.config import (
        SecretRedactingFilter,
        SystemSettings,
        get_settings,
        load_index_registry,
    )
    from src.data_ingestion import (
        AlpacaCompositeMarketDataAdapter,
        AlpacaDataProvider,
        CompositeMarketDataProvider,
        DataIngestionPipeline,
        MarketDataProvider,
        SmartSlidingWindowOrchestrator,
        build_composite_market_data_provider,
    )
    from src.notifier import (
        TelegramDispatchService,
        TelegramNotifier,
        TenantDailyReportPayload,
    )
    from src.quant_engine import (
        FeatureEngineer,
        MetaLabelingBacktestEngine,
        PrimaryScreeningEngine,
        RocketLensEngine,
        RocketPositionState,
        TenantPortfolioReconciler,
    )
    from src.schemas import (
        ClosedTradeAuditSchema,
        DEFAULT_STYLE_POLICIES,
        DirectionalSignalSchema,
        IndexConfigSchema,
        LENS_PORTFOLIO_IDS,
        MetaLabeledSignalSchema,
        MultiTenantStateStoreSchema,
        ProgressiveExposureConfig,
        RocketPolicyConfig,
        STYLE_LENS_ORDER,
        StyleLensId,
        TickerAuditRecordSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )
    from src.storage import (
        DEFAULT_ADMIN_PORTFOLIO_ID,
        DEFAULT_ADMIN_USER_ID,
        JsonPortfolioStateRepository,
        MarketDataRepository,
        ParquetMarketDataRepository,
        PortfolioStateRepository,
        StatelessGCSStateReader,
        save_screening_audit_csv,
    )
    from src.api_exporter import (
        PRIMARY_SIRIX_USER_ID,
        SirixCloudExporter,
        load_user_guardrails,
    )
    from src.market_time import resolve_scheduled_eod_date, resolve_t0_date
    from src.cash_yield import (
        RiskFreeRateProvider,
        accrue_ledger_cash_yield,
        compute_daily_interest,
    )
    from src.drawdown_throttle import (
        evaluate_progressive_exposure,
        record_session_throttle_telemetry,
    )
except ImportError:
    from config import (  # type: ignore[no-redef]
        SecretRedactingFilter,
        SystemSettings,
        get_settings,
        load_index_registry,
    )
    from data_ingestion import (  # type: ignore[no-redef]
        AlpacaCompositeMarketDataAdapter,
        AlpacaDataProvider,
        CompositeMarketDataProvider,
        DataIngestionPipeline,
        MarketDataProvider,
        SmartSlidingWindowOrchestrator,
        build_composite_market_data_provider,
    )
    from notifier import (  # type: ignore[no-redef]
        TelegramDispatchService,
        TelegramNotifier,
        TenantDailyReportPayload,
    )
    from quant_engine import (  # type: ignore[no-redef]
        FeatureEngineer,
        MetaLabelingBacktestEngine,
        PrimaryScreeningEngine,
        RocketLensEngine,
        RocketPositionState,
        TenantPortfolioReconciler,
    )
    from cash_yield import (  # type: ignore[no-redef]
        RiskFreeRateProvider,
        accrue_ledger_cash_yield,
        compute_daily_interest,
    )
    from drawdown_throttle import (  # type: ignore[no-redef]
        evaluate_progressive_exposure,
        record_session_throttle_telemetry,
    )
    from schemas import (  # type: ignore[no-redef]
        ClosedTradeAuditSchema,
        DEFAULT_STYLE_POLICIES,
        DirectionalSignalSchema,
        IndexConfigSchema,
        LENS_PORTFOLIO_IDS,
        MetaLabeledSignalSchema,
        MultiTenantStateStoreSchema,
        ProgressiveExposureConfig,
        RocketPolicyConfig,
        STYLE_LENS_ORDER,
        StyleLensId,
        TickerAuditRecordSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
    )
    from storage import (  # type: ignore[no-redef]
        DEFAULT_ADMIN_PORTFOLIO_ID,
        DEFAULT_ADMIN_USER_ID,
        JsonPortfolioStateRepository,
        MarketDataRepository,
        ParquetMarketDataRepository,
        PortfolioStateRepository,
        StatelessGCSStateReader,
        save_screening_audit_csv,
    )
    from api_exporter import (  # type: ignore[no-redef]
        PRIMARY_SIRIX_USER_ID,
        SirixCloudExporter,
        load_user_guardrails,
    )
    from market_time import resolve_scheduled_eod_date, resolve_t0_date  # type: ignore[no-redef]


ROCKET_V3_PARAMS_VERSION: str = "rocket_v3"
ROCKET_V3_SATELLITE_WEIGHT: float = 0.15
ROCKET_V3_INITIAL_EQUITY: float = 15_000.0
UNIFIED_SLEEVE_WEIGHTS: Dict[str, float] = {
    "balanced": 0.45,
    "trend_rider": 0.40,
    "rocket": 0.15,
    "sniper": 0.0,
}
STAGING_UNIFIED_30_35_35_WEIGHTS: Dict[str, float] = {
    "balanced": 0.30,
    "trend_rider": 0.35,
    "rocket": 0.35,
    "sniper": 0.0,
}
ROCKET_V3_NASDAQ_100_UNIVERSE: Tuple[str, ...] = (
    "AAPL", "MSFT", "NVDA", "AVGO", "AMZN", "META", "TSLA", "GOOGL", "GOOG", "COST",
    "NFLX", "AMD", "PLTR", "APP", "LIN", "TMUS", "CSCO", "ISRG", "PEP", "INTU",
    "QCOM", "TXN", "AMGN", "AMAT", "BKNG", "ADBE", "MU", "LRCX", "KLAC", "PANW",
    "CRWD", "SNPS", "CDNS", "MELI", "ADP", "GILD", "VRTX", "REGN", "MRVL", "FTNT",
    "ASML", "INTC", "CMCSA", "SBUX", "MDLZ", "HON", "ADI", "PYPL", "ABNB", "CEG",
    "CTAS", "ORLY", "MAR", "CSX", "NXPI", "WDAY", "PCAR", "ROP", "MNST", "AEP",
    "PAYX", "CPRT", "FAST", "ROST", "KDP", "DDOG", "ZS", "TEAM", "TTD", "MDB",
    "DASH", "COIN", "ARM", "SMCI", "MSTR", "AXON", "FANG", "BKR", "EXC", "XEL",
    "EA", "TTWO", "CSGP", "CTSH", "IDXX", "DXCM", "GEHC", "BIIB", "ON", "MPWR",
    "MCHP", "CDW", "FSLR", "ENPH", "ODFL", "LULU", "CHTR", "KHC", "AZN", "PDD",
    "GFS", "ALNY", "RKLB", "HOOD", "SOFI",
)


# =============================================================================
# 1. STRUCTURED LOGGING CONFIGURATION & CUSTOM PIPELINE EXCEPTIONS
# =============================================================================


class SettlementDataDelayError(RuntimeError):
    """
    Raised when upstream T_0 settlement coverage remains below the mandatory
    98.0% completeness threshold after exhausting all automated backoff retries
    (`FAILED_DATA_DELAY`).
    """


def configure_logging(
    level: str = "INFO",
    explicit_secrets: Optional[List[str]] = None,
) -> logging.Logger:
    """
    Configures clean timestamped UTC stdout logging with Step D.3 SecretRedactingFilter
    attached to scrub Alpaca keys/secrets, Telegram tokens, Bearer JWTs, and DB URIs.
    """
    numeric_level = getattr(logging, level.strip().upper(), logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    formatter.converter = time.gmtime

    redacting_filter = SecretRedactingFilter(explicit_secrets=explicit_secrets)
    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    for existing_filter in list(root_logger.filters):
        if isinstance(existing_filter, SecretRedactingFilter):
            root_logger.removeFilter(existing_filter)
    root_logger.addFilter(redacting_filter)

    if not root_logger.handlers:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(redacting_filter)
        root_logger.addHandler(stream_handler)
    else:
        for handler in root_logger.handlers:
            handler.setFormatter(formatter)
            for existing_filter in list(handler.filters):
                if isinstance(existing_filter, SecretRedactingFilter):
                    handler.removeFilter(existing_filter)
            handler.addFilter(redacting_filter)

    return logging.getLogger("SwingQuantEngine.Orchestrator")


# =============================================================================
# 2. NYSE MARKET CALENDAR GATE & ATOMIC PERSISTENCE UTILITIES
# =============================================================================


def _compute_easter_sunday(year: int) -> date:
    """Computes Gregorian Easter Sunday for deterministic Good Friday calculation."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed_nyse_holiday(dt: date) -> date:
    """Shifts Saturday holidays to Friday and Sunday holidays to Monday per NYSE rules."""
    if dt.weekday() == 5:
        return dt - timedelta(days=1)
    if dt.weekday() == 6:
        return dt + timedelta(days=1)
    return dt


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Returns the n-th occurrence (1-indexed) of `weekday` (0=Mon..6=Sun) in (year, month)."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Returns the last occurrence of `weekday` (0=Mon..6=Sun) in (year, month)."""
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def get_nyse_holidays_for_year(year: int) -> Set[date]:
    """
    Deterministic NYSE full-day holiday calendar for a given calendar year:
    New Year's Day (incl. Dec 31 observance if Jan 1 of year+1 is Saturday),
    MLK Jr. Day, Presidents' Day, Good Friday, Memorial Day, Juneteenth (>= 2022),
    Independence Day, Labor Day, Thanksgiving Day, Christmas Day.
    """
    holidays: Set[date] = set()

    holidays.add(_observed_nyse_holiday(date(year, 1, 1)))
    next_new_year_observed = _observed_nyse_holiday(date(year + 1, 1, 1))
    if next_new_year_observed.year == year:
        holidays.add(next_new_year_observed)

    if year >= 1998:
        holidays.add(_nth_weekday_of_month(year, 1, 0, 3))  # MLK Jr. Day
    holidays.add(_nth_weekday_of_month(year, 2, 0, 3))  # Presidents' Day
    holidays.add(_compute_easter_sunday(year) - timedelta(days=2))  # Good Friday
    holidays.add(_last_weekday_of_month(year, 5, 0))  # Memorial Day
    if year >= 2022:
        holidays.add(_observed_nyse_holiday(date(year, 6, 19)))  # Juneteenth
    holidays.add(_observed_nyse_holiday(date(year, 7, 4)))  # Independence Day
    holidays.add(_nth_weekday_of_month(year, 9, 0, 1))  # Labor Day
    holidays.add(_nth_weekday_of_month(year, 11, 3, 4))  # Thanksgiving
    holidays.add(_observed_nyse_holiday(date(year, 12, 25)))  # Christmas Day

    return holidays


def is_nyse_trading_day(check_date: date) -> Tuple[bool, str]:
    """
    Evaluates whether `check_date` is an open NYSE regular trading session.
    Prefers `exchange_calendars` / `pandas_market_calendars` if installed,
    seamlessly falling back to deterministic built-in NYSE rules.
    """
    if check_date.weekday() >= 5:
        return False, "WEEKEND"

    try:
        import exchange_calendars as xcals  # type: ignore[import-not-found]

        xnys = xcals.get_calendar("XNYS")
        is_session = bool(xnys.is_session(pd.Timestamp(check_date)))
        return is_session, ("TRADING_DAY" if is_session else "NYSE_HOLIDAY")
    except Exception as exc:
        logging.getLogger("SwingQuantEngine.Orchestrator").debug(
            f"exchange_calendars unavailable, trying next calendar backend: {exc}"
        )

    try:
        import pandas_market_calendars as mcal  # type: ignore[import-not-found]

        nyse = mcal.get_calendar("NYSE")
        schedule = nyse.schedule(start_date=check_date, end_date=check_date)
        is_session = not schedule.empty
        return is_session, ("TRADING_DAY" if is_session else "NYSE_HOLIDAY")
    except Exception as exc:
        logging.getLogger("SwingQuantEngine.Orchestrator").warning(
            f"Official NYSE calendar packages (exchange_calendars/pandas_market_calendars) unavailable; "
            f"using built-in deterministic NYSE holiday rules: {exc}"
        )

    holidays = get_nyse_holidays_for_year(check_date.year)
    if check_date in holidays:
        return False, "NYSE_HOLIDAY"
    return True, "TRADING_DAY"


def check_nyse_gate_status(
    target_date: Optional[date] = None,
    force_run: Optional[bool] = None,
) -> Tuple[bool, date, str]:
    """
    Evaluates the current US Eastern (`America/New_York`) date against the NYSE
    calendar and `FORCE_RUN` / `--force-run` override policy.
    """
    eval_date = resolve_t0_date(target_date)

    env_force = os.getenv("FORCE_RUN", "false").strip().lower() == "true"
    effective_force = env_force if force_run is None else bool(force_run)

    market_open, calendar_reason = is_nyse_trading_day(eval_date)
    is_trading_day = market_open or effective_force
    status_note = (
        "FORCE_RUN_OVERRIDE"
        if (not market_open and effective_force)
        else calendar_reason
    )
    return is_trading_day, eval_date, status_note


def evaluate_market_calendar_gate(
    target_date: Optional[date] = None,
    force_run: Optional[bool] = None,
) -> int:
    """
    Stage 2 NYSE Market Calendar Gate (`--check-market-calendar`):
    - Evaluates current date in `America/New_York` timezone (or `target_date` override).
    - Checks `FORCE_RUN` env var / `--force-run` (`true` overrides closed status).
    - Writes `is_trading_day=true|false` to `$GITHUB_OUTPUT` when set.
    - Logs `SKIPPED_MARKET_CLOSED` and exits `0` immediately when market is closed.
    """
    logger = logging.getLogger("SwingQuantEngine.Orchestrator")
    is_trading_day, eval_date, status_note = check_nyse_gate_status(
        target_date=target_date,
        force_run=force_run,
    )

    github_output_path = os.getenv("GITHUB_OUTPUT", "").strip()
    if github_output_path:
        output_file = Path(github_output_path)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        with output_file.open("a", encoding="utf-8") as fh:
            fh.write(f"is_trading_day={'true' if is_trading_day else 'false'}\n")
            fh.write(f"nyse_eval_date={eval_date.isoformat()}\n")

    if is_trading_day:
        logger.info(
            f"[Stage 2: PREFLIGHT_VERIFICATION] NYSE Market Calendar Gate PASSED "
            f"(ny_date={eval_date.isoformat()}, status={status_note}, is_trading_day=true)."
        )
    else:
        logger.info(
            f"[Stage 2: PREFLIGHT_VERIFICATION] SKIPPED_MARKET_CLOSED "
            f"(ny_date={eval_date.isoformat()}, reason={status_note}, is_trading_day=false)."
        )

    return 0


HEARTBEAT_RUN_TYPE_EOD = "EOD"
HEARTBEAT_RUN_TYPE_BASELINE_RESET = "BASELINE_RESET"


def is_eod_already_processed(
    eval_date: date,
    heartbeat_paths: Optional[List[Path]] = None,
) -> bool:
    """
    EOD Business-Date Idempotency Guard (Duplicate-Posting protection).

    Returns True only when the persisted heartbeat proves a REAL EOD run already
    settled `eval_date` (`last_trading_date_processed == eval_date`, `eod_status == HEALTHY`,
    and `run_type != BASELINE_RESET`). Legacy heartbeats without `run_type` are treated as
    EOD runs when they carry funnel metrics (`evaluated_count > 0`). Unreadable or missing
    heartbeats fail OPEN (never block a legitimate run).
    """
    candidates = heartbeat_paths or [
        Path("data/state/eod_heartbeat.json"),
        Path("data/eod_heartbeat.json"),
    ]
    for hb_path in candidates:
        try:
            if not hb_path.is_file():
                continue
            hb = json.loads(hb_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if str(hb.get("last_trading_date_processed", "")) != eval_date.isoformat():
            continue
        if str(hb.get("eod_status", "")).upper() != "HEALTHY":
            continue
        run_type = str(hb.get("run_type", "")).upper()
        if run_type == HEARTBEAT_RUN_TYPE_BASELINE_RESET:
            continue
        if run_type == HEARTBEAT_RUN_TYPE_EOD or int(hb.get("evaluated_count", 0) or 0) > 0:
            return True
    return False


def atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> None:
    """
    Atomically persists a JSON object using NamedTemporaryFile + fsync + os.replace
    so downstream consumers (Cloud Run GUI / Git sync) never observe partial writes.
    """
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
                logging.getLogger("SwingQuantEngine.Orchestrator").debug(
                    f"Temporary JSON cleanup skipped for {tmp_path}: {cleanup_err}"
                )


def dispatch_cli_failure_alert(
    settings: SystemSettings,
    run_url: Optional[str] = None,
    failed_stage: Optional[str] = None,
    as_of_date: Optional[date] = None,
) -> int:
    """
    Sends high-priority `CRITICAL EOD PIPELINE FAILURE` HTML alert via TelegramNotifier
    when invoked by the GitHub Actions `if: failure()` workflow step.
    """
    logger = logging.getLogger("SwingQuantEngine.Orchestrator")
    notifier = TelegramNotifier(settings=settings)
    now_utc = datetime.now(timezone.utc)
    eval_date = resolve_t0_date(as_of_date, reference_dt=now_utc)
    stage_label = (
        failed_stage
        or os.getenv("FAILED_STAGE", "").strip()
        or "GitHub Actions EOD Pipeline"
    )
    resolved_url = (run_url or os.getenv("GITHUB_RUN_URL", "")).strip()

    url_line = (
        f'<b>Workflow Run:</b> <a href="{html.escape(resolved_url, quote=True)}">'
        f"{html.escape(resolved_url)}</a>\n"
        if resolved_url
        else ""
    )
    alert_html = (
        f"🚨 <b>CRITICAL EOD PIPELINE FAILURE</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"<b>UTC Timestamp:</b> <code>{now_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}</code>\n"
        f"<b>Trading Date:</b> <code>{eval_date.isoformat()}</code>\n"
        f"<b>Failed Stage:</b> <code>{html.escape(stage_label)}</code>\n"
        f"{url_line}"
        f"<i>Zero-Override Protection: Prior day portfolio state was preserved untouched.</i>"
    )

    if not notifier.is_configured:
        logger.warning(
            "Telegram credentials not configured; logged CRITICAL EOD PIPELINE FAILURE locally."
        )
        return 0

    chat_id = _extract_secret_str(getattr(settings, "telegram_chat_id", None))
    sent = notifier._send_html_payload(chat_id=chat_id, text=alert_html)
    if sent:
        logger.info("Dispatched CRITICAL EOD PIPELINE FAILURE alert to Telegram.")
    else:
        logger.error("Failed to dispatch CRITICAL EOD PIPELINE FAILURE alert to Telegram.")
    return 0


def _extract_secret_str(value: Any) -> str:
    """Safely unwraps either a Pydantic SecretStr or plain str into a stripped string."""
    if value is None:
        return ""
    if hasattr(value, "get_secret_value"):
        return str(value.get_secret_value()).strip()
    return str(value).strip()


# =============================================================================
# 3. AUTONOMOUS HEADLESS QUANT PIPELINE ORCHESTRATOR
# =============================================================================


class QuantPipelineOrchestrator:
    """
    Autonomous Headless Daily Execution Worker enforcing the 6-stage Step D.2
    state machine, Global Shared Compute / Isolated Tenant Reconciliation
    architecture, and the < 15-minute (900s) execution SLA.
    """

    SLA_MAX_SECONDS = 900.0
    MIN_T0_COVERAGE_RATIO = 0.98

    def __init__(
        self,
        settings: Optional[SystemSettings] = None,
        provider: Optional[MarketDataProvider] = None,
        market_repo: Optional[MarketDataRepository] = None,
        state_repo: Optional[PortfolioStateRepository] = None,
        notifier: Optional[TelegramNotifier] = None,
        data_provider: Optional[CompositeMarketDataProvider] = None,
    ) -> None:
        self.settings: SystemSettings = settings or get_settings()
        self.logger = logging.getLogger("SwingQuantEngine.Orchestrator")

        self.data_provider: CompositeMarketDataProvider = (
            data_provider
            or build_composite_market_data_provider(settings=self.settings)
        )
        self.provider: MarketDataProvider = provider or AlpacaCompositeMarketDataAdapter(
            settings=self.settings,
            composite_provider=self.data_provider,
        )
        self.market_repo: MarketDataRepository = market_repo or ParquetMarketDataRepository(
            settings=self.settings
        )
        self.state_repo: PortfolioStateRepository = state_repo or JsonPortfolioStateRepository(
            settings=self.settings
        )
        self.notifier: TelegramNotifier = notifier or TelegramDispatchService(
            settings=self.settings
        )

        self.ingestion_pipeline = DataIngestionPipeline(
            provider=self.provider,
            repository=self.market_repo,
            settings=self.settings,
        )
        self.sliding_window_orchestrator = SmartSlidingWindowOrchestrator(
            provider=self.data_provider,
            cache_path=self.settings.base_dir / "data" / "cache" / "market_data_window.parquet",
            universe_path=self.settings.base_dir / "data" / "cache" / "active_universe.json",
            max_window_bars=self.settings.effective_parquet_max_bars,
            min_required_bars=self.settings.screening_lookback_days,
            excluded_tickers_path=self.settings.base_dir / "config" / "excluded_tickers.txt",
            whitelisted_symbols=self.settings.active_asset_class_whitelist,
        )
        self.screening_engine = PrimaryScreeningEngine(settings=self.settings)
        self.backtest_engine = MetaLabelingBacktestEngine(settings=self.settings)
        self.reconciler = TenantPortfolioReconciler(settings=self.settings)
        from src.earnings_calendar import EarningsCalendarService

        self.earnings_calendar = EarningsCalendarService(
            cache_path=self.settings.earnings_calendar_cache_path,
        )
        self.cloud_exporter = SirixCloudExporter(market_repo=self.market_repo)
        self._replay_precomputed_indicators: Dict[Tuple[str, str], Optional[Dict[str, Any]]] = {}
        self._replay_full_bench_cache: Dict[str, pd.DataFrame] = {}

    @property
    def active_universe_cache_path(self) -> Path:
        return self.settings.base_dir / "data" / "cache" / "active_universe.json"

    @property
    def market_window_parquet_path(self) -> Path:
        return self.settings.base_dir / "data" / "cache" / "market_data_window.parquet"

    def _hydrate_market_repo_from_parquet_window(self) -> int:
        """
        Loads `data/cache/market_data_window.parquet` (MultiIndex `(date, ticker)`) into
        `self.market_repo` when running `--stage evaluate` standalone if per-ticker
        Parquet caches are not already populated.
        """
        parquet_path = self.market_window_parquet_path
        if not parquet_path.is_file():
            fallback_path = Path("data/cache/market_data_window.parquet")
            if fallback_path.is_file():
                parquet_path = fallback_path
            else:
                return 0

        try:
            multi_df = pd.read_parquet(parquet_path)
        except Exception as exc:
            self.logger.warning(f"Unable to read Parquet sliding window '{parquet_path}': {exc}")
            return 0

        if multi_df is None or multi_df.empty or not isinstance(multi_df.index, pd.MultiIndex):
            return 0

        rename_map = {
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }
        hydrated = 0
        for ticker, group in multi_df.groupby(level="ticker"):
            ticker_str = str(ticker).strip().upper()
            if self.market_repo.get_latest_cached_date(ticker_str) is not None:
                continue
            sub = group.droplevel("ticker").rename(columns=rename_map).copy()
            cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in sub.columns]
            if len(cols) != 5:
                continue
            sub = sub.loc[:, cols].copy()
            dt_idx = pd.to_datetime(sub.index)
            if dt_idx.tz is not None:
                dt_idx = dt_idx.tz_convert("UTC").tz_localize(None)
            sub.index = dt_idx.normalize()
            sub.index.name = "Date"
            sub = sub[~sub.index.duplicated(keep="last")].sort_index()
            try:
                self.market_repo.save_ohlcv(ticker_str, sub)
                hydrated += 1
            except Exception as exc:
                self.logger.debug(f"Skipped hydrating '{ticker_str}' from window parquet: {exc}")
        return hydrated

    def _export_market_repo_to_parquet_window(
        self,
        tickers: Set[str],
        as_of_date: date,
    ) -> None:
        """
        Persists a consolidated `(date, ticker)` MultiIndex Parquet window to
        `data/cache/market_data_window.parquet` so standalone `--stage evaluate` can
        hydrate directly from `data/cache/market_data_window.parquet`.
        """
        frames: List[pd.DataFrame] = []
        for ticker in sorted(tickers):
            df = self.market_repo.load_ohlcv(
                ticker,
                lookback_days=self.settings.backtest_lookback_days,
            )
            if df is None or df.empty:
                continue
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
            frames.append(
                sub.loc[
                    :,
                    ["date", "ticker", "open", "high", "low", "close", "volume", "dividends", "splits"],
                ]
            )

        if not frames:
            return

        combined = pd.concat(frames, axis=0)
        combined["date"] = pd.to_datetime(combined["date"]).dt.tz_localize(None).dt.normalize()
        combined = combined.loc[combined["date"] <= pd.Timestamp(as_of_date)]
        combined = (
            combined.drop_duplicates(subset=["date", "ticker"], keep="last")
            .set_index(["date", "ticker"])
            .sort_index()
        )
        target_path = self.market_window_parquet_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            combined.to_parquet(target_path, engine="pyarrow", compression="snappy")
        except Exception as exc:
            self.logger.warning(f"Failed writing consolidated market_data_window.parquet: {exc}")

    def _resolve_active_data_provider_name(self) -> str:
        """
        Resolves the live active market data provider identifier (`alpaca` vs `yfinance`)
        after ingestion so failover events are accurately reflected in Telegram telemetry.
        """
        if hasattr(self.provider, "active_provider_name"):
            name = str(getattr(self.provider, "active_provider_name") or "").strip()
            if name:
                return name
        if hasattr(self.provider, "provider_name"):
            name = str(getattr(self.provider, "provider_name") or "").strip()
            if name:
                return name
        return str(self.data_provider.active_provider_name or "yfinance").strip()

    def _is_effective_dry_run(self) -> bool:
        env_dry_run = os.getenv("DRY_RUN", "").strip().lower() == "true"
        return bool(self.settings.dry_run) or env_dry_run

    def _acquire_pipeline_lock(self) -> Optional[IO[str]]:
        """
        Stage 1 (LOCK_ACQUISITION):
        Acquires an exclusive non-blocking POSIX lock adjacent to the portfolio state
        file so overlapping local/cron triggers cannot interleave mutations.
        """
        lock_path = self.settings.virtual_portfolio_path.parent / ".eod_pipeline.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = lock_path.open("a+", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                lock_fh.close()
                raise RuntimeError(
                    f"LOCK_ACQUISITION_CONFLICT: Another EOD pipeline instance holds '{lock_path}'."
                ) from exc
        lock_fh.seek(0)
        lock_fh.truncate()
        lock_fh.write(f"pid={os.getpid()} utc={datetime.now(timezone.utc).isoformat()}\n")
        lock_fh.flush()
        self.logger.info(f"[Stage 1: LOCK_ACQUISITION] Acquired single-instance lock ({lock_path.name}).")
        return lock_fh

    @staticmethod
    def _release_pipeline_lock(lock_fh: Optional[IO[str]]) -> None:
        if lock_fh is None:
            return
        with suppress(OSError):
            if fcntl is not None:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        with suppress(OSError):
            lock_fh.close()

    def _validate_preflight_secrets(self, effective_dry_run: bool) -> None:
        """
        Stage 2 (PREFLIGHT_VERIFICATION):
        Ensures required runtime credentials are provisioned before live production execution.
        """
        if self.settings.environment == "production" and not effective_dry_run:
            missing_secrets: List[str] = []
            if not _extract_secret_str(getattr(self.settings, "telegram_bot_token", None)):
                missing_secrets.append("TELEGRAM_BOT_TOKEN")
            if not _extract_secret_str(getattr(self.settings, "telegram_chat_id", None)):
                missing_secrets.append("TELEGRAM_CHAT_ID")
            if missing_secrets:
                raise RuntimeError(
                    f"PREFLIGHT_VERIFICATION_FAILED: Missing required production secrets: {missing_secrets}."
                )
        self.logger.info(
            f"[Stage 2: PREFLIGHT_VERIFICATION] Environment and security invariants verified "
            f"(env={self.settings.environment}, dry_run={effective_dry_run})."
        )

    def ensure_default_tenant_initialized(
        self,
        state: MultiTenantStateStoreSchema,
        as_of_date: date,
    ) -> MultiTenantStateStoreSchema:
        """
        If `state.tenant_portfolios` is empty on first cold-start boot, automatically
        initializes the 3 Style Parliament virtual portfolios (`sniper`, `balanced`, `trend_rider`)
        at $100,000.00 cash & total equity (with `balanced` mapped to `DEFAULT_ADMIN_PORTFOLIO_ID`)
        and persists state via `state_repo.save_state`.
        """
        if state.tenant_portfolios:
            return state

        active_index_ids = [
            idx_id for idx_id, cfg in state.index_registry.items() if cfg.is_active
        ]
        if not active_index_ids:
            active_index_ids = list(state.index_registry.keys())

        parliament_map = TenantPortfolioReconciler.build_style_parliament_portfolios(
            user_id=DEFAULT_ADMIN_USER_ID,
            as_of_date=as_of_date,
            initial_equity=100_000.0,
            subscribed_indices=active_index_ids,
        )
        updated_portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}
        for lid, ledger in parliament_map.items():
            sleeve_equity = round(100_000.0 * UNIFIED_SLEEVE_WEIGHTS.get(lid, 0.0), 2)
            updated_portfolios[ledger.portfolio_id] = ledger.model_copy(
                update={
                    "cash_balance": sleeve_equity,
                    "total_equity": sleeve_equity,
                }
            )

        initialized_state = MultiTenantStateStoreSchema(
            schema_version=state.schema_version,
            epoch_id=state.epoch_id,
            state_revision_id=state.state_revision_id,
            last_updated_utc=datetime.now(timezone.utc),
            index_registry=state.index_registry,
            tenant_portfolios=updated_portfolios,
        )

        if not self._is_effective_dry_run():
            self.state_repo.save_state(initialized_state)

        self.logger.info(
            f"Initialized Style Parliament portfolios ({list(STYLE_LENS_ORDER)}) "
            f"subscribed to indices: {active_index_ids}."
        )
        return initialized_state

    def _audit_t0_settlement_coverage(
        self,
        tickers: Set[str],
        target_date: date,
    ) -> Tuple[float, int, int]:
        """
        Audits cached Parquet bars across `tickers` to determine what fraction contains
        valid settlement bars for `target_date` ($T_0$).
        """
        total_count = len(tickers)
        if total_count == 0:
            return 0.0, 0, 0

        valid_t0_count = 0
        for ticker in sorted(tickers):
            latest_dt = self.market_repo.get_latest_cached_date(ticker)
            if latest_dt is not None and latest_dt >= target_date:
                valid_t0_count += 1

        coverage_ratio = valid_t0_count / float(total_count)
        return coverage_ratio, valid_t0_count, total_count

    def _ingest_with_settlement_retry(
        self,
        active_indices: Dict[str, IndexConfigSchema],
        global_excluded_tickers: Set[str],
        all_open_position_tickers: Set[str],
        target_date: date,
        retry_attempts: int,
        retry_backoff_sec: int,
        precomputed_universe: Optional[Dict[str, List[str]]] = None,
        min_settlement_coverage: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        """
        Stage 3 (DATA_INGESTION_AND_AUDIT):
        Syncs universe OHLCV data and audits >= 98% $T_0$ bar completeness (or custom
        `min_settlement_coverage` for historical past-year replays where newer IPOs did not exist).
        If coverage is below threshold, sleeps `retry_backoff_sec` and retries up to
        `retry_attempts` times before raising `SettlementDataDelayError` (`FAILED_DATA_DELAY`).
        """
        max_attempts = max(1, int(retry_attempts))
        backoff_sec = max(0, int(retry_backoff_sec))
        effective_min_coverage = (
            float(min_settlement_coverage)
            if min_settlement_coverage is not None
            else self.MIN_T0_COVERAGE_RATIO
        )

        if not active_indices and not all_open_position_tickers:
            self.logger.info(
                "[Stage 3: DATA_INGESTION_AND_AUDIT] All indices inactive (kill-switch freeze) "
                "and zero open positions held; skipping upstream fetch."
            )
            return {}

        for attempt in range(1, max_attempts + 1):
            synced_constituents_map = (
                self.ingestion_pipeline.sync_universe_ohlcv(
                    active_indices=active_indices,
                    excluded_tickers=global_excluded_tickers,
                    as_of_date=target_date,
                    precomputed_universe=precomputed_universe,
                )
                if active_indices
                else {}
            )

            all_synced_symbols: Set[str] = set()
            for tickers_list in synced_constituents_map.values():
                all_synced_symbols.update(tickers_list)

            unsynced_held_tickers = sorted(all_open_position_tickers - all_synced_symbols)
            if unsynced_held_tickers:
                for ticker in unsynced_held_tickers:
                    cached_df = self.market_repo.load_ohlcv(
                        ticker,
                        lookback_days=self.settings.backtest_lookback_days,
                    )
                    if cached_df is None or cached_df.empty or cached_df.index[-1].date() < target_date:
                        fetched_map = self.provider.fetch_daily_ohlcv_batch(
                            tickers=[ticker],
                            start_date=date.fromordinal(target_date.toordinal() - 35),
                            end_date=target_date,
                        )
                        if ticker in fetched_map:
                            self.ingestion_pipeline._upsert_to_repository(ticker, fetched_map[ticker])
                            all_synced_symbols.add(ticker)

            audit_universe = all_synced_symbols | all_open_position_tickers
            coverage_ratio, valid_t0_count, total_count = self._audit_t0_settlement_coverage(
                tickers=audit_universe,
                target_date=target_date,
            )

            self.logger.info(
                f"[Stage 3: DATA_INGESTION_AND_AUDIT] T_0 Settlement Audit (Attempt {attempt}/{max_attempts}): "
                f"{valid_t0_count}/{total_count} tickers settled for {target_date} ({coverage_ratio:.2%})."
            )

            if coverage_ratio >= effective_min_coverage:
                benchmark_symbols = {
                    cfg.benchmark_ticker.strip().upper()
                    for cfg in active_indices.values()
                    if cfg.is_active
                }
                self._export_market_repo_to_parquet_window(
                    tickers=audit_universe | benchmark_symbols,
                    as_of_date=target_date,
                )
                return synced_constituents_map

            if attempt < max_attempts:
                self.logger.warning(
                    f"[Stage 3: DATA_INGESTION_AND_AUDIT] T_0 coverage {coverage_ratio:.2%} < "
                    f"{effective_min_coverage:.0%}. Sleeping {backoff_sec}s before retry."
                )
                if backoff_sec > 0:
                    time.sleep(backoff_sec)
            else:
                raise SettlementDataDelayError(
                    f"FAILED_DATA_DELAY: T_0 settlement coverage for {target_date} remained at "
                    f"{coverage_ratio:.2%} ({valid_t0_count}/{total_count}) after {max_attempts} attempts "
                    f"(required >= {effective_min_coverage:.0%})."
                )

        raise SettlementDataDelayError("FAILED_DATA_DELAY: Exhausted settlement retry loop.")

    def _sync_canonical_state_to_gcs(
        self,
        virtual_portfolio_payload: Dict[str, Any],
        equity_curve_payload: List[Dict[str, Any]],
        telemetry_payload: Dict[str, Any],
        strict_gcs: bool = False,
    ) -> str:
        """
        Atomically writes and synchronizes the 4 canonical F01 state files:
        - `state/virtual_portfolio.json`
        - `state/equity_curve.json`
        - `state/eod_telemetry.json`
        - `state/eod_heartbeat.json`
        to both local `data/` + `data/state/` and `gs://$GCS_BUCKET_NAME/state/`.
        """
        data_dir = self.settings.virtual_portfolio_path.parent
        state_dir = data_dir / "state"
        state_dir.mkdir(parents=True, exist_ok=True)

        atomic_write_json(data_dir / "equity_curve.json", {"points": equity_curve_payload})
        atomic_write_json(state_dir / "equity_curve.json", {"points": equity_curve_payload})
        atomic_write_json(state_dir / "equity_history.json", {"points": equity_curve_payload})
        atomic_write_json(data_dir / "eod_telemetry.json", telemetry_payload)
        atomic_write_json(state_dir / "eod_telemetry.json", telemetry_payload)
        atomic_write_json(data_dir / "eod_heartbeat.json", telemetry_payload)
        atomic_write_json(state_dir / "eod_heartbeat.json", telemetry_payload)

        bucket_name = (
            os.environ.get("GCS_BUCKET_NAME", "").strip()
            or os.environ.get("SIRIX_GCS_BUCKET", "").strip()
        )
        reader = StatelessGCSStateReader(
            settings=self.settings,
            bucket_name=bucket_name if bucket_name else None,
        )

        backend_used = "LOCAL_FALLBACK"
        try:
            b1 = reader.write_json_atomically(
                "state/virtual_portfolio.json",
                virtual_portfolio_payload,
                local_path=state_dir / "virtual_portfolio.json",
            )
            b2 = reader.write_json_atomically(
                "state/equity_curve.json",
                {"points": equity_curve_payload},
                local_path=state_dir / "equity_curve.json",
            )
            reader.write_json_atomically(
                "state/equity_history.json",
                {"points": equity_curve_payload},
                local_path=state_dir / "equity_history.json",
            )
            b3 = reader.write_json_atomically(
                "state/eod_telemetry.json",
                telemetry_payload,
                local_path=state_dir / "eod_telemetry.json",
            )
            b4 = reader.write_json_atomically(
                "state/eod_heartbeat.json",
                telemetry_payload,
                local_path=state_dir / "eod_heartbeat.json",
            )
            if "GCS" in (b1, b2, b3, b4):
                backend_used = "GCS"
                self.logger.info(
                    f"Atomically synchronized state/virtual_portfolio.json, state/equity_curve.json, "
                    f"state/eod_telemetry.json, and state/eod_heartbeat.json to gs://{reader.bucket_name}/state/."
                )
        except Exception as exc:
            if strict_gcs and bucket_name:
                raise RuntimeError(
                    f"GCS_SYNC_FAILED: Failed to upload canonical state files to gs://{bucket_name}/state/: {exc}"
                ) from exc
            self.logger.warning(
                f"GCS state synchronization warning (local state artifacts saved to {state_dir}): {exc}"
            )

        return backend_used

    def trigger_cloud_run_cache_invalidation(
        self,
        cloud_run_url: Optional[str] = None,
        scheduler_token: Optional[str] = None,
        strict: bool = False,
    ) -> bool:
        """
        Triggers an authenticated HTTP POST request to `<cloud_run_url>/api/internal/trigger-eod`
        with header `X-Sirix-Scheduler-Token` to immediately flush the 60-second in-memory
        GCS TTL cache on the live Cloud Run container.
        """
        resolved_url = (
            cloud_run_url
            or os.environ.get("SIRIX_CLOUD_RUN_URL", "")
            or os.environ.get("CLOUD_RUN_URL", "")
        ).strip().rstrip("/")
        resolved_token = (
            scheduler_token
            or os.environ.get("INTERNAL_SCHEDULER_TOKEN", "")
        ).strip()

        if not resolved_url or not resolved_token:
            self.logger.info(
                "Cloud Run cache invalidation webhook skipped (SIRIX_CLOUD_RUN_URL or INTERNAL_SCHEDULER_TOKEN not set)."
            )
            return False

        endpoint = f"{resolved_url}/api/internal/trigger-eod"
        req = urllib.request.Request(
            endpoint,
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Sirix-Scheduler-Token": resolved_token,
                "User-Agent": "SIRIX-QuantEngine-CI/2.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                status_code = resp.getcode()
                body_text = resp.read().decode("utf-8", errors="replace")
                if status_code in (200, 202):
                    self.logger.info(
                        f"Cloud Run TTL cache invalidated via {endpoint} (HTTP {status_code}): {body_text}"
                    )
                    return True
                msg = f"Unexpected HTTP {status_code} from {endpoint}: {body_text}"
                if strict:
                    raise RuntimeError(msg)
                self.logger.warning(msg)
                return False
        except urllib.error.HTTPError as http_err:
            err_body = http_err.read().decode("utf-8", errors="replace")
            msg = f"Cloud Run cache invalidation failed ({endpoint} returned HTTP {http_err.code}): {err_body}"
            if strict:
                raise RuntimeError(msg) from http_err
            self.logger.warning(msg)
            return False
        except Exception as exc:
            msg = f"Cloud Run cache invalidation request to {endpoint} failed: {exc}"
            if strict:
                raise RuntimeError(msg) from exc
            self.logger.warning(msg)
            return False

    def _persist_production_state_and_heartbeat(
        self,
        state: MultiTenantStateStoreSchema,
        target_date: date,
        active_data_provider: Optional[str] = None,
        alpaca_data_feed: Optional[str] = None,
        funnel_metrics: Optional[Dict[str, int]] = None,
    ) -> None:
        """
        Stage 5 (ATOMIC_STATE_PERSISTENCE):
        Delegates atomic write of `virtual_portfolio.json` and `eod_heartbeat.json`
        to `JsonPortfolioStateRepository` (preserving fallback for custom repository mocks).
        """
        self.state_repo.save_state(state)

        resolved_provider = (
            active_data_provider.strip().lower()
            if isinstance(active_data_provider, str) and active_data_provider.strip()
            else self._resolve_active_data_provider_name()
        )
        resolved_feed = (
            alpaca_data_feed.strip().lower()
            if isinstance(alpaca_data_feed, str) and alpaca_data_feed.strip()
            else str(getattr(self.settings, "alpaca_data_feed", "iex") or "iex").strip().lower()
        )

        if hasattr(self.state_repo, "save_eod_heartbeat"):
            save_hb_fn = self.state_repo.save_eod_heartbeat
            hb_kwargs: Dict[str, Any] = {
                "state": state,
                "trading_date": target_date,
                "eod_status": "HEALTHY",
            }
            try:
                sig = inspect.signature(save_hb_fn)
                if "active_data_provider" in sig.parameters:
                    hb_kwargs["active_data_provider"] = resolved_provider
                if "alpaca_data_feed" in sig.parameters:
                    hb_kwargs["alpaca_data_feed"] = resolved_feed
            except (TypeError, ValueError):
                pass
            heartbeat_payload = dict(save_hb_fn(**hb_kwargs) or {})
            heat_pct = float(heartbeat_payload.get("current_portfolio_heat_pct", 0.0))
            open_positions_count = int(heartbeat_payload.get("open_positions_count", 0))
            total_equity = float(heartbeat_payload.get("total_equity", 0.0))
        else:
            ledgers = list(state.tenant_portfolios.values())
            primary_ledger = ledgers[0] if ledgers else None
            heat_pct = (
                round(primary_ledger.current_portfolio_heat_pct * 100.0, 2)
                if primary_ledger is not None
                else 0.0
            )
            open_positions_count = (
                sum(len(ledger.open_positions) for ledger in ledgers) if ledgers else 0
            )
            total_equity = (
                round(primary_ledger.total_equity, 2) if primary_ledger is not None else 0.0
            )
            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            heartbeat_payload = {
                "last_successful_eod_timestamp": now_iso,
                "last_updated_utc": now_iso,
                "eod_status": "HEALTHY",
                "trading_date": target_date.isoformat(),
                "last_trading_date_processed": target_date.isoformat(),
                "run_type": HEARTBEAT_RUN_TYPE_EOD,
                "active_data_provider": resolved_provider,
                "alpaca_data_feed": resolved_feed,
                "current_portfolio_heat_pct": heat_pct,
                "portfolio_heat_pct": heat_pct,
                "open_positions_count": open_positions_count,
                "total_equity": total_equity,
            }

        if funnel_metrics:
            heartbeat_payload.update(funnel_metrics)

        heartbeat_payload.setdefault("active_data_provider", resolved_provider)
        heartbeat_payload.setdefault("alpaca_data_feed", resolved_feed)

        data_dir = self.settings.virtual_portfolio_path.parent
        state_dir = data_dir / "state"
        state_dir.mkdir(parents=True, exist_ok=True)

        # Phase 1 Promotion: Evaluate Rocket V3 as 4th EOD lens (isolated; never aborts Core lenses)
        rocket_eod_state = self._evaluate_rocket_eod_lens(
            target_date=target_date,
            data_dir=data_dir,
            state_dir=state_dir,
        )
        if rocket_eod_state is not None:
            heartbeat_payload["rocket"] = {
                "equity": rocket_eod_state["equity"],
                "cash": rocket_eod_state["cash"],
                "open_positions": rocket_eod_state["open_positions"],
                "open_positions_count": rocket_eod_state["open_positions_count"],
                "exposure_state": rocket_eod_state["exposure_state"],
                "satellite_weight": rocket_eod_state["satellite_weight"],
                "params_version": rocket_eod_state["params_version"],
                "as_of_date": rocket_eod_state["as_of_date"],
            }

        atomic_write_json(data_dir / "eod_heartbeat.json", heartbeat_payload)
        atomic_write_json(state_dir / "eod_heartbeat.json", heartbeat_payload)
        atomic_write_json(data_dir / "eod_telemetry.json", heartbeat_payload)
        atomic_write_json(state_dir / "eod_telemetry.json", heartbeat_payload)
        serialized_state: Dict[str, Any] = {}
        try:
            serialized_state = json.loads(state.model_dump_json())
            if rocket_eod_state is not None:
                serialized_state["rocket"] = rocket_eod_state
            atomic_write_json(state_dir / "virtual_portfolio.json", serialized_state)
        except Exception as state_copy_exc:
            self.logger.debug(f"Mirroring virtual_portfolio.json to data/state skipped: {state_copy_exc}")

        # Upsert today's multi-lens daily equity point into equity_curve.json & equity_history.json
        try:
            equity_points = self._upsert_daily_equity_curve_point(
                data_dir=data_dir,
                state_dir=state_dir,
                state=state,
                target_date=target_date,
            )
            if serialized_state:
                self._sync_canonical_state_to_gcs(
                    virtual_portfolio_payload=serialized_state,
                    equity_curve_payload=equity_points,
                    telemetry_payload=heartbeat_payload,
                    strict_gcs=False,
                )
        except Exception as curve_exc:
            self.logger.warning(
                f"[Stage 5: ATOMIC_STATE_PERSISTENCE] Daily equity_curve upsert/sync warning: {curve_exc}"
            )

        self.logger.info(
            f"[Stage 5: ATOMIC_STATE_PERSISTENCE] Persisted ledger, equity_curve.json, and eod_heartbeat.json "
            f"(trading_date={target_date.isoformat()}, epoch_id={state.epoch_id}, provider={resolved_provider}, "
            f"status=HEALTHY, equity=${total_equity:,.2f}, "
            f"heat={heat_pct:.2f}%, open_positions={open_positions_count})."
        )

    def _resolve_rocket_v3_nasdaq_tickers(self) -> List[str]:
        """
        Resolves the Nasdaq-100 / High-Liquidity Nasdaq universe for the Rocket V3 EOD lens.
        Checks `config/index_registry.json` (`NASDAQ_100` / `NDX` / `QQQ_100`) and
        `config/constituents/{NDX,NASDAQ_100}.csv`, otherwise uses `ROCKET_V3_NASDAQ_100_UNIVERSE`.
        Never falls back to `RUT_2000` or `SP_400`.
        """
        index_registry_path = Path(
            getattr(self.settings, "index_registry_path", Path("config/index_registry.json"))
        )
        config_dir = index_registry_path.parent
        if index_registry_path.is_file():
            try:
                raw_reg = json.loads(index_registry_path.read_text(encoding="utf-8"))
                if isinstance(raw_reg, dict):
                    for key in ("NASDAQ_100", "NDX", "QQQ_100"):
                        entry = raw_reg.get(key)
                        if isinstance(entry, dict) and entry.get("static_tickers"):
                            tickers = sorted(
                                {
                                    str(t).strip().upper()
                                    for t in entry["static_tickers"]
                                    if str(t).strip()
                                }
                            )
                            if tickers:
                                return tickers
            except Exception as exc:
                self.logger.warning(f"[Rocket V3] Nasdaq registry read warning: {exc}")

        for csv_name in ("NDX.csv", "NASDAQ_100.csv", "nasdaq_100.csv"):
            csv_path = config_dir / "constituents" / csv_name
            if csv_path.is_file():
                try:
                    import csv

                    found: Set[str] = set()
                    with csv_path.open("r", encoding="utf-8") as fh:
                        for row in csv.reader(fh):
                            if not row:
                                continue
                            sym = str(row[0]).strip().upper()
                            if (
                                sym
                                and sym not in ("TICKER", "SYMBOL")
                                and sym.replace(".", "").replace("-", "").isalnum()
                            ):
                                found.add(sym)
                    if found:
                        return sorted(found)
                except Exception as exc:
                    self.logger.warning(f"[Rocket V3] Nasdaq CSV read warning ({csv_path}): {exc}")

        return sorted({t.strip().upper() for t in ROCKET_V3_NASDAQ_100_UNIVERSE if t.strip()})

    def _evaluate_rocket_eod_lens(
        self,
        *,
        target_date: date,
        data_dir: Path,
        state_dir: Path,
    ) -> Optional[Dict[str, Any]]:
        """
        Evaluates Rocket V3 (`pilot=0.75x`, `full=1.75x`, `runner_sma=20`, `min_adr=3.0%`,
        `idle_cash_park_symbol=None`, Nasdaq-100 universe) as the 4th isolated EOD lens.

        Wrapped in a strict fail-safe `try/except` so any unexpected error logs cleanly
        without ever aborting `Sniper`, `Balanced`, or `TrendRider`.
        """
        try:
            rocket_cfg = RocketPolicyConfig(
                runner_trailing_sma=20,
                min_adr_pct_20d=3.0,
                idle_cash_park_symbol=None,
                progressive_exposure=ProgressiveExposureConfig(
                    pilot_risk_scalar=0.75,
                    full_risk_scalar=1.75,
                ),
            )
            engine = RocketLensEngine(config=rocket_cfg)

            # 1. Load prior Rocket state from state/virtual_portfolio.json (or genesis)
            prior: Dict[str, Any] = {}
            for candidate_path in (
                state_dir / "virtual_portfolio.json",
                data_dir / "virtual_portfolio.json",
            ):
                if candidate_path.is_file():
                    try:
                        raw_vp = json.loads(candidate_path.read_text(encoding="utf-8"))
                        if isinstance(raw_vp, dict) and isinstance(raw_vp.get("rocket"), dict):
                            prior = dict(raw_vp["rocket"])
                            break
                    except Exception:
                        continue

            if prior.get("as_of_date") == target_date.isoformat():
                prior.setdefault("satellite_weight", ROCKET_V3_SATELLITE_WEIGHT)
                prior.setdefault("params_version", ROCKET_V3_PARAMS_VERSION)
                return prior

            cash = float(prior.get("cash", ROCKET_V3_INITIAL_EQUITY))
            cum_cash_yield = float(prior.get("cumulative_cash_yield_dollars", 0.0))
            exposure_state = str(prior.get("exposure_state", "PILOT")).strip().upper() or "PILOT"
            raw_positions = prior.get("open_positions", {})
            open_positions: Dict[str, Dict[str, Any]] = (
                {str(k).upper(): dict(v) for k, v in raw_positions.items() if isinstance(v, dict)}
                if isinstance(raw_positions, dict)
                else {}
            )
            closed_trades: List[Dict[str, Any]] = (
                [dict(t) for t in prior.get("closed_trades", []) if isinstance(t, dict)]
                if isinstance(prior.get("closed_trades"), list)
                else []
            )
            pending_entries: List[Dict[str, Any]] = (
                [dict(p) for p in prior.get("pending_entries", []) if isinstance(p, dict)]
                if isinstance(prior.get("pending_entries"), list)
                else []
            )

            # 2. Accrue PIT ^IRX cash yield (net of 9 bps SGOV ER) on idle cash
            sgov_er = float(getattr(self.settings, "sgov_expense_ratio_annual", 0.0009))
            if rocket_cfg.enable_cash_yield and cash > 0.0:
                rate_provider = getattr(self, "cash_yield_rate_provider", None)
                if rate_provider is None:
                    rate_cache_path = Path(
                        getattr(
                            self.settings,
                            "cash_yield_rate_cache_path",
                            "data/reference/irx_daily.csv",
                        )
                    )
                    if rate_cache_path.is_file():
                        try:
                            rate_provider = RiskFreeRateProvider.from_csv(rate_cache_path)
                        except Exception:
                            rate_provider = None
                if rate_provider is not None:
                    pit_yield = float(rate_provider.get_point_in_time_yield(target_date))
                    interest = compute_daily_interest(cash, pit_yield, sgov_er)
                    cash += interest
                    cum_cash_yield += interest

            # 3. Load Nasdaq-100 + QQQ/SPY OHLCV from market_repo (zero fallback to RUT_2000/SP_400)
            nasdaq_tickers = self._resolve_rocket_v3_nasdaq_tickers()
            load_symbols = sorted({"QQQ", "SPY", *nasdaq_tickers, *open_positions.keys()})
            ohlcv_by_ticker: Dict[str, pd.DataFrame] = {}
            for sym in load_symbols:
                try:
                    df = self.market_repo.load_ohlcv(
                        sym,
                        lookback_days=300,
                        as_of_date=target_date,
                    )
                    if df is not None and not df.empty:
                        ohlcv_by_ticker[sym] = df
                except Exception:
                    continue

            def _bar_on_target(df: Optional[pd.DataFrame]) -> Optional[Dict[str, float]]:
                if df is None or df.empty:
                    return None
                if isinstance(df.index, pd.DatetimeIndex):
                    cutoff = pd.Timestamp(target_date)
                    if df.index.tz is not None:
                        cutoff = cutoff.tz_localize(df.index.tz)
                    sub = df.loc[df.index.normalize() == cutoff.normalize()]
                else:
                    sub = df.loc[[idx == target_date for idx in df.index]]
                if sub.empty:
                    return None
                row = sub.iloc[-1]
                return {
                    "open": float(row["Open"]),
                    "high": float(row["High"]),
                    "low": float(row["Low"]),
                    "close": float(row["Close"]),
                }

            apply_slip = bool(getattr(self.settings, "apply_execution_slippage", True))
            slip_bps = float(getattr(self.settings, "round_trip_slippage_bps", 15.0) or 15.0)
            slip_frac = ((slip_bps / 2.0) / 10_000.0) if apply_slip else 0.0

            # 4. Execute pending next_day_open entries from previous EOD
            entered_today: Set[str] = set()
            for pend in pending_entries:
                ticker = str(pend.get("ticker", "")).strip().upper()
                if not ticker or ticker in open_positions:
                    continue
                bar = _bar_on_target(ohlcv_by_ticker.get(ticker))
                if bar is None or bar["open"] <= 0.0:
                    continue
                fill_px = round(bar["open"] * (1.0 + slip_frac), 4)
                stop_px = engine.compute_initial_hard_stop(
                    entry_price=fill_px,
                    breakout_day_low=float(pend.get("breakout_day_low", bar["low"])),
                    adr_20_dollars=float(pend.get("adr_20_dollars", 0.0)),
                    cfg=rocket_cfg,
                )
                risk_per_share = fill_px - stop_px
                if risk_per_share <= 0.0:
                    continue
                budget_risk = float(pend.get("risk_dollars_budget", 0.0))
                max_notional = float(pend.get("max_slot_notional", cash))
                shares = min(
                    int(math.floor(budget_risk / risk_per_share)) if budget_risk > 0 else 0,
                    int(math.floor(max_notional / fill_px)),
                    int(math.floor(cash / fill_px)),
                )
                if shares < 1:
                    continue
                cash -= shares * fill_px
                open_positions[ticker] = {
                    "ticker": ticker,
                    "entry_date": target_date.isoformat(),
                    "entry_price": fill_px,
                    "initial_shares": shares,
                    "remaining_shares": shares,
                    "initial_stop_price": stop_px,
                    "active_stop_price": stop_px,
                    "bars_held": 0,
                    "leg1_taken": False,
                    "leg1_realized_pnl": 0.0,
                }
                entered_today.add(ticker)

            # 5. Evaluate Two-Leg Hybrid Exits (runner_trailing_sma=20)
            runner_period = max(2, int(rocket_cfg.runner_trailing_sma))
            for ticker in list(open_positions.keys()):
                pdict = open_positions[ticker]
                df_t = ohlcv_by_ticker.get(ticker)
                bar = _bar_on_target(df_t)
                if bar is None:
                    continue
                sliced = RocketLensEngine._slice_as_of(df_t, target_date)
                runner_sma: Optional[float] = None
                if len(sliced) >= runner_period:
                    sma_val = float(sliced["Close"].astype(float).tail(runner_period).mean())
                    if math.isfinite(sma_val):
                        runner_sma = sma_val

                next_bars = 1 if ticker in entered_today else int(pdict.get("bars_held", 0)) + 1
                pos_obj = RocketPositionState(
                    ticker=ticker,
                    entry_date=date.fromisoformat(str(pdict.get("entry_date", target_date.isoformat()))[:10]),
                    entry_price=float(pdict["entry_price"]),
                    initial_shares=int(pdict["initial_shares"]),
                    remaining_shares=int(pdict["remaining_shares"]),
                    initial_stop_price=float(pdict["initial_stop_price"]),
                    active_stop_price=float(pdict["active_stop_price"]),
                    bars_held=int(pdict.get("bars_held", 0)),
                    leg1_taken=bool(pdict.get("leg1_taken", False)),
                )
                decision = engine.evaluate_two_leg_exit(
                    pos_obj,
                    bar_open=bar["open"],
                    bar_high=bar["high"],
                    bar_low=bar["low"],
                    bar_close=bar["close"],
                    runner_sma=runner_sma,
                    bars_held=next_bars,
                )
                if decision.action == "PARTIAL_EXIT_LEG1" and decision.exit_price is not None:
                    net_exit = round(decision.exit_price * (1.0 - slip_frac), 4)
                    cash += decision.shares_to_sell * net_exit
                    part_pnl = (net_exit - pos_obj.entry_price) * decision.shares_to_sell
                    pdict["leg1_realized_pnl"] = round(
                        float(pdict.get("leg1_realized_pnl", 0.0)) + part_pnl, 2
                    )
                    if decision.remaining_shares <= 0:
                        closed_trades.append(
                            {
                                "ticker": ticker,
                                "entry_date": pos_obj.entry_date.isoformat(),
                                "exit_date": target_date.isoformat(),
                                "shares": pos_obj.initial_shares,
                                "entry_price": pos_obj.entry_price,
                                "exit_price": net_exit,
                                "realized_pnl_dollars": pdict["leg1_realized_pnl"],
                                "exit_reason": decision.exit_reason,
                            }
                        )
                        del open_positions[ticker]
                    else:
                        pdict["remaining_shares"] = decision.remaining_shares
                        pdict["active_stop_price"] = decision.new_active_stop_price
                        pdict["bars_held"] = next_bars
                        pdict["leg1_taken"] = True
                elif decision.action in ("FULL_EXIT_STOP", "FULL_EXIT_RUNNER_SMA") and decision.exit_price is not None:
                    net_exit = round(decision.exit_price * (1.0 - slip_frac), 4)
                    cash += decision.shares_to_sell * net_exit
                    final_pnl = (net_exit - pos_obj.entry_price) * decision.shares_to_sell
                    total_pnl = float(pdict.get("leg1_realized_pnl", 0.0)) + final_pnl
                    closed_trades.append(
                        {
                            "ticker": ticker,
                            "entry_date": pos_obj.entry_date.isoformat(),
                            "exit_date": target_date.isoformat(),
                            "shares": pos_obj.initial_shares,
                            "entry_price": pos_obj.entry_price,
                            "exit_price": net_exit,
                            "realized_pnl_dollars": round(total_pnl, 2),
                            "exit_reason": decision.exit_reason,
                        }
                    )
                    del open_positions[ticker]
                else:
                    pdict["active_stop_price"] = decision.new_active_stop_price
                    pdict["bars_held"] = next_bars
                    pdict["leg1_taken"] = decision.leg1_taken

            # 6. Mark-to-market equity
            invested_val = 0.0
            for ticker, pdict in open_positions.items():
                df_t = ohlcv_by_ticker.get(ticker)
                sliced = RocketLensEngine._slice_as_of(df_t, target_date) if df_t is not None else pd.DataFrame()
                px = (
                    float(sliced["Close"].iloc[-1])
                    if not sliced.empty and math.isfinite(float(sliced["Close"].iloc[-1]))
                    else float(pdict["entry_price"])
                )
                invested_val += int(pdict["remaining_shares"]) * px
            equity = round(cash + invested_val, 2)

            # 7. Evaluate PROGRESSIVE_EXPOSURE state machine
            pe_cfg = rocket_cfg.progressive_exposure
            sma_p = int(pe_cfg.regime_sma_period)
            confirm_d = int(pe_cfg.regime_confirm_days)
            regime_closes: Dict[str, List[float]] = {}
            regime_smas: Dict[str, List[float]] = {}
            for sym in pe_cfg.regime_symbols:
                sdf = ohlcv_by_ticker.get(sym)
                if sdf is None or sdf.empty:
                    continue
                sliced = RocketLensEngine._slice_as_of(sdf, target_date)
                if len(sliced) >= sma_p:
                    c_ser = sliced["Close"].astype(float)
                    s_ser = c_ser.rolling(window=sma_p, min_periods=sma_p).mean()
                    tail_n = max(confirm_d, 1)
                    c_tail = [float(v) for v in c_ser.tail(tail_n).tolist()]
                    s_tail = [float(v) for v in s_ser.tail(tail_n).tolist()]
                    if all(math.isfinite(v) for v in c_tail + s_tail):
                        regime_closes[sym] = c_tail
                        regime_smas[sym] = s_tail

            has_be_trade = any(
                bool(p.get("leg1_taken", False))
                or float(p.get("active_stop_price", 0.0)) + 1e-9 >= float(p.get("entry_price", 0.0))
                for p in open_positions.values()
            )
            prog_eval = evaluate_progressive_exposure(
                current_state=exposure_state,  # type: ignore[arg-type]
                config=pe_cfg,
                regime_symbol_closes=regime_closes or None,
                regime_symbol_smas=regime_smas or None,
                closed_trades=closed_trades,
                as_of_date=target_date + timedelta(days=1),
                has_breakeven_open_trade=has_be_trade,
            )
            exposure_state = prog_eval.state

            # 8. Screen Nasdaq-100 universe for next-session open pending entries
            next_pending_entries: List[Dict[str, Any]] = []
            remaining_slots = max(0, int(prog_eval.max_slots) - len(open_positions))
            if remaining_slots > 0 and prog_eval.risk_scalar > 0.0 and ohlcv_by_ticker:
                candidates = engine.screen_nasdaq_universe(
                    ohlcv_by_ticker,
                    as_of_date=target_date,
                    benchmark_qqq_df=ohlcv_by_ticker.get("QQQ"),
                    held_tickers=set(open_positions.keys()),
                    exclude_symbols={"QQQ", "SPY", "QQQM", "SMH"},
                )
                risk_budget = equity * 0.01 * float(prog_eval.risk_scalar)
                max_slot_notional = equity / float(prog_eval.max_slots)
                for cand in candidates[:remaining_slots]:
                    next_pending_entries.append(
                        {
                            "ticker": cand.ticker,
                            "signal_date": target_date.isoformat(),
                            "breakout_day_low": cand.breakout_day_low,
                            "adr_20_dollars": cand.adr_20_dollars,
                            "rs_rank_pct": cand.rs_rank_pct,
                            "risk_dollars_budget": round(risk_budget, 2),
                            "max_slot_notional": round(max_slot_notional, 2),
                        }
                    )

            rocket_payload: Dict[str, Any] = {
                "lens_id": "rocket",
                "params_version": ROCKET_V3_PARAMS_VERSION,
                "satellite_weight": ROCKET_V3_SATELLITE_WEIGHT,
                "as_of_date": target_date.isoformat(),
                "equity": equity,
                "cash": round(cash, 2),
                "exposure_state": exposure_state,
                "max_slots": int(prog_eval.max_slots),
                "risk_scalar": float(prog_eval.risk_scalar),
                "open_positions": open_positions,
                "open_positions_count": len(open_positions),
                "closed_trades": closed_trades,
                "closed_trades_count": len(closed_trades),
                "pending_entries": next_pending_entries,
                "cumulative_cash_yield_dollars": round(cum_cash_yield, 2),
                "idle_cash_park_symbol": None,
                "runner_trailing_sma": int(rocket_cfg.runner_trailing_sma),
                "pilot_risk_scalar": float(pe_cfg.pilot_risk_scalar),
                "full_risk_scalar": float(pe_cfg.full_risk_scalar),
                "min_adr_pct_20d": float(rocket_cfg.min_adr_pct_20d),
            }
            self.logger.info(
                f"[Rocket V3 EOD] date={target_date.isoformat()} state={exposure_state} "
                f"equity=${equity:,.2f} cash=${cash:,.2f} open={len(open_positions)} "
                f"pending={len(next_pending_entries)}"
            )
            return rocket_payload
        except Exception as exc:
            self.logger.error(
                f"[Rocket V3 EOD] Isolated evaluation failed (Core lenses unaffected): {exc}",
                exc_info=True,
            )
            return None

    def _upsert_daily_equity_curve_point(
        self,
        *,
        data_dir: Path,
        state_dir: Path,
        state: MultiTenantStateStoreSchema,
        target_date: date,
    ) -> List[Dict[str, Any]]:
        """
        Loads existing `equity_curve.json` (from `data/state/` or `data/`), computes and
        upserts today's multi-lens NAV + normalized benchmark point, and persists
        `data/equity_curve.json`, `data/state/equity_curve.json`, and `data/state/equity_history.json`.
        """
        existing_points: List[Dict[str, Any]] = []
        for candidate in (
            state_dir / "equity_curve.json",
            data_dir / "equity_curve.json",
            state_dir / "equity_history.json",
        ):
            if candidate.is_file():
                try:
                    raw = json.loads(candidate.read_text(encoding="utf-8"))
                    pts = raw.get("points") if isinstance(raw, dict) else raw
                    if isinstance(pts, list) and pts:
                        existing_points = [p for p in pts if isinstance(p, dict)]
                        break
                except Exception:
                    continue

        sniper_l = state.get_lens_portfolio("sniper")
        balanced_l = state.get_lens_portfolio("balanced")
        trend_l = state.get_lens_portfolio("trend_rider")

        fallback_nav = round(
            float(next(iter(state.tenant_portfolios.values())).total_equity)
            if state.tenant_portfolios
            else 100_000.0,
            2,
        )
        sniper_nav = round(float(sniper_l.total_equity), 2) if sniper_l else fallback_nav
        balanced_nav = round(float(balanced_l.total_equity), 2) if balanced_l else fallback_nav
        trend_nav = round(float(trend_l.total_equity), 2) if trend_l else fallback_nav

        # Resolve baseline equity (from first point in current epoch or $100,000)
        first_pt = existing_points[0] if existing_points else {}
        base_sniper = float(first_pt.get("sniper_nav") or 100_000.0)
        base_balanced = float(first_pt.get("balanced_nav") or 100_000.0)
        base_trend = float(first_pt.get("trend_rider_nav") or 100_000.0)

        # Compute benchmark normalized levels relative to the most recent prior trading day
        prior_points = [p for p in existing_points if str(p.get("date", "")) < target_date.isoformat()]
        prev_pt = prior_points[-1] if prior_points else (existing_points[-1] if existing_points else {})
        iwm_norm = float(prev_pt.get("benchmark_iwm_norm") or 100.0)
        mdy_norm = float(prev_pt.get("benchmark_mdy_norm") or 100.0)

        def _advance_benchmark(ticker: str, prev_norm_val: float) -> float:
            try:
                bdf = self.market_repo.load_ohlcv(ticker, lookback_days=10, as_of_date=target_date)
                if bdf is None or len(bdf) < 2:
                    return round(prev_norm_val, 2)
                close_col = "Close" if "Close" in bdf.columns else ("close" if "close" in bdf.columns else None)
                if close_col is None:
                    return round(prev_norm_val, 2)
                c_today = float(bdf[close_col].iloc[-1])
                c_prev = float(bdf[close_col].iloc[-2])
                if c_prev > 0.0 and c_today > 0.0:
                    return round(prev_norm_val * (c_today / c_prev), 2)
            except Exception:
                pass
            return round(prev_norm_val, 2)

        iwm_norm = _advance_benchmark("IWM", iwm_norm)
        mdy_norm = _advance_benchmark("MDY", mdy_norm)

        new_point: Dict[str, Any] = {
            "date": target_date.isoformat(),
            "raw_portfolio_value": balanced_nav,
            "portfolio_nav": balanced_nav,
            "sniper_nav": sniper_nav,
            "balanced_nav": balanced_nav,
            "trend_rider_nav": trend_nav,
            "sniper_return_pct": round(((sniper_nav / base_sniper) - 1.0) * 100.0, 4) if base_sniper > 0 else 0.0,
            "balanced_return_pct": round(((balanced_nav / base_balanced) - 1.0) * 100.0, 4) if base_balanced > 0 else 0.0,
            "trend_rider_return_pct": round(((trend_nav / base_trend) - 1.0) * 100.0, 4) if base_trend > 0 else 0.0,
            "benchmark_iwm_norm": iwm_norm,
            "benchmark_mdy_norm": mdy_norm,
            "epoch_id": state.epoch_id,
        }

        merged = [p for p in existing_points if str(p.get("date", "")) != target_date.isoformat()]
        merged.append(new_point)
        merged.sort(key=lambda p: str(p.get("date", "")))

        atomic_write_json(data_dir / "equity_curve.json", {"points": merged})
        atomic_write_json(state_dir / "equity_curve.json", {"points": merged})
        atomic_write_json(state_dir / "equity_history.json", {"points": merged})
        return merged

    def _load_initialized_state(
        self,
        target_date: date,
    ) -> Tuple[MultiTenantStateStoreSchema, Dict[str, IndexConfigSchema]]:
        """Loads `virtual_portfolio.json` (or `data/state/virtual_portfolio.json`) and active index registry."""
        data_dir = self.settings.virtual_portfolio_path.parent
        state_vp_path = data_dir / "state" / "virtual_portfolio.json"
        if not self.settings.virtual_portfolio_path.is_file() and state_vp_path.is_file():
            self.settings.virtual_portfolio_path.parent.mkdir(parents=True, exist_ok=True)
            raw_text = state_vp_path.read_text(encoding="utf-8")
            try:
                parsed_vp = json.loads(raw_text)
                if isinstance(parsed_vp, dict) and "rocket" in parsed_vp:
                    parsed_vp.pop("rocket", None)
                    atomic_write_json(self.settings.virtual_portfolio_path, parsed_vp)
                else:
                    self.settings.virtual_portfolio_path.write_text(raw_text, encoding="utf-8")
            except Exception:
                self.settings.virtual_portfolio_path.write_text(raw_text, encoding="utf-8")

        state = self.state_repo.load_state()
        if self.settings.index_registry_path.is_file():
            latest_registry = load_index_registry(self.settings.index_registry_path)
            state = MultiTenantStateStoreSchema(
                schema_version=state.schema_version,
                epoch_id=state.epoch_id,
                state_revision_id=state.state_revision_id,
                last_updated_utc=state.last_updated_utc,
                index_registry=latest_registry,
                tenant_portfolios=state.tenant_portfolios,
            )
        elif not state.index_registry:
            registry = load_index_registry(self.settings.index_registry_path)
            state = MultiTenantStateStoreSchema(
                schema_version=state.schema_version,
                epoch_id=state.epoch_id,
                state_revision_id=state.state_revision_id,
                last_updated_utc=state.last_updated_utc,
                index_registry=registry,
                tenant_portfolios=state.tenant_portfolios,
            )

        state = self.ensure_default_tenant_initialized(state, target_date)
        active_indices: Dict[str, IndexConfigSchema] = {
            idx_id: cfg
            for idx_id, cfg in state.index_registry.items()
            if cfg.is_active
        }
        return state, active_indices

    def run_universe_stage(
        self,
        as_of_date: Optional[date] = None,
    ) -> Dict[str, List[str]]:
        """
        Standalone Stage 1 (`--stage universe` / `UNIVERSE_DISCOVERY`):
        Executes the Two-Stage Dynamic Liquidity Funnel and atomically persists
        `data/cache/active_universe.json`.
        """
        target_date = resolve_t0_date(as_of_date)
        self.logger.info(
            f"=== [Stage 1: UNIVERSE_DISCOVERY] Refreshing dynamic liquid universe (target_date={target_date}) ==="
        )
        tiers = self.sliding_window_orchestrator.refresh_dynamic_universe(
            universe_path=self.active_universe_cache_path,
        )
        return tiers

    def run_ingest_stage(
        self,
        as_of_date: Optional[date] = None,
        retry_attempts: int = 3,
        retry_backoff_sec: int = 600,
        min_settlement_coverage: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        """
        Standalone Stage 2 (`--stage ingest` / `DATA_INGESTION_AND_AUDIT`):
        Loads `data/cache/active_universe.json` (refreshing if missing/stale),
        synchronizes the 500-day OHLCV Parquet sliding window with `t-1` corporate
        action reconciliation, and verifies >= 98% T_0 settlement completeness.
        """
        target_date = resolve_t0_date(as_of_date)
        state, active_indices = self._load_initialized_state(target_date)
        tenant_holding_sets: List[Set[str]] = [
            {t.strip().upper() for t in ledger.open_positions.keys()}
            for ledger in state.tenant_portfolios.values()
        ]
        all_open_position_tickers: Set[str] = (
            set().union(*tenant_holding_sets) if tenant_holding_sets else set()
        )
        universally_held_tickers: Set[str] = (
            set.intersection(*tenant_holding_sets) if tenant_holding_sets else set()
        )
        global_excluded_tickers: Set[str] = universally_held_tickers - all_open_position_tickers

        universe_tiers = self.sliding_window_orchestrator.load_or_refresh_universe(
            universe_path=self.active_universe_cache_path,
            excluded_tickers=global_excluded_tickers,
        )
        return self._ingest_with_settlement_retry(
            active_indices=active_indices,
            global_excluded_tickers=global_excluded_tickers,
            all_open_position_tickers=all_open_position_tickers,
            target_date=target_date,
            retry_attempts=retry_attempts,
            retry_backoff_sec=retry_backoff_sec,
            precomputed_universe=universe_tiers,
            min_settlement_coverage=min_settlement_coverage,
        )

    def _resolve_causal_spy_regime_and_return(
        self, target_date: date, bench_symbol: str = "SPY"
    ) -> Tuple[Optional[bool], float]:
        """
        Computes strictly causal (t-1 settled) `SPY > SMA(200)` regime boolean and
        the session daily return `(Close[t] / Close[t-1]) - 1` for `bench_symbol`.
        Uses cached OHLCV from `self.market_repo` with zero look-ahead bias.
        """
        spy_above_sma200: Optional[bool] = None
        bench_daily_ret: float = 0.0
        try:
            spy_df = self.market_repo.load_ohlcv("SPY", lookback_days=260, as_of_date=target_date)
            if spy_df is not None and not spy_df.empty and "Close" in spy_df.columns:
                closes = spy_df["Close"].astype(float).dropna()
                idx_dates = [
                    ts.date() if hasattr(ts, "date") else date.fromisoformat(str(ts)[:10])
                    for ts in closes.index
                ]
                prior_closes = [float(v) for dt, v in zip(idx_dates, closes.values) if dt < target_date]
                if len(prior_closes) >= 200:
                    sma200 = sum(prior_closes[-200:]) / 200.0
                    spy_above_sma200 = prior_closes[-1] > sma200
                if bench_symbol.upper() == "SPY":
                    today_vals = [float(v) for dt, v in zip(idx_dates, closes.values) if dt == target_date]
                    if today_vals and prior_closes and prior_closes[-1] > 0.0:
                        bench_daily_ret = (today_vals[-1] / prior_closes[-1]) - 1.0
            if bench_symbol.upper() != "SPY":
                b_df = self.market_repo.load_ohlcv(bench_symbol.upper(), lookback_days=10, as_of_date=target_date)
                if b_df is not None and not b_df.empty and "Close" in b_df.columns:
                    b_closes = b_df["Close"].astype(float).dropna()
                    b_dates = [
                        ts.date() if hasattr(ts, "date") else date.fromisoformat(str(ts)[:10])
                        for ts in b_closes.index
                    ]
                    b_prior = [float(v) for dt, v in zip(b_dates, b_closes.values) if dt < target_date]
                    b_today = [float(v) for dt, v in zip(b_dates, b_closes.values) if dt == target_date]
                    if b_today and b_prior and b_prior[-1] > 0.0:
                        bench_daily_ret = (b_today[-1] / b_prior[-1]) - 1.0
        except Exception:
            pass
        return spy_above_sma200, bench_daily_ret

    def _apply_cash_yield_stacking(
        self, state: MultiTenantStateStoreSchema, target_date: date
    ) -> Dict[str, float]:
        """
        Accrues one NYSE session of idle-cash return for every tenant/lens ledger.
        No-op (returns {}) when `enable_cash_yield=False`, preserving baseline numerics.
        Supports STAGING-only `bull_cash_parking_mode` (`50_SPY_50_SGOV`, `100_SPY`,
        `50_QQQ_50_SGOV`) active strictly when causal `t-1` `SPY > SMA(200)`.
        """
        if not bool(getattr(self.settings, "enable_cash_yield", False)):
            return {}
        annual = self._resolve_cash_yield_annual(target_date)
        expense = float(getattr(self.settings, "sgov_expense_ratio_annual", 0.0009))
        parking_mode = getattr(self.settings, "effective_bull_cash_parking_mode", "SGOV_ONLY")

        eq_weight = 0.0
        eq_ret = 0.0
        if parking_mode != "SGOV_ONLY":
            bench_sym = "QQQ" if parking_mode == "50_QQQ_50_SGOV" else "SPY"
            spy_bull, b_ret = self._resolve_causal_spy_regime_and_return(target_date, bench_symbol=bench_sym)
            if spy_bull is True:
                eq_weight = 1.0 if parking_mode == "100_SPY" else 0.50
                eq_ret = b_ret

        credited: Dict[str, float] = {}
        for key, ledger in state.tenant_portfolios.items():
            credited[str(ledger.lens_id or key)] = accrue_ledger_cash_yield(
                ledger,
                session_date=target_date,
                annual_yield_decimal=annual,
                expense_ratio_annual=expense,
                equity_parking_weight=eq_weight,
                equity_daily_return=eq_ret,
            )
        self.logger.info(
            "[Stage 4: QUANT_EVALUATION] CASH_YIELD (%s): mode=%s eq_w=%.2f PIT_annual=%.4f%% expense=%.2fbps credited=%s",
            target_date.isoformat(),
            parking_mode,
            eq_weight,
            annual * 100.0,
            expense * 10_000.0,
            {k: round(v, 2) for k, v in credited.items()},
        )
        return credited

    def _resolve_cash_yield_annual(self, target_date: date) -> float:
        """
        Returns the point-in-time (strict t-1, forward-filled) annualized 13-week T-Bill
        yield (decimal) for session `target_date`. The rate provider is cached on the
        orchestrator (HistoricalReplayRunner may preload it once for the full window).
        """
        provider: Optional[RiskFreeRateProvider] = getattr(self, "cash_yield_rate_provider", None)
        default_dec = float(getattr(self.settings, "default_cash_yield_annual_pct", 0.0)) / 100.0
        if provider is None or (
            provider.source != "CONSTANT_FALLBACK" and not provider.covers(target_date)
        ):
            provider = RiskFreeRateProvider.load(
                start_date=target_date - timedelta(days=10),
                end_date=target_date,
                default_annual_yield_decimal=default_dec,
                cache_path=Path(getattr(self.settings, "cash_yield_rate_cache_path", "data/reference/irx_daily.csv")),
            )
            self.cash_yield_rate_provider = provider
        return provider.get_point_in_time_yield(target_date)

    def run_evaluate_stage(
        self,
        as_of_date: Optional[date] = None,
        synced_constituents_map: Optional[Dict[str, List[str]]] = None,
        skip_live_quotes: bool = False,
        entry_price_override_map: Optional[Dict[str, float]] = None,
        apply_slippage: Optional[bool] = None,
        fast_intermediate_replay: bool = False,
    ) -> Dict[str, Any]:
        """
        Standalone Stage 3 (`--stage evaluate` / `QUANT_EVALUATION_AND_PERSIST`):
        Loads cached universe and Parquet OHLCV window, executes screening, 500-day
        meta-labeling backtests, and Triple-Barrier portfolio reconciliation, and
        atomically persists `virtual_portfolio.json` and `eod_heartbeat.json`.
        """
        target_date = resolve_t0_date(as_of_date)
        effective_dry_run = self._is_effective_dry_run()
        user_prefs = load_user_guardrails(PRIMARY_SIRIX_USER_ID)
        kill_switch_active = user_prefs.guardrails.kill_switch_active

        state, active_indices = self._load_initialized_state(target_date)
        if not skip_live_quotes:
            self._hydrate_market_repo_from_parquet_window()

        tenant_holding_sets: List[Set[str]] = [
            {t.strip().upper() for t in ledger.open_positions.keys()}
            for ledger in state.tenant_portfolios.values()
        ]
        universally_held_tickers: Set[str] = (
            set.intersection(*tenant_holding_sets) if tenant_holding_sets else set()
        )

        if synced_constituents_map is None:
            cached_tiers = self.ingestion_pipeline._load_active_universe_cache()
            if cached_tiers is not None:
                synced_constituents_map = dict(cached_tiers)
            else:
                synced_constituents_map = {
                    idx_id: self.provider.fetch_index_constituents(cfg)
                    for idx_id, cfg in active_indices.items()
                }
        else:
            synced_constituents_map = dict(synced_constituents_map)

        for idx_id, cfg in active_indices.items():
            if (
                getattr(cfg, "is_asset_class_whitelist", False)
                and cfg.static_tickers
                and not synced_constituents_map.get(idx_id)
            ):
                synced_constituents_map[idx_id] = list(cfg.static_tickers)

        benchmark_frames: Dict[str, pd.DataFrame] = {}
        for idx_id, cfg in active_indices.items():
            bench_symbol = cfg.benchmark_ticker.strip().upper()
            if bench_symbol not in benchmark_frames:
                bench_df = self.market_repo.load_ohlcv(
                    bench_symbol,
                    lookback_days=self.settings.backtest_lookback_days,
                    as_of_date=target_date,
                )
                if bench_df is not None and not bench_df.empty:
                    benchmark_frames[bench_symbol] = bench_df

        active_data_provider = self._resolve_active_data_provider_name()
        alpaca_feed_tier = str(
            getattr(self.settings, "alpaca_data_feed", "iex") or "iex"
        ).strip().lower()

        use_precomputed_replay = bool(
            skip_live_quotes and isinstance(self.market_repo, ParquetMarketDataRepository)
        )
        record_rejected_audits = not fast_intermediate_replay

        primary_signals_by_index: Dict[str, List[DirectionalSignalSchema]] = {}
        macro_metrics_by_index: Dict[str, Dict[str, float]] = {}
        approved_signals: List[MetaLabeledSignalSchema] = []
        vetoed_signals: List[MetaLabeledSignalSchema] = []
        evaluated_tickers: Set[str] = set()
        passed_tests_tickers: Set[str] = set()
        audit_records: Dict[str, TickerAuditRecordSchema] = {}

        ordered_active_indices = sorted(
            active_indices.items(),
            key=lambda kv: bool(getattr(kv[1], "is_asset_class_whitelist", False)),
        )
        equity_index_ids: Set[str] = {
            idx_id
            for idx_id, idx_cfg in ordered_active_indices
            if not getattr(idx_cfg, "is_asset_class_whitelist", False)
        }
        vetoed_equity_index_ids: Set[str] = set()

        for idx_id, idx_cfg in ordered_active_indices:
            bench_symbol = idx_cfg.benchmark_ticker.strip().upper()
            bench_df = benchmark_frames.get(bench_symbol)
            constituent_tickers = synced_constituents_map.get(idx_id, [])

            if (
                getattr(idx_cfg, "is_asset_class_whitelist", False)
                and bool(getattr(self.settings, "etf_sleeve_bear_regime_only", False))
            ):
                equity_bear_veto_active = bool(equity_index_ids) and (
                    vetoed_equity_index_ids == equity_index_ids
                )
                if not equity_bear_veto_active:
                    self.logger.debug(
                        f"[Stage 4: QUANT_EVALUATION] ETF_SLEEVE_BEAR_ONLY_SKIP ({idx_id} on {target_date}): "
                        f"Equity macro-regime gate is open ({len(vetoed_equity_index_ids)}/{len(equity_index_ids)} vetoed); "
                        "skipping ETF entries."
                    )
                    primary_signals_by_index[idx_id] = []
                    continue

            if bench_df is None or bench_df.empty:
                self.logger.warning(
                    f"Benchmark '{bench_symbol}' unavailable for index '{idx_id}'; skipping screening."
                )
                if record_rejected_audits:
                    as_of_ts = pd.Timestamp(target_date)
                    for raw_ticker in constituent_tickers:
                        ticker = raw_ticker.strip().upper()
                        t_df = self.market_repo.load_ohlcv(
                            ticker,
                            lookback_days=self.settings.backtest_lookback_days,
                            as_of_date=target_date,
                        )
                        metrics = PrimaryScreeningEngine._extract_audit_metrics(
                            None, t_df, as_of_ts
                        )
                        is_held = ticker in universally_held_tickers
                        audit_records[ticker] = PrimaryScreeningEngine._build_audit_record(
                            as_of_date=target_date,
                            ticker=ticker,
                            index_id=idx_id,
                            data_provider=active_data_provider,
                            metrics=metrics,
                            primary_score=0.0,
                            decision_status=(
                                "REJECTED_ALREADY_HELD" if is_held else "REJECTED_LIQUIDITY_GATE"
                            ),
                            rejection_reason=(
                                "Ticker already held across active portfolio positions"
                                if is_held
                                else f"Benchmark '{bench_symbol}' unavailable for index '{idx_id}'"
                            ),
                        )
                continue

            if self.settings.enable_macro_regime_gate and not getattr(
                idx_cfg, "exempt_from_macro_regime_gate", False
            ):
                regime_ok, regime_reason, regime_metrics = FeatureEngineer.evaluate_macro_regime_gate(
                    benchmark_df=bench_df,
                    as_of_date=target_date,
                    sma_period=self.settings.macro_regime_sma_period,
                    max_choppiness=self.settings.macro_regime_choppiness_max,
                )
                macro_metrics_by_index[idx_id.upper()] = regime_metrics
                if not regime_ok:
                    if not getattr(idx_cfg, "is_asset_class_whitelist", False):
                        vetoed_equity_index_ids.add(idx_id)
                    self.logger.info(
                        f"[Stage 4: QUANT_EVALUATION] MACRO_REGIME_VETO ({idx_id}/{bench_symbol} "
                        f"on {target_date}): {regime_reason}. Skipping new entries; open positions still reconcile."
                    )
                    primary_signals_by_index[idx_id] = []
                    continue
            elif getattr(self.settings, "sniper_enable_trend_regime_filter", False):
                _, _, regime_metrics = FeatureEngineer.evaluate_macro_regime_gate(
                    benchmark_df=bench_df,
                    as_of_date=target_date,
                    sma_period=self.settings.macro_regime_sma_period,
                    max_choppiness=self.settings.macro_regime_choppiness_max,
                )
                macro_metrics_by_index[idx_id.upper()] = regime_metrics

            ohlcv_index_map: Dict[str, pd.DataFrame] = {}
            idx_precomputed: Optional[Dict[str, Optional[Dict[str, Any]]]] = None
            spread_map: Dict[str, float] = {}

            if use_precomputed_replay:
                if bench_symbol not in self._replay_full_bench_cache:
                    full_b = self.market_repo.load_ohlcv(bench_symbol)
                    self._replay_full_bench_cache[bench_symbol] = (
                        full_b if full_b is not None else bench_df
                    )
                full_bench_df = self._replay_full_bench_cache[bench_symbol]
                idx_precomputed = {}
                for raw_ticker in constituent_tickers:
                    ticker = raw_ticker.strip().upper()
                    cache_key = (bench_symbol, ticker)
                    if cache_key not in self._replay_precomputed_indicators:
                        full_t = self.market_repo.load_ohlcv(ticker)
                        self._replay_precomputed_indicators[cache_key] = (
                            PrimaryScreeningEngine.build_precomputed_indicator_arrays(
                                full_t, full_bench_df
                            )
                            if full_t is not None and not full_t.empty
                            else None
                        )
                    idx_precomputed[ticker] = self._replay_precomputed_indicators[cache_key]
            else:
                spread_query_tickers: List[str] = []
                for raw_ticker in constituent_tickers:
                    ticker = raw_ticker.strip().upper()
                    t_df = self.market_repo.load_ohlcv(
                        ticker,
                        lookback_days=self.settings.backtest_lookback_days,
                        as_of_date=target_date,
                    )
                    if t_df is not None and not t_df.empty:
                        ohlcv_index_map[ticker] = t_df
                        if ticker not in universally_held_tickers:
                            spread_query_tickers.append(ticker)
                    else:
                        ohlcv_index_map[ticker] = pd.DataFrame()

                spread_map = (
                    self.provider.fetch_current_quotes_spread_proxy(spread_query_tickers)
                    if (spread_query_tickers and not skip_live_quotes)
                    else {}
                )

            shortlisted_primary = self.screening_engine.screen_index_universe(
                ohlcv_map=ohlcv_index_map,
                benchmark_df=bench_df,
                index_cfg=idx_cfg,
                as_of_date=target_date,
                spread_map=spread_map,
                excluded_tickers=universally_held_tickers,
                top_n=self.settings.top_n_candidates_per_index,
                data_provider=active_data_provider,
                audit_records=audit_records,
                precomputed_indicator_arrays=idx_precomputed,
                record_rejected_audits=record_rejected_audits,
            )
            evaluated_tickers.update(
                getattr(self.screening_engine, "last_screen_evaluated_tickers", None)
                or set()
            )
            passed_tests_tickers.update(
                getattr(self.screening_engine, "last_screen_passed_tickers", None)
                or {sig.ticker for sig in shortlisted_primary}
            )
            primary_signals_by_index[idx_id] = shortlisted_primary

            for prim_sig in shortlisted_primary:
                asset_df = ohlcv_index_map.get(prim_sig.ticker)
                if asset_df is None or asset_df.empty:
                    asset_df = self.market_repo.load_ohlcv(
                        prim_sig.ticker,
                        lookback_days=self.settings.backtest_lookback_days,
                        as_of_date=target_date,
                    )
                if asset_df is None or asset_df.empty:
                    continue

                meta_sig = self.backtest_engine.evaluate_candidate(
                    signal=prim_sig,
                    asset_df=asset_df,
                    benchmark_df=bench_df,
                    index_cfg=idx_cfg,
                    audit_records=audit_records,
                    data_provider=active_data_provider,
                )
                if meta_sig.is_approved:
                    approved_signals.append(meta_sig)
                else:
                    vetoed_signals.append(meta_sig)

        evaluated_count = len(evaluated_tickers)
        passed_tests_count = len(passed_tests_tickers)
        final_stage_count = len({sig.primary_signal.ticker for sig in approved_signals})

        total_opened_count = 0
        total_closed_count = 0
        per_tenant_actions: List[
            Tuple[
                VirtualPortfolioLedgerSchema,
                List[TripleBarrierPositionSchema],
                List[ClosedTradeAuditSchema],
            ]
        ] = []

        # Lever 3 / Phase 4: Point-in-Time Real Earnings Blackout Guard (Per-Lens Enforcement)
        # Exempts whitelisted ETF/commodity instruments which do not report corporate earnings.
        whitelist = getattr(self.settings, "active_asset_class_whitelist", frozenset())
        blackout_tickers: Set[str] = set()
        if (
            getattr(self.settings, "enable_earnings_blackout_guard", False)
            and approved_signals
            and not kill_switch_active
        ):
            blackout_days = int(
                getattr(self.settings, "earnings_blackout_trading_days", 5)
            )
            any_lens_uses_blackout = any(
                (
                    self.reconciler._resolve_style_policy(ledger) is not None
                    and getattr(
                        self.reconciler._resolve_style_policy(ledger),
                        "enable_earnings_blackout",
                        False,
                    )
                )
                for ledger in state.tenant_portfolios.values()
            )
            if any_lens_uses_blackout:
                for sig in approved_signals:
                    tk = sig.primary_signal.ticker
                    if tk in whitelist:
                        continue
                    is_blk, next_ed, days_until = (
                        self.earnings_calendar.check_earnings_blackout(
                            tk,
                            target_date,
                            blackout_trading_days=blackout_days,
                        )
                    )
                    if is_blk:
                        blackout_tickers.add(tk)
                        self.logger.info(
                            "[Stage 4: QUANT_EVALUATION] EARNINGS_BLACKOUT_VETO (%s on %s): "
                            "Upcoming earnings on %s (%s trading days <= %sd). Blocking entry for blackout-enabled lenses.",
                            tk,
                            target_date.isoformat(),
                            next_ed.isoformat() if next_ed else "unknown",
                            days_until,
                            blackout_days,
                        )
                self.earnings_calendar.save_cache()

        # Cash Yield Stacking: accrue on beginning-of-day settled cash (after T-1 fills, before T_0 exits/entries)
        self._apply_cash_yield_stacking(state, target_date)

        for ledger in state.tenant_portfolios.values():
            # Capture strict t-1 settled equity & peak BEFORE session-t exits/mark-to-market (zero look-ahead)
            prev_as_of_date = ledger.as_of_date
            pre_session_equity = float(ledger.total_equity)
            pre_session_peak_equity = (
                float(ledger.peak_equity)
                if ledger.peak_equity is not None
                else pre_session_equity
            )

            tenant_open_ohlcv: Dict[str, pd.DataFrame] = {}
            for held_ticker in list(ledger.open_positions.keys()):
                held_df = self.market_repo.load_ohlcv(
                    held_ticker,
                    lookback_days=self.settings.screening_lookback_days,
                    as_of_date=target_date,
                )
                if held_df is not None and not held_df.empty:
                    held_df = held_df.copy()
                    held_df["ATR_14"] = FeatureEngineer.compute_atr_14(held_df, period=14)
                    tenant_open_ohlcv[held_ticker] = held_df

            closed_trades: List[ClosedTradeAuditSchema] = (
                self.reconciler.reconcile_open_positions(
                    ledger=ledger,
                    ohlcv_map=tenant_open_ohlcv,
                    index_registry=state.index_registry,
                    as_of_date=target_date,
                    apply_slippage=apply_slippage,
                )
            )

            lens_policy = self.reconciler._resolve_style_policy(ledger)
            lens_blackout_enabled = bool(
                lens_policy is not None
                and getattr(lens_policy, "enable_earnings_blackout", False)
            )
            if kill_switch_active:
                effective_signals = []
            elif lens_blackout_enabled and blackout_tickers:
                effective_signals = [
                    sig
                    for sig in approved_signals
                    if sig.primary_signal.ticker not in blackout_tickers
                ]
            else:
                effective_signals = approved_signals

            if (
                "SPY" not in macro_metrics_by_index
                and getattr(self.settings, "effective_regime_gated_throttle_lenses", frozenset())
            ):
                spy_bull_flag, _ = self._resolve_causal_spy_regime_and_return(target_date, bench_symbol="SPY")
                if spy_bull_flag is not None:
                    macro_metrics_by_index["SPY"] = {"spy_above_sma200": spy_bull_flag}

            opened_positions: List[TripleBarrierPositionSchema] = (
                self.reconciler.allocate_new_signals(
                    ledger=ledger,
                    approved_signals=effective_signals,
                    as_of_date=target_date,
                    audit_records=audit_records,
                    data_provider=active_data_provider,
                    entry_price_override_map=entry_price_override_map,
                    apply_slippage=apply_slippage,
                    pre_session_equity=pre_session_equity,
                    pre_session_peak_equity=pre_session_peak_equity,
                    macro_metrics_by_index=macro_metrics_by_index,
                )
            )

            record_session_throttle_telemetry(
                ledger,
                session_date=target_date,
                prev_as_of_date=prev_as_of_date,
                lookback_bars=int(
                    getattr(self.settings, "rolling_peak_lookback_bars", 60)
                ),
                active_scalar=ledger.active_throttle_scalar,
            )

            total_closed_count += len(closed_trades)
            total_opened_count += len(opened_positions)
            per_tenant_actions.append((ledger, opened_positions, closed_trades))

        if kill_switch_active:
            for sig in approved_signals:
                existing_rec = audit_records.get(sig.primary_signal.ticker)
                if (
                    existing_rec is not None
                    and existing_rec.decision_status != "EXECUTED_BUY"
                ):
                    audit_records[sig.primary_signal.ticker] = existing_rec.model_copy(
                        update={
                            "decision_status": "REJECTED_HEAT_OR_CAPACITY_CAP",
                            "rejection_reason": (
                                "Kill-Switch active: new buy allocations paused by operator guardrail"
                            ),
                        }
                    )

        for ticker_key, rec in list(audit_records.items()):
            if rec.decision_status == "APPROVED_PENDING_ALLOCATION":
                audit_records[ticker_key] = rec.model_copy(
                    update={
                        "decision_status": "REJECTED_HEAT_OR_CAPACITY_CAP",
                        "rejection_reason": "No eligible tenant portfolio allocated signal",
                    }
                )

        active_data_provider = self._resolve_active_data_provider_name()
        audit_state_dir = self.settings.virtual_portfolio_path.parent / "state"
        audit_csv_filename = (
            "dry_run_screening_audit.csv"
            if effective_dry_run
            else "latest_screening_audit.csv"
        )
        audit_csv_path = audit_state_dir / audit_csv_filename
        audit_records_list = list(audit_records.values())
        if not fast_intermediate_replay:
            save_screening_audit_csv(records=audit_records_list, output_path=audit_csv_path)

        status_counts: Dict[str, int] = {}
        for rec in audit_records_list:
            status_counts[rec.decision_status] = status_counts.get(rec.decision_status, 0) + 1

        total_audit_count = len(audit_records_list)
        rejected_liq_count = status_counts.get("REJECTED_LIQUIDITY_GATE", 0)
        rejected_held_count = status_counts.get("REJECTED_ALREADY_HELD", 0)
        liquidity_passed_total = max(0, total_audit_count - rejected_liq_count - rejected_held_count)
        breakdown_str = ", ".join(
            f"{status}={count}" for status, count in sorted(status_counts.items())
        )
        self.logger.info(
            f"[Stage 4: QUANT_EVALUATION] Funnel Summary: "
            f"Total Evaluated={evaluated_count} -> Liquidity Passed={liquidity_passed_total} -> "
            f"Primary Passed={passed_tests_count} -> Meta Approved={final_stage_count} -> "
            f"Executed={total_opened_count} | Decision Breakdown: [{breakdown_str}] "
            f"(audit_csv={audit_csv_path})."
        )

        funnel_metrics = {
            "evaluated_count": evaluated_count,
            "passed_tests_count": passed_tests_count,
            "final_stage_count": final_stage_count,
            "opened_count": total_opened_count,
            "closed_count": total_closed_count,
        }

        if not effective_dry_run:
            if fast_intermediate_replay:
                try:
                    self.state_repo.save_state(state, sync_to_disk=False)
                except TypeError:
                    self.state_repo.save_state(state)
            else:
                self._persist_production_state_and_heartbeat(
                    state=state,
                    target_date=target_date,
                    active_data_provider=active_data_provider,
                    alpaca_data_feed=alpaca_feed_tier,
                    funnel_metrics=funnel_metrics,
                )
                for ledger, _, _ in per_tenant_actions:
                    self.cloud_exporter.export_all(
                        ledger=ledger,
                        user_id=PRIMARY_SIRIX_USER_ID,
                        approved_signals=approved_signals,
                        vetoed_signals=vetoed_signals,
                        as_of_date=target_date,
                        lens_id=ledger.lens_id,
                    )
        else:
            self.logger.info(
                "[Stage 5: ATOMIC_STATE_PERSISTENCE] [DRY-RUN] Skipped persistent "
                "state writes to virtual_portfolio.json, eod_heartbeat.json, and GCS."
            )

        return {
            "as_of_date": target_date,
            "state": state,
            "active_indices": active_indices,
            "active_data_provider": active_data_provider,
            "alpaca_feed_tier": alpaca_feed_tier,
            "evaluated_count": evaluated_count,
            "passed_tests_count": passed_tests_count,
            "final_stage_count": final_stage_count,
            "primary_signals_by_index": primary_signals_by_index,
            "approved_signals": approved_signals,
            "vetoed_signals": vetoed_signals,
            "per_tenant_actions": per_tenant_actions,
            "total_opened_count": total_opened_count,
            "total_closed_count": total_closed_count,
            "audit_records": audit_records_list,
            "audit_csv_path": str(audit_csv_path),
        }

    def run_notify_stage(
        self,
        as_of_date: Optional[date] = None,
        eval_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[UUID, TenantDailyReportPayload]:
        """
        Standalone Stage 4 (`--stage notify` / `TELEMETRY_AND_HEARTBEAT`):
        Dispatches the formatted HTML executive report to Telegram using either in-memory
        evaluation results (`--stage all`) or persisted state/heartbeat artifacts
        (`data/state/virtual_portfolio.json` and `data/state/eod_heartbeat.json`).
        """
        target_date = resolve_t0_date(as_of_date)
        effective_dry_run = self._is_effective_dry_run()
        tenant_reports: Dict[UUID, TenantDailyReportPayload] = {}

        if eval_context is not None:
            active_data_provider = str(
                eval_context.get("active_data_provider") or self._resolve_active_data_provider_name()
            )
            alpaca_feed_tier = str(
                eval_context.get("alpaca_feed_tier")
                or getattr(self.settings, "alpaca_data_feed", "iex")
                or "iex"
            ).strip().lower()
            evaluated_count = int(eval_context.get("evaluated_count", 0))
            passed_tests_count = int(eval_context.get("passed_tests_count", 0))
            final_stage_count = int(eval_context.get("final_stage_count", 0))
            approved_signals = list(eval_context.get("approved_signals", []))
            vetoed_signals = list(eval_context.get("vetoed_signals", []))
            per_tenant_actions = list(eval_context.get("per_tenant_actions", []))
            total_opened_count = int(eval_context.get("total_opened_count", 0))
            total_closed_count = int(eval_context.get("total_closed_count", 0))
        else:
            state, _ = self._load_initialized_state(target_date)
            data_dir = self.settings.virtual_portfolio_path.parent
            hb_candidates = [
                data_dir / "state" / "eod_heartbeat.json",
                data_dir / "eod_heartbeat.json",
                Path("data/state/eod_heartbeat.json"),
                Path("data/eod_heartbeat.json"),
            ]
            hb_data: Dict[str, Any] = {}
            for hb_path in hb_candidates:
                if hb_path.is_file():
                    try:
                        hb_data = json.loads(hb_path.read_text(encoding="utf-8"))
                        break
                    except Exception:
                        continue

            active_data_provider = str(
                hb_data.get("active_data_provider") or self._resolve_active_data_provider_name()
            ).strip().lower()
            alpaca_feed_tier = str(
                hb_data.get("alpaca_data_feed")
                or getattr(self.settings, "alpaca_data_feed", "iex")
                or "iex"
            ).strip().lower()
            evaluated_count = int(hb_data.get("evaluated_count", 0))
            passed_tests_count = int(hb_data.get("passed_tests_count", 0))
            final_stage_count = int(hb_data.get("final_stage_count", 0))
            approved_signals = []
            vetoed_signals = []
            per_tenant_actions = []
            total_opened_count = 0
            total_closed_count = 0

            for ledger in state.tenant_portfolios.values():
                opened_today = [
                    pos
                    for pos in ledger.open_positions.values()
                    if pos.entry_date == target_date
                ]
                closed_today = [
                    trade
                    for trade in ledger.closed_trades_audit
                    if trade.exit_date == target_date
                ]
                total_opened_count += len(opened_today)
                total_closed_count += len(closed_today)
                per_tenant_actions.append((ledger, opened_today, closed_today))

        parliament_group = [
            (ledger, opened_positions, closed_trades)
            for ledger, opened_positions, closed_trades in per_tenant_actions
            if ledger.lens_id in STYLE_LENS_ORDER
        ]
        non_parliament_group = [
            (ledger, opened_positions, closed_trades)
            for ledger, opened_positions, closed_trades in per_tenant_actions
            if ledger.lens_id not in STYLE_LENS_ORDER
        ]

        for ledger, opened_positions, closed_trades in per_tenant_actions:
            report_payload = TenantDailyReportPayload(
                as_of_date=target_date,
                ledger=ledger,
                opened_positions=opened_positions,
                closed_trades=closed_trades,
                approved_signals=approved_signals,
                vetoed_signals=vetoed_signals,
                dry_run=effective_dry_run,
                evaluated_count=evaluated_count,
                passed_tests_count=passed_tests_count,
                final_stage_count=final_stage_count,
                active_data_provider=active_data_provider,
                alpaca_data_feed=alpaca_feed_tier,
                parliament_actions=(
                    parliament_group if ledger.lens_id in STYLE_LENS_ORDER else []
                ),
            )
            tenant_reports[ledger.portfolio_id] = report_payload

        payloads_to_dispatch: List[TenantDailyReportPayload] = []
        if parliament_group:
            primary_parliament_ledger = next(
                (
                    ledger
                    for ledger, _, _ in parliament_group
                    if ledger.lens_id == "balanced"
                ),
                parliament_group[0][0],
            )
            payloads_to_dispatch.append(
                tenant_reports[primary_parliament_ledger.portfolio_id]
            )
        for ledger, _, _ in non_parliament_group:
            payloads_to_dispatch.append(tenant_reports[ledger.portfolio_id])

        for dispatch_payload in payloads_to_dispatch:
            try:
                self.notifier.dispatch_tenant_report(dispatch_payload)
            except Exception as notify_exc:
                self.logger.error(
                    f"[Stage 6: TELEMETRY_AND_HEARTBEAT] Non-blocking Telegram dispatch "
                    f"failed for portfolio {dispatch_payload.ledger.portfolio_id} "
                    f"(committed state preserved): {notify_exc}"
                )

        heartbeat_badge = "[DRY-RUN] " if effective_dry_run else ""
        self.logger.info(
            f"[Stage 6: TELEMETRY_AND_HEARTBEAT] {heartbeat_badge}EOD Heartbeat dispatched "
            f"(date={target_date}, provider={active_data_provider}, evaluated={evaluated_count}, "
            f"passed_gates={passed_tests_count}, final_approved={final_stage_count}, "
            f"opened={total_opened_count}, closed={total_closed_count}, tenants={len(per_tenant_actions)})."
        )
        return tenant_reports

    def run_stage(
        self,
        stage: str = "all",
        as_of_date: Optional[date] = None,
        retry_attempts: int = 3,
        retry_backoff_sec: int = 600,
    ) -> Dict[str, Any]:
        """
        Executes either the full 4-stage pipeline (`stage="all"`) or an individual
        isolated stage (`"universe"`, `"ingest"`, `"evaluate"`, `"notify"`).
        """
        normalized_stage = (stage or "all").strip().lower()
        if normalized_stage == "all":
            return self.run_daily_cycle(
                as_of_date=as_of_date,
                retry_attempts=retry_attempts,
                retry_backoff_sec=retry_backoff_sec,
            )

        target_date = resolve_t0_date(as_of_date)
        lock_fh: Optional[IO[str]] = None
        try:
            lock_fh = self._acquire_pipeline_lock()
            if normalized_stage == "universe":
                tiers = self.run_universe_stage(as_of_date=target_date)
                return {
                    "stage": "universe",
                    "as_of_date": target_date,
                    "universe": tiers,
                }
            if normalized_stage == "ingest":
                synced = self.run_ingest_stage(
                    as_of_date=target_date,
                    retry_attempts=retry_attempts,
                    retry_backoff_sec=retry_backoff_sec,
                )
                return {
                    "stage": "ingest",
                    "as_of_date": target_date,
                    "synced_constituents": synced,
                }
            if normalized_stage == "evaluate":
                eval_res = self.run_evaluate_stage(as_of_date=target_date)
                eval_res["stage"] = "evaluate"
                return eval_res
            if normalized_stage == "notify":
                reports = self.run_notify_stage(as_of_date=target_date)
                return {
                    "stage": "notify",
                    "as_of_date": target_date,
                    "tenant_reports": reports,
                }
            raise ValueError(
                f"Unsupported stage '{stage}'. Valid stages: all, universe, ingest, evaluate, notify."
            )
        finally:
            self._release_pipeline_lock(lock_fh)

    def run_daily_cycle(
        self,
        as_of_date: Optional[date] = None,
        retry_attempts: int = 3,
        retry_backoff_sec: int = 600,
        skip_telegram: bool = False,
        skip_ingestion: bool = False,
        preloaded_constituents_map: Optional[Dict[str, List[str]]] = None,
        entry_price_override_map: Optional[Dict[str, float]] = None,
        apply_slippage: Optional[bool] = None,
        fast_intermediate_replay: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes the daily EOD quantitative execution cycle:
        Stage 1/2: Load Multi-Tenant State, Guardrails & Active Index Registry
        Stage 3: Global Market Data Ingestion, t-1 Split Guard & >= 98% T_0 Audit
        Stage 4: Global Shared Compute & Per-Tenant Triple-Barrier Reconciliation
        Stage 5: Atomic State & Heartbeat Persistence (`virtual_portfolio.json` + `eod_heartbeat.json`)
        Stage 6: Mandatory Telegram EOD Telemetry & Daily Heartbeat Dispatch (suppressed when `skip_telegram=True`)
        """
        start_time = time.monotonic()
        target_date: date = resolve_t0_date(as_of_date)
        effective_dry_run = self._is_effective_dry_run()
        current_stage = "Stage 1: LOCK_ACQUISITION"
        lock_fh: Optional[IO[str]] = None

        provider_label = getattr(
            self.provider,
            "active_provider_name",
            getattr(self.provider, "provider_name", type(self.provider).__name__),
        )
        self.logger.info(
            f"=== Starting QuantPipelineOrchestrator Cycle (target_date={target_date}, "
            f"environment={self.settings.environment}, dry_run={effective_dry_run}, "
            f"market_data_provider={provider_label}) ==="
        )

        try:
            # -----------------------------------------------------------------
            # Stage 1 — Single-Instance Lock Acquisition
            # -----------------------------------------------------------------
            lock_fh = self._acquire_pipeline_lock()

            # -----------------------------------------------------------------
            # Stage 2 — Preflight Verification, Multi-Tenant State & Registry
            # -----------------------------------------------------------------
            current_stage = "Stage 2: PREFLIGHT_VERIFICATION"
            self._validate_preflight_secrets(effective_dry_run=effective_dry_run)

            state, active_indices = self._load_initialized_state(target_date)
            if not active_indices:
                self.logger.warning(
                    "[Stage 2: PREFLIGHT_VERIFICATION] Index Registry Kill-Switch active: "
                    "0 active indices (is_active=false). New entries paused; open positions will reconcile."
                )

            tenant_holding_sets: List[Set[str]] = [
                {t.strip().upper() for t in ledger.open_positions.keys()}
                for ledger in state.tenant_portfolios.values()
            ]
            all_open_position_tickers: Set[str] = (
                set().union(*tenant_holding_sets) if tenant_holding_sets else set()
            )
            universally_held_tickers: Set[str] = (
                set.intersection(*tenant_holding_sets) if tenant_holding_sets else set()
            )
            global_excluded_tickers: Set[str] = universally_held_tickers - all_open_position_tickers

            # -----------------------------------------------------------------
            # Stage 2B — Dynamic Liquidity Universe Discovery (if Alpaca active or cache missing)
            # -----------------------------------------------------------------
            precomputed_universe: Optional[Dict[str, List[str]]] = preloaded_constituents_map
            if precomputed_universe is None and (
                isinstance(self.data_provider.primary, AlpacaDataProvider)
                or self.active_universe_cache_path.is_file()
            ):
                try:
                    precomputed_universe = self.sliding_window_orchestrator.load_or_refresh_universe(
                        universe_path=self.active_universe_cache_path,
                        excluded_tickers=global_excluded_tickers,
                    )
                except Exception as univ_exc:
                    self.logger.warning(
                        f"Dynamic universe cache refresh skipped ({univ_exc}); falling back to provider index constituents."
                    )
                    precomputed_universe = None

            # -----------------------------------------------------------------
            # Stage 3 — Data Ingestion, t-1 Split Guard & T_0 Completeness Audit
            # -----------------------------------------------------------------
            current_stage = "Stage 3: DATA_INGESTION_AND_AUDIT"
            if skip_ingestion:
                synced_constituents_map = precomputed_universe
            else:
                synced_constituents_map = self._ingest_with_settlement_retry(
                    active_indices=active_indices,
                    global_excluded_tickers=global_excluded_tickers,
                    all_open_position_tickers=all_open_position_tickers,
                    target_date=target_date,
                    retry_attempts=retry_attempts,
                    retry_backoff_sec=retry_backoff_sec,
                    precomputed_universe=precomputed_universe,
                )

            # -----------------------------------------------------------------
            # Stage 4 & 5 — Quant Evaluation & Atomic State Persistence
            # -----------------------------------------------------------------
            current_stage = "Stage 4: QUANT_EVALUATION"
            eval_context = self.run_evaluate_stage(
                as_of_date=target_date,
                synced_constituents_map=synced_constituents_map,
                skip_live_quotes=skip_ingestion,
                entry_price_override_map=entry_price_override_map,
                apply_slippage=apply_slippage,
                fast_intermediate_replay=fast_intermediate_replay,
            )

            # -----------------------------------------------------------------
            # Stage 6 — Mandatory Daily Telemetry & Heartbeat Dispatch
            #           (Strictly Non-Blocking After Atomic State Commit)
            # -----------------------------------------------------------------
            current_stage = "Stage 6: TELEMETRY_AND_HEARTBEAT"
            if skip_telegram:
                tenant_reports = []
                self.logger.debug(
                    f"[Stage 6: TELEMETRY_AND_HEARTBEAT] Suppressed per-day Telegram dispatch "
                    f"(skip_telegram=True, date={target_date})."
                )
            else:
                tenant_reports = self.run_notify_stage(
                    as_of_date=target_date,
                    eval_context=eval_context,
                )

            active_data_provider = str(eval_context["active_data_provider"])
            evaluated_count = int(eval_context["evaluated_count"])
            passed_tests_count = int(eval_context["passed_tests_count"])
            final_stage_count = int(eval_context["final_stage_count"])
            approved_signals = list(eval_context["approved_signals"])
            vetoed_signals = list(eval_context["vetoed_signals"])
            primary_signals_by_index = dict(eval_context["primary_signals_by_index"])
            total_opened_count = int(eval_context["total_opened_count"])
            total_closed_count = int(eval_context["total_closed_count"])
            updated_state = eval_context["state"]

            # -----------------------------------------------------------------
            # SLA Verification & Telemetry Summary
            # -----------------------------------------------------------------
            elapsed_sec = round(time.monotonic() - start_time, 2)
            if elapsed_sec > self.SLA_MAX_SECONDS:
                self.logger.warning(
                    f"SLA WARNING: Daily quant cycle elapsed {elapsed_sec:.2f}s, "
                    f"exceeding the {self.SLA_MAX_SECONDS:.1f}s (15-minute) ceiling!"
                )
            else:
                self.logger.info(
                    f"Daily quant cycle completed in {elapsed_sec:.2f}s "
                    f"(provider={active_data_provider}, evaluated={evaluated_count}, "
                    f"passed_gates={passed_tests_count}, final_approved={final_stage_count}, "
                    f"approved_signals={len(approved_signals)}, vetoed_signals={len(vetoed_signals)}, "
                    f"opened={total_opened_count}, closed={total_closed_count})."
                )

            return {
                "as_of_date": target_date,
                "elapsed_sec": elapsed_sec,
                "active_data_provider": active_data_provider,
                "active_indices": list(active_indices.keys()),
                "evaluated_count": evaluated_count,
                "passed_tests_count": passed_tests_count,
                "final_stage_count": final_stage_count,
                "primary_signals_count": sum(len(v) for v in primary_signals_by_index.values()),
                "approved_signals": approved_signals,
                "vetoed_signals": vetoed_signals,
                "tenant_reports": tenant_reports,
                "state": updated_state,
            }

        except Exception as exc:
            self.logger.exception(
                f"CRITICAL PIPELINE FAILURE during {current_stage} on {target_date}: {exc}"
            )
            self.notifier.dispatch_critical_alert(
                error_message=str(exc),
                stage=current_stage,
                as_of_date=target_date,
            )
            raise
        finally:
            self._release_pipeline_lock(lock_fh)

    def reset_portfolio_baseline_and_rearm_kill_switch(
        self,
        as_of_date: Optional[date] = None,
        initial_equity: float = 100_000.0,
    ) -> Dict[str, Any]:
        """
        Operator-Controlled Portfolio Baseline Reset & Kill-Switch Re-Arming:
        1. Clears all open positions and historical closed trade records across tenant portfolios.
        2. Restores cash_balance and total_equity to `initial_equity` ($100,000.00) with 0.0% heat.
        3. Re-arms `kill_switch_active = False` (ARMED_READY) across all user preference profiles
           and ensures core trading universes (`RUT_2000`, `SP_400`) are active.
        4. Atomically persists and syncs `virtual_portfolio.json`, `equity_curve.json`,
           `eod_telemetry.json`, and `eod_heartbeat.json` to `gs://$GCS_BUCKET_NAME/state/`,
           exports user-scoped F01 telemetry snapshots (`portfolio_state.json`, `positions_detail.json`,
           `audit_log.json`, `scan_rejections.json`, `preferences.json`), and triggers
           the Cloud Run `/api/internal/trigger-eod` cache invalidation webhook.
        """
        target_date: date = resolve_t0_date(as_of_date)
        effective_dry_run = self._is_effective_dry_run()
        lock_fh: Optional[IO[str]] = None

        self.logger.info(
            f"=== Starting Portfolio Baseline Reset & Kill-Switch Re-Arming "
            f"(target_date={target_date}, baseline_equity=${initial_equity:,.2f}, dry_run={effective_dry_run}) ==="
        )

        try:
            lock_fh = self._acquire_pipeline_lock()

            state = self.state_repo.load_state()
            if self.settings.index_registry_path.is_file():
                registry = load_index_registry(self.settings.index_registry_path)
            else:
                registry = dict(state.index_registry)

            rearmed_registry: Dict[str, IndexConfigSchema] = {}
            for idx_id, cfg in registry.items():
                should_activate = True if idx_id in ("RUT_2000", "SP_400") else cfg.is_active
                rearmed_registry[idx_id] = cfg.model_copy(update={"is_active": should_activate})

            active_index_ids = [
                idx_id for idx_id, cfg in rearmed_registry.items() if cfg.is_active
            ] or ["RUT_2000", "SP_400"]

            reset_portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}
            clean_equity = round(float(initial_equity), 2)
            for lens_id in STYLE_LENS_ORDER:
                policy = DEFAULT_STYLE_POLICIES[lens_id]
                lens_uuid = LENS_PORTFOLIO_IDS[lens_id]
                existing_lens = state.get_lens_portfolio(lens_id)
                owner_uid = (
                    existing_lens.user_id
                    if existing_lens is not None
                    else DEFAULT_ADMIN_USER_ID
                )
                lens_equity = round(
                    clean_equity * UNIFIED_SLEEVE_WEIGHTS.get(lens_id, 0.0), 2
                )
                reset_portfolios[lens_uuid] = VirtualPortfolioLedgerSchema(
                    portfolio_id=lens_uuid,
                    user_id=owner_uid,
                    portfolio_name=policy.display_name,
                    lens_id=lens_id,
                    as_of_date=target_date,
                    cash_balance=lens_equity,
                    total_equity=lens_equity,
                    max_portfolio_heat_pct=policy.max_portfolio_heat_fraction,
                    max_concurrent_positions=policy.max_open_positions,
                    max_position_notional_pct=policy.max_position_notional_pct,
                    subscribed_indices=active_index_ids,
                    open_positions={},
                    closed_trades_audit=[],
                )
            if state.tenant_portfolios:
                canonical_uuids = set(LENS_PORTFOLIO_IDS.values())
                for existing_ledger in state.tenant_portfolios.values():
                    if (
                        existing_ledger.portfolio_id not in canonical_uuids
                        and existing_ledger.lens_id not in STYLE_LENS_ORDER
                    ):
                        reset_portfolios[existing_ledger.portfolio_id] = (
                            VirtualPortfolioLedgerSchema(
                                portfolio_id=existing_ledger.portfolio_id,
                                user_id=existing_ledger.user_id,
                                portfolio_name=existing_ledger.portfolio_name,
                                lens_id=existing_ledger.lens_id,
                                as_of_date=target_date,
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
                schema_version=state.schema_version,
                last_updated_utc=datetime.now(timezone.utc),
                index_registry=rearmed_registry,
                tenant_portfolios=reset_portfolios,
            )

            if not effective_dry_run:
                self._persist_production_state_and_heartbeat(
                    state=reset_state,
                    target_date=target_date,
                )

                now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                reset_telemetry_payload: Dict[str, Any] = {
                    "last_successful_eod_timestamp": now_iso,
                    "last_updated_utc": now_iso,
                    "eod_status": "HEALTHY",
                    "kill_switch_status": "ARMED_READY",
                    "kill_switch_active": False,
                    "trading_date": target_date.isoformat(),
                    "last_trading_date_processed": target_date.isoformat(),
                    "run_type": HEARTBEAT_RUN_TYPE_BASELINE_RESET,
                    "current_portfolio_heat_pct": 0.0,
                    "portfolio_heat_pct": 0.0,
                    "open_positions_count": 0,
                    "total_equity": round(float(initial_equity), 2),
                    "cash_balance": round(float(initial_equity), 2),
                    "failure_reason": None,
                }
                reset_equity_curve_payload: List[Dict[str, Any]] = [
                    {
                        "date": target_date.isoformat(),
                        "portfolio_nav": round(float(initial_equity), 2),
                        "benchmark_iwm_norm": 100.0,
                        "benchmark_mdy_norm": 100.0,
                        "heat_pct": 0.0,
                    }
                ]
                virtual_portfolio_dict = json.loads(reset_state.model_dump_json())
                rocket_reset_equity = round(
                    clean_equity * UNIFIED_SLEEVE_WEIGHTS["rocket"], 2
                )
                virtual_portfolio_dict["rocket"] = {
                    "lens_id": "rocket",
                    "as_of_date": target_date.isoformat(),
                    "equity": rocket_reset_equity,
                    "cash": rocket_reset_equity,
                    "open_positions": {},
                    "open_positions_count": 0,
                    "exposure_state": "PILOT",
                    "satellite_weight": ROCKET_V3_SATELLITE_WEIGHT,
                    "params_version": ROCKET_V3_PARAMS_VERSION,
                    "closed_trades": [],
                    "pending_entries": [],
                    "cumulative_cash_yield_dollars": 0.0,
                }

                self._sync_canonical_state_to_gcs(
                    virtual_portfolio_payload=virtual_portfolio_dict,
                    equity_curve_payload=reset_equity_curve_payload,
                    telemetry_payload=reset_telemetry_payload,
                )

                storage_adapter = self.cloud_exporter.storage
                target_user_ids = (PRIMARY_SIRIX_USER_ID, "usr_sirix_pro", "usr_sirix_free")

                for uid in target_user_ids:
                    existing_prefs = load_user_guardrails(
                        user_id=uid,
                        local_data_dir=storage_adapter.local_data_dir,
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
                    storage_adapter.write_user_json(
                        uid,
                        "preferences.json",
                        rearmed_prefs.model_dump(mode="json"),
                    )

                for reset_ledger in reset_state.tenant_portfolios.values():
                    for uid in target_user_ids:
                        self.cloud_exporter.export_all(
                            ledger=reset_ledger,
                            user_id=uid,
                            approved_signals=[],
                            vetoed_signals=[],
                            as_of_date=target_date,
                            initial_equity=initial_equity,
                            lens_id=reset_ledger.lens_id,
                        )

                self.trigger_cloud_run_cache_invalidation()

                if self.notifier.is_configured:
                    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    chat_id = _extract_secret_str(getattr(self.settings, "telegram_chat_id", None))
                    reset_msg = (
                        f"🔄 <b>SIRIX PORTFOLIO BASELINE RESET &amp; RE-ARMED</b>\n"
                        f"━━━━━━━━━━━━━━━━━━\n"
                        f"<b>UTC Timestamp:</b> <code>{now_str}</code>\n"
                        f"<b>Settlement Date:</b> <code>{target_date.isoformat()}</code>\n"
                        f"<b>Total Equity:</b> <code>${initial_equity:,.2f}</code>\n"
                        f"<b>Cash Balance:</b> <code>${initial_equity:,.2f} (100.0%)</code>\n"
                        f"<b>Open Positions:</b> <code>0 (0.00% Heat)</code>\n"
                        f"<b>Kill-Switch Status:</b> <code>ARMED_READY</code>"
                    )
                    self.notifier._send_html_payload(chat_id=chat_id, text=reset_msg)

            self.logger.info(
                f"Portfolio Baseline Reset & Kill-Switch Re-Arming completed "
                f"(equity=${initial_equity:,.2f}, open_positions=0, heat=0.0%, kill_switch=ARMED_READY)."
            )
            return {
                "as_of_date": target_date,
                "total_equity": round(float(initial_equity), 2),
                "cash_balance": round(float(initial_equity), 2),
                "open_positions_count": 0,
                "portfolio_heat_pct": 0.0,
                "kill_switch_status": "ARMED_READY",
                "kill_switch_active": False,
                "state": reset_state,
            }
        finally:
            self._release_pipeline_lock(lock_fh)


# =============================================================================
# 4. CLI ENTRYPOINT
# =============================================================================

RESET_CONFIRMATION_PHRASE = "RESET_PORTFOLIO_100K"


def parse_cli_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Swing Quant Engine - Autonomous Headless Daily Execution Worker"
    )
    parser.add_argument(
        "--mode",
        choices=["daily", "eod", "sandbox", "reset"],
        default="daily",
        help="Execution mode: 'eod'/'daily' production worker, 'sandbox' harness, or 'reset' baseline reset.",
    )
    parser.add_argument(
        "--stage",
        choices=["all", "universe", "ingest", "evaluate", "notify"],
        default="all",
        help=(
            "Modular execution stage: 'all' runs full pipeline sequentially, or run an isolated stage "
            "('universe', 'ingest', 'evaluate', 'notify')."
        ),
    )
    parser.add_argument(
        "--reset-portfolio",
        action="store_true",
        help="Execute operator-controlled $100,000.00 portfolio baseline reset and re-arm kill-switch.",
    )
    parser.add_argument(
        "--confirm-reset",
        type=str,
        default=None,
        help=f"Explicit operator confirmation token ('{RESET_CONFIRMATION_PHRASE}') required for portfolio reset.",
    )
    parser.add_argument(
        "--date",
        "--as-of-date",
        dest="date",
        type=str,
        default=None,
        help="Optional ISO YYYY-MM-DD target EOD date override for deterministic replays.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Execute pipeline in dry-run mode without mutating persistent production state.",
    )
    parser.add_argument(
        "--force-run",
        action="store_true",
        help="Bypass the NYSE Market Calendar Gate to allow weekend or holiday runs.",
    )
    parser.add_argument(
        "--check-market-calendar",
        action="store_true",
        help="Evaluate NYSE market calendar gate, emit GITHUB_OUTPUT is_trading_day, and exit cleanly.",
    )
    parser.add_argument(
        "--retry-attempts",
        type=int,
        default=3,
        help="Maximum T_0 settlement completeness retry attempts when coverage < 98%%.",
    )
    parser.add_argument(
        "--retry-backoff-sec",
        type=int,
        default=600,
        help="Backoff sleep duration in seconds between T_0 settlement completeness retries.",
    )
    parser.add_argument(
        "--notify-failure",
        action="store_true",
        help="Dispatch high-priority CRITICAL EOD PIPELINE FAILURE alert via TelegramNotifier.",
    )
    parser.add_argument(
        "--run-url",
        type=str,
        default=None,
        help="GitHub Actions workflow run URL included in critical failure alerts.",
    )
    parser.add_argument(
        "--failed-stage",
        type=str,
        default=None,
        help="Optional failed pipeline stage description for failure alert context.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_cli_args(argv)
    base_settings = get_settings()

    env_dry_run = os.getenv("DRY_RUN", "").strip().lower() == "true"
    effective_dry_run = bool(args.dry_run) or env_dry_run or bool(base_settings.dry_run)

    if effective_dry_run != base_settings.dry_run:
        settings = base_settings.model_copy(update={"dry_run": effective_dry_run})
    else:
        settings = base_settings

    configure_logging(
        settings.log_level,
        explicit_secrets=settings.get_explicit_secrets(),
    )
    logger = logging.getLogger("SwingQuantEngine.Orchestrator")

    raw_date_arg = (args.date or "").strip()
    explicit_date: Optional[date] = date.fromisoformat(raw_date_arg) if raw_date_arg else None
    is_eod_flow = args.check_market_calendar or not (
        args.notify_failure or args.mode in ("reset", "sandbox") or args.reset_portfolio
    )
    # EOD flow resolves BIZDATE via the delayed-cron-aware resolver; reset / alert / sandbox
    # keep the canonical NY calendar date (resolve_t0_date) and are never rolled back.
    target_date: Optional[date] = (
        explicit_date
        if explicit_date is not None
        else (resolve_scheduled_eod_date() if is_eod_flow else None)
    )
    cli_force_override: Optional[bool] = True if args.force_run else None

    if args.check_market_calendar:
        return evaluate_market_calendar_gate(
            target_date=target_date,
            force_run=cli_force_override,
        )

    if args.notify_failure:
        return dispatch_cli_failure_alert(
            settings=settings,
            run_url=args.run_url,
            failed_stage=args.failed_stage,
            as_of_date=target_date,
        )

    if args.mode == "reset" or args.reset_portfolio:
        confirm_token = (
            args.confirm_reset or os.getenv("CONFIRM_RESET", "")
        ).strip()
        if confirm_token != RESET_CONFIRMATION_PHRASE:
            logger.error(
                f"PORTFOLIO_RESET_ABORTED: Missing or invalid confirmation phrase. "
                f"Pass --confirm-reset {RESET_CONFIRMATION_PHRASE} to authorize baseline reset."
            )
            return 1
        orchestrator = QuantPipelineOrchestrator(settings=settings)
        orchestrator.reset_portfolio_baseline_and_rearm_kill_switch(
            as_of_date=target_date,
            initial_equity=100_000.0,
        )
        return 0

    if args.mode == "sandbox":
        try:
            from src.sandbox_runner import SandboxDryRunHarness
        except ImportError:
            from sandbox_runner import SandboxDryRunHarness  # type: ignore[no-redef]

        harness = SandboxDryRunHarness()
        return 0 if harness.run() else 1

    is_trading_day, eval_date, status_note = check_nyse_gate_status(
        target_date=target_date,
        force_run=cli_force_override,
    )
    if not is_trading_day:
        logger.info(
            f"[Stage 2: PREFLIGHT_VERIFICATION] SKIPPED_MARKET_CLOSED "
            f"(ny_date={eval_date.isoformat()}, reason={status_note}, "
            f"dry_run={effective_dry_run}, is_trading_day=false)."
        )
        return 0

    if (
        not effective_dry_run
        and not args.force_run
        and args.stage in ("all", "evaluate")
        and is_eod_already_processed(eval_date)
    ):
        logger.info(
            f"[Stage 2: PREFLIGHT_VERIFICATION] SKIPPED_ALREADY_PROCESSED "
            f"(ny_date={eval_date.isoformat()}, reason=EOD_BUSINESS_DATE_ALREADY_SETTLED, "
            f"dry_run={effective_dry_run})."
        )
        return 0

    orchestrator = QuantPipelineOrchestrator(settings=settings)
    orchestrator.run_stage(
        stage=args.stage,
        as_of_date=eval_date,
        retry_attempts=args.retry_attempts,
        retry_backoff_sec=args.retry_backoff_sec,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

