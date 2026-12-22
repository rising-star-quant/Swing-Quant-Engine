from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Dict, List, Sequence, Tuple
from unittest.mock import patch

import httpx
import numpy as np
import pandas as pd
import pytest

from src.config import SystemSettings, get_settings
from src.data_ingestion import (
    KNOWN_BOND_FUND_TICKERS,
    KNOWN_ETF_TICKERS,
    KNOWN_MONEY_MARKET_FUND_TICKERS,
    MIN_ATR_TO_CLOSE_RATIO,
    AlpacaDataProvider,
    BaseMarketDataProvider,
    CompositeMarketDataProvider,
    DataIngestionError,
    DataIngestionPipeline,
    ETFConstituentHolding,
    MarketDataProvider,
    ParquetMarketDataRepository,
    SmartSlidingWindowOrchestrator,
    YFinanceDataProvider,
    YFinanceMarketDataProvider,
    classify_excluded_instrument,
    has_operating_company_name,
    is_excluded_non_equity_instrument,
    is_low_volatility_non_equity_ohlcv,
)
from src.quant_engine import PrimaryScreeningEngine, VectorizedFeatureEngine
from src.schemas import IndexConfigSchema, IndexTier
def _make_rut_index_config() -> IndexConfigSchema:
    return IndexConfigSchema(
        index_id="RUT_2000", display_name="Russell 2000 Small-Cap Index", benchmark_ticker="IWM",
        tier=IndexTier.SMALL_CAP, k_stop_atr=2.0, k_profit_atr=6.0)
def _sample_stockanalysis_data_json() -> dict:
    return {"type": "data", "nodes": [ {"type": "data", "data": [{"theme": 1}, "light"]},
        {"type": "data", "data": [{"info": 1}, {"symbol": 2}, "iwm"]}, { "type": "data", "data": [
        {"holdingsTable": 1, "count": 2}, {"data": 3, "resultsCount": 2}, 1971, [4, 11, 18, 25, 32],
        {"no": 5, "s": 6, "n": 7, "holdingWeight": 8, "holdingShares": 9, "price": 10}, 1, "$GKOS",
        "Glaukos Corporation", 0.53, 1513486, 264.06,
        {"no": 12, "s": 13, "n": 14, "holdingWeight": 15, "holdingShares": 16, "price": 17}, 2,
        "$MOG.A", "Moog Inc.", 0.34, 751850, 336.72,
        {"no": 19, "s": 20, "n": 21, "holdingWeight": 22, "holdingShares": 23, "price": 24}, 3,
        "BRK.B", "Berkshire Hathaway Inc.", 0.22, 1000, 450.0,
        {"no": 26, "s": 27, "n": 28, "holdingWeight": 29, "holdingShares": 30, "price": 31}, 4, "-",
        "USD Cash Collateral", 0.10, 0, 1.0,
        {"no": 33, "s": 34, "n": 35, "holdingWeight": 36, "holdingShares": 37, "price": 38}, 5,
        "OTCPK:TEST", "Foreign OTC Holding", 0.05, 100, 10.0, ], }, ]}
def _sample_stockanalysis_html() -> str:
    return """
    <!doctype html>
    <html>
      <body>
        <table id="main-table" class="symbol-table">
          <thead>
            <tr>
              <th>No.</th>
              <th>Symbol</th>
              <th>Name</th>
              <th>% Weight</th>
              <th>Shares</th>
              <th>Stock Price</th>
            </tr>
          </thead>
          <tbody>
            <tr><td>1</td><td><a href="/stocks/gkos/">GKOS</a></td><td>Glaukos Corporation</td><td>0.53%</td><td>1,513,486</td><td>$264.06</td></tr>
            <tr><td>2</td><td><a href="/stocks/mog.a/">MOG.A</a></td><td>Moog Inc.</td><td>0.34%</td><td>751,850</td><td>$336.72</td></tr>
            <tr><td>3</td><td>n/a</td><td>US Dollar Cash</td><td>0.12%</td><td>100,000</td><td>$1.00</td></tr>
          </tbody>
        </table>
      </body>
    </html>
    """
def _build_full_ishares_iwm_csv(equity_count: int = 1600) -> str:
    lines = ["iShares Russell 2000 ETF", 'Fund Holdings as of,"Nov 27, 2026"',
        'Inception Date,"May 22, 2000"', "",
        "Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,Exchange,Currency",
        '"GKOS","GLAUKOS","Health Care","Equity","399,363,815.88","0.53","399,363,815.88","1,512,398.00","264.06","United States","NYSE","USD"',
        '"MOG A","MOOG INC CLASS A","Industrials","Equity","253,000,000.00","0.34","253,000,000.00","751,850.00","336.72","United States","NYSE","USD"',
        '"USD","USD CASH","Cash and/or Derivatives","Cash","10,000,000.00","0.01","10,000,000.00","10,000,000.00","1.00","United States","-","USD"',
        '"2200964D","INTERNAL CUSIP","Other","Equity","100.00","0.00","100.00","100.00","1.00","United States","-","USD"',
        '"-","BLACKROCK CASH","Cash","Equity","100.00","0.00","100.00","100.00","1.00","United States","-","USD"',
    ]
    needed = max(0, equity_count - 2)
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    generated = 0
    for i in range(26):
        for j in range(26):
            for k in range(26):
                if generated >= needed:
                    break
                sym = f"R{letters[i]}{letters[j]}{letters[k]}"
                if sym in {"GKOS", "MOGA", "CASH", "SWAP", "NONE"}:
                    continue
                lines.append(
                    f'"{sym}","TEST SMALLCAP {generated}","Industrials","Equity","10,000,000.00","0.05","10,000,000.00","200,000.00","50.00","United States","NASDAQ","USD"'
                )
                generated += 1
            if generated >= needed:
                break
        if generated >= needed:
            break
    lines.append(
        '"The content contained herein is owned or licensed by BlackRock and/or its third-party information providers."'
    )
    return "\n".join(lines)
def test_local_iwm_rut_csv_removed_from_repository() -> None:
    assert not Path("config/constituents/RUT.csv").exists(), (
        "Local config/constituents/RUT.csv must not exist; IWM holdings are fetched live.")
def test_stockanalysis_data_json_parser_normalizes_symbols_and_fields() -> None:
    holdings = YFinanceMarketDataProvider._parse_stockanalysis_data_json(
        _sample_stockanalysis_data_json())
    assert [h.symbol for h in holdings] == ["GKOS", "MOG-A", "BRK-B"]
    assert holdings[0] == ETFConstituentHolding(
        symbol="GKOS", name="Glaukos Corporation", rank=1, weight_pct=0.53, shares=1513486.0,
        price=264.06, market_value=round(1513486.0 * 264.06, 2))
    assert holdings[1].symbol == "MOG-A"
    assert holdings[1].weight_pct == 0.34
    assert holdings[2].symbol == "BRK-B"
def test_stockanalysis_html_table_parser_normalizes_symbols_and_fields() -> None:
    holdings = YFinanceMarketDataProvider._parse_stockanalysis_holdings_html(
        _sample_stockanalysis_html())
    assert [h.symbol for h in holdings] == ["GKOS", "MOG-A"]
    assert holdings[0].rank == 1
    assert holdings[0].weight_pct == 0.53
    assert holdings[0].shares == 1513486.0
    assert holdings[0].price == 264.06
    assert holdings[0].market_value == round(1513486.0 * 264.06, 2)
