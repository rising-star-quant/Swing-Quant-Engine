from __future__ import annotations

from datetime import date, datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union
from unittest.mock import MagicMock, patch
from uuid import UUID

import httpx
import pandas as pd
import pytest
import requests

from src.config import EngineSettings, SystemSettings
from src.data_ingestion import (
    AlpacaCompositeMarketDataAdapter,
    AlpacaDataProvider,
    BaseMarketDataProvider,
    CompositeMarketDataProvider,
    SmartSlidingWindowOrchestrator,
    YFinanceDataProvider,
    build_composite_market_data_provider,
    build_market_data_provider,
)
from src.main import QuantPipelineOrchestrator, main, parse_cli_args
from src.notifier import (
    TelegramDispatchService,
    TelegramHTMLFormatter,
    TenantDailyReportPayload,
)
from src.schemas import (
    IndexConfigSchema,
    IndexTier,
    MultiTenantStateStoreSchema,
    TripleBarrierPositionSchema,
    VirtualPortfolioLedgerSchema,
)
from src.storage import (
    AtomicStateRepository,
    DEFAULT_ADMIN_PORTFOLIO_ID,
    DEFAULT_ADMIN_USER_ID,
    MarketDataRepository,
    PortfolioStateRepository,
)


def _make_mock_response(
    status_code: int,
    payload: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None,
    text: str = "",
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = payload if payload is not None else {}
    return resp


def _make_multiindex_ohlcv(
    ticker: str,
    dates: List[date],
    closes: List[float],
    splits: Optional[List[float]] = None,
    dividends: Optional[List[float]] = None,
) -> pd.DataFrame:
    rows: List[Dict[str, Any]] = []
    for idx, (dt_val, close_val) in enumerate(zip(dates, closes)):
        split_val = splits[idx] if splits is not None else 0.0
        div_val = dividends[idx] if dividends is not None else 0.0
        rows.append(
            {
                "date": pd.Timestamp(dt_val),
                "ticker": ticker,
                "open": float(close_val * 0.995),
                "high": float(close_val * 1.01),
                "low": float(close_val * 0.99),
                "close": float(close_val),
                "volume": 1_250_000.0,
                "dividends": float(div_val),
                "splits": float(split_val),
            }
        )
    return (
        pd.DataFrame.from_records(rows)
        .set_index(["date", "ticker"])
        .loc[:, ["open", "high", "low", "close", "volume", "dividends", "splits"]]
        .sort_index()
    )


def _make_sample_ledger(
    portfolio_name: str = "Primary Swing Shadow Portfolio",
    as_of_date: date = date(2026, 11, 24),
    open_positions: Optional[Dict[str, TripleBarrierPositionSchema]] = None,
) -> VirtualPortfolioLedgerSchema:
    return VirtualPortfolioLedgerSchema(
        portfolio_id=DEFAULT_ADMIN_PORTFOLIO_ID,
        user_id=DEFAULT_ADMIN_USER_ID,
        portfolio_name=portfolio_name,
        as_of_date=as_of_date,
        cash_balance=100_000.0,
        total_equity=100_000.0,
        max_portfolio_heat_pct=0.06,
        max_concurrent_positions=10,
        subscribed_indices=["RUT_2000"],
        open_positions=open_positions or {},
        closed_trades_audit=[],
    )


def _make_state_store(
    index_id: str = "RUT_2000",
    benchmark: str = "IWM",
    with_default_portfolio: bool = False,
) -> MultiTenantStateStoreSchema:
    portfolios: Dict[UUID, VirtualPortfolioLedgerSchema] = {}
    if with_default_portfolio:
        ledger = _make_sample_ledger()
        portfolios[ledger.portfolio_id] = ledger
    return MultiTenantStateStoreSchema(
        last_updated_utc=datetime(2026, 11, 24, 21, 0, tzinfo=timezone.utc),
        index_registry={
            index_id: IndexConfigSchema(
                index_id=index_id,
                display_name="Russell 2000 Small-Cap",
                benchmark_ticker=benchmark,
                tier=IndexTier.SMALL_CAP,
                is_active=True,
                k_stop_atr=2.0,
                k_profit_atr=4.5,
            )
        },
        tenant_portfolios=portfolios,
    )


class _StubMarketDataProvider(BaseMarketDataProvider):
    def __init__(
        self,
        name: str,
        frames: Optional[pd.DataFrame] = None,
        constituents: Optional[List[str]] = None,
        error: Optional[Exception] = None,
        universe_tiers: Optional[Dict[str, List[str]]] = None,
    ) -> None:
        self.provider_name = name
        self._frames = frames if frames is not None else pd.DataFrame()
        self._constituents = constituents if constituents is not None else ["AAPL", "BRK-B"]
        self._error = error
        self._universe_tiers = universe_tiers
        self.calls: List[tuple[List[str], date, date]] = []

    def discover_liquid_universe(
        self,
        excluded_tickers: Optional[Set[str]] = None,
        min_price: float = 5.0,
        min_dollar_vol: Optional[float] = None,
    ) -> Dict[str, List[str]]:
        if self._error is not None:
            raise self._error
        if self._universe_tiers is not None:
            excluded_norm = {
                t.strip().upper().replace(".", "-").replace("/", "-")
                for t in (excluded_tickers or set())
                if isinstance(t, str) and t.strip()
            }
            return {
                tier_id: [sym for sym in syms if sym not in excluded_norm]
                for tier_id, syms in self._universe_tiers.items()
            }
        return super().discover_liquid_universe(
            excluded_tickers=excluded_tickers,
            min_price=min_price,
            min_dollar_vol=min_dollar_vol,
        )

    def fetch_ohlcv_batch(
        self,
        tickers: List[str],
        start_date: date,
        end_date_inclusive: date,
    ) -> pd.DataFrame:
        self.calls.append((list(tickers), start_date, end_date_inclusive))
        if self._error is not None:
            raise self._error
        return self._frames.copy()

    def fetch_index_constituents(self, index_id: str) -> List[str]:
        if self._universe_tiers is not None and index_id in self._universe_tiers:
            return list(self._universe_tiers[index_id])
        return list(self._constituents)


class _InMemoryMarketRepo(MarketDataRepository):
    def __init__(self) -> None:
        self._store: Dict[str, pd.DataFrame] = {}

    def save_ohlcv(self, ticker: str, df: pd.DataFrame) -> None:
        self._store[ticker.upper()] = df.copy()

    def load_ohlcv(
        self,
        ticker: str,
        lookback_days: Optional[int] = None,
        max_bars: Optional[int] = None,
        as_of_date: Optional[date] = None,
    ) -> Optional[pd.DataFrame]:
        df = self._store.get(ticker.upper())
        if df is None:
            return None
        working = df.copy()
        if as_of_date is not None and isinstance(working.index, pd.DatetimeIndex):
            working = working.loc[working.index <= pd.Timestamp(as_of_date).normalize()]
        effective_limit = max_bars if max_bars is not None else lookback_days
        return working.tail(effective_limit).copy() if effective_limit else working.copy()

    def get_latest_cached_date(self, ticker: str) -> Optional[date]:
        df = self._store.get(ticker.upper())
        if df is None or df.empty:
            return None
        return df.index[-1].date()

    def purge_ticker_history(self, ticker: str) -> None:
        self._store.pop(ticker.upper(), None)


class _RecordingStateRepo(PortfolioStateRepository):
    def __init__(self, initial_state: MultiTenantStateStoreSchema, event_log: List[str]) -> None:
        self._state = initial_state
        self._event_log = event_log
        self.saved_states: List[MultiTenantStateStoreSchema] = []

    def load_state(self) -> MultiTenantStateStoreSchema:
        return self._state

    def save_state(self, state: MultiTenantStateStoreSchema) -> None:
        self._event_log.append("state_saved")
        self._state = state
        self.saved_states.append(state)

    def save_eod_heartbeat(
        self,
        state: MultiTenantStateStoreSchema,
        trading_date: date,
        eod_status: str = "HEALTHY",
    ) -> Dict[str, Any]:
        self._event_log.append("heartbeat_saved")
        return {
            "trading_date": trading_date.isoformat(),
            "eod_status": eod_status,
            "current_portfolio_heat_pct": 0.0,
            "open_positions_count": 0,
            "total_equity": 100_000.0,
        }


# =============================================================================
# 1. ALPACA DATA PROVIDER TESTS (SYMBOL NORMALIZATION, PAGINATION, BACKOFF)
# =============================================================================


def test_alpaca_provider_requires_credentials_and_valid_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
    monkeypatch.delenv("ALPACA_DATA_FEED", raising=False)

    with pytest.raises(ValueError, match="ALPACA_API_KEY and ALPACA_SECRET_KEY"):
        AlpacaDataProvider()

    with pytest.raises(ValueError, match="Invalid Alpaca data feed"):
        AlpacaDataProvider(
            api_key="PKTEST00000000000000",
            secret_key="secret_value_for_test_only",
            feed="invalid_tier",
        )


def test_alpaca_provider_reads_secret_str_from_settings_and_sets_headers(tmp_path: Path) -> None:
    settings = SystemSettings(
        base_dir=tmp_path,
        alpaca_api_key="PKTEST1234567890ABCD",
        alpaca_secret_key="test_secret_key_for_alpaca_headers",
        alpaca_data_feed="sip",
    )
    provider = AlpacaDataProvider(settings=settings)

    assert provider.provider_name == "alpaca"
    assert provider.feed == "sip"
    assert provider.session.headers["APCA-API-KEY-ID"] == "PKTEST1234567890ABCD"
    assert provider.session.headers["APCA-API-SECRET-KEY"] == "test_secret_key_for_alpaca_headers"


def test_alpaca_symbol_normalization_roundtrip_and_ny_date_pit_guard() -> None:
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD",
        secret_key="test_secret_key_for_alpaca_bars",
        feed="iex",
    )

    assert AlpacaDataProvider._to_alpaca_symbol("BRK-B") == "BRK.B"
    assert AlpacaDataProvider._to_alpaca_symbol("bf-b") == "BF.B"
    assert AlpacaDataProvider._to_alpaca_symbol("$MOG-A") == "MOG.A"
    assert AlpacaDataProvider._to_canonical_symbol("BRK.B") == "BRK-B"
    assert AlpacaDataProvider._to_canonical_symbol("BF.B") == "BF-B"
    assert AlpacaDataProvider._to_canonical_symbol("MOG.A") == "MOG-A"

    captured_params: List[Dict[str, Any]] = []

    def _fake_get(url: str, params: Dict[str, Any], timeout: float) -> MagicMock:
        assert url == AlpacaDataProvider.BASE_URL
        captured_params.append(dict(params))
        return _make_mock_response(
            200,
            payload={
                "bars": {
                    "BRK.B": [
                        # 04:00Z on Nov 25 is 23:00 EST on Nov 24 in America/New_York
                        {
                            "t": "2026-11-25T04:00:00Z",
                            "o": 450.0,
                            "h": 455.0,
                            "l": 448.0,
                            "c": 452.5,
                            "v": 1000000,
                        },
                        # Duplicate bar for same NY trading date -> keep="last"
                        {
                            "t": "2026-11-25T04:30:00Z",
                            "o": 450.5,
                            "h": 456.0,
                            "l": 449.0,
                            "c": 453.0,
                            "v": 1100000,
                        },
                        # Future bar beyond end_date_inclusive -> dropped by PiT barrier
                        {
                            "t": "2026-11-25T21:00:00Z",
                            "o": 460.0,
                            "h": 465.0,
                            "l": 458.0,
                            "c": 462.0,
                            "v": 900000,
                        },
                    ],
                    "BF.B": [
                        {
                            "t": "2026-11-24T05:00:00Z",
                            "o": 41.0,
                            "h": 42.0,
                            "l": 40.5,
                            "c": 41.5,
                            "v": 500000,
                        },
                        # Bar with NaN close -> dropped
                        {
                            "t": "2026-11-23T05:00:00Z",
                            "o": 40.0,
                            "h": 41.0,
                            "l": 39.5,
                            "c": None,
                            "v": 400000,
                        },
                    ],
                },
                "next_page_token": None,
            },
        )

    with patch.object(provider.session, "get", side_effect=_fake_get):
        df = provider.fetch_ohlcv_batch(
            tickers=["BRK-B", "BF-B"],
            start_date=date(2026, 11, 23),
            end_date_inclusive=date(2026, 11, 24),
        )

    assert len(captured_params) == 1
    req = captured_params[0]
    assert req["symbols"] == "BF.B,BRK.B"
    assert req["timeframe"] == "1Day"
    assert req["adjustment"] == "all"
    assert req["feed"] == "iex"
    assert req["limit"] == 10000

    assert list(df.index.names) == ["date", "ticker"]
    assert list(df.columns) == ["open", "high", "low", "close", "volume", "dividends", "splits"]
    assert df.index.is_monotonic_increasing
    assert set(df.index.get_level_values("ticker")) == {"BRK-B", "BF-B"}
    assert (pd.Timestamp("2026-11-24"), "BRK-B") in df.index
    assert (pd.Timestamp("2026-11-24"), "BF-B") in df.index
    assert (pd.Timestamp("2026-11-25"), "BRK-B") not in df.index
    assert (pd.Timestamp("2026-11-23"), "BF-B") not in df.index
    assert df.loc[(pd.Timestamp("2026-11-24"), "BRK-B"), "close"] == pytest.approx(453.0)
    assert df.loc[(pd.Timestamp("2026-11-24"), "BRK-B"), "dividends"] == 0.0
    assert df.loc[(pd.Timestamp("2026-11-24"), "BRK-B"), "splits"] == 0.0


