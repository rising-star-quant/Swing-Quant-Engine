import React, { useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, ShieldCheck } from 'lucide-react';
import {
  CalmActivePositionDTO,
  CalmLensComparisonCardDTO,
  CalmPortfolioSummaryResponse,
  CalmSleeveId,
  MarketRegimeState,
} from '../../types/sirix';

interface CalmPositionsTabProps {
  lenses: CalmLensComparisonCardDTO[];
  summaries: Partial<Record<CalmSleeveId, CalmPortfolioSummaryResponse>>;
  regimeState: MarketRegimeState;
  cashParkingMode: string;
}

const SLEEVE_LABELS: Record<CalmSleeveId, string> = {
  balanced: 'Balanced',
  trend_rider: 'TrendRider',
  rocket: 'Rocket V3',
};

const SLEEVE_ORDER: CalmSleeveId[] = ['balanced', 'trend_rider', 'rocket'];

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

export const CalmPositionsTab: React.FC<CalmPositionsTabProps> = ({
  lenses,
  summaries,
  regimeState,
  cashParkingMode,
}) => {
  const [expandedKey, setExpandedKey] = useState<string | null>(null);

  const consolidated = useMemo(() => {
    const rows: { key: string; sleeveId: CalmSleeveId; position: CalmActivePositionDTO }[] = [];
    for (const sleeveId of SLEEVE_ORDER) {
      const sum = summaries[sleeveId];
      if (!sum) continue;
      for (const pos of sum.positions) {
        rows.push({
          key: `${sleeveId}:${pos.ticker}`,
          sleeveId,
          position: pos,
        });
      }
    }
    return rows.sort((a, b) => b.position.weight_pct - a.position.weight_pct);
  }, [summaries]);

  const cashMetrics = useMemo(() => {
    const totalEquity = lenses.reduce((acc, c) => acc + c.total_equity_usd, 0);
    const totalCash = lenses.reduce((acc, c) => acc + c.cash_balance_usd, 0);
    const cashPct = totalEquity > 0 ? (totalCash / totalEquity) * 100 : 100;
    const spyAlloc = lenses.reduce(
      (acc, c) => acc + (c.cash_parking ? c.cash_parking.spy_amount : c.cash_balance_usd * 0.5),
      0
    );
    const sgovAlloc = lenses.reduce(
      (acc, c) => acc + (c.cash_parking ? c.cash_parking.sgov_amount : c.cash_balance_usd * 0.5),
      0
    );
    return {
      totalEquity,
      totalCash,
      cashPct,
      spyAlloc,
      sgovAlloc,
    };
  }, [lenses]);

  const parkingLabel =
    cashParkingMode === '50_SPY_50_SGOV'
      ? '50% SPY / 50% SGOV'
      : cashParkingMode.replace(/_/g, ' ');

  return (
    <div className="space-y-6">
      {/* Cash Parking Allocation Summary */}
      <section className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="space-y-1">
          <p className="text-xs font-medium uppercase tracking-[0.14em] text-slate-400">
            Idle Cash Parking
          </p>
          <p className="text-sm text-slate-200">
            <span className="font-mono-tabular font-semibold text-slate-100">
              {formatUsd(cashMetrics.totalCash)}
            </span>{' '}
            <span className="font-mono-tabular text-xs text-slate-400">
              ({cashMetrics.cashPct.toFixed(1)}% of portfolio)
            </span>{' '}
            parked in <span className="font-mono-tabular text-[#22D3EE]">{parkingLabel}</span>
          </p>
        </div>

        {cashMetrics.totalCash > 0 && (
          <div className="flex flex-wrap items-center gap-3 text-xs font-mono-tabular text-slate-400">
            <span className="px-3 py-1.5 rounded-lg bg-[#0F1115] border border-white/[0.06]">
              Parked SPY: <strong className="text-slate-100">{formatUsd(cashMetrics.spyAlloc)}</strong>
            </span>
            <span className="px-3 py-1.5 rounded-lg bg-[#0F1115] border border-white/[0.06]">
              Parked SGOV: <strong className="text-slate-100">{formatUsd(cashMetrics.sgovAlloc)}</strong>
            </span>
          </div>
        )}
      </section>

      {/* Consolidated Open Positions Table (5 Columns) */}
      <section className="rounded-2xl border border-white/[0.07] bg-[#14171F] overflow-hidden">
        <div className="px-6 py-4 border-b border-white/[0.07] flex items-center justify-between">
          <h1 className="text-sm font-semibold text-slate-100">
            Open Positions ({consolidated.length})
          </h1>
          <span className="text-xs font-mono-tabular text-slate-500">
            Read-Only • Zero-Override
          </span>
        </div>

        {consolidated.length === 0 ? (
          <div className="p-10 text-center space-y-3">
            <div className="inline-flex items-center justify-center w-10 h-10 rounded-full bg-emerald-500/10 border border-emerald-400/20 text-emerald-400">
              <ShieldCheck className="w-5 h-5" />
            </div>
            <p className="text-sm font-medium text-slate-200">
              No Open Equity Positions Across Sleeves
            </p>
            <p className="text-xs text-slate-400 max-w-md mx-auto leading-relaxed">
              Active regime gate (<span className="font-mono-tabular text-slate-200">{regimeState}</span>) or
              entry selectivity filters currently hold 0 positions. All idle capital is parked in{' '}
              <span className="font-mono-tabular text-slate-200">{parkingLabel}</span>.
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-white/[0.07] text-[11px] uppercase tracking-wider text-slate-500">
                  <th className="py-3 pl-6 pr-3 font-medium">Ticker</th>
                  <th className="py-3 px-3 font-medium">Sleeve</th>
                  <th className="py-3 px-3 font-medium text-right">Weight %</th>
                  <th className="py-3 px-3 font-medium text-right">P&amp;L %</th>
                  <th className="py-3 pl-3 pr-6 font-medium text-right">Stop Distance</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05] text-xs">
                {consolidated.map(({ key, sleeveId, position }) => {
                  const isExpanded = expandedKey === key;
                  const pnlPos = position.unrealized_pnl_pct >= 0;
                  const stopSign = position.stop_distance_pct > 0 ? '+' : '';

                  return (
                    <React.Fragment key={key}>
                      <tr
                        onClick={() => setExpandedKey(isExpanded ? null : key)}
                        className="hover:bg-white/[0.03] transition-colors cursor-pointer"
                      >
                        <td className="py-3.5 pl-6 pr-3 font-mono-tabular font-semibold text-slate-100">
                          <span className="inline-flex items-center gap-1.5">
                            {isExpanded ? (
                              <ChevronDown className="w-3.5 h-3.5 text-[#22D3EE]" />
                            ) : (
                              <ChevronRight className="w-3.5 h-3.5 text-slate-500" />
                            )}
                            {position.ticker}
                          </span>
                        </td>
                        <td className="py-3.5 px-3 text-slate-300">
                          {SLEEVE_LABELS[sleeveId]}
                        </td>
                        <td className="py-3.5 px-3 text-right font-mono-tabular text-slate-300">
                          {position.weight_pct.toFixed(1)}%
                        </td>
                        <td
                          className={`py-3.5 px-3 text-right font-mono-tabular font-semibold ${
                            pnlPos ? 'text-emerald-400' : 'text-rose-400'
                          }`}
                        >
                          {formatSignedPct(position.unrealized_pnl_pct)}
                        </td>
                        <td className="py-3.5 pl-3 pr-6 text-right">
                          <span className="inline-flex items-center px-2.5 py-0.5 rounded-md bg-white/[0.05] border border-white/[0.08] font-mono-tabular text-[11px] text-slate-300">
                            {stopSign}
                            {position.stop_distance_pct.toFixed(1)}% Stop
                          </span>
                        </td>
                      </tr>

                      {isExpanded && (
                        <tr className="bg-[#0F1115]/80">
                          <td colSpan={5} className="px-6 py-3">
                            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-[11px]">
                              <div>
                                <span className="block text-slate-500">Entry</span>
                                <span className="font-mono-tabular text-slate-200">
                                  ${position.entry_price.toFixed(2)} ({position.entry_date})
                                </span>
                              </div>
                              <div>
                                <span className="block text-slate-500">Current</span>
                                <span className="font-mono-tabular text-slate-200">
                                  ${position.current_price.toFixed(2)}
                                </span>
                              </div>
                              <div>
                                <span className="block text-slate-500">Shares</span>
                                <span className="font-mono-tabular text-slate-200">
                                  {position.shares}
                                </span>
                              </div>
                              <div>
                                <span className="block text-slate-500">Ratchet Stop</span>
                                <span className="font-mono-tabular text-slate-200">
                                  ${position.ratchet_stop_price.toFixed(2)}
                                </span>
                              </div>
                              <div>
                                <span className="block text-slate-500">R-Multiple</span>
                                <span className="font-mono-tabular text-slate-200">
                                  {position.unrealized_r_multiple >= 0 ? '+' : ''}
                                  {position.unrealized_r_multiple.toFixed(2)}R
                                </span>
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
};
