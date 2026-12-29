# SIRIX Repository Map

## Root & Build Configuration
- `Dockerfile` — Multi-stage container build bundling frontend PWA and FastAPI server.
- `.dockerignore` — Excludes local caches, tests, and secrets from Docker builds.
- `.env.example` — Template of required backend API, GCS, and Telegram variables.
- `.gitignore` — Git ignore rules for caches, virtualenvs, secrets, and audit CSVs.
- `pyproject.toml` — Python project metadata, pytest configuration, and Ruff linter rules.
- `README.md` — Executive architecture overview, mathematical foundations, and CLI quick-start guide.
- `requirements.txt` — Pinned production Python dependencies for the quant engine pipeline.
- `requirements-api.txt` — Pinned Python dependencies for the Cloud Run FastAPI service.

## `src/` (Core Quant Engine)
- `src/__init__.py` — Package marker for core quant engine modules.
- `src/api_exporter.py` — Exports EOD portfolio, positions, audit, and rejection JSON telemetry.
- `src/cash_yield.py` — Point-in-time idle-cash T-bill yield accrual using `^IRX` rates.
- `src/config.py` — Environment settings, index registry loading, and market calendar config.
- `src/data_ingestion.py` — Market data provider abstraction, Parquet sliding-window sync, and split guard.
- `src/drawdown_throttle.py` — Rolling-peak drawdown governor with soft-tiered sizing and asymmetric recovery.
- `src/earnings_calendar.py` — Disk-cached point-in-time earnings calendar and pre-earnings entry blackout guard.
- `src/main.py` — Headless EOD CLI orchestrator running ingestion, screening, reconciliation, and sync.
- `src/market_time.py` — NYSE trading-day calendar, settlement cutoffs, and next-run UTC calculations.
- `src/notifier.py` — Telegram Bot HTML telemetry formatter, chunking helper, and alert dispatcher.
- `src/quant_engine.py` — Vectorized indicators, multi-lens screening, meta-labeling backtest, and Triple-Barrier reconciliation.
- `src/replay_runner.py` — Chronological historical EOD replay engine and multi-arm comparison runner.
- `src/sandbox_runner.py` — Isolated 5-day dry-run lifecycle verifier for end-to-end pipeline sanity checks.
- `src/schemas.py` — Pydantic v2 contracts for configs, portfolios, positions, orders, and telemetry.
- `src/security.py` — Argon2id password hashing, JWT authentication, and secret-redacting log filter.
- `src/storage.py` — Atomic POSIX JSON state persistence and Google Cloud Storage manager.

## `api/` (Cloud Run Web API)
- `api/__init__.py` — Package marker for the FastAPI web service.
- `api/main.py` — FastAPI server exposing desk, inspector, audit, scan, rebalance, and admin endpoints.

## `frontend/` (SIRIX PWA Configuration & Static Assets)
- `frontend/.env.example` — Environment variable template for frontend API base URL configuration.
- `frontend/.gitignore` — Frontend ignore rules for build outputs and local environment files.
- `frontend/.npmrc` — npm registry and package installation configuration for frontend builds.
- `frontend/index.html` — Single-page HTML shell mounting the React PWA and manifest.
- `frontend/package.json` — Frontend dependencies and Vite build, dev, and typecheck scripts.
- `frontend/tsconfig.json` — TypeScript compiler options and strict type-checking rules for frontend.
- `frontend/vite.config.ts` — Vite bundler configuration and local API dev proxy settings.
- `frontend/public/manifest.webmanifest` — Progressive Web App manifest defining app name, icons, and display mode.
- `frontend/public/sw.js` — Service worker handling PWA offline caching and update invalidation.

