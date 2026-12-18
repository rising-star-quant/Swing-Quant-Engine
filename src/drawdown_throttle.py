"""
Dynamic Drawdown Throttle — Rolling-Peak & Asymmetric Recovery Risk Governor.

Eliminates the "Half-Risk Trap" (asymmetric drawdown drag where a strategy loses at
1.0x sizing and is forced to recover at 0.5x sizing against a stale multi-year high-water
mark) while preserving strict backward compatibility with `LEGACY_HWM` and zero
look-ahead bias (all rolling-peak and recovery-window checks strictly use data settled
as of `t-1`).

Supported modes (`throttle_mode`):
- `LEGACY_HWM`: Existing baseline (all-time `peak_equity`, `-6%` trigger -> `0.5x`).
- `ROLLING_PEAK`: Trailing `rolling_peak_lookback_bars` (default 60) NYSE sessions peak.
- `SOFT_TIERED`: Gradual drawdown scaling (`1.0x` / `0.75x` / `0.5x` / `0.35x`).
- `DISABLED`: Fixed `1.0x` risk scalar (pure signal diagnostic control).

Optional Asymmetric Recovery Release (`enable_recovery_release=True`):
When a lens is throttled (`base_scalar < 1.0`), promotes the scalar back to `1.0x`
if the last `recovery_trade_window` (default 15) settled closed trades (`exit_date < t`)
achieve `sum(realized_r_multiple) > +1.5R` AND `profit_factor >= 1.15`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Optional, Sequence, Tuple

ThrottleMode = Literal["LEGACY_HWM", "ROLLING_PEAK", "SOFT_TIERED", "DISABLED"]

VALID_THROTTLE_MODES: Tuple[ThrottleMode, ...] = (
    "LEGACY_HWM",
    "ROLLING_PEAK",
    "SOFT_TIERED",
    "DISABLED",
)

DEFAULT_ROLLING_PEAK_LOOKBACK_BARS: int = 60
DEFAULT_RECOVERY_TRADE_WINDOW: int = 15
DEFAULT_RECOVERY_MIN_CUMULATIVE_R: float = 1.5
DEFAULT_RECOVERY_MIN_PROFIT_FACTOR: float = 1.15


def normalize_throttle_mode(raw: Any) -> ThrottleMode:
    """Normalizes and validates a throttle mode string into a canonical `ThrottleMode`."""
    val = str(raw or "LEGACY_HWM").strip().upper()
    if val not in VALID_THROTTLE_MODES:
        raise ValueError(
            f"Invalid throttle_mode '{raw}'. Valid modes: {list(VALID_THROTTLE_MODES)}."
        )
    return val  # type: ignore[return-value]


def compute_soft_tiered_scalar(drawdown_fraction: float) -> float:
    """
    Gradual drawdown risk scaling instead of a binary cliff:
    - DD > -5%            -> 1.00x
    - -5% >= DD > -10%    -> 0.75x
    - -10% >= DD > -15%   -> 0.50x
    - DD <= -15%          -> 0.35x
    """
    dd = float(drawdown_fraction)
    eps = 1e-9
    if dd <= -0.15 + eps:
        return 0.35
    if dd <= -0.10 + eps:
        return 0.50
    if dd <= -0.05 + eps:
        return 0.75
    return 1.0


def compute_rolling_peak_equity(
    equity_history_tail: Sequence[float],
    fallback_equity: float,
    lookback_bars: int = DEFAULT_ROLLING_PEAK_LOOKBACK_BARS,
) -> float:
    """
    Computes the trailing `lookback_bars`-session peak equity strictly from
    `equity_history_tail` (which stores prior settled closing equities as of `t-1`).
    """
    window = max(1, int(lookback_bars))
    valid = [float(v) for v in equity_history_tail[-window:] if float(v) > 0.0]
    if valid:
        return round(max(valid), 2)
    return round(max(0.0, float(fallback_equity)), 2)


def evaluate_recovery_release(
    closed_trades: Sequence[Any],
    *,
    as_of_date: date,
    trade_window: int = DEFAULT_RECOVERY_TRADE_WINDOW,
    min_cumulative_r: float = DEFAULT_RECOVERY_MIN_CUMULATIVE_R,
    min_profit_factor: float = DEFAULT_RECOVERY_MIN_PROFIT_FACTOR,
) -> Tuple[bool, Optional[float], Optional[float]]:
    """
    Point-in-time Asymmetric Recovery Release evaluation (strict `exit_date < as_of_date`).

    Returns `(released, cumulative_r, profit_factor)`:
    `released` is True iff at least `trade_window` settled closed trades exist and the
    most recent `trade_window` trades satisfy BOTH:
    - `sum(realized_r_multiple) > min_cumulative_r` (strictly > +1.5R default)
    - `profit_factor >= min_profit_factor` (>= 1.15 default)
    """
    window = max(1, int(trade_window))
    settled = []
    for trade in closed_trades:
        exit_d = getattr(trade, "exit_date", None)
        if exit_d is None and isinstance(trade, dict):
            raw_d = trade.get("exit_date")
            if isinstance(raw_d, date):
                exit_d = raw_d
            elif isinstance(raw_d, str) and len(raw_d) >= 10:
                exit_d = date.fromisoformat(raw_d[:10])
        if exit_d is not None and exit_d < as_of_date:
            settled.append(trade)

    if len(settled) < window:
        return False, None, None

    recent = settled[-window:]
    r_vals = []
    gross_win = 0.0
    gross_loss = 0.0
    for trade in recent:
        if isinstance(trade, dict):
            r_val = float(trade.get("realized_r_multiple", 0.0))
            pnl = float(trade.get("realized_pnl_dollars", 0.0))
        else:
            r_val = float(getattr(trade, "realized_r_multiple", 0.0))
            pnl = float(getattr(trade, "realized_pnl_dollars", 0.0))
        r_vals.append(r_val)
        if pnl > 0.0:
            gross_win += pnl
        elif pnl < 0.0:
            gross_loss += abs(pnl)

    cum_r = round(sum(r_vals), 4)
    if gross_loss > 0.0:
        pf = gross_win / gross_loss
    elif gross_win > 0.0:
        pf = float("inf")
    else:
        pf = 0.0

    released = (cum_r > float(min_cumulative_r)) and (pf >= float(min_profit_factor))
    pf_out = round(pf, 4) if pf != float("inf") else float("inf")
    return released, cum_r, pf_out


@dataclass(frozen=True)
class ThrottleEvaluation:
    """Result of evaluating the Dynamic Drawdown Throttle for a single lens on session `t`."""

    mode: ThrottleMode
    reference_peak_equity: float
    reference_equity: float
    drawdown_fraction: float
    base_scalar: float
    effective_scalar: float
    recovery_released: bool = False
    rolling_peak_equity: Optional[float] = None
    recovery_cum_r: Optional[float] = None
    recovery_profit_factor: Optional[float] = None


def evaluate_drawdown_throttle(
    ledger: Any,
    *,
    as_of_date: date,
    enable_drawdown_risk_throttle: bool = True,
    throttle_mode: ThrottleMode = "LEGACY_HWM",
    drawdown_threshold_pct: float = 0.06,
    legacy_risk_scalar: float = 0.50,
    rolling_peak_lookback_bars: int = DEFAULT_ROLLING_PEAK_LOOKBACK_BARS,
    enable_recovery_release: bool = False,
    recovery_trade_window: int = DEFAULT_RECOVERY_TRADE_WINDOW,
    recovery_min_cumulative_r: float = DEFAULT_RECOVERY_MIN_CUMULATIVE_R,
    recovery_min_profit_factor: float = DEFAULT_RECOVERY_MIN_PROFIT_FACTOR,
    pre_session_equity: Optional[float] = None,
    pre_session_peak_equity: Optional[float] = None,
) -> ThrottleEvaluation:
    """
    Evaluates the active drawdown risk scalar for `ledger` on session `as_of_date`.

    Zero look-ahead guarantees:
    - `ROLLING_PEAK` strictly computes peak and reference equity from `equity_history_tail`
      / `pre_session_equity` settled as of `t-1`.
    - `SOFT_TIERED` strictly computes drawdown from `pre_session_equity` and
      `pre_session_peak_equity` (falling back to `equity_history_tail[-1]` or `total_equity`
      when called standalone).
    - `enable_recovery_release` strictly filters `closed_trades_audit` to `exit_date < as_of_date`.
    - `LEGACY_HWM` preserves exact baseline numerics (`peak_equity` vs `total_equity`).
    """
    mode = normalize_throttle_mode(throttle_mode)
    lookback = max(1, int(rolling_peak_lookback_bars))
    raw_tail = getattr(ledger, "equity_history_tail", None) or []
    valid_tail = [float(v) for v in raw_tail[-lookback:] if float(v) > 0.0]
    rolling_peak_opt: Optional[float] = (
        round(max(valid_tail), 2)
        if valid_tail
        else (
            round(float(ledger.rolling_peak_equity), 2)
            if getattr(ledger, "rolling_peak_equity", None) is not None
            else None
        )
    )

    if not enable_drawdown_risk_throttle or mode == "DISABLED":
        ref_eq = float(pre_session_equity if pre_session_equity is not None else ledger.total_equity)
        ref_peak = max(
            float(ledger.peak_equity) if ledger.peak_equity is not None else ref_eq,
            ref_eq,
        )
        dd = (ref_eq / ref_peak) - 1.0 if ref_peak > 0.0 else 0.0
        return ThrottleEvaluation(
            mode="DISABLED" if mode == "DISABLED" else mode,
            reference_peak_equity=round(ref_peak, 2),
            reference_equity=round(ref_eq, 2),
            drawdown_fraction=round(dd, 6),
            base_scalar=1.0,
            effective_scalar=1.0,
            recovery_released=False,
            rolling_peak_equity=rolling_peak_opt,
        )

    if mode == "LEGACY_HWM":
        ref_eq = float(ledger.total_equity)
        ref_peak = max(
            float(ledger.peak_equity) if ledger.peak_equity is not None else ref_eq,
            ref_eq,
        )
        dd = (ref_eq / ref_peak) - 1.0 if ref_peak > 0.0 else 0.0
        base_scalar = (
            float(legacy_risk_scalar) if dd <= -float(drawdown_threshold_pct) else 1.0
        )
    elif mode == "ROLLING_PEAK":
        if valid_tail:
            ref_eq = float(pre_session_equity) if pre_session_equity is not None else float(valid_tail[-1])
            ref_peak = max(valid_tail)
            rolling_peak_opt = round(ref_peak, 2)
        else:
            ref_eq = float(pre_session_equity if pre_session_equity is not None else ledger.total_equity)
            if getattr(ledger, "rolling_peak_equity", None) is not None:
                ref_peak = float(ledger.rolling_peak_equity)
            else:
                raw_pk = (
                    pre_session_peak_equity
                    if pre_session_peak_equity is not None
                    else ledger.peak_equity
                )
                ref_peak = max(float(raw_pk) if raw_pk is not None else ref_eq, ref_eq)
            rolling_peak_opt = round(ref_peak, 2)
        dd = ((ref_eq - ref_peak) / ref_peak) if ref_peak > 0.0 else 0.0
        base_scalar = (
            float(legacy_risk_scalar) if dd <= -float(drawdown_threshold_pct) + 1e-9 else 1.0
        )
    else:  # SOFT_TIERED
        if pre_session_equity is not None:
            ref_eq = float(pre_session_equity)
        elif valid_tail:
            ref_eq = float(valid_tail[-1])
        else:
            ref_eq = float(ledger.total_equity)
        raw_pk = (
            pre_session_peak_equity
            if pre_session_peak_equity is not None
            else ledger.peak_equity
        )
        ref_peak = max(float(raw_pk) if raw_pk is not None else ref_eq, ref_eq)
        dd = ((ref_eq - ref_peak) / ref_peak) if ref_peak > 0.0 else 0.0
        base_scalar = compute_soft_tiered_scalar(dd)

    effective_scalar = base_scalar
    recovery_released = False
    rec_cum_r: Optional[float] = None
    rec_pf: Optional[float] = None

    if enable_recovery_release and base_scalar < 1.0:
        released, rec_cum_r, rec_pf = evaluate_recovery_release(
            getattr(ledger, "closed_trades_audit", None) or [],
            as_of_date=as_of_date,
            trade_window=recovery_trade_window,
            min_cumulative_r=recovery_min_cumulative_r,
            min_profit_factor=recovery_min_profit_factor,
        )
        if released:
            effective_scalar = 1.0
            recovery_released = True

    return ThrottleEvaluation(
        mode=mode,
        reference_peak_equity=round(ref_peak, 2),
        reference_equity=round(ref_eq, 2),
        drawdown_fraction=round(dd, 6),
        base_scalar=round(base_scalar, 4),
        effective_scalar=round(effective_scalar, 4),
        recovery_released=recovery_released,
        rolling_peak_equity=rolling_peak_opt,
        recovery_cum_r=rec_cum_r,
        recovery_profit_factor=rec_pf,
    )


def record_session_throttle_telemetry(
    ledger: Any,
    *,
    session_date: date,
    prev_as_of_date: Optional[date],
    lookback_bars: int = DEFAULT_ROLLING_PEAK_LOOKBACK_BARS,
    active_scalar: Optional[float] = None,
) -> None:
    """
    Records EOD throttle telemetry on `ledger` after session `session_date` completes:
    - Updates `active_throttle_scalar`
    - Increments `days_spent_throttled` if `effective_scalar < 1.0` (idempotent per session)
    - Appends `total_equity` to `equity_history_tail` (trimmed to `lookback_bars`, idempotent)
    - Updates `rolling_peak_equity` to `max(equity_history_tail)`
    """
    window = max(1, int(lookback_bars))
    scalar = round(
        float(
            active_scalar
            if active_scalar is not None
            else getattr(ledger, "active_throttle_scalar", 1.0)
        ),
        4,
    )
    ledger.active_throttle_scalar = scalar

    is_same_session = prev_as_of_date is not None and prev_as_of_date >= session_date
    closing_equity = round(float(ledger.total_equity), 2)

    tail = list(getattr(ledger, "equity_history_tail", None) or [])
    if is_same_session and tail:
        tail[-1] = closing_equity
    else:
        tail.append(closing_equity)
        if scalar < 1.0:
            ledger.days_spent_throttled = int(
                getattr(ledger, "days_spent_throttled", 0) or 0
            ) + 1

    if len(tail) > window:
        tail = tail[-window:]
    ledger.equity_history_tail = tail
    ledger.rolling_peak_equity = round(max(tail), 2) if tail else closing_equity
