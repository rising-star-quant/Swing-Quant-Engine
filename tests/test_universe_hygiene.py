from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Dict, List, Sequence
from unittest.mock import patch

import httpx
import numpy as np
import pandas as pd
import pytest

from src.config import get_settings
from src.data_ingestion import (
    KNOWN_BOND_FUND_TICKERS,
    KNOWN_ETF_TICKERS,
    KNOWN_MONEY_MARKET_FUND_TICKERS,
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
    is_excluded_non_equity_instrument,
)
from src.schemas import IndexConfigSchema, IndexTier


def _make_rut_index_config() -> IndexConfigSchema:
    return IndexConfigSchema(
        index_id="RUT_2000",
        display_name="Russell 2000 Small-Cap Index",
        benchmark_ticker="IWM",
        tier=IndexTier.SMALL_CAP,
        k_stop_atr=2.0,
        k_profit_atr=6.0,
    )


def _sample_stockanalysis_data_json() -> dict:
    # Mirrors StockAnalysis's real SvelteKit __data.json devalue pool structure
    return {
        "type": "data",
        "nodes": [
            {"type": "data", "data": [{"theme": 1}, "light"]},
            {"type": "data", "data": [{"info": 1}, {"symbol": 2}, "iwm"]},
            {
                "type": "data",
                "data": [
                    {"holdingsTable": 1, "count": 2},
                    {"data": 3, "resultsCount": 2},
                    1971,
                    [4, 11, 18, 25, 32],
                    {"no": 5, "s": 6, "n": 7, "holdingWeight": 8, "holdingShares": 9, "price": 10},
                    1,
                    "$GKOS",
                    "Glaukos Corporation",
                    0.53,
                    1513486,
                    264.06,
                    {"no": 12, "s": 13, "n": 14, "holdingWeight": 15, "holdingShares": 16, "price": 17},
                    2,
                    "$MOG.A",
                    "Moog Inc.",
                    0.34,
                    751850,
                    336.72,
                    {"no": 19, "s": 20, "n": 21, "holdingWeight": 22, "holdingShares": 23, "price": 24},
                    3,
                    "BRK.B",
                    "Berkshire Hathaway Inc.",
                    0.22,
                    1000,
                    450.0,
                    {"no": 26, "s": 27, "n": 28, "holdingWeight": 29, "holdingShares": 30, "price": 31},
                    4,
                    "-",
                    "USD Cash Collateral",
                    0.10,
                    0,
                    1.0,
                    {"no": 33, "s": 34, "n": 35, "holdingWeight": 36, "holdingShares": 37, "price": 38},
                    5,
                    "OTCPK:TEST",
                    "Foreign OTC Holding",
                    0.05,
                    100,
                    10.0,
                ],
            },
        ],
    }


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
    lines = [
        "iShares Russell 2000 ETF",
        'Fund Holdings as of,"Nov 27, 2026"',
        'Inception Date,"May 22, 2000"',
        "",
        "Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,Exchange,Currency",
        '"GKOS","GLAUKOS","Health Care","Equity","399,363,815.88","0.53","399,363,815.88","1,512,398.00","264.06","United States","NYSE","USD"',
        '"MOG A","MOOG INC CLASS A","Industrials","Equity","253,000,000.00","0.34","253,000,000.00","751,850.00","336.72","United States","NYSE","USD"',
        '"USD","USD CASH","Cash and/or Derivatives","Cash","10,000,000.00","0.01","10,000,000.00","10,000,000.00","1.00","United States","-","USD"',
        '"2200964D","INTERNAL CUSIP","Other","Equity","100.00","0.00","100.00","100.00","1.00","United States","-","USD"',
        '"-","BLACKROCK CASH","Cash","Equity","100.00","0.00","100.00","100.00","1.00","United States","-","USD"',
    ]
    # Generate unique valid 4-letter synthetic equity symbols up to equity_count total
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
        "Local config/constituents/RUT.csv must not exist; IWM holdings are fetched live."
    )


