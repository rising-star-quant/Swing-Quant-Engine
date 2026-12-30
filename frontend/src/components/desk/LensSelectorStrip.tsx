import React from 'react';
import {
  ChartTimeframeId,
  DeskLensSnapshot,
  RocketLensState,
  StyleLensId,
} from '../../types/sirix';
import { fmtPct, LENS_META, LENS_ORDER, RebasedEquityPoint } from './deskUtils';
import { getExposureBadgeClasses } from './RocketLensPanel';

interface LensSelectorStripProps {
  lenses: Record<StyleLensId, DeskLensSnapshot>;
  activeLens: StyleLensId;
  timeframe: ChartTimeframeId;
  activePoint: RebasedEquityPoint | null;
  onSelectLens: (lens: StyleLensId) => void;
  rocket?: RocketLensState | null;
  rocketActive?: boolean;
  onSelectRocket?: () => void;
}

export const LensSelectorStrip: React.FC<LensSelectorStripProps> = ({
  lenses,
  activeLens,
  timeframe,
  activePoint,
  onSelectLens,
  rocket = null,
  rocketActive = false,
  onSelectRocket,
}) => {
  const hasRocket = Boolean(rocket);
  const rocketTargetPct = rocket ? Math.round((rocket.satellite_weight ?? 0.15) * 100) : 15;

  return (
    <section
      aria-label="Strategy Lens Selector"
      className={
        hasRocket
          ? 'grid grid-cols-2 sm:grid-cols-4 gap-2 sm:gap-3'
          : 'grid grid-cols-3 gap-2 sm:gap-3'
      }
    >
      {LENS_ORDER.map((lid) => {
        const snap = lenses[lid];
        const meta = LENS_META[lid];
        const isActive = !rocketActive && lid === activeLens;
        const periodRet = activePoint ? activePoint[lid] : snap.cumulative_return_pct;
        const sellCount = snap.today_orders.sell.length;
        const buyCount = snap.today_orders.buy.length;
        const hasOrders = sellCount + buyCount > 0;
        const isPositive = periodRet >= 0;

        return (
          <button
            key={lid}
            type="button"
            onClick={() => onSelectLens(lid)}
            aria-pressed={isActive}
            className={`text-start rounded-2xl border p-3 sm:p-3.5 transition-all cursor-pointer flex flex-col justify-between gap-2 ${
              isActive
                ? 'border-[var(--accent-brand)] bg-[var(--bg-surface)] ring-1 ring-[var(--accent-brand)] shadow-md'
                : 'sirix-surface sirix-surface-hover opacity-85 hover:opacity-100'
            }`}
          >
            {/* Header Row: Dot + Name + Today's Order Count Pill */}
            <div className="flex items-center justify-between gap-1.5 w-full min-w-0">
              <div className="flex items-center gap-1.5 min-w-0">
                <span
                  className="w-2.5 h-2.5 rounded-full shrink-0"
                  style={{ backgroundColor: meta.colorVar }}
                />
                <span className="text-xs sm:text-sm font-bold text-[var(--text-primary)] truncate">
                  {meta.name}
                </span>
              </div>
              {hasOrders && (
                <span
                  dir="ltr"
                  title={`${sellCount} Sell · ${buyCount} Buy today`}
                  className="shrink-0 inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-xs font-mono-tabular font-bold bg-[var(--bg-canvas)] border border-[var(--border-subtle)]"
                >
                  {sellCount > 0 && (
                    <span className="text-[var(--semantic-crimson)]">{sellCount}↓</span>
                  )}
                  {buyCount > 0 && (
                    <span className="text-[var(--semantic-emerald)]">{buyCount}↑</span>
                  )}
                </span>
              )}
            </div>

            {/* Period Return % */}
            <div className="flex flex-wrap items-baseline justify-between gap-1 w-full">
              <span
                dir="ltr"
                className="text-base sm:text-xl font-bold font-mono-tabular"
                style={{
                  color: isPositive ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)',
                }}
              >
                {fmtPct(periodRet)}
              </span>
              <span
                dir="ltr"
                className="text-xs font-mono-tabular text-[var(--text-muted)]"
              >
                {timeframe}
              </span>
            </div>

            {/* Compact Slot & Heat Telemetry */}
            <div
              dir="ltr"
              className="flex items-center justify-between gap-1 text-xs font-mono-tabular text-[var(--text-secondary)] pt-1.5 border-t border-[var(--border-subtle)] w-full"
            >
              <span>
                {snap.open_positions_count}/{snap.max_positions_cap}{' '}
                <span className="hidden sm:inline text-[var(--text-muted)]">pos</span>
              </span>
              <span>
                <span className="hidden sm:inline text-[var(--text-muted)]">Heat </span>
                {snap.portfolio_heat_pct.toFixed(1)}%/{snap.max_heat_cap_pct.toFixed(0)}%
              </span>
            </div>

            {(snap.cash_balance_usd ?? 0) > 0 && (
              <div
                dir="ltr"
                className="flex items-center justify-between gap-1 text-[11px] font-mono-tabular text-[var(--text-muted)] w-full truncate"
              >
                <span>Cash ${Math.round(snap.cash_balance_usd ?? 0).toLocaleString()}</span>
                <span className="truncate">
                  {(snap.cash_parking_allocations && snap.cash_parking_allocations.length > 0
                    ? snap.cash_parking_allocations
                        .map((a) => `${Math.round(a.weight_pct)}% ${a.symbol}`)
                        .join(' / ')
                    : '100% SGOV')}
                </span>
              </div>
            )}
          </button>
        );
      })}

      {rocket && (
        <button
          key="rocket"
          type="button"
          onClick={() => onSelectRocket?.()}
          aria-pressed={rocketActive}
          className={`text-start rounded-2xl border p-3 sm:p-3.5 transition-all cursor-pointer flex flex-col justify-between gap-2 ${
            rocketActive
              ? 'border-[var(--accent-brand)] bg-[var(--bg-surface)] ring-1 ring-[var(--accent-brand)] shadow-md'
              : 'sirix-surface sirix-surface-hover opacity-85 hover:opacity-100'
          }`}
        >
          {/* Header Row: Dot + Rocket V3 (15%) + Exposure State Badge */}
          <div className="flex items-center justify-between gap-1.5 w-full min-w-0">
            <div className="flex items-center gap-1.5 min-w-0">
              <span className="w-2.5 h-2.5 rounded-full shrink-0 bg-violet-400" />
              <span className="text-xs sm:text-sm font-bold text-[var(--text-primary)] truncate">
                Rocket V3 ({rocketTargetPct}%)
              </span>
            </div>
            <span
              dir="ltr"
              className={`shrink-0 inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-mono-tabular font-bold border ${getExposureBadgeClasses(
                rocket.exposure_state
              )}`}
            >
              {rocket.exposure_state}
            </span>
          </div>

          {/* Equity */}
          <div className="flex flex-wrap items-baseline justify-between gap-1 w-full">
            <span
              dir="ltr"
              className="text-base sm:text-xl font-bold font-mono-tabular text-[var(--text-primary)]"
            >
              ${Math.round(rocket.equity).toLocaleString('en-US')}
            </span>
            <span dir="ltr" className="text-xs font-mono-tabular text-[var(--text-muted)]">
              {rocket.params_version || 'rocket_v3'}
            </span>
          </div>

          {/* Compact Positions & Cash Telemetry */}
          <div
            dir="ltr"
            className="flex items-center justify-between gap-1 text-xs font-mono-tabular text-[var(--text-secondary)] pt-1.5 border-t border-[var(--border-subtle)] w-full"
          >
            <span>
              {rocket.open_positions_count}
              {typeof rocket.max_slots === 'number' ? `/${rocket.max_slots}` : ''}{' '}
              <span className="hidden sm:inline text-[var(--text-muted)]">pos</span>
            </span>
            <span>
              <span className="hidden sm:inline text-[var(--text-muted)]">Cash </span>$
              {Math.round(rocket.cash / 1000)}k
            </span>
          </div>
        </button>
      )}
    </section>
  );
};
