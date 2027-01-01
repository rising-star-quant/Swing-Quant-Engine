import React from 'react';
import { CalmLensComparisonCardDTO, CalmSleeveId } from '../../types/sirix';

interface CalmSleeveCardsProps {
  lenses: CalmLensComparisonCardDTO[];
  selectedSleeve: CalmSleeveId | null;
  onSelectSleeve: (sleeve: CalmSleeveId) => void;
}

const SLEEVE_LABELS: Record<CalmSleeveId, { title: string; weightLabel: string }> = {
  balanced: { title: 'Balanced', weightLabel: '30%' },
  trend_rider: { title: 'TrendRider', weightLabel: '35%' },
  rocket: { title: 'Rocket V3', weightLabel: '35%' },
};

const ORDERED_SLEEVES: CalmSleeveId[] = ['balanced', 'trend_rider', 'rocket'];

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

const MinimalSparkline: React.FC<{ points: number[]; positive: boolean }> = ({
  points,
  positive,
}) => {
  const safePoints = points.length >= 2 ? points : [100, 100];
  const minVal = Math.min(...safePoints);
  const maxVal = Math.max(...safePoints);
  const range = maxVal - minVal || 1;
  const width = 120;
  const height = 34;
  const padY = 4;

  const coords = safePoints.map((val, idx) => {
    const x = (idx / (safePoints.length - 1)) * width;
    const y = height - padY - ((val - minVal) / range) * (height - padY * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });

  const strokeColor = positive ? '#34D399' : '#F87171';

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="w-28 h-8 overflow-visible"
      aria-hidden="true"
    >
      <polyline
        fill="none"
        stroke={strokeColor}
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
        points={coords.join(' ')}
      />
    </svg>
  );
};

export const CalmSleeveCards: React.FC<CalmSleeveCardsProps> = ({
  lenses,
  selectedSleeve,
  onSelectSleeve,
}) => {
  const byId = new Map(lenses.map((item) => [item.lens_id, item]));
  const timestamps = lenses
    .map((item) => Date.parse(item.as_of_utc))
    .filter((ts) => !Number.isNaN(ts));
  const latestTimestampMs = timestamps.length > 0 ? Math.max(...timestamps) : null;

  return (
    <section aria-label="Strategy Sleeves" className="grid grid-cols-1 md:grid-cols-3 gap-5">
      {ORDERED_SLEEVES.map((sleeveId) => {
        const card = byId.get(sleeveId);
        const meta = SLEEVE_LABELS[sleeveId];
        const isSelected = selectedSleeve === sleeveId;
        const isAwaiting = !card || card.status === 'AWAITING_NEXT_EOD';
        const cardTs = card ? Date.parse(card.as_of_utc) : Number.NaN;
        const isStaleEpoch =
          Boolean(card?.is_stale_epoch) ||
          (latestTimestampMs !== null &&
            !Number.isNaN(cardTs) &&
            latestTimestampMs - cardTs > 24 * 3600 * 1000);
        const allocationUsd = card?.total_equity_usd ?? (sleeveId === 'balanced' ? 30000 : 35000);
        const returnPct = card?.cumulative_return_pct ?? 0;
        const openPositions = card?.open_positions_count ?? 0;
        const volatilityLabel = card?.volatility_label ?? 'Moderate Vol';
        const sparkline = card?.sparkline_series ?? [allocationUsd, allocationUsd];
        const isPositive = returnPct >= 0;

        return (
          <button
            key={sleeveId}
            type="button"
            onClick={() => onSelectSleeve(sleeveId)}
            aria-pressed={isSelected}
            className={`text-left rounded-2xl p-6 transition-all cursor-pointer bg-[#14171F] border ${
              isSelected
                ? 'border-[#22D3EE] shadow-[0_0_0_1px_rgba(34,211,238,0.35),0_10px_30px_-15px_rgba(34,211,238,0.35)]'
                : 'border-white/[0.07] hover:border-white/[0.16]'
            }`}
          >
            {/* Card Header: Sleeve Name (Weight %) + Status / Return % */}
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="flex items-center gap-2">
                  <h2 className="text-sm font-semibold text-slate-100">
                    {meta.title}
                  </h2>
                  <span className="font-mono-tabular text-xs text-slate-400">
                    ({card?.target_weight_pct ? `${card.target_weight_pct}%` : meta.weightLabel})
                  </span>
                </div>
                {isAwaiting ? (
                  <span className="inline-block mt-1.5 text-[11px] font-mono-tabular text-amber-300/90">
                    AWAITING_NEXT_EOD
                  </span>
                ) : isStaleEpoch ? (
                  <span className="inline-block mt-1.5 px-2 py-0.5 rounded bg-amber-500/10 border border-amber-400/25 text-[11px] font-mono-tabular text-amber-300/90">
                    Stale Epoch (Resyncing)
                  </span>
                ) : null}
              </div>

              <span
                className={`font-mono-tabular text-sm font-semibold ${
                  isPositive ? 'text-emerald-400' : 'text-rose-400'
                }`}
              >
                {formatSignedPct(returnPct)}
              </span>
            </div>

            {/* Allocation USD + Minimal Sparkline */}
            <div className="mt-5 flex items-end justify-between gap-3">
              <div>
                <p className="text-[11px] uppercase tracking-wider text-slate-500">
                  Allocation
                </p>
                <p className="mt-0.5 font-mono-tabular text-xl font-semibold text-slate-100">
                  {formatUsd(allocationUsd)}
                </p>
              </div>
              <MinimalSparkline points={sparkline} positive={isPositive} />
            </div>

            {/* Footer Metadata: Open Positions + Parking Badge / Volatility Label */}
            <div className="mt-5 pt-4 border-t border-white/[0.06] flex items-center justify-between gap-2 text-xs text-slate-400">
              <span className="font-mono-tabular">
                {openPositions} {openPositions === 1 ? 'position' : 'positions'}
              </span>
              {card?.cash_parking &&
              card.cash_parking.spy_amount + card.cash_parking.sgov_amount > 0 ? (
                <span className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-400/25 font-mono-tabular text-[10px] font-semibold tracking-wide text-[#22D3EE]">
                  {card.cash_parking.mode === '50_SPY_50_SGOV'
                    ? 'PARKED 50/50'
                    : 'PARKED SGOV'}
                </span>
              ) : (
                <span className="text-slate-500">{volatilityLabel}</span>
              )}
            </div>
          </button>
        );
      })}
    </section>
  );
};