def test_ishares_csv_parser_normalizes_share_classes_and_filters_non_equities() -> None:
    csv_text = _build_full_ishares_iwm_csv(equity_count=1520)
    holdings = YFinanceMarketDataProvider._parse_ishares_holdings_csv(csv_text)
    assert len(holdings) == 1520
    assert holdings[0].symbol == "GKOS"
    assert holdings[1].symbol == "MOG-A"
    symbols = {h.symbol for h in holdings}
    assert "USD" not in symbols
    assert "2200964D" not in symbols
    assert "-" not in symbols
    with pytest.raises(DataIngestionError, match="HTML page instead of CSV"):
        YFinanceMarketDataProvider._parse_ishares_holdings_csv("<!DOCTYPE html><html></html>")
def test_fetch_iwm_truncated_stockanalysis_falls_back_to_official_ishares_csv_and_caches() -> None:
    provider = YFinanceMarketDataProvider()
    cfg = _make_rut_index_config()
    request_calls: list[str] = []
    full_csv = _build_full_ishares_iwm_csv(equity_count=1600)
    def _fake_http_get(url: str, headers: dict, **kwargs) -> httpx.Response:
        request_calls.append(url)
        req = httpx.Request("GET", url, headers=headers)
        if url == YFinanceMarketDataProvider.STOCKANALYSIS_IWM_DATA_URL:
            return httpx.Response(200, request=req, text=json.dumps(_sample_stockanalysis_data_json()))
        if url == YFinanceMarketDataProvider.STOCKANALYSIS_IWM_HOLDINGS_URL:
            return httpx.Response(200, request=req, text=_sample_stockanalysis_html())
        if url == YFinanceMarketDataProvider.ISHARES_IWM_HOLDINGS_CSV_URL:
            return httpx.Response(200, request=req, text=full_csv)
        raise AssertionError(f"Unexpected URL requested: {url}")
    with patch.object(provider, "_http_get_with_retry", side_effect=_fake_http_get):
        first = provider.fetch_index_constituents(cfg)
        second = provider.fetch_index_constituents(cfg)
    assert len(first) == 1600
    assert len(first) >= YFinanceMarketDataProvider.MIN_RUT_2000_CONSTITUENTS
    assert first[:2] == ["GKOS", "MOG-A"]
    assert second == first
    assert request_calls == [YFinanceMarketDataProvider.STOCKANALYSIS_IWM_DATA_URL,
        YFinanceMarketDataProvider.STOCKANALYSIS_IWM_HOLDINGS_URL,
        YFinanceMarketDataProvider.ISHARES_IWM_HOLDINGS_CSV_URL]
def test_fetch_iwm_enforces_hard_minimum_1500_and_never_reads_local_csv(tmp_path: Path) -> None:
    decoy_dir = tmp_path / "config" / "constituents"
    decoy_dir.mkdir(parents=True, exist_ok=True)
    (decoy_dir / "RUT.csv").write_text("ticker,name,sector\nFAKE,Fake Corp,Tech\n", encoding="utf-8")
    settings = get_settings().model_copy(update={"base_dir": tmp_path})
    provider = YFinanceMarketDataProvider(settings=settings)
    cfg = _make_rut_index_config()
    with patch.object(provider, "_http_get_with_retry",
        side_effect=DataIngestionError("Simulated live network outage")):
        with pytest.raises(DataIngestionError, match="local CSV fallback is disabled"):
            provider.fetch_index_constituents(cfg)
    truncated_csv = _build_full_ishares_iwm_csv(equity_count=25)
    def _fake_truncated_get(url: str, headers: dict, **kwargs) -> httpx.Response:
        req = httpx.Request("GET", url, headers=headers)
        if url == YFinanceMarketDataProvider.ISHARES_IWM_HOLDINGS_CSV_URL:
            return httpx.Response(200, request=req, text=truncated_csv)
        if url == YFinanceMarketDataProvider.STOCKANALYSIS_IWM_DATA_URL:
            return httpx.Response(200, request=req, text=json.dumps(_sample_stockanalysis_data_json()))
        return httpx.Response(200, request=req, text=_sample_stockanalysis_html())
    with patch.object(provider, "_http_get_with_retry", side_effect=_fake_truncated_get):
        with pytest.raises(DataIngestionError, match="1500"):
            provider.fetch_index_constituents(cfg)
    with pytest.raises(DataIngestionError, match="Local CSV fallback is disabled"):
        provider._load_local_fallback_constituents(cfg)
def test_composite_and_alpaca_providers_delegate_rut_2000_to_live_iwm_fetcher() -> None:
    full_csv = _build_full_ishares_iwm_csv(equity_count=1550)
    def _fake_http_get(self_provider, url: str, headers: dict, **kwargs) -> httpx.Response:
        req = httpx.Request("GET", url, headers=headers)
        if url == YFinanceMarketDataProvider.ISHARES_IWM_HOLDINGS_CSV_URL:
            return httpx.Response(200, request=req, text=full_csv)
        raise DataIngestionError("Simulated StockAnalysis 403 block")
    with patch.object(YFinanceMarketDataProvider, "_http_get_with_retry", autospec=True, side_effect=_fake_http_get):
        yf_provider = YFinanceDataProvider()
        alpaca_provider = AlpacaDataProvider(
            api_key="PKTEST1234567890ABCD", secret_key="test_secret_key_value", feed="iex")
        composite = CompositeMarketDataProvider(primary=alpaca_provider, fallback=yf_provider)
        composite_tickers = composite.fetch_index_constituents("RUT_2000")
        alpaca_tickers = alpaca_provider.fetch_index_constituents("RUT_2000")
    assert len(composite_tickers) == 1550
    assert len(alpaca_tickers) == 1550
    assert composite_tickers[:2] == ["GKOS", "MOG-A"]
def test_http_get_with_retry_recovers_from_transient_503() -> None:
    provider = YFinanceMarketDataProvider()
    url = YFinanceMarketDataProvider.STOCKANALYSIS_IWM_DATA_URL
    req = httpx.Request("GET", url)
    responses = [httpx.Response(503, request=req, text="Service Unavailable"),
        httpx.Response(200, request=req, text=json.dumps(_sample_stockanalysis_data_json()))]
    with (patch.object(httpx.Client, "get", side_effect=responses),
        patch("src.data_ingestion.time.sleep", return_value=None)):
        resp = provider._http_get_with_retry(
            url=url, headers={"User-Agent": YFinanceMarketDataProvider.HTTP_USER_AGENT},
            max_retries=2, base_backoff_sec=0.01)
    assert resp.status_code == 200
def test_excluded_tickers_denylist_parses_comments_and_normalizes(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "excluded_tickers.txt").write_text(
        "# Permanently delisted or acquired tickers\n"
        "SPSX  # typo symbol\n"
        "brk.b\n" "\n" "OLD1\n", encoding="utf-8")
    settings = get_settings().model_copy(update={"base_dir": tmp_path})
    pipeline = DataIngestionPipeline(settings=settings)
    denylist = pipeline._load_excluded_tickers_denylist()
    assert denylist == {"SPSX", "BRK-B", "OLD1"}
