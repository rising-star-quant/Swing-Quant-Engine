# SIRIX GUI v2 — 3-Lens Universe Screening Lookup (`Scan`)

**Document ID:** `V2-05_UNIVERSE_SCAN`  
**Parent Hub:** [`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)  
**Target Component:** `frontend/src/components/search/UniverseSearchView.tsx`  
**Data Source:** `GET /api/v1/search/{ticker}` (upgraded to return simultaneous 3-lens evaluations) — see [`07_API_CONTRACTS_AND_MAPPING.md`](./07_API_CONTRACTS_AND_MAPPING.md)

---

## 1. Purpose

The **Scan** screen preserves SIRIX's algorithmic transparency mission ("Why did or didn't the engine pick stock `X`?") and upgrades it from a single-lens check to a **simultaneous 3-Lens Decision Matrix**.

Instead of switching lenses and searching the same ticker 3 times, a single lookup shows:
1. How the stock fared in the shared **4-Stage Screening Funnel** (`RUT` + `MID`).
2. The exact decision (`HELD`, `PASS`, `QUEUE`, or `REJECT`) for **`Sniper`**, **`Balanced`**, and **`Trend Rider`** side-by-side.

---

## 2. Search Input & Quick-Pick Chips

- **Search Bar:** Uppercase monospace input (`dir="ltr"`, e.g., `CSCO, DUOL, CAVA...`) + `Scan` submit button.
- **Dynamic Quick-Pick Chips:** Pre-populated with currently active holdings (prioritizing Consensus stocks first) plus sample universe tickers, allowing 1-tap inspection on mobile.

---

## 3. Screening Result Card Structure

### 3.1 Ticker Header
- Ticker (`CSCO`), Universe tag (`MID` / `RUT` / `OUTSIDE`), Company Name.
- Quantitative summary pills (when inside universe): `Primary Score` (e.g., `91.4`), `500D Win Rate %` (`58.2%`), `ATR %` (`2.7%`).

### 3.2 Shared 4-Stage Screening Funnel (4-Column Grid on Desktop / 2x2 Grid on Mobile)
Reflects the single-ingestion pipeline run once per EOD before lens allocation:
1. **Stage 1 — Universe Hygiene (`RUT` / `MID`):** Pass (`✓`) or Fail (`✕`, e.g., ETF / OTC / S&P 500 outside universe).
2. **Stage 2 — Trend & Momentum:** Pass/Fail against primary trend/liquidity criteria.
3. **Stage 3 — 500D Meta-Labeling EV:** Pass/Fail against historical positive expected value gate.
4. **Stage 4 — Earnings & Risk Gate:** Earnings blackout status (`Clear` vs. `Blackout Active within 5d`).

### 3.3 Simultaneous 3-Lens Decision Matrix (3 Cards Side-by-Side on Desktop / Stacked on Mobile)
Each lens (`Sniper`, `Balanced`, `Trend Rider`) renders a dedicated card showing:
- Colored lens dot + Lens Name
- **Status Badge:**
  - `HELD` (Brand accent) — Currently held in that lens. Clicking a **`View in Home →`** link switches `activeLens`, selects that ticker in `PositionInspector`, and navigates to `Home`.
  - `PASS ✓` (Emerald) — Meets that lens's `min_primary_score`, `min_ev_r_multiple`, and blackout rules.
  - `QUEUE` (Amber) — Passed lens gates, but not opened due to `max_open_positions` or `max_portfolio_heat_pct` capacity cap.
  - `REJECT ✕` (Crimson) — Did not meet that lens's deterministic threshold.
- **Deterministic Explanation:** Exact human-readable reason (e.g., `Rejected — Score 84.5 < 88 & EV 0.27R < 0.35R`, or `Active position (9.2% weight · Day 4/10)`).

---

## 4. Edge States

1. **Ticker Outside Universe (`TSLA`, `AAPL`, ETFs):** Stage 1 marks `✕ Fail` (`Outside RUT/MID scan universe`) and all 3 lens cards clearly state `Outside scan universe` without throwing HTTP 404 errors.
2. **Awaiting Screening Ledger:** If no EOD screening audit record exists yet for an active ticker, fall back gracefully to live position state (if held in any lens) or display a clean diagnostic message.
