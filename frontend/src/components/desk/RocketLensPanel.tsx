import React from 'react';
import { Rocket } from 'lucide-react';
import { RocketExposureState, RocketLensState } from '../../types/sirix';

interface RocketLensPanelProps {
  rocket: RocketLensState;
}

export function getExposureBadgeClasses(state: RocketExposureState): string {
  if (state === 'FULL') {
    return 'bg-emerald-500/15 text-[var(--semantic-emerald)] border-emerald-500/35';
  }
  if (state === 'PILOT') {
    return 'bg-amber-500/15 text-amber-400 border-amber-500/35';
  }
  return 'bg-[var(--bg-canvas)] text-[var(--text-muted)] border-[var(--border-subtle)]';
}

function fmtUsd(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 2,
  }).format(value);
}

export const RocketLensPanel: React.FC<RocketLensPanelProps> = ({ rocket }) => {
  const targetPct = Math.round((rocket.satellite_weight ?? 0.15) * 100);
  const entries = Object.entries(rocket.open_positions || {});
  const cashPct = rocket.equity > 0 ? Math.min(100, Math.max(0, (rocket.cash / rocket.equity) * 100)) : 100;

  return (
    <section
      aria-label="Rocket V3 Satellite Lens"
      className="rounded-2xl border sirix-surface p-4 sm:p-5 space-y-4"
    >
      {/* Header Row */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-3">
        <div className="flex items-center gap-2 min-w-0">
          <Rocket className="w-4 h-4 text-violet-400 shrink-0" />
          <h2 className="text-sm sm:text-base font-bold text-[var(--text-primary)] truncate">
            Rocket V3 ({targetPct}%)
          </h2>
          <span
            dir="ltr"
            className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-mono-tabular font-bold border ${getExposureBadgeClasses(
              rocket.exposure_state
            )}`}
          >
            {rocket.exposure_state}
          </span>
        </div>

        <div dir="ltr" className="flex flex-wrap items-center gap-1.5 text-xs font-mono-tabular">
          <span className="px-2 py-0.5 rounded-full bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-secondary)]">
            {targetPct}% target
          </span>
          <span className="px-2 py-0.5 rounded-full bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-muted)]">
            {rocket.params_version || 'rocket_v3'}
          </span>
          {rocket.as_of_date && (
            <span className="text-[var(--text-muted)]">EOD {rocket.as_of_date}</span>
          )}
        </div>
      </div>

      {/* Key Metrics Grid */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 sm:gap-3">
        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3">
          <div className="text-xs text-[var(--text-muted)]">Equity</div>
          <div dir="ltr" className="text-base sm:text-lg font-bold font-mono-tabular text-[var(--text-primary)] mt-0.5">
            {fmtUsd(rocket.equity)}
          </div>
        </div>

        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3">
          <div className="text-xs text-[var(--text-muted)]">Cash (PIT ^IRX)</div>
          <div dir="ltr" className="text-base sm:text-lg font-bold font-mono-tabular text-[var(--text-primary)] mt-0.5">
            {fmtUsd(rocket.cash)}
          </div>
          <div dir="ltr" className="text-[11px] font-mono-tabular text-[var(--text-muted)]">
            {cashPct.toFixed(1)}% idle
          </div>
        </div>

        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3">
          <div className="text-xs text-[var(--text-muted)]">Open Positions</div>
          <div dir="ltr" className="text-base sm:text-lg font-bold font-mono-tabular text-[var(--text-primary)] mt-0.5">
            {rocket.open_positions_count}
            {typeof rocket.max_slots === 'number' && (
              <span className="text-xs font-normal text-[var(--text-muted)]"> / {rocket.max_slots}</span>
            )}
          </div>
        </div>

        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3">
          <div className="text-xs text-[var(--text-muted)]">Progressive Exposure</div>
          <div dir="ltr" className="text-base sm:text-lg font-bold font-mono-tabular text-[var(--text-primary)] mt-0.5">
            {rocket.exposure_state}
            {typeof rocket.risk_scalar === 'number' && (
              <span className="text-xs font-normal text-[var(--text-muted)]"> ({rocket.risk_scalar.toFixed(2)}x)</span>
            )}
          </div>
        </div>
      </div>

      {/* Open Positions List or Clean Empty State */}
      <div className="space-y-2">
        <div className="flex items-center justify-between text-xs font-semibold text-[var(--text-secondary)]">
          <span>Open Satellite Positions (Nasdaq-100)</span>
          <span dir="ltr" className="font-mono-tabular text-[var(--text-muted)]">
            {entries.length} active
          </span>
        </div>

        {entries.length === 0 ? (
          <div className="rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)]/50 p-6 text-center space-y-1">
            <p className="text-sm font-medium text-[var(--text-primary)]">
              No open Rocket positions
            </p>
            <p className="text-xs text-[var(--text-muted)]">
              {rocket.exposure_state === 'CASH'
                ? 'Bear regime active (CASH) — 100% parked in cash earning PIT ^IRX yield.'
                : 'Awaiting Nasdaq-100 breakout triggers above consolidation pivot.'}
            </p>
          </div>
        ) : (
          <div className="divide-y divide-[var(--border-subtle)] rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] overflow-hidden">
            {entries.map(([ticker, pos]) => {
              const shares = Number(pos.remaining_shares ?? pos.initial_shares ?? 0);
              const entryPx = Number(pos.entry_price ?? 0);
              const stopPx = Number(pos.active_stop_price ?? pos.initial_stop_price ?? 0);
              const barsHeld = Number(pos.bars_held ?? 0);
              const leg1 = Boolean(pos.leg1_taken);

              return (
                <div
                  key={ticker}
                  dir="ltr"
                  className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 text-xs font-mono-tabular"
                >
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-bold text-[var(--text-primary)]">{ticker}</span>
                    <span className="text-[var(--text-muted)]">{shares} sh</span>
                    {leg1 && (
                      <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-[var(--semantic-emerald)] text-[10px] font-bold">
                        LEG1 BE
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-3 text-[var(--text-secondary)]">
                    <span>Entry ${entryPx.toFixed(2)}</span>
                    <span>Stop ${stopPx.toFixed(2)}</span>
                    <span className="text-[var(--text-muted)]">{barsHeld}d</span>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
};