def test_stockanalysis_data_json_parser_normalizes_symbols_and_fields() -> None:
    holdings = YFinanceMarketDataProvider._parse_stockanalysis_data_json(
        _sample_stockanalysis_data_json()
    )

    assert [h.symbol for h in holdings] == ["GKOS", "MOG-A", "BRK-B"]
    assert holdings[0] == ETFConstituentHolding(
        symbol="GKOS",
        name="Glaukos Corporation",
        rank=1,
        weight_pct=0.53,
        shares=1513486.0,
        price=264.06,
        market_value=round(1513486.0 * 264.06, 2),
    )
    assert holdings[1].symbol == "MOG-A"
    assert holdings[1].weight_pct == 0.34
    assert holdings[2].symbol == "BRK-B"


def test_stockanalysis_html_table_parser_normalizes_symbols_and_fields() -> None:
    holdings = YFinanceMarketDataProvider._parse_stockanalysis_holdings_html(
        _sample_stockanalysis_html()
    )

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
            # Simulates live StockAnalysis free-tier truncation (< 1500 tickers)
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
    assert request_calls == [
        YFinanceMarketDataProvider.STOCKANALYSIS_IWM_DATA_URL,
        YFinanceMarketDataProvider.STOCKANALYSIS_IWM_HOLDINGS_URL,
        YFinanceMarketDataProvider.ISHARES_IWM_HOLDINGS_CSV_URL,
    ]


def test_fetch_iwm_enforces_hard_minimum_1500_and_never_reads_local_csv(tmp_path: Path) -> None:
    # Plant a decoy local RUT.csv to prove it is strictly ignored even when present on disk
    decoy_dir = tmp_path / "config" / "constituents"
    decoy_dir.mkdir(parents=True, exist_ok=True)
    (decoy_dir / "RUT.csv").write_text("ticker,name,sector\nFAKE,Fake Corp,Tech\n", encoding="utf-8")

    settings = get_settings().model_copy(update={"base_dir": tmp_path})
    provider = YFinanceMarketDataProvider(settings=settings)
    cfg = _make_rut_index_config()

    # Case 1: All live endpoints fail
    with patch.object(
        provider,
        "_http_get_with_retry",
        side_effect=DataIngestionError("Simulated live network outage"),
    ):
        with pytest.raises(DataIngestionError, match="local CSV fallback is disabled"):
            provider.fetch_index_constituents(cfg)

    # Case 2: All live endpoints return truncated lists (< 1500)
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
            api_key="PKTEST1234567890ABCD",
            secret_key="test_secret_key_value",
            feed="iex",
        )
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
    responses = [
        httpx.Response(503, request=req, text="Service Unavailable"),
        httpx.Response(200, request=req, text=json.dumps(_sample_stockanalysis_data_json())),
    ]

    with (
        patch.object(httpx.Client, "get", side_effect=responses),
        patch("src.data_ingestion.time.sleep", return_value=None),
    ):
        resp = provider._http_get_with_retry(
            url=url,
            headers={"User-Agent": YFinanceMarketDataProvider.HTTP_USER_AGENT},
            max_retries=2,
            base_backoff_sec=0.01,
        )

    assert resp.status_code == 200


def test_excluded_tickers_denylist_parses_comments_and_normalizes(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "excluded_tickers.txt").write_text(
        "# Permanently delisted or acquired tickers\n"
        "SPSX  # typo symbol\n"
        "brk.b\n"
        "\n"
        "OLD1\n",
        encoding="utf-8",
    )

    settings = get_settings().model_copy(update={"base_dir": tmp_path})
    pipeline = DataIngestionPipeline(settings=settings)
    denylist = pipeline._load_excluded_tickers_denylist()

    assert denylist == {"SPSX", "BRK-B", "OLD1"}