def test_classify_excluded_instrument_filters_etfs_money_market_and_bond_funds() -> None:
    assert KNOWN_MONEY_MARKET_FUND_TICKERS == set()
    assert KNOWN_BOND_FUND_TICKERS == set()
    assert KNOWN_ETF_TICKERS == {"SPY", "QQQ", "IWM", "MDY", "DIA"}
    for etf_sym in ("SPY", "QQQ", "IWM", "MDY", "DIA"):
        assert classify_excluded_instrument(symbol=etf_sym) == "ETF"
        assert is_excluded_non_equity_instrument(symbol=etf_sym) is True
    for etf_sym, etf_name, etf_exchange in (("ARKK", "ARK Innovation ETF", "ARCA"),
        ("SOXL", "Direxion Daily Semiconductor Bull 3X Shares", "ARCA"),
        ("TQQQ", "ProShares UltraPro QQQ", "NASDAQ"),
        ("SQQQ", "ProShares UltraPro Short QQQ", "NASDAQ"),
        ("IBIT", "iShares Bitcoin Trust", "NASDAQ"),
        ("XLF", "Financial Select Sector SPDR Fund", "ARCA"),
        ("ACME", "iShares Russell 2500 Growth ETF", "ARCA"),
        ("LEVR", "ProShares UltraPro 3x Leveraged Bull Shares", "ARCA"),
        ("NOTE1", "Barclays Senior Exchange Traded Notes", "NYSE"),
        ("INDX1", "Vanguard S&P 500 Index", "ARCA")):
        assert (classify_excluded_instrument(symbol=etf_sym, name=etf_name, exchange=etf_exchange)
            == "ETF")
        assert (
            is_excluded_non_equity_instrument(symbol=etf_sym, name=etf_name, exchange=etf_exchange)
            is True)
    assert (
        classify_excluded_instrument(symbol="ACME", name="Acme Corp", security_type="ETF") == "ETF")
    for mmf_sym in ("SPAXX", "VMFXX", "SWVXX", "TSTXX", "FDRXX"):
        assert classify_excluded_instrument(symbol=mmf_sym) == "MONEY_MARKET_FUND"
        assert is_excluded_non_equity_instrument(symbol=mmf_sym) is True
    for mmf_sym, mmf_name in (("SGOV", "iShares 0-3 Month Treasury Bond ETF"),
        ("BIL", "SPDR Bloomberg 1-3 Month T-Bill ETF"), ("SHV", "iShares Short Treasury Bond ETF"),
        ("XYZZX", "Fidelity Government Money Market Fund"),
        ("CSHF", "BLK CSH FND TREASURY SL AGENCY"), ("MMKT", "Vanguard Federal Money Market Fund"),
        ("ULST", "SPDR SSGA Ultra Short-Term Bond ETF")):
        classified = classify_excluded_instrument(symbol=mmf_sym, name=mmf_name)
        assert classified in ("MONEY_MARKET_FUND", "BOND_FUND")
        assert is_excluded_non_equity_instrument(symbol=mmf_sym, name=mmf_name) is True
    assert (classify_excluded_instrument( symbol="ACME", name="Acme Liquidity",
        asset_class="Money Market", ) == "MONEY_MARKET_FUND")
    assert (classify_excluded_instrument( symbol="MMFA", name="Institutional Cash Fund",
        attributes=["money_market"], ) == "MONEY_MARKET_FUND")
    for bond_sym, bond_name in (("TLT", "iShares 20+ Year Treasury Bond ETF"),
        ("IEF", "iShares 7-10 Year Treasury Bond ETF"),
        ("SHY", "iShares 1-3 Year Treasury Bond ETF"),
        ("AGG", "iShares Core U.S. Aggregate Bond ETF"), ("BND", "Vanguard Total Bond Market ETF"),
        ("LQD", "iShares iBoxx $ Investment Grade Corporate Bond ETF"),
        ("HYG", "iShares iBoxx $ High Yield Corporate Bond ETF"),
        ("MUB", "iShares National Muni Bond ETF"), ("TIP", "iShares TIPS Bond ETF"),
        ("BONDX", "Vanguard Intermediate-Term Corporate Bond Fund"),
        ("MUNX", "PIMCO Municipal Income Trust")):
        assert classify_excluded_instrument(symbol=bond_sym, name=bond_name) == "BOND_FUND"
        assert is_excluded_non_equity_instrument(symbol=bond_sym, name=bond_name) is True
    assert (classify_excluded_instrument( symbol="FIXD", name="Fixed Income Portfolio",
        asset_class="Fixed Income", ) == "BOND_FUND")
    assert (classify_excluded_instrument( symbol="BNDA", name="Acme Treasury Portfolio",
        attributes=["fixed_income"], ) == "BOND_FUND")
    assert has_operating_company_name("Apple Inc.") is True
    assert has_operating_company_name("Vertex Pharmaceuticals Incorporated") is True
    assert has_operating_company_name("Synthetic Momentum Basket") is False
    assert has_operating_company_name(None) is False
    assert (classify_excluded_instrument( symbol="BASK", name="US Dynamic Alpha Basket",
        asset_class="us_equity", exchange="NYSE", ) == "ETF")
    assert (classify_excluded_instrument( symbol="ARCA1", name="Arca Listed Vehicle Inc.",
        asset_class="us_equity", exchange="ARCA", ) == "ETF")
    assert (classify_excluded_instrument( symbol="PTPX", name="Publicly Traded Partnership LP",
        asset_class="us_equity", exchange="NYSE", attributes=["ptp_no_exception"], ) == "ETF")
    for equity_sym, equity_name in (
        ("AAPL", "Apple Inc."), ("MSFT", "Microsoft Corporation"), ("NVDA", "NVIDIA Corporation"),
        ("BRK-B", "Berkshire Hathaway Inc. Class B"), ("MOG-A", "Moog Inc. Class A"),
        ("GKOS", "Glaukos Corporation"), ("ETN", "Eaton Corporation plc"),
        ("BILL", "BILL Holdings, Inc."), ("FND", "Floor & Decor Holdings, Inc."),
        ("BLK", "BlackRock, Inc."), ("IVZ", "Invesco Ltd."), ("WT", "WisdomTree, Inc."),
        ("SCHW", "The Charles Schwab Corporation"), ("STT", "State Street Corporation"),
        ("O", "Realty Income Corporation"), ("NTRS", "Northern Trust Corporation"),
        ("DLR", "Digital Realty Trust, Inc.")):
        assert (classify_excluded_instrument( symbol=equity_sym, name=equity_name,
            asset_class="us_equity", security_type=None, exchange="NYSE", attributes=[],
            require_operating_company_name=True, ) is None
        ), f"Operating company {equity_sym} ({equity_name}) should not be excluded"
        assert (is_excluded_non_equity_instrument(symbol=equity_sym, name=None,
                asset_class=float("nan"),  # type: ignore[arg-type]
                security_type=None, exchange=None, attributes=None) is False)
