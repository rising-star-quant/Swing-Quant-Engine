# Step E.3: Production Deployment & Operational Runbook (Alpaca v2 Edition)

## 1. Architectural Overview & Live Zero-Override Operations

This specification defines the production cutover procedure, autonomous End-of-Day (EOD) scheduling and orchestration state machine, operational monitoring protocols, emergency circuit breakers, and Phase 2 cloud scaling blueprint for the **Swing Quant Engine (SIRIX)**. Engineered in strict compliance with **Jim Simons' Zero-Override Policy** (*Renaissance Technologies*) and **Dr. Marcos López de Prado's** institutional production standards (*Advances in Financial Machine Learning*), the deployed system operates as a deterministic, self-healing End-of-Day (EOD) quantitative worker.

```
+-------------------------------------------------------------------------+
| PHASE 1: SERVERLESS GITHUB & CLOUD RUN PRODUCTION                       |
| - Trigger: Mon-Fri 21:47 UTC Cron (`daily_quant_pipeline.yml`)          |
| - Pre-Flight Gate: NYSE Calendar + `ruff` + `pytest` Hygiene Invariants |
| - Data Layer: Alpaca Data API v2 Primary (-> yfinance Fallback) + 500d  |
|   Smart Sliding Window Parquet Cache + t-1 Split Guard                  |
| - State Layer: Atomic POSIX JSON Ledger + GCS Sync + Cloud Run API      |
| - Telemetry: HTML Executive Dispatch & Dead-Man's Switch -> Telegram    |
+-------------------------------------------------------------------------+
                                     |
                                     | (Zero-Refactoring Repository Swap)
                                     v
+-------------------------------------------------------------------------+
| PHASE 2: MULTI-TENANT CLOUD SAAS PRODUCTION                             |
| - Storage: Supabase / PostgreSQL with Row-Level Security (RLS)          |
| - Auth & API: FastAPI + Argon2/PBKDF2 + Stateless HS256 JWT (`sub`)     |
| - Client UI: Unified Single-Origin Cloud Run PWA Dashboard              |
+-------------------------------------------------------------------------+
```

## 2. EOD Autonomous Scheduling & Orchestration Specification

### A. Trigger Schedule & Market Calendar Gating

* **Primary Cron Schedule:**
  * Configured in the default branch (`main`) via GitHub Actions `schedule` trigger at **`47 21 * * 1-5`** (`21:47 UTC`, Monday through Friday).
  * This corresponds to `16:47 EST` / `17:47 EDT`—providing a mandatory **47-minute post-close settlement buffer** after the `16:00 ET` NYSE/Nasdaq close so Alpaca and upstream market-data providers finalize official closing prices, volume aggregates, and corporate action adjustments (Splits/Dividends).
* **NYSE Market Calendar Gate:**
  * Immediately following environment initialization, the orchestrator evaluates the current US Eastern (`America/New_York`) date against an authoritative NYSE trading calendar (`exchange_calendars` / `pandas_market_calendars`).
  * **Full Market Holidays:** If the current date is a non-trading day (e.g., Thanksgiving, Christmas, Independence Day, Good Friday), the pipeline terminates immediately with exit code `0` and status `SKIPPED_MARKET_CLOSED`—performing zero external data fetches, zero portfolio mutations, and zero Telegram alerts.
  * **Early-Close Sessions:** On scheduled half-days (`13:00 ET` close), the standard `21:47 UTC` trigger remains valid and executes normally.
* **Delayed-Cron Handling:**
  * GitHub Actions `schedule` events can start hours late (observed: ~12–13 h). The engine derives `BIZDATE` from the NY wall clock (see Step D.2, Business-Date Resolution & Lock) so a late run settles the session that actually closed. Runs delayed by **more than ~24 h** (e.g., a Friday run starting Monday morning) resolve to a weekend date and are skipped; recover them with a manual dispatch (see §5.C).
  * A second run for an already settled `BIZDATE` is a safe no-op (`SKIPPED_ALREADY_PROCESSED`).