def test_classify_excluded_instrument_filters_etfs_money_market_and_bond_funds() -> None:
    # 1. ETFs (by ticker, by name, and by asset_class/security_type)
    for etf_sym in ("SPY", "QQQ", "IWM", "MDY", "ARKK", "SOXL", "TQQQ", "SQQQ", "IBIT", "XLF"):
        assert etf_sym in KNOWN_ETF_TICKERS
        assert classify_excluded_instrument(symbol=etf_sym) == "ETF"
        assert is_excluded_non_equity_instrument(symbol=etf_sym) is True

    assert (
        classify_excluded_instrument(
            symbol="ACME",
            name="iShares Russell 2500 Growth ETF",
        )
        == "ETF"
    )
    assert (
        classify_excluded_instrument(
            symbol="ACME",
            name="ProShares UltraPro 3x Leveraged Bull Shares",
        )
        == "ETF"
    )
    assert (
        classify_excluded_instrument(
            symbol="ACME",
            name="Acme Corp",
            security_type="ETF",
        )
        == "ETF"
    )

    # 2. Money Market Funds (by ticker, 5-letter -XX suffix, and cash/money-market name phrases)
    for mmf_sym in ("SGOV", "BIL", "SHV", "TBIL", "GBIL", "SPAXX", "VMFXX", "SWVXX", "TSTXX"):
        assert classify_excluded_instrument(symbol=mmf_sym) == "MONEY_MARKET_FUND"
        assert is_excluded_non_equity_instrument(symbol=mmf_sym) is True
        if len(mmf_sym) <= 4:
            assert mmf_sym in KNOWN_MONEY_MARKET_FUND_TICKERS

    assert (
        classify_excluded_instrument(
            symbol="XYZZX",
            name="Fidelity Government Money Market Fund",
        )
        == "MONEY_MARKET_FUND"
    )
    assert (
        classify_excluded_instrument(
            symbol="CSHF",
            name="BLK CSH FND TREASURY SL AGENCY",
        )
        == "MONEY_MARKET_FUND"
    )
    assert (
        classify_excluded_instrument(
            symbol="ACME",
            name="Acme Liquidity",
            asset_class="Money Market",
        )
        == "MONEY_MARKET_FUND"
    )

    # 3. Bond / Fixed-Income Funds (by ticker, name, and asset_class/security_type)
    for bond_sym in ("TLT", "IEF", "SHY", "AGG", "BND", "LQD", "HYG", "JNK", "MUB", "TIP", "VCIT"):
        assert bond_sym in KNOWN_BOND_FUND_TICKERS
        assert classify_excluded_instrument(symbol=bond_sym) == "BOND_FUND"
        assert is_excluded_non_equity_instrument(symbol=bond_sym) is True

    assert (
        classify_excluded_instrument(
            symbol="BONDX",
            name="Vanguard Intermediate-Term Corporate Bond Fund",
        )
        == "BOND_FUND"
    )
    assert (
        classify_excluded_instrument(
            symbol="MUNX",
            name="PIMCO Municipal Income Trust",
        )
        == "BOND_FUND"
    )
    assert (
        classify_excluded_instrument(
            symbol="FIXD",
            name="Fixed Income Portfolio",
            asset_class="Fixed Income",
        )
        == "BOND_FUND"
    )

    # 4. Graceful handling of missing/None/NaN metadata and legitimate operating equities
    for equity_sym, equity_name in (
        ("AAPL", "Apple Inc."),
        ("MSFT", "Microsoft Corporation"),
        ("NVDA", "NVIDIA Corporation"),
        ("BRK-B", "Berkshire Hathaway Inc. Class B"),
        ("MOG-A", "Moog Inc. Class A"),
        ("GKOS", "Glaukos Corporation"),
        ("ETN", "Eaton Corporation plc"),
        ("BILL", "BILL Holdings, Inc."),
        ("FND", "Floor & Decor Holdings, Inc."),
        ("BLK", "BlackRock, Inc."),
        ("IVZ", "Invesco Ltd."),
        ("WT", "WisdomTree, Inc."),
        ("SCHW", "The Charles Schwab Corporation"),
        ("STT", "State Street Corporation"),
        ("O", "Realty Income Corporation"),
        ("NTRS", "Northern Trust Corporation"),
        ("DLR", "Digital Realty Trust, Inc."),
    ):
        assert (
            classify_excluded_instrument(
                symbol=equity_sym,
                name=equity_name,
                asset_class="us_equity",
                security_type=None,
            )
            is None
        ), f"Operating company {equity_sym} ({equity_name}) should not be excluded"
        assert (
            is_excluded_non_equity_instrument(
                symbol=equity_sym,
                name=None,
                asset_class=float("nan"),  # type: ignore[arg-type]
                security_type=None,
            )
            is False
        )


