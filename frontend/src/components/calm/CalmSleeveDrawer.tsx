import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, ShieldCheck, X } from 'lucide-react';
import {
  CalmLensComparisonCardDTO,
  CalmPortfolioSummaryResponse,
  CalmSleeveId,
  MarketRegimeState,
} from '../../types/sirix';

interface CalmSleeveDrawerProps {
  sleeveId: CalmSleeveId | null;
  card: CalmLensComparisonCardDTO | null;
  summary: CalmPortfolioSummaryResponse | null;
  regimeState: MarketRegimeState;
  cashParkingMode: string;
  onClose: () => void;
}

const SLEEVE_NAMES: Record<CalmSleeveId, string> = {
  balanced: 'Balanced',
  trend_rider: 'TrendRider',
  rocket: 'Rocket V3',
};

function formatUsd(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(value);
}

function formatPrice(value: number): string {
  return `$${value.toFixed(2)}`;
}

function formatSignedPct(value: number): string {
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(2)}%`;
}

function formatCashParkingLabel(mode: string): string {
  if (mode === '50_SPY_50_SGOV') return '50% SPY / 50% SGOV';
  return mode.replace(/_/g, ' ');
}

export const CalmSleeveDrawer: React.FC<CalmSleeveDrawerProps> = ({
  sleeveId,
  card,
  summary,
  regimeState,
  cashParkingMode,
  onClose,
}) => {
  const [expandedTicker, setExpandedTicker] = useState<string | null>(null);

  useEffect(() => {
    setExpandedTicker(null);
  }, [sleeveId]);

  useEffect(() => {
    if (!sleeveId) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [sleeveId, onClose]);

  if (!sleeveId) return null;

  const sleeveName = SLEEVE_NAMES[sleeveId];
  const totalEquityUsd =
    summary?.total_equity_usd ??
    card?.total_equity_usd ??
    (sleeveId === 'balanced' ? 30000 : 35000);
  const returnPct = summary?.cumulative_return_pct ?? card?.cumulative_return_pct ?? 0;
  const positions = summary?.positions ?? [];
  const openCount = summary?.open_positions_count ?? card?.open_positions_count ?? positions.length;
  const isPositive = returnPct >= 0;

  const investedUsd =
    card?.invested_capital_usd ??
    positions.reduce((sum, p) => sum + p.current_price * p.shares, 0);
  const parkedCashUsd =
    card?.cash_balance_usd ?? Math.max(0, totalEquityUsd - investedUsd);
  const safeTotal = Math.max(1, investedUsd + parkedCashUsd);
  const activeEquityPct = Math.min(100, Math.max(0, (investedUsd / safeTotal) * 100));
  const parkedCashPct = Math.max(0, 100 - activeEquityPct);

  const volatilityLabel = card?.volatility_label ?? 'Moderate Vol';
  const parkingLabel = formatCashParkingLabel(
    summary?.cash_parking_mode || cashParkingMode || '50_SPY_50_SGOV'
  );

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label={`${sleeveName} Deep Dive`}
    >
      {/* Dimmed Backdrop */}
      <div
        className="fixed inset-0 bg-black/55 backdrop-blur-[2px] transition-opacity"
        onClick={onClose}
      />

      {/* Elevated Right Slide-Over Panel */}
      <aside className="relative z-10 w-full max-w-lg h-full bg-[#13161E] border-l border-white/[0.09] shadow-2xl flex flex-col">
        {/* Drawer Header */}
        <div className="px-6 py-5 border-b border-white/[0.07] flex items-start justify-between gap-4">
          <div className="space-y-2">
            <h2 className="text-base font-semibold text-slate-100 tracking-tight">
              {sleeveName} — Deep Dive
            </h2>
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <span className="font-mono-tabular text-sm font-semibold text-slate-100">
                {formatUsd(totalEquityUsd)}
              </span>
              <span
                className={`font-mono-tabular font-semibold px-2 py-0.5 rounded-full border ${
                  isPositive
                    ? 'bg-emerald-500/10 text-emerald-400 border-emerald-400/25'
                    : 'bg-rose-500/10 text-rose-400 border-rose-400/25'
                }`}
              >
                {formatSignedPct(returnPct)}
              </span>
              <span className="font-mono-tabular text-slate-400">
                {openCount} {openCount === 1 ? 'position' : 'positions'}
              </span>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close drawer"
            className="p-2 rounded-lg border border-white/[0.07] text-slate-400 hover:text-slate-100 hover:border-white/[0.16] transition-colors cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Drawer Body */}
        <div className="flex-1 overflow-y-auto px-6 py-6 space-y-6">
          {/* Allocation Bar: Active Equity vs Parked Cash */}
          <div className="rounded-xl border border-white/[0.07] bg-[#0F1115] p-4 space-y-3">
            <div className="flex items-center justify-between text-xs">
              <span className="text-slate-300 font-medium">
                Active Equity{' '}
                <span className="font-mono-tabular text-[#22D3EE] ml-1">
                  {activeEquityPct.toFixed(0)}%
                </span>
              </span>
              <span className="text-slate-400">
                Parked Cash{' '}
                <span className="font-mono-tabular text-slate-300 ml-1">
                  {parkedCashPct.toFixed(0)}%
                </span>
              </span>
            </div>

            <div className="h-2 w-full rounded-full bg-white/[0.06] overflow-hidden flex">
              <div
                className="h-full bg-[#22D3EE] transition-all duration-300"
                style={{ width: `${activeEquityPct}%` }}
              />
              <div
                className="h-full bg-slate-600/70 transition-all duration-300"
                style={{ width: `${parkedCashPct}%` }}
              />
            </div>

            <div className="flex items-center justify-between text-[11px] font-mono-tabular text-slate-500">
              <span>{formatUsd(investedUsd)} deployed</span>
              <span>{formatUsd(parkedCashUsd)} parked</span>
            </div>

            {parkedCashUsd > 0 && (() => {
              const cp = summary?.cash_parking ?? card?.cash_parking;
              const spyUsd = cp ? cp.spy_amount : parkedCashUsd * 0.5;
              const sgovUsd = cp ? cp.sgov_amount : parkedCashUsd * 0.5;
              const dailyPnl = cp?.parking_pnl_daily;
              return (
                <div className="pt-2.5 border-t border-white/[0.06] grid grid-cols-2 gap-2 text-[11px] font-mono-tabular">
                  <div className="flex items-center justify-between px-2.5 py-1.5 rounded-lg bg-[#14171F] border border-white/[0.06]">
                    <span className="text-slate-400">Parked SPY</span>
                    <span className="text-slate-100 font-semibold">{formatUsd(spyUsd)}</span>
                  </div>
                  <div className="flex items-center justify-between px-2.5 py-1.5 rounded-lg bg-[#14171F] border border-white/[0.06]">
                    <span className="text-slate-400">Parked SGOV</span>
                    <span className="text-slate-100 font-semibold">{formatUsd(sgovUsd)}</span>
                  </div>
                  {dailyPnl !== null && dailyPnl !== undefined && (
                    <div className="col-span-2 flex items-center justify-between px-2.5 py-1 text-[10px] text-slate-400">
                      <span>Parking Daily P&amp;L</span>
                      <span className={dailyPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                        {dailyPnl >= 0 ? '+' : ''}
                        {formatUsd(dailyPnl)}
                      </span>
                    </div>
                  )}
                </div>
              );
            })()}
          </div>

          {/* Compact 4-Column Active Positions Table (or Zero-Positions Empty State) */}
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-medium uppercase tracking-[0.14em] text-slate-400">
                Active Positions
              </h3>
              <span className="text-[11px] text-slate-500">
                Click row for entry &amp; stop details
              </span>
            </div>

            {positions.length === 0 ? (
              <div className="rounded-xl border border-white/[0.07] bg-[#0F1115] p-6 text-center space-y-2.5">
                <div className="inline-flex items-center justify-center w-9 h-9 rounded-full bg-emerald-500/10 border border-emerald-400/20 text-emerald-400">
                  <ShieldCheck className="w-4 h-4" />
                </div>
                <p className="text-sm font-medium text-slate-200">
                  0 Active Positions — Defensive Cash Posture
                </p>
                <p className="text-xs text-slate-400 leading-relaxed max-w-sm mx-auto">
                  Regime Gate ({regimeState}) or strict entry filters hold this sleeve in cash.
                  Capital is automatically parked in{' '}
                  <span className="font-mono-tabular text-slate-200">{parkingLabel}</span>.
                </p>
              </div>
            ) : (
              <div className="rounded-xl border border-white/[0.07] bg-[#0F1115] overflow-hidden">
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="border-b border-white/[0.07] text-[11px] uppercase tracking-wider text-slate-500">
                      <th className="py-2.5 pl-4 pr-2 font-medium">Ticker</th>
                      <th className="py-2.5 px-2 font-medium text-right">Weight %</th>
                      <th className="py-2.5 px-2 font-medium text-right">P&amp;L %</th>
                      <th className="py-2.5 pl-2 pr-4 font-medium text-right">Stop Distance</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.05] text-xs">
                    {positions.map((pos) => {
                      const isExpanded = expandedTicker === pos.ticker;
                      const pnlPos = pos.unrealized_pnl_pct >= 0;
                      const stopSign = pos.stop_distance_pct > 0 ? '+' : '';
                      const tooltipText = `Entry ${formatPrice(pos.entry_price)} • Current ${formatPrice(pos.current_price)} • Shares ${pos.shares} • Stop ${formatPrice(pos.ratchet_stop_price)}`;

                      return (
                        <React.Fragment key={pos.ticker}>
                          <tr
                            title={tooltipText}
                            onClick={() =>
                              setExpandedTicker(isExpanded ? null : pos.ticker)
                            }
                            className="hover:bg-white/[0.03] transition-colors cursor-pointer"
                          >
                            <td className="py-3 pl-4 pr-2 font-mono-tabular font-semibold text-slate-100">
                              <span className="inline-flex items-center gap-1.5">
                                {isExpanded ? (
                                  <ChevronDown className="w-3.5 h-3.5 text-[#22D3EE]" />
                                ) : (
                                  <ChevronRight className="w-3.5 h-3.5 text-slate-500" />
                                )}
                                {pos.ticker}
                              </span>
                            </td>
                            <td className="py-3 px-2 text-right font-mono-tabular text-slate-300">
                              {pos.weight_pct.toFixed(1)}%
                            </td>
                            <td
                              className={`py-3 px-2 text-right font-mono-tabular font-semibold ${
                                pnlPos ? 'text-emerald-400' : 'text-rose-400'
                              }`}
                            >
                              {formatSignedPct(pos.unrealized_pnl_pct)}
                            </td>
                            <td className="py-3 pl-2 pr-4 text-right">
                              <span className="inline-flex items-center px-2 py-0.5 rounded-md bg-white/[0.05] border border-white/[0.08] font-mono-tabular text-[11px] text-slate-300">
                                {stopSign}
                                {pos.stop_distance_pct.toFixed(1)}% Stop
                              </span>
                            </td>
                          </tr>

                          {isExpanded && (
                            <tr className="bg-white/[0.02]">
                              <td colSpan={4} className="px-4 py-3">
                                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-[11px]">
                                  <div>
                                    <span className="block text-slate-500">Entry Price</span>
                                    <span className="font-mono-tabular text-slate-200">
                                      {formatPrice(pos.entry_price)}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="block text-slate-500">Current Price</span>
                                    <span className="font-mono-tabular text-slate-200">
                                      {formatPrice(pos.current_price)}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="block text-slate-500">Shares</span>
                                    <span className="font-mono-tabular text-slate-200">
                                      {pos.shares}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="block text-slate-500">Ratchet Stop</span>
                                    <span className="font-mono-tabular text-slate-200">
                                      {formatPrice(pos.ratchet_stop_price)}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="block text-slate-500">Entry Date</span>
                                    <span className="font-mono-tabular text-slate-300">
                                      {pos.entry_date}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="block text-slate-500">Unrealized P&amp;L</span>
                                    <span
                                      className={`font-mono-tabular ${
                                        pnlPos ? 'text-emerald-400' : 'text-rose-400'
                                      }`}
                                    >
                                      {formatUsd(pos.unrealized_pnl_usd)}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="block text-slate-500">R-Multiple</span>
                                    <span className="font-mono-tabular text-slate-200">
                                      {pos.unrealized_r_multiple >= 0 ? '+' : ''}
                                      {pos.unrealized_r_multiple.toFixed(2)}R
                                    </span>
                                  </div>
                                  <div>
                                    <span className="block text-slate-500">Take Profit</span>
                                    <span className="font-mono-tabular text-slate-300">
                                      {pos.take_profit_price !== null
                                        ? formatPrice(pos.take_profit_price)
                                        : 'Uncapped'}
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
          </div>
        </div>

        {/* Footer Status Strip */}
        <div className="px-6 py-4 border-t border-white/[0.07] bg-[#0F1115] flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono-tabular text-slate-400">
          <span>{volatilityLabel}</span>
          <span>Regime: {regimeState}</span>
          <span className="text-slate-300">Cash Parking: {parkingLabel}</span>
        </div>
      </aside>
    </div>
  );
};
