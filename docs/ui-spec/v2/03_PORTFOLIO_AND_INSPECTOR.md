# SIRIX GUI v2 — Selected Lens Portfolio Structure, Consensus & Position Inspector

**Document ID:** `V2-03_PORTFOLIO_AND_INSPECTOR`  
**Parent Hub:** [`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)  
**Target Components:**
- `frontend/src/components/desk/LensPortfolioList.tsx`
- `frontend/src/components/inspector/PositionInspector.tsx`  
**Data Source:** `GET /api/v1/desk` + `GET /api/v1/positions/{ticker}?lens=<activeLens>` — see [`07_API_CONTRACTS_AND_MAPPING.md`](./07_API_CONTRACTS_AND_MAPPING.md)

---

## 1. Layout Architecture

Positioned directly below the [`MultiLensChart`](./02_MULTI_LENS_CHART.md) on the **Home** screen:
- **Desktop (`>= 1024px`):** 12-column Master-Detail split (`5 cols` for Selected Lens Portfolio Structure | `7 cols` sticky right pane for `PositionInspector`).
- **Mobile (`< 1024px`):** Full-width vertical list of holdings; tapping any position opens `PositionInspector` as a slide-up **Bottom Sheet** (`max-h-[86dvh]`, swipe/backdrop/close button dismissible).

---

## 2. Selected Lens Portfolio Header Card

Displays the allocation and risk posture of the **currently selected Active Lens** strictly in percentages (zero virtual dollars):

1. **Title Row:** Active lens color dot + `<Lens Name> Portfolio Structure` + slot capacity pill (`5 / 6`) + right-aligned `Heat 2.51% / 6.0%`.
2. **Invested vs. Cash Allocation Bar:**
   - Labels: `Invested: 35.4%` (start) | `Cash: 64.6%` (end).
   - Full-width visual progress bar filled in the active lens's accent color (`width = invested_pct%`).
   - Guarantee: `invested_pct + cash_pct = 100.0%` (sum of open positions' `weight_pct` equals `invested_pct`).
3. **Deterministic Policy Readout (1 compact line):** e.g., `Score ≥ 82 · EV ≥ 0.20R · 2.0x SL · 4.5x TP · 14d` (strictly read-only).

---

## 3. Open Position Row / Card Specification

Each open position held by the active lens renders as a scannable card (sorted by Unrealized P&L `%` descending, or selectable sort):

| Zone | Fields Displayed | Rules & Visual Cues |
| :--- | :--- | :--- |
| **Top Start** | **Ticker** (`CSCO`), **Universe** (`MID`/`RUT`), **Company Name**, and optional **Consensus Badge (`✦`)** | See Section 4 for Consensus Icon rules. |
| **Top End** | **Unrealized P&L `%`** (`+6.05%` emerald / `-2.00%` crimson) + **Allocation Weight `%`** (`Weight: 7.6%`) | Bold tabular numerals; allocation weight is always visible without expanding. |
| **Bottom Telemetry Row** | **Distance to Chandelier Stop `%`** (`To Stop: -1.9%`), **Distance to TP `%`** (`TP: +15.7%` or `TP: ∞`), **Time Barrier Counter** (`10/14d`) | `To Stop` highlights in amber/warning when `abs(stop_distance_pct) <= 2.5%` (imminent stop proximity). |
| **Flush Bottom Bar (`3px–6px`)** | Dynamic **Time Barrier Progress Bar** (`days_held / max_holding_days`) | Scales to `10d` (Sniper), `14d` (Balanced), or `60d` (Trend Rider). Color thresholds: `0–54%` Cyan/Fresh, `55–79%` Amber/Maturing, `80–100%` Crimson/Critical. |

### Empty Portfolio State (`holdings.length === 0`)
When a strict lens (e.g., `Sniper`) legitimately holds `0` open positions:
- Displays a clean diagnostic card: `0 / 4 Active Positions — 100.0% Cash` + the lens's entry gate policy (`Awaiting signals meeting Score ≥ 88 & EV ≥ 0.35R`). Never renders as an error state.

---

## 4. Consensus Stock Detection & Unique Icon (`✦`)

A stock is a **Consensus Stock** if it is actively held in **at least 2 of the 3 lenses** on the current EOD date (e.g., `CSCO` and `XERS` held by both `Sniper` and `Balanced`):

- **Unique Visual Indicator:** A distinct **`✦`** badge (`✦ Consensus (2/3)` or `✦ Consensus (3/3)`) tinted with the primary brand accent.
- **Hover / Tap Tooltip:** Explicitly names the other lens(es) holding the stock (e.g., `Also held in Sniper`).
- **Behavior Inside Position Inspector:** Renders a dedicated **Cross-Lens Consensus Strip** (Section 5.2).

---

## 5. Cross-Lens Position Inspector (`PositionInspector.tsx`)

Clicking any open position (or any `BUY TODAY` card) loads its deep-dive telemetry for the active lens:

### 5.1 Header
- Ticker + Universe badge + Active Lens badge + Company Name + Entry Date (`Entry 2026-12-09`).
- Right side: Unrealized P&L `%` + Portfolio Allocation `Weight %`.

### 5.2 Cross-Lens Consensus Strip (Conditional — Consensus Stocks Only)
When `consensus_lenses.length > 0`, displays a compact highlighted strip directly beneath the header:
- Lists each other lens holding the same ticker as a clickable chip showing:
  - Lens color dot + Lens Name
  - Its **Allocation `Weight %`**, **Time Barrier (`days/maxDays`)**, and **Stop Distance `%`** (e.g., `Sniper · Alloc 9.2% · 4/10d · SL -4.1%`).
- **1-Click Jump:** Clicking a peer lens chip switches `activeLens` to that lens while keeping `selectedTicker` locked on the same stock, allowing instant side-by-side comparison of each lens's Triple-Barrier cage.

### 5.3 7-Day OHLC Candlestick Chart with Triple-Barrier Overlays
- Retains the responsive SVG candlestick chart (`dir="ltr"`), plotting:
  - Daily OHLC candlesticks (emerald bull / crimson bear)
  - **Entry Price** dashed neutral anchor line
  - **Chandelier Stop** dashed amber line labeled with `%` distance (`Stop -4.1%`)
  - **Take-Profit Ceiling** dashed emerald line labeled with `%` distance (`TP +14.2%`) — omitted when `take_profit_price === null` (`Trend Rider`)

### 5.4 Percentage-First Triple-Barrier Telemetry Grid (4 Compact Tiles)
1. **Allocation:** `Weight %` of active lens portfolio (e.g., `9.2%`).
2. **Chandelier Stop:** Signed `%` distance from current price (`-4.1%`) + exact reference stop price (`$114.14`) for broker entry.
3. **Take Profit:** Signed `%` distance (`+14.2%`) + reference price (`$135.97`), OR **`∞ Uncapped`** (`Chandelier Only`) for `Trend Rider`.
4. **Time Barrier:** `4 / 10d` + percentage of horizon elapsed (`40%`), plus `Next Earnings` blackout status if approaching.