def test_alpaca_asset_and_universe_discovery_excludes_etfs_mmfs_and_bond_funds() -> None:
    provider = AlpacaDataProvider(
        api_key="PKTEST1234567890ABCD",
        secret_key="test_secret_key_value",
        feed="iex",
    )

    mock_assets = [
        {
            "symbol": "AAPL",
            "name": "Apple Inc. Common Stock",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NASDAQ",
        },
        {
            "symbol": "ETN",
            "name": "Eaton Corp. plc",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NYSE",
        },
        {
            "symbol": "GKOS",
            "name": "Glaukos Corporation",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NYSE",
        },
        {
            "symbol": "SPY",
            "name": "SPDR S&P 500 ETF Trust",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "ARCA",
        },
        {
            "symbol": "NEWETF",
            "name": "Invesco NextGen AI Exchange Traded Fund",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NASDAQ",
        },
        {
            "symbol": "SGOV",
            "name": "iShares 0-3 Month Treasury Bond ETF",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "ARCA",
        },
        {
            "symbol": "SPAXX",
            "name": "Fidelity Government Money Market Fund",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NASDAQ",
        },
        {
            "symbol": "TLT",
            "name": "iShares 20+ Year Treasury Bond ETF",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NASDAQ",
        },
        {
            "symbol": "BNDF",
            "name": "Vanguard Total Corporate Bond Fund",
            "status": "active",
            "tradable": True,
            "class": "us_equity",
            "exchange": "NYSE",
        },
    ]

    mock_snapshots = {
        "AAPL": {"dailyBar": {"c": 220.0, "v": 20_000.0}, "prevDailyBar": {"c": 218.0, "v": 19_000.0}},
        "ETN": {"dailyBar": {"c": 310.0, "v": 10_000.0}, "prevDailyBar": {"c": 308.0, "v": 9_500.0}},
        "GKOS": {"dailyBar": {"c": 120.0, "v": 3_000.0}, "prevDailyBar": {"c": 118.0, "v": 2_800.0}},
        "SPY": {"dailyBar": {"c": 580.0, "v": 100_000.0}, "prevDailyBar": {"c": 579.0, "v": 95_000.0}},
        "SGOV": {"dailyBar": {"c": 100.0, "v": 50_000.0}, "prevDailyBar": {"c": 100.0, "v": 50_000.0}},
        "TLT": {"dailyBar": {"c": 92.0, "v": 40_000.0}, "prevDailyBar": {"c": 91.5, "v": 38_000.0}},
    }

    def _fake_request_json(url: str, params: dict, context_label: str):
        if url == AlpacaDataProvider.ASSETS_URL:
            return mock_assets
        if url == AlpacaDataProvider.SNAPSHOTS_URL:
            requested_syms = set(str(params.get("symbols", "")).split(","))
            assert "SPY" not in requested_syms
            assert "NEWETF" not in requested_syms
            assert "SGOV" not in requested_syms
            assert "SPAXX" not in requested_syms
            assert "TLT" not in requested_syms
            assert "BNDF" not in requested_syms
            return {k: v for k, v in mock_snapshots.items() if k in requested_syms}
        raise AssertionError(f"Unexpected URL: {url}")

    with patch.object(provider, "_request_json_with_retry" if hasattr(provider, "_request_json_with_retry") else "_request_json_with_backoff", side_effect=_fake_request_json):
        discovered = provider.discover_liquid_universe()

    assert discovered["SP_400"] == ["AAPL", "ETN"]
    assert discovered["RUT_2000"] == ["GKOS"]
    all_discovered = set(discovered["SP_400"]) | set(discovered["RUT_2000"])
    assert all_discovered.isdisjoint({"SPY", "NEWETF", "SGOV", "SPAXX", "TLT", "BNDF"})


