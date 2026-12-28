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
import math
from typing import Any, Literal, Mapping, Optional, Sequence, Tuple

try:
    from src.schemas import ProgressiveExposureConfig, ThrottleMode
except ImportError:
    from schemas import ProgressiveExposureConfig, ThrottleMode  # type: ignore[no-redef]

VALID_THROTTLE_MODES: Tuple[ThrottleMode, ...] = (
    "LEGACY_HWM",
    "ROLLING_PEAK",
    "SOFT_TIERED",
    "THREE_TIER_HYSTERESIS",
    "REGIME_GATED_3TIER",
    "PROGRESSIVE_EXPOSURE",
    "DISABLED",
)

ProgressiveExposureState = Literal["CASH", "PILOT", "FULL"]

VALID_PROGRESSIVE_EXPOSURE_STATES: Tuple[ProgressiveExposureState, ...] = (
    "CASH",
    "PILOT",
    "FULL",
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
class ProgressiveExposureEvaluation:
    """Result of evaluating the bottom-up PROGRESSIVE_EXPOSURE state machine (PRD E.3)."""

    state: ProgressiveExposureState
    previous_state: ProgressiveExposureState
    max_slots: int
    risk_scalar: float
    bear_regime_triggered: bool
    regime_open: bool
    has_breakeven_open_trade: bool
    consecutive_wins: int
    consecutive_losses: int
    transition_reason: str


def normalize_progressive_exposure_state(raw: Any) -> ProgressiveExposureState:
    """Normalizes and validates a Progressive Exposure state into CASH, PILOT, or FULL."""
    val = str(raw or "PILOT").strip().upper()
    if val not in VALID_PROGRESSIVE_EXPOSURE_STATES:
        raise ValueError(
            f"Invalid progressive exposure state '{raw}'. "
            f"Valid states: {list(VALID_PROGRESSIVE_EXPOSURE_STATES)}."
        )
    return val  # type: ignore[return-value]


def _extract_settled_trade_pnl_sign(
    closed_trades: Sequence[Any],
    as_of_date: Optional[date] = None,
) -> Tuple[int, int]:
    """
    Computes trailing `(consecutive_wins, consecutive_losses)` from settled closed trades.
    When `as_of_date` is provided, strictly filters to `exit_date < as_of_date` (zero look-ahead).
    """
    settled_pnls = []
    for trade in closed_trades:
        if as_of_date is not None:
            exit_d = getattr(trade, "exit_date", None)
            if exit_d is None and isinstance(trade, Mapping):
                raw_d = trade.get("exit_date")
                if isinstance(raw_d, date):
                    exit_d = raw_d
                elif isinstance(raw_d, str) and len(raw_d) >= 10:
                    exit_d = date.fromisoformat(raw_d[:10])
            if exit_d is None or exit_d >= as_of_date:
                continue

        if isinstance(trade, Mapping):
            raw_pnl = trade.get("realized_pnl_dollars")
            if raw_pnl is None:
                raw_pnl = trade.get("realized_r_multiple", 0.0)
        else:
            raw_pnl = getattr(trade, "realized_pnl_dollars", None)
            if raw_pnl is None:
                raw_pnl = getattr(trade, "realized_r_multiple", 0.0)
        settled_pnls.append(float(raw_pnl))

    consecutive_wins = 0
    for pnl in reversed(settled_pnls):
        if pnl > 0.0:
            consecutive_wins += 1
        else:
            break

    consecutive_losses = 0
    for pnl in reversed(settled_pnls):
        if pnl < 0.0:
            consecutive_losses += 1
        else:
            break

    return consecutive_wins, consecutive_losses


def _has_open_position_at_breakeven(open_positions: Sequence[Any]) -> bool:
    """Returns True if at least one open position has trailing_stop_price >= entry_price."""
    for pos in open_positions:
        if isinstance(pos, Mapping):
            entry_p = pos.get("entry_price")
            stop_p = pos.get("trailing_stop_price")
        else:
            entry_p = getattr(pos, "entry_price", None)
            stop_p = getattr(pos, "trailing_stop_price", None)
        if entry_p is None or stop_p is None:
            continue
        if float(stop_p) + 1e-9 >= float(entry_p):
            return True
    return False


def _evaluate_progressive_regime_signals(
    cfg: ProgressiveExposureConfig,
    *,
    regime_symbol_closes: Optional[Mapping[str, Sequence[float]]] = None,
    regime_symbol_smas: Optional[Mapping[str, Sequence[float]]] = None,
) -> Tuple[bool, bool]:
    """
    Evaluates `(bear_regime_triggered, regime_open)` across `cfg.regime_symbols`:
    - `bear_regime_triggered`: True if ANY symbol in `cfg.regime_symbols` closed
      `< SMA(regime_sma_period)` for `cfg.regime_confirm_days` consecutive sessions.
    - `regime_open`: True if ALL symbols in `cfg.regime_symbols` closed
      `> SMA(regime_sma_period)` on the latest settled session.
    """
    if not regime_symbol_closes or not regime_symbol_smas or not cfg.regime_symbols:
        return False, True

    confirm_days = max(1, int(cfg.regime_confirm_days))
    bear_triggered = False
    all_above_sma = True

    for sym in cfg.regime_symbols:
        closes = regime_symbol_closes.get(sym)
        smas = regime_symbol_smas.get(sym)
        if not closes or not smas:
            all_above_sma = False
            continue

        pair_len = min(len(closes), len(smas))
        if pair_len == 0:
            all_above_sma = False
            continue

        recent_pairs = [
            (float(closes[idx]), float(smas[idx]))
            for idx in range(pair_len - min(pair_len, confirm_days), pair_len)
        ]

        latest_close, latest_sma = recent_pairs[-1]
        if not (
            math.isfinite(latest_close)
            and math.isfinite(latest_sma)
            and latest_close > latest_sma
        ):
            all_above_sma = False

        if len(recent_pairs) >= confirm_days and all(
            math.isfinite(c) and math.isfinite(s) and c < s
            for c, s in recent_pairs[-confirm_days:]
        ):
            bear_triggered = True

    return bear_triggered, all_above_sma


def evaluate_progressive_exposure(
    *,
    current_state: ProgressiveExposureState = "PILOT",
    config: Optional[ProgressiveExposureConfig] = None,
    regime_symbol_closes: Optional[Mapping[str, Sequence[float]]] = None,
    regime_symbol_smas: Optional[Mapping[str, Sequence[float]]] = None,
    bear_regime_triggered: Optional[bool] = None,
    regime_open: Optional[bool] = None,
    closed_trades: Sequence[Any] = (),
    as_of_date: Optional[date] = None,
    open_positions: Sequence[Any] = (),
    has_breakeven_open_trade: Optional[bool] = None,
) -> ProgressiveExposureEvaluation:
    """
    Deterministic bottom-up `PROGRESSIVE_EXPOSURE` state machine for the Rocket Lens (PRD E.3).

    States & allocations:
    - `CASH`  : 0 max slots, 0.0 risk scalar (Bear Regime)
    - `PILOT` : `cfg.pilot_max_slots` (default 2), `cfg.pilot_risk_scalar` (default 0.5)
    - `FULL`  : `cfg.full_max_slots` (default 4), `cfg.full_risk_scalar` (default 1.25)

    Transition rules:
    1. Any state -> `CASH`: `QQQ` or `SPY` closes `< SMA(regime_sma_period)` for
       `regime_confirm_days` (default 3) consecutive NYSE sessions.
    2. `CASH` -> `PILOT`: regime re-opens (both `QQQ` and `SPY` close `> SMA(regime_sma_period)`).
    3. `PILOT` -> `FULL`: at least 1 open trade moved to breakeven
       (`has_breakeven_open_trade == True`) OR last `consecutive_wins_to_full` (default 2)
       closed trades were profitable.
    4. `FULL` -> `PILOT`: immediate downgrade upon `consecutive_losses_to_pilot` (default 2)
       consecutive losing closed trades.
    """
    cfg = config if config is not None else ProgressiveExposureConfig()
    prev_state = normalize_progressive_exposure_state(current_state)

    derived_bear, derived_open = _evaluate_progressive_regime_signals(
        cfg,
        regime_symbol_closes=regime_symbol_closes,
        regime_symbol_smas=regime_symbol_smas,
    )
    is_bear = (
        bool(bear_regime_triggered)
        if bear_regime_triggered is not None
        else derived_bear
    )
    if regime_open is not None:
        is_regime_open = bool(regime_open)
    elif regime_symbol_closes is not None and regime_symbol_smas is not None:
        is_regime_open = derived_open
    else:
        is_regime_open = not is_bear

    consecutive_wins, consecutive_losses = _extract_settled_trade_pnl_sign(
        closed_trades,
        as_of_date=as_of_date,
    )
    has_be_trade = (
        bool(has_breakeven_open_trade)
        if has_breakeven_open_trade is not None
        else _has_open_position_at_breakeven(open_positions)
    )

    wins_to_full = max(1, int(cfg.consecutive_wins_to_full))
    losses_to_pilot = max(1, int(cfg.consecutive_losses_to_pilot))

    if is_bear:
        next_state: ProgressiveExposureState = "CASH"
        reason = "BEAR_REGIME_HOLD" if prev_state == "CASH" else "BEAR_REGIME_CONFIRMED"
    elif prev_state == "CASH":
        if is_regime_open:
            next_state = "PILOT"
            reason = "REGIME_REOPENED_TO_PILOT"
        else:
            next_state = "CASH"
            reason = "CASH_AWAITING_REGIME_REOPEN"
    elif prev_state == "PILOT":
        if has_be_trade:
            next_state = "FULL"
            reason = "PILOT_UPGRADED_BREAKEVEN_OPEN"
        elif consecutive_wins >= wins_to_full:
            next_state = "FULL"
            reason = "PILOT_UPGRADED_CONSECUTIVE_WINS"
        else:
            next_state = "PILOT"
            reason = "PILOT_HOLD"
    else:  # prev_state == "FULL"
        if consecutive_losses >= losses_to_pilot:
            next_state = "PILOT"
            reason = "FULL_DOWNGRADED_CONSECUTIVE_LOSSES"
        else:
            next_state = "FULL"
            reason = "FULL_HOLD"

    if next_state == "CASH":
        max_slots = 0
        risk_scalar = 0.0
    elif next_state == "PILOT":
        max_slots = int(cfg.pilot_max_slots)
        risk_scalar = float(cfg.pilot_risk_scalar)
    else:  # FULL
        max_slots = int(cfg.full_max_slots)
        risk_scalar = float(cfg.full_risk_scalar)

    return ProgressiveExposureEvaluation(
        state=next_state,
        previous_state=prev_state,
        max_slots=max_slots,
        risk_scalar=round(risk_scalar, 4),
        bear_regime_triggered=is_bear,
        regime_open=is_regime_open,
        has_breakeven_open_trade=has_be_trade,
        consecutive_wins=consecutive_wins,
        consecutive_losses=consecutive_losses,
        transition_reason=reason,
    )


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
    progressive_state: Optional[ProgressiveExposureState] = None
    progressive_max_slots: Optional[int] = None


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
    progressive_exposure_config: Optional[ProgressiveExposureConfig] = None,
    progressive_exposure_state: Optional[ProgressiveExposureState] = None,
    regime_symbol_closes: Optional[Mapping[str, Sequence[float]]] = None,
    regime_symbol_smas: Optional[Mapping[str, Sequence[float]]] = None,
    bear_regime_triggered: Optional[bool] = None,
    regime_open: Optional[bool] = None,
    has_breakeven_open_trade: Optional[bool] = None,
    spy_above_sma200: Optional[bool] = None,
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
    - `PROGRESSIVE_EXPOSURE` delegates to `evaluate_progressive_exposure` using settled
      regime series, open positions, and `closed_trades_audit` (`exit_date < as_of_date`).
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

    if mode == "PROGRESSIVE_EXPOSURE":
        ref_eq = float(pre_session_equity if pre_session_equity is not None else ledger.total_equity)
        ref_peak = max(
            float(ledger.peak_equity) if ledger.peak_equity is not None else ref_eq,
            ref_eq,
        )
        dd = (ref_eq / ref_peak) - 1.0 if ref_peak > 0.0 else 0.0
        raw_open = getattr(ledger, "open_positions", None)
        open_pos_seq = (
            list(raw_open.values())
            if isinstance(raw_open, Mapping)
            else list(raw_open or ())
        )
        pe_eval = evaluate_progressive_exposure(
            current_state=progressive_exposure_state or "PILOT",
            config=progressive_exposure_config,
            regime_symbol_closes=regime_symbol_closes,
            regime_symbol_smas=regime_symbol_smas,
            bear_regime_triggered=bear_regime_triggered,
            regime_open=regime_open,
            closed_trades=getattr(ledger, "closed_trades_audit", None) or (),
            as_of_date=as_of_date,
            open_positions=open_pos_seq,
            has_breakeven_open_trade=has_breakeven_open_trade,
        )
        return ThrottleEvaluation(
            mode=mode,
            reference_peak_equity=round(ref_peak, 2),
            reference_equity=round(ref_eq, 2),
            drawdown_fraction=round(dd, 6),
            base_scalar=pe_eval.risk_scalar,
            effective_scalar=pe_eval.risk_scalar,
            recovery_released=False,
            rolling_peak_equity=rolling_peak_opt,
            progressive_state=pe_eval.state,
            progressive_max_slots=pe_eval.max_slots,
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
    elif mode == "REGIME_GATED_3TIER":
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
        base_scalar = 1.0 if spy_above_sma200 is True else compute_soft_tiered_scalar(dd)
    else:  # SOFT_TIERED / THREE_TIER_HYSTERESIS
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