## `frontend/src/` (React UI & Client Logic)
- `frontend/src/App.tsx` — Root three-tab application shell, header bar, and settings drawer trigger.
- `frontend/src/main.tsx` — React DOM entry point registering providers and service worker.
- `frontend/src/index.css` — Base global CSS reset, typography, and layout utility styles.
- `frontend/src/vite-env.d.ts` — Vite client TypeScript environment type declarations.
- `frontend/src/api/client.ts` — Typed HTTP client for desk, audit, scan, rebalance, and auth endpoints.
- `frontend/src/config/runtimeConfig.ts` — Runtime API base URL resolution and environment configuration helper.
- `frontend/src/context/AuthContext.tsx` — React context managing user authentication state, token storage, and login flow.
- `frontend/src/context/PreferencesContext.tsx` — React context persisting language, theme, and user display preferences.
- `frontend/src/i18n/translations.ts` — Bilingual English and Hebrew UI translation dictionary and RTL strings.
- `frontend/src/styles/themes.css` — CSS custom property tokens for dark and light visual themes.
- `frontend/src/types/sirix.ts` — TypeScript interfaces mirroring backend desk, lens, position, and audit schemas.
- `frontend/src/utils/marketTime.ts` — Client-side NYSE session countdown and market status formatting utilities.
- `frontend/src/components/auth/LoginScreen.tsx` — Authentication gate form for signing into the SIRIX platform.
- `frontend/src/components/common/TermTooltip.tsx` — Interactive glossary tooltip explaining quantitative trading metrics in place.
- `frontend/src/components/desk/deskUtils.ts` — Pure formatting and percentage calculation helpers for desk components.
- `frontend/src/components/desk/HomeDeskView.tsx` — Primary Home tab composing lens selector, daily orders, chart, and holdings.
- `frontend/src/components/desk/LensPortfolioList.tsx` — Active-lens holdings table showing capital allocation, heat, weights, and consensus.
- `frontend/src/components/desk/LensSelectorStrip.tsx` — Multi-lens switcher strip displaying per-lens returns and daily order badges.
- `frontend/src/components/desk/MultiLensChart.tsx` — Re-based multi-lens equity curve chart with benchmark overlay and crosshair.
- `frontend/src/components/desk/RebalanceCalculator.tsx` — Read-only dual-mode portfolio rebalance and drift calculator card.
- `frontend/src/components/desk/RocketLensPanel.tsx` — Dedicated status and progressive-exposure panel for the Rocket satellite lens.
- `frontend/src/components/desk/TodayOrdersZone.tsx` — Daily buy/sell action list with auto-collapse and execution checklist.
- `frontend/src/components/inspector/PositionInspector.tsx` — Deep-dive position modal with OHLC barrier chart and cross-lens consensus.
- `frontend/src/components/preferences/SettingsDrawer.tsx` — Settings modal controlling theme, language, and guarded portfolio epoch reset.
- `frontend/src/components/search/UniverseSearchView.tsx` — Ticker search and four-stage screening funnel with multi-lens decision matrix.
- `frontend/src/components/stats/StatsAuditView.tsx` — Cross-lens KPI scorecard table and unified closed-trades audit log.

## `config/` (Strategy & Universe Configuration)
- `config/constituents/MID.csv` — Curated S&P MidCap 400 constituent ticker list.
- `config/excluded_tickers.txt` — Manually excluded ticker denylist filtered out before universe ingestion.
- `config/index_registry.json` — Externalized index screening thresholds, ATR barrier multipliers, and universe parameters.

## `data/` (Tracked Portfolio & Telemetry State)
- `data/.gitkeep` — Keeps the data directory tracked in Git.
- `data/eod_heartbeat.json` — Root-level latest EOD pipeline execution timestamp and health status.
- `data/equity_curve.json` — Root-level daily portfolio equity time series for TWR tracking.
- `data/equity_history.json` — Root-level historical equity snapshots across portfolio epochs.
- `data/portfolio_epochs.json` — Root-level metadata log of portfolio epoch resets and baselines.
- `data/preferences.json` — Root-level default user dashboard preferences snapshot.
- `data/state.json` — Root-level consolidated system and epoch state metadata.
- `data/trade_history.json` — Root-level ledger of completed historical trades and realized P&L.
- `data/virtual_portfolio.json` — Root-level active multi-lens virtual portfolio positions and cash balances.
- `data/state/eod_heartbeat.json` — Canonical state-directory EOD execution heartbeat and status payload.
- `data/state/eod_telemetry.json` — Canonical EOD funnel metrics, screening counts, and runtime telemetry.
- `data/state/equity_curve.json` — Canonical daily equity curve series consumed by API and charts.
- `data/state/equity_history.json` — Canonical historical equity ledger across multi-lens epochs.
- `data/state/portfolio_epochs.json` — Canonical registry of active and archived portfolio epochs.
- `data/state/state.json` — Canonical runtime state summary synced between EOD pipeline and GCS.
- `data/state/trade_history.json` — Canonical closed-trade audit log across all strategy lenses.
- `data/state/virtual_portfolio.json` — Canonical multi-tenant, multi-lens portfolio ledger persisted after EOD runs.
- `data/users/usr_sirix_primary/preferences.json` — Persisted UI preferences for the primary SIRIX user tenant.

## `scripts/` (Operational & Validation Utilities)
- `scripts/publish_to_staging_gcs.py` — Validates and uploads replay artifacts to an isolated staging GCS prefix.
- `scripts/reset_portfolio.py` — Performs controlled portfolio epoch resets with pre-reset backup snapshots.
- `scripts/validation_protocol.py` — Orchestrates 2x2 factorial ablation validation, zero-drift checks, and Go/No-Go reports.
- `scripts/verify_system.py` — Static AST, import, schema, and configuration integrity verification suite.

