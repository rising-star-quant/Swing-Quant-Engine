# SIRIX GUI v2 — Lens Selector Strip & Multi-Lens Interactive Chart

**Document ID:** `V2-02_MULTI_LENS_CHART`  
**Parent Hub:** [`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)  
**Target Components:**
- `frontend/src/components/desk/LensSelectorStrip.tsx`
- `frontend/src/components/desk/MultiLensChart.tsx`  
**Data Source:** `GET /api/v1/desk` & `GET /api/v1/parliament/comparison` — see [`07_API_CONTRACTS_AND_MAPPING.md`](./07_API_CONTRACTS_AND_MAPPING.md)

---

## 1. Architectural Role

Together, the **Lens Selector Strip** and **Multi-Lens Interactive Chart** form the visual centerpiece of the **Home** screen:
- All **three strategy lenses** (`Sniper`, `Balanced`, `Trend Rider`) are plotted **simultaneously** on the same percentage axis so the user can compare behavior, volatility, and outperformance across regimes.
- Selecting a lens emphasizes its curve, updates **Today's Orders** ([`01_DAILY_ORDERS_DESK.md`](./01_DAILY_ORDERS_DESK.md)), and switches the **Portfolio Structure** below ([`03_PORTFOLIO_AND_INSPECTOR.md`](./03_PORTFOLIO_AND_INSPECTOR.md)).

---

## 2. Lens Selector Strip (`LensSelectorStrip.tsx`)

Positioned at the very top of the `Home` workspace (3 equal-width interactive cards on both Desktop and Mobile):

| Card Element | Desktop (`>= 1024px`) | Mobile (`< 1024px`) |
| :--- | :--- | :--- |
| **Header Row** | Colored lens dot + Lens Name (`Sniper` / `Balanced` / `Trend Rider`) + Today's Order Indicator pill (only if orders > 0, e.g. `1↓ 2↑`) | Same (compact padding) |
| **Primary Metric** | **Re-based Return `%` for the active timeframe** (e.g., `+26.39%` with `1Y` tag) | Same (`text-base` bold tabular) |
| **Footer Telemetry** | `5/6 pos` · `Heat 2.5%/6%` | Compact `5/6 · 2.5%` |

### Interaction Rules
- Default active lens on initial load: `balanced` (or last selected lens persisted in `localStorage`).
- Clicking any lens card:
  1. Sets `activeLens` to that lens.
  2. Ensures that lens's line is visible on the Multi-Lens Chart and raises its stroke emphasis.
  3. Updates `TodayOrdersZone` and `LensPortfolioList` instantaneously (zero full-page reload; all 3 lenses hydrated from the single `/api/v1/desk` payload).

---

## 3. Multi-Lens Interactive Line Chart (`MultiLensChart.tsx`)

### 3.1 Chart Type Mandate
- **Strictly a Line Chart across ALL timeframes** — including `1D` (connecting previous trading day close = `0.00%` to latest EOD close = daily `%` change). **No Bar Chart** mode.
- **Strictly Percentage (`%`) Y-Axis** — no virtual `$` NAV toggle.

### 3.2 Simultaneous Curves & Visual Hierarchy
1. **Active Lens Curve:** Thick, crisp solid stroke (`stroke-width: 3px`, `opacity: 1.0`), rendered on top (highest z-order in SVG) with a highlighted terminal/crosshair dot.
2. **Comparison Lens Curves (the other 2 lenses):** Thinner solid strokes (`stroke-width: 1.8px`, `opacity: 0.65`), rendered underneath so differences remain continuously visible without visual clutter.
3. **Dashed Benchmark Reference Line:**
   - Rendered as a **dashed line** (`stroke-dasharray: 6 5`, `stroke-width: 1.8px`, muted slate).
   - Supports switching between available live benchmarks (`IWM` Russell 2000 default, `MDY` S&P MidCap 400, and `SPY` if present in `equity_history.json`).
   - Includes a 1-click toggle pill in the chart header (`-- IWM +4.61%`) to show/hide the benchmark line.
4. **0.00% Baseline:** Subtle horizontal reference line at `0.0%` whenever `0` lies within the visible Y range.

### 3.3 Legend Visibility Toggles
- Directly above the SVG canvas, 3 interactive legend pills display each lens's color dot, name, and live percentage at the hovered date (or latest EOD date when not hovering).
- Clicking a legend pill toggles that curve's visibility on/off (guardrail: at least 1 lens must remain visible at all times).

---

## 4. Timeframe Selector & Re-Based `0.00%` Math

### 4.1 Supported Timeframes
Displayed in a horizontal pill bar at the bottom of the chart card (`dir="ltr"`, horizontally scrollable on narrow phones):

| Button | Window Definition | Minimum Live History Required |
| :--- | :--- | :--- |
| **`1D`** | Last 2 EOD points (`T-1` → `T0`) | 2 trading days |
| **`1W`** | Last 7 calendar days (`~5` trading days) | 2 trading days |
| **`1M`** | Last 30 calendar days | 5 trading days |
| **`3M`** | Last 90 calendar days | 20 trading days |
| **`6M`** | Last 182 calendar days | 60 trading days |
| **`YTD`** | Last trading day of prior calendar year (or first point in current year) → `T0` | 2 trading days in current year |
| **`1Y`** | Last 365 calendar days (Default initial timeframe) | 120 trading days |
| **`5Y`** | Last 1,825 calendar days | 400 trading days (dimmed/disabled with tooltip until sufficient live history accumulates) |
| **`ALL`** | Full available live history (`points[0]` → `T0`) | 2 trading days |

### 4.2 Strict Re-Basing Formula (`0.00%` Origin)
For any selected timeframe slicing the aligned daily series to points $P_0, P_1, \dots, P_n$:
- Every lens $L \in \{\text{sniper}, \text{balanced}, \text{trend\_rider}\}$ and benchmark $B \in \{\text{IWM}, \text{MDY}\}$ is re-based to `0.00%` at $P_0$:

$$R_L(t) = \left(\frac{\text{NAV}_L(t)}{\text{NAV}_L(t_0)} - 1\right) \times 100$$

$$R_B(t) = \left(\frac{\text{Norm}_B(t)}{\text{Norm}_B(t_0)} - 1\right) \times 100$$

- **Synchronized Header Updates:** The Return `%` figures on the `LensSelectorStrip` cards and chart legend pills MUST reflect $R_L(t_n)$ for the currently selected timeframe (or $R_L(t_{\text{hover}})$ while scrubbing the crosshair).

---

## 5. Interactive Crosshair (Desktop & Mobile)

- **Desktop:** Moving the pointer across the plot area snaps a vertical dashed guide line to the nearest trading date index `i`, updating:
  - The date label in the chart header (`2026-08-25`)
  - The exact re-based `%` readout in each lens legend pill and the benchmark pill
  - Highlighted data dots on every visible curve at index `i`
- **Mobile (`touch-none` on SVG hit area):** Touch-and-drag scrubs smoothly across trading dates; releasing touch resets cleanly to the latest EOD point (`T0`).

---

## 6. Edge States

1. **Single Data Point (`points.length < 2`):** Render a clean flat `0.00%` baseline with a subtle message: `Awaiting second EOD session to plot comparative curves`.
2. **Stale Lens Drift (> 24h timestamp gap between lenses):** Automatically clip the aligned multi-lens series to the latest common trading date and show a subtle amber `Syncing` badge on the lagging lens pill.
3. **Epoch Reset Continuity:** Uses continuous Time-Weighted Return (TWR) index values across epoch resets when available so a `$100K` reset never creates a fake vertical cliff on the percentage chart.