* **Controlled Manual Dispatch (`workflow_dispatch`):**
  * Exposes explicit input parameters for operational testing and recovery:
    * `dry_run` (default: `false`): Executes the full ingestion, screening, and risk pipeline and dispatches a `[DRY-RUN]` tagged Telegram report, while strictly prohibiting writes to persistent storage (`GCS` / `Git`).
    * `force_run` (default: `false`): Bypasses the NYSE Market Calendar Gate to allow weekend or holiday infrastructure verification.
* **GitHub 60-Day Cron Inactivity Prevention:**
  * Because GitHub Actions automatically disables scheduled workflows in repositories with no commit activity for 60 days, each successful production run updates `last_updated_utc` and commits the ledger/heartbeat metadata with `[skip ci]`, guaranteeing uninterrupted cron scheduling indefinitely.
* **Secondary Failover Trigger (Cloud Scheduler Hook):**
  * The system architecture supports an optional authenticated HTTP trigger (`POST /api/internal/trigger-eod`, secured via OIDC / shared bearer secret) to enable redundant triggering from Google Cloud Scheduler without altering engine logic.

### B. Six-Stage EOD Execution State Machine

Every scheduled or manual run must progress sequentially through six deterministic states. Skipping stages or out-of-order execution is strictly prohibited:

