from __future__ import annotations

from datetime import date, datetime, timezone
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
import requests

from src.config import SystemSettings
from src.data_ingestion import (
    AlpacaCompositeMarketDataAdapter,
    AlpacaDataProvider,
    BaseMarketDataProvider,
    CompositeMarketDataProvider,
    DataIngestionError,
    SmartSlidingWindowOrchestrator,
    YFinanceDataProvider,
    build_composite_market_data_provider,
    build_market_data_provider,
)
from src.schemas import (
    IndexConfigSchema,
    IndexTier,
    MultiTenantStateStoreSchema,
)


def _make_mock_response(
    status_code: int,
    payload: Optional[Dict[str, Any]] = None,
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


def _make_state_store(index_id: str = "RUT_2000", benchmark: str = "IWM") -> MultiTenantStateStoreSchema:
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
        tenant_portfolios={},
    )


class _StubMarketDataProvider(BaseMarketDataProvider):
    def __init__(
        self,
        name: str,
        frames: Optional[pd.DataFrame] = None,
        constituents: Optional[List[str]] = None,
        error: Optional[Exception] = None,
    ) -> None:
        self.provider_name = name
        self._frames = frames if frames is not None else pd.DataFrame()
        self._constituents = constituents if constituents is not None else ["AAPL", "BRK-B"]
        self._error = error
        self.calls: List[tuple[List[str], date, date]] = []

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
        return list(self._constituents)


# =============================================================================
# 1. ALPACA DATA PROVIDER TESTS (CONFIG, BATCHING, PAGINATION, SYMBOL MAPPING)
# =============================================================================


def test_alpaca_provider_requires_credentials_and_valid_feed(monkeypatch: pytest.MonkeyPatch) -> None:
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
    assert AlpacaDataProvider._to_canonical_symbol("BRK.B") == "BRK-B"
    assert AlpacaDataProvider._to_canonical_symbol("BF.B") == "BF-B"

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
                        {"t": "2026-11-25T04:00:00Z", "o": 450.0, "h": 455.0, "l": 448.0, "c": 452.5, "v": 1000000},
                        # Duplicate bar for same NY trading date -> keep="last"
                        {"t": "2026-11-25T04:30:00Z", "o": 450.5, "h": 456.0, "l": 449.0, "c": 453.0, "v": 1100000},
                        # Future bar beyond end_date_inclusive -> dropped by PiT barrier
                        {"t": "2026-11-25T21:00:00Z", "o": 460.0, "h": 465.0, "l": 458.0, "c": 462.0, "v": 900000},
                    ],
                    "BF.B": [
                        {"t": "2026-11-24T05:00:00Z", "o": 41.0, "h": 42.0, "l": 40.5, "c": 41.5, "v": 500000},
                        # Bar with NaN close -> dropped
                        {"t": "2026-11-23T05:00:00Z", "o": 40.0, "h": 41.0, "l": 39.5, "c": None, "v": 400000},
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
    assert (pd.Timestamp("2026-11-24"), "BRK-B") in df.index
    assert (pd.Timestamp("2026-11-24"), "BF-B") in df.index
    assert (pd.Timestamp("2026-11-25"), "BRK-B") not in df.index
    assert (pd.Timestamp("2026-11-23"), "BF-B") not in df.index
    assert df.loc[(pd.Timestamp("2026-11-24"), "BRK-B"), "close"] == pytest.approx(453.0)
    assert df.loc[(pd.Timestamp("2026-11-24"), "BRK-B"), "dividends"] == 0.0
    assert df.loc[(pd.Timestamp("2026-11-24"), "BRK-B"), "splits"] == 0.0


def test_alpaca_chunking_200_symbols_and_cursor_pagination() -> None:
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
                            {"t": "2026-11-24T05:00:00Z", "o": 10.0, "h": 11.0, "l": 9.5, "c": 10.5, "v": 1000}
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
                        syms[-1]: [
                            {"t": "2026-11-24T05:00:00Z", "o": 20.0, "h": 21.0, "l": 19.5, "c": 20.5, "v": 2000}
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
                        {"t": "2026-11-24T05:00:00Z", "o": 30.0, "h": 31.0, "l": 29.5, "c": 30.5, "v": 3000}
                    ]
                },
                "next_page_token": None,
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

    assert len(request_log) == 3
    assert len(request_log[0]["symbols"].split(",")) == 200
    assert request_log[1].get("page_token") == "cursor_page_2"
    assert len(request_log[2]["symbols"].split(",")) == 5
    assert request_log[0]["feed"] == "sip"
    assert set(df.index.get_level_values("ticker")) == {"SYM000", "SYM199", "SYM200"}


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
                        {"t": "2026-11-24T05:00:00Z", "o": 220.0, "h": 225.0, "l": 219.0, "c": 224.0, "v": 5000000}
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
# 2. COMPOSITE MARKET DATA PROVIDER FAILOVER & DELEGATION TESTS
# =============================================================================