def test_alpaca_asset_and_universe_discovery_excludes_etfs_mmfs_and_bond_funds() -> None:
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD", secret_key="test_secret_key_value", feed="iex")
    mock_assets = [
        { "symbol": "AAPL", "name": "Apple Inc. Common Stock", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "NASDAQ", "attributes": [], }, { "symbol": "ETN",
        "name": "Eaton Corp. plc", "status": "active", "tradable": True, "class": "us_equity",
        "exchange": "NYSE", "attributes": [], }, { "symbol": "GKOS", "name": "Glaukos Corporation",
        "status": "active", "tradable": True, "class": "us_equity", "exchange": "NYSE",
        "attributes": [], }, { "symbol": "SPY", "name": "SPDR S&P 500 ETF Trust",
        "status": "active", "tradable": True, "class": "us_equity", "exchange": "ARCA",
        "attributes": [], }, { "symbol": "NEWETF",
        "name": "Invesco NextGen AI Exchange Traded Fund", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "NASDAQ", "attributes": [], }, { "symbol": "SGOV",
        "name": "iShares 0-3 Month Treasury Bond ETF", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "ARCA", "attributes": [], }, { "symbol": "SPAXX",
        "name": "Fidelity Government Money Market Fund", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "NASDAQ", "attributes": [], }, { "symbol": "TLT",
        "name": "iShares 20+ Year Treasury Bond ETF", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "NASDAQ", "attributes": [], }, { "symbol": "BNDF",
        "name": "Vanguard Total Corporate Bond Fund", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "NYSE", "attributes": [], }, { "symbol": "NONOP",
        "name": "Synthetic Momentum Basket", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "NYSE", "attributes": [], }, { "symbol": "PTPX",
        "name": "Energy Infrastructure Partners LP", "status": "active", "tradable": True,
        "class": "us_equity", "exchange": "NYSE", "attributes": ["ptp_no_exception"], }]
    mock_snapshots = {
        "AAPL": {"dailyBar": {"c": 220.0, "v": 20_000.0}, "prevDailyBar": {"c": 218.0, "v": 19_000.0}},
        "ETN": {"dailyBar": {"c": 310.0, "v": 10_000.0}, "prevDailyBar": {"c": 308.0, "v": 9_500.0}},
        "GKOS": {"dailyBar": {"c": 120.0, "v": 3_000.0}, "prevDailyBar": {"c": 118.0, "v": 2_800.0}},
        "SPY": {"dailyBar": {"c": 580.0, "v": 100_000.0}, "prevDailyBar": {"c": 579.0, "v": 95_000.0}},
        "SGOV": {"dailyBar": {"c": 100.0, "v": 50_000.0}, "prevDailyBar": {"c": 100.0, "v": 50_000.0}},
        "TLT": {"dailyBar": {"c": 92.0, "v": 40_000.0}, "prevDailyBar": {"c": 91.5, "v": 38_000.0}},
        "NONOP": {"dailyBar": {"c": 85.0, "v": 30_000.0}, "prevDailyBar": {"c": 84.5, "v": 28_000.0}},
        "PTPX": {"dailyBar": {"c": 45.0, "v": 25_000.0}, "prevDailyBar": {"c": 44.5, "v": 24_000.0}},
    }
    def _fake_request_json(url: str, params: dict, context_label: str):
        if url == AlpacaDataProvider.ASSETS_URL:
            return mock_assets
        if url == AlpacaDataProvider.SNAPSHOTS_URL:
            requested_syms = set(str(params.get("symbols", "")).split(","))
            for excluded_sym in ("SPY", "NEWETF", "SGOV", "SPAXX", "TLT", "BNDF", "NONOP", "PTPX"):
                assert excluded_sym not in requested_syms
            return {k: v for k, v in mock_snapshots.items() if k in requested_syms}
        raise AssertionError(f"Unexpected URL: {url}")
    with patch.object(provider, "_request_json_with_retry" if hasattr(provider, "_request_json_with_retry") else "_request_json_with_backoff", side_effect=_fake_request_json):
        discovered = provider.discover_liquid_universe()
    assert discovered["SP_400"] == ["AAPL", "ETN"]
    assert discovered["RUT_2000"] == ["GKOS"]
    all_discovered = set(discovered["SP_400"]) | set(discovered["RUT_2000"])
    assert all_discovered.isdisjoint({"SPY", "NEWETF", "SGOV", "SPAXX", "TLT", "BNDF", "NONOP", "PTPX"})
def test_stockanalysis_and_ishares_parsers_filter_etfs_mmfs_and_bond_funds() -> None:
    payload = _sample_stockanalysis_data_json()
    pool = payload["nodes"][2]["data"]
    row_indices = pool[3]
    base_idx = len(pool)
    pool.extend([
        {"no": base_idx + 1, "s": base_idx + 2, "n": base_idx + 3, "holdingWeight": base_idx + 4, "holdingShares": base_idx + 5, "price": base_idx + 6},
        6, "SGOV", "iShares 0-3 Month Treasury Bond ETF", 0.15, 50000, 100.0,
        {"no": base_idx + 8, "s": base_idx + 9, "n": base_idx + 10, "holdingWeight": base_idx + 11, "holdingShares": base_idx + 12, "price": base_idx + 13},
        7, "TSTXX", "BlackRock Liquidity Treasury Money Market Fund", 0.08, 100000, 1.0,
        {"no": base_idx + 15, "s": base_idx + 16, "n": base_idx + 17, "holdingWeight": base_idx + 18, "holdingShares": base_idx + 19, "price": base_idx + 20},
        8, "TLT", "iShares 20+ Year Treasury Bond ETF", 0.05, 10000, 92.0, ])
    row_indices.extend([base_idx, base_idx + 7, base_idx + 14])
    json_holdings = YFinanceMarketDataProvider._parse_stockanalysis_data_json(payload)
    assert [h.symbol for h in json_holdings] == ["GKOS", "MOG-A", "BRK-B"]
    html_with_funds = """
    <!doctype html>
    <html>
      <body>
        <table>
          <thead>
            <tr><th>No.</th><th>Symbol</th><th>Name</th><th>% Weight</th><th>Shares</th><th>Stock Price</th></tr>
          </thead>
          <tbody>
            <tr><td>1</td><td>GKOS</td><td>Glaukos Corporation</td><td>0.53%</td><td>1,513,486</td><td>$264.06</td></tr>
            <tr><td>2</td><td>SPY</td><td>SPDR S&P 500 ETF Trust</td><td>0.20%</td><td>10,000</td><td>$580.00</td></tr>
            <tr><td>3</td><td>SPAXX</td><td>Fidelity Government Money Market Fund</td><td>0.10%</td><td>50,000</td><td>$1.00</td></tr>
            <tr><td>4</td><td>AGG</td><td>iShares Core U.S. Aggregate Bond ETF</td><td>0.09%</td><td>20,000</td><td>$98.00</td></tr>
          </tbody>
        </table>
      </body>
    </html>
    """
    html_holdings = YFinanceMarketDataProvider._parse_stockanalysis_holdings_html(html_with_funds)
    assert [h.symbol for h in html_holdings] == ["GKOS"]
    csv_with_funds = "\n".join([ "iShares Russell 2000 ETF",
        "Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,Exchange,Currency",
        '"GKOS","GLAUKOS CORP","Health Care","Equity","399,363,815.88","0.53","399,363,815.88","1,512,398.00","264.06","United States","NYSE","USD"',
        '"XTSLA","BLK CSH FND TREASURY SL AGENCY","Cash and/or Derivatives","Equity","10,000,000.00","0.10","10,000,000.00","10,000,000.00","1.00","United States","-","USD"',
        '"TLT","ISHARES 20+ YEAR TREASURY BOND ETF","Fixed Income","Equity","5,000,000.00","0.05","5,000,000.00","50,000.00","100.00","United States","NASDAQ","USD"',
        '"IWM","ISHARES RUSSELL 2000 ETF","Financials","Equity","5,000,000.00","0.05","5,000,000.00","25,000.00","200.00","United States","ARCA","USD"',
        ])
    csv_holdings = YFinanceMarketDataProvider._parse_ishares_holdings_csv(csv_with_funds)
    assert [h.symbol for h in csv_holdings] == ["GKOS"]
