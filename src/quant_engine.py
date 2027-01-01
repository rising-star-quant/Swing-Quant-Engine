from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import logging
import math
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Set, Tuple
from uuid import UUID

import numpy as np
import pandas as pd

try:
    from src.config import SystemSettings, get_settings
    from src.drawdown_throttle import (
        ProgressiveExposureEvaluation,
        evaluate_drawdown_throttle,
        evaluate_progressive_exposure,
    )
    from src.schemas import (
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        ClosedTradeAuditSchema,
        DirectionalSignalSchema,
        ExitReason,
        IndexConfigSchema,
        MetaLabeledSignalSchema,
        MultiTenantStateStoreSchema,
        RocketPolicyConfig,
        ScreeningDecisionStatus,
        StyleLensId,
        StylePolicyConfig,
        TickerAuditRecordSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
        get_style_policy,
    )
    from src.storage import ParquetMarketDataRepository
except ImportError:
    from config import SystemSettings, get_settings  # type: ignore[no-redef]
    from drawdown_throttle import (  # type: ignore[no-redef]
        ProgressiveExposureEvaluation,
        evaluate_drawdown_throttle,
        evaluate_progressive_exposure,
    )
    from schemas import (  # type: ignore[no-redef]
        DEFAULT_STYLE_POLICIES,
        LENS_PORTFOLIO_IDS,
        STYLE_LENS_ORDER,
        ClosedTradeAuditSchema,
        DirectionalSignalSchema,
        ExitReason,
        IndexConfigSchema,
        MetaLabeledSignalSchema,
        MultiTenantStateStoreSchema,
        RocketPolicyConfig,
        ScreeningDecisionStatus,
        StyleLensId,
        StylePolicyConfig,
        TickerAuditRecordSchema,
        TripleBarrierPositionSchema,
        VirtualPortfolioLedgerSchema,
        get_style_policy,
    )
    from storage import ParquetMarketDataRepository  # type: ignore[no-redef]


# =============================================================================
# 1. VECTORIZED TECHNICAL INDICATOR & FACTOR ENGINE
# =============================================================================

MIN_ATR_TO_CLOSE_RATIO: float = 0.005
MIN_SWING_ATR_TO_CLOSE_RATIO: float = MIN_ATR_TO_CLOSE_RATIO
IEX_ADV_SCALE_FACTOR: float = 0.03