## `.github/workflows/` (CI/CD & Automation)
- `.github/workflows/_replay_year_worker.yml` — Reusable single-year historical replay worker invoked by multi-year chains.
- `.github/workflows/ablation_autopilot.yml` — Self-disabling scheduled orchestrator polling and advancing 2x2 ablation validation phases.
- `.github/workflows/ablation_validation_protocol.yml` — Manual workflow dispatching 2x2 factorial ablation protocol phases and aggregation.
- `.github/workflows/chained_multi_year_replay.yml` — Chains six sequential yearly replays (2021–2026) with multi-arm comparison.
- `.github/workflows/daily_quant_pipeline.yml` — Scheduled weekday EOD quant pipeline syncing state to GCS and Git.
- `.github/workflows/deploy_cloud_run.yml` — Builds Docker image on `main` pushes and deploys to Cloud Run.
- `.github/workflows/historical_replay.yml` — Manual chronological historical EOD replay over a specified date window.
- `.github/workflows/publish_alpha_to_staging.yml` — Downloads chained replay artifacts and publishes them to staging GCS.
- `.github/workflows/reset_portfolio.yml` — Manual guarded workflow executing a controlled portfolio epoch reset.
- `.github/workflows/setup_cloud_scheduler.yml` — Provisions Google Cloud Scheduler cron job triggering exact-SLA EOD runs.
- `.github/workflows/staging_unified_30_35_35_shadow.yml` — Isolated daily dry-run shadow workflow for the staging unified allocation branch.

## `tests/` (Automated Test Suite)
- `tests/__init__.py` — Package marker for the pytest verification suite.
- `tests/test_api_contracts.py` — Verifies FastAPI desk, audit, rebalance, rocket, and auth response contracts.
- `tests/test_cash_yield.py` — Tests point-in-time `^IRX` idle-cash yield accrual and attribution math.
- `tests/test_data_ingestion_alpaca.py` — Tests Alpaca data ingestion, sliding-window sync, and split-guard hydration.
- `tests/test_drawdown_throttle.py` — Tests rolling-peak drawdown tiers, asymmetric recovery, and legacy HWM compatibility.
- `tests/test_market_time.py` — Tests NYSE holiday calendar, settlement cutoffs, and UTC scheduling math.
- `tests/test_notifier_funnel.py` — Tests Telegram HTML formatting, message chunking, and funnel summary output.
- `tests/test_quant_engine.py` — Tests indicators, screening gates, meta-labeling, Triple-Barrier exits, and heat caps.
- `tests/test_replay_runner.py` — Tests chronological replay ordering, overwrite guards, backups, and multi-arm scoring.
- `tests/test_rocket_lens.py` — Tests Rocket lens progressive exposure state machine, screening, and exits.
- `tests/test_security_secrets.py` — Tests Argon2id hashing, JWT lifecycle, and secret redaction in logs.
- `tests/test_sniper_selectivity.py` — Tests Sniper lens selectivity thresholds and entry qualification gates.
- `tests/test_universe_hygiene.py` — Tests ETF/fund filtering, liquidity gates, and excluded-ticker universe hygiene.
- `tests/test_validation_protocol.py` — Tests ablation protocol orchestration, zero-drift checks, and Go/No-Go report generation.