def test_local_fallback_and_pipeline_and_orchestrator_exclude_non_equity_funds_while_syncing_benchmarks(
    tmp_path: Path) -> None:
    constituents_dir = tmp_path / "config" / "constituents"
    constituents_dir.mkdir(parents=True, exist_ok=True)
    (constituents_dir / "SP_400.csv").write_text(
        "ticker,name,sector\n" "GKOS,Glaukos Corporation,Health Care\n"
        "ETN,Eaton Corporation plc,Industrials\n" "SPY,SPDR S&P 500 ETF Trust,ETF\n"
        "SGOV,iShares 0-3 Month Treasury Bond ETF,Money Market\n"
        "TLT,iShares 20+ Year Treasury Bond ETF,Fixed Income\n"
        "SPAXX,Fidelity Government Money Market Fund,Cash\n"
        "BNDX,Vanguard Total International Bond ETF,Bond Fund\n", encoding="utf-8")
    settings = get_settings().model_copy(
        update={ "base_dir": tmp_path, "parquet_data_dir": tmp_path / "data" / "parquet_cache",
        "virtual_portfolio_path": tmp_path / "data" / "state" / "virtual_portfolio.json",
        "data_dir": tmp_path / "data", "parquet_cache_dir": tmp_path / "data" / "parquet_cache",
        "state_dir": tmp_path / "data" / "state", "logs_dir": tmp_path / "logs", })
    settings.ensure_directories()
    yf_market_provider = YFinanceMarketDataProvider(settings=settings)
    sp400_cfg = IndexConfigSchema(
        index_id="SP_400", display_name="S&P MidCap 400", benchmark_ticker="MDY",
        tier=IndexTier.MID_CAP, k_stop_atr=2.0, k_profit_atr=5.0)
    fallback_loaded = yf_market_provider._load_local_fallback_constituents(sp400_cfg)
    assert fallback_loaded == ["GKOS", "ETN"]
    class _StubMarketDataProvider(MarketDataProvider):
        def __init__(self) -> None:
            self.fetched_ohlcv_batches: List[List[str]] = []
        def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
            return ["GKOS", "ETN", "SPY", "QQQ", "SPAXX", "SGOV", "BIL", "SHV"]
        def fetch_daily_ohlcv_batch(self, tickers: Sequence[str], start_date: date, end_date: date,
        ) -> Dict[str, pd.DataFrame]:
            batch_list = list(tickers)
            self.fetched_ohlcv_batches.append(batch_list)
            dates = pd.date_range(end=end_date, periods=30, freq="B")
            out: Dict[str, pd.DataFrame] = {}
            for sym in batch_list:
                if sym in {"SGOV", "BIL", "SHV"}:
                    out[sym] = pd.DataFrame(
                        { "Open": np.full(len(dates), 100.00), "High": np.full(len(dates), 100.05),
                        "Low": np.full(len(dates), 99.95), "Close": np.full(len(dates), 100.00),
                        "Volume": np.full(len(dates), 500_000.0), }, index=dates)
                else:
                    out[sym] = pd.DataFrame(
                        { "Open": np.full(len(dates), 100.0), "High": np.full(len(dates), 102.0),
                        "Low": np.full(len(dates), 99.0), "Close": np.full(len(dates), 101.0),
                        "Volume": np.full(len(dates), 250_000.0), }, index=dates)
            return out
        def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
            return {t: 0.0005 for t in tickers}
    stub_provider = _StubMarketDataProvider()
    repo = ParquetMarketDataRepository(settings=settings)
    pipeline = DataIngestionPipeline(provider=stub_provider, repository=repo, settings=settings)
    synced_constituents = pipeline.sync_universe_ohlcv(
        active_indices={"SP_400": sp400_cfg}, excluded_tickers=set(), as_of_date=date(2026, 11, 24))
    assert synced_constituents == {"SP_400": ["GKOS", "ETN"]}
    fetched_flat = {sym for batch in stub_provider.fetched_ohlcv_batches for sym in batch}
    assert "SPY" not in fetched_flat
    assert "QQQ" not in fetched_flat
    assert "SPAXX" not in fetched_flat
    assert "MDY" in fetched_flat
    class _StubBaseProvider(BaseMarketDataProvider):
        provider_name = "stub_base"
        def fetch_index_constituents(self, index_id: str) -> List[str]:
            if index_id == "SP_400":
                return ["GKOS", "ETN", "SPY", "QQQ", "VMFXX"]
            return ["MOG-A", "IWM", "SPAXX", "DIA"]
        def fetch_ohlcv_batch(self, tickers: List[str], start_date: date, end_date_inclusive: date,
        ) -> pd.DataFrame:
            records = []
            for d_offset in range(10):
                d = end_date_inclusive - timedelta(days=d_offset)
                for sym in tickers:
                    records.append(
                        { "date": pd.Timestamp(d), "ticker": sym, "open": 50.0, "high": 52.0,
                        "low": 49.0, "close": 51.0, "volume": 100_000.0, "dividends": 0.0,
                        "splits": 0.0, })
            return pd.DataFrame.from_records(records).set_index(["date", "ticker"]).sort_index()
    orchestrator = SmartSlidingWindowOrchestrator(provider=_StubBaseProvider(),
        cache_path=tmp_path / "data" / "cache" / "market_data_window.parquet",
        universe_path=tmp_path / "data" / "cache" / "active_universe.json",
        excluded_tickers_path=tmp_path / "config" / "excluded_tickers.txt")
    tiers = orchestrator.refresh_dynamic_universe()
    assert tiers == {"SP_400": ["GKOS", "ETN"], "RUT_2000": ["MOG-A"]}
    window_df = orchestrator.sync_market_data_window(as_of_date=date(2026, 11, 24))
    synced_window_tickers = set(window_df.index.get_level_values("ticker").unique())
    assert synced_window_tickers == {"GKOS", "ETN", "MOG-A", "IWM", "MDY"}
