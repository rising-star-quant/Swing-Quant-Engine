# SIRIX GUI v2 — Master Index, Architecture & Design Foundation

**Document ID:** `V2-00_INDEX_AND_FOUNDATION`  
**Status:** Approved for Implementation (Supersedes single-portfolio layout in `F03`/`F04`)  
**Scope:** Live End-of-Day (EOD) Multi-Lens Decision Desk (Desktop Web + Mobile PWA)  
**Default Language:** English (`en`, `LTR`)  
**Governance:** Strict Zero-Override (Read-only engine telemetry; user executes trades externally in their own broker)

---

## 1. Product Mission & Paradigm Shift

SIRIX GUI v2 transitions the application from a **single virtual `$100K` brokerage portfolio viewer** to a **Multi-Lens Daily Decision Assistant**:

1. **Primary Daily Job-to-Be-Done:** Immediately surface the stocks to **SELL** (full-position exits) and **BUY** (new entries with exact portfolio allocation `%`) for the user's selected strategy lens (`Sniper`, `Balanced`, or `Trend Rider`).
2. **Simultaneous Visual Strategy Comparison:** Make the **Multi-Lens Interactive Line Chart** (`1D` through `ALL`, re-based to `0.00%` + dashed Benchmark) the centerpiece of the Home screen so differences between lenses are visible at a glance.
3. **Percentage-First Language:** All performance, sizing, risk, and drawdown metrics are expressed in **percentages (`%`)** rather than arbitrary virtual dollar balances (`$100,000` NAV is never displayed as a hero figure).
4. **Live EOD Only:** The GUI is strictly dedicated to live EOD state and live multi-lens telemetry. Historical multi-year replay outputs remain outside the GUI scope.
5. **Equal First-Class Desktop & Mobile PWA Experience:** Designed from the ground up for both wide desktop monitors (`>= 1024px`) and mobile PWA viewports (`< 1024px`, iOS/Android standalone mode).

---

## 2. Modular PRD Map ("Where to Edit What")

Every UI domain is isolated into a single-responsibility specification file so future changes can be located and updated in seconds without scanning a monolith:

