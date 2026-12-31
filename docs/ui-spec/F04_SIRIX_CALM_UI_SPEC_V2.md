# **F04 V2: SIRIX Multi-Lens Style Parliament & Calm UI Specification**

**Document ID:** 04\_STYLE\_PARLIAMENT\_MULTI\_LENS\_V2  
**Status:** DRAFT (Calm UI & Progressive Disclosure Redesign)  
**Target Branch:** feat/adaptive-client  
**Parent Hub:** 00\_SIRIX\_MASTER\_ARCHITECTURE.md  
**Linked Specs:** f01\_sirix\_data\_contracts\_auth\_edge\_states\_specification.md, F03\_portfolio\_home\_deep\_dive\_inspector\_spec.md, E.2 \- PRD: Multi-Lens Style Parliament Engine, E.3 \- PRD: Rocket Lens

## **1\. Architectural Purpose & Zero-Override Continuity**

This V2 specification replaces the dense single-screen cockpit UI of F04 with a **Calm UI** architecture centered on **3-Layer Progressive Disclosure**. It extends the SIRIX Progressive Web App (PWA) and FastAPI Telemetry Bridge (/api/\*) to monitor the unified three-sleeve autonomous portfolio (**Balanced**, **TrendRider**, and **Rocket V3**) without overwhelming the operator with simultaneous raw metrics.

### **Core Invariants**

> * **Strict Read-Only Lens Switching (Zero-Override Mandate):** Navigating between tabs, cards, and slide-over detail drawers updates the visual context (NAV, Portfolio Heat, active positions, barrier levels, and equity curve) without permitting manual order execution, parameter editing, or override.  
> * **Instant Client-Side Context Switching:** All three sleeve payloads are hydrated from the single atomic virtual\_portfolio.json state object in GCS, enabling sub-50ms drawer and tab transitions on Desktop and mobile PWA without full-page reloads.  
> * **Environment Isolation Indicator:** Strict visual separation between STAGING and PRODUCTION via a persistent, low-noise header badge.  
> * **Backward Compatibility:** Omitting the ?lens= query parameter on existing API endpoints defaults strictly to balanced, preserving full compatibility with f01 contracts.

### **Unified Sleeve Policy Architecture Matrix**

