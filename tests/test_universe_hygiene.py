from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from src.config import get_settings
from src.data_ingestion import (
    DataIngestionError,
    DataIngestionPipeline,
    ETFConstituentHolding,
    YFinanceMarketDataProvider,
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


def test_local_iwm_rut_csv_removed_from_repository() -> None:
    assert not Path("config/constituents/RUT.csv").exists(), (
        "Local config/constituents/RUT.csv must not exist; IWM holdings are fetched live from StockAnalysis."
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


def test_fetch_index_constituents_iwm_uses_stockanalysis_and_caches_in_memory() -> None:
    provider = YFinanceMarketDataProvider()
    cfg = _make_rut_index_config()
    request_calls: list[str] = []

    def _fake_http_get(url: str, headers: dict, **kwargs) -> httpx.Response:
        request_calls.append(url)
        req = httpx.Request("GET", url, headers=headers)
        return httpx.Response(200, request=req, text=json.dumps(_sample_stockanalysis_data_json()))

    with patch.object(provider, "_http_get_with_retry", side_effect=_fake_http_get):
        first = provider.fetch_index_constituents(cfg)
        second = provider.fetch_index_constituents(cfg)

    assert first == ["GKOS", "MOG-A", "BRK-B"]
    assert second == ["GKOS", "MOG-A", "BRK-B"]
    assert request_calls == [YFinanceMarketDataProvider.STOCKANALYSIS_IWM_DATA_URL]


def test_fetch_iwm_falls_back_from_json_to_live_stockanalysis_html_only() -> None:
    provider = YFinanceMarketDataProvider()
    cfg = _make_rut_index_config()

    def _fake_http_get(url: str, headers: dict, **kwargs) -> httpx.Response:
        req = httpx.Request("GET", url, headers=headers)
        if url == YFinanceMarketDataProvider.STOCKANALYSIS_IWM_DATA_URL:
            raise DataIngestionError("Simulated __data.json 503 outage")
        return httpx.Response(200, request=req, text=_sample_stockanalysis_html())

    with patch.object(provider, "_http_get_with_retry", side_effect=_fake_http_get):
        tickers = provider.fetch_index_constituents(cfg)

    assert tickers == ["GKOS", "MOG-A"]


def test_fetch_iwm_fails_loudly_and_never_reads_local_csv(tmp_path: Path) -> None:
    # Plant a decoy local RUT.csv to prove it is strictly ignored even when present on disk
    decoy_dir = tmp_path / "config" / "constituents"
    decoy_dir.mkdir(parents=True, exist_ok=True)
    (decoy_dir / "RUT.csv").write_text("ticker,name,sector\nFAKE,Fake Corp,Tech\n", encoding="utf-8")

    settings = get_settings().model_copy(update={"base_dir": tmp_path})
    provider = YFinanceMarketDataProvider(settings=settings)
    cfg = _make_rut_index_config()

    with patch.object(
        provider,
        "_http_get_with_retry",
        side_effect=DataIngestionError("Simulated StockAnalysis network failure"),
    ):
        with pytest.raises(DataIngestionError, match="local CSV fallback is disabled"):
            provider.fetch_index_constituents(cfg)

    with pytest.raises(DataIngestionError, match="Local CSV fallback is disabled"):
        provider._load_local_fallback_constituents(cfg)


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
