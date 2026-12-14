# **PRD: Autonomous Chronological Historical EOD Replay Engine (historical-replay-v1)**

## **Product Requirements Document \| Swing Quant Engine (SIRIX) Backtesting Infrastructure**

# **1\. Product Objective & Motivation**

The primary objective of this feature is to compress **3 months of daily End-of-Day (EOD) production runs (\~63 NYSE trading days)** into a single, deterministic, chronological simulation pass.

Instead of waiting 90 calendar days of live daily execution to accumulate a statistically meaningful sample size, this capability enables rapid validation that the Swing Quant Engine (SIRIX) operates according to its core architectural goals:

* **Differential Style Parliament Validation:** Verifying distinct risk, stop-loss, and position management behavior across `Sniper`, `Balanced`, and `Trend Rider`.  
* **Statistical Expectancy & Mechanics Audit:** Generating an immediate multi-month `closed_trades_audit` ledger to evaluate **R-Multiple Expectancy**, `Chandelier Ratchet` trailing stop mechanics, `Triple-Barrier` exits, and `Meta-Labeling` conviction scaling.  
* **Regime-Shift & Veto Efficacy (Counterfactual Protection):** Measuring how effectively defensive filters (`Choppiness Index`, `Earnings Blackout`, and low-conviction `Meta-Labeling` vetoes) preserve capital and shift exposure into `DEFENSIVE_CASH` during volatile, choppy, or macro-heavy market windows.  
* **Zero Look-Ahead & Data Integrity Verification:** Proving end-to-end execution resilience across \~63 consecutive production pipeline passes without look-ahead bias, date drift, duplicate trade records, or manual intervention (`Zero-Override`).  
* **Style Parliament Calibration & Capital Allocation:** Providing empirical quarterly risk-adjusted metrics (`Sortino`, `Calmar`, `Max Drawdown`, and `R-Multiple Expectancy`) to determine which lens—or blend of lenses—merits live capital deployment.

# **2\. Core Architectural Invariants (Non-Negotiable Rules)**

1. **Strict Chronological Execution (`start_date` to `end_date`):**  
   * Trading days must execute sequentially in strictly ascending calendar order.  
   * Preserves stateful mechanics across days, including `bars_held` counters, `highest_close_since_entry` tracking for the `Chandelier Ratchet`, `Portfolio Heat` capital recycling, and `Time Barrier` expirations.  
2. **Strict Point-in-Time Isolation (Zero Look-Ahead Bias):**  
   * On any simulated trading day *T*, the engine must consume **only** market prices, volume metrics, macro indicators, and universe constituents available up to the `16:00 ET` NYSE regular session close of day *T*.  
3. **Production State Protection (Genesis Backup & Isolation):**  
   * Running a historical replay must **never** silently overwrite active production state (`EPOCH_001`).  
   * Before resetting the portfolio to Genesis (`$100,000` cash per lens, zero open positions), the runner must automatically snapshot the existing `virtual_portfolio.json` in Google Cloud Storage (`GCS`) to `backups/virtual_portfolio_pre_replay_{utc_timestamp}.json`.  
   * Requires an explicit `confirm_overwrite = true` flag on the workflow dispatch input before mutating active bucket state.  
4. **NYSE Trading Calendar Awareness:**  
   * Automatically filters out weekends (Saturday/Sunday) and official NYSE market holidays (e.g., Thanksgiving on `2026-11-26`) so the pipeline does not trigger false `SettlementDataDelayError` failures on non-trading days.

# **3\. Functional Requirements**

## **FR-1: Chronological Replay Runner (`src/replay_runner.py`)**

Create a dedicated orchestration module `src/replay_runner.py` that executes the historical replay loop:

* **Valid Trading Day Resolution:** Given `start_date` and `end_date` (`YYYY-MM-DD`), resolve the ordered list of valid NYSE regular-session trading dates (using the NYSE holiday calendar and benchmark calendar alignment).  
* **Pre-Replay Backup & Genesis Initialization:** Copy current `virtual_portfolio.json` from GCS to `backups/virtual_portfolio_pre_replay_{timestamp}.json`. Initialize `sniper`, `balanced`, and `trend_rider` shadow portfolios to clean Genesis state (`cash_balance = 100000.00`, `total_equity = 100000.00`, `open_positions = {}`, `closed_trades_audit = []`, and `epoch_id` set to the requested replay epoch, e.g., `EPOCH_REPLAY_3M`).  
* **Sequential Daily Cycle Execution with Rate-Limit Guard:** Iterate sequentially over each valid trading date and invoke `orchestrator.run_daily_cycle(as_of_date=trading_day)`. Enforce a configurable inter-day cool-down (`inter_day_sleep_sec`, default `4` seconds) and exponential backoff retry on upstream data-provider rate limits (`HTTP 429` or transient network timeouts).  
* **Silent Intermediate Execution (Telegram Notification Suppression):** Suppress per-day Telegram alerts (`skip_telegram = True`) during intermediate replay days so the channel is not flooded with \~63 consecutive notifications. Optionally emit **one consolidated summary report** upon completion of `end_date` when `send_final_telegram_summary = true`.  
* **Checkpointing & Fault-Tolerant Resume:** Persist updated `virtual_portfolio.json` and telemetry artifacts to GCS after each completed trading day. Support a `resume_from_date` / `resume_from_last_completed` option so an interrupted run can continue cleanly from the next uncompleted trading day without restarting from `start_date`.

