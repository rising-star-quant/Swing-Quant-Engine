# SIRIX GUI v2 — Backend API Contracts, Formulas & Frontend Code Mapping

**Document ID:** `V2-07_API_CONTRACTS_AND_MAPPING`  
**Parent Hub:** [`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)  
**Backend Target:** `api/main.py` (FastAPI + Pydantic v2)  
**Frontend Targets:** `frontend/src/types/sirix.ts`, `frontend/src/api/client.ts`, `frontend/src/components/desk/*`, `frontend/src/components/stats/*`

---

## 1. Backward Compatibility & Single-Fetch Efficiency

- **All existing v1 endpoints remain intact** (`/api/v1/portfolio`, `/api/v1/parliament/comparison`, `/api/v1/positions/{ticker}`, `/api/v1/audit-log`, `/api/v1/search/{ticker}`, `/api/v1/preferences`) so existing contract tests (`tests/test_api_contracts.py`) continue passing without regressions.
- **New Unified Live Desk Endpoint (`GET /api/v1/desk`):** Hydrates the entire `Home` screen (all 3 lenses' summaries, today's `SELL` / `BUY` orders, open holdings with pre-computed allocation `%`, stop/TP `%`, consensus maps, and aligned multi-lens equity series) in **one atomic HTTP request** from `virtual_portfolio.json` + `equity_history.json`. Switching lenses on `Home` becomes **instantaneous (0ms network latency)**.

---

## 2. New & Extended FastAPI Contracts (`api/main.py`)

### 2.1 `GET /api/v1/desk` (Primary Home Payload)

```python
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field

StyleLensId = Literal["sniper", "balanced", "trend_rider"]

class DailySellOrderDTO(BaseModel):
    ticker: str
    universe: Literal["RUT", "MID"]
    exit_reason: str  # Human-readable: "Take Profit", "Chandelier Stop", "Stop Loss", "Time Barrier"
    exit_date: str    # YYYY-MM-DD

class DailyBuyOrderDTO(BaseModel):
    ticker: str
    universe: Literal["RUT", "MID"]
    weight_pct: float = Field(..., ge=0.0, le=100.0)
    stop_distance_pct: float  # Negative signed % from entry/current price, e.g. -4.8
    tp_distance_pct: Optional[float] = None  # Positive signed % or None for Trend Rider (∞)
    max_holding_days: int
    consensus_lenses: List[StyleLensId] = Field(default_factory=list)

class DailyLensOrdersDTO(BaseModel):
    sell: List[DailySellOrderDTO] = Field(default_factory=list)
    buy: List[DailyBuyOrderDTO] = Field(default_factory=list)

class DeskHoldingDTO(BaseModel):
    ticker: str
    company_name: Optional[str] = None
    universe: Literal["RUT", "MID"]
    entry_date: str
    entry_price: float
    current_price: float
    weight_pct: float = Field(..., ge=0.0, le=100.0)
    unrealized_pnl_pct: float
    stop_price: float
    stop_distance_pct: float
    take_profit_price: Optional[float] = None
    tp_distance_pct: Optional[float] = None
    days_held: int
    max_holding_days: int
    timeline_phase: Literal["FRESH", "MATURING", "CRITICAL"]
    consensus_lenses: List[StyleLensId] = Field(default_factory=list)
    conviction_score: Optional[float] = None

class DeskLensSnapshotDTO(BaseModel):
    lens_id: StyleLensId
    display_name: str
    policy_summary: str
    lens_status: Literal["ACTIVE", "AWAITING_NEXT_EOD"] = "ACTIVE"
    invested_pct: float
    cash_pct: float
    portfolio_heat_pct: float
    max_heat_cap_pct: float
    open_positions_count: int
    max_positions_cap: int
    daily_return_pct: float
    cumulative_return_pct: float
    max_drawdown_pct: float
    win_rate_pct: float
    avg_winner_pct: float
    avg_loser_pct: float
    avg_hold_days: float
    closed_trades_count: int
    today_orders: DailyLensOrdersDTO
    holdings: List[DeskHoldingDTO]

class AlignedEquityPointDTO(BaseModel):
    date: str  # YYYY-MM-DD
    sniper_nav: float
    balanced_nav: float
    trend_rider_nav: float
    benchmark_iwm_norm: float
    benchmark_mdy_norm: Optional[float] = None
    benchmark_spy_norm: Optional[float] = None

class DeskResponseContract(BaseModel):
    as_of_eod: str  # YYYY-MM-DD
    as_of_utc: str
    epoch_id: int
    epoch_alias: str
    state_revision_id: str
    environment: Literal["production", "staging", "sandbox", "test"] = "production"
    kill_switch_active: bool = False
    lenses: Dict[StyleLensId, DeskLensSnapshotDTO]
    equity_series: List[AlignedEquityPointDTO]
```

### 2.2 Extended `GET /api/v1/audit-log?lens=all`
- Extends `lens` query parameter from `StyleLensId` to `Literal["all", "sniper", "balanced", "trend_rider"] = "balanced"`.
- Adds `lens_id: StyleLensId` and `realized_pnl_pct: float` to each `AuditLogItemContract`.
- Excludes `EPOCH_RESET_LIQUIDATION` by default unless `include_epoch_resets=true` is explicitly passed.

### 2.3 Extended `GET /api/v1/search/{ticker}`
- Appends `lens_decisions: Dict[StyleLensId, LensSearchDecisionDTO]` to `SearchTickerResponseContract`:
  - `status: Literal["HELD", "PASS", "QUEUE", "REJECT"]`
  - `reason: str` (deterministic gate/position explanation for each lens).

---

## 3. Deterministic Backend Computation Formulas

All percentage calculations are computed deterministically on the backend from `virtual_portfolio.json` and `equity_history.json`:

1. **Position Allocation Weight (`weight_pct`):**
   $$\text{weight\_pct} = \frac{\text{shares} \times \text{current\_price}}{\text{total\_equity}} \times 100$$
2. **Invested `%` & Cash `%`:**
   $$\text{invested\_pct} = \sum_{p \in \text{open}} \text{weight\_pct}_p, \qquad \text{cash\_pct} = \max(0, 100 - \text{invested\_pct})$$
3. **Unrealized P&L `%`:**
   $$\text{unrealized\_pnl\_pct} = \left(\frac{\text{current\_price} - \text{entry\_price}}{\text{entry\_price}}\right) \times 100$$
4. **Stop & Take-Profit Distance `%`:**
   $$\text{stop\_distance\_pct} = \left(\frac{\text{trailing\_stop\_price} - \text{current\_price}}{\text{current\_price}}\right) \times 100$$
   $$\text{tp\_distance\_pct} = \begin{cases} \left(\frac{\text{take\_profit\_price} - \text{current\_price}}{\text{current\_price}}\right) \times 100 & \text{if } \text{take\_profit\_price} \neq \text{None} \\ \text{None} & \text{otherwise (Trend Rider)} \end{cases}$$
5. **Today's Orders Detection (Per Lens on `as_of_date`):**
   - `today_orders.sell`: all records in `closed_trades_audit` where `exit_date == as_of_date` AND `exit_reason != "EPOCH_RESET_LIQUIDATION"`.
   - `today_orders.buy`: all positions in `open_positions` where `entry_date == as_of_date`.
6. **Consensus Detection (`consensus_lenses`):**
   - For any ticker $T$ in lens $L$, `consensus_lenses = [other for other in ("sniper", "balanced", "trend_rider") if other != L and T in open_positions[other]]`.
7. **Closed-Trade Percentage Stats (Per Lens, excluding `EPOCH_RESET_LIQUIDATION`):**
   - `realized_pnl_pct = ((exit_price - entry_price) / entry_price) * 100`
   - `win_rate_pct`: fraction with `realized_pnl_pct > 0`
   - `avg_winner_pct` / `avg_loser_pct`: mean of positive / non-positive `realized_pnl_pct`
   - `avg_hold_days`: mean `bars_held`
8. **Timeframe Re-Basing (`1D` .. `ALL`):**
   - Performed client-side in `MultiLensChart.tsx` over `equity_series` for instant 60fps switching with zero extra API calls (formula defined in [`02_MULTI_LENS_CHART.md`](./02_MULTI_LENS_CHART.md#42-strict-re-basing-formula-000-origin)).

---

## 4. Modular Frontend Component Architecture (`frontend/src/`)

Each PRD module maps 1-to-1 to a clean directory/file in `frontend/src/`:

```text
frontend/src/
├── App.tsx                                    # V2-00: 3-Tab Shell (Home | Stats & Audit | Scan) + Header + Settings trigger
├── api/client.ts                              # V2-07: getDesk(), getUnifiedAuditLog(), searchTicker3Lens()
├── types/sirix.ts                             # V2-07: DeskResponse, DeskLensSnapshot, DailyOrders, Consensus types
├── components/
│   ├── desk/
│   │   ├── HomeDeskView.tsx                   # V2-00: Composes Zones 1–3 on Home
│   │   ├── LensSelectorStrip.tsx              # V2-02: 3-Lens selector cards with timeframe % + daily order indicator
│   │   ├── TodayOrdersZone.tsx                # V2-01: Active-lens SELL/BUY lists + "0 Today" auto-collapse + local checklist
│   │   ├── MultiLensChart.tsx                 # V2-02: 3-Lens + dashed Benchmark line chart, 1D..ALL re-based 0%, crosshair
│   │   └── LensPortfolioList.tsx              # V2-03: Invested/Cash % bar, Heat %, holdings with Weight % & ✦ Consensus icon
│   ├── inspector/
│   │   └── PositionInspector.tsx              # V2-03: OHLC chart (% barriers) + Cross-Lens Consensus strip + 1-click jump
│   ├── stats/
│   │   └── StatsAuditView.tsx                 # V2-04: 3-Lens % KPI table + Unified Closed Trades Audit Log
│   ├── search/
│   │   └── UniverseSearchView.tsx             # V2-05: 4-Stage Funnel + 3-Lens Decision Matrix
│   └── preferences/
│       └── SettingsDrawer.tsx                 # V2-06: Header Settings modal + collapsed <details> Kill-Switch
```

### Legacy Components to Retire / Consolidate During Implementation
- `PortfolioHomeView.tsx`, `LensSwitcher.tsx`, `ContinuousEquityChart.tsx`, `ParliamentArenaDrawer.tsx`, `AuditLogDrawer.tsx` → superseded by `components/desk/*` and `components/stats/StatsAuditView.tsx`.
- `PreferencesView.tsx` (as a full-page tab) → refactored into `SettingsDrawer.tsx` triggered from Header `⚙️`.

---

## 5. Verification & Acceptance Test Gates

Before merging the GUI v2 implementation to `main`:
1. **Backend (`pytest tests/test_api_contracts.py`):**
   - `test_desk_endpoint_returns_all_three_lenses_and_percentages`: verifies `invested_pct + cash_pct ≈ 100`, `weight_pct`, `stop_distance_pct`, `consensus_lenses` (`CSCO`/`XERS` cross-detected), and `today_orders` (`PGNY` detected as sell on `2026-12-14`, `EPOCH_RESET_LIQUIDATION` excluded).
   - `test_audit_log_unified_all_lenses_and_pct`: verifies `?lens=all` merges all 3 lenses sorted by `exit_date DESC` with accurate `realized_pnl_pct`.
   - `test_search_returns_three_lens_decisions`: verifies simultaneous 3-lens decision matrix for held, passing, and outside-universe tickers.
2. **Frontend (`npm run build` + `npx tsc --noEmit` in `frontend/`):**
   - Zero TypeScript errors and clean Vite production bundle.
   - Default language renders in English (`en`, `LTR`) on fresh session.
   - Zero virtual `$100,000` hero equity strings rendered on `Home` or `Stats & Audit`.
   - Verified across Desktop (`>= 1024px`) and Mobile PWA (`390px`) viewports in all 3 themes (`obsidian-dark`, `sirius-ice-light`, `midnight-sapphire`).