| PRD Module | Responsibility | Primary Code Touchpoints |
| :--- | :--- | :--- |
| **[`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)** *(This File)* | Global principles, design tokens, typography, navigation shell, responsive breakpoints, quick lookup map. | `frontend/src/App.tsx`, `frontend/src/styles/themes.css`, `frontend/src/index.css` |
| **[`01_DAILY_ORDERS_DESK.md`](./01_DAILY_ORDERS_DESK.md)** | Top-of-Home **Today's Orders** (`SELL` & `BUY`), active-lens scoping, `"0 Today"` auto-collapse, local check-off state. | `frontend/src/components/desk/TodayOrdersZone.tsx` |
| **[`02_MULTI_LENS_CHART.md`](./02_MULTI_LENS_CHART.md)** | **Lens Selector Strip** + **Multi-Lens Interactive Line Chart**, `1D..ALL` re-based `0.0%` math, dashed Benchmark (`IWM`/`MDY`), crosshair. | `frontend/src/components/desk/LensSelectorStrip.tsx`, `frontend/src/components/desk/MultiLensChart.tsx` |
| **[`03_PORTFOLIO_AND_INSPECTOR.md`](./03_PORTFOLIO_AND_INSPECTOR.md)** | **Selected Lens Portfolio Structure** (`Invested % / Cash %`, `Heat %`, `Weight %`), **Consensus Icon (`✦`)**, **Cross-Lens Position Inspector**. | `frontend/src/components/desk/LensPortfolioList.tsx`, `frontend/src/components/inspector/PositionInspector.tsx` |
| **[`04_STATS_AND_AUDIT.md`](./04_STATS_AND_AUDIT.md)** | **Stats & Audit** screen: 3-lens comparative KPI matrix (`%`) + unified **Closed Trades Audit Log** with filters. | `frontend/src/components/stats/StatsAuditView.tsx` |
| **[`05_UNIVERSE_SCAN.md`](./05_UNIVERSE_SCAN.md)** | **Scan** screen: Ticker lookup across 4-Stage Screening Funnel + simultaneous **3-Lens Decision Matrix**. | `frontend/src/components/search/UniverseSearchView.tsx` |
| **[`06_SETTINGS_AND_GOVERNANCE.md`](./06_SETTINGS_AND_GOVERNANCE.md)** | Header **`⚙️ Settings`** drawer/modal: Theme, Language, Default Benchmark, Force Sync, Sign Out, and discreetly tucked **Kill-Switch**. | `frontend/src/components/preferences/SettingsDrawer.tsx` |
| **[`07_API_CONTRACTS_AND_MAPPING.md`](./07_API_CONTRACTS_AND_MAPPING.md)** | FastAPI endpoints, Pydantic v2 contracts, exact backend formulas, backward compatibility, frontend data flow & test gates. | `api/main.py`, `frontend/src/api/client.ts`, `frontend/src/types/sirix.ts` |

### Quick Change Lookup Guide
- *Want to change what appears on a BUY or SELL card?* → [`01_DAILY_ORDERS_DESK.md`](./01_DAILY_ORDERS_DESK.md)
- *Want to add/remove a chart timeframe or change benchmark behavior?* → [`02_MULTI_LENS_CHART.md`](./02_MULTI_LENS_CHART.md)
- *Want to adjust Allocation `%`, Consensus icon, or Candlestick Inspector?* → [`03_PORTFOLIO_AND_INSPECTOR.md`](./03_PORTFOLIO_AND_INSPECTOR.md)
- *Want to add a metric to the lens comparison table or closed-trade log?* → [`04_STATS_AND_AUDIT.md`](./04_STATS_AND_AUDIT.md)
- *Want to change ticker search or rejection explanations?* → [`05_UNIVERSE_SCAN.md`](./05_UNIVERSE_SCAN.md)
- *Want to modify Settings or Kill-Switch behavior?* → [`06_SETTINGS_AND_GOVERNANCE.md`](./06_SETTINGS_AND_GOVERNANCE.md)
- *Want to modify JSON payloads or calculations?* → [`07_API_CONTRACTS_AND_MAPPING.md`](./07_API_CONTRACTS_AND_MAPPING.md)

---

## 3. Global Navigation Shell (Separated 3-Tab Structure)

Settings is moved out of primary navigation into a Header trigger (`⚙️`), keeping the 3 main screens 100% focused on daily decisions and telemetry:

| Tab ID | Label (EN) | Icon | Purpose |
| :--- | :--- | :--- | :--- |
| `home` | **Home** | `TrendingUp` / `LayoutDashboard` | Lens Selector ➔ Today's Orders (`SELL`/`BUY` or `0 Today`) ➔ Multi-Lens Chart ➔ Selected Lens Portfolio & Inspector |
| `stats` | **Stats & Audit** | `BarChart3` | 3-Lens Comparative KPI Table (`%`) + Unified Closed Trades Audit Log |
| `scan` | **Scan** | `Search` | Single-ticker 4-Stage Screening Funnel + 3-Lens Decision Matrix |

### 3.1 Top Header Bar (`height: 56px`, sticky)
- **Start:** `SIRIX` brand mark + EOD date pill (e.g., `EOD 2026-12-14`) + live sync indicator (`HEALTHY` / `OFFLINE` / `HALTED` if Kill-Switch is active).
- **Center (Desktop `>= 1024px` only):** Segmented 3-tab primary navigation pill (`Home` | `Stats & Audit` | `Scan`).
- **End:** `Force Sync` button (cache bust + GCS refresh) + **`⚙️ Settings`** button (opens [`SettingsDrawer`](./06_SETTINGS_AND_GOVERNANCE.md)).

### 3.2 Mobile Bottom Navigation (`< 1024px`)
- Sticky bottom bar (`height: 60px` + `env(safe-area-inset-bottom)`), 3 equal columns: `Home`, `Stats & Audit`, `Scan`.

---

## 4. Design System, Tokens & Typography

### 4.1 Percentage-Only Display Mandate
- **Prohibited as primary UI figures:** Virtual dollar NAV (`$100,000`, `$126,390.85`), virtual dollar P&L (`+$412.50`), virtual share counts (`82 shares`).
- **Required units:**
  - Portfolio & Lens Returns: Signed `%` with 2 decimals (`+26.39%`, `-1.23%`).
  - Portfolio Allocation & Cash Split: Unsigned `%` with 1 decimal (`Weight 9.2%`, `Invested 35.4%`, `Cash 64.6%`).
  - Risk & Barrier Distances: Signed `%` with 1 decimal (`Stop -4.1%`, `TP +14.2%`, `Heat 2.51% / 6.0%`).
  - Market Prices (reference only inside Position Inspector & candlestick axis): USD (`$119.01`, `SL $114.14`, `TP $135.97`) so the user can verify exact price levels in their broker.

### 4.2 Semantic Theme Palettes
Preserves the three existing `data-theme` palettes in `frontend/src/styles/themes.css`:
- `obsidian-dark` (Default)
- `sirius-ice-light`
- `midnight-sapphire`

### 4.3 Canonical Lens Color Coding
Consistent across all charts, dots, selector cards, portfolio bars, and audit tables:

| Lens ID | Display Name | Accent Color (Dark / Sapphire) | Accent Color (Light) |
| :--- | :--- | :--- | :--- |
| `sniper` | **Sniper** | `#38BDF8` (Sky Cyan) | `#0284C7` (Cerulean) |
| `balanced` | **Balanced** | `#10B981` (Emerald) | `#059669` (Deep Emerald) |
| `trend_rider` | **Trend Rider** | `#A78BFA` (Violet) | `#7C3AED` (Deep Violet) |
| *Benchmark* | **IWM / MDY** | `#94A3B8` (Muted Slate, **dashed line**) | `#64748B` (Slate, **dashed line**) |

### 4.4 Typography & Numerical Alignment
- **UI Font:** `Inter`, system sans-serif.
- **Numeric / Ticker Font:** `JetBrains Mono` / monospace with `font-variant-numeric: tabular-nums` on every percentage, date, price, and countdown.
- **Minimum font size:** `12px` (`text-xs`) across all cards, tables, and SVG axis labels.
- **Default Locale:** English (`en`, `dir="ltr"`). Optional Hebrew (`he`, `dir="rtl"`) remains supported via CSS Logical Properties (`ms-*`, `me-*`, `text-start`, `text-end`) and `<span dir="ltr">` isolation on numbers/tickers.