class FeatureEngineer:
    """
    Vectorized feature calculation engine for daily OHLCV time-series.
    Computes:
    - Wilder's 14-day Average True Range (ATR_14)
    - Simple Moving Averages (SMA_20, SMA_50, SMA_200)
    - 30-day Average Daily Share Volume (ADV_30)
    - 20-day Volume Breakout Z-Score & Volume Surge Ratio
    - 20-day Volatility-Adjusted Momentum: M_i(t) = (Close_t - Close_{t-20}) / ATR_14(t)
    - 20-day Volatility-Normalized Relative Strength vs Index Benchmark ETF
    """

    @staticmethod
    def compute_atr_14(df: pd.DataFrame, period: int = 14) -> pd.Series:
        """
        Computes Wilder's Average True Range over `period` bars:
            TR_t = max(High_t - Low_t, |High_t - Close_{t-1}|, |Low_t - Close_{t-1}|)
            ATR_t = EWM(TR, alpha=1/period, adjust=False)
        """
        high = df["High"].astype(float)
        low = df["Low"].astype(float)
        close = df["Close"].astype(float)
        prev_close = close.shift(1)

        tr_1 = high - low
        tr_2 = (high - prev_close).abs()
        tr_3 = (low - prev_close).abs()

        true_range = pd.concat([tr_1, tr_2, tr_3], axis=1).max(axis=1)
        atr = true_range.ewm(
            alpha=1.0 / float(period), min_periods=period, adjust=False
        ).mean()
        return atr

    @staticmethod
    def compute_rsi_14(close_series: pd.Series, period: int = 14) -> pd.Series:
        """Computes Wilder's 14-day Relative Strength Index (RSI_14) in [0.0, 100.0]."""
        delta = close_series.astype(float).diff()
        gain = delta.clip(lower=0.0)
        loss = (-delta).clip(lower=0.0)

        avg_gain = gain.ewm(
            alpha=1.0 / float(period), min_periods=period, adjust=False
        ).mean()
        avg_loss = loss.ewm(
            alpha=1.0 / float(period), min_periods=period, adjust=False
        ).mean()

        rs = avg_gain / avg_loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        rsi = rsi.where(avg_loss > 0.0, 100.0)
        rsi = rsi.where((avg_gain > 0.0) | (avg_loss > 0.0), 50.0)
        return rsi.clip(lower=0.0, upper=100.0)

    @staticmethod
    def compute_choppiness_index(df: pd.DataFrame, period: int = 14) -> pd.Series:
        """
        Computes the 14-day Choppiness Index (`CHOP_14`) in [0.0, 100.0]:
            CHOP = 100 * log10(sum(TR, period) / (max(High, period) - min(Low, period))) / log10(period)
        Values > 61.8 indicate a choppy/sideways regime; values < 38.2 indicate a strong trend.
        """
        if df is None or df.empty or period < 2:
            return pd.Series(dtype=float)

        high_col = "High" if "High" in df.columns else "high"
        low_col = "Low" if "Low" in df.columns else "low"
        close_col = "Close" if "Close" in df.columns else "close"

        high = df[high_col].astype(float)
        low = df[low_col].astype(float)
        close = df[close_col].astype(float)
        prev_close = close.shift(1)

        tr = pd.concat(
            [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
            axis=1,
        ).max(axis=1)

        sum_tr = tr.rolling(window=period, min_periods=period).sum()
        max_high = high.rolling(window=period, min_periods=period).max()
        min_low = low.rolling(window=period, min_periods=period).min()
        hl_range = (max_high - min_low).replace(0.0, np.nan)

        ratio = (sum_tr / hl_range).where((sum_tr > 0.0) & (hl_range > 0.0), np.nan)
        chop = 100.0 * np.log10(ratio) / np.log10(float(period))
        return chop.clip(lower=0.0, upper=100.0)

    @classmethod
    def evaluate_macro_regime_gate(
        cls,
        benchmark_df: Optional[pd.DataFrame],
        as_of_date: date,
        *,
        sma_period: int = 50,
        chop_period: int = 14,
        max_choppiness: float = 61.8,
    ) -> Tuple[bool, str, Dict[str, float]]:
        """
        Point-in-Time Macro Regime Gate for an index benchmark (`IWM` / `MDY`).
        Strictly slices `benchmark_df` to `index <= as_of_date` (zero look-ahead).

        Returns `(is_risk_on, reason, metrics_dict)`:
        - `False` (`DEFENSIVE_CASH`) when `Close < SMA_{sma_period}` OR `CHOP_{chop_period} > max_choppiness`.
        - `True` (`RISK_ON`) otherwise (or fail-open when insufficient historical bars exist).
        """
        if benchmark_df is None or benchmark_df.empty:
            return True, "INSUFFICIENT_BENCHMARK_HISTORY", {}

        df = benchmark_df.sort_index()
        if isinstance(df.index, pd.DatetimeIndex):
            as_of_ts = pd.Timestamp(as_of_date)
            if df.index.tz is not None and as_of_ts.tzinfo is None:
                as_of_ts = as_of_ts.tz_localize(df.index.tz)
            df = df.loc[df.index <= as_of_ts]

        min_bars = max(sma_period, chop_period)
        if len(df) < min_bars:
            return True, "INSUFFICIENT_BENCHMARK_HISTORY", {"bars": float(len(df))}

        close_col = "Close" if "Close" in df.columns else "close"
        close_series = df[close_col].astype(float)
        latest_close = float(close_series.iloc[-1])
        sma_val = float(close_series.rolling(window=sma_period, min_periods=sma_period).mean().iloc[-1])
        chop_series = cls.compute_choppiness_index(df, period=chop_period)
        latest_chop = float(chop_series.iloc[-1]) if not pd.isna(chop_series.iloc[-1]) else 50.0

        metrics = {
            "benchmark_close": round(latest_close, 4),
            "benchmark_sma": round(sma_val, 4),
            "benchmark_chop_14": round(latest_chop, 2),
        }
        if len(close_series) >= 200:
            sma_200_val = float(
                close_series.rolling(window=200, min_periods=200).mean().iloc[-1]
            )
            if not pd.isna(sma_200_val):
                metrics["benchmark_sma_200"] = round(sma_200_val, 4)

        below_sma = latest_close < sma_val
        too_choppy = latest_chop > max_choppiness

        if below_sma and too_choppy:
            return (
                False,
                f"DEFENSIVE_CASH: Benchmark Close ({latest_close:.2f}) < SMA_{sma_period} ({sma_val:.2f}) "
                f"and CHOP_{chop_period} ({latest_chop:.1f}) > {max_choppiness:.1f}",
                metrics,
            )
        if below_sma:
            return (
                False,
                f"DEFENSIVE_CASH: Benchmark Close ({latest_close:.2f}) < SMA_{sma_period} ({sma_val:.2f})",
                metrics,
            )
        if too_choppy:
            return (
                False,
                f"DEFENSIVE_CASH: Benchmark CHOP_{chop_period} ({latest_chop:.1f}) > {max_choppiness:.1f} (sideways chop)",
                metrics,
            )
        return True, "RISK_ON", metrics

    @classmethod
    def compute_indicators(
        cls,
        asset_df: pd.DataFrame,
        benchmark_df: pd.DataFrame,
    ) -> pd.DataFrame:
        """
        Enriches an asset's daily OHLCV DataFrame with all quantitative features
        aligned against the index benchmark's closing prices.
        """
        if asset_df.empty:
            return asset_df.copy()

        df = asset_df.sort_index().copy()
        close = df["Close"].astype(float)
        volume = df["Volume"].astype(float)

        df["ATR_14"] = cls.compute_atr_14(df, period=14)
        df["ATR_RATIO"] = df["ATR_14"] / close.replace(0.0, np.nan)
        df["RSI_14"] = cls.compute_rsi_14(close, period=14)
        df["SMA_20"] = close.rolling(window=20, min_periods=20).mean()
        df["SMA_50"] = close.rolling(window=50, min_periods=50).mean()
        df["SMA_200"] = close.rolling(window=200, min_periods=120).mean()
        df["ADV_30"] = volume.rolling(window=30, min_periods=20).mean()

        vol_mean_20 = volume.rolling(window=20, min_periods=20).mean()
        vol_std_20 = volume.rolling(window=20, min_periods=20).std(ddof=0)

        df["VOL_SURGE_RATIO"] = volume / vol_mean_20.replace(0.0, np.nan)
        raw_v_zscore = (volume - vol_mean_20) / vol_std_20.replace(0.0, np.nan)
        df["V_zscore"] = raw_v_zscore.where(vol_std_20 > 1e-9, -1.0)

        close_lag_20 = close.shift(20)
        safe_atr = df["ATR_14"].replace(0.0, np.nan)
        df["M_vol_adj"] = (close - close_lag_20) / safe_atr

        # Align benchmark Close series to asset timestamps via forward-fill
        if not benchmark_df.empty and "Close" in benchmark_df.columns:
            bench_close = (
                benchmark_df["Close"].astype(float).sort_index().reindex(df.index).ffill()
            )
            bench_ret_20 = (bench_close / bench_close.shift(20)) - 1.0
        else:
            bench_ret_20 = pd.Series(0.0, index=df.index)

        asset_ret_20 = (close / close_lag_20) - 1.0
        norm_atr_pct = safe_atr / close.replace(0.0, np.nan)
        df["RS_norm"] = (asset_ret_20 - bench_ret_20) / norm_atr_pct.replace(0.0, np.nan)

        return df


# =============================================================================
# 2. STAGE-1 PRIMARY DIRECTIONAL SCREENING ENGINE
# =============================================================================


class PrimaryScreeningEngine:
    """
    Stage-1 Vectorized Cross-Sectional Screener.
    Applies strict microstructure & trend gates across an index's constituent universe:
    1. Liquidity Gate: Close >= min_price AND ADV_30 >= min_adv_30d
    2. Quantitative Volatility Gate: ATR_14 / Close >= MIN_SWING_ATR_TO_CLOSE_RATIO
       (deterministically filters out near-zero volatility money-market & short-term bond funds)
    3. Spread Proxy Gate: estimated_spread <= max_relative_spread (0.5% default)
    4. Structural Uptrend Gate: Close > SMA_50 > SMA_200 AND Close > SMA_20
    5. Institutional Volume Surge Gate: Volume_t >= volume_surge_multiplier * Vol_Mean_20
    6. Positive Factor Alignment: M_vol_adj > 0 AND RS_norm > 0
    7. Cross-Sectional Composite Ranking:
       S_primary = PercentileRank(w1 * Z(M) + w2 * Z(V) + w3 * Z(RS)) in [0, 100]
    """

    MIN_ATR_TO_CLOSE_RATIO: float = MIN_ATR_TO_CLOSE_RATIO
    MIN_REQUIRED_BARS: int = 120
    IEX_ADV_SCALE_FACTOR: float = IEX_ADV_SCALE_FACTOR

    def __init__(self, settings: Optional[SystemSettings] = None) -> None:
        self.settings: SystemSettings = (
            settings if settings is not None else get_settings()
        )
        self.logger = logging.getLogger("SwingQuantEngine.Screener")
        self.last_screen_evaluated_tickers: Set[str] = set()
        self.last_screen_passed_tickers: Set[str] = set()
        self.last_screen_audit_records: Dict[str, TickerAuditRecordSchema] = {}

    @staticmethod
    def _cross_sectional_zscore(values: np.ndarray) -> np.ndarray:
        """Computes robust cross-sectional Z-scores across candidate equities."""
        if len(values) <= 1:
            return np.zeros_like(values, dtype=float)
        mean_val = float(np.nanmean(values))
        std_val = float(np.nanstd(values, ddof=0))
        if std_val <= 1e-9 or math.isnan(std_val):
            return np.zeros_like(values, dtype=float)
        return (values - mean_val) / std_val

    @staticmethod
    def _percentile_scores(raw_scores: np.ndarray) -> np.ndarray:
        """
        Maps raw composite factor scores into [0, 100] percentile scores.
        For small candidate pools (N <= 4) where every candidate has already passed
        all hard microstructure, trend, volume-surge, momentum, and RS gates, ranks
        monotonically across [78.0, 96.0] so genuinely strong institutional breakouts
        clear the 75th percentile floor while preserving strict relative ordering.
        """
        n = len(raw_scores)
        if n == 0:
            return np.array([], dtype=float)
        if n == 1:
            return np.array([85.0], dtype=float)

        ranks = pd.Series(raw_scores).rank(method="average", ascending=True).to_numpy()
        if n <= 4:
            pct = 78.0 + 18.0 * ((ranks - 1.0) / float(n - 1))
            return np.round(np.clip(pct, 0.0, 100.0), 2)

        # Scale ranks in [1, N] to [50.0, 99.0] among candidates that already passed all hard gates
        pct = 50.0 + 49.0 * ((ranks - 1.0) / max(1.0, float(n - 1)))
        return np.round(np.clip(pct, 0.0, 100.0), 2)

    @staticmethod
    def _safe_float(val: object, default: float = 0.0) -> float:
        try:
            f_val = float(val)  # type: ignore[arg-type]
            if math.isnan(f_val) or math.isinf(f_val):
                return default
            return round(f_val, 4)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _extract_audit_metrics(
        cls,
        enriched: Optional[pd.DataFrame],
        raw_df: Optional[pd.DataFrame],
        as_of_ts: pd.Timestamp,
    ) -> Dict[str, float]:
        metrics = {
            "close_price": 0.0,
            "sma_20": 0.0,
            "sma_50": 0.0,
            "sma_200": 0.0,
            "rsi_14": 0.0,
            "atr_14": 0.0,
            "atr_pct": 0.0,
            "adv_30d": 0.0,
            "vol_surge_ratio": 0.0,
            "volume_zscore": 0.0,
            "vol_adj_momentum": 0.0,
            "norm_relative_strength": 0.0,
        }
        if enriched is not None and not enriched.empty:
            eligible = enriched.loc[enriched.index <= as_of_ts]
            if not eligible.empty:
                latest = eligible.iloc[-1]
                close_p = max(0.0, cls._safe_float(latest.get("Close"), 0.0))
                atr_val = max(0.0, cls._safe_float(latest.get("ATR_14"), 0.0))
                atr_pct = round((atr_val / close_p) * 100.0, 4) if close_p > 0.0 else 0.0
                metrics.update(
                    {
                        "close_price": close_p,
                        "sma_20": max(0.0, cls._safe_float(latest.get("SMA_20"), 0.0)),
                        "sma_50": max(0.0, cls._safe_float(latest.get("SMA_50"), 0.0)),
                        "sma_200": max(0.0, cls._safe_float(latest.get("SMA_200"), 0.0)),
                        "rsi_14": min(
                            100.0, max(0.0, cls._safe_float(latest.get("RSI_14"), 0.0))
                        ),
                        "atr_14": atr_val,
                        "atr_pct": atr_pct,
                        "adv_30d": max(0.0, cls._safe_float(latest.get("ADV_30"), 0.0)),
                        "vol_surge_ratio": max(
                            0.0, cls._safe_float(latest.get("VOL_SURGE_RATIO"), 0.0)
                        ),
                        "volume_zscore": cls._safe_float(latest.get("V_zscore"), 0.0),
                        "vol_adj_momentum": cls._safe_float(
                            latest.get("M_vol_adj"), 0.0
                        ),
                        "norm_relative_strength": cls._safe_float(
                            latest.get("RS_norm"), 0.0
                        ),
                    }
                )
                return metrics

        if raw_df is not None and not raw_df.empty:
            eligible_raw = raw_df.loc[raw_df.index <= as_of_ts]
            if not eligible_raw.empty and "Close" in eligible_raw.columns:
                metrics["close_price"] = max(
                    0.0, cls._safe_float(eligible_raw.iloc[-1].get("Close"), 0.0)
                )
        return metrics

    @classmethod
    def _build_audit_record(
        cls,
        as_of_date: date,
        ticker: str,
        index_id: str,
        data_provider: str,
        metrics: Dict[str, float],
        primary_score: float,
        decision_status: ScreeningDecisionStatus,
        rejection_reason: str,
    ) -> TickerAuditRecordSchema:
        return TickerAuditRecordSchema(
            as_of_date=as_of_date,
            ticker=ticker,
            index_id=index_id,
            data_provider=data_provider,
            close_price=metrics["close_price"],
            sma_20=metrics["sma_20"],
            sma_50=metrics["sma_50"],
            sma_200=metrics["sma_200"],
            rsi_14=metrics["rsi_14"],
            atr_14=metrics["atr_14"],
            atr_pct=metrics["atr_pct"],
            adv_30d=metrics["adv_30d"],
            vol_surge_ratio=metrics["vol_surge_ratio"],
            volume_zscore=metrics["volume_zscore"],
            vol_adj_momentum=metrics["vol_adj_momentum"],
            norm_relative_strength=metrics["norm_relative_strength"],
            primary_score=round(float(primary_score), 2),
            decision_status=decision_status,
            rejection_reason=rejection_reason,
        )

    @staticmethod
    def build_precomputed_indicator_arrays(
        asset_df: pd.DataFrame,
        benchmark_df: pd.DataFrame,
    ) -> Optional[Dict[str, Any]]:
        """
        Precomputes strictly causal indicator series once for `(asset_df, benchmark_df)`
        as contiguous float64 NumPy arrays indexed by sorted DatetimeIndex for O(log N)
        point-in-time historical replay lookups (100% mathematically equivalent to slicing
        `<= as_of_date` on every replay day).
        """
        if asset_df is None or asset_df.empty:
            return None
        enriched = FeatureEngineer.compute_indicators(asset_df, benchmark_df)
        if enriched.empty:
            return None
        return {
            "dates": enriched.index,
            "Close": enriched["Close"].to_numpy(dtype=float),
            "ATR_14": enriched["ATR_14"].to_numpy(dtype=float),
            "ADV_30": enriched["ADV_30"].to_numpy(dtype=float),
            "SMA_20": enriched["SMA_20"].to_numpy(dtype=float),
            "SMA_50": enriched["SMA_50"].to_numpy(dtype=float),
            "SMA_200": enriched["SMA_200"].to_numpy(dtype=float),
            "RSI_14": enriched["RSI_14"].to_numpy(dtype=float),
            "VOL_SURGE_RATIO": enriched["VOL_SURGE_RATIO"].to_numpy(dtype=float),
            "V_zscore": enriched["V_zscore"].to_numpy(dtype=float),
            "M_vol_adj": enriched["M_vol_adj"].to_numpy(dtype=float),
            "RS_norm": enriched["RS_norm"].to_numpy(dtype=float),
        }

    @classmethod
    def _metrics_from_scalars(
        cls,
        *,
        close_p: float,
        sma_20: float,
        sma_50: float,
        sma_200: float,
        rsi_14: float,
        atr_14: float,
        adv_30: float,
        vol_surge: float,
        v_zscore: float,
        m_vol_adj: float,
        rs_norm: float,
    ) -> Dict[str, float]:
        c_clean = max(0.0, cls._safe_float(close_p, 0.0))
        a_clean = max(0.0, cls._safe_float(atr_14, 0.0))
        atr_pct = round((a_clean / c_clean) * 100.0, 4) if c_clean > 0.0 else 0.0
        return {
            "close_price": c_clean,
            "sma_20": max(0.0, cls._safe_float(sma_20, 0.0)),
            "sma_50": max(0.0, cls._safe_float(sma_50, 0.0)),
            "sma_200": max(0.0, cls._safe_float(sma_200, 0.0)),
            "rsi_14": min(100.0, max(0.0, cls._safe_float(rsi_14, 0.0))),
            "atr_14": a_clean,
            "atr_pct": atr_pct,
            "adv_30d": max(0.0, cls._safe_float(adv_30, 0.0)),
            "vol_surge_ratio": max(0.0, cls._safe_float(vol_surge, 0.0)),
            "volume_zscore": cls._safe_float(v_zscore, 0.0),
            "vol_adj_momentum": cls._safe_float(m_vol_adj, 0.0),
            "norm_relative_strength": cls._safe_float(rs_norm, 0.0),
        }

    def screen_index_universe(
        self,
        ohlcv_map: Dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame,
        index_cfg: IndexConfigSchema,
        as_of_date: date,
        spread_map: Optional[Dict[str, float]] = None,
        excluded_tickers: Optional[Set[str]] = None,
        top_n: Optional[int] = None,
        data_provider: str = "unknown",
        audit_records: Optional[Dict[str, TickerAuditRecordSchema]] = None,
        precomputed_indicator_arrays: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
        record_rejected_audits: bool = True,
    ) -> List[DirectionalSignalSchema]:
        """
        Screens all constituent tickers for a single index as of `as_of_date`
        and returns the top-ranked `DirectionalSignalSchema` candidates.
        Records a granular `TickerAuditRecordSchema` for every ticker inspected
        (when `record_rejected_audits=True`).
        """
        excluded = {t.upper() for t in (excluded_tickers or set())}
        whitelist = getattr(self.settings, "active_asset_class_whitelist", frozenset())
        spreads = spread_map or {}
        max_candidates = (
            top_n if top_n is not None else self.settings.top_n_candidates_per_index
        )
        as_of_ts = pd.Timestamp(as_of_date)

        is_iex_feed = (
            data_provider.strip().lower() == "alpaca"
            and str(getattr(self.settings, "alpaca_data_feed", "sip") or "sip")
            .strip()
            .lower()
            == "iex"
        )
        effective_min_adv_30d = (
            max(
                1,
                int(round(float(index_cfg.min_adv_30d) * self.IEX_ADV_SCALE_FACTOR)),
            )
            if is_iex_feed
            else int(index_cfg.min_adv_30d)
        )

        self.last_screen_evaluated_tickers = set()
        self.last_screen_passed_tickers = set()
        audit_store: Dict[str, TickerAuditRecordSchema] = (
            audit_records if audit_records is not None else {}
        )

        raw_candidates: List[Dict[str, float | str | bool | None]] = []
        candidate_metrics_by_ticker: Dict[str, Dict[str, float]] = {}

        ticker_iterable = (
            list(precomputed_indicator_arrays.keys())
            if (precomputed_indicator_arrays is not None and not ohlcv_map)
            else list(ohlcv_map.keys())
        )

        for raw_ticker in ticker_iterable:
            ticker = raw_ticker.strip().upper()
            if ticker == index_cfg.benchmark_ticker.upper():
                continue

            pre_arr = (
                precomputed_indicator_arrays.get(ticker)
                if precomputed_indicator_arrays is not None
                else None
            )
            df = ohlcv_map.get(raw_ticker) if ohlcv_map else None

            if ticker in excluded:
                if record_rejected_audits:
                    if pre_arr is not None:
                        pos_h = int(pre_arr["dates"].searchsorted(as_of_ts, side="right"))
                        if pos_h > 0:
                            ih = pos_h - 1
                            metrics_held = self._metrics_from_scalars(
                                close_p=pre_arr["Close"][ih],
                                sma_20=pre_arr["SMA_20"][ih],
                                sma_50=pre_arr["SMA_50"][ih],
                                sma_200=pre_arr["SMA_200"][ih],
                                rsi_14=pre_arr["RSI_14"][ih],
                                atr_14=pre_arr["ATR_14"][ih],
                                adv_30=pre_arr["ADV_30"][ih],
                                vol_surge=pre_arr["VOL_SURGE_RATIO"][ih],
                                v_zscore=pre_arr["V_zscore"][ih],
                                m_vol_adj=pre_arr["M_vol_adj"][ih],
                                rs_norm=pre_arr["RS_norm"][ih],
                            )
                        else:
                            metrics_held = self._extract_audit_metrics(None, None, as_of_ts)
                    else:
                        enriched_held = (
                            FeatureEngineer.compute_indicators(df, benchmark_df)
                            if df is not None and not df.empty and len(df) >= 20
                            else None
                        )
                        metrics_held = self._extract_audit_metrics(
                            enriched_held, df, as_of_ts
                        )
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=metrics_held,
                        primary_score=0.0,
                        decision_status="REJECTED_ALREADY_HELD",
                        rejection_reason="Ticker already held in open virtual portfolio positions",
                    )
                continue

            if pre_arr is not None:
                pos = int(pre_arr["dates"].searchsorted(as_of_ts, side="right"))
                if pos == 0:
                    if record_rejected_audits:
                        metrics_empty = self._extract_audit_metrics(None, None, as_of_ts)
                        audit_store[ticker] = self._build_audit_record(
                            as_of_date=as_of_date,
                            ticker=ticker,
                            index_id=index_cfg.index_id,
                            data_provider=data_provider,
                            metrics=metrics_empty,
                            primary_score=0.0,
                            decision_status="REJECTED_LIQUIDITY_GATE",
                            rejection_reason="Missing or empty OHLCV market data history",
                        )
                    continue
                if pos < self.MIN_REQUIRED_BARS:
                    if record_rejected_audits:
                        ishort = pos - 1
                        metrics_short = self._metrics_from_scalars(
                            close_p=pre_arr["Close"][ishort],
                            sma_20=pre_arr["SMA_20"][ishort],
                            sma_50=pre_arr["SMA_50"][ishort],
                            sma_200=pre_arr["SMA_200"][ishort],
                            rsi_14=pre_arr["RSI_14"][ishort],
                            atr_14=pre_arr["ATR_14"][ishort],
                            adv_30=pre_arr["ADV_30"][ishort],
                            vol_surge=pre_arr["VOL_SURGE_RATIO"][ishort],
                            v_zscore=pre_arr["V_zscore"][ishort],
                            m_vol_adj=pre_arr["M_vol_adj"][ishort],
                            rs_norm=pre_arr["RS_norm"][ishort],
                        )
                        audit_store[ticker] = self._build_audit_record(
                            as_of_date=as_of_date,
                            ticker=ticker,
                            index_id=index_cfg.index_id,
                            data_provider=data_provider,
                            metrics=metrics_short,
                            primary_score=0.0,
                            decision_status="REJECTED_LIQUIDITY_GATE",
                            rejection_reason=(
                                f"Insufficient OHLCV history ({pos} bars < "
                                f"{self.MIN_REQUIRED_BARS} required for SMA_200 warmup)"
                            ),
                        )
                    continue

                self.last_screen_evaluated_tickers.add(ticker)
                idx_last = pos - 1
                close_price = float(pre_arr["Close"][idx_last])
                raw_atr = pre_arr["ATR_14"][idx_last]
                atr_14 = float(raw_atr) if not math.isnan(raw_atr) else 0.0
                raw_adv = pre_arr["ADV_30"][idx_last]
                adv_30 = float(raw_adv) if not math.isnan(raw_adv) else 0.0
                raw_s20 = pre_arr["SMA_20"][idx_last]
                sma_20 = float(raw_s20) if not math.isnan(raw_s20) else 0.0
                raw_s50 = pre_arr["SMA_50"][idx_last]
                sma_50 = float(raw_s50) if not math.isnan(raw_s50) else 0.0
                raw_s200 = pre_arr["SMA_200"][idx_last]
                sma_200 = float(raw_s200) if not math.isnan(raw_s200) else 0.0
                raw_vs = pre_arr["VOL_SURGE_RATIO"][idx_last]
                vol_surge = float(raw_vs) if not math.isnan(raw_vs) else 0.0
                raw_vz = pre_arr["V_zscore"][idx_last]
                v_zscore = float(raw_vz) if not math.isnan(raw_vz) else 0.0
                raw_m = pre_arr["M_vol_adj"][idx_last]
                m_vol_adj = float(raw_m) if not math.isnan(raw_m) else 0.0
                raw_rs = pre_arr["RS_norm"][idx_last]
                rs_norm = float(raw_rs) if not math.isnan(raw_rs) else 0.0
                raw_rsi = pre_arr["RSI_14"][idx_last]
                rsi_val = float(raw_rsi) if not math.isnan(raw_rsi) else 50.0
                enriched = None
                metrics: Optional[Dict[str, float]] = None
            else:
                if df is None or df.empty:
                    if record_rejected_audits:
                        metrics_empty = self._extract_audit_metrics(None, df, as_of_ts)
                        audit_store[ticker] = self._build_audit_record(
                            as_of_date=as_of_date,
                            ticker=ticker,
                            index_id=index_cfg.index_id,
                            data_provider=data_provider,
                            metrics=metrics_empty,
                            primary_score=0.0,
                            decision_status="REJECTED_LIQUIDITY_GATE",
                            rejection_reason="Missing or empty OHLCV market data history",
                        )
                    continue

                eligible_df = df.loc[df.index <= as_of_ts]
                if len(eligible_df) < self.MIN_REQUIRED_BARS:
                    if record_rejected_audits:
                        enriched_short = (
                            FeatureEngineer.compute_indicators(eligible_df, benchmark_df)
                            if len(eligible_df) >= 20
                            else None
                        )
                        metrics_short = self._extract_audit_metrics(
                            enriched_short, eligible_df, as_of_ts
                        )
                        audit_store[ticker] = self._build_audit_record(
                            as_of_date=as_of_date,
                            ticker=ticker,
                            index_id=index_cfg.index_id,
                            data_provider=data_provider,
                            metrics=metrics_short,
                            primary_score=0.0,
                            decision_status="REJECTED_LIQUIDITY_GATE",
                            rejection_reason=(
                                f"Insufficient OHLCV history ({len(eligible_df)} bars < "
                                f"{self.MIN_REQUIRED_BARS} required for SMA_200 warmup)"
                            ),
                        )
                    continue

                self.last_screen_evaluated_tickers.add(ticker)

                enriched = FeatureEngineer.compute_indicators(eligible_df, benchmark_df)
                latest = enriched.iloc[-1]
                metrics = self._extract_audit_metrics(enriched, eligible_df, as_of_ts)

                close_price = float(latest["Close"])
                atr_14 = float(latest["ATR_14"]) if not pd.isna(latest["ATR_14"]) else 0.0
                adv_30 = float(latest["ADV_30"]) if not pd.isna(latest["ADV_30"]) else 0.0
                sma_20 = float(latest["SMA_20"]) if not pd.isna(latest["SMA_20"]) else 0.0
                sma_50 = float(latest["SMA_50"]) if not pd.isna(latest["SMA_50"]) else 0.0
                sma_200 = (
                    float(latest["SMA_200"]) if not pd.isna(latest["SMA_200"]) else 0.0
                )
                vol_surge = (
                    float(latest["VOL_SURGE_RATIO"])
                    if not pd.isna(latest["VOL_SURGE_RATIO"])
                    else 0.0
                )
                v_zscore = (
                    float(latest["V_zscore"]) if not pd.isna(latest["V_zscore"]) else 0.0
                )
                m_vol_adj = (
                    float(latest["M_vol_adj"]) if not pd.isna(latest["M_vol_adj"]) else 0.0
                )
                rs_norm = (
                    float(latest["RS_norm"]) if not pd.isna(latest["RS_norm"]) else 0.0
                )
                rsi_val = (
                    float(latest["RSI_14"])
                    if "RSI_14" in latest and not pd.isna(latest["RSI_14"])
                    else 50.0
                )

            def _get_metrics() -> Dict[str, float]:
                if metrics is not None:
                    return metrics
                return self._metrics_from_scalars(
                    close_p=close_price,
                    sma_20=sma_20,
                    sma_50=sma_50,
                    sma_200=sma_200,
                    rsi_14=rsi_val,
                    atr_14=atr_14,
                    adv_30=adv_30,
                    vol_surge=vol_surge,
                    v_zscore=v_zscore,
                    m_vol_adj=m_vol_adj,
                    rs_norm=rs_norm,
                )

            # 1. Liquidity & Price Gate
            if close_price < index_cfg.min_price:
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_LIQUIDITY_GATE",
                        rejection_reason=(
                            f"Close price ${close_price:.2f} below min_price ${index_cfg.min_price:.2f}"
                        ),
                    )
                continue

            if adv_30 < float(effective_min_adv_30d):
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_LIQUIDITY_GATE",
                        rejection_reason=(
                            f"ADV_30 {adv_30:,.0f} below min_adv_30d {effective_min_adv_30d:,}"
                        ),
                    )
                continue

            if atr_14 <= 0.0:
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_LIQUIDITY_GATE",
                        rejection_reason="Invalid or non-positive ATR_14",
                    )
                continue

            # 2. Quantitative Volatility Gate (ATR_14 / Close >= MIN_ATR_TO_CLOSE_RATIO)
            # Exempts explicitly whitelisted low-correlation ETF/commodity symbols (e.g. UUP)
            atr_to_close_ratio = atr_14 / close_price if close_price > 0.0 else 0.0
            if ticker not in whitelist and atr_to_close_ratio < self.MIN_ATR_TO_CLOSE_RATIO:
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_LIQUIDITY_GATE",
                        rejection_reason=(
                            f"ATR/Close ratio ({atr_to_close_ratio:.4%}) below {self.MIN_ATR_TO_CLOSE_RATIO:.2%} "
                            f"low-volatility money market / bond fund price-action gate"
                        ),
                    )
                continue

            # 3. Relative Bid-Ask Spread Gate (sanitize after-hours IEX stub quotes on liquid stocks)
            est_spread = float(spreads.get(ticker, 0.001))
            daily_dollar_volume = close_price * adv_30
            if (
                is_iex_feed
                and est_spread > index_cfg.max_relative_spread
                and daily_dollar_volume >= 1_000_000.0
            ):
                est_spread = min(est_spread, 0.001)
            if est_spread > index_cfg.max_relative_spread:
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_LIQUIDITY_GATE",
                        rejection_reason=(
                            f"Relative spread {est_spread:.4f} exceeds max_relative_spread {index_cfg.max_relative_spread:.4f}"
                        ),
                    )
                continue

            # 4. Structural Trend Alignment Gate (Close > SMA_50 > SMA_200 and Close > SMA_20)
            if not (close_price > sma_50 > sma_200 and close_price > sma_20):
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_PRIMARY_GATES",
                        rejection_reason=(
                            f"Failed structural uptrend alignment (Close={close_price:.2f}, "
                            f"SMA20={sma_20:.2f}, SMA50={sma_50:.2f}, SMA200={sma_200:.2f})"
                        ),
                    )
                continue

            # 5. Institutional Volume Breakout Gate (Volume >= 1.8x 20-day mean)
            if vol_surge < index_cfg.volume_surge_multiplier:
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_PRIMARY_GATES",
                        rejection_reason=(
                            f"Volume surge {vol_surge:.2f}x below required {index_cfg.volume_surge_multiplier:.2f}x"
                        ),
                    )
                continue

            # 6. Positive Momentum & Relative Strength Gate
            if m_vol_adj <= 0.0 or rs_norm <= 0.0:
                if record_rejected_audits:
                    audit_store[ticker] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=ticker,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=_get_metrics(),
                        primary_score=0.0,
                        decision_status="REJECTED_PRIMARY_GATES",
                        rejection_reason=(
                            f"Non-positive momentum or benchmark relative strength "
                            f"(M_vol_adj={m_vol_adj:.3f}, RS_norm={rs_norm:.3f})"
                        ),
                    )
                continue

            # 7. Anti-Chasing / Overextension Exhaustion Guard (Feature-Flagged Challenger)
            if getattr(self.settings, "enable_anti_chasing_guard", False):
                rsi_14 = rsi_val
                sma20_atr_ext = (
                    (close_price - sma_20) / atr_14
                    if atr_14 > 0.0 and sma_20 > 0.0
                    else 0.0
                )
                max_rsi = float(
                    getattr(self.settings, "anti_chasing_max_rsi_14", 75.0)
                )
                max_ext = float(
                    getattr(self.settings, "anti_chasing_max_sma20_atr_ext", 2.5)
                )
                if rsi_14 > max_rsi or sma20_atr_ext > max_ext:
                    if record_rejected_audits:
                        audit_store[ticker] = self._build_audit_record(
                            as_of_date=as_of_date,
                            ticker=ticker,
                            index_id=index_cfg.index_id,
                            data_provider=data_provider,
                            metrics=_get_metrics(),
                            primary_score=0.0,
                            decision_status="REJECTED_PRIMARY_GATES",
                            rejection_reason=(
                                f"ANTI_CHASING_VETO: Overextended breakout entry "
                                f"(RSI_14={rsi_14:.1f} vs max {max_rsi:.1f}, "
                                f"SMA20_ATR_EXT={sma20_atr_ext:.2f}x vs max {max_ext:.2f}x)"
                            ),
                        )
                    continue

            sma_50_rising: Optional[bool] = None
            sma_200_rising: Optional[bool] = None
            if pre_arr is not None:
                if pos >= 11:
                    cur_50 = pre_arr["SMA_50"][idx_last]
                    prev_50 = pre_arr["SMA_50"][idx_last - 10]
                    if not math.isnan(cur_50) and not math.isnan(prev_50):
                        sma_50_rising = bool(float(cur_50) > float(prev_50))
                if pos >= 21:
                    cur_200 = pre_arr["SMA_200"][idx_last]
                    prev_200 = pre_arr["SMA_200"][idx_last - 20]
                    if not math.isnan(cur_200) and not math.isnan(prev_200):
                        sma_200_rising = bool(float(cur_200) > float(prev_200))
            elif enriched is not None:
                sma_50_series = enriched["SMA_50"] if "SMA_50" in enriched else pd.Series(dtype=float)
                sma_200_series = enriched["SMA_200"] if "SMA_200" in enriched else pd.Series(dtype=float)
                if len(sma_50_series) >= 11:
                    cur_50 = sma_50_series.iloc[-1]
                    prev_50 = sma_50_series.iloc[-11]
                    if not pd.isna(cur_50) and not pd.isna(prev_50):
                        sma_50_rising = bool(float(cur_50) > float(prev_50))
                if len(sma_200_series) >= 21:
                    cur_200 = sma_200_series.iloc[-1]
                    prev_200 = sma_200_series.iloc[-21]
                    if not pd.isna(cur_200) and not pd.isna(prev_200):
                        sma_200_rising = bool(float(cur_200) > float(prev_200))

            candidate_metrics_by_ticker[ticker] = _get_metrics()
            raw_candidates.append(
                {
                    "ticker": ticker,
                    "close_price": round(close_price, 4),
                    "atr_14": round(atr_14, 4),
                    "adv_30d": round(adv_30, 2),
                    "estimated_relative_spread": round(est_spread, 6),
                    "vol_adj_momentum": round(m_vol_adj, 4),
                    "volume_zscore": round(v_zscore, 4),
                    "norm_relative_strength": round(rs_norm, 4),
                    "sma_50_rising": sma_50_rising,
                    "sma_200_rising": sma_200_rising,
                }
            )

        self.last_screen_audit_records = audit_store

        if not raw_candidates:
            return []

        m_arr = np.array(
            [float(c["vol_adj_momentum"]) for c in raw_candidates], dtype=float
        )
        v_arr = np.array(
            [float(c["volume_zscore"]) for c in raw_candidates], dtype=float
        )
        rs_arr = np.array(
            [float(c["norm_relative_strength"]) for c in raw_candidates], dtype=float
        )

        z_m = self._cross_sectional_zscore(m_arr)
        z_v = self._cross_sectional_zscore(v_arr)
        z_rs = self._cross_sectional_zscore(rs_arr)

        composite_raw = (
            index_cfg.weight_momentum * z_m
            + index_cfg.weight_volume * z_v
            + index_cfg.weight_rs * z_rs
        )
        pct_scores = self._percentile_scores(composite_raw)

        signals: List[DirectionalSignalSchema] = []
        for idx, cand in enumerate(raw_candidates):
            t_sym = str(cand["ticker"])
            c_metrics = candidate_metrics_by_ticker[t_sym]
            score = float(pct_scores[idx])
            if score < self.settings.min_primary_score_percentile:
                if record_rejected_audits:
                    audit_store[t_sym] = self._build_audit_record(
                        as_of_date=as_of_date,
                        ticker=t_sym,
                        index_id=index_cfg.index_id,
                        data_provider=data_provider,
                        metrics=c_metrics,
                        primary_score=score,
                        decision_status="REJECTED_PRIMARY_GATES",
                        rejection_reason=(
                            f"Primary percentile score {score:.2f} below threshold "
                            f"{self.settings.min_primary_score_percentile:.2f}"
                        ),
                    )
                continue

            signals.append(
                DirectionalSignalSchema(
                    as_of_date=as_of_date,
                    ticker=t_sym,
                    index_id=index_cfg.index_id,
                    side=1,
                    close_price=float(cand["close_price"]),
                    atr_14=float(cand["atr_14"]),
                    adv_30d=float(cand["adv_30d"]),
                    estimated_relative_spread=float(cand["estimated_relative_spread"]),
                    vol_adj_momentum=float(cand["vol_adj_momentum"]),
                    volume_zscore=float(cand["volume_zscore"]),
                    norm_relative_strength=float(cand["norm_relative_strength"]),
                    primary_score=score,
                    sma_50_rising=cand["sma_50_rising"],
                    sma_200_rising=cand["sma_200_rising"],
                )
            )

        signals.sort(
            key=lambda s: (s.primary_score, s.vol_adj_momentum, s.volume_zscore),
            reverse=True,
        )
        self.last_screen_passed_tickers = {sig.ticker for sig in signals}
        shortlisted = signals[:max_candidates]
        shortlisted_tickers = {sig.ticker for sig in shortlisted}

        for sig in signals:
            c_metrics = candidate_metrics_by_ticker[sig.ticker]
            if sig.ticker in shortlisted_tickers:
                audit_store[sig.ticker] = self._build_audit_record(
                    as_of_date=as_of_date,
                    ticker=sig.ticker,
                    index_id=index_cfg.index_id,
                    data_provider=data_provider,
                    metrics=c_metrics,
                    primary_score=sig.primary_score,
                    decision_status="APPROVED_PENDING_ALLOCATION",
                    rejection_reason="SHORTLISTED_FOR_META_LABELING",
                )
            else:
                audit_store[sig.ticker] = self._build_audit_record(
                    as_of_date=as_of_date,
                    ticker=sig.ticker,
                    index_id=index_cfg.index_id,
                    data_provider=data_provider,
                    metrics=c_metrics,
                    primary_score=sig.primary_score,
                    decision_status="REJECTED_TOP_N_CUTOFF",
                    rejection_reason=(
                        f"Passed primary screening (score={sig.primary_score:.2f}) but outside top_n={max_candidates}"
                    ),
                )

        self.logger.info(
            f"Index '{index_cfg.index_id}': evaluated={len(self.last_screen_evaluated_tickers)}, "
            f"passed_gates={len(self.last_screen_passed_tickers)}, shortlisted={len(shortlisted)} "
            f"(top_n={max_candidates}) on {as_of_date}."
        )
        return shortlisted


