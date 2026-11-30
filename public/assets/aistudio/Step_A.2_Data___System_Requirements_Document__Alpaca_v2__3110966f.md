# Step A.2: Data & System Requirements Document (DSRD — Dynamic Liquidity Universe & Alpaca v2)

## 1. Data Ingestion & Dynamic Liquidity Universe Architecture

* **Primary Market Data & Asset Catalog Provider (Alpaca API v2):**
  * Institutional integration utilizing **Alpaca Trading API v2** (`/v2/assets`) paired with **Alpaca Market Data REST API v2** (`/v2/stocks/snapshots` and `/v2/stocks/bars` with `adjustment="all"`).
  * Encapsulated behind a modular Data Abstraction Layer (`BaseMarketDataProvider` / `CompositeMarketDataProvider`) with automatic failover to `YFinanceDataProvider` when Alpaca credentials are absent or an upstream outage occurs.

* **Two-Stage Dynamic Liquidity Funnel (Simons Quantitative Universe):**
  * Replaces brittle HTML index-constituent scraping with a deterministic, Point-in-Time two-stage liquidity funnel across all active US equities:
    1. **Stage 1A — Asset Catalog Discovery (`GET /v2/assets`):** Retrieves all active, tradable US equities (`status="active"`, `tradable=True`, `asset_class="us_equity"`), filtering out OTC securities, warrants, preferred shares, and `config/excluded_tickers.txt` entries (~11,000 $\rightarrow$ ~6,500 common equities in < 1 second).
    2. **Stage 1B — Snapshot Liquidity Pre-Screen (`GET /v2/stocks/snapshots`):** Evaluates latest daily close and dollar volume in batches of 1,000 symbols (~7 requests, ~3 seconds), retaining liquid equities meeting $\text{Close} \ge \$5.00$ and $\text{Dollar Volume} \ge \$3,000,000$ (~2,400–2,800 symbols).
    3. **Stage 2 — Delta Bar Sync & Liquidity Tier Assignment (`GET /v2/stocks/bars`):** Fetches 2-day incremental OHLCV bars in chunks of 200 symbols (~13 requests, ~12 seconds) and routes surviving equities into dynamic liquidity tiers (`LIQUID_MID`: $\text{ADV}_{30d,\$} \ge \$25\text{M}$; `LIQUID_SMALL`: $\$3\text{M} \le \text{ADV}_{30d,\$} < \$25\text{M}$) alongside benchmark ETFs (`IWM`, `MDY`) and active portfolio holdings.

* **Resilience & Rate Limiting:**
  * Chunked batch requests respecting Alpaca's 200 requests/minute tier (~21 total API calls per daily run, ~10.5% of single-minute quota), with `HTTP 429` / `5xx` exponential backoff and randomized retry jitter.

## 2. Data Depth & Temporal Granularity

* **Timeframe Resolution:** Daily historical bars exclusively (`1Day` / `1d` granularity aligned to `America/New_York` trading sessions), optimized for 3–14 day swing trading horizons.

* **Operational Screening Lookback:** **250 trading days (~1 calendar year)** of historical price action per ticker for calculating long-term moving averages (SMA200), ATR volatility metrics, and trend momentum indicators.

* **Per-Asset Backtest Window:** **500 trading days (~2 calendar years)** of deep lookback stored in a persistent Parquet sliding window (`data/cache/market_data_window.parquet`) with incremental 2-day delta sync, $t-1$ Corporate Action reconciliation, and automatic full-history hydration for newly promoted liquid entrants.

## 3. Modular Headless Engine & Stage-Isolated Execution

* **Decoupled Modular Worker (`--stage` CLI Contract):**
  * The computational core operates as a decoupled **Headless Backend Worker** partitioned into four independently executable stages (`universe`, `ingest`, `evaluate`, `notify`, or `all`).
  * Any individual stage can be invoked in isolation via CLI or GitHub Actions `workflow_dispatch` for targeted debugging, cache warming, or telemetry re-dispatch without re-running upstream stages.

## 4. Virtual Ledger & State Persistence Evolution

* **Storage & Persistence Lifecycle:**
  * **Phase 1 (MVP Production):** Schema-validated JSON store (`virtual_portfolio.json`), active dynamic universe snapshot (`active_universe.json`), and heartbeat telemetry (`eod_heartbeat.json`) synchronized atomically via Git `[skip ci]` commits and Google Cloud Storage (GCS).
  * **Phase 2 (Multi-Tenant Cloud Expansion):** Seamless migration path to a managed Relational Cloud Database (PostgreSQL via Supabase or Neon) supporting multi-user Row-Level Security (RLS) isolation, audit logs, and real-time transaction history.

## 5. Identity, Authentication & Security Infrastructure

* **User Authentication Framework:**
  * Enterprise-grade identity architecture supporting **Username & Password** authentication utilizing secure cryptographic hashing (`PBKDF2-HMAC-SHA256` / `Argon2id`).

* **Session Management:**
  * Stateless **JWT (JSON Web Tokens)** (`HS256`) standardizing secure client-server communication between web/mobile clients and the headless backend API.

* **Role-Based Access Control (RBAC):**
  * Clear authorization boundary separating read-only consumer clients (`VIEWER`) and portfolio owners (`TRADER`) from administrative system runners (`ADMIN`).

## 6. System Constraints & SLA

* **Execution Environment:** Headless Ubuntu container running within a managed **GitHub Actions Runner** (`45 21 * * 1-5` UTC post-settlement schedule) paired with a **Google Cloud Run** telemetry API service.

* **Runtime SLA Window:** Total end-to-end execution across all four stages (`universe` $\rightarrow$ `ingest` $\rightarrow$ `evaluate` $\rightarrow$ `notify`) must complete in **< 2 minutes** (with a hard workflow timeout ceiling of 45 minutes for settlement delay retries).