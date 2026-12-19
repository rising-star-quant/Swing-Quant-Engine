# SIRIX GUI v2 — Stats & Closed Trades Audit Screen

**Document ID:** `V2-04_STATS_AND_AUDIT`  
**Parent Hub:** [`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)  
**Target Component:** `frontend/src/components/stats/StatsAuditView.tsx`  
**Data Sources:** `GET /api/v1/parliament/comparison` + `GET /api/v1/audit-log?lens=all` — see [`07_API_CONTRACTS_AND_MAPPING.md`](./07_API_CONTRACTS_AND_MAPPING.md)

---

## 1. Purpose

The **Stats & Audit** tab replaces the two legacy slide-over drawers (`ParliamentArenaDrawer` and `AuditLogDrawer`) with a dedicated, first-class analytical screen. It separates deeper statistical evaluation and trade history from the fast daily workflow on `Home`.

---

## 2. Section 1 — Comparative 3-Lens KPI Matrix (Percentages Only)

A clean side-by-side comparison table across `Sniper`, `Balanced`, and `Trend Rider` (horizontally scrollable on narrow mobile screens with sticky metric-name column):

| Metric Row | Unit / Format | Definition |
| :--- | :--- | :--- |
| **Cumulative Return** | Signed `%` (`+26.39%`) | Live epoch / trailing cumulative return of each lens. |
| **Daily Change (EOD)** | Signed `%` (`+0.31%`) | Last EOD session daily return. |
| **Max Drawdown** | Negative `%` (`-11.33%`) | Peak-to-trough percentage drawdown across the live equity curve. |
| **Win Rate** | `%` (`44.4%`) | Percentage of closed trades with `realized_pnl_pct > 0`. |
| **Avg Winner** | Positive `%` (`+15.97%`) | Arithmetic mean percentage return of winning closed trades. |
| **Avg Loser** | Negative `%` (`-7.34%`) | Arithmetic mean percentage return of losing closed trades. |
| **Avg Hold Duration** | Days (`8.2d`) | Mean `bars_held` across closed trades. |
| **Portfolio Heat** | `% / Max %` (`2.5% / 6.0%`) | Current active open risk vs. policy cap. |
| **Closed Trades** | Integer (`126`) | Total completed round-trip trades (excluding administrative `EPOCH_RESET_LIQUIDATION`). |
| **Policy Summary** | Compact string | Entry gate + `SL / TP / Horizon` (e.g., `2.0x SL · 4.5x TP · 14d` or `∞ TP · 60d`). |

- **Explicitly Omitted:** Virtual dollar equity (`$126,390.85`), virtual dollar P&L, and `Avg Winner (R)` (standardized to pure `%`).

---

## 3. Section 2 — Unified Closed Trades Audit Log

Displays completed full-position exits across all three lenses in a single filterable ledger:

### 3.1 Filter Bar
1. **Lens Filter Pills:** `All` | `Sniper` | `Balanced` | `Trend Rider`
2. **Exit Reason Filter Pills:** `All` | `Take Profit` | `Chandelier Stop` | `Stop Loss` | `Time Barrier`

### 3.2 Clean Table Columns (Full-Exit Mandate)
Because all closed trades represent full-position exits, columns stay crisp and strictly percentage-based (zero dollar amounts, zero share counts, zero redundant `R-Multiple` column):

| Column | Format | Notes |
| :--- | :--- | :--- |
| **Ticker** | Bold monospace (`PGNY`) + `MID`/`RUT` tag | Left/start aligned. |
| **Lens** | Colored dot + Lens Name (`Sniper`) | Identifies which lens executed the trade. |
| **Exit Date** | `YYYY-MM-DD` (`2026-12-14`) | Default sort: newest `exit_date` descending. |
| **Days Held** | `9d` | Tabular integer. |
| **Exit Reason** | Human-readable semantic label | `Take Profit`, `Chandelier Stop`, `Stop Loss`, `Time Barrier`. |
| **Return (%)** | Signed bold `%` (`+1.44%` / `-1.23%`) | Emerald when `>= 0%`, Crimson when `< 0%`. |

### 3.3 Mobile Adaptation (`< 640px`)
- Either horizontally scrollable compact table (`min-w-[500px]`) OR stacked mobile trade rows showing:
  - Line 1: Ticker + Lens dot/name (Start) | Signed Return `%` (End)
  - Line 2: Exit Date · Days Held · Exit Reason

### 3.4 Administrative Records Hygiene
- Trades with `exit_reason === "EPOCH_RESET_LIQUIDATION"` are hidden by default from performance stats and the audit log (optional subtle toggle if ever needed for admin debugging, off by default).