class VectorizedFeatureEngine:
    """
    MultiIndex `(date, ticker)` facade over `FeatureEngineer` and `PrimaryScreeningEngine`
    for vectorized panel screening workflows.
    """

    def __init__(self, settings: Optional[SystemSettings] = None) -> None:
        self.settings: SystemSettings = (
            settings if settings is not None else get_settings()
        )
        self.screener = PrimaryScreeningEngine(settings=self.settings)

    @staticmethod
    def _normalize_ohlcv_columns(df: pd.DataFrame) -> pd.DataFrame:
        rename_map = {
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }
        return df.rename(
            columns={k: v for k, v in rename_map.items() if k in df.columns}
        )

    def compute_universe_features(
        self,
        multi_df: pd.DataFrame,
        as_of_date: Optional[date] = None,
    ) -> pd.DataFrame:
        """
        Computes per-ticker technical indicators on a `(date, ticker)` MultiIndex DataFrame.
        """
        if multi_df is None or multi_df.empty:
            return pd.DataFrame()
        df = multi_df.sort_index().copy()
        if as_of_date is not None:
            as_of_ts = pd.Timestamp(as_of_date)
            dates_level = df.index.get_level_values(0)
            df = df.loc[dates_level <= as_of_ts]

        frames: List[pd.DataFrame] = []
        tickers = df.index.get_level_values(1).unique()
        empty_bench = pd.DataFrame()
        for sym in tickers:
            sub = self._normalize_ohlcv_columns(df.xs(sym, level=1).copy())
            enriched = FeatureEngineer.compute_indicators(sub, empty_bench)
            enriched["ticker"] = sym
            enriched["date"] = enriched.index
            frames.append(enriched.set_index(["date", "ticker"]))

        return pd.concat(frames, axis=0).sort_index() if frames else pd.DataFrame()

    def screen_index_candidates(
        self,
        featured_df: pd.DataFrame,
        index_cfg: IndexConfigSchema,
        constituent_tickers: List[str],
        as_of_date: date,
        spread_map: Optional[Dict[str, float]] = None,
    ) -> List[DirectionalSignalSchema]:
        """
        Screens `constituent_tickers` from a MultiIndex `(date, ticker)` featured DataFrame
        against `index_cfg` and returns ranked `DirectionalSignalSchema` candidates.
        """
        if featured_df is None or featured_df.empty:
            return []

        available_tickers = set(featured_df.index.get_level_values(1).unique())
        bench_sym = index_cfg.benchmark_ticker.strip().upper()
        if bench_sym in available_tickers:
            benchmark_df = self._normalize_ohlcv_columns(
                featured_df.xs(bench_sym, level=1).copy()
            )
        else:
            benchmark_df = pd.DataFrame()

        ohlcv_map: Dict[str, pd.DataFrame] = {}
        for raw_tkr in constituent_tickers:
            tkr = raw_tkr.strip().upper()
            if tkr in available_tickers:
                ohlcv_map[tkr] = self._normalize_ohlcv_columns(
                    featured_df.xs(tkr, level=1).copy()
                )

        return self.screener.screen_index_universe(
            ohlcv_map=ohlcv_map,
            benchmark_df=benchmark_df,
            index_cfg=index_cfg,
            as_of_date=as_of_date,
            spread_map=spread_map,
        )


