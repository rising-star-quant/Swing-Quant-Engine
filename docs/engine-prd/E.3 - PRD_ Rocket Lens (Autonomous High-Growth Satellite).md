# E.3 — PRD: Rocket Lens (`lens_id: "rocket"`) — Autonomous High-Growth Satellite

- **Document ID:** `SIRIX-PRD-E03`
- **Status:** `DRAFT (Pending STAGING Validation)`
- **Target Architecture:** `Swing-Quant-Engine` / Multi-Lens Style Parliament (`E.2` Extension)
- **Active Production Baseline:** `EPOCH_PROD_V3_C2_YIELD_2026`

---

## 1. Executive Summary & Strategic Role

The **Rocket Lens (`lens_id: "rocket"`)** is the fourth autonomous lens in the SIRIX Multi-Lens Style Parliament, engineered to act as the **High-Growth Satellite (`10%–15%`)** in a `Core-Satellite` portfolio alongside the SIRIX Core (`Balanced` at `45%–50%` and `TrendRider` at `35%–40%`).

- **Objective:** Capture high-velocity Nasdaq growth leaders during confirmed bull regimes using a deterministic hybrid of **Minervini (SEPA Trend Template)** and **Qullamaggie (High-ADR Flag / Stair-step momentum)** rules.
- **Bear-Market Behavior:** Unlike Core lenses (`Balanced` / `TrendRider`), Rocket holds **no `C2` commodity/defensive ETF sleeve**. During broad bear regimes, it exits to **100% cash earning PIT `^IRX` T-Bill yield** (net of 9 bps `SGOV` expense ratio).
- **Target Profile (Research Goal):** `25%+` standalone CAGR potential during favorable growth cycles, with portfolio-level drawdown bounded by the strict `10%–15%` allocation cap and the macro regime gate.

---

## 2. Core Architectural Principles (Aligned with `E.2`)

1. **Zero-Override & Single-Ingestion:** Consumes the exact same daily OHLCV, indicator, and PIT `^IRX` yield pipelines as existing lenses without mutating global `SystemSettings` defaults for `sniper`, `balanced`, or `trend_rider`.
2. **Per-Lens Isolation:** Configured strictly via its own `StylePolicyConfig` entry and dedicated virtual portfolio state. Core lenses retain their validated drawdown throttle assignments (`LEGACY_HWM` for `sniper`/`balanced`; `THREE_TIER_HYSTERESIS` `-5.0% / -8.0%` for `trend_rider`).
3. **PIT Strictness & Execution Parity:**
   - `execution_fill_mode = "next_day_open"`
   - `apply_execution_slippage = True`
   - `enable_cash_yield = True` (PIT `^IRX` via `data/reference/irx_daily.csv` net of 9 bps ER)
   - `etf_sleeve_dedicated_slots = 0` (commodities/defensive hedging remains exclusively in Core).

---

## 3. Universe & Quantitative Filters (`Nasdaq` Focus)

To maximize strategy diversification against the Core (`RUT_2000`, `SP_400`, `MACRO_ETF`), Rocket restricts its equity universe to **liquid Nasdaq growth equities**:

| Filter Parameter | Rule / Threshold | Rationale |
| :--- | :--- | :--- |
| **Base Universe** | `Nasdaq-100` + High-Liquidity `Nasdaq` Composite | Low overlap with Core small/mid-cap and macro ETF universe. |
| **Dollar Liquidity** | `ADV(30d) >= $20,000,000` | Minimizes execution slippage across concentrated `3–4` slot positions. |
| **Velocity / Volatility (`Qullamaggie`)** | `ADR(20) >= 3.0%` *(test `3.0%` vs `4.0%` in STAGING)* | Ensures candidates possess sufficient daily range to generate satellite-grade returns. |
| **Trend Template (`Minervini`)** | `Close > SMA(50) > SMA(200)` | Eliminates lagging or stage-4 downtrend equities. |
| **Proximity to Highs** | `Close >= 0.85 * High_52w` | Focuses capital on overhead-supply-free market leaders. |
| **Relative Strength (`RS`)** | Top `15%` rank vs `QQQ` (`3m / 6m` blend) | Restricts selection strictly to leading growth stocks. |

---

## 4. Entry, Stop-Loss & Hybrid Exit Rules

- **Concentration:** Maximum `3–4` concurrent open slots (`~25%–33%` notional per slot at full exposure).
- **Entry Trigger:** Daily close breaking above a tight consolidation / flag high (`pivot_high`) with volume confirmation (`Volume >= 1.25 * ADV_Vol(20d)`). Execution fills at `next_day_open`.
- **Initial Hard Stop-Loss:** Lower of **Breakout Day Low** or **`entry_price - 1.0 * ADR(20)`**, hard-capped at **`-7.0%`** from fill price.
- **Early Partial Profit-Taking (Two-Leg Exit):**
  - **Leg 1 (Lock Cushion):** Sell `1/3` (`33.3%`) of position into strength at **`+2R`** (or after `5` trading sessions if unrealized PnL > 0). Immediately raise the stop-loss on the remaining `2/3` to **Breakeven (`entry_price`)**.
  - **Leg 2 (Trend Runner):** Trail remaining `2/3` using daily close below **`SMA(10)`** (fast) or **`SMA(20)`** (standard) — no fixed upper target.

---

## 5. Exposure Engine: `PROGRESSIVE_EXPOSURE` (Bottom-Up)