def test_alpaca_multipage_cursor_pagination_and_200_symbol_chunking() -> None:
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD",
        secret_key="test_secret_key_for_pagination",
        feed="sip",
        chunk_size=200,
    )
    tickers = [f"SYM{i:03d}" for i in range(205)]
    request_log: List[Dict[str, Any]] = []

    def _fake_get(url: str, params: Dict[str, Any], timeout: float) -> MagicMock:
        request_log.append(dict(params))
        syms = params["symbols"].split(",")
        if len(syms) == 200 and "page_token" not in params:
            return _make_mock_response(
                200,
                payload={
                    "bars": {
                        syms[0]: [
                            {
                                "t": "2026-11-24T05:00:00Z",
                                "o": 10.0,
                                "h": 11.0,
                                "l": 9.5,
                                "c": 10.5,
                                "v": 1000,
                            }
                        ]
                    },
                    "next_page_token": "cursor_page_2",
                },
            )
        if params.get("page_token") == "cursor_page_2":
            return _make_mock_response(
                200,
                payload={
                    "bars": {
                        syms[100]: [
                            {
                                "t": "2026-11-24T05:00:00Z",
                                "o": 15.0,
                                "h": 16.0,
                                "l": 14.5,
                                "c": 15.5,
                                "v": 1500,
                            }
                        ]
                    },
                    "next_page_token": "cursor_page_3",
                },
            )
        if params.get("page_token") == "cursor_page_3":
            return _make_mock_response(
                200,
                payload={
                    "bars": {
                        syms[-1]: [
                            {
                                "t": "2026-11-24T05:00:00Z",
                                "o": 20.0,
                                "h": 21.0,
                                "l": 19.5,
                                "c": 20.5,
                                "v": 2000,
                            }
                        ]
                    },
                    "next_page_token": None,
                },
            )
        return _make_mock_response(
            200,
            payload={
                "bars": {
                    syms[0]: [
                        {
                            "t": "2026-11-24T05:00:00Z",
                            "o": 30.0,
                            "h": 31.0,
                            "l": 29.5,
                            "c": 30.5,
                            "v": 3000,
                        }
                    ]
                },
            },
        )

    with (
        patch.object(provider.session, "get", side_effect=_fake_get),
        patch("src.data_ingestion.time.sleep", return_value=None),
    ):
        df = provider.fetch_ohlcv_batch(
            tickers=tickers,
            start_date=date(2026, 11, 24),
            end_date_inclusive=date(2026, 11, 24),
        )

    assert len(request_log) == 4
    assert len(request_log[0]["symbols"].split(",")) == 200
    assert "page_token" not in request_log[0]
    assert request_log[1].get("page_token") == "cursor_page_2"
    assert request_log[2].get("page_token") == "cursor_page_3"
    assert len(request_log[3]["symbols"].split(",")) == 5
    assert request_log[0]["feed"] == "sip"
    assert set(df.index.get_level_values("ticker")) == {"SYM000", "SYM100", "SYM199", "SYM200"}