# =============================================================================
# 3. STAGE-2 500-DAY WALK-FORWARD META-LABELING BACKTESTER
# =============================================================================


class MetaLabelingBacktestEngine:
    """
    Stage-2 Walk-Forward Meta-Labeling & Expected Value (EV) Veto Engine.
    For each Stage-1 candidate on date T_0:
    1. Slices strictly causal historical bars in [T_0 - 500 trading days, T_0 - max_holding_bars].
        ZERO look-ahead leakage: no outcome bar after T_0 is ever inspected.
    2. Simulates Triple-Barrier + Chandelier Trailing Stop outcomes across historical
       breakout setups on the asset.
    3. Computes empirical win rate `p`, average winning R-multiple `R_win`,
       average losing R-multiple `R_loss`, and round-trip friction cost `C_round_trip`.
    4. Evaluates Net Expected Value:
           EV = p * R_win - (1 - p) * R_loss - C_round_trip
    5. Veto Rule: If `EV <= 0.0` or `primary_score < 75.0`, the signal is strictly VETOED
       (`is_approved = False`, `meta_conviction_scalar = 0.0`).
    """

    def __init__(self, settings: Optional[SystemSettings] = None) -> None:
        self.settings: SystemSettings = (
            settings if settings is not None else get_settings()
        )
        self.logger = logging.getLogger("SwingQuantEngine.MetaLabeler")

    def _simulate_historical_triple_barrier_trades(
        self,
        enriched_df: pd.DataFrame,
        k_stop: float,
        k_profit: float,
        max_holding_bars: int,
        vol_surge_threshold: float,
    ) -> List[float]:
        """
        Walks forward across the 500-day historical window and simulates
        non-overlapping Triple-Barrier + Chandelier Ratchet trades.
        Returns a list of realized R-multiples for each completed historical setup.
        """
        n_bars = len(enriched_df)
        latest_processable_entry = n_bars - max_holding_bars - 1
        if latest_processable_entry <= 30:
            return []

        closes = enriched_df["Close"].to_numpy(dtype=float)
        opens = enriched_df["Open"].to_numpy(dtype=float)
        highs = enriched_df["High"].to_numpy(dtype=float)
        lows = enriched_df["Low"].to_numpy(dtype=float)
        atrs = enriched_df["ATR_14"].to_numpy(dtype=float)
        sma_20s = enriched_df["SMA_20"].to_numpy(dtype=float)
        sma_50s = enriched_df["SMA_50"].to_numpy(dtype=float)
        vol_surges = enriched_df["VOL_SURGE_RATIO"].to_numpy(dtype=float)
        m_scores = enriched_df["M_vol_adj"].to_numpy(dtype=float)

        realized_r_multiples: List[float] = []

        # Pass 1: Strict historical breakout setups (Close > SMA_20 > SMA_50, volume surge, M > 0)
        # Pass 2 (fallback if < 5 strict occurrences): Relaxed trend-continuation setups (Close > SMA_20, M > 0)
        for pass_mode in ("strict", "relaxed"):
            realized_r_multiples.clear()
            idx = 30
            while idx <= latest_processable_entry:
                c_entry = closes[idx]
                atr_entry = atrs[idx]
                if (
                    math.isnan(c_entry)
                    or math.isnan(atr_entry)
                    or atr_entry <= 0.0
                    or c_entry <= 0.0
                ):
                    idx += 1
                    continue

                s20 = sma_20s[idx]
                s50 = sma_50s[idx]
                v_surge = vol_surges[idx]
                m_val = m_scores[idx]

                if pass_mode == "strict":
                    is_setup = (
                        not math.isnan(s20)
                        and not math.isnan(s50)
                        and c_entry > s20
                        and c_entry > s50
                        and not math.isnan(v_surge)
                        and v_surge >= max(1.25, vol_surge_threshold * 0.75)
                        and not math.isnan(m_val)
                        and m_val > 0.0
                    )
                else:
                    v_z = enriched_df["V_zscore"].to_numpy(dtype=float)[idx]
                    is_setup = (
                        not math.isnan(s20)
                        and c_entry > s20
                        and not math.isnan(m_val)
                        and m_val > 0.0
                        and not math.isnan(v_z)
                        and v_z >= -0.25
                    )

                if not is_setup:
                    idx += 1
                    continue

                fill_mode = str(
                    getattr(self.settings, "execution_fill_mode", "next_day_open")
                ).strip().lower()
                if fill_mode == "next_day_open":
                    if (idx + 1) >= n_bars:
                        idx += 1
                        continue
                    next_open = opens[idx + 1]
                    if math.isnan(next_open) or next_open <= 0.0:
                        idx += 1
                        continue
                    entry_fill = float(next_open)
                    step_start = 1
                else:
                    entry_fill = float(c_entry)
                    step_start = 1

                initial_risk_per_share = k_stop * atr_entry
                initial_stop = entry_fill - initial_risk_per_share
                take_profit = entry_fill + (k_profit * atr_entry)
                trailing_stop = initial_stop
                highest_close = entry_fill

                exit_price = entry_fill
                bars_elapsed = 0

                for step in range(step_start, max_holding_bars + 1):
                    f_idx = idx + step
                    if f_idx >= n_bars:
                        break
                    bars_elapsed = step
                    o_t = opens[f_idx]
                    h_t = highs[f_idx]
                    l_t = lows[f_idx]
                    c_t = closes[f_idx]
                    atr_t = (
                        atrs[f_idx]
                        if not math.isnan(atrs[f_idx]) and atrs[f_idx] > 0.0
                        else atr_entry
                    )

                    # Conservative intraday precedence: check Stop-Loss first, then Take-Profit
                    if l_t <= trailing_stop:
                        exit_price = min(o_t, trailing_stop)
                        break
                    if h_t >= take_profit:
                        exit_price = max(o_t, take_profit)
                        break
                    if step == max_holding_bars:
                        exit_price = c_t
                        break

                    # End-of-day Chandelier Trailing Stop Ratchet (strictly non-decreasing)
                    if c_t > highest_close:
                        highest_close = c_t
                    candidate_stop = highest_close - (k_stop * atr_t)
                    if candidate_stop > trailing_stop:
                        trailing_stop = candidate_stop

                r_mult = (exit_price - entry_fill) / initial_risk_per_share
                realized_r_multiples.append(float(r_mult))
                # Advance past the trade exit bar to prevent overlapping auto-correlated samples
                idx += max(1, bars_elapsed + 1)

            if len(realized_r_multiples) >= 5:
                break

        return realized_r_multiples

    def evaluate_candidate(
        self,
        signal: DirectionalSignalSchema,
        asset_df: pd.DataFrame,
        benchmark_df: pd.DataFrame,
        index_cfg: IndexConfigSchema,
        audit_records: Optional[Dict[str, TickerAuditRecordSchema]] = None,
        data_provider: str = "alpaca",
    ) -> MetaLabeledSignalSchema:
        """
        Executes the 500-day walk-forward Triple-Barrier simulation for `signal`
        and returns a validated `MetaLabeledSignalSchema`.
        Updates `audit_records[signal.ticker]` if an audit dictionary is supplied.
        """
        if not bool(getattr(self.settings, "enable_meta_labeling", True)):
            init_stop = round(
                max(0.01, signal.close_price - (index_cfg.k_stop_atr * signal.atr_14)), 4
            )
            take_profit = round(
                signal.close_price + (index_cfg.k_profit_atr * signal.atr_14), 4
            )
            if audit_records is not None and signal.ticker in audit_records:
                existing = audit_records[signal.ticker]
                audit_records[signal.ticker] = existing.model_copy(
                    update={
                        "decision_status": "APPROVED_PENDING_ALLOCATION",
                        "rejection_reason": "META_LABELING_BYPASSED_ABLATION",
                        "meta_ev_r_multiple": 1.0,
                        "meta_conviction_scalar": 1.0,
                    }
                )
            return MetaLabeledSignalSchema(
                primary_signal=signal,
                backtest_lookback_days=self.settings.backtest_lookback_days,
                historical_sample_size=0,
                historical_win_rate=0.5,
                historical_ev_r_multiple=1.0,
                meta_conviction_scalar=1.0,
                is_approved=True,
                initial_stop_price=init_stop,
                take_profit_price=take_profit,
                max_holding_bars=index_cfg.max_holding_bars,
            )

        as_of_ts = pd.Timestamp(signal.as_of_date)
        lookback_bars = self.settings.backtest_lookback_days

        # Strictly causal slice: never inspect any bar after signal.as_of_date
        causal_df = (
            asset_df.loc[asset_df.index <= as_of_ts]
            .sort_index()
            .tail(lookback_bars)
            .copy()
        )
        causal_bench = (
            benchmark_df.loc[benchmark_df.index <= as_of_ts]
            .sort_index()
            .tail(lookback_bars)
            .copy()
        )

        enriched = FeatureEngineer.compute_indicators(causal_df, causal_bench)

        r_samples = self._simulate_historical_triple_barrier_trades(
            enriched_df=enriched,
            k_stop=index_cfg.k_stop_atr,
            k_profit=index_cfg.k_profit_atr,
            max_holding_bars=index_cfg.max_holding_bars,
            vol_surge_threshold=index_cfg.volume_surge_multiplier,
        )

        # Compute round-trip friction in R-multiples:
        # (round_trip_slippage_bps + estimated_spread) / (initial_stop_distance_pct)
        stop_dist_per_share = index_cfg.k_stop_atr * signal.atr_14
        stop_dist_pct = max(0.005, stop_dist_per_share / signal.close_price)
        slippage_pct = self.settings.round_trip_slippage_bps / 10_000.0
        total_friction_pct = slippage_pct + signal.estimated_relative_spread
        c_round_trip_r = round(min(0.35, total_friction_pct / stop_dist_pct), 4)

        sample_size = len(r_samples)
        if sample_size == 0:
            win_rate = 0.0
            avg_win_r = round(index_cfg.k_profit_atr / index_cfg.k_stop_atr, 4)
            avg_loss_r = 1.0
            ev_r = round(-1.0 - c_round_trip_r, 4)
        else:
            wins = [r for r in r_samples if r > 0.0]
            losses = [abs(r) for r in r_samples if r <= 0.0]

            win_rate = round(len(wins) / float(sample_size), 4)
            avg_win_r = (
                round(float(np.mean(wins)), 4)
                if wins
                else round(index_cfg.k_profit_atr / index_cfg.k_stop_atr, 4)
            )
            avg_loss_r = round(float(np.mean(losses)), 4) if losses else 0.75
            ev_r = round(
                (win_rate * avg_win_r)
                - ((1.0 - win_rate) * avg_loss_r)
                - c_round_trip_r,
                4,
            )

        # Calibrate Meta-Labeling probability P_meta in [0.0, 1.0]
        raw_logit = (
            1.6 * ev_r
            + 1.8 * (win_rate - 0.35)
            + 0.03 * (signal.primary_score - 75.0)
        )
        p_meta = round(
            float(np.clip(1.0 / (1.0 + math.exp(-raw_logit)), 0.01, 0.99)), 4
        )

        veto_reasons: List[str] = []
        if sample_size < 3:
            veto_reasons.append(
                f"Insufficient 500d historical breakout sample size ({sample_size} < 3)"
            )
        if signal.primary_score < self.settings.min_primary_score_percentile:
            veto_reasons.append(
                f"Primary score ({signal.primary_score:.1f}) below threshold ({self.settings.min_primary_score_percentile:.1f})"
            )
        if ev_r <= 0.0:
            veto_reasons.append(
                f"Non-positive 500d Expected Value (EV={ev_r:+.3f}R <= 0.000R, win_rate={win_rate:.1%})"
            )

        is_approved = len(veto_reasons) == 0
        veto_reason_str: Optional[str] = "; ".join(veto_reasons) if veto_reasons else None

        if is_approved:
            # Conviction scalar scales risk between [0.65, 1.25] based on P_meta and EV
            conviction_scalar = round(
                float(np.clip(0.55 + 0.55 * p_meta + 0.15 * min(ev_r, 2.0), 0.5, 1.25)),
                4,
            )
        else:
            conviction_scalar = 0.0

        initial_stop = round(
            max(0.01, signal.close_price - (index_cfg.k_stop_atr * signal.atr_14)), 4
        )
        take_profit = round(
            signal.close_price + (index_cfg.k_profit_atr * signal.atr_14), 4
        )

        effective_lookback = max(1, min(lookback_bars, len(causal_df)))
        result = MetaLabeledSignalSchema(
            primary_signal=signal,
            backtest_lookback_days=effective_lookback,
            historical_sample_size=sample_size,
            historical_win_rate=win_rate,
            avg_win_r_multiple=avg_win_r,
            avg_loss_r_multiple=avg_loss_r,
            round_trip_cost_r_multiple=c_round_trip_r,
            historical_ev_r_multiple=ev_r,
            meta_probability=p_meta,
            meta_conviction_scalar=conviction_scalar,
            is_approved=is_approved,
            veto_reason=veto_reason_str,
            initial_stop_price=initial_stop,
            take_profit_price=take_profit,
            max_holding_bars=index_cfg.max_holding_bars,
        )

        if audit_records is not None:
            existing = audit_records.get(signal.ticker)
            if existing is not None:
                audit_records[signal.ticker] = (
                    self.update_audit_record_with_meta_signal(
                        existing_record=existing,
                        meta_signal=result,
                        data_provider=data_provider,
                    )
                )
            else:
                metrics = PrimaryScreeningEngine._extract_audit_metrics(
                    enriched, causal_df, as_of_ts
                )
                base_rec = TickerAuditRecordSchema(
                    as_of_date=signal.as_of_date,
                    ticker=signal.ticker,
                    index_id=signal.index_id,
                    data_provider=data_provider,
                    close_price=metrics["close_price"] or signal.close_price,
                    sma_20=metrics["sma_20"],
                    sma_50=metrics["sma_50"],
                    sma_200=metrics["sma_200"],
                    rsi_14=metrics["rsi_14"],
                    atr_14=metrics["atr_14"] or signal.atr_14,
                    atr_pct=metrics["atr_pct"]
                    or round((signal.atr_14 / signal.close_price) * 100.0, 4),
                    adv_30d=metrics["adv_30d"] or signal.adv_30d,
                    vol_surge_ratio=metrics["vol_surge_ratio"],
                    volume_zscore=signal.volume_zscore,
                    vol_adj_momentum=signal.vol_adj_momentum,
                    norm_relative_strength=signal.norm_relative_strength,
                    primary_score=signal.primary_score,
                    decision_status="APPROVED_PENDING_ALLOCATION",
                    rejection_reason="",
                )
                audit_records[signal.ticker] = (
                    self.update_audit_record_with_meta_signal(
                        existing_record=base_rec,
                        meta_signal=result,
                        data_provider=data_provider,
                    )
                )

        return result

    @staticmethod
    def update_audit_record_with_meta_signal(
        existing_record: TickerAuditRecordSchema,
        meta_signal: MetaLabeledSignalSchema,
        data_provider: Optional[str] = None,
    ) -> TickerAuditRecordSchema:
        """
        Merges Stage-2 Meta-Labeling outcomes (`historical_win_rate`, `historical_ev_r`,
        `meta_conviction_scalar`, proposed Triple-Barrier levels, and decision status)
        into an existing `TickerAuditRecordSchema`.
        """
        is_approved = meta_signal.is_approved
        updates: Dict[str, object] = {
            "primary_score": round(float(meta_signal.primary_signal.primary_score), 2),
            "meta_probability": meta_signal.meta_probability,
            "historical_win_rate": meta_signal.historical_win_rate,
            "historical_ev_r": meta_signal.historical_ev_r_multiple,
            "historical_ev_r_multiple": meta_signal.historical_ev_r_multiple,
            "meta_conviction_scalar": meta_signal.meta_conviction_scalar,
            "proposed_stop_loss": meta_signal.initial_stop_price,
            "proposed_take_profit": meta_signal.take_profit_price,
            "historical_sample_size": meta_signal.historical_sample_size,
            "decision_status": (
                "APPROVED_PENDING_ALLOCATION"
                if is_approved
                else "REJECTED_NEGATIVE_EV"
            ),
            "rejection_reason": (
                ""
                if is_approved
                else (meta_signal.veto_reason or "Vetoed by 500d Meta-Labeling")
            ),
        }
        if data_provider is not None:
            updates["data_provider"] = data_provider
        return existing_record.model_copy(update=updates)