| Strategy Sleeve | Target Weight / Genesis Capital | Risk / Throttle Policy | Stop & Cash Parking Dynamic | UI Visual Accent |
| :---- | :---- | :---- | :---- | :---- |
| **Balanced** (balanced) | 30% (\$30,000) | Core Defensive / Standard | 2.5x ATR Chandelier; 50% SPY / 50% SGOV Cash Parking | Soft Teal / Emerald |
| **TrendRider** (trend\_rider) | 35% (\$35,000) | REGIME\_GATED\_3TIER | 3.5x ATR Chandelier; Uncapped TP; 50% SPY / 50% SGOV | Ice Blue / Sky |
| **Rocket V3** (rocket) | 35% (\$35,000) | High-Growth Momentum | \+3.5% Stop / \-10.5% Cap; 50% SPY / 50% SGOV | Bright Cyan (\#22D3EE) |

 

## **2\. Backend API & Pydantic v2 Data Contracts Extension (f01 Delta)**

### **2.1 Query Parameter Extension on Existing Endpoints**

The following endpoints from f01 accept an optional lens query parameter (Literal\["sniper", "balanced", "trend\_rider", "rocket"\] \= "balanced"):

> * GET /api/portfolio/summary?lens=balanced  
> * GET /api/portfolio/equity-curve?lens=balanced  
> * GET /api/portfolio/audit-ledger?lens=balanced

### **2.2 ActivePositionDTO & PortfolioSummaryResponse Updates**

Updated to support sleeve-level initial\_equity\_usd denominators (preventing hardcoded \$100,000 return distortion), unified regime state badges, and cash parking telemetry:

from datetime import datetime  
from typing import List, Literal, Optional  
from pydantic import BaseModel, Field

StyleLensId \= Literal\["sniper", "balanced", "trend\_rider", "rocket"\]  
MarketRegimeState \= Literal\["BULL / NORMAL", "CAUTION", "RISK-OFF"\]

class LensPolicyBadgeDTO(BaseModel):  
    lens\_id: StyleLensId  
    display\_name: str  
    target\_weight\_pct: float  
    initial\_equity\_usd: float \= Field(..., gt=0, description="Sleeve genesis capital (\$30k / \$35k / \$35k)")  
    entry\_gate\_label: str  
    stop\_rule\_label: str \= Field(..., description="e.g. '+3.5% Stop' or '3.5x ATR Chandelier'")  
    max\_holding\_days: Optional\[int\] \= None

class ActivePositionDTO(BaseModel):  
    ticker: str  
    lens\_id: StyleLensId  
    weight\_pct: float \= Field(..., ge=0.0, le=100.0)  
    entry\_date: str  
    entry\_price: float \= Field(..., gt=0)  
    current\_price: float \= Field(..., gt=0)  
    shares: int \= Field(..., gt=0)  
    ratchet\_stop\_price: float \= Field(..., gt=0)  
    stop\_distance\_pct: float \= Field(..., description="Distance from current price to active stop-loss")  
    take\_profit\_price: Optional\[float\] \= None  
    unrealized\_pnl\_usd: float  
    unrealized\_pnl\_pct: float  
    unrealized\_r\_multiple: float

class PortfolioSummaryResponse(BaseModel):  
    as\_of\_utc: datetime  
    epoch\_id: str \= Field(..., description="e.g. EPOCH\_STAGING\_UNIFIED\_30\_35\_35\_LIVE")  
    environment: Literal\["STAGING", "PRODUCTION"\]  
    regime\_state: MarketRegimeState  
    cash\_parking\_mode: str \= Field(default="50\_SPY\_50\_SGOV")  
    total\_equity\_usd: float \= Field(..., gt=0)  
    initial\_equity\_usd: float \= Field(..., gt=0)  
    cumulative\_return\_pct: float  
    max\_drawdown\_pct: float  
    active\_lens: LensPolicyBadgeDTO  
    open\_positions\_count: int \= Field(..., ge=0)  
    positions: List\[ActivePositionDTO\]

### **2.3 Comparative Parliament Endpoint (GET /api/parliament/comparison)**

Returns synchronized sleeve cards and normalized benchmark series for the Overview chart and Sleeves tab:

class LensComparisonCardDTO(BaseModel):  
    lens\_id: StyleLensId  
    display\_name: str  
    target\_weight\_pct: float  
    initial\_equity\_usd: float  
    total\_equity\_usd: float  
    cumulative\_return\_pct: float  
    open\_positions\_count: int  
    volatility\_label: str  
    sparkline\_series: List\[float\]

class ParliamentComparisonResponse(BaseModel):  
    as\_of\_utc: datetime  
    epoch\_id: str  
    regime\_state: MarketRegimeState  
    lenses: List\[LensComparisonCardDTO\]  
    aligned\_equity\_series: List\[dict\] \= Field(  
        ...,  
        description="Array of { date, portfolio\_nav, balanced\_nav, trend\_rider\_nav, rocket\_nav, spy\_norm }"  
    )

 

## **3\. UI Hierarchy & Component Specifications (Calm UI & Progressive Disclosure)**

The redesigned interface uses a dark charcoal canvas (\#0F1115), subtle borders, generous whitespace, and color reserved strictly for meaning (emerald green for positive/healthy, coral red for risk/drawdown, cyan accent for active selection).

### **3.1 Top Navigation Bar & 4-Tab Architecture**

Replaces endless vertical scrolling with four focused views:

> 1. **Overview:** Layer 1 Hero Banner, Layer 2 Sleeve Cards, and the primary Portfolio vs. SPY chart.  
> 2. **Positions:** Clean consolidated table of all open positions (capped at 5–6 columns: Ticker, Sleeve, Weight %, P\&L %, Stop Distance), including 50% SPY / 50% SGOV cash parking allocation.  
> 3. **Sleeves:** Deep comparative breakdown of Balanced, TrendRider, and Rocket V3, including REGIME\_GATED\_3TIER drawdown controls and relative risk/return contribution.  
> 4. **System & Health:** Isolated technical telemetry — GitHub Actions cron status (21:45 UTC), zero-override read-only lock verification, and genesis timestamp.

**Header Utility Cluster:** Quiet amber STAGING badge (or neutral PRODUCTION badge) \+ green dot sync indicator (21:45 UTC).

### **3.2 Layer 1 — Hero Banner (3-Second Glance)**

Anchored directly below the navigation bar, answering exactly three operator questions:

> * **Total Equity & Return:** Displays combined NAV (e.g., \$108,450) and cumulative return badge (+8.45%) computed accurately against genesis capital.  
> * **Market Regime Pill:** Displays BULL / NORMAL, CAUTION, or RISK-OFF with subtle subtitle REGIME\_GATED\_3TIER.  
> * **Max Drawdown:** Peak-to-trough percentage (e.g., \-2.1%) for immediate risk context.

### **3.3 Layer 2 — Sleeve Summary Cards (3-Column Grid)**

Three minimalist side-by-side cards representing the unified portfolio:

> * Each card displays: Sleeve name & weight (Balanced 30%, TrendRider 35%, Rocket V3 35%), current allocation USD, sleeve return % vs. its own initial\_equity\_usd, open positions count, volatility label, and a minimal trend sparkline.  
> * **Interaction:** Clicking any card highlights it with a cyan active border and opens the Layer 3 Slide-Over Detail Drawer for that sleeve.

### **3.4 Layer 3 — Slide-Over Detail Drawer (Progressive Disclosure)**

Secondary granular data stays hidden until requested. Clicking a sleeve card dims the background slightly and slides open an elevated right-side drawer (\<Sleeve Name\> — Deep Dive):

> * **Drawer Header:** Sleeve return %, current equity USD, open positions count, and close (X) button.  
> * **Allocation Bar:** Visual split of Active Equity vs. Parked Cash.  
> * **Compact Active Positions Table:** Strict 4-column layout (Ticker, Weight %, P\&L %, Stop Distance chip e.g. \+3.5% Stop). Secondary fields (entry price, ATR, shares) appear via row tooltip or click expansion.  
> * **Status Strip (Footer):** Displays volatility metric, Regime Gate state, and Cash Parking: 50% SPY / 50% SGOV active status.

### **3.5 Primary Comparison Chart (Portfolio vs. SPY)**

Positioned below the Layer 2 sleeve cards on the Overview tab:

> * Single high-clarity line chart plotting total **Portfolio** (bright cyan) against dividend-adjusted **SPY** (muted gray).  
> * Includes compact timeframe pills (1D, 1W, 1M, 3M, YTD, ALL) and optional toggles to overlay individual sleeves.

 

## **4\. Edge States & Graceful Degradation**

### **4.1 Legacy Single-Portfolio Fallback**

If virtual\_portfolio.json in GCS contains a legacy flat structure without tenant\_portfolios, the FastAPI backend hydrates balanced from the root object and marks remaining sleeves as AWAITING\_NEXT\_EOD in the UI without throwing HTTP 500 errors.

### **4.2 Zero Open Positions in Defensive Regime**

When a sleeve holds 0 active positions due to macro regime gates or strict entry filters, the Layer 3 Drawer and Positions tab render a clean diagnostic empty state showing the active regime gate reason and confirming capital is parked in 50% SPY / 50% SGOV.

### **4.3 Out-of-Sync Epoch Invalidation**

When comparing sleeves in the Overview chart or Sleeves tab, the client verifies each sleeve's as\_of\_utc. If drift exceeds 24 hours relative to the latest timestamp, the affected sleeve card displays a subtle amber badge (Stale Epoch (Resyncing)) and comparative curves clip to the latest common trading date.  
 

## **F04.X — Dual-Mode Rebalance Calculator (Read-Only)**

### **1\. Purpose & Scope**

Provide a read-only, advisory rebalancing calculator inside the SIRIX API and PWA GUI (accessible from the Sleeves / System views) to support periodic percentage-based rebalancing and tax-aware cash-flow (deposit-only) rebalancing. Zero automated trade execution; zero mutations to core strategy logic.

### **2\. Target Weights & Thresholds**

> * **Default Unified Target Allocation (configurable):** balanced \= 0.30 (30%), trend\_rider \= 0.35 (35%), rocket \= 0.35 (35%).  
> * **Drift Alert Threshold:** ±0.05 (±5% absolute percentage-point deviation from target weight).  
> * **Supported Currencies:** USD (\$) and ILS (₪) for display/input formatting only.

### **3\. Operating Modes**

> 1. **Periodic Rebalance (mode: "periodic"):** Computes target\_value \= total\_equity \* target\_weight, drift %, and suggested BUY / SELL / HOLD delta.  
> 2. **Deposit-Only Rebalance (mode: "deposit\_only"):** Allocates new incoming cash strictly toward underweight sleeves without generating taxable sell events.