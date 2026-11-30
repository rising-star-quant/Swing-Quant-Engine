# Step C.1: Data Ingestion Pipeline & Dynamic Liquidity Universe Specification

## 1. Architectural Overview & Point-in-Time Data Hygiene

This specification defines `src/data_ingestion.py`, responsible for building the daily **Dynamic Liquidity Universe** via Alpaca's Two-Stage Funnel (`Assets` $\rightarrow$ `Snapshots`), synchronizing historical OHLCV bars (`Bars`) into the 500-day Parquet sliding window, and enforcing $t-1$ corporate action integrity.

### Core Engineering Invariants:
1. **Zero HTML Scraping Dependency:** Universe discovery relies strictly on authenticated Alpaca REST endpoints (`/v2/assets` and `/v2/stocks/snapshots`), eliminating external HTML scraper fragility.
2. **Symbology Normalization:** Tickers containing class/preferred delimiters are translated transparently between internal canonical format (`BRK-B`, `BF-B`) and Alpaca format (`BRK.B`, `BF.B`).
3. **Corporate Action Overlap Guard ($t-1$ Reconciliation):** Every incremental delta sync overlaps by 1 trading day ($t-1$). If $\left| \frac{C^{\text{new}}_{i, t-1} - C^{\text{cached}}_{i, t-1}}{C^{\text{cached}}_{i, t-1}} \right| > 10^{-4}$, a retroactive split/dividend adjustment is detected and the affected ticker's full 500-day window is atomically re-hydrated.
4. **Automatic Provider Failover:** `CompositeMarketDataProvider` routes primary calls to `AlpacaDataProvider` and fails over seamlessly to `YFinanceDataProvider` if Alpaca credentials are missing or upstream `5xx`/network errors exhaust retries.

---

## 2. Two-Stage Dynamic Liquidity Funnel Specification

```
+-------------------------------------------------------------------------+
| Stage 1A: Asset Catalog Discovery (`GET /v2/assets`)                    |
| - Filters: status="active", tradable=True, asset_class="us_equity"      |
| - Excludes OTC, warrants, preferreds, and `config/excluded_tickers.txt` |
| - Output: ~6,500 Common US Equities (1 API Call, ~0.5s)                 |
+-------------------------------------------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
| Stage 1B: Snapshot Liquidity Gate (`GET /v2/stocks/snapshots`)          |
| - Batches of 1,000 symbols (~7 API Calls, ~3.0s)                        |
| - Gate: Close >= $5.00 AND Daily Dollar Volume >= $3,000,000            |
| - Output: ~2,400–2,800 Liquid Equities + Dynamic Tier Assignment:       |
|   * `LIQUID_MID`  (Dollar Vol >= $25M -> mapped to SP_400 risk profile) |
|   * `LIQUID_SMALL` ($3M <= Dollar Vol < $25M -> RUT_2000 risk profile)  |
+-------------------------------------------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
| Stage 2: Incremental OHLCV Bar Sync (`GET /v2/stocks/bars`)             |
| - Union: Dynamic Liquid Universe + Benchmarks (IWM, MDY) + Held Tickers |
| - Batches of 200 symbols (~13 API Calls, ~12.0s), `adjustment="all"`    |
| - Updates `data/cache/market_data_window.parquet` + `active_universe.json`|
+-------------------------------------------------------------------------+
```

---

## 3. Core Interface Contracts (`src/data_ingestion.py`)

### A. `AlpacaDataProvider`
* **Endpoints:**
  * Trading Assets: `https://paper-api.alpaca.markets/v2/assets` (or `https://api.alpaca.markets/v2/assets` for live keys).
  * Market Snapshots: `https://data.alpaca.markets/v2/stocks/snapshots` (`feed=iex|sip`).
  * Historical Daily Bars: `https://data.alpaca.markets/v2/stocks/bars` (`timeframe="1Day"`, `adjustment="all"`, `feed=iex|sip`).
* **Key Methods:**
  * `discover_liquid_universe(excluded_tickers: set[str], min_price: float = 5.0, min_dollar_vol: float = 3_000_000.0) -> Dict[str, str]`:
    Executes the Two-Stage Funnel (`assets` $\rightarrow$ `snapshots`) and returns a mapping `{ticker: assigned_index_id}` routing high-liquidity mid/large equities (`>= $25M` daily dollar volume) to `"SP_400"` (or `"LIQUID_MID"`) and small-cap liquid equities (`$3M–$25M`) to `"RUT_2000"` (or `"LIQUID_SMALL"`). Enforces a safety floor (`len(universe) >= 1000`) before accepting the snapshot.
  * `fetch_ohlcv_batch(tickers: List[str], start_date: date, end_date: date) -> pd.DataFrame`:
    Chunks symbols into groups of 200, handles `next_page_token` pagination, normalizes tickers back to canonical hyphenated format, and returns a `(date, ticker)` MultiIndex DataFrame with `['open', 'high', 'low', 'close', 'volume']`.

### B. `SmartSlidingWindowOrchestrator` (Stage-Decoupled Methods)
To support independent CLI stage execution (`--stage universe` vs. `--stage ingest`):
1. `refresh_dynamic_universe(universe_path: Path) -> Dict[str, str]`: Runs `discover_liquid_universe()` and atomically persists `data/cache/active_universe.json` (used by `--stage universe`).
2. `sync_market_data_window(universe_map: Dict[str, str], held_tickers: List[str], as_of_date: date) -> pd.DataFrame`: Loads `data/cache/active_universe.json` (or refreshes it if missing/stale), identifies both incremental delta tickers (`t-1` to `t`) and newly promoted liquid entrants requiring full 500-day hydration, executes `t-1` split reconciliation, and saves `data/cache/market_data_window.parquet` (used by `--stage ingest`).

---

## 4. Settlement Completeness Audit
* After Stage 2 completes, the ingestion audit verifies that at least **98.0%** of the `active_universe.json` symbols contain valid $T_0$ close bars (`settlement_coverage >= 0.98`).
* If settlement coverage falls below 98.0% at `21:45 UTC`, the orchestrator raises `DataSettlementIncompleteError`, triggering the 10-minute backoff retry loop (up to 3 attempts) before aborting cleanly with `FAILED_DATA_DELAY`.