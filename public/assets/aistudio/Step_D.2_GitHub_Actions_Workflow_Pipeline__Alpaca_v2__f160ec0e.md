# Step D.2: GitHub Actions Workflow & Modular EOD Orchestration Specification

## 1. Architectural Overview & Modular Stage Design

This specification defines the automated End-of-Day (EOD) execution pipeline for the **Swing Quant Engine (SIRIX)**, implemented via `.github/workflows/daily_quant_pipeline.yml`.

To balance **production determinism** with **operational debuggability**, the pipeline uses a **Single-Workflow, Stage-Modular Architecture**:
* **Automated Daily Cron (`target_stage = all`):** Executes all four quantitative stages sequentially within a single locked runner (`concurrency: sirix-eod-prod`), eliminating cross-workflow scheduling races, duplicate environment setup overhead, or partial-state handoffs.
* **Independent Stage Execution (`workflow_dispatch`):** Exposes a `target_stage` selector (`all`, `universe`, `ingest`, `evaluate`, `notify`) so operators can run or re-run any single stage independently in isolation via CLI (`python -m src.main --stage <STAGE>`) or GitHub UI.

### Four Modular Engine Stages:
1. **`universe` (`UNIVERSE_DISCOVERY`):** Runs the Alpaca Two-Stage Liquidity Funnel (`GET /v2/assets` $\rightarrow$ `GET /v2/stocks/snapshots`) to build and persist `data/cache/active_universe.json` (~2,400–2,800 liquid US equities).
2. **`ingest` (`DATA_INGESTION_AND_AUDIT`):** Loads `active_universe.json`, syncs incremental OHLCV bars (`GET /v2/stocks/bars`) into `data/cache/market_data_window.parquet`, performs $t-1$ split reconciliation, and verifies $\ge 98\%$ settlement completeness.
3. **`evaluate` (`QUANT_EVALUATION_AND_PERSIST`):** Computes vectorized indicators, runs 500-day per-asset backtests, evaluates Triple-Barrier exits and Meta-Labeled entries, and atomically persists `virtual_portfolio.json` and `eod_heartbeat.json`.
4. **`notify` (`TELEMETRY_AND_HEARTBEAT`):** Reads the committed portfolio and heartbeat state and dispatches the formatted HTML executive report (including `Data Feed: ALPACA` / `YFINANCE_FALLBACK`) to Telegram.

---

## 2. Trigger Configuration & Manual Dispatch Contract

### A. Automated Cron (`schedule`)
* Expression: `'45 21 * * 1-5'` (`21:45 UTC`, Monday–Friday, 45 minutes post-NYSE close).
* Automatically sets `target_stage = 'all'`, `dry_run = 'false'`, and `force_run = 'false'`.

### B. Controlled Manual Dispatch (`workflow_dispatch`)
Exposes three explicit inputs in the GitHub Actions UI:
* `target_stage` (choice: `'all'`, `'universe'`, `'ingest'`, `'evaluate'`, `'notify'`, default: `'all'`): Selects whether to run the full EOD pipeline or a single isolated stage.
* `dry_run` (choice: `'false'`, `'true'`, default: `'false'`): Executes in non-mutating sandbox mode (skips Git/GCS state commits and badges Telegram reports with `🧪 SANDBOX DRY-RUN`).
* `force_run` (choice: `'false'`, `'true'`, default: `'false'`): Bypasses the NYSE Market Calendar Gate for weekend/holiday testing.

---

## 3. GitHub Actions Workflow Specification (`.github/workflows/daily_quant_pipeline.yml`)