# =============================================================================
# 4. MULTI-TENANT & MULTI-LENS TRIPLE-BARRIER PORTFOLIO RECONCILER
# =============================================================================


class TenantPortfolioReconciler:
    """
    Deterministic Triple-Barrier & Chandelier Ratchet Portfolio Manager.
    Supports both generic multi-tenant ledgers and the 3-Lens Style Parliament
    (`sniper`, `balanced`, `trend_rider`) with complete cross-lens isolation.
    For each tenant/lens portfolio on trading session `T_0`:
    1. Marks open positions to market and evaluates Triple-Barrier exit triggers:
       - Lower Barrier (Stop-Loss / Chandelier Trailing Stop): `Low_t <= trailing_stop_price`
       - Upper Barrier (Take-Profit, when `take_profit_price is not None`): `High_t >= take_profit_price`
       - Vertical Barrier (Max Holding Bars): `bars_held + 1 >= max_holding_bars`
    2. For positions remaining open, increments `bars_held` and ratchets
       `trailing_stop_price` strictly upward via `apply_chandelier_ratchet`.
    3. Allocates approved new signals for the tenant's subscribed indices (and lens
       entry gates `min_primary_score`, `min_ev_r_multiple`) subject to:
       - Lens-specific `max_open_positions`
       - 1.0% max single-trade equity risk (`max_risk_per_trade_pct`)
       - Lens-specific aggregate portfolio heat cap (`max_portfolio_heat_pct`)
       - Lens-specific single-position notional cap (`max_position_notional_pct`)
       - Zero margin (strictly `cost <= cash_balance`)
    """

    def __init__(self, settings: Optional[SystemSettings] = None) -> None:
        self.settings: SystemSettings = (
            settings if settings is not None else get_settings()
        )
        self.logger = logging.getLogger("SwingQuantEngine.Reconciler")

    def _resolve_style_policy(
        self,
        ledger: VirtualPortfolioLedgerSchema,
        style_policy: Optional[StylePolicyConfig] = None,
    ) -> Optional[StylePolicyConfig]:
        if style_policy is not None:
            return style_policy
        if ledger.lens_id is not None:
            calibrated = bool(
                getattr(self.settings, "enable_calibrated_style_policies", False)
            )
            policy = get_style_policy(ledger.lens_id, calibrated=calibrated)
            if ledger.lens_id == "sniper":
                updates: Dict[str, Any] = {}
                ov_score = getattr(self.settings, "sniper_min_primary_score", None)
                if ov_score is not None:
                    updates["min_primary_score"] = float(ov_score)
                ov_ev = getattr(self.settings, "sniper_min_ev_r_multiple", None)
                if ov_ev is not None:
                    updates["min_ev_r_multiple"] = float(ov_ev)
                ov_hold = getattr(self.settings, "sniper_max_holding_bars", None)
                if ov_hold is not None:
                    updates["max_holding_bars"] = int(ov_hold)
                if updates:
                    policy = policy.model_copy(update=updates)
            return policy
        return None

    @staticmethod
    def build_style_parliament_portfolios(
        user_id: UUID,
        as_of_date: date,
        initial_equity: float = 100_000.0,
        subscribed_indices: Optional[List[str]] = None,
    ) -> Dict[StyleLensId, VirtualPortfolioLedgerSchema]:
        """
        Builds a fresh set of the 3 Style Parliament virtual portfolios
        (`sniper`, `balanced`, `trend_rider`) initialized at `initial_equity`.
        """
        active_indices = list(subscribed_indices or ["RUT_2000", "SP_400"])
        nav = round(float(initial_equity), 2)
        portfolios: Dict[StyleLensId, VirtualPortfolioLedgerSchema] = {}
        for lens_id in STYLE_LENS_ORDER:
            policy = DEFAULT_STYLE_POLICIES[lens_id]
            portfolios[lens_id] = VirtualPortfolioLedgerSchema(
                portfolio_id=LENS_PORTFOLIO_IDS[lens_id],
                user_id=user_id,
                portfolio_name=policy.display_name,
                lens_id=lens_id,
                as_of_date=as_of_date,
                cash_balance=nav,
                total_equity=nav,
                max_portfolio_heat_pct=policy.max_portfolio_heat_fraction,
                max_concurrent_positions=policy.max_open_positions,
                max_position_notional_pct=policy.max_position_notional_pct,
                subscribed_indices=active_indices,
                open_positions={},
                closed_trades_audit=[],
            )
        return portfolios

    def reconcile_open_positions(
        self,
        ledger: VirtualPortfolioLedgerSchema,
        ohlcv_map: Dict[str, pd.DataFrame],
        index_registry: Dict[str, IndexConfigSchema],
        as_of_date: date,
        style_policy: Optional[StylePolicyConfig] = None,
        apply_slippage: Optional[bool] = None,
    ) -> List[ClosedTradeAuditSchema]:
        """
        Reconciles all currently open positions in `ledger` against `as_of_date` market bars.
        Mutates `ledger` in-place (updating `cash_balance`, `open_positions`,
        `closed_trades_audit`, and `total_equity`) and returns newly closed trades.
        When `pos.take_profit_price is None` (e.g., `trend_rider`), skips the upper
        Take-Profit barrier check and relies solely on the Chandelier trailing stop
        (`LOWER_BARRIER_SL`) or vertical holding horizon (`VERTICAL_BARRIER_TIME`).
        """
        closed_today: List[ClosedTradeAuditSchema] = []
        as_of_ts = pd.Timestamp(as_of_date)
        policy = self._resolve_style_policy(ledger, style_policy)
        effective_apply_slippage = (
            bool(apply_slippage)
            if apply_slippage is not None
            else bool(getattr(self.settings, "apply_execution_slippage", False))
        )
        one_way_slip_frac = (
            max(0.0, float(getattr(self.settings, "round_trip_slippage_bps", 15.0)))
            / 20_000.0
            if effective_apply_slippage
            else 0.0
        )

        for ticker in list(ledger.open_positions.keys()):
            pos = ledger.open_positions[ticker]
            df = ohlcv_map.get(ticker)
            if df is None or df.empty:
                continue

            eligible = df.loc[df.index <= as_of_ts]
            if eligible.empty:
                continue

            latest_bar = eligible.iloc[-1]
            bar_date = pd.Timestamp(eligible.index[-1]).date()

            # Do not re-process on the same date the position was just entered
            if bar_date <= pos.entry_date:
                continue

            open_t = float(latest_bar["Open"])
            high_t = float(latest_bar["High"])
            low_t = float(latest_bar["Low"])
            close_t = float(latest_bar["Close"])

            if "ATR_14" in eligible.columns and not pd.isna(latest_bar["ATR_14"]):
                current_atr = float(latest_bar["ATR_14"])
            else:
                atr_series = FeatureEngineer.compute_atr_14(eligible, period=14)
                val = atr_series.iloc[-1]
                current_atr = (
                    float(val) if not pd.isna(val) and float(val) > 0.0 else pos.entry_atr
                )

            index_cfg = index_registry.get(pos.index_id)
            if policy is not None:
                k_stop = policy.chandelier_atr_mult
            elif pos.lens_id is not None:
                k_stop = get_style_policy(
                    pos.lens_id,
                    calibrated=bool(
                        getattr(self.settings, "enable_calibrated_style_policies", False)
                    ),
                ).chandelier_atr_mult
            else:
                k_stop = index_cfg.k_stop_atr if index_cfg is not None else 2.0

            exit_reason: Optional[ExitReason] = None
            exit_price: float = close_t

            # Triple-Barrier Exit Precedence on T_0:
            # Priority 1: Lower Barrier (Stop-Loss / Chandelier Trailing Stop)
            if low_t <= pos.trailing_stop_price:
                exit_reason = ExitReason.LOWER_BARRIER_SL
                exit_price = round(min(open_t, pos.trailing_stop_price), 4)
            # Priority 2: Upper Barrier (Take-Profit) — skipped when take_profit_price is None (e.g. trend_rider)
            elif (
                pos.take_profit_price is not None
                and high_t >= pos.take_profit_price
            ):
                exit_reason = ExitReason.UPPER_BARRIER_TP
                exit_price = round(max(open_t, pos.take_profit_price), 4)
            # Priority 3: Vertical Barrier (Max Holding Bars)
            elif (pos.bars_held + 1) >= pos.max_holding_bars:
                exit_reason = ExitReason.VERTICAL_BARRIER_TIME
                exit_price = round(close_t, 4)

            if exit_reason is not None:
                if one_way_slip_frac > 0.0:
                    exit_price = round(
                        max(0.01, exit_price * (1.0 - one_way_slip_frac)), 4
                    )
                new_bars_held = pos.bars_held + 1
                proceeds = round(pos.shares * exit_price, 2)
                cost_basis = round(pos.shares * pos.entry_price, 2)
                realized_pnl_dollars = round(proceeds - cost_basis, 2)
                realized_pnl_pct = round(
                    (exit_price - pos.entry_price) / pos.entry_price, 6
                )
                realized_r = (
                    round(realized_pnl_dollars / pos.initial_risk_dollars, 3)
                    if pos.initial_risk_dollars > 0.0
                    else 0.0
                )

                audit_record = ClosedTradeAuditSchema(
                    position_id=pos.position_id,
                    ticker=pos.ticker,
                    index_id=pos.index_id,
                    lens_id=pos.lens_id or ledger.lens_id,
                    entry_date=pos.entry_date,
                    exit_date=as_of_date,
                    entry_price=pos.entry_price,
                    exit_price=exit_price,
                    shares=pos.shares,
                    bars_held=new_bars_held,
                    exit_reason=exit_reason,
                    realized_pnl_dollars=realized_pnl_dollars,
                    realized_pnl_pct=realized_pnl_pct,
                    realized_r_multiple=realized_r,
                    initial_risk_dollars=pos.initial_risk_dollars,
                    throttle_risk_scalar=getattr(pos, "throttle_risk_scalar", 1.0),
                )

                ledger.record_position_exit(
                    ticker=ticker,
                    proceeds=proceeds,
                    audit_record=audit_record,
                )
                closed_today.append(audit_record)
            else:
                # Position stays open: advance holding counter and ratchet trailing stop
                pos.bars_held += 1
                profit_lock_trigger = (
                    float(getattr(self.settings, "profit_lock_trigger_r", 1.5))
                    if getattr(self.settings, "enable_profit_lock_ratchet", False)
                    else None
                )
                profit_lock_floor = float(
                    getattr(self.settings, "profit_lock_floor_r", 0.25)
                )
                pos.apply_chandelier_ratchet(
                    bar_close=close_t,
                    current_atr=current_atr,
                    k_stop_atr=k_stop,
                    as_of_date=as_of_date,
                    profit_lock_trigger_r=profit_lock_trigger,
                    profit_lock_floor_r=profit_lock_floor,
                )

        ledger.recalculate_equity(as_of_date=as_of_date)
        return closed_today

    def allocate_new_signals(
        self,
        ledger: VirtualPortfolioLedgerSchema,
        approved_signals: List[MetaLabeledSignalSchema],
        as_of_date: date,
        audit_records: Optional[Dict[str, TickerAuditRecordSchema]] = None,
        data_provider: str = "alpaca",
        style_policy: Optional[StylePolicyConfig] = None,
        entry_price_override_map: Optional[Dict[str, float]] = None,
        apply_slippage: Optional[bool] = None,
        pre_session_equity: Optional[float] = None,
        pre_session_peak_equity: Optional[float] = None,
        macro_metrics_by_index: Optional[Dict[str, Dict[str, float]]] = None,
    ) -> List[TripleBarrierPositionSchema]:
        """
        Sizes and opens new Triple-Barrier virtual positions from `approved_signals`
        while enforcing:
        - Tenant index subscription filtering (`signal.index_id in ledger.subscribed_indices`)
        - Lens-specific entry gates (`min_primary_score`, `min_ev_r_multiple`)
        - Per-lens position isolation (`ticker not in ledger.open_positions`)
        - Max concurrent positions cap (`max_open_positions`)
        - Single-position risk cap (`<= 1.0%` of `total_equity`)
        - Single-position notional cap (`max_position_notional_pct` of `total_equity`)
        - Aggregate portfolio heat cap (`<= max_portfolio_heat_pct` of `total_equity`)
        - Cash balance affordability (zero leverage/margin)
        """
        opened_today: List[TripleBarrierPositionSchema] = []
        subscribed = {idx.upper() for idx in ledger.subscribed_indices}
        policy = self._resolve_style_policy(ledger, style_policy)
        effective_apply_slippage = (
            bool(apply_slippage)
            if apply_slippage is not None
            else bool(getattr(self.settings, "apply_execution_slippage", False))
        )
        one_way_slip_frac = (
            max(0.0, float(getattr(self.settings, "round_trip_slippage_bps", 15.0)))
            / 20_000.0
            if effective_apply_slippage
            else 0.0
        )

        max_open_slots = (
            policy.max_open_positions
            if policy is not None
            else ledger.max_concurrent_positions
        )
        max_heat_fraction = (
            policy.max_portfolio_heat_fraction
            if policy is not None
            else ledger.max_portfolio_heat_pct
        )
        max_notional_pct = (
            policy.max_position_notional_pct
            if policy is not None
            else ledger.max_position_notional_pct
        )

        # Dynamic Drawdown Risk Throttle (LEGACY_HWM / ROLLING_PEAK / SOFT_TIERED / REGIME_GATED_3TIER / DISABLED)
        lens_throttle_mode = getattr(self.settings, "throttle_mode", "LEGACY_HWM")
        lens_id_norm = str(getattr(ledger, "lens_id", "") or "").strip().lower()
        rg_lenses = getattr(self.settings, "effective_regime_gated_throttle_lenses", frozenset())
        if lens_id_norm and lens_id_norm in rg_lenses:
            lens_throttle_mode = "REGIME_GATED_3TIER"
        elif bool(getattr(self.settings, "staging_unified_30_35_35_enabled", False)) and lens_id_norm == "balanced":
            lens_throttle_mode = "SOFT_TIERED"

        spy_above_sma200_val: Optional[bool] = None
        if macro_metrics_by_index and isinstance(macro_metrics_by_index, Mapping):
            spy_meta = macro_metrics_by_index.get("SPY") or macro_metrics_by_index.get("__SPY__")
            if isinstance(spy_meta, Mapping):
                if "spy_above_sma200" in spy_meta and spy_meta["spy_above_sma200"] is not None:
                    spy_above_sma200_val = bool(spy_meta["spy_above_sma200"])
                elif (
                    spy_meta.get("benchmark_close") is not None
                    and spy_meta.get("benchmark_sma_200") is not None
                ):
                    spy_above_sma200_val = float(spy_meta["benchmark_close"]) > float(
                        spy_meta["benchmark_sma_200"]
                    )

        throttle_eval = evaluate_drawdown_throttle(
            ledger,
            as_of_date=as_of_date,
            enable_drawdown_risk_throttle=bool(
                getattr(self.settings, "enable_drawdown_risk_throttle", False)
            ),
            throttle_mode=lens_throttle_mode,
            drawdown_threshold_pct=float(
                getattr(self.settings, "drawdown_throttle_threshold_pct", 0.06)
            ),
            legacy_risk_scalar=float(
                getattr(self.settings, "drawdown_throttle_risk_scalar", 0.50)
            ),
            rolling_peak_lookback_bars=int(
                getattr(self.settings, "rolling_peak_lookback_bars", 60)
            ),
            enable_recovery_release=bool(
                getattr(self.settings, "enable_recovery_release", False)
            ),
            recovery_trade_window=int(
                getattr(self.settings, "recovery_trade_window", 15)
            ),
            recovery_min_cumulative_r=float(
                getattr(self.settings, "recovery_min_cumulative_r", 1.5)
            ),
            recovery_min_profit_factor=float(
                getattr(self.settings, "recovery_min_profit_factor", 1.15)
            ),
            pre_session_equity=pre_session_equity,
            pre_session_peak_equity=pre_session_peak_equity,
            spy_above_sma200=spy_above_sma200_val,
        )
        drawdown_risk_scalar = throttle_eval.effective_scalar
        ledger.active_throttle_scalar = drawdown_risk_scalar
        if throttle_eval.rolling_peak_equity is not None:
            ledger.rolling_peak_equity = throttle_eval.rolling_peak_equity
        if drawdown_risk_scalar < 1.0:
            max_heat_fraction = round(max_heat_fraction * drawdown_risk_scalar, 6)

        # Opt-in Staging Experiment C2: Dedicated Separate ETF Sleeve (isolated slots & heat, equities first)
        etf_whitelist = getattr(self.settings, "active_asset_class_whitelist", frozenset())
        dedicated_etf_slots = (
            int(getattr(self.settings, "etf_sleeve_dedicated_slots", 0) or 0)
            if etf_whitelist
            else 0
        )

        def _is_etf_sleeve_symbol(ticker_sym: str, idx_id_str: str = "") -> bool:
            return (
                dedicated_etf_slots > 0
                and (
                    ticker_sym.strip().upper() in etf_whitelist
                    or idx_id_str.strip().upper() == "MACRO_ETF"
                )
            )

        # Sort approved signals deterministically by (historical_ev_r_multiple, primary_score);
        # in dedicated-sleeve mode, allocate all equities BEFORE ETF sleeve signals so equities
        # always have first priority on slots, heat, and cash.
        eligible_signals = [
            sig
            for sig in approved_signals
            if sig.is_approved
            and sig.primary_signal.index_id.upper() in subscribed
            and sig.primary_signal.ticker not in ledger.open_positions
        ]
        if dedicated_etf_slots > 0:
            eligible_signals.sort(
                key=lambda s: (
                    0 if not _is_etf_sleeve_symbol(s.primary_signal.ticker, s.primary_signal.index_id) else 1,
                    -s.historical_ev_r_multiple,
                    -s.primary_signal.primary_score,
                )
            )
        else:
            eligible_signals.sort(
                key=lambda s: (
                    s.historical_ev_r_multiple,
                    s.primary_signal.primary_score,
                ),
                reverse=True,
            )

        for sig in eligible_signals:
            ticker = sig.primary_signal.ticker
            if ticker in ledger.open_positions:
                continue

            # Style Parliament Lens Entry Gate checks
            if policy is not None:
                if sig.primary_signal.primary_score < policy.min_primary_score:
                    continue
                if (
                        sig.historical_ev_r_multiple <= 0.0
                        or sig.historical_ev_r_multiple < policy.min_ev_r_multiple
                ):
                    continue

            # Phase-3 Sniper-Only Selectivity Ablation Gates (strictly isolated to sniper)
            is_sniper_lens = (
                (policy is not None and policy.lens_id == "sniper")
                or ledger.lens_id == "sniper"
            )
            if is_sniper_lens:
                min_meta_p = getattr(self.settings, "sniper_min_meta_probability", None)
                if min_meta_p is not None and sig.meta_probability < float(min_meta_p):
                    continue

                if bool(getattr(self.settings, "sniper_enable_trend_regime_filter", False)):
                    # 1. Higher-timeframe rising SMA alignment (symbol level, causal)
                    if bool(getattr(self.settings, "sniper_require_rising_sma", True)):
                        if (
                            sig.primary_signal.sma_50_rising is False
                            or sig.primary_signal.sma_200_rising is False
                        ):
                            continue
                    # 2. Tighter relative strength vs benchmark
                    min_rs = float(getattr(self.settings, "sniper_min_rs_norm", 0.75))
                    if sig.primary_signal.norm_relative_strength < min_rs:
                        continue
                    # 3. Tighter index benchmark macro regime & anti-chop guard
                    idx_key = sig.primary_signal.index_id.upper()
                    idx_macro = (
                        macro_metrics_by_index.get(idx_key)
                        if macro_metrics_by_index is not None
                        else None
                    )
                    if idx_macro:
                        if bool(
                            getattr(
                                self.settings,
                                "sniper_require_benchmark_above_sma200",
                                True,
                            )
                        ):
                            b_close = idx_macro.get("benchmark_close")
                            b_sma200 = idx_macro.get("benchmark_sma_200")
                            if (
                                b_close is not None
                                and b_sma200 is not None
                                and float(b_close) <= float(b_sma200)
                            ):
                                continue
                        max_chop = float(
                            getattr(self.settings, "sniper_max_benchmark_chop", 52.0)
                        )
                        b_chop = idx_macro.get("benchmark_chop_14")
                        if b_chop is not None and float(b_chop) > max_chop:
                            continue

            is_etf_sleeve_sig = _is_etf_sleeve_symbol(ticker, sig.primary_signal.index_id)
            if dedicated_etf_slots > 0:
                if is_etf_sleeve_sig:
                    sleeve_open_count = sum(
                        1
                        for p in ledger.open_positions.values()
                        if _is_etf_sleeve_symbol(p.ticker, p.index_id)
                    )
                    sleeve_slot_limit = dedicated_etf_slots
                    sleeve_open_risk_dollars = round(
                        sum(
                            p.current_open_risk_dollars
                            for p in ledger.open_positions.values()
                            if _is_etf_sleeve_symbol(p.ticker, p.index_id)
                        ),
                        2,
                    )
                    sleeve_max_heat_fraction = round(
                        dedicated_etf_slots * ledger.max_risk_per_trade_pct * drawdown_risk_scalar,
                        6,
                    )
                else:
                    sleeve_open_count = sum(
                        1
                        for p in ledger.open_positions.values()
                        if not _is_etf_sleeve_symbol(p.ticker, p.index_id)
                    )
                    sleeve_slot_limit = max_open_slots
                    sleeve_open_risk_dollars = round(
                        sum(
                            p.current_open_risk_dollars
                            for p in ledger.open_positions.values()
                            if not _is_etf_sleeve_symbol(p.ticker, p.index_id)
                        ),
                        2,
                    )
                    sleeve_max_heat_fraction = max_heat_fraction
            else:
                sleeve_open_count = len(ledger.open_positions)
                sleeve_slot_limit = max_open_slots
                sleeve_open_risk_dollars = ledger.total_open_risk_dollars
                sleeve_max_heat_fraction = max_heat_fraction

            if sleeve_open_count >= sleeve_slot_limit:
                if audit_records is not None and ticker in audit_records:
                    existing = audit_records[ticker]
                    if existing.decision_status != "EXECUTED_BUY":
                        audit_records[ticker] = existing.model_copy(
                            update={
                                "decision_status": "REJECTED_HEAT_OR_CAPACITY_CAP",
                                "rejection_reason": (
                                    f"Max concurrent positions reached "
                                    f"({sleeve_open_count}/{sleeve_slot_limit})"
                                ),
                            }
                        )
                continue

            base_entry_price = sig.primary_signal.close_price
            if entry_price_override_map is not None:
                override_px = entry_price_override_map.get(ticker.strip().upper())
                if override_px is not None and float(override_px) > 0.0:
                    base_entry_price = float(override_px)
            entry_price = (
                round(base_entry_price * (1.0 + one_way_slip_frac), 4)
                if one_way_slip_frac > 0.0
                else round(base_entry_price, 4)
            )
            entry_atr = sig.primary_signal.atr_14

            if policy is not None:
                stop_price = round(
                    max(0.01, entry_price - (policy.k_stop_atr * entry_atr)), 4
                )
                tp_price: Optional[float] = (
                    round(entry_price + (policy.k_profit_atr * entry_atr), 4)
                    if policy.k_profit_atr is not None
                    else None
                )
                holding_bars = policy.max_holding_bars
            else:
                entry_delta = entry_price - sig.primary_signal.close_price
                stop_price = round(max(0.01, sig.initial_stop_price + entry_delta), 4)
                tp_price = (
                    round(sig.take_profit_price + entry_delta, 4)
                    if sig.take_profit_price is not None
                    else None
                )
                holding_bars = sig.max_holding_bars

            risk_per_share = round(entry_price - stop_price, 6)
            if risk_per_share <= 0.0 or entry_price <= 0.0:
                continue

            # 1. Single-Trade Risk Budget: Base 1.0% * drawdown_risk_scalar * conviction_scalar
            base_trade_risk_dollars = (
                ledger.total_equity * ledger.max_risk_per_trade_pct * drawdown_risk_scalar
            )
            scaled_risk_dollars = base_trade_risk_dollars * min(
                1.0, sig.meta_conviction_scalar
            )

            # 2. Aggregate Portfolio / Sleeve Heat Budget
            max_heat_dollars = ledger.total_equity * sleeve_max_heat_fraction
            remaining_heat_dollars = round(
                max(0.0, max_heat_dollars - sleeve_open_risk_dollars), 2
            )
            allowed_risk_dollars = min(
                base_trade_risk_dollars,
                scaled_risk_dollars,
                remaining_heat_dollars,
            )

            if allowed_risk_dollars < risk_per_share:
                if audit_records is not None and ticker in audit_records:
                    existing = audit_records[ticker]
                    if existing.decision_status != "EXECUTED_BUY":
                        audit_records[ticker] = existing.model_copy(
                            update={
                                "decision_status": "REJECTED_HEAT_OR_CAPACITY_CAP",
                                "rejection_reason": (
                                    f"Insufficient portfolio heat budget "
                                    f"(allowed=${allowed_risk_dollars:.2f} < risk_per_share=${risk_per_share:.2f}, "
                                    f"heat={ledger.current_portfolio_heat_pct:.2%}/{sleeve_max_heat_fraction:.2%})"
                                ),
                            }
                        )
                continue

            risk_sized_shares = math.floor(allowed_risk_dollars / risk_per_share)

            # 3. Cash Affordability & Single-Position Notional Cap (Zero-Margin Constraint)
            max_notional_dollars = round(ledger.total_equity * max_notional_pct, 2)
            effective_cash_budget = min(ledger.cash_balance, max_notional_dollars)
            max_affordable_shares = math.floor(effective_cash_budget / entry_price)
            shares = min(risk_sized_shares, max_affordable_shares)

            if shares < 1:
                if audit_records is not None and ticker in audit_records:
                    existing = audit_records[ticker]
                    if existing.decision_status != "EXECUTED_BUY":
                        audit_records[ticker] = existing.model_copy(
                            update={
                                "decision_status": "REJECTED_HEAT_OR_CAPACITY_CAP",
                                "rejection_reason": (
                                    f"Insufficient uninvested cash or notional cap "
                                    f"(cash=${ledger.cash_balance:.2f}, notional_cap=${max_notional_dollars:.2f}, "
                                    f"entry_price=${entry_price:.2f})"
                                ),
                            }
                        )
                continue

            total_cost = round(shares * entry_price, 2)
            initial_risk_dollars = round(shares * risk_per_share, 2)

            # Double-check post-allocation portfolio / sleeve heat ceiling
            projected_open_risk = sleeve_open_risk_dollars + initial_risk_dollars
            if (
                projected_open_risk
                > (ledger.total_equity * sleeve_max_heat_fraction) + 1e-2
            ):
                if audit_records is not None and ticker in audit_records:
                    existing = audit_records[ticker]
                    if existing.decision_status != "EXECUTED_BUY":
                        audit_records[ticker] = existing.model_copy(
                            update={
                                "decision_status": "REJECTED_HEAT_OR_CAPACITY_CAP",
                                "rejection_reason": (
                                    f"Projected open risk ${projected_open_risk:.2f} exceeds "
                                    f"max heat cap ${(ledger.total_equity * sleeve_max_heat_fraction):.2f}"
                                ),
                            }
                        )
                continue

            effective_lens_id: Optional[StyleLensId] = (
                policy.lens_id if policy is not None else ledger.lens_id
            )
            position = TripleBarrierPositionSchema(
                ticker=ticker,
                index_id=sig.primary_signal.index_id,
                lens_id=effective_lens_id,
                entry_date=as_of_date,
                entry_price=entry_price,
                shares=shares,
                entry_atr=entry_atr,
                initial_stop_price=stop_price,
                trailing_stop_price=stop_price,
                highest_close_since_entry=entry_price,
                take_profit_price=tp_price,
                current_price=entry_price,
                bars_held=0,
                max_holding_bars=holding_bars,
                initial_risk_dollars=initial_risk_dollars,
                meta_conviction_scalar=sig.meta_conviction_scalar,
                throttle_risk_scalar=drawdown_risk_scalar,
            )

            ledger.record_position_entry(position=position, total_cost=total_cost)
            opened_today.append(position)

            if audit_records is not None and ticker in audit_records:
                existing = audit_records[ticker]
                audit_records[ticker] = existing.model_copy(
                    update={
                        "decision_status": "EXECUTED_BUY",
                        "rejection_reason": "",
                        "proposed_stop_loss": stop_price,
                        "proposed_take_profit": tp_price,
                        "meta_conviction_scalar": sig.meta_conviction_scalar,
                        "historical_ev_r_multiple": sig.historical_ev_r_multiple,
                    }
                )

        ledger.recalculate_equity(as_of_date=as_of_date)
        return opened_today