def test_composite_provider_routes_primary_and_fails_over_cleanly(caplog: pytest.LogCaptureFixture) -> None:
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

    # Constituent delegation always routes through fallback without breaking StockAnalysis/Wikipedia
    assert comp.fetch_index_constituents("RUT_2000") == ["GKOS", "MOG-A"]

    # 2. Primary is None (no credentials) -> routes straight to yfinance
    comp_no_primary = CompositeMarketDataProvider(primary=None, fallback=fallback_ok)
    out_no_primary = comp_no_primary.fetch_ohlcv_batch(["AAPL"], d0, d0)
    assert comp_no_primary.active_provider_name == "yfinance"
    assert out_no_primary.loc[(pd.Timestamp(d0), "AAPL"), "close"] == pytest.approx(224.5)

    # 3. Primary raises PermissionError -> logs error and fails over to yfinance
    primary_err = _StubMarketDataProvider("alpaca", error=PermissionError("401 invalid key"))
    fallback_err = _StubMarketDataProvider("yfinance", frames=yf_df)
    comp_err = CompositeMarketDataProvider(primary=primary_err, fallback=fallback_err)

    with caplog.at_level(logging.ERROR, logger="SwingQuantEngine.DataIngestion"):
        out_err = comp_err.fetch_ohlcv_batch(["AAPL"], d0, d0)
    assert comp_err.active_provider_name == "yfinance"
    assert out_err.loc[(pd.Timestamp(d0), "AAPL"), "close"] == pytest.approx(224.5)
    assert "Falling over to yfinance" in caplog.text

    # 4. Primary returns empty DataFrame -> logs warning and fails over to yfinance
    primary_empty = _StubMarketDataProvider("alpaca", frames=pd.DataFrame())
    fallback_empty = _StubMarketDataProvider("yfinance", frames=yf_df)
    comp_empty = CompositeMarketDataProvider(primary=primary_empty, fallback=fallback_empty)

    with caplog.at_level(logging.WARNING, logger="SwingQuantEngine.DataIngestion"):
        out_empty = comp_empty.fetch_ohlcv_batch(["AAPL"], d0, d0)
    assert comp_empty.active_provider_name == "yfinance"
    assert out_empty.loc[(pd.Timestamp(d0), "AAPL"), "close"] == pytest.approx(224.5)
    assert "returned empty DataFrame" in caplog.text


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
# 3. SMART SLIDING WINDOW ORCHESTRATOR & t-1 CORPORATE ACTION GUARD TESTS
# =============================================================================


def test_sliding_window_t_minus_1_corporate_action_rehydrates_only_affected_ticker(
    tmp_path: Path,
) -> None:
    d_old = date(2026, 11, 18)
    d_mid = date(2026, 11, 19)
    d_t_minus_1 = date(2026, 11, 20)
    d_t = date(2026, 11, 23)

    # Plant excluded_tickers.txt to verify hygiene denylist enforcement
    denylist_file = tmp_path / "excluded_tickers.txt"
    denylist_file.write_text("SPSX # delisted\n", encoding="utf-8")

    # Initial cached history (max_window_bars=3 so FIFO trimming is verifiable)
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
            # Cold-start hydration
            if end_date_inclusive == d_t_minus_1:
                return initial_df.copy()

            # Incremental 7-day delta fetch for day t
            if (end_date_inclusive - start_date).days <= 10:
                return pd.concat(
                    [
                        _make_multiindex_ohlcv("IWM", [d_t_minus_1, d_t], [202.0, 203.0]),
                        # NORM matches cached t-1 close (52.00) -> epsilon = 0 <= 1e-4
                        _make_multiindex_ohlcv("NORM", [d_t_minus_1, d_t], [52.0, 53.0]),
                        # SPLIT had an overnight 2:1 split -> Alpaca returns pre-adjusted close 52.00
                        # with dividends=0.0, splits=0.0 -> epsilon = |52 - 104| / 104 = 0.5 > 1e-4
                        _make_multiindex_ohlcv("SPLIT", [d_t_minus_1, d_t], [52.0, 52.5]),
                    ],
                    axis=0,
                ).sort_index()

            # Targeted full-window re-hydration must ONLY request SPLIT
            assert tickers == ["SPLIT"]
            return _make_multiindex_ohlcv(
                "SPLIT",
                [d_old, d_mid, d_t_minus_1, d_t],
                [50.0, 51.0, 52.0, 52.5],
            )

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

    # Day 1: Cold start hydration
    cold_df, _ = orchestrator.sync_daily_market_window(state_store, as_of_date=d_t_minus_1)
    assert "SPSX" not in set(cold_df.index.get_level_values("ticker"))
    assert len(provider.fetch_history) == 1

    # Day 2: Delta fetch triggers targeted full re-hydration ONLY for SPLIT; NORM & IWM use FIFO append
    synced_df, _ = orchestrator.sync_daily_market_window(state_store, as_of_date=d_t)
    assert len(provider.fetch_history) == 3
    assert provider.fetch_history[2][0] == ["SPLIT"]

    # FIFO window retention keeps max_window_bars=3 per ticker (d_old dropped, d_t appended)
    norm_dates = list(synced_df.xs("NORM", level="ticker").index)
    assert norm_dates == [pd.Timestamp(d_mid), pd.Timestamp(d_t_minus_1), pd.Timestamp(d_t)]
    assert synced_df.loc[(pd.Timestamp(d_t), "NORM"), "close"] == pytest.approx(53.0)

    # SPLIT history is fully back-adjusted across all retained bars (51.0, 52.0, 52.5)
    split_closes = list(synced_df.xs("SPLIT", level="ticker")["close"])
    assert split_closes == pytest.approx([51.0, 52.0, 52.5])