```yaml
name: Autonomous Swing Quant Engine (EOD Pipeline)

on:
  schedule:
    # Runs Monday-Friday at 21:45 UTC (45 mins after 16:00 ET NYSE/Nasdaq close)
    - cron: '45 21 * * 1-5'
  workflow_dispatch:
    inputs:
      target_stage:
        description: 'Execution Stage (all = full pipeline, or run a single stage independently)'
        required: true
        default: 'all'
        type: choice
        options:
          - 'all'
          - 'universe'
          - 'ingest'
          - 'evaluate'
          - 'notify'
      dry_run:
        description: 'Run in non-mutating Sandbox Dry-Run mode (no state commits)'
        required: true
        default: 'false'
        type: choice
        options:
          - 'false'
          - 'true'
      force_run:
        description: 'Bypass NYSE Market Calendar Gate (for weekend/holiday testing)'
        required: true
        default: 'false'
        type: choice
        options:
          - 'false'
          - 'true'

permissions:
  contents: write

concurrency:
  group: sirix-eod-prod
  cancel-in-progress: false

env:
  PYTHON_VERSION: '3.11'
  TZ: 'UTC'

jobs:
  eod-quant-pipeline:
    name: EOD Quantitative Pipeline (${{ github.event.inputs.target_stage || 'all' }})
    runs-on: ubuntu-latest
    timeout-minutes: 45

    steps:
      - name: Stage 0 - Checkout Repository
        uses: actions/checkout@v4
        with:
          fetch-depth: 2

      - name: Stage 0 - Set up Python ${{ env.PYTHON_VERSION }}
        uses: actions/setup-python@v5
        with:
          python-version: ${{ env.PYTHON_VERSION }}
          cache: 'pip'

      - name: Stage 0 - Install Pinned Dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt

      - name: Stage 0 - Pre-Flight Linter & Unit Test Gate
        run: |
          ruff check src tests
          pytest -v --tb=short

      - name: Stage 0 - NYSE Market Calendar Gate
        id: market_gate
        env:
          FORCE_RUN: ${{ github.event.inputs.force_run || 'false' }}
        run: |
          python -m src.main --check-market-calendar

      - name: Restore Provider-Scoped Parquet & Universe Cache
        if: steps.market_gate.outputs.is_trading_day == 'true'
        uses: actions/cache@v4
        env:
          PROVIDER_TAG: ${{ secrets.ALPACA_API_KEY != '' && 'alpaca' || 'yfinance' }}
          FEED_TAG: ${{ vars.ALPACA_DATA_FEED || 'iex' }}
        with:
          path: data/cache
          key: parquet-window-${{ env.PROVIDER_TAG }}-${{ env.FEED_TAG }}-${{ hashFiles('config/index_registry.json', 'config/excluded_tickers.txt') }}-${{ github.run_id }}
          restore-keys: |
            parquet-window-${{ env.PROVIDER_TAG }}-${{ env.FEED_TAG }}-${{ hashFiles('config/index_registry.json', 'config/excluded_tickers.txt') }}-
            parquet-window-${{ env.PROVIDER_TAG }}-${{ env.FEED_TAG }}-

      - name: Stage 1 - Dynamic Liquidity Universe Discovery (Assets -> Snapshots)
        if: steps.market_gate.outputs.is_trading_day == 'true' && contains(fromJSON('["all", "universe"]'), github.event.inputs.target_stage || 'all')
        env:
          ALPACA_API_KEY: ${{ secrets.ALPACA_API_KEY }}
          ALPACA_SECRET_KEY: ${{ secrets.ALPACA_SECRET_KEY }}
          ALPACA_DATA_FEED: ${{ vars.ALPACA_DATA_FEED || 'iex' }}
          DRY_RUN: ${{ github.event.inputs.dry_run || 'false' }}
        run: |
          python -m src.main --mode eod --stage universe

      - name: Stage 2 - OHLCV Sliding-Window Ingestion & Settlement Audit
        if: steps.market_gate.outputs.is_trading_day == 'true' && contains(fromJSON('["all", "ingest"]'), github.event.inputs.target_stage || 'all')
        env:
          ALPACA_API_KEY: ${{ secrets.ALPACA_API_KEY }}
          ALPACA_SECRET_KEY: ${{ secrets.ALPACA_SECRET_KEY }}
          ALPACA_DATA_FEED: ${{ vars.ALPACA_DATA_FEED || 'iex' }}
          DRY_RUN: ${{ github.event.inputs.dry_run || 'false' }}
        run: |
          python -m src.main --mode eod --stage ingest --retry-attempts 3 --retry-backoff-sec 600

      - name: Stage 3 - Quantitative Evaluation & Atomic State Persistence
        if: steps.market_gate.outputs.is_trading_day == 'true' && contains(fromJSON('["all", "evaluate"]'), github.event.inputs.target_stage || 'all')
        env:
          JWT_SECRET_KEY: ${{ secrets.JWT_SECRET_KEY }}
          GCS_BUCKET_NAME: ${{ secrets.GCS_BUCKET_NAME }}
          DRY_RUN: ${{ github.event.inputs.dry_run || 'false' }}
        run: |
          python -m src.main --mode eod --stage evaluate

      - name: Stage 4 - Executive Telemetry & Heartbeat Dispatch
        if: steps.market_gate.outputs.is_trading_day == 'true' && contains(fromJSON('["all", "notify"]'), github.event.inputs.target_stage || 'all')
        env:
          ALPACA_DATA_FEED: ${{ vars.ALPACA_DATA_FEED || 'iex' }}
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
          DRY_RUN: ${{ github.event.inputs.dry_run || 'false' }}
        run: |
          python -m src.main --mode eod --stage notify

      - name: Atomic Git State Sync & 60-Day Cron Heartbeat
        if: steps.market_gate.outputs.is_trading_day == 'true' && (github.event.inputs.dry_run || 'false') == 'false' && contains(fromJSON('["all", "evaluate"]'), github.event.inputs.target_stage || 'all')
        run: |
          git config user.name "sirix-quant-bot[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add data/state/virtual_portfolio.json data/state/eod_heartbeat.json
          if ! git diff --cached --quiet; then
            RUN_DATE=$(date -u +"%Y-%m-%d")
            git commit -m "chore(state): automated EOD portfolio ledger sync (${RUN_DATE}) [skip ci]"
            git push origin HEAD:main
          else
            echo "No ledger state delta detected."
          fi

      - name: Critical Failure Alert Dispatch
        if: failure()
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
        run: |
          python -m src.main --notify-failure --run-url "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"
```

---

## 4. Acceptance Criteria (for AI Studio Implementation)

1. **Full Automated Run (`target_stage=all`):** Cron at `21:45 UTC` executes `universe` $\rightarrow$ `ingest` $\rightarrow$ `evaluate` $\rightarrow$ `notify` sequentially in < 2 minutes, persisting both the Parquet window and `active_universe.json` in cache.
2. **Independent Stage Isolation:** Selecting `target_stage=universe` in `workflow_dispatch` runs only Stage 1 (`Assets` $\rightarrow$ `Snapshots`) and caches `data/cache/active_universe.json` without mutating portfolio state or dispatching trade alerts.
3. **Dynamic Liquidity Resilience:** `discover_liquid_universe()` returns ~2,400–2,800 liquid equities directly from Alpaca without external HTML scraping, failing over cleanly to `YFinanceDataProvider` if Alpaca credentials are unset.
4. **Zero-Mutation Dry-Run:** Setting `dry_run=true` runs the selected stage(s) in sandbox mode, skipping Git/GCS state writes while rendering `🧪 SANDBOX DRY-RUN` in Telegram when `notify` executes.