# =============================================================================
# 5. ROCKET LENS ENGINE (Extension E.3 — Opt-In High-Growth Satellite)
# =============================================================================


RocketExitAction = Literal[
    "HOLD",
    "PARTIAL_EXIT_LEG1",
    "FULL_EXIT_STOP",
    "FULL_EXIT_RUNNER_SMA",
]


@dataclass(frozen=True)
class RocketCandidateSignal:
    """Screened Nasdaq breakout candidate produced by the opt-in Rocket Lens (PRD E.3)."""

    ticker: str
    as_of_date: date
    close_price: float
    breakout_day_low: float
    pivot_high: float
    volume: float
    adv_vol_20d: float
    adv_usd_30d: float
    adr_pct_20d: float
    adr_20_dollars: float
    sma_50: float
    sma_200: float
    high_52w: float
    rs_blend_excess: float
    rs_rank_pct: float
    lens_id: Literal["rocket"] = "rocket"


@dataclass(frozen=True)
class RocketPlannedEntry:
    """Next-day-open execution plan for a Rocket Lens candidate respecting Progressive Exposure."""

    ticker: str
    signal_date: date
    fill_price: float
    shares: int
    initial_stop_price: float
    initial_risk_dollars: float
    notional_dollars: float
    progressive_state: str
    risk_scalar: float
    max_slots: int
    lens_id: Literal["rocket"] = "rocket"


