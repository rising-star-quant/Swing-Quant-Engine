# SIRIX GUI v2 — Settings Drawer & Discreet Engine Governance

**Document ID:** `V2-06_SETTINGS_AND_GOVERNANCE`  
**Parent Hub:** [`00_INDEX_AND_FOUNDATION.md`](./00_INDEX_AND_FOUNDATION.md)  
**Target Component:** `frontend/src/components/preferences/SettingsDrawer.tsx` (replaces standalone `Preferences` bottom nav tab)  
**Data Sources:** `GET /api/v1/preferences`, `PATCH /api/v1/preferences`

---

## 1. Architectural Placement

- **Removed from Primary Navigation:** Settings no longer occupies a primary tab slot on the desktop nav bar or mobile bottom navigation bar.
- **Header Trigger:** Accessible from anywhere in the app via the compact **`⚙️ Settings`** button in the top-end corner of the global header.
- **Presentation:** Renders as a clean modal dialog on Desktop (`max-w-md`) or full-width slide-over sheet on Mobile, dismissible via backdrop click, `Esc`, or `✕`.

---

## 2. Visible Standard Settings Controls

| Control | Options | Default | Persistence |
| :--- | :--- | :--- | :--- |
| **Theme Palette** | `Obsidian Dark` · `Sirius Ice Light` · `Midnight Sapphire` | `obsidian-dark` | `PATCH /api/v1/preferences` + `localStorage` |
| **Interface Language** | `English (EN)` · `עברית (HE)` | **`English (EN)`** (`dir="ltr"`) | `PATCH /api/v1/preferences` + `localStorage` |
| **Default Benchmark** | `IWM` (Russell 2000) · `MDY` (S&P MidCap 400) · `SPY` *(when available)* | `IWM` | `localStorage` |
| **Session & Sync** | `Force Sync` (clear local cache & refetch live GCS state) · `Sign Out` | — | Client action |

---

## 3. Discreet Advanced Controls — Engine Kill-Switch

Because SIRIX v2 is a daily decision assistant where the user chooses independently whether to place orders in their broker, the **Engine Kill-Switch** must **NOT** clutter the main workspace or settings top level (activating it pauses all 3 lenses in the backend EOD pipeline and interrupts continuous curve comparison).

### 3.1 Tucked Accordion Pattern (`<details>`)
Placed at the bottom of the Settings modal inside a **collapsed-by-default disclosure accordion**:
- **Summary Header (muted text):** `Advanced Controls (Engine Kill-Switch)`
- **Expanded Content (only visible when explicitly opened by user):**
  1. Clear plain-English explanation: *"Activating the Kill-Switch pauses new buy allocations across all 3 lenses during the daily EOD engine run in GitHub Actions. Existing open positions continue to be managed by Chandelier Stop, Take-Profit, and Time Barrier exits."*
  2. Live status indicator: `STATUS: ARMED_READY` (emerald) or `STATUS: HALTED_KILL_SWITCH` (crimson).
  3. **Two-Step Confirmation Toggle** (`EXPERT` tier gated, matching existing `PATCH /api/v1/preferences` contract):
     - Step 1: Click `Pause Engine Buys`
     - Step 2: Confirm `Confirm Pause` / `Cancel`
     - When halted: Single `Resume Engine` button.

### 3.2 Subtle Active Indicator When Halted
- When `kill_switch_active === false` (99.9% of the time): **zero visual footprint** outside the collapsed accordion in Settings.
- When `kill_switch_active === true`: a compact `HALTED` crimson badge appears in the global header bar (clicking it opens Settings directly) so the operator never forgets that engine buys are paused.