def test_alpaca_backoff_retries_429_and_5xx_and_raises_permission_error_on_401_403() -> None:
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD",
        secret_key="test_secret_key_for_backoff",
        max_retries=4,
        base_backoff_sec=0.01,
    )

    transient_sequence = [
        _make_mock_response(429, text="rate limited"),
        _make_mock_response(503, text="upstream busy"),
        _make_mock_response(
            200,
            payload={
                "bars": {
                    "AAPL": [
                        {
                            "t": "2026-11-24T05:00:00Z",
                            "o": 220.0,
                            "h": 225.0,
                            "l": 219.0,
                            "c": 224.0,
                            "v": 5000000,
                        }
                    ]
                },
                "next_page_token": None,
            },
        ),
    ]

    with (
        patch.object(provider.session, "get", side_effect=transient_sequence) as mock_get,
        patch("src.data_ingestion.time.sleep", return_value=None) as mock_sleep,
    ):
        df = provider.fetch_ohlcv_batch(["AAPL"], date(2026, 11, 24), date(2026, 11, 24))

    assert mock_get.call_count == 3
    assert mock_sleep.call_count == 2
    assert df.loc[(pd.Timestamp("2026-11-24"), "AAPL"), "close"] == pytest.approx(224.0)

    for auth_status in (401, 403):
        with (
            patch.object(
                provider.session,
                "get",
                return_value=_make_mock_response(auth_status, text="unauthorized"),
            ) as auth_get,
            pytest.raises(PermissionError, match=str(auth_status)),
        ):
            provider.fetch_ohlcv_batch(["AAPL"], date(2026, 11, 24), date(2026, 11, 24))
        assert auth_get.call_count == 1


# =============================================================================
# 2. COMPOSITE MARKET DATA PROVIDER FAILOVER & FACTORY TESTS (ZERO NETWORK)
# =============================================================================


def test_composite_provider_routes_primary_and_fails_over_cleanly(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    d0 = date(2026, 11, 24)
    alpaca_df = _make_multiindex_ohlcv("AAPL", [d0], [225.0])
    yf_df = _make_multiindex_ohlcv("AAPL", [d0], [224.5])

    # 1. Healthy primary -> stays on alpaca
    primary_ok = _StubMarketDataProvider("alpaca", frames=alpaca_df)
    fallback_ok = _StubMarketDataProvider("yfinance", frames=yf_df, constituents=["GKOS", "MOG-A"])
    comp = CompositeMarketDataProvider(primary=primary_ok, fallback=fallback_ok)

    out = comp.fetch_ohlcv_batch(["AAPL"], d0, d0)
    assert comp.active_provider_name == "alpaca"
    assert out.loc[(pd.Timestamp(d0), "AAPL"), "close"] == pytest.approx(225.0)
    assert len(fallback_ok.calls) == 0

    # Constituent delegation routes cleanly through fallback
    assert comp.fetch_index_constituents("RUT_2000") == ["GKOS", "MOG-A"]

    # 2. Primary is None (missing credentials) -> routes straight to yfinance
    comp_no_primary = CompositeMarketDataProvider(primary=None, fallback=fallback_ok)
    out_no_primary = comp_no_primary.fetch_ohlcv_batch(["AAPL"], d0, d0)
    assert comp_no_primary.active_provider_name == "yfinance"
    assert out_no_primary.loc[(pd.Timestamp(d0), "AAPL"), "close"] == pytest.approx(224.5)

    di_logger = logging.getLogger("SwingQuantEngine.DataIngestion")
    di_logger.addHandler(caplog.handler)
    try:
        # 3. Primary raises PermissionError -> logs error and fails over to yfinance
        primary_err = _StubMarketDataProvider("alpaca", error=PermissionError("401 invalid key"))
        fallback_err = _StubMarketDataProvider("yfinance", frames=yf_df)
        comp_err = CompositeMarketDataProvider(primary=primary_err, fallback=fallback_err)

        with caplog.at_level(logging.ERROR, logger="SwingQuantEngine.DataIngestion"):
            out_err = comp_err.fetch_ohlcv_batch(["AAPL"], d0, d0)
        assert comp_err.active_provider_name == "yfinance"
        assert out_err.loc[(pd.Timestamp(d0), "AAPL"), "close"] == pytest.approx(224.5)
        assert "Falling over to yfinance" in caplog.text
        caplog.clear()

        # 4. Primary returns empty DataFrame -> logs warning and fails over to yfinance
        primary_empty = _StubMarketDataProvider("alpaca", frames=pd.DataFrame())
        fallback_empty = _StubMarketDataProvider("yfinance", frames=yf_df)
        comp_empty = CompositeMarketDataProvider(primary=primary_empty, fallback=fallback_empty)

        with caplog.at_level(logging.WARNING, logger="SwingQuantEngine.DataIngestion"):
            out_empty = comp_empty.fetch_ohlcv_batch(["AAPL"], d0, d0)
        assert comp_empty.active_provider_name == "yfinance"
        assert out_empty.loc[(pd.Timestamp(d0), "AAPL"), "close"] == pytest.approx(224.5)
        assert "failing over to fallback provider (yfinance)" in caplog.text.lower()
    finally:
        di_logger.removeHandler(caplog.handler)
    
def test_factory_builders_respect_alpaca_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)

    settings_no_creds = SystemSettings(base_dir=tmp_path)
    comp_no_creds = build_composite_market_data_provider(settings=settings_no_creds)
    assert comp_no_creds.primary is None
    assert isinstance(comp_no_creds.fallback, YFinanceDataProvider)
    assert comp_no_creds.active_provider_name == "yfinance"

    adapter_no_creds = build_market_data_provider(settings=settings_no_creds)
    assert isinstance(adapter_no_creds, AlpacaCompositeMarketDataAdapter)
    assert adapter_no_creds.active_provider_name == "yfinance"

    settings_with_creds = SystemSettings(
        base_dir=tmp_path,
        alpaca_api_key="PKTEST1234567890ABCD",
        alpaca_secret_key="secret_for_factory_test",
        alpaca_data_feed="iex",
    )
    comp_with_creds = build_composite_market_data_provider(settings=settings_with_creds)
    assert isinstance(comp_with_creds.primary, AlpacaDataProvider)
    assert comp_with_creds.active_provider_name == "alpaca"

    adapter = build_market_data_provider(settings=settings_with_creds)
    assert isinstance(adapter, AlpacaCompositeMarketDataAdapter)
    assert adapter.active_provider_name == "alpaca"


