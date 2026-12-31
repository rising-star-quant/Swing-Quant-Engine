import React, { useMemo, useState } from 'react';
import { AlertTriangle, Calculator } from 'lucide-react';
import {
  CalmLensComparisonCardDTO,
  CalmSleeveId,
  MarketRegimeState,
} from '../../types/sirix';

interface CalmSleevesTabProps {
  lenses: CalmLensComparisonCardDTO[];
  regimeState: MarketRegimeState;
  onInspectSleeve: (sleeve: CalmSleeveId) => void;
}

type RebalanceModeV2 = 'periodic' | 'deposit_only';
type DisplayCurrency = 'USD' | 'ILS';

const ORDERED_SLEEVES: CalmSleeveId[] = ['balanced', 'trend_rider', 'rocket'];

const SLEEVE_META: Record<
  CalmSleeveId,
  { name: string; defaultWeight: number; stopPolicy: string; throttlePolicy: string }
> = {
  balanced: {
    name: 'Balanced',
    defaultWeight: 0.45,
    stopPolicy: '2.5x ATR Chandelier',
    throttlePolicy: 'Core Defensive / Standard',
  },
  trend_rider: {
    name: 'TrendRider',
    defaultWeight: 0.4,
    stopPolicy: '3.5x ATR Chandelier • Uncapped TP',
    throttlePolicy: 'REGIME_GATED_3TIER',
  },
  rocket: {
    name: 'Rocket V3',
    defaultWeight: 0.15,
    stopPolicy: '+3.5% Stop / -10.5% Cap',
    throttlePolicy: 'High-Growth Momentum',
  },
};

const DRIFT_ALERT_THRESHOLD = 0.05;
const USD_TO_ILS_DISPLAY_RATE = 3.65;

function formatCurrency(valueUsd: number, currency: DisplayCurrency): string {
  const scaled = currency === 'ILS' ? valueUsd * USD_TO_ILS_DISPLAY_RATE : valueUsd;
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency,
    maximumFractionDigits: 0,
  }).format(scaled);
}

function formatSignedPct(val: number): string {
  const sign = val > 0 ? '+' : '';
  return `${sign}${val.toFixed(2)}%`;
}

