# SIRIX GUI v2 — Daily Orders Desk (Today's SELL & BUY Lists)

**Document ID:** `V2-01_DAILY_ORDERS_DESK`  
**Parent Hub:** [`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)  
**Target Component:** `frontend/src/components/desk/TodayOrdersZone.tsx`  
**Data Source:** `GET /api/v1/desk` (`today_actions[activeLens]`) — see [`07_API_CONTRACTS_AND_MAPPING.md`](./07_API_CONTRACTS_AND_MAPPING.md)

---

## 1. Purpose & Placement

The **Daily Orders Desk** answers the #1 daily user question immediately upon opening SIRIX after an EOD pipeline run:
> *"Which stocks do I need to SELL today, and which stocks do I need to BUY today?"*

- **Placement:** Positioned at the top of the **Home** screen, directly below the [`LensSelectorStrip`](./02_MULTI_LENS_CHART.md) and directly above the [`MultiLensChart`](./02_MULTI_LENS_CHART.md).
- **Scoping Rule:** Displays orders strictly for the **currently selected Active Lens** (`sniper`, `balanced`, or `trend_rider`).
  - Cross-lens awareness is preserved via subtle numeric indicator pills on the [`LensSelectorStrip`](./02_MULTI_LENS_CHART.md) (e.g., `1↓ 2↑`) so the user notices immediately if another lens also has orders today.

---

## 2. Adaptive States (Active Day vs. Quiet Day)

### 2.1 Quiet Day (`sell.length === 0 && buy.length === 0`) — Auto-Collapse
When the active lens has zero exits and zero new entries on the latest EOD date (`as_of_date`), the entire zone collapses into a **single compact status strip** (`height ~42px`):

- **Visual content:** Green status dot + `Today's Orders (<Lens Name>): 0 Today · 0 Sell · 0 Buy` + right-aligned `EOD <YYYY-MM-DD>`.
- **Behavior:** No empty-state boxes, no auto-expanded 5-day history clutter. The Multi-Lens Chart immediately rises to the top of the viewport.

### 2.2 Active Day (`sell.length > 0 || buy.length > 0`) — Expanded Two-Column Action Panel
Expands cleanly above the chart:
- **Desktop (`>= 1024px`):** Side-by-side 2-column grid (`SELL TODAY` on Start | `BUY TODAY` on End).
- **Mobile (`< 1024px`):** Stacked vertically (`SELL TODAY` first so the user frees capital before entering `BUY TODAY`).
- **Panel Header:** Active lens color dot + `Today's Orders — <Lens Name>` + summary pill (`N Sell · M Buy`) + EOD date.

---

## 3. Order Card Specifications

### 3.1 `SELL TODAY (Full Exit)` List
Because SIRIX always exits **100% of a closed position** (no partial trims), the SELL list is intentionally minimal and uncluttered:

| Field | Display Format | Rationale |
| :--- | :--- | :--- |
| **Execution Checkbox** | Local-only checkbox (`✓`) | Lets user mark off orders already placed in their external broker (persisted in `localStorage` per `eod_date + lens_id + ticker`; zero backend mutation). |
| **Ticker** | Bold monospace (`PGNY`) | Primary action identifier. |
| **Universe Tag** | Subtle pill (`MID` / `RUT`) | Universe context. |
| **Exit Reason** | Semantic label (`Take Profit`, `Chandelier Stop`, `Stop Loss`, `Time Barrier`) | Explains why the exit triggered. |

- **Explicitly Omitted:** Dollar amounts, share counts, and `R-Multiple` values next to the stock (kept out to prevent visual clutter on full-position exits).
- **If `sell.length === 0` (when `buy.length > 0`):** Displays a compact 1-line note: `0 stocks to sell today`.

### 3.2 `BUY TODAY (New Entry)` List
Provides every quantitative parameter needed for position sizing and risk awareness in the user's broker:

| Field | Display Format | Rationale |
| :--- | :--- | :--- |
| **Execution Checkbox** | Local-only checkbox (`✓`) | Tracks external broker execution locally for today's EOD session. |
| **Ticker & Universe** | Bold monospace (`DUOL`) + `MID`/`RUT` pill | Primary identifier. |
| **Consensus Icon (`✦`)** | Shown only if ≥1 other lens also holds or bought this ticker today (e.g., `✦ 3/3` with tooltip listing the other lenses) | Highlights multi-lens conviction. |
| **Target Allocation (`Weight %`)** | Highlighted badge (`Alloc 12.8%`) | Exact percentage of portfolio equity allocated by the active lens. |
| **Barrier Distances (`%`)** | Compact sub-row: `SL -6.1% · TP +14.5%` (or `TP ∞` for `Trend Rider`) + `Horizon 14d` | Risk/reward geometry at entry without dollar clutter. |

- **Click Interaction:** Clicking a `BUY TODAY` row selects that ticker in the [`PositionInspector`](./03_PORTFOLIO_AND_INSPECTOR.md) so the user can inspect its candlestick chart and exact entry/stop/TP price levels before placing the trade.
- **If `buy.length === 0` (when `sell.length > 0`):** Displays a compact 1-line note: `0 stocks to buy today`.

---

## 4. Local Execution Checklist Storage Rules

- Stored strictly client-side in `localStorage` under key `sirix_v2_checked_orders_<YYYY-MM-DD>`.
- Previous dates' keys are automatically pruned when a newer `as_of_date` arrives.
- Ticking a checkbox strikes through / dims the card (`opacity-55`) visually and NEVER calls any backend API (preserving **Zero-Override**).

---

## 5. Edge States

1. **Kill-Switch Active (`HALTED_KILL_SWITCH`):** If `buy.length === 0` and Kill-Switch is active, display a subtle muted note inside the BUY column or quiet bar: `Engine buys paused (Kill-Switch active in Settings)`. SELL orders still render normally because stops and exits remain active.
2. **Awaiting Next EOD (`lens_status === "AWAITING_NEXT_EOD"`):** Quiet bar displays `Awaiting next EOD cycle for <Lens Name>`.
3. **Epoch Reset Day:** Liquidations with `exit_reason === "EPOCH_RESET_LIQUIDATION"` are excluded from `SELL TODAY` so an administrative epoch reset is never mistaken for a live market sell order.