# =============================================================================
# 3. TELEGRAM PROVIDER BADGE, ESCAPING, CHUNKING & ORCHESTRATOR WIRING TESTS
# =============================================================================


def test_telegram_dispatch_service_renders_escaped_provider_badges_and_chunks() -> None:
    engine_settings = EngineSettings(
        quant_env="test",
        alpaca_data_feed="sip",
        telegram_bot_token="123456789:TEST_BOT_TOKEN_0123456789ABCDEFGH123",
        telegram_chat_id="-100999888777",
    )
    service = TelegramDispatchService(settings=engine_settings)
    ledger = _make_sample_ledger(portfolio_name="Alpha <Quant> & Swing")

    html_sip = service.format_daily_portfolio_report_html(
        portfolio=ledger,
        opened_positions=[],
        closed_trades=[],
        approved_signals=[],
        as_of_date=date(2026, 11, 24),
        dry_run=False,
        active_data_provider="alpaca",
    )
    assert "Alpha &lt;Quant&gt; &amp; Swing" in html_sip
    assert "<b>Data Feed:</b> <code>ALPACA (SIP)</code>" in html_sip

    html_iex = service.format_daily_portfolio_report_html(
        portfolio=ledger,
        opened_positions=[],
        closed_trades=[],
        approved_signals=[],
        as_of_date=date(2026, 11, 24),
        dry_run=True,
        active_data_provider="alpaca",
        alpaca_data_feed="iex",
    )
    assert "<b>Data Feed:</b> <code>ALPACA (IEX)</code>" in html_iex

    html_fallback = service.format_daily_portfolio_report_html(
        portfolio=ledger,
        opened_positions=[],
        closed_trades=[],
        approved_signals=[],
        as_of_date=date(2026, 11, 24),
        dry_run=False,
        active_data_provider="yfinance",
    )
    assert "<b>Data Feed:</b> <code>YFINANCE (FALLBACK)</code>" in html_fallback

    # Verify parse_mode="HTML" and line-aware chunking with zero network calls
    sent_payloads: List[Dict[str, Any]] = []

    def _fake_httpx_post(self_client: Any, url: str, json: Dict[str, Any]) -> MagicMock:
        sent_payloads.append(dict(json))
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.text = '{"ok": true}'
        return resp

    service.MAX_MESSAGE_LENGTH = 260
    with patch.object(httpx.Client, "post", new=_fake_httpx_post):
        ok = service.dispatch_tenant_daily_report(
            portfolio=ledger,
            opened_positions=[],
            closed_trades=[],
            approved_signals=[],
            as_of_date=date(2026, 11, 24),
            dry_run=False,
            active_data_provider="alpaca",
        )

    assert ok is True
    assert len(sent_payloads) > 1
    assert all(p["parse_mode"] == "HTML" for p in sent_payloads)
    assert "Alpha &lt;Quant&gt; &amp; Swing" in sent_payloads[0]["text"]
    combined_text = "\n".join(p["text"] for p in sent_payloads)
    assert "ALPACA (SIP)" in combined_text
    assert all("[Part " in p["text"] for p in sent_payloads)


def test_orchestrator_commits_state_before_nonblocking_telegram_and_propagates_failover_badge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DRY_RUN", "false")

    d0 = date(2026, 11, 24)
    dates = [date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23), d0]
    fallback_frames = pd.concat(
        [
            _make_multiindex_ohlcv("IWM", dates, [200.0, 201.0, 202.0, 203.0, 204.0]),
            _make_multiindex_ohlcv("BRK-B", dates, [450.0, 451.0, 452.0, 453.0, 454.0]),
        ],
        axis=0,
    ).sort_index()

    # Primary Alpaca fails -> Composite automatically fails over to yfinance
    test_universe_tiers = {"SP_400": ["AAPL"], "RUT_2000": ["BRK-B"]}
    primary_failing = _StubMarketDataProvider("alpaca", error=RuntimeError("Simulated Alpaca 503"))
    fallback_healthy = _StubMarketDataProvider(
        "yfinance",
        frames=fallback_frames,
        constituents=["BRK-B"],
        universe_tiers=test_universe_tiers,
    )
    composite = CompositeMarketDataProvider(primary=primary_failing, fallback=fallback_healthy)

    # Seed isolated active_universe.json inside tmp_path so DataIngestionPipeline never
    # falls through to a repository-level data/cache/active_universe.json file.
    sandbox_cache_dir = tmp_path / "data" / "cache"
    sandbox_cache_dir.mkdir(parents=True, exist_ok=True)
    (sandbox_cache_dir / "active_universe.json").write_text(
        json.dumps(test_universe_tiers, indent=2),
        encoding="utf-8",
    )

    settings = SystemSettings(
        base_dir=tmp_path,
        environment="sandbox",
        dry_run=False,
        index_registry_path=tmp_path / "missing_registry.json",
        virtual_portfolio_path=tmp_path / "virtual_portfolio.json",
        parquet_data_dir=tmp_path / "parquet",
        alpaca_api_key="PKTEST1234567890ABCD",
        alpaca_secret_key="test_secret_orchestrator",
        alpaca_data_feed="iex",
        telegram_bot_token="123456789:TEST_BOT_TOKEN_0123456789ABCDEFGH123",
        telegram_chat_id="-100111222333",
    )

    event_log: List[str] = []
    saved_states: List[MultiTenantStateStoreSchema] = []

    state_repo = AtomicStateRepository(settings=settings)
    state_repo.save_state(_make_state_store(with_default_portfolio=True))

    orig_save_state = state_repo.save_state
    orig_save_eod_heartbeat = state_repo.save_eod_heartbeat

    def _spy_save_state(state: MultiTenantStateStoreSchema) -> None:
        event_log.append("state_saved")
        saved_states.append(state)
        orig_save_state(state)

    def _spy_save_eod_heartbeat(
        state: MultiTenantStateStoreSchema,
        trading_date: date,
        eod_status: str = "HEALTHY",
        active_data_provider: Optional[str] = None,
        alpaca_data_feed: Optional[str] = None,
    ) -> Dict[str, Any]:
        event_log.append("heartbeat_saved")
        return orig_save_eod_heartbeat(
            state=state,
            trading_date=trading_date,
            eod_status=eod_status,
            active_data_provider=active_data_provider,
            alpaca_data_feed=alpaca_data_feed,
        )

    monkeypatch.setattr(state_repo, "save_state", _spy_save_state)
    monkeypatch.setattr(state_repo, "save_eod_heartbeat", _spy_save_eod_heartbeat)

    market_repo = _InMemoryMarketRepo()

    yf_delegate = MagicMock()
    yf_delegate.fetch_index_constituents.return_value = ["BRK-B"]
    yf_delegate.fetch_current_quotes_spread_proxy.return_value = {"BRK-B": 0.001}
    adapter = AlpacaCompositeMarketDataAdapter(
        settings=settings,
        composite_provider=composite,
        yfinance_provider=yf_delegate,
    )

    dispatched_payloads: List[TenantDailyReportPayload] = []
    notifier = TelegramDispatchService(settings=settings)

    def _recording_dispatch(
        payload: TenantDailyReportPayload,
        tenant_chat_id_override: Optional[str] = None,
    ) -> bool:
        event_log.append("telegram_dispatched")
        dispatched_payloads.append(payload)
        # Simulate an unexpected Telegram outage to prove non-blocking zero-override isolation
        raise RuntimeError("Simulated Telegram outage after state commit")

    orchestrator = QuantPipelineOrchestrator(
        settings=settings,
        provider=adapter,
        market_repo=market_repo,
        state_repo=state_repo,
        notifier=notifier,
        data_provider=composite,
    )

    with (
        patch.object(
            orchestrator.notifier,
            "dispatch_tenant_report",
            side_effect=_recording_dispatch,
        ),
        patch.object(orchestrator.cloud_exporter, "export_all", return_value=None),
    ):
        result = orchestrator.run_daily_cycle(
            as_of_date=d0,
            retry_attempts=1,
            retry_backoff_sec=0,
        )

    # 1. State commit happened strictly before Telegram dispatch
    assert event_log.index("state_saved") < event_log.index("telegram_dispatched")
    assert event_log.index("heartbeat_saved") < event_log.index("telegram_dispatched")
    assert len(saved_states) == 1

    # 2. Failover flipped active provider to yfinance and propagated to Telegram payload & badge
    assert result["active_data_provider"] == "yfinance"
    assert len(dispatched_payloads) == 1
    assert dispatched_payloads[0].active_data_provider == "yfinance"
    rendered_html = "\n".join(TelegramHTMLFormatter.format_tenant_report(dispatched_payloads[0]))
    assert "<b>Data Feed:</b> <code>YFINANCE (FALLBACK)</code>" in rendered_html