def test_stockanalysis_and_ishares_parsers_filter_etfs_mmfs_and_bond_funds() -> None:
    payload = _sample_stockanalysis_data_json()
    # Inject ETF, money market fund, and bond fund entries into StockAnalysis JSON node
    pool = payload["nodes"][2]["data"]
    row_indices = pool[3]
    base_idx = len(pool)
    pool.extend(
        [
            {"no": base_idx + 1, "s": base_idx + 2, "n": base_idx + 3, "holdingWeight": base_idx + 4, "holdingShares": base_idx + 5, "price": base_idx + 6},
            6,
            "SGOV",
            "iShares 0-3 Month Treasury Bond ETF",
            0.15,
            50000,
            100.0,
            {"no": base_idx + 8, "s": base_idx + 9, "n": base_idx + 10, "holdingWeight": base_idx + 11, "holdingShares": base_idx + 12, "price": base_idx + 13},
            7,
            "TSTXX",
            "BlackRock Liquidity Treasury Money Market Fund",
            0.08,
            100000,
            1.0,
            {"no": base_idx + 15, "s": base_idx + 16, "n": base_idx + 17, "holdingWeight": base_idx + 18, "holdingShares": base_idx + 19, "price": base_idx + 20},
            8,
            "TLT",
            "iShares 20+ Year Treasury Bond ETF",
            0.05,
            10000,
            92.0,
        ]
    )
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

    csv_with_funds = "\n".join(
        [
            "iShares Russell 2000 ETF",
            "Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,Exchange,Currency",
            '"GKOS","GLAUKOS CORP","Health Care","Equity","399,363,815.88","0.53","399,363,815.88","1,512,398.00","264.06","United States","NYSE","USD"',
            '"XTSLA","BLK CSH FND TREASURY SL AGENCY","Cash and/or Derivatives","Equity","10,000,000.00","0.10","10,000,000.00","10,000,000.00","1.00","United States","-","USD"',
            '"TLT","ISHARES 20+ YEAR TREASURY BOND ETF","Fixed Income","Equity","5,000,000.00","0.05","5,000,000.00","50,000.00","100.00","United States","NASDAQ","USD"',
            '"IWM","ISHARES RUSSELL 2000 ETF","Financials","Equity","5,000,000.00","0.05","5,000,000.00","25,000.00","200.00","United States","ARCA","USD"',
        ]
    )
    csv_holdings = YFinanceMarketDataProvider._parse_ishares_holdings_csv(csv_with_funds)
    assert [h.symbol for h in csv_holdings] == ["GKOS"]