def test_quantitative_atr_to_close_price_action_gate_rejects_low_volatility_mmfs_and_bond_funds() -> None:
    assert MIN_ATR_TO_CLOSE_RATIO == pytest.approx(0.005)
    assert PrimaryScreeningEngine.MIN_ATR_TO_CLOSE_RATIO == pytest.approx(0.005)
    as_of = date(2026, 11, 24)
    dates = pd.date_range(end=as_of, periods=220, freq="B")
    n = len(dates)
    vol_oscillation = np.where(np.arange(n - 1) % 2 == 0, 580_000.0, 620_000.0)
    mmf_closes = np.linspace(100.0, 100.40, n)
    mmf_df = pd.DataFrame(
        {
            "Open": mmf_closes - 0.03,
            "High": mmf_closes + 0.06,
            "Low": mmf_closes - 0.06,
            "Close": mmf_closes,
            "Volume": np.concatenate([vol_oscillation, np.array([1_500_000.0])]),
        },
        index=dates,
    )
    assert is_low_volatility_non_equity_ohlcv(mmf_df) is True
    eq_closes = np.linspace(80.0, 120.0, n)
    eq_closes[-1] = 124.0
    eq_df = pd.DataFrame(
        {
            "Open": eq_closes - 0.60,
            "High": eq_closes + 1.20,
            "Low": eq_closes - 1.00,
            "Close": eq_closes,
            "Volume": np.concatenate([vol_oscillation, np.array([1_800_000.0])]),
        },
        index=dates,
    )
    assert is_low_volatility_non_equity_ohlcv(eq_df) is False
    bench_closes = np.linspace(90.0, 105.0, n)
    bench_df = pd.DataFrame(
        { "Open": bench_closes - 0.50, "High": bench_closes + 0.90, "Low": bench_closes - 0.80,
        "Close": bench_closes, "Volume": np.full(n, 2_000_000.0), }, index=dates)
    sp400_cfg = IndexConfigSchema(
        index_id="SP_400", display_name="S&P MidCap 400", benchmark_ticker="MDY",
        tier=IndexTier.MID_CAP, min_price=5.0, min_adv_30d=100_000.0, k_stop_atr=2.0,
        k_profit_atr=5.0)
    engine = PrimaryScreeningEngine()
    signals = engine.screen_index_universe(
        ohlcv_map={ "SGOV": mmf_df, "SHV": mmf_df.copy(), "BIL": mmf_df.copy(), "GKOS": eq_df, },
        benchmark_df=bench_df, index_cfg=sp400_cfg, as_of_date=as_of,
        spread_map={"SGOV": 0.0001, "SHV": 0.0001, "BIL": 0.0001, "GKOS": 0.0005})
    signal_tickers = [s.ticker for s in signals]
    assert signal_tickers == ["GKOS"]
    for low_vol_sym in ("SGOV", "SHV", "BIL"):
        audit_rec = engine.last_screen_audit_records[low_vol_sym]
        assert audit_rec.decision_status == "REJECTED_LIQUIDITY_GATE"
        assert "ATR/Close ratio" in audit_rec.rejection_reason
        assert ("low-volatility money market / bond fund price-action gate"
            in audit_rec.rejection_reason)
    multi_frames = []
    for sym, frame in (("SGOV", mmf_df), ("GKOS", eq_df), ("MDY", bench_df)):
        f_copy = frame.rename(
            columns={ "Open": "open", "High": "high", "Low": "low", "Close": "close",
            "Volume": "volume", }).copy()
        f_copy["date"] = f_copy.index
        f_copy["ticker"] = sym
        multi_frames.append(f_copy.set_index(["date", "ticker"]))
    multi_df = pd.concat(multi_frames, axis=0).sort_index()
    vec_engine = VectorizedFeatureEngine()
    featured_multi = vec_engine.compute_universe_features(multi_df, as_of_date=as_of)
    vec_signals = vec_engine.screen_index_candidates(
        featured_df=featured_multi, index_cfg=sp400_cfg, constituent_tickers=["SGOV", "GKOS"],
        as_of_date=as_of)
    assert [s.ticker for s in vec_signals] == ["GKOS"]


def test_parquet_repository_load_ohlcv_max_bars_and_delta_sync_universe_ohlcv(
    tmp_path: Path,
) -> None:
    settings = SystemSettings(
        base_dir=tmp_path,
        parquet_data_dir=tmp_path / "data" / "parquet",
        virtual_portfolio_path=tmp_path / "data" / "virtual_portfolio.json",
        index_registry_path=tmp_path / "config" / "index_registry.json",
    )
    settings.ensure_directories()
    repo = ParquetMarketDataRepository(settings=settings)

    t0 = date(2026, 11, 23)
    t1 = date(2026, 11, 24)
    initial_dates = pd.date_range(end=t0, periods=60, freq="B")
    initial_df = pd.DataFrame(
        {
            "Open": np.full(len(initial_dates), 100.0),
            "High": np.full(len(initial_dates), 102.0),
            "Low": np.full(len(initial_dates), 99.0),
            "Close": np.full(len(initial_dates), 101.0),
            "Volume": np.full(len(initial_dates), 300_000.0),
        },
        index=initial_dates,
    )
    repo.save_ohlcv("GKOS", initial_df)
    repo.save_ohlcv("MDY", initial_df)

    sliced_max_bars = repo.load_ohlcv("GKOS", max_bars=30, as_of_date=t0)
    assert sliced_max_bars is not None
    assert len(sliced_max_bars) == 30
    assert sliced_max_bars.index[-1].date() == t0

    earlier_cutoff = initial_dates[-10].date()
    sliced_as_of = repo.load_ohlcv("GKOS", max_bars=15, as_of_date=earlier_cutoff)
    assert sliced_as_of is not None
    assert len(sliced_as_of) == 15
    assert sliced_as_of.index[-1].date() == earlier_cutoff

    with pytest.raises(Exception):
        repo.load_ohlcv("GKOS", max_bars=0)

    sp400_cfg = IndexConfigSchema(
        index_id="SP_400",
        display_name="S&P MidCap 400",
        benchmark_ticker="MDY",
        tier=IndexTier.MID_CAP,
        min_price=5.0,
        min_adv_30d=100_000.0,
        k_stop_atr=2.0,
        k_profit_atr=5.0,
    )

    class _DeltaStubProvider(MarketDataProvider):
        def __init__(self) -> None:
            self.calls: List[Tuple[List[str], date, date]] = []

        def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
            return ["GKOS", "SGOV"]

        def fetch_daily_ohlcv_batch(
            self,
            tickers: Sequence[str],
            start_date: date,
            end_date: date,
        ) -> Dict[str, pd.DataFrame]:
            batch = list(tickers)
            self.calls.append((batch, start_date, end_date))
            dates = pd.date_range(start=start_date, end=end_date, freq="B")
            out: Dict[str, pd.DataFrame] = {}
            for sym in batch:
                if sym == "SGOV":
                    out[sym] = pd.DataFrame(
                        {
                            "Open": np.full(len(dates), 100.00),
                            "High": np.full(len(dates), 100.04),
                            "Low": np.full(len(dates), 99.96),
                            "Close": np.full(len(dates), 100.00),
                            "Volume": np.full(len(dates), 400_000.0),
                        },
                        index=dates,
                    )
                else:
                    out[sym] = pd.DataFrame(
                        {
                            "Open": np.full(len(dates), 100.0),
                            "High": np.full(len(dates), 102.0),
                            "Low": np.full(len(dates), 99.0),
                            "Close": np.full(len(dates), 101.0),
                            "Volume": np.full(len(dates), 300_000.0),
                        },
                        index=dates,
                    )
            return out

        def fetch_current_quotes_spread_proxy(
            self,
            tickers: Sequence[str],
        ) -> Dict[str, float]:
            return {t: 0.0005 for t in tickers}

    low_vol_initial = pd.DataFrame(
        {
            "Open": np.full(len(initial_dates), 100.00),
            "High": np.full(len(initial_dates), 100.04),
            "Low": np.full(len(initial_dates), 99.96),
            "Close": np.full(len(initial_dates), 100.00),
            "Volume": np.full(len(initial_dates), 400_000.0),
        },
        index=initial_dates,
    )
    repo.save_ohlcv("SGOV", low_vol_initial)

    delta_provider = _DeltaStubProvider()
    pipeline = DataIngestionPipeline(
        provider=delta_provider,
        repository=repo,
        settings=settings,
    )
    synced = pipeline.sync_universe_ohlcv(
        active_indices={"SP_400": sp400_cfg},
        excluded_tickers=set(),
        as_of_date=t1,
    )
    assert synced == {"SP_400": ["GKOS"]}
    assert repo.load_ohlcv("SGOV") is None
    gkos_after_delta = repo.load_ohlcv("GKOS", max_bars=5, as_of_date=t1)
    assert gkos_after_delta is not None
    assert len(gkos_after_delta) == 5
    assert gkos_after_delta.index[-1].date() == t1


