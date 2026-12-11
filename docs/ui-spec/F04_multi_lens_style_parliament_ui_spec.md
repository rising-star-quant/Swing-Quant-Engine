# **F04: SIRIX Multi-Lens Style Parliament & Comparative UI Specification**

**Document ID:** `04_STYLE_PARLIAMENT_MULTI_LENS`  
**Target Branch:** `feat/adaptive-client`  
**Parent Hub:** `00_SIRIX_MASTER_ARCHITECTURE.md`  
**Linked Specs:** `f01_sirix_data_contracts_auth_edge_states_specification.md`, `F03_portfolio_home_deep_dive_inspector_spec.md`, `E.2 - PRD: Multi-Lens Style Parliament Engine`

# **1\. Architectural Purpose & Zero-Override Continuity**

This specification extends the **SIRIX Progressive Web App (PWA)** and **FastAPI Telemetry Bridge** (`/api/*`) to support **Style Parliament** — allowing the user to switch seamlessly between three autonomous quantitative strategy lenses (**Sniper**, **Balanced**, and **Trend Rider**) evaluated daily on the same US equity universe (`RUT_2000` \+ `SP_400`).

## **Core Invariants**

* **Strict Read-Only Lens Switching:** Switching between lenses updates the visual context (NAV, Portfolio Heat, active positions, barrier levels, and equity curve) without permitting any manual order execution, parameter editing, or override (`Zero-Override Mandate`).  
* **Instant Client-Side Context Switching:** All three lens payloads are hydrated from the single atomic `virtual_portfolio.json` state object in GCS, enabling sub-50ms switching on iPhone PWA and Desktop without full-page reloads.  
* **Backward Compatibility:** Omitting the `?lens=` query parameter on existing API endpoints defaults strictly to `balanced`, preserving full compatibility with `f01` contracts.

## **Lens Policy Architecture Matrix**

| Strategy Lens | Execution Gate Policy | Barrier Dynamic | Target Horizon | Stop Dynamic | Max Positions / Heat Cap |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **Sniper** | Primary Score \$\\ge 88\$, EV \$\\ge 0.35R\$ | 1.5× ATR Target | 10 Trading Days | Tight Ratchet (1.5× ATR) | 4 Max / 5.0% Heat |
| **Balanced** (Default) | Primary Score \$\\ge 75\$, EV \$\\ge 0.20R\$ | 2.0× ATR Target | 14 Trading Days | Standard Chandelier (2.5× ATR) | 6 Max / 6.0% Heat |
| **Trend Rider** | Primary Score \$\\ge 70\$, EV \$\\ge 0.15R\$ | Uncapped (\$\\infty\$ TP) | 60 Trading Days | Wide Chandelier (3.5× ATR) | 8 Max / 8.0% Heat |

# **2\. Backend API & Pydantic v2 Data Contracts Extension (`f01` Delta)**

## **2.1 Query Parameter Extension on Existing Endpoints**

The following endpoints from `f01` accept an optional `lens` query parameter (`Literal["sniper", "balanced", "trend_rider"] = "balanced"`):

* `GET /api/portfolio/summary?lens=balanced`  
* `GET /api/portfolio/equity-curve?lens=balanced`  
* `GET /api/portfolio/audit-ledger?lens=balanced`

## **2.2 ActivePositionDTO & PortfolioSummaryResponse Updates**

To support `Trend Rider` (where `Take-Profit` is uncapped and `max_holding_days` is `60`) alongside `Sniper` (`10` days) and `Balanced` (`14` days):

```py
from datetime import datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, Field

StyleLensId = Literal["sniper", "balanced", "trend_rider"]

class LensPolicyBadgeDTO(BaseModel):
    lens_id: StyleLensId
    display_name: str
    entry_gate_label: str = Field(..., description="e.g. 'Score >= 88 • EV >= 0.35R'")
    stop_atr_mult: float
    profit_atr_mult: Optional[float] = Field(
        None, description="None when Take-Profit barrier is uncapped (Trend Rider)"
    )
    max_holding_days: int
    chandelier_atr_mult: float

class ActivePositionDTO(BaseModel):
    ticker: str
    index_source: Literal["RUT_2000", "SP_400", "SP_500"]
    entry_date: str
    entry_price: float = Field(..., gt=0)
    current_price: float = Field(..., gt=0)
    shares: int = Field(..., gt=0)
    initial_stop_price: float = Field(..., gt=0)
    ratchet_stop_price: float = Field(..., gt=0)
    take_profit_price: Optional[float] = Field(
        None, description="Null for Trend Rider positions with uncapped upside"
    )
    atr_14: float = Field(..., gt=0)
    meta_confidence_phi: float = Field(..., ge=0.5, le=1.25)
    days_held: int = Field(..., ge=0)
    max_holding_days: int = Field(..., gt=0, description="10 for Sniper, 14 for Balanced, 60 for Trend Rider")
    unrealized_pnl_usd: float
    unrealized_pnl_pct: float
    unrealized_r_multiple: float
    open_risk_usd: float = Field(..., ge=0)

class PortfolioSummaryResponse(BaseModel):
    as_of_utc: datetime
    active_lens: LensPolicyBadgeDTO
    total_equity_usd: float = Field(..., gt=0)
    cash_balance_usd: float = Field(..., ge=0)
    invested_capital_usd: float = Field(..., ge=0)
    portfolio_heat_pct: float = Field(..., ge=0.0, le=15.0)
    max_heat_cap_pct: float = Field(..., gt=0.0)
    open_positions_count: int = Field(..., ge=0)
    max_positions_cap: int = Field(..., gt=0)
    cumulative_return_pct: float
    win_rate_pct: float = Field(..., ge=0.0, le=100.0)
    expectancy_r: float
    positions: List[ActivePositionDTO]
```