export const CalmSleevesTab: React.FC<CalmSleevesTabProps> = ({
  lenses,
  regimeState,
  onInspectSleeve,
}) => {
  const [mode, setMode] = useState<RebalanceModeV2>('periodic');
  const [currency, setCurrency] = useState<DisplayCurrency>('USD');
  const [depositInput, setDepositInput] = useState<string>('5000');

  const byId = useMemo(
    () => new Map(lenses.map((l) => [l.lens_id, l])),
    [lenses]
  );

  // Resolve dynamic target weights from backend cards (45/40/15 on PROD, 30/35/35 on STAGING)
  const targetWeights = useMemo<Record<CalmSleeveId, number>>(() => {
    const resolveW = (id: CalmSleeveId): number => {
      const pct = byId.get(id)?.target_weight_pct;
      return pct && pct > 0 ? pct / 100 : SLEEVE_META[id].defaultWeight;
    };
    return {
      balanced: resolveW('balanced'),
      trend_rider: resolveW('trend_rider'),
      rocket: resolveW('rocket'),
    };
  }, [byId]);

  // Client-side >24h epoch drift detection (F04 V2 Section 4.3)
  const latestTimestampMs = useMemo(() => {
    const times = lenses
      .map((l) => Date.parse(l.as_of_utc))
      .filter((t) => !Number.isNaN(t));
    return times.length > 0 ? Math.max(...times) : null;
  }, [lenses]);

  // F04.X Read-Only Dual-Mode Rebalance Calculation (dynamic PROD 45/40/15 or STAGING 30/35/35)
  const rebalanceRows = useMemo(() => {
    const currentValues: Record<CalmSleeveId, number> = {
      balanced: byId.get('balanced')?.total_equity_usd ?? targetWeights.balanced * 100000,
      trend_rider: byId.get('trend_rider')?.total_equity_usd ?? targetWeights.trend_rider * 100000,
      rocket: byId.get('rocket')?.total_equity_usd ?? targetWeights.rocket * 100000,
    };
    const totalEquityUsd =
      currentValues.balanced + currentValues.trend_rider + currentValues.rocket;
    const rawDeposit = Math.max(0, Number.parseFloat(depositInput) || 0);
    const depositUsd =
      currency === 'ILS' ? rawDeposit / USD_TO_ILS_DISPLAY_RATE : rawDeposit;
    const newTotalUsd =
      mode === 'deposit_only' ? totalEquityUsd + depositUsd : totalEquityUsd;

    const deficits: Record<CalmSleeveId, number> = {
      balanced: Math.max(
        0,
        newTotalUsd * targetWeights.balanced - currentValues.balanced
      ),
      trend_rider: Math.max(
        0,
        newTotalUsd * targetWeights.trend_rider - currentValues.trend_rider
      ),
      rocket: Math.max(
        0,
        newTotalUsd * targetWeights.rocket - currentValues.rocket
      ),
    };
    const totalDeficit = deficits.balanced + deficits.trend_rider + deficits.rocket;

    return {
      totalEquityUsd,
      depositUsd,
      newTotalUsd,
      rows: ORDERED_SLEEVES.map((sleeveId) => {
        const targetWeight = targetWeights[sleeveId];
        const currentUsd = currentValues[sleeveId];
        const currentWeight = totalEquityUsd > 0 ? currentUsd / totalEquityUsd : 0;
        const drift = currentWeight - targetWeight;
        const driftAlert = Math.abs(drift) >= DRIFT_ALERT_THRESHOLD - 1e-9;

        let deltaUsd = 0;
        if (mode === 'periodic') {
          deltaUsd = totalEquityUsd * targetWeight - currentUsd;
        } else if (depositUsd > 0 && totalDeficit > 1e-6 && deficits[sleeveId] > 0) {
          deltaUsd = (depositUsd * deficits[sleeveId]) / totalDeficit;
        }

        const action: 'BUY' | 'SELL' | 'HOLD' =
          deltaUsd > 1 ? 'BUY' : deltaUsd < -1 ? 'SELL' : 'HOLD';

        return {
          sleeveId,
          name: SLEEVE_META[sleeveId].name,
          targetWeightPct: targetWeight * 100,
          currentUsd,
          currentWeightPct: currentWeight * 100,
          driftPct: drift * 100,
          driftAlert,
          action,
          deltaUsd: action === 'HOLD' ? 0 : deltaUsd,
        };
      }),
    };
  }, [byId, mode, currency, depositInput]);

  return (
    <div className="space-y-6">
      {/* Comparative 3-Sleeve Breakdown */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 className="text-sm font-semibold text-slate-100">
            Unified Sleeve Comparison
          </h1>
          <span className="text-xs font-mono-tabular text-slate-400">
            Regime Control: <span className="text-slate-200">{regimeState}</span> • REGIME_GATED_3TIER
          </span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
          {ORDERED_SLEEVES.map((sleeveId) => {
            const card = byId.get(sleeveId);
            const meta = SLEEVE_META[sleeveId];
            const cardTs = card ? Date.parse(card.as_of_utc) : Number.NaN;
            const isDrifted =
              Boolean(card?.is_stale_epoch) ||
              (latestTimestampMs !== null &&
                !Number.isNaN(cardTs) &&
                latestTimestampMs - cardTs > 24 * 3600 * 1000);
            const isPositive = (card?.cumulative_return_pct ?? 0) >= 0;

            return (
              <div
                key={sleeveId}
                className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 flex flex-col justify-between space-y-5"
              >
                <div className="space-y-4">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <h2 className="text-sm font-semibold text-slate-100">
                        {meta.name}{' '}
                        <span className="font-mono-tabular text-xs text-slate-400">
                          ({Math.round(meta.defaultWeight * 100)}%)
                        </span>
                      </h2>
                      <p className="mt-1 text-[11px] font-mono-tabular text-slate-500">
                        {meta.throttlePolicy}
                      </p>
                    </div>
                    <span
                      className={`font-mono-tabular text-sm font-semibold ${
                        isPositive ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {formatSignedPct(card?.cumulative_return_pct ?? 0)}
                    </span>
                  </div>

                  {isDrifted && (
                    <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-amber-500/10 border border-amber-400/25 text-[11px] font-mono-tabular text-amber-300">
                      <AlertTriangle className="w-3.5 h-3.5" />
                      Stale Epoch (Resyncing)
                    </div>
                  )}

                  <dl className="grid grid-cols-2 gap-y-3 gap-x-4 text-xs pt-2 border-t border-white/[0.06]">
                    <div>
                      <dt className="text-slate-500 text-[11px]">Current Equity</dt>
                      <dd className="font-mono-tabular text-slate-100 font-medium mt-0.5">
                        {formatCurrency(card?.total_equity_usd ?? meta.defaultWeight * 100000, currency)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 text-[11px]">Genesis Capital</dt>
                      <dd className="font-mono-tabular text-slate-300 mt-0.5">
                        {formatCurrency(card?.initial_equity_usd ?? meta.defaultWeight * 100000, currency)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 text-[11px]">Max Drawdown</dt>
                      <dd className="font-mono-tabular text-rose-400 mt-0.5">
                        {(card?.max_drawdown_pct ?? 0).toFixed(2)}%
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 text-[11px]">Open Positions</dt>
                      <dd className="font-mono-tabular text-slate-200 mt-0.5">
                        {card?.open_positions_count ?? 0}
                      </dd>
                    </div>
                    <div className="col-span-2">
                      <dt className="text-slate-500 text-[11px]">Stop &amp; Cash Parking</dt>
                      <dd className="font-mono-tabular text-slate-300 mt-0.5">
                        {meta.stopPolicy} • 50% SPY / 50% SGOV
                      </dd>
                    </div>
                  </dl>
                </div>

                <button
                  type="button"
                  onClick={() => onInspectSleeve(sleeveId)}
                  className="w-full py-2 rounded-lg border border-white/[0.08] bg-white/[0.03] hover:border-[#22D3EE]/40 hover:text-[#22D3EE] text-xs font-medium text-slate-300 transition-colors cursor-pointer"
                >
                  Open Deep Dive Drawer
                </button>
              </div>
            );
          })}
        </div>
      </section>

      {/* F04.X Read-Only Dual-Mode Rebalance Calculator */}
      <section className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <Calculator className="w-4 h-4 text-[#22D3EE]" />
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Dual-Mode Rebalance Calculator
              </h2>
              <p className="text-xs text-slate-500">
                Advisory only • Target 30% / 35% / 35% • Drift alert at ±5%
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Mode Toggle */}
            <div className="inline-flex rounded-lg bg-[#0F1115] border border-white/[0.07] p-1">
              <button
                type="button"
                onClick={() => setMode('periodic')}
                className={`px-3 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer ${
                  mode === 'periodic'
                    ? 'bg-white/[0.08] text-[#22D3EE]'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Periodic
              </button>
              <button
                type="button"
                onClick={() => setMode('deposit_only')}
                className={`px-3 py-1 rounded-md text-xs font-medium transition-colors cursor-pointer ${
                  mode === 'deposit_only'
                    ? 'bg-white/[0.08] text-[#22D3EE]'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Deposit-Only
              </button>
            </div>

            {/* Currency Toggle (Display Only) */}
            <div className="inline-flex rounded-lg bg-[#0F1115] border border-white/[0.07] p-1">
              {(['USD', 'ILS'] as DisplayCurrency[]).map((cur) => (
                <button
                  key={cur}
                  type="button"
                  onClick={() => setCurrency(cur)}
                  className={`px-2.5 py-1 rounded-md text-xs font-mono-tabular transition-colors cursor-pointer ${
                    currency === cur
                      ? 'bg-white/[0.08] text-slate-100'
                      : 'text-slate-500 hover:text-slate-300'
                  }`}
                >
                  {cur === 'USD' ? '$ USD' : '₪ ILS'}
                </button>
              ))}
            </div>
          </div>
        </div>

        {mode === 'deposit_only' && (
          <div className="flex flex-wrap items-center gap-3 rounded-xl bg-[#0F1115] border border-white/[0.06] px-4 py-3">
            <label
              htmlFor="calm-deposit-input"
              className="text-xs text-slate-400 font-medium"
            >
              Incoming Cash Deposit ({currency})
            </label>
            <input
              id="calm-deposit-input"
              type="number"
              min="0"
              step="500"
              value={depositInput}
              onChange={(e) => setDepositInput(e.target.value)}
              className="w-36 px-3 py-1.5 rounded-lg bg-[#14171F] border border-white/[0.1] font-mono-tabular text-xs text-slate-100 focus:outline-none focus:border-[#22D3EE]"
            />
            <span className="text-[11px] text-slate-500">
              Tax-aware: allocates strictly to underweight sleeves with zero sells.
            </span>
          </div>
        )}

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-white/[0.07] text-[11px] uppercase tracking-wider text-slate-500">
                <th className="py-2.5 pr-3 font-medium">Sleeve</th>
                <th className="py-2.5 px-3 font-medium text-right">Current</th>
                <th className="py-2.5 px-3 font-medium text-right">Target</th>
                <th className="py-2.5 px-3 font-medium text-right">Drift</th>
                <th className="py-2.5 pl-3 font-medium text-right">Suggested Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05]">
              {rebalanceRows.rows.map((row) => (
                <tr key={row.sleeveId}>
                  <td className="py-3 pr-3 font-medium text-slate-200">{row.name}</td>
                  <td className="py-3 px-3 text-right font-mono-tabular text-slate-300">
                    {formatCurrency(row.currentUsd, currency)}{' '}
                    <span className="text-slate-500">({row.currentWeightPct.toFixed(1)}%)</span>
                  </td>
                  <td className="py-3 px-3 text-right font-mono-tabular text-slate-400">
                    {row.targetWeightPct.toFixed(0)}%
                  </td>
                  <td className="py-3 px-3 text-right font-mono-tabular">
                    <span
                      className={
                        row.driftAlert
                          ? 'text-amber-300 font-semibold'
                          : 'text-slate-400'
                      }
                    >
                      {formatSignedPct(row.driftPct)}
                    </span>
                  </td>
                  <td className="py-3 pl-3 text-right font-mono-tabular">
                    {row.action === 'HOLD' ? (
                      <span className="text-slate-500">HOLD</span>
                    ) : (
                      <span
                        className={
                          row.action === 'BUY'
                            ? 'text-emerald-400 font-semibold'
                            : 'text-rose-400 font-semibold'
                        }
                      >
                        {row.action} {formatCurrency(Math.abs(row.deltaUsd), currency)}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