## `docs/` (PRDs, Architecture & System Guides)
- `docs/SIRIX_SYSTEM_GUIDE_HE.md` — Comprehensive Hebrew end-to-end system guide covering engine logic and operations.
- `docs/SIRIX_SYSTEM_GUIDE_HE.html` — Styled RTL HTML export of the Hebrew SIRIX system guide.
- `docs/engine-prd/Swing-Quant-Engine.md` — Master engineering roadmap checklist spanning Phases A through E.
- `docs/engine-prd/Rising Star Trend Engine - Master PRD v1.1 (V2).md` — Master product requirements document for the Rising Star Trend Engine.
- `docs/engine-prd/E.1 - PRD_ Portfolio Epoch Reset & Cache Invalidation.md` — PRD specifying controlled portfolio epoch resets and Cloud Run cache invalidation.
- `docs/engine-prd/E.2 - PRD_ Multi-Lens Style Parliament Engine (פרלמנט הסגנונות).md` — PRD defining the multi-lens style parliament architecture and consensus scoring.
- `docs/engine-prd/E.3 - PRD_ Rocket Lens (Autonomous High-Growth Satellite).md` — PRD specifying the Rocket satellite lens, progressive exposure, and rebalance drift.
- `docs/engine-prd/E.4_historical_eod_replay_engine_prd.md` — PRD for the chronological historical EOD replay and validation engine.
- `docs/engine-prd/Step A.1 Business Requirements Definition.md` — Phase A.1 business goals, hold periods, and operational boundaries.
- `docs/engine-prd/Step A.2 Data & System Requirements Document.md` — Phase A.2 data sources, latency constraints, and schema requirements.
- `docs/engine-prd/Step A.3 Technical Stack Selection Document.md` — Phase A.3 Python libraries, execution environment, and version control choices.
- `docs/engine-prd/Step B.1 Screening & Momentum Algorithm Design document.md` — Phase B.1 quantitative momentum, breakout, and volatility screening rules.
- `docs/engine-prd/Step B.2 Risk Management & ATR Model specification document.md` — Phase B.2 ATR stop-loss, take-profit, and position sizing risk model.
- `docs/engine-prd/Step B.3 Internal Data Structure & Schema Validation specification document.md` — Phase B.3 Pydantic v2 internal data structures and validation contracts.
- `docs/engine-prd/Step C.1 Data Ingestion Pipeline & Smart Sliding Window Implementation.md` — Phase C.1 Parquet sliding-window ingestion and split-guard specification.
- `docs/engine-prd/Step C.2 Quant Engine Logic Implementation.md` — Phase C.2 vectorized screening, meta-labeling, and barrier implementation spec.
- `docs/engine-prd/Step C.3 Unit Testing & Verification.md` — Phase C.3 deterministic pytest verification strategy and coverage specification.
- `docs/engine-prd/Step D.1 Environment Setup & Dependency Management specification and implementation document.md` — Phase D.1 pinned dependencies, repo layout, and reproducible environment spec.
- `docs/engine-prd/Step D.2 GitHub Actions Workflow & EOD Orchestration Specification (Alpaca v2 Edition).md` — Phase D.2 GitHub Actions EOD scheduling and orchestration specification.
- `docs/engine-prd/Step D.3 Security & Secrets Management Specification (Alpaca v2 Edition).md` — Phase D.3 GitHub Secrets, token hygiene, and security controls spec.
- `docs/engine-prd/Step E.1 Dispatch Channel Integration Specification (Telegram Bot API — Alpaca v2 Edition).md` — Phase E.1 Telegram Bot API HTML telemetry dispatch specification.
- `docs/engine-prd/Step E.2 End-to-End Sandbox Dry Run.md` — Phase E.2 five-day simulated dry-run verification protocol.
- `docs/engine-prd/Step E.3 Production Deployment & Operational Runbook (Alpaca v2 Edition).md` — Phase E.3 production rollout checklist and operational runbook.
- `docs/ui-spec/F00_SIRIX_MASTER_ARCHITECTURE.md` — Master frontend architecture and design system specification for SIRIX PWA.
- `docs/ui-spec/F01_data_contracts_auth_edge_states_spec.md` — Frontend data contracts, authentication flow, and edge-state handling spec.
- `docs/ui-spec/F02_search_audit_log_user_preferences_spec.md` — Specification for universe search, closed-trade audit log, and user preferences.
- `docs/ui-spec/F03_portfolio_home_deep_dive_inspector_spec.md` — Specification for portfolio home view and position deep-dive inspector.
- `docs/ui-spec/F04_multi_lens_style_parliament_ui_spec.md` — UI specification for multi-lens parliament views and dual-mode rebalance calculator.
- `docs/ui-spec/v2/00_INDEX_AND_FOUNDATION.md` — GUI v2 index, navigation shell, and percentage-first design foundation.
- `docs/ui-spec/v2/01_DAILY_ORDERS_DESK.md` — GUI v2 specification for the Daily Orders Desk zone.
- `docs/ui-spec/v2/02_MULTI_LENS_CHART.md` — GUI v2 specification for the re-based multi-lens performance chart.
- `docs/ui-spec/v2/03_PORTFOLIO_AND_INSPECTOR.md` — GUI v2 specification for lens holdings list and position inspector.
- `docs/ui-spec/v2/04_STATS_AND_AUDIT.md` — GUI v2 specification for cross-lens KPI stats and unified audit log.
- `docs/ui-spec/v2/05_UNIVERSE_SCAN.md` — GUI v2 specification for the universe scan funnel and search matrix.
- `docs/ui-spec/v2/06_SETTINGS_AND_GOVERNANCE.md` — GUI v2 specification for settings drawer and epoch reset governance.
- `docs/ui-spec/v2/07_API_CONTRACTS_AND_MAPPING.md` — GUI v2 backend API contracts, frontend file mapping, and acceptance tests.