def test_etf_asset_class_whitelist_production_v3_defaults_and_opt_out(
    tmp_path: Path,
) -> None:
    from src.schemas import EXPERIMENT_ETF_ASSET_CLASS_WHITELIST, EXPERIMENT_ETF_PRUNED_WHITELIST

    # 1. Production V3 default: pruned 6-ETF C2 sleeve enabled with 2 dedicated slots
    prod_settings = get_settings().model_copy(update={"base_dir": tmp_path})
    assert prod_settings.enable_etf_asset_class_whitelist is True
    assert prod_settings.active_asset_class_whitelist == frozenset(EXPERIMENT_ETF_PRUNED_WHITELIST)
    assert prod_settings.etf_sleeve_dedicated_slots == 2
    assert prod_settings.etf_sleeve_bear_regime_only is False

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "excluded_tickers.txt").write_text(
        "DBC\nUSO\nCOPX\nSLV\nXLF\nXLU\nGLD\nTLT\nUUP\nSPY\nOLD_DEAD\n",
        encoding="utf-8",
    )

    prod_pipeline = DataIngestionPipeline(settings=prod_settings)
    prod_denylist = prod_pipeline._load_excluded_tickers_denylist()
    # The 6 promoted C2 ETFs are exempted; dropped/non-whitelisted ETFs remain strictly excluded
    for sym in EXPERIMENT_ETF_PRUNED_WHITELIST:
        assert sym not in prod_denylist
    assert {"GLD", "TLT", "UUP", "SPY", "OLD_DEAD"} <= prod_denylist

    # 2. Explicitly disabling whitelist re-excludes all ETFs identically to baseline
    disabled_settings = prod_settings.model_copy(
        update={"enable_etf_asset_class_whitelist": False}
    )
    assert disabled_settings.active_asset_class_whitelist == frozenset()
    disabled_pipeline = DataIngestionPipeline(settings=disabled_settings)
    disabled_denylist = disabled_pipeline._load_excluded_tickers_denylist()
    assert {"DBC", "USO", "COPX", "SLV", "XLF", "XLU", "GLD", "TLT", "UUP", "SPY", "OLD_DEAD"} <= disabled_denylist
    assert classify_excluded_instrument(symbol="XLF", name="Financial Select Sector SPDR Fund", exchange="ARCA") == "ETF"
    assert is_excluded_non_equity_instrument(symbol="GLD", name="SPDR Gold Trust", exchange="ARCA") is True

    # 3. Custom 14-ticker staging override still works cleanly when configured
    exp_settings = prod_settings.model_copy(
        update={
            "environment": "staging",
            "enable_etf_asset_class_whitelist": True,
            "etf_asset_class_whitelist": EXPERIMENT_ETF_ASSET_CLASS_WHITELIST,
        }
    )
    wl = exp_settings.active_asset_class_whitelist
    assert len(wl) == 14
    assert wl == frozenset(EXPERIMENT_ETF_ASSET_CLASS_WHITELIST)

    exp_pipeline = DataIngestionPipeline(settings=exp_settings)
    exp_denylist = exp_pipeline._load_excluded_tickers_denylist()
    for sym in EXPERIMENT_ETF_ASSET_CLASS_WHITELIST:
        assert sym not in exp_denylist
        assert (
            classify_excluded_instrument(
                symbol=sym,
                name="SPDR Commodity ETF Trust",
                exchange="ARCA",
                security_type="ETF",
                whitelisted_symbols=wl,
            )
            is None
        )
        assert (
            is_excluded_non_equity_instrument(
                symbol=sym,
                name="SPDR Commodity ETF Trust",
                exchange="ARCA",
                security_type="ETF",
                whitelisted_symbols=wl,
            )
            is False
        )
    # Non-whitelisted ETFs and dead tickers remain strictly excluded
    assert "SPY" in exp_denylist
    assert "OLD_DEAD" in exp_denylist
    assert classify_excluded_instrument(symbol="SPY", whitelisted_symbols=wl) == "ETF"
    assert (
        classify_excluded_instrument(
            symbol="ARKK", name="ARK Innovation ETF", exchange="ARCA", whitelisted_symbols=wl
        )
        == "ETF"
    )