# =============================================================================
# 4. SMART SLIDING WINDOW ORCHESTRATOR & t-1 CORPORATE ACTION GUARD TESTS
# =============================================================================


def test_sliding_window_t_minus_1_corporate_action_rehydrates_only_affected_ticker(
    tmp_path: Path,
) -> None:
    d_old = date(2026, 11, 18)
    d_mid = date(2026, 11, 19)
    d_t_minus_1 = date(2026, 11, 20)
    d_t = date(2026, 11, 23)

    denylist_file = tmp_path / "excluded_tickers.txt"
    denylist_file.write_text("SPSX # delisted\n", encoding="utf-8")

    initial_df = pd.concat(
        [
            _make_multiindex_ohlcv("IWM", [d_old, d_mid, d_t_minus_1], [200.0, 201.0, 202.0]),
            _make_multiindex_ohlcv("NORM", [d_old, d_mid, d_t_minus_1], [50.0, 51.0, 52.0]),
            _make_multiindex_ohlcv("SPLIT", [d_old, d_mid, d_t_minus_1], [100.0, 102.0, 104.0]),
        ],
        axis=0,
    ).sort_index()

    class _DynamicSlidingWindowProvider(BaseMarketDataProvider):
        provider_name = "alpaca"

        def __init__(self) -> None:
            self.fetch_history: List[tuple[List[str], date, date]] = []

        def fetch_index_constituents(self, index_id: str) -> List[str]:
            return ["NORM", "SPLIT", "SPSX"]

        def fetch_ohlcv_batch(
            self,
            tickers: List[str],
            start_date: date,
            end_date_inclusive: date,
        ) -> pd.DataFrame:
            self.fetch_history.append((list(tickers), start_date, end_date_inclusive))
            if end_date_inclusive == d_t_minus_1:
                return initial_df.copy()

            # Targeted full historical re-hydration for the split-affected ticker
            # (triggered either as a single-ticker re-hydration or with a lookback
            # earlier than the 7-day incremental delta window).
            if tickers == ["SPLIT"] or (end_date_inclusive - start_date).days > 7:
                assert tickers == ["SPLIT"]
                return _make_multiindex_ohlcv(
                    "SPLIT",
                    [d_mid, d_t_minus_1, d_t],
                    [51.0, 52.0, 52.5],
                )

            return pd.concat(
                [
                    _make_multiindex_ohlcv("IWM", [d_t_minus_1, d_t], [202.0, 203.0]),
                    _make_multiindex_ohlcv("NORM", [d_t_minus_1, d_t], [52.0, 53.0]),
                    _make_multiindex_ohlcv("SPLIT", [d_t_minus_1, d_t], [52.0, 52.5]),
                ],
                axis=0,
            ).sort_index()

    provider = _DynamicSlidingWindowProvider()
    cache_path = tmp_path / "market_data_window.parquet"
    orchestrator = SmartSlidingWindowOrchestrator(
        provider=provider,
        cache_path=cache_path,
        max_window_bars=3,
        min_required_bars=2,
        reconciliation_tolerance=1e-4,
        excluded_tickers_path=denylist_file,
    )
    state_store = _make_state_store()

    cold_df, _ = orchestrator.sync_daily_market_window(state_store, as_of_date=d_t_minus_1)
    assert "SPSX" not in set(cold_df.index.get_level_values("ticker"))
    assert len(provider.fetch_history) == 1

    synced_df, _ = orchestrator.sync_daily_market_window(state_store, as_of_date=d_t)
    assert len(provider.fetch_history) == 3
    assert provider.fetch_history[2][0] == ["SPLIT"]

    norm_dates = list(synced_df.xs("NORM", level="ticker").index)
    assert norm_dates == [pd.Timestamp(d_mid), pd.Timestamp(d_t_minus_1), pd.Timestamp(d_t)]
    assert synced_df.loc[(pd.Timestamp(d_t), "NORM"), "close"] == pytest.approx(53.0)

    split_closes = list(synced_df.xs("SPLIT", level="ticker")["close"])
    assert split_closes == pytest.approx([51.0, 52.0, 52.5])


# =============================================================================
# 5. DYNAMIC LIQUIDITY UNIVERSE FUNNEL & MODULAR --stage EXECUTION TESTS
# =============================================================================


