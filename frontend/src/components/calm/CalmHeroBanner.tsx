import React from 'react';
import { MarketRegimeState } from '../../types/sirix';

interface CalmHeroBannerProps {
  totalEquityUsd: number;
  cumulativeReturnPct: number;
  regimeState: MarketRegimeState;
  maxDrawdownPct: number;
}

function formatUsd(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(value);
}

function formatSignedPct(value: number): string {
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(2)}%`;
}

function getRegimeStyles(regime: MarketRegimeState): {
  pill: string;
  dot: string;
} {
  if (regime === 'RISK-OFF') {
    return {
      pill: 'bg-rose-500/10 text-rose-400 border-rose-400/30',
      dot: 'bg-rose-400',
    };
  }
  if (regime === 'CAUTION') {
    return {
      pill: 'bg-amber-500/10 text-amber-300 border-amber-400/30',
      dot: 'bg-amber-300',
    };
  }
  return {
    pill: 'bg-emerald-500/10 text-emerald-400 border-emerald-400/30',
    dot: 'bg-emerald-400',
  };
}

export const CalmHeroBanner: React.FC<CalmHeroBannerProps> = ({
  totalEquityUsd,
  cumulativeReturnPct,
  regimeState,
  maxDrawdownPct,
}) => {
  const isPositiveReturn = cumulativeReturnPct >= 0;
  const regimeStyle = getRegimeStyles(regimeState);

  return (
    <section
      aria-label="Portfolio Hero Summary"
      className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 sm:p-8"
    >
      <div className="grid grid-cols-1 md:grid-cols-3 gap-8 md:gap-6 items-start md:items-center">
        {/* Metric 1: Total Equity & Cumulative Return */}
        <div className="space-y-2">
          <p className="text-xs font-medium uppercase tracking-[0.14em] text-slate-400">
            Total Equity
          </p>
          <div className="flex flex-wrap items-baseline gap-3">
            <span className="font-mono-tabular text-3xl sm:text-4xl font-semibold tracking-tight text-slate-50">
              {formatUsd(totalEquityUsd)}
            </span>
            <span
              className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-mono-tabular font-semibold border ${
                isPositiveReturn
                  ? 'bg-emerald-500/10 text-emerald-400 border-emerald-400/25'
                  : 'bg-rose-500/10 text-rose-400 border-rose-400/25'
              }`}
            >
              {formatSignedPct(cumulativeReturnPct)}
            </span>
          </div>
        </div>

        {/* Metric 2: Market Regime Pill */}
        <div className="space-y-2 md:border-l md:border-white/[0.07] md:pl-8">
          <p className="text-xs font-medium uppercase tracking-[0.14em] text-slate-400">
            Market Regime
          </p>
          <div className="flex flex-col items-start gap-1.5">
            <span
              className={`inline-flex items-center gap-2 px-3 py-1 rounded-full text-xs font-mono-tabular font-semibold tracking-wide border ${regimeStyle.pill}`}
            >
              <span className={`w-1.5 h-1.5 rounded-full ${regimeStyle.dot}`} />
              {regimeState}
            </span>
            <span className="font-mono-tabular text-[11px] tracking-wider text-slate-500">
              REGIME_GATED_3TIER
            </span>
          </div>
        </div>

        {/* Metric 3: Max Drawdown (Peak-to-Trough) */}
        <div className="space-y-2 md:border-l md:border-white/[0.07] md:pl-8">
          <p className="text-xs font-medium uppercase tracking-[0.14em] text-slate-400">
            Max Drawdown
          </p>
          <div className="flex items-baseline gap-2.5">
            <span
              className={`font-mono-tabular text-2xl sm:text-3xl font-semibold tracking-tight ${
                maxDrawdownPct < 0 ? 'text-rose-400' : 'text-slate-200'
              }`}
            >
              {maxDrawdownPct.toFixed(2)}%
            </span>
            <span className="text-xs text-slate-500">Peak-to-Trough</span>
          </div>
        </div>
      </div>
    </section>
  );
};