| Stage | State Identifier | Responsibilities & Guardrails | Failure / Exit Behavior |
| :--- | :--- | :--- | :--- |
| **1** | `LOCK_ACQUISITION` | Enforces single-instance execution via workflow concurrency group (`sirix-eod-prod`, `cancel-in-progress: false`). | If an active run is already in progress, the new trigger queues or aborts cleanly to prevent state corruption. |
| **2** | `PREFLIGHT_VERIFICATION` | Validates required secrets (`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `TELEGRAM_BOT_TOKEN`, `GCS_BUCKET_NAME`), runs critical unit-test & universe hygiene gates (`pytest`), and checks the NYSE Market Calendar Gate. | Aborts immediately on missing secrets or failing unit tests; exits cleanly with `SKIPPED_MARKET_CLOSED` on holidays. |
| **3** | `DATA_INGESTION_AND_AUDIT` | Restores provider-scoped Parquet sliding-window cache, fetches incremental bars via `CompositeMarketDataProvider` (`AlpacaDataProvider` primary $\rightarrow$ `YFinanceDataProvider` fallback), executes $t-1$ overlap Split/Dividend detection, and verifies data completeness ($\ge 98\%$ of active non-excluded constituents must contain valid close bars for $T_0$). | If $T_0$ close data is incomplete at `21:47 UTC`, enters an automated retry loop (**up to 3 retries with 10-minute backoff**). Aborts with `FAILED_DATA_DELAY` if threshold is not met after retries. |
| **4** | `QUANT_EVALUATION` | Evaluates all open positions against Triple-Barrier exit rules (Take-Profit, Ratchet-Only Chandelier Stop-Loss, 14-day Vertical Time Barrier), then screens new candidates using Volatility-Adjusted Momentum and Meta-Labeling sizing. | Any schema validation failure (Pydantic v2) halts execution before state mutation. |
| **5** | `ATOMIC_STATE_PERSISTENCE` | Atomically writes the updated portfolio ledger (`virtual_portfolio.json`), daily NAV snapshot (for GUI Equity Curve), and EOD telemetry metadata (`last_successful_eod_timestamp`, `eod_status`, `active_data_provider`) to persistent storage (GCS / Git). | Uses write-to-temp + atomic rename/object overwrite so partial files are never exposed to the Cloud Run GUI. Skipped when `dry_run=true`. |
| **6** | `TELEMETRY_AND_HEARTBEAT` | Dispatches formatted HTML execution summary (new entries, exits, corporate actions, active data provider, portfolio heat, and total NAV) to the configured Telegram channel. | Retries transient HTTP 429/5xx errors with exponential backoff. |

### C. EOD Orchestration Acceptance Criteria

1. **Schedule Enforcement:** Workflow triggers automatically at `21:47 UTC` Monday–Friday from `main` and respects concurrency locking.
2. **Holiday Short-Circuit:** Running the pipeline on a known NYSE holiday completes in under 15 seconds with `SKIPPED_MARKET_CLOSED` and zero storage mutations.
3. **Settlement Delay Resilience:** Simulated missing $T_0$ bars trigger the 10-minute backoff retry cycle rather than generating false signals on stale $T_{-1}$ prices.
4. **Atomic GUI Synchronization:** Upon Stage 5 completion, `virtual_portfolio.json` and `eod_heartbeat.json` are immediately readable by the Cloud Run API (`sirix-quant-prod`) without race conditions or partial reads.
5. **Heartbeat Guarantee:** Quiet market days with zero trades still produce a verified Telegram heartbeat message reporting `Data Feed: ALPACA (IEX)` (or `YFINANCE (FALLBACK)`).
6. **Idempotent Replay:** Manual `workflow_dispatch` on a settled date does not double-post; use `force_run=true` only for deliberate infrastructure testing.
7. **Post-Reset Run:** A portfolio baseline reset (`run_type=BASELINE_RESET`) never blocks the same day's EOD run.

## 3. Production Cutover Checklist (First-Time Go-Live)

Execute the following deterministic sequence to transition the repository into live autonomous production:

### Step 1: Repository Directory & Hygiene Initialization

Verify that the repository root contains the locked configuration structure and hygiene guardrails:

* `config/index_registry.json` (Active pipelines: `RUT_2000`, `SP_400`; pre-configured: `SP_500`).
* `config/excluded_tickers.txt` (Quarantine denylist for delisted/acquired symbols).
* **No local `config/constituents/RUT.csv`:** Verified by `tests/test_universe_hygiene.py` so `RUT_2000` holdings are always fetched live from StockAnalysis.

### Step 2: Encrypted Vault Provisioning (GitHub Secrets & Variables)

Navigate to **GitHub Repository** $\rightarrow$ **Settings** $\rightarrow$ **Secrets and variables** $\rightarrow$ **Actions** and provision:

1. `ALPACA_API_KEY`: Alpaca Market Data API Key ID (Paper Trading / Market Data key).
2. `ALPACA_SECRET_KEY`: Alpaca Market Data API Secret Key.
3. `ALPACA_DATA_FEED` *(Repository Variable)*: Set to `iex` (Free Basic Plan) or `sip` (Paid Data Plan).
4. `TELEGRAM_BOT_TOKEN`: Production HTTP token issued by `@BotFather`.
5. `TELEGRAM_CHAT_ID`: Target production Telegram channel or group ID.
6. `JWT_SECRET_KEY`: 64-character cryptographic hex key generated via:

 ```bash
 python -c "import secrets; print(secrets.token_hex(32))"
 ```

### Step 3: Workflow Write Permissions & Branch Protection

1. Navigate to **Settings** $\rightarrow$ **Actions** $\rightarrow$ **General** $\rightarrow$ **Workflow permissions**.
2. Select **Read and write permissions** so `github-actions[bot]` is authorized to push atomic EOD state commits (`[skip ci]`).

### Step 4: Cold-Start Hydration & Sandbox Acceptance Gate

1. Trigger a manual Sandbox Dry Run via **Actions** $\rightarrow$ **Autonomous Swing Quant Engine (EOD Pipeline)** $\rightarrow$ **Run workflow** with `dry_run = true` (and `force_run = true` if testing on a weekend/holiday).
2. Confirm that:
   * All `pytest` suites pass (`0` failures).
   * The 500-day Alpaca Parquet cache (`data/cache/market_data_window.parquet`) is hydrated in **< 25 seconds** and saved in GitHub Actions Cache (`parquet-window-alpaca-*`).
   * The `🧪 SANDBOX DRY-RUN` report arrives on Telegram showing `Data Feed: ALPACA (IEX)`.
3. Trigger the initial live production run with `dry_run = false` to initialize `data/state/virtual_portfolio.json` (`$100,000.00` initial equity) and activate the `21:47 UTC` weekday schedule.

## 4. Silent-Failure Prevention & Operational Telemetry

1. **Daily Dead-Man's Switch (EOD Heartbeat):**
   Even on flat market days when zero Triple-Barrier exits occur and zero new candidates pass the Meta-Labeling gate ($\phi_{\text{meta}} = 0.0$), `TelegramDispatchService` dispatches the daily Executive Portfolio Telemetry summary (`EOD Heartbeat` displaying Trading Date $T_0$, Active Data Feed, Engine Status `HEALTHY`, Portfolio Heat `%`, Open Positions Count, and Total Portfolio Equity `$`). If no Telegram report arrives by `22:05 UTC` on a US trading day, the operator knows immediately to inspect the runner logs.
2. **Critical Failure Alerting:**
   If any stage of the 6-stage state machine terminates abnormally (data provider timeout, completeness threshold breach, schema violation, or storage write error), the orchestrator dispatches a high-priority `CRITICAL` alert to Telegram specifying the failed stage and error reason, while preserving the last known good portfolio state intact.
3. **Portfolio Heat & Capacity Telemetry:**
   Every daily report explicitly logs current **Portfolio Heat** ($H_{\text{portfolio}} = \frac{1}{E_{\text{total}}} \sum \text{OpenRisk}_i \le 6.00\%$) and active slot utilization ($N_{\text{open}} \le 10$).

## 5. Emergency Kill-Switch & Point-in-Time Rollback Runbook

### A. Immediate Trading Halt or Provider Failover (Zero-Code Kill-Switch)

* **Method 1 (Automatic Provider Failover):** If Alpaca Data API experiences an outage or credential issue, `CompositeMarketDataProvider` automatically fails over to `YFinanceDataProvider` and flags `Data Feed: YFINANCE (FALLBACK)` in Telegram. To force `yfinance` manually without code edits, temporarily clear `ALPACA_API_KEY` in GitHub Secrets.
* **Method 2 (Complete Pipeline Halt via GitHub UI):** Navigate to **Actions** $\rightarrow$ **Autonomous Swing Quant Engine** $\rightarrow$ click the **`...`** menu $\rightarrow$ **Disable workflow**.
* **Method 3 (Index Registry Freeze):** Set `"is_active": false` for affected indices in `config/index_registry.json`. Existing open positions will still be reconciled against their Triple-Barrier exits, while new candidate entries are paused.

### B. Deterministic Point-in-Time State Rollback

Because every EOD portfolio mutation is recorded as an atomic Git commit (`chore(state): automated EOD portfolio ledger sync (YYYY-MM-DD) [skip ci]`), rolling back a corrupted session to the exact prior day's state requires a single command:

```bash
# View recent EOD state commits
git log --oneline -n 5 data/state/virtual_portfolio.json

# Revert the specific corrupted state commit and push atomically
git revert --no-edit <CORRUPTED_COMMIT_SHA>
git push origin main
```

### C. Recovering a Missed or Failed EOD Session

1. Confirm state: `data/eod_heartbeat.json` → `last_trading_date_processed`.
2. Identify the missed session date(s): NYSE trading days after that value.
3. Run **Actions → Autonomous Daily EOD Pipeline → Run workflow** with `target_date=YYYY-MM-DD`, `dry_run=false`, `force_run=false`, one date at a time in chronological order.
4. Expected log markers: `NYSE Market Calendar Gate PASSED` → pipeline stages → heartbeat `run_type=EOD`. `SKIPPED_ALREADY_PROCESSED` means the date was already settled; `SKIPPED_MARKET_CLOSED` means a weekend/holiday (expected, no action).
5. If a Stage 2 gate fails (`pytest` / `verify_system.py`), fix on a branch via Pull Request; never bypass the gates.

## 6. Phase 2 Production Scaling Blueprint (PostgreSQL RLS & FastAPI Adapter)

When transitioning from Phase 1 (`virtual_portfolio.json`) to Phase 2 (Multi-User Web/Mobile Application backed by **Supabase / PostgreSQL**), the core quant modules (`schemas.py`, `data_ingestion.py`, `quant_engine.py`, `notifier.py`) require **zero modifications**.

Only the storage adapter is swapped by binding `PostgresMultiTenantRepository` to the SQL schema and **Row-Level Security (RLS)** policies defined in Step B.3:

```python
from contextlib import contextmanager
from typing import Iterator
import psycopg

from schemas import JWTTokenPayload
from security import MultiTenantSecurityService


class PostgresMultiTenantRepository:
    """
    Phase 2 Drop-in Relational Storage Adapter for Supabase / PostgreSQL.
    Binds the authenticated user's JWT `sub` claim directly into the PostgreSQL
    transaction context (`request.jwt.claim.sub`) so Row-Level Security (RLS)
    physically prevents cross-tenant data access at the database engine level.
    """

    def __init__(self, database_url: str, security_service: MultiTenantSecurityService) -> None:
        self.database_url = database_url
        self.security_service = security_service

    @contextmanager
    def tenant_scoped_transaction(self, jwt_token: str) -> Iterator[psycopg.Cursor]:
        payload: JWTTokenPayload = self.security_service.verify_jwt(jwt_token)

        with psycopg.connect(self.database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT set_config('request.jwt.claim.sub', %s, true);",
                    (str(payload.sub),),
                )
                yield cur
                conn.commit()
```

## 7. Master Engineering Documentation Index (Repository `docs/` Manifest)

| Phase | Step | Document Filename | Primary Engineering Scope |
| :--- | :--- | :--- | :--- |
| **Phase A** | **A.1** | `BRD.md` | Business Requirements, Multi-Index Scope & Zero-Override Mandate |
| **Phase A** | **A.2** | `DSRD.md` | Data Hygiene, Alpaca v2 Ingestion, 250d/500d Windows & 2-Min SLA |
| **Phase A** | **A.3** | `TSSD.md` | Technical Stack Selection (`Python 3.11`, `Alpaca v2`, `yfinance` Fallback, `Pydantic v2`) |
| **Phase B** | **B.1** | `Screening_Logic.md` | Volatility-Adjusted Momentum, Index Pipelines & Portfolio Exclusion |
| **Phase B** | **B.2** | `Risk_Management_Model.md` | Wilder's $\text{ATR}_{14}$, Triple-Barrier Cage, Meta-Labeling & $6\%$ Heat Cap |
| **Phase B** | **B.3** | `Data_Schemas_Spec.md` | Pydantic v2 Contracts, Multi-Tenant SQL Schema & PostgreSQL RLS |
| **Phase C** | **C.1** | `Data_Ingestion_Pipeline.md` | `src/data_ingestion.py` — `AlpacaDataProvider`, Failover, Sliding Window & $t-1$ Split Guard |
| **Phase C** | **C.2** | `Quant_Engine_Implementation.md` | `src/quant_engine.py` — Vectorized Features, 500d Backtester & Portfolio Manager |
| **Phase C** | **C.3** | `Unit_Testing_Spec.md` | `tests/test_quant_engine.py` — Deterministic `pytest` Invariant Suite |
| **Phase D** | **D.1** | `Environment_Setup_Spec.md` | `requirements.txt`, `pyproject.toml`, `src/storage.py` & `src/main.py` |
| **Phase D** | **D.2** | `GitHub_Actions_Pipeline_Spec.md` | `.github/workflows/daily_quant_pipeline.yml` — Automated EOD CI/CD Runner |
| **Phase D** | **D.3** | `Security_And_Secrets_Spec.md` | `src/config.py` & `src/security.py` — `SecretStr` (Alpaca/Telegram), Log Redaction & JWT/RBAC |
| **Phase E** | **E.1** | `Telegram_Dispatch_Spec.md` | `src/notifier.py` — Resilient HTML Telemetry, Provider Badge & Rate-Limit Chunking |
| **Phase E** | **E.2** | `Sandbox_Dry_Run_Spec.md` | `src/sandbox_runner.py` — 5-Day Lifecycle Stress Test & 500d Walk-Forward Gate |
| **Phase E** | **E.3** | `Production_Deployment_Runbook.md` | EOD Orchestration State Machine, Alpaca Cutover Checklist, Kill-Switch & Phase 2 DB |