## **2.3 Comparative Parliament Endpoint (`GET /api/parliament/comparison`)**

Returns a comparative snapshot of all three lenses for the Parliament Leaderboard strip and multi-line Equity Curve overlay:n  
class LensComparisonCardDTO(BaseModel):  
lens\_id: StyleLensId  
display\_name: str  
total\_equity\_usd: float  
cumulative\_return\_pct: float  
daily\_change\_pct: float  
portfolio\_heat\_pct: float  
max\_heat\_cap\_pct: float  
open\_positions\_count: int  
max\_positions\_cap: int  
win\_rate\_pct: float  
avg\_winner\_r: float  
max\_drawdown\_pct: float

class ParliamentComparisonResponse(BaseModel):  
as\_of\_utc: datetime  
epoch\_id: int  
lenses: List\[LensComparisonCardDTO\]  
aligned\_equity\_series: List\[dict\] \= Field(  
...,  
description="Array of { date, sniper\_nav, balanced\_nav, trend\_rider\_nav, benchmark\_iwm\_norm }"  
)

```

## 3. UI Hierarchy & Component Specifications (`F03` Integration)

### 3.1 Lens Switcher Segmented Control (Zone 1 Top Bar)

Positioned directly below the `SIRIX • AUTONOMOUS` header strip inside Zone 1 (`--bg-canvas`):

* **Layout:** Full-width 3-segment pill container (`--bg-surface`, `1px solid var(--border-subtle)`, `rounded-xl`, `height: 38px`, `padding: 3px`).
* **Segments (Start to End):**
  1. `Sniper` (Compact subtitle/badge: `10d • 1.5x`)
  2. `Balanced` (Default active pill, `--accent-brand`, `14d • 2.0x`)
  3. `Trend Rider` (`60d • ∞ TP`)
* **Behavior:** Selecting a pill immediately updates Zone 1 (Hero Equity, Daily/Inception returns, and dynamic Heat Gauge denominator `5.0%` vs `6.0%` vs `8.0%`), Zone 2 (`Audit Log` closed trade counts for that lens), and Zone 3 (Active Equity List).

### 3.2 Dynamic 14d / 10d / 60d Position Timeline Bar (`F03` Zone 3 Update)

The flush `3px` bottom progress bar on each position card dynamically scales to the active lens's `max_holding_days` (`10` for Sniper, `14` for Balanced, `60` for Trend Rider):

* `progress_pct = min(100, (days_held / max_holding_days) * 100)`
* **Color Thresholds (Ratio-Based):**
  * `0% – 50%` of horizon: `--status-fresh` (`#0284C7` Cyan / Sky)
  * `51% – 80%` of horizon: `--status-warn` (`#D97706` Amber / Ochre)
  * `81% – 100%` of horizon: `--status-risk` (`#DC2626` Crimson / Red — imminent Time-Barrier exit)

### 3.3 Deep-Dive Position Inspector Adaptation (`F03` Section 3)

When inspecting a `Trend Rider` position where `take_profit_price` is `null`:

* The Upper Barrier row in the Triple-Barrier cage displays **`UNCAPPED (Chandelier Only)`** with an informational `ⓘ` tooltip explaining that exits are governed exclusively by the `3.5 * ATR` Chandelier Stop or the 60-day vertical time barrier.
* The risk/reward metric displays `N/A (Open Trend)` in place of a bounded fixed-target multiple.

### 3.4 Parliament Arena Comparison Drawer / View

Accessible via a compact **`Compare Lenses`** trigger pill next to the `Audit Log` boundary bar (Zone 2):

* **Top Section — 3-Column Comparative Matrix:** Displays `Sniper`, `Balanced`, and `Trend Rider` side-by-side (horizontally scrollable cards on mobile `< 640px`, 3-column grid on desktop $\ge 1024\text{px}$) highlighting **Total Return %**, **Win Rate %**, **Avg Winner (R)**, and **Max Drawdown %** to illustrate the statistical trade-off between high-accuracy swing scalping (`Sniper`) and fat-tail trend capture (`Trend Rider`).
* **Bottom Section — Multi-Line Equity Curve Overlay:** Renders synchronized historical NAV curves for all three lenses alongside the normalized `IWM` benchmark (`dir="ltr"`).

## 4. Edge States & Graceful Degradation

### 4.1 Legacy Single-Portfolio Fallback

If `virtual_portfolio.json` in GCS predates the `E.2` migration (contains only a flat root portfolio without `tenant_portfolios`), the FastAPI backend hydrates `balanced` from the root object and marks `sniper` and `trend_rider` as `AWAITING_NEXT_EOD` in the UI switcher without throwing HTTP 500 errors.

### 4.2 Zero Open Positions in Strict Lens (`Sniper`)

Because `Sniper` enforces `Primary Score >= 88` and `EV >= 0.35R`, it may legitimately hold `0 / 4` positions during low-momentum regimes. Zone 3 displays a clean diagnostic empty state: `"0 Active Positions — Sniper Gate awaiting Score >= 88 & EV >= 0.35R"` rather than an error banner.

### 4.3 Out-of-Sync Epoch Invalidation

When comparing lenses in the Parliament Arena Drawer, client checks each lens's `as_of_utc`. If any lens exhibits an epoch drift $> 24$ hours relative to the latest lens timestamp:

* The out-of-date lens card renders a subtle amber warning badge: `Stale Epoch (Resyncing)`.
* Multi-line equity curves automatically clip to the latest common historical trading date to prevent distorted comparative drawdowns.
```