def test_whitelisted_etf_exempt_from_low_atr_hygiene_but_still_enforces_ohlcv_liquidity(
    tmp_path: Path,
) -> None:
    from src.schemas import EXPERIMENT_ETF_ASSET_CLASS_WHITELIST

    exp_settings = get_settings().model_copy(
        update={
            "base_dir": tmp_path,
            "environment": "staging",
            "enable_etf_asset_class_whitelist": True,
            "etf_asset_class_whitelist": EXPERIMENT_ETF_ASSET_CLASS_WHITELIST,
        }
    )
    engine = PrimaryScreeningEngine(settings=exp_settings)
    macro_cfg = IndexConfigSchema(
        index_id="MACRO_ETF",
        display_name="Macro Commodity & Sector ETFs",
        benchmark_ticker="SPY",
        tier=IndexTier.MID_CAP,
        min_price=5.0,
        min_adv_30d=500_000.0,
        max_relative_spread=0.006,
        volume_surge_multiplier=1.2,
        k_stop_atr=1.75,
        k_profit_atr=3.5,
        max_holding_bars=14,
        exempt_from_macro_regime_gate=True,
        is_asset_class_whitelist=True,
        static_tickers=list(EXPERIMENT_ETF_ASSET_CLASS_WHITELIST),
    )

    dates = pd.date_range(start="2024-01-02", periods=260, freq="B")
    as_of = dates[-1].date()

    # Flat benchmark SPY so RS > 0 for uptrending ETFs
    bench_close = np.linspace(450.0, 455.0, len(dates))
    bench_df = pd.DataFrame(
        {
            "Open": bench_close,
            "High": bench_close * 1.005,
            "Low": bench_close * 0.995,
            "Close": bench_close,
            "Volume": np.full(len(dates), 50_000_000.0),
        },
        index=dates,
    )

    def _make_uptrend_df(
        *,
        start_px: float,
        end_px: float,
        hl_spread_pct: float,
        base_vol: float,
        surge_vol: float,
        n_bars: int = 260,
    ) -> pd.DataFrame:
        idx = dates[-n_bars:]
        closes = np.linspace(start_px, end_px, n_bars)
        vols = np.full(n_bars, base_vol)
        vols[-1] = surge_vol
        return pd.DataFrame(
            {
                "Open": closes * (1.0 - hl_spread_pct * 0.2),
                "High": closes * (1.0 + hl_spread_pct),
                "Low": closes * (1.0 - hl_spread_pct),
                "Close": closes,
                "Volume": vols,
            },
            index=idx,
        )

    # UUP: low ATR/Close (~0.30% < 0.50% MMF threshold) -> MUST PASS because whitelisted
    uup_df = _make_uptrend_df(
        start_px=26.0, end_px=30.0, hl_spread_pct=0.0015, base_vol=1_200_000.0, surge_vol=2_400_000.0
    )
    # DBB: low ADV_30 (150k < 500k) -> MUST STILL BE REJECTED by liquidity gate
    dbb_df = _make_uptrend_df(
        start_px=18.0, end_px=24.0, hl_spread_pct=0.01, base_vol=150_000.0, surge_vol=300_000.0
    )
    # SLV: short history (80 bars < 120 MIN_REQUIRED_BARS) -> MUST STILL BE REJECTED by continuity gate
    slv_short_df = _make_uptrend_df(
        start_px=20.0, end_px=28.0, hl_spread_pct=0.01, base_vol=2_000_000.0, surge_vol=4_000_000.0, n_bars=80
    )
    # GLD: healthy uptrend, high liquidity -> MUST PASS and match precomputed fast-path identically
    gld_df = _make_uptrend_df(
        start_px=190.0, end_px=240.0, hl_spread_pct=0.008, base_vol=6_000_000.0, surge_vol=12_000_000.0
    )

    ohlcv_map = {"UUP": uup_df, "DBB": dbb_df, "SLV": slv_short_df, "GLD": gld_df}
    audits_direct: Dict[str, object] = {}
    signals_direct = engine.screen_index_universe(
        ohlcv_map=ohlcv_map,
        benchmark_df=bench_df,
        index_cfg=macro_cfg,
        as_of_date=as_of,
        audit_records=audits_direct,
    )
    passed_tickers = {s.ticker for s in signals_direct}
    assert passed_tickers == {"UUP", "GLD"}
    assert audits_direct["DBB"].decision_status == "REJECTED_LIQUIDITY_GATE"
    assert audits_direct["SLV"].decision_status == "REJECTED_LIQUIDITY_GATE"

    # Parity check: precomputed indicator arrays must produce bit-identical signals and scores
    precomputed = {
        tk: PrimaryScreeningEngine.build_precomputed_indicator_arrays(df, bench_df)
        for tk, df in ohlcv_map.items()
    }
    audits_fast: Dict[str, object] = {}
    signals_fast = engine.screen_index_universe(
        ohlcv_map={},
        benchmark_df=bench_df,
        index_cfg=macro_cfg,
        as_of_date=as_of,
        audit_records=audits_fast,
        precomputed_indicator_arrays=precomputed,
    )
    assert [(s.ticker, s.primary_score, s.close_price, s.atr_14) for s in signals_fast] == [
        (s.ticker, s.primary_score, s.close_price, s.atr_14) for s in signals_direct
    ]
    assert set(audits_fast.keys()) == set(audits_direct.keys())
    for tk in audits_direct:
        assert audits_fast[tk].decision_status == audits_direct[tk].decision_status


def test_dedicated_etf_sleeve_isolates_slots_and_heat_without_displacing_equities(
    tmp_path: Path,
) -> None:
    from src.quant_engine import TenantPortfolioReconciler
    from src.schemas import (
        DirectionalSignalSchema,
        EXPERIMENT_ETF_PRUNED_WHITELIST,
        MetaLabeledSignalSchema,
        VirtualPortfolioLedgerSchema,
        get_style_policy,
    )

    prod_settings = get_settings()
    assert prod_settings.etf_sleeve_bear_regime_only is False
    assert prod_settings.etf_sleeve_dedicated_slots == 2
    assert prod_settings.active_asset_class_whitelist == frozenset(EXPERIMENT_ETF_PRUNED_WHITELIST)

    c2_settings = get_settings().model_copy(
        update={
            "base_dir": tmp_path,
            "environment": "staging",
            "enable_etf_asset_class_whitelist": True,
            "etf_asset_class_whitelist": EXPERIMENT_ETF_PRUNED_WHITELIST,
            "etf_sleeve_dedicated_slots": 2,
            "enable_drawdown_risk_throttle": False,
        }
    )
    reconciler = TenantPortfolioReconciler(settings=c2_settings)
    policy = get_style_policy("sniper")  # max_open_positions=4, max_portfolio_heat=5%
    as_of = date(2024, 9, 13)

    ledger = VirtualPortfolioLedgerSchema(
        user_id="00000000-0000-4000-8000-000000000001",
        portfolio_name="Sniper C2 Test",
        lens_id="sniper",
        as_of_date=as_of,
        cash_balance=100_000.0,
        total_equity=100_000.0,
        peak_equity=100_000.0,
        max_risk_per_trade_pct=0.01,
        max_portfolio_heat_pct=policy.max_portfolio_heat_fraction,
        max_concurrent_positions=policy.max_open_positions,
        max_position_notional_pct=0.15,
        subscribed_indices=["RUT_2000", "SP_400", "MACRO_ETF"],
    )

    def _mk_sig(ticker: str, index_id: str, ev: float) -> MetaLabeledSignalSchema:
        prim = DirectionalSignalSchema(
            as_of_date=as_of,
            ticker=ticker,
            index_id=index_id,
            close_price=100.0,
            atr_14=5.0,
            adv_30d=2_000_000.0,
            estimated_relative_spread=0.001,
            vol_adj_momentum=2.0,
            volume_zscore=1.8,
            norm_relative_strength=0.90,
            primary_score=92.0,
        )
        return MetaLabeledSignalSchema(
            primary_signal=prim,
            backtest_lookback_days=500,
            historical_sample_size=20,
            historical_win_rate=0.60,
            avg_win_r_multiple=2.0,
            avg_loss_r_multiple=1.0,
            round_trip_cost_r_multiple=0.05,
            historical_ev_r_multiple=ev,
            meta_probability=0.70,
            meta_conviction_scalar=1.0,
            is_approved=True,
            initial_stop_price=92.5,
            take_profit_price=117.5,
            max_holding_bars=10,
        )

    # 3 ETF signals with HIGHER EV than 4 equity signals:
    # Equities MUST still receive all 4 equity slots, while ETFs receive exactly 2 dedicated slots (3rd ETF rejected).
    signals = [
        _mk_sig("DBC", "MACRO_ETF", ev=2.50),
        _mk_sig("USO", "MACRO_ETF", ev=2.40),
        _mk_sig("COPX", "MACRO_ETF", ev=2.30),
        _mk_sig("EQ1", "SP_400", ev=1.00),
        _mk_sig("EQ2", "SP_400", ev=0.95),
        _mk_sig("EQ3", "RUT_2000", ev=0.90),
        _mk_sig("EQ4", "RUT_2000", ev=0.85),
    ]
    opened = reconciler.allocate_new_signals(
        ledger=ledger,
        approved_signals=signals,
        as_of_date=as_of,
        style_policy=policy,
        apply_slippage=False,
    )
    opened_tickers = [p.ticker for p in opened]
    assert set(opened_tickers) == {"EQ1", "EQ2", "EQ3", "EQ4", "DBC", "USO"}
    assert "COPX" not in ledger.open_positions
    # Equities were allocated before ETFs
    assert opened_tickers[:4] == ["EQ1", "EQ2", "EQ3", "EQ4"]
    assert opened_tickers[4:] == ["DBC", "USO"]