@dataclass(frozen=True)
class RocketPositionState:
    """State snapshot for a Rocket Lens position managed under Two-Leg Hybrid Exit."""

    ticker: str
    entry_date: date
    entry_price: float
    initial_shares: int
    remaining_shares: int
    initial_stop_price: float
    active_stop_price: float
    bars_held: int = 0
    leg1_taken: bool = False
    lens_id: Literal["rocket"] = "rocket"


@dataclass(frozen=True)
class RocketExitDecision:
    """Deterministic daily exit evaluation for a Rocket Lens position (Two-Leg Hybrid Exit)."""

    action: RocketExitAction
    shares_to_sell: int
    remaining_shares: int
    exit_price: Optional[float]
    new_active_stop_price: float
    leg1_taken: bool
    stop_at_breakeven: bool
    exit_reason: str


class RocketLensEngine:
    """
    Isolated, opt-in High-Growth Satellite engine for `lens_id == "rocket"` (PRD E.3).
    Never mutates or alters execution paths for Core lenses (`sniper`, `balanced`, `trend_rider`).

    Implements:
    - Nasdaq-focused universe & Minervini/Qullamaggie screening filters (`ADV_USD_30`,
      `ADR_20`, `Close > SMA(50) > SMA(200)`, 52w high proximity, `RS` vs `QQQ` 3m/6m blend,
      and `etf_sleeve_dedicated_slots == 0`).
    - Breakout entry trigger (`Close > pivot_high` and `Volume >= 1.25 * ADV_Vol(20d)`)
      with `next_day_open` execution parity and `PROGRESSIVE_EXPOSURE` slot/risk limits.
    - Initial hard stop-loss: `min(breakout_day_low, entry_price - 1.0 * ADR(20))`,
      hard-capped at `-max_initial_stop_pct` (default `-7.0%`) from fill price.
    - Two-Leg Hybrid Exit: Leg 1 partial sale (`1/3`) at `+2R` or after `5` sessions in
      profit with immediate breakeven stop raise; Leg 2 runner trailed by `Close < SMA(10)`
      with no fixed upper target.
    """

    def __init__(self, config: Optional[RocketPolicyConfig] = None) -> None:
        self.config: RocketPolicyConfig = (
            config if config is not None else RocketPolicyConfig()
        )
        if self.config.lens_id != "rocket":
            raise ValueError(
                f"RocketLensEngine requires lens_id='rocket', got '{self.config.lens_id}'."
            )
        if self.config.etf_sleeve_dedicated_slots != 0:
            raise ValueError(
                "Rocket Lens forbids a C2 commodity/defensive ETF sleeve "
                f"(expected etf_sleeve_dedicated_slots=0, got {self.config.etf_sleeve_dedicated_slots})."
            )
        self.logger = logging.getLogger("SwingQuantEngine.RocketLens")

    @staticmethod
    def _slice_as_of(df: pd.DataFrame, as_of_date: date) -> pd.DataFrame:
        """Strictly causal slice (`index <= as_of_date`) preventing any look-ahead."""
        if df is None or df.empty:
            return pd.DataFrame()
        if isinstance(df.index, pd.DatetimeIndex):
            cutoff = pd.Timestamp(as_of_date)
            if df.index.tz is not None:
                cutoff = cutoff.tz_localize(df.index.tz)
            return df.loc[df.index <= cutoff]
        return df.loc[[idx <= as_of_date for idx in df.index]]

    @staticmethod
    def compute_rocket_features(
        df: pd.DataFrame,
        *,
        cfg: Optional[RocketPolicyConfig] = None,
        pivot_lookback_bars: int = 10,
    ) -> pd.DataFrame:
        """
        Computes strictly causal Rocket Lens technical features on an OHLCV DataFrame:
        - `ADV_USD_30`: 30-day average daily dollar volume (`Close * Volume`)
        - `ADV_VOL_20`: Prior 20-day average daily share volume (`shift(1)`)
        - `ADR_20_DOLLARS`: 20-day average daily range in dollars (`High - Low`)
        - `ADR_PCT_20`: 20-day average daily range percentage (`(High - Low) / Close * 100`)
        - `SMA_50`, `SMA_200`, `SMA_RUNNER` (`SMA(runner_trailing_sma)`)
        - `HIGH_52W`: 252-bar rolling high (min 200 bars)
        - `PIVOT_HIGH`: Prior `pivot_lookback_bars` consolidation high (`High.shift(1).rolling(...).max()`)
        - `RET_3M` (63 bars) and `RET_6M` (126 bars)
        """
        policy = cfg if cfg is not None else RocketPolicyConfig()
        out = df.copy()
        close = out["Close"].astype(float)
        high = out["High"].astype(float)
        low = out["Low"].astype(float)
        volume = out["Volume"].astype(float)

        dollar_vol = close * volume
        out["ADV_USD_30"] = dollar_vol.rolling(window=30, min_periods=30).mean()
        prior_vol_20 = volume.shift(1).rolling(window=20, min_periods=20).mean()
        out["ADV_VOL_20"] = prior_vol_20.fillna(
            volume.rolling(window=20, min_periods=20).mean()
        )

        daily_range = (high - low).clip(lower=0.0)
        out["ADR_20_DOLLARS"] = daily_range.rolling(window=20, min_periods=20).mean()
        safe_close = close.replace(0.0, np.nan)
        out["ADR_PCT_20"] = (
            (daily_range / safe_close).rolling(window=20, min_periods=20).mean() * 100.0
        )

        runner_period = max(2, int(policy.runner_trailing_sma))
        out["SMA_RUNNER"] = close.rolling(
            window=runner_period, min_periods=runner_period
        ).mean()
        out["SMA_50"] = close.rolling(window=50, min_periods=50).mean()
        out["SMA_200"] = close.rolling(window=200, min_periods=200).mean()
        out["HIGH_52W"] = high.rolling(window=252, min_periods=200).max()

        pivot_window = max(2, int(pivot_lookback_bars))
        out["PIVOT_HIGH"] = (
            high.shift(1).rolling(window=pivot_window, min_periods=pivot_window).max()
        )

        out["RET_3M"] = (close / close.shift(63)) - 1.0
        out["RET_6M"] = (close / close.shift(126)) - 1.0
        return out

    @staticmethod
    def compute_initial_hard_stop(
        entry_price: float,
        breakout_day_low: float,
        adr_20_dollars: float,
        *,
        cfg: Optional[RocketPolicyConfig] = None,
    ) -> float:
        """
        Initial Hard Stop-Loss (PRD E.3):
        Lower of `breakout_day_low` or `entry_price - 1.0 * ADR(20)`,
        hard-capped at `-cfg.max_initial_stop_pct` (default `-7.0%`) from fill price.
        """
        policy = cfg if cfg is not None else RocketPolicyConfig()
        fill = float(entry_price)
        if fill <= 0.0:
            raise ValueError(f"entry_price must be positive, got {entry_price}.")

        hard_cap_floor = fill * (1.0 - float(policy.max_initial_stop_pct) / 100.0)
        adr_stop = fill - max(0.0, float(adr_20_dollars))
        raw_stop = min(float(breakout_day_low), adr_stop)

        extra_buf_pct = max(0.0, float(getattr(policy, "initial_stop_extra_buffer_pct", 0.0) or 0.0))
        if extra_buf_pct > 0.0:
            # Start from the baseline -7.0% capped stop, then widen by extra_buf_pct
            # and enforce max_initial_stop_pct (e.g. -10.5% cap for STAGING +3.5% buffer).
            base_cap_floor = fill * (1.0 - 7.0 / 100.0)
            base_stop = base_cap_floor if raw_stop >= fill else max(raw_stop, base_cap_floor)
            widened_stop = base_stop - (fill * (extra_buf_pct / 100.0))
            stop_price = max(widened_stop, hard_cap_floor)
        else:
            # Ensure stop never exceeds fill price even on degenerate inputs
            if raw_stop >= fill:
                stop_price = hard_cap_floor
            else:
                stop_price = max(raw_stop, hard_cap_floor)
        return round(stop_price, 4)

    def screen_nasdaq_universe(
        self,
        ohlcv_by_ticker: Mapping[str, pd.DataFrame],
        *,
        as_of_date: date,
        benchmark_qqq_df: Optional[pd.DataFrame] = None,
        held_tickers: Optional[Set[str]] = None,
        exclude_symbols: Optional[Set[str]] = None,
        pivot_lookback_bars: int = 10,
        volume_confirm_mult: float = 1.25,
    ) -> List[RocketCandidateSignal]:
        """
        Screens a Nasdaq equity universe as of `as_of_date` (strictly causal) using
        PRD E.3 Rocket Lens filters and breakout entry trigger:
        1. `ADV(30d) >= min_adv_usd_30d` (default $20,000,000)
        2. `ADR(20) >= min_adr_pct_20d` (default 3.0%)
        3. Minervini Trend Template: `Close > SMA(50) > SMA(200)`
        4. Proximity to highs: `Close >= (1 - max_pct_from_52w_high/100) * High_52w`
        5. Relative Strength vs `QQQ` (`3m / 6m` blend): `rs_rank_pct >= rs_percentile_min`
        6. Breakout Entry Trigger: `Close > pivot_high` and `Volume >= 1.25 * ADV_Vol(20d)`
        """
        cfg = self.config
        held = {t.strip().upper() for t in (held_tickers or set())}
        excluded = {t.strip().upper() for t in (exclude_symbols or set())}

        qqq_ret_3m = 0.0
        qqq_ret_6m = 0.0
        if benchmark_qqq_df is not None and not benchmark_qqq_df.empty:
            qqq_sliced = self._slice_as_of(benchmark_qqq_df, as_of_date)
            if len(qqq_sliced) >= 127:
                q_close = qqq_sliced["Close"].astype(float)
                c_now = float(q_close.iloc[-1])
                c_3m = float(q_close.iloc[-64])
                c_6m = float(q_close.iloc[-127])
                if c_3m > 0.0 and c_6m > 0.0:
                    qqq_ret_3m = (c_now / c_3m) - 1.0
                    qqq_ret_6m = (c_now / c_6m) - 1.0

        snapshots: Dict[str, Dict[str, float]] = {}
        rs_raw_map: Dict[str, float] = {}

        for raw_ticker, raw_df in ohlcv_by_ticker.items():
            ticker = str(raw_ticker).strip().upper()
            if not ticker or ticker in excluded:
                continue
            sliced = self._slice_as_of(raw_df, as_of_date)
            if len(sliced) < 200:
                continue

            feat = self.compute_rocket_features(
                sliced, cfg=cfg, pivot_lookback_bars=pivot_lookback_bars
            )
            row = feat.iloc[-1]
            ret_3m = float(row["RET_3M"])
            ret_6m = float(row["RET_6M"])
            if not (math.isfinite(ret_3m) and math.isfinite(ret_6m)):
                continue

            rs_blend_excess = 0.5 * (ret_3m - qqq_ret_3m) + 0.5 * (ret_6m - qqq_ret_6m)
            rs_raw_map[ticker] = rs_blend_excess
            snapshots[ticker] = {
                "close": float(row["Close"]),
                "low": float(row["Low"]),
                "volume": float(row["Volume"]),
                "adv_usd_30d": float(row["ADV_USD_30"]),
                "adv_vol_20d": float(row["ADV_VOL_20"]),
                "adr_pct_20d": float(row["ADR_PCT_20"]),
                "adr_20_dollars": float(row["ADR_20_DOLLARS"]),
                "sma_50": float(row["SMA_50"]),
                "sma_200": float(row["SMA_200"]),
                "high_52w": float(row["HIGH_52W"]),
                "pivot_high": float(row["PIVOT_HIGH"]),
                "rs_blend_excess": rs_blend_excess,
            }

        if not rs_raw_map:
            return []

        rs_series = pd.Series(rs_raw_map, dtype=float)
        rs_percentiles = rs_series.rank(pct=True, method="max") * 100.0
        min_52w_ratio = 1.0 - (float(cfg.max_pct_from_52w_high) / 100.0)

        candidates: List[RocketCandidateSignal] = []
        for ticker, snap in snapshots.items():
            if ticker in held:
                continue

            vals = (
                snap["close"],
                snap["low"],
                snap["volume"],
                snap["adv_usd_30d"],
                snap["adv_vol_20d"],
                snap["adr_pct_20d"],
                snap["adr_20_dollars"],
                snap["sma_50"],
                snap["sma_200"],
                snap["high_52w"],
                snap["pivot_high"],
            )
            if not all(math.isfinite(v) for v in vals):
                continue

            rs_rank_pct = float(rs_percentiles[ticker])

            # 1. Dollar Liquidity: ADV(30d) >= min_adv_usd_30d
            if snap["adv_usd_30d"] < float(cfg.min_adv_usd_30d):
                continue
            # 2. Velocity / Volatility: ADR(20) >= min_adr_pct_20d
            if snap["adr_pct_20d"] < float(cfg.min_adr_pct_20d):
                continue
            # 3. Minervini Trend Template: Close > SMA(50) > SMA(200)
            if not (snap["close"] > snap["sma_50"] > snap["sma_200"]):
                continue
            # 4. Proximity to 52w High: Close >= (1 - max_pct_from_52w_high/100) * High_52w
            if snap["close"] < (min_52w_ratio * snap["high_52w"]):
                continue
            # 5. Relative Strength vs QQQ (3m/6m blend): rs_rank_pct >= rs_percentile_min
            if rs_rank_pct < float(cfg.rs_percentile_min):
                continue
            # 6. Breakout Entry Trigger: Close > pivot_high & Volume >= 1.25 * ADV_Vol(20d)
            if snap["close"] <= snap["pivot_high"]:
                continue
            if snap["volume"] < (float(volume_confirm_mult) * snap["adv_vol_20d"]):
                continue

            candidates.append(
                RocketCandidateSignal(
                    ticker=ticker,
                    as_of_date=as_of_date,
                    close_price=round(snap["close"], 4),
                    breakout_day_low=round(snap["low"], 4),
                    pivot_high=round(snap["pivot_high"], 4),
                    volume=round(snap["volume"], 2),
                    adv_vol_20d=round(snap["adv_vol_20d"], 2),
                    adv_usd_30d=round(snap["adv_usd_30d"], 2),
                    adr_pct_20d=round(snap["adr_pct_20d"], 4),
                    adr_20_dollars=round(snap["adr_20_dollars"], 4),
                    sma_50=round(snap["sma_50"], 4),
                    sma_200=round(snap["sma_200"], 4),
                    high_52w=round(snap["high_52w"], 4),
                    rs_blend_excess=round(snap["rs_blend_excess"], 6),
                    rs_rank_pct=round(rs_rank_pct, 2),
                )
            )

        candidates.sort(
            key=lambda c: (c.rs_rank_pct, c.rs_blend_excess, c.adr_pct_20d),
            reverse=True,
        )
        return candidates

    def plan_next_day_open_entries(
        self,
        candidates: Sequence[RocketCandidateSignal],
        *,
        current_open_positions: int,
        progressive_eval: ProgressiveExposureEvaluation,
        next_day_opens: Mapping[str, float],
        portfolio_equity: float,
        base_risk_per_trade_pct: float = 0.01,
        available_cash: Optional[float] = None,
    ) -> List[RocketPlannedEntry]:
        """
        Plans `next_day_open` entries for screened Rocket candidates, strictly respecting
        `PROGRESSIVE_EXPOSURE` (`max_slots` and `risk_scalar`) and initial hard stop sizing.
        """
        if progressive_eval.max_slots <= 0 or progressive_eval.risk_scalar <= 0.0:
            return []

        remaining_slots = max(
            0, int(progressive_eval.max_slots) - max(0, int(current_open_positions))
        )
        if remaining_slots == 0 or portfolio_equity <= 0.0:
            return []

        cash_left = (
            float(available_cash)
            if available_cash is not None
            else float(portfolio_equity)
        )
        max_slot_notional = float(portfolio_equity) / float(progressive_eval.max_slots)
        risk_dollars_budget = (
            float(portfolio_equity)
            * float(base_risk_per_trade_pct)
            * float(progressive_eval.risk_scalar)
        )

        planned: List[RocketPlannedEntry] = []
        for cand in candidates:
            if len(planned) >= remaining_slots:
                break
            fill_open = next_day_opens.get(cand.ticker)
            if fill_open is None or not math.isfinite(float(fill_open)) or float(fill_open) <= 0.0:
                continue

            fill_price = round(float(fill_open), 4)
            stop_price = self.compute_initial_hard_stop(
                entry_price=fill_price,
                breakout_day_low=cand.breakout_day_low,
                adr_20_dollars=cand.adr_20_dollars,
                cfg=self.config,
            )
            risk_per_share = fill_price - stop_price
            if risk_per_share <= 0.0:
                continue

            shares_by_risk = int(math.floor(risk_dollars_budget / risk_per_share))
            shares_by_notional = int(math.floor(max_slot_notional / fill_price))
            shares_by_cash = int(math.floor(cash_left / fill_price))
            shares = min(shares_by_risk, shares_by_notional, shares_by_cash)
            if shares < 1:
                continue

            notional = round(shares * fill_price, 2)
            initial_risk = round(shares * risk_per_share, 2)
            cash_left = round(cash_left - notional, 2)

            planned.append(
                RocketPlannedEntry(
                    ticker=cand.ticker,
                    signal_date=cand.as_of_date,
                    fill_price=fill_price,
                    shares=shares,
                    initial_stop_price=stop_price,
                    initial_risk_dollars=initial_risk,
                    notional_dollars=notional,
                    progressive_state=progressive_eval.state,
                    risk_scalar=progressive_eval.risk_scalar,
                    max_slots=progressive_eval.max_slots,
                )
            )

        return planned

    def evaluate_two_leg_exit(
        self,
        position: RocketPositionState,
        *,
        bar_open: float,
        bar_high: float,
        bar_low: float,
        bar_close: float,
        runner_sma: Optional[float],
        bars_held: Optional[int] = None,
    ) -> RocketExitDecision:
        """
        Evaluates the PRD E.3 Two-Leg Hybrid Exit for an active Rocket Lens position:
        - Hard/Breakeven Stop: exits all remaining shares if `bar_low <= active_stop_price`.
        - Leg 1 (Lock Cushion): when `not leg1_taken`, sells `partial_take_profit_fraction`
          (default `1/3`) at `+partial_take_profit_r` (default `+2R`) OR after
          `partial_time_stop_days` (default `5` trading sessions) if unrealized PnL > 0,
          and immediately raises `active_stop_price` on the remaining `2/3` to
          Breakeven (`entry_price`).
        - Leg 2 (Trend Runner): when `leg1_taken` is True, trails remaining `2/3` using
          daily close `< SMA(runner_trailing_sma)` (default `SMA(10)`). No fixed upper target.
        """
        cfg = self.config
        effective_bars_held = (
            int(bars_held) if bars_held is not None else int(position.bars_held) + 1
        )
        rem_shares = int(position.remaining_shares)
        entry_p = float(position.entry_price)
        active_stop = float(position.active_stop_price)
        initial_r = entry_p - float(position.initial_stop_price)

        if rem_shares <= 0:
            return RocketExitDecision(
                action="HOLD",
                shares_to_sell=0,
                remaining_shares=0,
                exit_price=None,
                new_active_stop_price=round(active_stop, 4),
                leg1_taken=position.leg1_taken,
                stop_at_breakeven=active_stop + 1e-9 >= entry_p,
                exit_reason="NO_SHARES_REMAINING",
            )

        # 1. Hard / Breakeven Stop Check
        if float(bar_low) <= active_stop:
            fill_stop = round(min(float(bar_open), active_stop), 4)
            is_be = position.leg1_taken and (active_stop + 1e-9 >= entry_p)
            return RocketExitDecision(
                action="FULL_EXIT_STOP",
                shares_to_sell=rem_shares,
                remaining_shares=0,
                exit_price=fill_stop,
                new_active_stop_price=round(active_stop, 4),
                leg1_taken=position.leg1_taken,
                stop_at_breakeven=is_be,
                exit_reason="ROCKET_BREAKEVEN_STOP" if is_be else "ROCKET_INITIAL_HARD_STOP",
            )

        # 2. Leg 1 (Lock Cushion): +2R target OR 5-day time stop in profit
        if not position.leg1_taken:
            target_r_price = (
                entry_p + (float(cfg.partial_take_profit_r) * initial_r)
                if initial_r > 0.0
                else float("inf")
            )
            hit_2r = float(bar_high) >= target_r_price
            hit_time_profit = (
                effective_bars_held >= int(cfg.partial_time_stop_days)
                and float(bar_close) > entry_p
            )
            if hit_2r or hit_time_profit:
                sell_qty = max(
                    1,
                    int(math.floor(rem_shares * float(cfg.partial_take_profit_fraction))),
                )
                sell_qty = min(sell_qty, rem_shares)
                new_rem = rem_shares - sell_qty
                new_stop = round(max(active_stop, entry_p), 4)
                exit_px = (
                    round(max(float(bar_open), target_r_price), 4)
                    if hit_2r
                    else round(float(bar_close), 4)
                )
                reason = (
                    "ROCKET_LEG1_PARTIAL_2R"
                    if hit_2r
                    else "ROCKET_LEG1_TIME_STOP_PROFIT"
                )
                return RocketExitDecision(
                    action="PARTIAL_EXIT_LEG1",
                    shares_to_sell=sell_qty,
                    remaining_shares=new_rem,
                    exit_price=exit_px,
                    new_active_stop_price=new_stop,
                    leg1_taken=True,
                    stop_at_breakeven=True,
                    exit_reason=reason,
                )

        # 3. Leg 2 (Trend Runner): daily close < SMA(runner_trailing_sma), no fixed upper target
        if position.leg1_taken:
            if (
                runner_sma is not None
                and math.isfinite(float(runner_sma))
                and float(bar_close) < float(runner_sma)
            ):
                return RocketExitDecision(
                    action="FULL_EXIT_RUNNER_SMA",
                    shares_to_sell=rem_shares,
                    remaining_shares=0,
                    exit_price=round(float(bar_close), 4),
                    new_active_stop_price=round(active_stop, 4),
                    leg1_taken=True,
                    stop_at_breakeven=active_stop + 1e-9 >= entry_p,
                    exit_reason=f"ROCKET_LEG2_CLOSE_BELOW_SMA{int(cfg.runner_trailing_sma)}",
                )

        return RocketExitDecision(
            action="HOLD",
            shares_to_sell=0,
            remaining_shares=rem_shares,
            exit_price=None,
            new_active_stop_price=round(active_stop, 4),
            leg1_taken=position.leg1_taken,
            stop_at_breakeven=active_stop + 1e-9 >= entry_p,
            exit_reason="HOLD",
        )


# =============================================================================
TripleBarrierPortfolioManager = TenantPortfolioReconciler


__all__ = [
    "FeatureEngineer",
    "IEX_ADV_SCALE_FACTOR",
    "MIN_ATR_TO_CLOSE_RATIO",
    "MIN_SWING_ATR_TO_CLOSE_RATIO",
    "MetaLabelingBacktestEngine",
    "PrimaryScreeningEngine",
    "RocketCandidateSignal",
    "RocketExitAction",
    "RocketExitDecision",
    "RocketLensEngine",
    "RocketPlannedEntry",
    "RocketPositionState",
    "TenantPortfolioReconciler",
    "TripleBarrierPortfolioManager",
    "VectorizedFeatureEngine",
]