Rather than relying on `LEGACY_HWM` or `THREE_TIER_HYSTERESIS` drawdown throttles—which can cause recovery traps exiting bear markets—Rocket uses a deterministic state machine modeled on **Minervini's Progressive Exposure**:

| State | Entry / Transition Condition | Max Slots | Risk Scalar / Trade | Uninvested Capital |
| :--- | :--- | :---: | :---: | :--- |
| **`CASH`** *(Bear Regime)* | `QQQ` **or** `SPY` closes `< SMA(200)` for `3` consecutive NYSE sessions. | `0` | `0.0x` | `100%` in PIT `^IRX` / `SGOV` |
| **`PILOT`** *(Defensive)* | Regime re-opens (`QQQ` & `SPY > SMA(200)`), **OR** `2` consecutive closed losses. | `2` | `0.5x` (`~0.5%–0.75%`) | Residual in `^IRX` / `SGOV` |
| **`FULL`** *(Confirmed Cushion)* | At least `1` open trade moved to **Breakeven**, **OR** last `2` closed trades profitable. | `3–4` | `1.0x–1.5x` (`~1.25%–1.5%`) | Residual in `^IRX` / `SGOV` |

*Downgrade Rule:* Immediate step back from `FULL` to `PILOT` upon `2` consecutive losing closed trades.

---

## 6. Portfolio-Level Rebalancing Contract (`Core-Satellite`)

To prevent the high-beta satellite from dominating total portfolio volatility over time:
- **Scheduled Rebalance:** Quarterly calendar check.
- **Threshold Rebalance:** Triggered immediately if `Rocket` equity exceeds **`18%`** of combined Core-Satellite portfolio equity.
- **Action:** Trim excess above target weight (`12%–15%`) and reallocate proceeds into Core (`Balanced` / `TrendRider`).

---

## 7. Data Contracts & Configuration Schema (`Pydantic v2` Draft)

Proposed additions to `src/config.py` / `src/schemas.py` (opt-in only; Production defaults untouched):

```python
from typing import Literal
from pydantic import BaseModel, Field

ThrottleMode = Literal["LEGACY_HWM", "THREE_TIER_HYSTERESIS", "PROGRESSIVE_EXPOSURE"]

class ProgressiveExposureConfig(BaseModel):
    regime_symbols: list[str] = Field(default_factory=lambda: ["QQQ", "SPY"])
    regime_sma_period: int = 200
    regime_confirm_days: int = 3
    pilot_max_slots: int = 2
    pilot_risk_scalar: float = 0.5
    full_max_slots: int = 4
    full_risk_scalar: float = 1.25
    consecutive_losses_to_pilot: int = 2
    consecutive_wins_to_full: int = 2

class RocketPolicyConfig(BaseModel):
    lens_id: Literal["rocket"] = "rocket"
    throttle_mode: ThrottleMode = "PROGRESSIVE_EXPOSURE"
    etf_sleeve_dedicated_slots: int = 0
    enable_cash_yield: bool = True
    min_adv_usd_30d: float = 20_000_000.0
    min_adr_pct_20d: float = 3.0
    rs_percentile_min: float = 85.0
    max_pct_from_52w_high: float = 15.0
    max_initial_stop_pct: float = 7.0
    partial_take_profit_r: float = 2.0
    partial_take_profit_fraction: float = 1 / 3
    partial_time_stop_days: int = 5
    runner_trailing_sma: int = 10  # test 10 vs 20 in STAGING
    progressive_exposure: ProgressiveExposureConfig = Field(
        default_factory=ProgressiveExposureConfig
    )
```

---

## 8. STAGING Validation Plan & Acceptance Criteria (`TBD`)

Run an isolated paired comparison in `STAGING` over **`EPOCH_CHAINED_2021_2026`** (`2021-01-04` → `2026-12-14`, 1,494 NYSE sessions) evaluating **three candidate satellite arms**:

1. **`Rocket` (Full Hybrid PRD):** Nasdaq + Minervini/Qullamaggie + Progressive Exposure + `^IRX` cash in bear regimes.
2. **Simple Benchmark:** `QQQM / SMH` (`50/50`) with `SMA(200)` regime gate to `^IRX` cash.
3. **Core-Scaled Baseline:** `TrendRider` (`THREE_TIER_HYSTERESIS -5.0% / -8.0%`) running at `2.0%` risk per trade.

### Proposed Decision Gates (To Finalize Post-STAGING)
- **Outperformance:** Standalone `CAGR` and risk-adjusted metrics (`Sharpe`, `Calmar`) materially exceed the Simple Benchmark (`QQQM/SMH + SMA200`) and Core-Scaled Baseline.
- **Drawdown Control:** Standalone `Max DD` bounded at **`<= -25%` to `-30%`** (limiting total Core-Satellite drag to `~3.0%–4.5%` at `10%–15%` weight) with controlled `2022` bear-market loss.
- **Anti-Outlier Robustness:** Removing the **top 2 winning closed trades** over the 6-year window leaves `Rocket` profitable and competitive against the Simple Benchmark.
- **UI/API Parity (`F04`):** Expose `?lens=rocket` and comparative metrics badge in `GET /api/parliament/comparison` only after `PROMOTE` decision.
---

### E3.X — Rebalance & Drift Reference
- `Rocket V3` canonical satellite target weight is **`0.15` (15%)** alongside `balanced` (`0.45`) and `trend_rider` (`0.40`).
- Rebalancing is strictly **advisory** (annual periodic check or deposit-only cash-flow rebalancing) and is implemented in the read-only API/PWA layer (`F04.X`) rather than inside the daily EOD execution loop.