## **FR-2: Dedicated Manual GitHub Actions Workflow (`.github/workflows/historical_replay.yml`)**

Create a manual-only GitHub Actions workflow (`workflow_dispatch`, no `schedule` trigger) with the following parameters and operational limits:

| Input Parameter | Type | Default | Description |
| :---- | :---- | :---- | :---- |
| `start_date` | string (required) | — | First trading day of the replay window (`YYYY-MM-DD`, e.g., `2026-09-14`). |
| `end_date` | string (required) | — | Final trading day of the replay window (`YYYY-MM-DD`, e.g., `2026-12-11`). |
| `epoch_id` | string (optional) | `EPOCH_REPLAY_3M` | Target epoch identifier written to portfolio state records. |
| `confirm_overwrite` | boolean (required) | `false` | Critical safety interlock; execution aborts immediately if evaluated to `false`. |
| `resume_mode` | boolean (optional) | `false` | When `true`, bypasses Genesis reset and resumes after `virtual_portfolio.as_of_date`. |
| `send_final_telegram_summary` | boolean (optional) | `true` | Transmits a consolidated summary message upon complete pipeline termination. |

*Workflow Safeguard:* The execution job configuration must enforce `timeout-minutes: 120` to comfortably accommodate \~63 trading days at \~35–45 seconds per simulated cycle.

# **4\. Non-Functional Requirements**

* **Memory Stability:** Explicitly invoke `gc.collect()` at the conclusion of each simulated trading day inside the orchestration loop. This prevents cumulative heap memory growth across 60+ consecutive universe scans (\~2,550 tickers per day) within GitHub Actions container environments.  
* **Structured Progress Telemetry:** Emit a clear single-line progress log entry to stdout after every completed trading day:  
  `[REPLAY 15/63] 2026-10-05 | Sniper: $101,420.50 (4 pos) | Balanced: $100,890.10 (7 pos) | TrendRider: $101,150.00 (6 pos)`  
* **100% Frontend / PWA Compatibility:** The final `virtual_portfolio.json` and exported telemetry payloads must adhere strictly to the existing schema consumed by `api/main.py` and the React/TypeScript frontend (`sirix.ts`). This ensures immediate post-run inspection of equity curves, `Style Parliament` comparisons, and `AuditLogDrawer` trade histories in the user interface.

# **5\. Acceptance Criteria**

| ID | Category | Scope & Verification Target | Pass Criteria |
| :---- | :---- | :---- | :---- |
| AC-1 | Unit Testing | Replay Runner Suite (`tests/test_replay_runner.py`) | • Excludes weekend dates and official NYSE holidays (`2026-11-26`).• Aborts execution prior to GCS mutation when `confirm_overwrite=False`.• Writes full pre-replay backup snapshots to `backups/` prior to Genesis reset.• Suppresses intermediate daily Telegram notifications and dispatches only final summary. |
| AC-2 | Smoke Testing | 5-Day Validation Pass (`2026-12-07` to `2026-12-11`) | • Completes run cleanly via `historical_replay.yml`.• Confirms sequential `bars_held` increments across day boundaries.• Generates zero duplicate trade ledger entries.• Renders historical positions and performance accurately in the Cloud Run PWA. |
| AC-3 | Production Scale | 3-Month Comprehensive Run (`2026-09-14` to `2026-12-11`) | • Executes \~63 sequential trading days without unhandled OOM or rate-limit exceptions.• Generates complete audit ledger to evaluate R-Multiple expectancy.• Empirically validates Veto/Regime defense transitions into `DEFENSIVE_CASH`.• Populates Sortino, Calmar, and Drawdown metrics across all Style Parliament lenses. |
| AC-4 | Experiment Lab | Champion vs. Challenger Sandbox (`experiment_mode=true`) | • Runs without requiring `confirm_overwrite=true` and performs **zero** GCS, Git, or Cloud Run production mutations.• Writes isolated ledger, equity history, `scorecard.json`, and `scorecard.md` under `data/experiments/<epoch_id>/`.• Computes exact per-lens deltas (`Δ Return %`, `Δ MaxDD %`, `Δ Sortino`, `Δ Calmar`, `Δ Exp R`) against the active Champion baseline and publishes the Scorecard to GitHub Actions Step Summary & Artifacts. |