def test_local_fallback_and_pipeline_and_orchestrator_exclude_non_equity_funds_while_syncing_benchmarks(
    tmp_path: Path,
) -> None:
    constituents_dir = tmp_path / "config" / "constituents"
    constituents_dir.mkdir(parents=True, exist_ok=True)
    (constituents_dir / "SP_400.csv").write_text(
        "ticker,name,sector\n"
        "GKOS,Glaukos Corporation,Health Care\n"
        "ETN,Eaton Corporation plc,Industrials\n"
        "SPY,SPDR S&P 500 ETF Trust,ETF\n"
        "SGOV,iShares 0-3 Month Treasury Bond ETF,Money Market\n"
        "TLT,iShares 20+ Year Treasury Bond ETF,Fixed Income\n"
        "SPAXX,Fidelity Government Money Market Fund,Cash\n"
        "BNDX,Vanguard Total International Bond ETF,Bond Fund\n",
        encoding="utf-8",
    )

    settings = get_settings().model_copy(
        update={
            "base_dir": tmp_path,
            "parquet_data_dir": tmp_path / "data" / "parquet_cache",
            "virtual_portfolio_path": tmp_path / "data" / "state" / "virtual_portfolio.json",
            "data_dir": tmp_path / "data",
            "parquet_cache_dir": tmp_path / "data" / "parquet_cache",
            "state_dir": tmp_path / "data" / "state",
            "logs_dir": tmp_path / "logs",
        }
    )
    settings.ensure_directories()

    yf_market_provider = YFinanceMarketDataProvider(settings=settings)
    sp400_cfg = IndexConfigSchema(
        index_id="SP_400",
        display_name="S&P MidCap 400",
        benchmark_ticker="MDY",
        tier=IndexTier.MID_CAP,
        k_stop_atr=2.0,
        k_profit_atr=5.0,
    )
    fallback_loaded = yf_market_provider._load_local_fallback_constituents(sp400_cfg)
    assert fallback_loaded == ["GKOS", "ETN"]

    # Verify DataIngestionPipeline filters ETFs/MMFs/bond funds from candidate universe
    # while still syncing benchmark ETF (MDY) bars for relative strength calculation.
    class _StubMarketDataProvider(MarketDataProvider):
        def __init__(self) -> None:
            self.fetched_ohlcv_batches: List[List[str]] = []

        def fetch_index_constituents(self, index_config: IndexConfigSchema) -> List[str]:
            return ["GKOS", "ETN", "SPY", "QQQ", "SGOV", "SPAXX", "TLT", "AGG", "LQD"]

        def fetch_daily_ohlcv_batch(
            self,
            tickers: Sequence[str],
            start_date: date,
            end_date: date,
        ) -> Dict[str, pd.DataFrame]:
            batch_list = list(tickers)
            self.fetched_ohlcv_batches.append(batch_list)
            dates = pd.date_range(end=end_date, periods=30, freq="B")
            out: Dict[str, pd.DataFrame] = {}
            for sym in batch_list:
                out[sym] = pd.DataFrame(
                    {
                        "Open": np.full(len(dates), 100.0),
                        "High": np.full(len(dates), 102.0),
                        "Low": np.full(len(dates), 99.0),
                        "Close": np.full(len(dates), 101.0),
                        "Volume": np.full(len(dates), 250_000.0),
                    },
                    index=dates,
                )
            return out

        def fetch_current_quotes_spread_proxy(self, tickers: Sequence[str]) -> Dict[str, float]:
            return {t: 0.0005 for t in tickers}

    stub_provider = _StubMarketDataProvider()
    repo = ParquetMarketDataRepository(settings=settings)
    pipeline = DataIngestionPipeline(
        provider=stub_provider,
        repository=repo,
        settings=settings,
    )

    synced_constituents = pipeline.sync_universe_ohlcv(
        active_indices={"SP_400": sp400_cfg},
        excluded_tickers=set(),
        as_of_date=date(2026, 11, 24),
    )

    assert synced_constituents == {"SP_400": ["GKOS", "ETN"]}
    fetched_flat = {sym for batch in stub_provider.fetched_ohlcv_batches for sym in batch}
    # Benchmark MDY is synced for relative strength, while candidate ETFs/MMFs/bond funds are excluded
    assert fetched_flat == {"GKOS", "ETN", "MDY"}

    # Verify SmartSlidingWindowOrchestrator filters ETFs/MMFs/bond funds during universe refresh
    class _StubBaseProvider(BaseMarketDataProvider):
        provider_name = "stub_base"

        def fetch_index_constituents(self, index_id: str) -> List[str]:
            if index_id == "SP_400":
                return ["GKOS", "ETN", "SPY", "TLT", "SGOV"]
            return ["MOG-A", "IWM", "SPAXX", "HYG"]

        def fetch_ohlcv_batch(
            self,
            tickers: List[str],
            start_date: date,
            end_date_inclusive: date,
        ) -> pd.DataFrame:
            records = []
            for d_offset in range(10):
                d = end_date_inclusive - timedelta(days=d_offset)
                for sym in tickers:
                    records.append(
                        {
                            "date": pd.Timestamp(d),
                            "ticker": sym,
                            "open": 50.0,
                            "high": 52.0,
                            "low": 49.0,
                            "close": 51.0,
                            "volume": 100_000.0,
                            "dividends": 0.0,
                            "splits": 0.0,
                        }
                    )
            return pd.DataFrame.from_records(records).set_index(["date", "ticker"]).sort_index()

    orchestrator = SmartSlidingWindowOrchestrator(
        provider=_StubBaseProvider(),
        cache_path=tmp_path / "data" / "cache" / "market_data_window.parquet",
        universe_path=tmp_path / "data" / "cache" / "active_universe.json",
        excluded_tickers_path=tmp_path / "config" / "excluded_tickers.txt",
    )
    tiers = orchestrator.refresh_dynamic_universe()
    assert tiers == {"SP_400": ["GKOS", "ETN"], "RUT_2000": ["MOG-A"]}
    window_df = orchestrator.sync_market_data_window(as_of_date=date(2026, 11, 24))
    synced_window_tickers = set(window_df.index.get_level_values("ticker").unique())
    assert synced_window_tickers == {"GKOS", "ETN", "MOG-A", "IWM", "MDY"}