def _int_to_alpha_ticker(idx: int) -> str:
    """Generates deterministic 4-letter pure-alphabetic tickers (AAAA..ZZZZ) avoiding W/R/U/P 5-char rules."""
    c0 = chr(ord("A") + ((idx // (26 * 26 * 26)) % 26))
    c1 = chr(ord("A") + ((idx // (26 * 26)) % 26))
    c2 = chr(ord("A") + ((idx // 26) % 26))
    c3 = chr(ord("A") + (idx % 26))
    return f"{c0}{c1}{c2}{c3}"


def test_alpaca_discover_liquid_universe_filters_assets_chunks_snapshots_and_splits_tiers() -> None:
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD",
        secret_key="test_secret_key_for_universe_funnel",
        feed="iex",
    )

    # Generate 1,005 valid common equities to verify 1,000-ticker snapshot chunking (1000 + 5)
    valid_Generated = [_int_to_alpha_ticker(i) for i in range(1, 1004)]  # 1,003 generated
    # Plus 2 share-class valid tickers = 1,005 valid symbols total
    assets_payload: List[Dict[str, Any]] = [
        {
            "symbol": "BRK.B",
            "name": "Berkshire Hathaway Inc. Class B",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NYSE",
        },
        {
            "symbol": "MOG.A",
            "name": "Moog Inc. Class A",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NYSE",
        },
        # Filtered out: tradable == False
        {
            "symbol": "DEAD",
            "name": "Untradable Corp",
            "status": "active",
            "tradable": False,
            "class": "us_equity",
            "exchange": "NYSE",
        },
        # Filtered out: OTC exchange
        {
            "symbol": "OTCX",
            "name": "OTC Penny Corp",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "OTC",
        },
        # Filtered out: Warrant (5-letter ending in W + warrant name)
        {
            "symbol": "ACMEW",
            "name": "Acme Acquisition Corp Warrant",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NASDAQ",
        },
        # Filtered out: Unit (-U suffix)
        {
            "symbol": "SPAC.U",
            "name": "SPAC Holdings Unit",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NYSE",
        },
        # Filtered out: Preferred share (name token + -PR suffix)
        {
            "symbol": "BANK.PR",
            "name": "Bank Corp Preferred Series A",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NYSE",
        },
        # Filtered out: In excluded_tickers denylist
        {
            "symbol": "SPSX",
            "name": "Delisted Legacy Corp",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NASDAQ",
        },
    ]

    for sym in valid_Generated:
        assets_payload.append(
            {
                "symbol": sym,
                "name": f"{sym} Common Holdings Inc",
                "status": "active",
                "tradable": True,
                "class": "us_equity",
                "exchange": "NASDAQ",
            }
        )

    snapshot_requests: List[List[str]] = []

    def _fake_session_get(url: str, params: Dict[str, Any], timeout: float) -> MagicMock:
        if url == AlpacaDataProvider.ASSETS_URL:
            assert params == {"status": "active", "asset_class": "us_equity"}
            return _make_mock_response(200, payload=assets_payload)

        assert url == AlpacaDataProvider.SNAPSHOTS_URL
        assert params["feed"] == "iex"
        batch_syms = params["symbols"].split(",")
        snapshot_requests.append(batch_syms)

        snap_map: Dict[str, Any] = {}
        for sym in batch_syms:
            if sym == "BRK.B":
                # Mid-session partial dailyBar ($45k) rescued by complete prevDailyBar ($1.5M >= $1M IEX -> SP_400)
                snap_map[sym] = {
                    "dailyBar": {"c": 450.0, "v": 100},
                    "prevDailyBar": {"c": 445.0, "v": 3_400},
                }
            elif sym == "MOG.A":
                # IEX small-cap liquid: Close $200 * Vol 2,500 = $500,000 ($150k..$1M -> RUT_2000)
                snap_map[sym] = {"dailyBar": {"c": 200.0, "v": 2_500}}
            elif sym == valid_Generated[0]:
                # Filtered out by price gate: Close $4.50 < $5.00 even though dollar vol is $900k
                snap_map[sym] = {"dailyBar": {"c": 4.5, "v": 200_000}}
            elif sym == valid_Generated[1]:
                # Filtered out by IEX dollar volume gate: Close $10 * Vol 10,000 = $100,000 < $150k
                snap_map[sym] = {
                    "dailyBar": {"c": 10.0, "v": 10_000},
                    "prevDailyBar": {"c": 10.0, "v": 8_000},
                }
            elif sym == valid_Generated[2]:
                # IEX mid-cap liquid: Close $50 * Vol 25,000 = $1,250,000 (>= $1M -> SP_400)
                snap_map[sym] = {"dailyBar": {"c": 50.0, "v": 25_000}}
            else:
                # IEX small-cap liquid: Close $20 * Vol 10,000 = $200,000 ($150k..$1M -> RUT_2000)
                snap_map[sym] = {"dailyBar": {"c": 20.0, "v": 10_000}}

        return _make_mock_response(200, payload=snap_map)

    with patch.object(provider.session, "get", side_effect=_fake_session_get):
        tiers = provider.discover_liquid_universe(
            excluded_tickers={"SPSX"},
            min_price=5.0,
        )

    # 1,005 eligible assets chunked into batches of 1,000 -> [1000, 5]
    assert len(snapshot_requests) == 2
    assert len(snapshot_requests[0]) == 1000
    assert len(snapshot_requests[1]) == 5

    # Verify excluded & non-common assets never queried in snapshots
    all_queried_snapshots = {s for batch in snapshot_requests for s in batch}
    for forbidden in ("DEAD", "OTCX", "ACMEW", "SPAC.U", "BANK.PR", "SPSX"):
        assert forbidden not in all_queried_snapshots

    # Verify IEX $1M tier split, max(dailyBar, prevDailyBar) rescue, and canonical hyphenated output
    assert set(tiers.keys()) == {"SP_400", "RUT_2000"}
    assert tiers["SP_400"] == ["BRK-B", valid_Generated[2]]
    assert "MOG-A" in tiers["RUT_2000"]
    assert valid_Generated[0] not in tiers["RUT_2000"]
    assert valid_Generated[1] not in tiers["RUT_2000"]
    assert len(tiers["RUT_2000"]) == 1001


def test_alpaca_discover_liquid_universe_uses_sip_thresholds_when_feed_is_sip() -> None:
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD",
        secret_key="test_secret_key_for_sip_funnel",
        feed="sip",
    )

    assets_payload = [
        {
            "symbol": sym,
            "name": f"{sym} Corp",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NASDAQ",
        }
        for sym in ("MEGA", "SMAL", "ILLQ")
    ]

    def _fake_sip_get(url: str, params: Dict[str, Any], timeout: float) -> MagicMock:
        if url == AlpacaDataProvider.ASSETS_URL:
            return _make_mock_response(200, payload=assets_payload)
        assert params["feed"] == "sip"
        return _make_mock_response(
            200,
            payload={
                # $30M >= $25M SIP threshold -> SP_400
                "MEGA": {"dailyBar": {"c": 100.0, "v": 300_000}},
                # $10M ($3M <= dv < $25M SIP threshold) -> RUT_2000 (via prevDailyBar max)
                "SMAL": {
                    "dailyBar": {"c": 50.0, "v": 20_000},
                    "prevDailyBar": {"c": 50.0, "v": 200_000},
                },
                # $2M < $3M SIP min_dollar_vol -> filtered out
                "ILLQ": {"dailyBar": {"c": 20.0, "v": 100_000}},
            },
        )

    with patch.object(provider.session, "get", side_effect=_fake_sip_get):
        tiers = provider.discover_liquid_universe(excluded_tickers=set(), min_price=5.0)

    assert tiers == {"SP_400": ["MEGA"], "RUT_2000": ["SMAL"]}


def test_alpaca_discover_liquid_universe_falls_back_to_yfinance_when_unreachable() -> None:
    fallback_stub = _StubMarketDataProvider(
        "yfinance",
        constituents=["MDY1", "IWM1", "SPSX"],
    )
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD",
        secret_key="test_secret_key_for_fallback",
        feed="iex",
        max_retries=1,
        constituent_fetcher=fallback_stub,
    )

    with patch.object(
        provider.session,
        "get",
        return_value=_make_mock_response(503, text="Alpaca assets outage"),
    ):
        tiers = provider.discover_liquid_universe(excluded_tickers={"SPSX"})

    assert "SPSX" not in tiers["SP_400"]
    assert "SPSX" not in tiers["RUT_2000"]
    assert tiers["SP_400"] == ["MDY1", "IWM1"]


def test_decoupled_sliding_window_refresh_universe_and_sync_market_data_window(
    tmp_path: Path,
) -> None:
    d0 = date(2026, 11, 24)
    denylist_file = tmp_path / "excluded_tickers.txt"
    denylist_file.write_text("SPSX\n", encoding="utf-8")

    class _DecoupledTestProvider(BaseMarketDataProvider):
        provider_name = "alpaca"

        def __init__(self) -> None:
            self.discovery_calls = 0
            self.ohlcv_batches: List[List[str]] = []

        def discover_liquid_universe(
            self,
            excluded_tickers: Optional[Set[str]] = None,
            min_price: float = 5.0,
            min_dollar_vol: Optional[float] = None,
        ) -> Dict[str, List[str]]:
            self.discovery_calls += 1
            return {
                "SP_400": ["BRK-B", "SPSX"],
                "RUT_2000": ["MOG-A"],
            }

        def fetch_index_constituents(self, index_id: str) -> List[str]:
            return ["BRK-B"] if index_id == "SP_400" else ["MOG-A"]

        def fetch_ohlcv_batch(
            self,
            tickers: List[str],
            start_date: date,
            end_date_inclusive: date,
        ) -> pd.DataFrame:
            self.ohlcv_batches.append(list(tickers))
            frames = [
                _make_multiindex_ohlcv(sym, [d0], [100.0])
                for sym in tickers
            ]
            return pd.concat(frames, axis=0).sort_index()

    provider = _DecoupledTestProvider()
    parquet_path = tmp_path / "cache" / "market_data_window.parquet"
    universe_path = tmp_path / "cache" / "active_universe.json"

    orchestrator = SmartSlidingWindowOrchestrator(
        provider=provider,
        cache_path=parquet_path,
        universe_path=universe_path,
        max_window_bars=5,
        min_required_bars=1,
        excluded_tickers_path=denylist_file,
    )

    # 1. Stage 1: refresh_dynamic_universe persists active_universe.json without SPSX
    persisted_tiers = orchestrator.refresh_dynamic_universe()
    assert universe_path.is_file()
    assert provider.discovery_calls == 1
    assert persisted_tiers == {"SP_400": ["BRK-B"], "RUT_2000": ["MOG-A"]}
    on_disk = json.loads(universe_path.read_text(encoding="utf-8"))
    assert on_disk == {"SP_400": ["BRK-B"], "RUT_2000": ["MOG-A"]}

    # 2. Stage 2: sync_market_data_window loads active_universe.json (without re-running discovery)
    #    and unions with benchmarks (IWM, MDY) + held portfolio positions (HELD1)
    window_df = orchestrator.sync_market_data_window(
        held_tickers=["HELD1"],
        as_of_date=d0,
    )
    assert provider.discovery_calls == 1
    assert parquet_path.is_file()
    synced_symbols = set(window_df.index.get_level_values("ticker").unique())
    assert synced_symbols == {"BRK-B", "MOG-A", "IWM", "MDY", "HELD1"}


def test_modular_cli_stages_execute_independently_from_persisted_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d0 = date(2026, 11, 24)
    dates = [date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23), d0]

    # Verify CLI arg parser accepts all 5 choices and defaults to "all"
    default_args = parse_cli_args([])
    assert default_args.stage == "all"
    for valid_stage in ("all", "universe", "ingest", "evaluate", "notify"):
        parsed = parse_cli_args(["--mode", "eod", "--stage", valid_stage])
        assert parsed.stage == valid_stage

    frames = pd.concat(
        [
            _make_multiindex_ohlcv("IWM", dates, [200.0, 201.0, 202.0, 203.0, 204.0]),
            _make_multiindex_ohlcv("MDY", dates, [500.0, 502.0, 504.0, 506.0, 508.0]),
            _make_multiindex_ohlcv("BRK-B", dates, [450.0, 451.0, 452.0, 453.0, 454.0]),
            _make_multiindex_ohlcv("MOG-A", dates, [180.0, 182.0, 184.0, 186.0, 188.0]),
        ],
        axis=0,
    ).sort_index()

    class _StageTestProvider(BaseMarketDataProvider):
        provider_name = "alpaca"

        def discover_liquid_universe(
            self,
            excluded_tickers: Optional[Set[str]] = None,
            min_price: float = 5.0,
            min_dollar_vol: Optional[float] = None,
        ) -> Dict[str, List[str]]:
            return {"SP_400": ["BRK-B"], "RUT_2000": ["MOG-A"]}

        def fetch_index_constituents(self, index_id: str) -> List[str]:
            return ["BRK-B"] if index_id == "SP_400" else ["MOG-A"]

        def fetch_ohlcv_batch(
            self,
            tickers: List[str],
            start_date: date,
            end_date_inclusive: date,
        ) -> pd.DataFrame:
            return frames.loc[
                frames.index.get_level_values("ticker").isin(tickers)
            ].copy()

    monkeypatch.setenv("DRY_RUN", "false")

    registry_path = tmp_path / "config" / "index_registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_payload = {
        "RUT_2000": IndexConfigSchema(
            index_id="RUT_2000",
            display_name="Russell 2000 Small-Cap Index",
            benchmark_ticker="IWM",
            tier=IndexTier.SMALL_CAP,
            is_active=True,
            k_stop_atr=2.0,
            k_profit_atr=6.0,
        ).model_dump(mode="json"),
        "SP_400": IndexConfigSchema(
            index_id="SP_400",
            display_name="S&P MidCap 400 Index",
            benchmark_ticker="MDY",
            tier=IndexTier.MID_CAP,
            is_active=True,
            k_stop_atr=1.75,
            k_profit_atr=5.25,
        ).model_dump(mode="json"),
    }
    registry_path.write_text(json.dumps(registry_payload, indent=2), encoding="utf-8")
    monkeypatch.setenv("INDEX_REGISTRY_PATH", str(registry_path))

    stage_provider = _StageTestProvider()
    composite = CompositeMarketDataProvider(primary=stage_provider, fallback=stage_provider)

    settings = SystemSettings(
        base_dir=tmp_path,
        environment="sandbox",
        dry_run=False,
        index_registry_path=registry_path,
        virtual_portfolio_path=tmp_path / "data" / "virtual_portfolio.json",
        parquet_data_dir=tmp_path / "data" / "ohlcv_parquet",
        alpaca_api_key="PKTEST1234567890ABCD",
        alpaca_secret_key="test_secret_modular_stages",
        alpaca_data_feed="sip",
        telegram_bot_token="123456789:TEST_BOT_TOKEN_0123456789ABCDEFGH123",
        telegram_chat_id="-100111222333",
    )

    yf_delegate = MagicMock()
    yf_delegate.fetch_index_constituents.side_effect = (
        lambda cfg: ["BRK-B"] if cfg.index_id == "SP_400" else ["MOG-A"]
    )
    yf_delegate.fetch_current_quotes_spread_proxy.return_value = {
        "BRK-B": 0.001,
        "MOG-A": 0.001,
    }
    adapter = AlpacaCompositeMarketDataAdapter(
        settings=settings,
        composite_provider=composite,
        yfinance_provider=yf_delegate,
    )

    dispatched_reports: List[TenantDailyReportPayload] = []

    def _build_orchestrator() -> QuantPipelineOrchestrator:
        notifier = TelegramDispatchService(settings=settings)
        orch = QuantPipelineOrchestrator(
            settings=settings,
            provider=adapter,
            data_provider=composite,
            notifier=notifier,
        )
        return orch

    monkeypatch.setattr("src.main.get_settings", lambda: settings)
    monkeypatch.setattr("src.main.QuantPipelineOrchestrator", lambda settings=None: _build_orchestrator())

    # 1. Standalone `--stage universe`
    rc_univ = main(["--mode", "eod", "--stage", "universe", "--date", d0.isoformat(), "--force-run"])
    assert rc_univ == 0
    universe_file = tmp_path / "data" / "cache" / "active_universe.json"
    assert universe_file.is_file()
    assert json.loads(universe_file.read_text(encoding="utf-8")) == {
        "SP_400": ["BRK-B"],
        "RUT_2000": ["MOG-A"],
    }

    # 2. Standalone `--stage ingest`
    rc_ingest = main(
        [
            "--mode",
            "eod",
            "--stage",
            "ingest",
            "--date",
            d0.isoformat(),
            "--force-run",
            "--retry-attempts",
            "1",
            "--retry-backoff-sec",
            "0",
        ]
    )
    assert rc_ingest == 0
    window_parquet = tmp_path / "data" / "cache" / "market_data_window.parquet"
    assert window_parquet.is_file()

    # 3. Standalone `--stage evaluate`
    with patch("src.main.SirixCloudExporter.export_all", return_value=None):
        rc_eval = main(
            ["--mode", "eod", "--stage", "evaluate", "--date", d0.isoformat(), "--force-run"]
        )
    assert rc_eval == 0
    assert (tmp_path / "data" / "virtual_portfolio.json").is_file()
    assert (tmp_path / "data" / "state" / "virtual_portfolio.json").is_file()
    assert (tmp_path / "data" / "state" / "eod_heartbeat.json").is_file()

    # 4. Standalone `--stage notify`
    with patch.object(
        TelegramDispatchService,
        "dispatch_tenant_report",
        side_effect=lambda payload, tenant_chat_id_override=None: (
            dispatched_reports.append(payload) or True
        ),
    ):
        rc_notify = main(
            ["--mode", "eod", "--stage", "notify", "--date", d0.isoformat(), "--force-run"]
        )
    assert rc_notify == 0
    assert len(dispatched_reports) == 1
    assert dispatched_reports[0].as_of_date == d0
    assert dispatched_reports[0].active_data_provider == "alpaca"
    assert dispatched_reports[0].alpaca_data_feed == "sip"


def test_historical_replay_past_as_of_date_triggers_cold_start_not_delta(tmp_path: Path) -> None:
    """
    Regression test: when cached Parquet holds newer data (e.g. 2026-12-14) and
    `sync_universe_window` runs for an earlier historical replay date (e.g. 2022-12-30),
    `latest_cached > as_of_date` MUST trigger full cold-start hydration rather than a 5-day delta.
    """
    import numpy as np
    from src.config import get_settings
    from src.data_ingestion import DataIngestionPipeline
    from src.schemas import IndexConfigSchema, IndexTier
    from src.storage import ParquetMarketDataRepository

    settings = get_settings().model_copy(
        update={
            "environment": "test",
            "base_dir": tmp_path,
            "parquet_storage_dir": tmp_path / "parquet",
            "parquet_data_dir": tmp_path / "parquet",
            "parquet_max_bars": 800,
        }
    )
    repo = ParquetMarketDataRepository(settings=settings)

    # Seed cache with 2026 data (newer than the 2022 replay target)
    dates_2026 = pd.bdate_range("2026-11-02", periods=30)
    df_2026 = pd.DataFrame(
        {
            "Open": np.linspace(100.0, 110.0, len(dates_2026)),
            "High": np.linspace(102.0, 112.0, len(dates_2026)),
            "Low": np.linspace(98.0, 108.0, len(dates_2026)),
            "Close": np.linspace(101.0, 111.0, len(dates_2026)),
            "Volume": [1_000_000] * len(dates_2026),
        },
        index=dates_2026,
    )
    repo.save_ohlcv("IWM", df_2026)
    repo.save_ohlcv("AAPL", df_2026)

    fetch_calls: List[tuple[List[str], date, date]] = []

    class _RecordingProvider:
        def fetch_daily_ohlcv_batch(
            self,
            tickers: List[str],
            start_date: date,
            end_date: date,
        ) -> Dict[str, pd.DataFrame]:
            fetch_calls.append((list(tickers), start_date, end_date))
            dates_2022 = pd.bdate_range("2022-11-01", end=pd.Timestamp(end_date))
            out: Dict[str, pd.DataFrame] = {}
            for sym in tickers:
                out[sym] = pd.DataFrame(
                    {
                        "Open": np.linspace(50.0, 60.0, len(dates_2022)),
                        "High": np.linspace(52.0, 62.0, len(dates_2022)),
                        "Low": np.linspace(48.0, 58.0, len(dates_2022)),
                        "Close": np.linspace(51.0, 61.0, len(dates_2022)),
                        "Volume": [1_000_000] * len(dates_2022),
                    },
                    index=dates_2022,
                )
            return out

    pipeline = DataIngestionPipeline(
        settings=settings,
        provider=_RecordingProvider(),  # type: ignore[arg-type]
        repository=repo,
    )
    active_indices = {
        "RUT_2000": IndexConfigSchema(
            index_id="RUT_2000",
            display_name="US Secondary-Liquidity Equities",
            benchmark_ticker="IWM",
            tier=IndexTier.SMALL_CAP,
            is_active=True,
        )
    }

    target_2022 = date(2022, 12, 30)
    pipeline.sync_universe_ohlcv(
        active_indices=active_indices,
        excluded_tickers=set(),
        as_of_date=target_2022,
        precomputed_universe={"RUT_2000": ["AAPL"]},
    )

    assert len(fetch_calls) == 1
    fetched_tickers, fetched_start, fetched_end = fetch_calls[0]
    assert set(fetched_tickers) == {"IWM", "AAPL"}
    assert fetched_end == target_2022
    # Must be full multi-year cold-start (> 1000 calendar days), NOT 5-day delta!
    assert (fetched_end - fetched_start).days > 1000

