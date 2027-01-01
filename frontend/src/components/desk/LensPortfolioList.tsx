import React from 'react';
import { ShieldCheck, Sparkles } from 'lucide-react';
import { DeskHolding, DeskLensSnapshot, StyleLensId } from '../../types/sirix';
import { fmtPct, fmtPct1, LENS_META } from './deskUtils';

interface LensPortfolioListProps {
  lens: DeskLensSnapshot;
  selectedTicker: string | null;
  onSelectTicker: (ticker: string) => void;
}

export const LensPortfolioList: React.FC<LensPortfolioListProps> = ({
  lens,
  selectedTicker,
  onSelectTicker,
}) => {
  const meta = LENS_META[lens.lens_id];

  return (
    <div className="space-y-3">
      {/* Selected Lens Allocation & Risk Posture Header Card (V2-03 Section 2) */}
      <section className="rounded-2xl border sirix-surface p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span
              className="w-2.5 h-2.5 rounded-full shrink-0"
              style={{ backgroundColor: meta.colorVar }}
            />
            <h2 className="text-sm sm:text-base font-bold text-[var(--text-primary)]">
              {meta.name} Portfolio Structure
            </h2>
            <span
              dir="ltr"
              className="px-2 py-0.5 rounded-full text-xs font-mono-tabular font-semibold bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-secondary)]"
            >
              {lens.open_positions_count} / {lens.max_positions_cap}
            </span>
          </div>
          <span
            dir="ltr"
            className="text-xs font-mono-tabular text-[var(--text-secondary)]"
          >
            Heat <strong className="text-[var(--text-primary)]">{lens.portfolio_heat_pct.toFixed(2)}%</strong> /{' '}
            {lens.max_heat_cap_pct.toFixed(1)}%
          </span>
        </div>

        {/* Invested % vs Cash % Bar */}
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-xs font-mono-tabular">
            <span className="text-[var(--text-secondary)]">
              Invested:{' '}
              <strong dir="ltr" className="text-[var(--text-primary)]">
                {lens.invested_pct.toFixed(1)}%
              </strong>
            </span>
            <span className="text-[var(--text-secondary)]">
              Cash:{' '}
              <strong dir="ltr" className="text-[var(--text-primary)]">
                {lens.cash_pct.toFixed(1)}%
              </strong>
            </span>
          </div>
          <div className="w-full h-2.5 rounded-full bg-[var(--bg-canvas)] border border-[var(--border-subtle)] overflow-hidden">
            <div
              className="h-full rounded-full transition-all duration-300"
              style={{
                width: `${Math.min(100, Math.max(0, lens.invested_pct))}%`,
                backgroundColor: meta.colorVar,
              }}
            />
          </div>
        </div>

        {/* Free Cash & Parking Breakdown */}
        {(lens.cash_balance_usd ?? 0) > 0 && (
          <div
            dir="ltr"
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] px-3 py-2 text-xs font-mono-tabular"
          >
            <span className="text-[var(--text-secondary)]">
              Free Cash:{' '}
              <strong className="text-[var(--text-primary)]">
                ${Math.round(lens.cash_balance_usd ?? 0).toLocaleString()}
              </strong>
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {(lens.cash_parking_allocations && lens.cash_parking_allocations.length > 0
                ? lens.cash_parking_allocations
                : [{ symbol: 'SGOV', weight_pct: 100, amount_usd: lens.cash_balance_usd ?? 0 }]
              ).map((alloc) => (
                <span
                  key={alloc.symbol}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
                >
                  <span className="font-semibold">{alloc.symbol}</span>
                  <span className="text-[var(--text-secondary)]">
                    ${Math.round(alloc.amount_usd).toLocaleString()} ({Math.round(alloc.weight_pct)}%)
                  </span>
                </span>
              ))}
            </div>
          </div>
        )}

        <div
          dir="ltr"
          className="text-xs font-mono-tabular text-[var(--text-muted)] flex items-center justify-between gap-2"
        >
          <span className="truncate">{lens.policy_summary}</span>
          <span
            title="Zero-Override Autonomous Policy"
            className="inline-flex items-center gap-1 text-[var(--semantic-emerald)] shrink-0"
          >
            <ShieldCheck className="w-3.5 h-3.5" />
          </span>
        </div>
      </section>

      {/* Holdings Cards or Diagnostic Empty State */}
      {lens.holdings.length === 0 ? (
        <section className="rounded-2xl border sirix-surface p-5 text-center space-y-1.5">
          <div className="text-sm font-semibold text-[var(--text-primary)]">
            0 / {lens.max_positions_cap} Active Positions — {lens.cash_pct.toFixed(1)}% Cash
            {(lens.cash_balance_usd ?? 0) > 0
              ? ` ($${Math.round(lens.cash_balance_usd ?? 0).toLocaleString()})`
              : ''}
          </div>
          <p className="text-xs text-[var(--text-secondary)]">
            Awaiting signals meeting {lens.policy_summary}
          </p>
        </section>
      ) : (
        <div className="space-y-2.5">
          {lens.holdings.map((holding: DeskHolding) => {
            const isSelected = selectedTicker === holding.ticker;
            const isPos = holding.unrealized_pnl_pct >= 0;
            const stopNear = Math.abs(holding.stop_distance_pct) <= 2.5;
            const timePct = Math.min(
              100,
              Math.round((holding.days_held / Math.max(1, holding.max_holding_days)) * 100)
            );
            const timeBarColor =
              timePct >= 80
                ? 'var(--semantic-crimson)'
                : timePct >= 55
                ? 'var(--semantic-amber)'
                : 'var(--semantic-cyan)';
            const consensusPeerNames = holding.consensus_lenses
              .map((l: StyleLensId) => LENS_META[l].name)
              .join(' + ');

            return (
              <div
                key={holding.ticker}
                role="button"
                tabIndex={0}
                onClick={() => onSelectTicker(holding.ticker)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSelectTicker(holding.ticker);
                  }
                }}
                className={`rounded-xl border transition-all overflow-hidden cursor-pointer ${
                  isSelected
                    ? 'border-[var(--accent-brand)] bg-[var(--bg-surface-hover)] shadow-md'
                    : 'sirix-surface sirix-surface-hover'
                }`}
              >
                <div className="p-3.5 space-y-2.5">
                  {/* Top Row: Ticker, Universe, Consensus Badge | Return % + Weight % */}
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          dir="ltr"
                          className="text-base font-bold font-mono-tabular text-[var(--text-primary)]"
                        >
                          {holding.ticker}
                        </span>
                        <span
                          dir="ltr"
                          className="text-xs font-mono-tabular px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[var(--text-muted)]"
                        >
                          {holding.universe}
                        </span>
                        {holding.consensus_lenses.length > 0 && (
                          <span
                            title={`Consensus stock — also held in ${consensusPeerNames}`}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-semibold bg-[var(--accent-brand-subtle)] text-[var(--accent-brand)] border border-[var(--accent-brand)]/40"
                          >
                            <Sparkles className="w-3 h-3" />
                            Consensus ({holding.consensus_lenses.length + 1}/3)
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-[var(--text-secondary)] mt-0.5 truncate">
                        {holding.company_name || `${holding.ticker} Corp.`}
                      </div>
                    </div>

                    <div className="text-end shrink-0">
                      <div
                        dir="ltr"
                        className="text-base font-bold font-mono-tabular"
                        style={{
                          color: isPos ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)',
                        }}
                      >
                        {fmtPct(holding.unrealized_pnl_pct)}
                      </div>
                      <div className="text-xs font-mono-tabular text-[var(--text-secondary)]">
                        Weight:{' '}
                        <strong dir="ltr" className="text-[var(--text-primary)]">
                          {holding.weight_pct.toFixed(1)}%
                        </strong>
                      </div>
                    </div>
                  </div>

                  {/* Bottom Telemetry Row: Stop Distance %, TP %, Time Barrier */}
                  <div className="pt-2 border-t border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-2 text-xs font-mono-tabular">
                    <div className="flex items-center gap-3">
                      <span
                        className={
                          stopNear
                            ? 'text-[var(--semantic-amber)] font-bold'
                            : 'text-[var(--text-secondary)]'
                        }
                      >
                        To Stop: <span dir="ltr">{fmtPct1(holding.stop_distance_pct)}</span>
                      </span>
                      <span className="text-[var(--text-secondary)]">
                        TP:{' '}
                        <span dir="ltr">
                          {holding.tp_distance_pct !== null
                            ? fmtPct1(holding.tp_distance_pct)
                            : '∞'}
                        </span>
                      </span>
                    </div>
                    <span dir="ltr" className="font-semibold text-[var(--text-primary)]">
                      {holding.days_held}/{holding.max_holding_days}d
                    </span>
                  </div>
                </div>

                {/* Flush Dynamic Time-Barrier Bar */}
                <div className="w-full h-1.5 bg-[var(--bg-canvas)]">
                  <div
                    className="h-full transition-all duration-300"
                    style={{ width: `${timePct}%`, backgroundColor: timeBarColor }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