# **6\. FR-3: Scientific Experimentation Lab (`experiment_mode=true` — Champion vs. Challenger)**

To enable disciplined, zero-overfitting strategy calibration (e.g., Macro Regime Gates, Choppiness filters, Style Lens tuning, and Earnings Blackout integration) without ever risking active Production state:

* **Non-Destructive Isolation:** Passing `experiment_mode=true` (CLI `--experiment-mode`) isolates all state persistence under `data/experiments/<epoch_id>/`, unsets GCS bucket write targets, skips pre-replay backup overwrites, skips Git commits, and skips Cloud Run cache invalidation and Telegram broadcasts.
* **Non-Blocking Concurrency:** Experiment runs use an isolated workflow concurrency group (`sirix-replay-exp-<run_id>`) so A/B tests never delay or collide with the live daily EOD pipeline (`sirix-eod-prod`).
* **Automated Champion vs. Challenger Scorecard:** Upon completion, the runner compares the Challenger's per-lens KPIs (`Return %`, `Alpha vs IWM`, `MaxDD %`, `Sortino`, `Calmar`, `Win Rate`, `Expectancy R`, `Profit Factor`) against the active Production Champion baseline and writes both `scorecard.json` and `scorecard.md` (published to `$GITHUB_STEP_SUMMARY` and uploaded as a 90-day GitHub Actions Artifact).
* **Overfitting Safeguard (Dual-Window Promotion Gate):** Any Challenger strategy change must be validated across at least two distinct market regimes (e.g., Q4 Bear/Chop window and Q3 Normal/Bull Out-of-Sample window) before promotion to `main` and Production cutover.



---

## 7. Production V2 Strategy Promotion Record (2026-12-14)
Validated via full 1-year (250 NYSE sessions: `2025-12-15` → `2026-12-11`, `IWM +5.53%`, `MDY +6.66%`) non-destructive Champion vs. Challenger experiments (`EXP_1Y_CHAMPION` → `EXP_1Y_WINNER_V2` → `EXP_1Y_CHALLENGER_V3` → `EXP_1Y_CHALLENGER_V4`).

### Promoted Global Risk Controls (Default `True` in `src/config.py`)
- **Macro Regime Gate (`enable_macro_regime_gate=True`):** Pauses new entries (`DEFENSIVE_CASH`) when benchmark `Close < SMA_50` or `CHOP_14 > 61.8`; open positions continue normal management.
- **Dynamic Drawdown Risk Throttle (`enable_drawdown_risk_throttle=True`):** Halves per-trade risk and aggregate heat budget (`0.50x`) when a lens portfolio's drawdown from `peak_equity` reaches `-6.0%`.
- **Profit-Lock Ratchet (`enable_profit_lock_ratchet=True`):** Once `highest_close_since_entry >= entry + 1.5R`, monotonically locks `trailing_stop_price >= entry + 0.25R`.
- **Anti-Chasing Guard (`enable_anti_chasing_guard=False`):** Permanently disabled (rejected in Q3/Q4 A/B testing).

### Promoted Style Parliament Policies (`DEFAULT_STYLE_POLICIES` in `src/schemas.py`)
| Lens | Entry Floor (`Score / EV`) | Max Pos / Heat | Stop / TP / Chandelier / Horizon | Earnings Blackout (5d) | 1-Year Validated Return / MaxDD / Sortino / PF |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **🎯 Sniper** | `88.0 / 0.35R` | `4 / 5.0%` | `1.5x / 3.5x / 2.0x / 10d` | `OFF` | `+10.96%` / `-12.19%` / `1.27` / `1.20` |
| **⚖️ Balanced** | `82.0 / 0.20R` | `6 / 6.0%` | `2.0x / 4.5x / 3.0x / 14d` | `OFF` | `+28.43%` / `-11.29%` / `3.10` / `1.51` |
| **🌊 Trend Rider** | `75.0 / 0.00R` | `8 / 6.0%` | `2.5x / Uncapped / 3.5x / 60d` | **`ON (5d)`** | `+18.17%` / `-11.83%` / `1.83` / `1.94` |
