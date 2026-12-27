import React, { useEffect, useState } from 'react';
import { AlertTriangle, Calculator, RefreshCw } from 'lucide-react';
import { sirixClient } from '../../api/client';
import { RebalanceMode, RebalanceResponse } from '../../types/sirix';

type CurrencySymbol = '$' | '₪';

const SLEEVE_LABELS: Record<string, string> = {
  balanced: 'Balanced',
  trend_rider: 'TrendRider',
  rocket: 'Rocket V3',
};

function fmtCurrency(amount: number, currency: CurrencySymbol): string {
  const absFormatted = Math.abs(amount).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${amount < 0 ? '-' : ''}${currency}${absFormatted}`;
}

export const RebalanceCalculator: React.FC = () => {
  const [mode, setMode] = useState<RebalanceMode>('periodic');
  const [currency, setCurrency] = useState<CurrencySymbol>('$');
  const [depositInput, setDepositInput] = useState<string>('10000');
  const [useManualValues, setUseManualValues] = useState<boolean>(false);
  const [manualValues, setManualValues] = useState<Record<string, string>>({
    balanced: '',
    trend_rider: '',
    rocket: '',
  });
  const [result, setResult] = useState<RebalanceResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const runCalculation = async (
    nextMode: RebalanceMode = mode,
    nextDepositStr: string = depositInput,
    nextUseManual: boolean = useManualValues,
    nextManual: Record<string, string> = manualValues
  ) => {
    setLoading(true);
    setError(null);
    try {
      const depositNum =
        nextMode === 'deposit' ? Math.max(0, Number.parseFloat(nextDepositStr) || 0) : 0;
      let currentValuesPayload: Record<string, number> | undefined;
      if (nextUseManual) {
        currentValuesPayload = {
          balanced: Math.max(0, Number.parseFloat(nextManual.balanced) || 0),
          trend_rider: Math.max(0, Number.parseFloat(nextManual.trend_rider) || 0),
          rocket: Math.max(0, Number.parseFloat(nextManual.rocket) || 0),
        };
      }
      const res = await sirixClient.calculateRebalance({
        mode: nextMode,
        deposit_amount: depositNum,
        ...(currentValuesPayload ? { current_values: currentValuesPayload } : {}),
      });
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Rebalance calculation failed.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void runCalculation('periodic', depositInput, false, manualValues);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleModeSwitch = (nextMode: RebalanceMode) => {
    setMode(nextMode);
    void runCalculation(nextMode, depositInput, useManualValues, manualValues);
  };

  const handleManualToggle = () => {
    const next = !useManualValues;
    if (next && result) {
      const seeded: Record<string, string> = { ...manualValues };
      for (const s of result.sleeves) {
        if (!seeded[s.sleeve]) {
          seeded[s.sleeve] = String(s.current_value);
        }
      }
      setManualValues(seeded);
      setUseManualValues(next);
      void runCalculation(mode, depositInput, next, seeded);
      return;
    }
    setUseManualValues(next);
    void runCalculation(mode, depositInput, next, manualValues);
  };

  return (
    <section
      aria-label="Dual-Mode Rebalance Calculator"
      className="rounded-2xl border sirix-surface p-4 sm:p-5 space-y-4"
    >
      {/* Header + Mode & Currency Toggles */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-[var(--border-subtle)] pb-3">
        <div className="flex items-center gap-2">
          <Calculator className="w-4 h-4 text-[var(--accent-brand)] shrink-0" />
          <h2 className="text-sm sm:text-base font-bold text-[var(--text-primary)]">
            Rebalance Calculator
          </h2>
          <span className="text-[11px] font-mono-tabular px-2 py-0.5 rounded-full bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-muted)]">
            45 / 40 / 15
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Mode Toggle */}
          <div
            role="group"
            aria-label="Rebalance Mode"
            className="inline-flex rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-0.5 text-xs font-semibold"
          >
            <button
              type="button"
              onClick={() => handleModeSwitch('periodic')}
              className={`px-2.5 py-1 rounded-lg transition-colors cursor-pointer ${
                mode === 'periodic'
                  ? 'bg-[var(--accent-brand)] text-white'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              Periodic (%)
            </button>
            <button
              type="button"
              onClick={() => handleModeSwitch('deposit')}
              className={`px-2.5 py-1 rounded-lg transition-colors cursor-pointer ${
                mode === 'deposit'
                  ? 'bg-[var(--accent-brand)] text-white'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              Deposit-Only
            </button>
          </div>

          {/* Currency Toggle */}
          <div
            role="group"
            aria-label="Display Currency"
            className="inline-flex rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-0.5 text-xs font-mono-tabular font-bold"
          >
            {(['$', '₪'] as CurrencySymbol[]).map((sym) => (
              <button
                key={sym}
                type="button"
                onClick={() => setCurrency(sym)}
                className={`px-2 py-1 rounded-lg transition-colors cursor-pointer ${
                  currency === sym
                    ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-sm'
                    : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                }`}
              >
                {sym}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Controls Row: Deposit Amount + Optional Manual Overrides */}
      <div className="flex flex-wrap items-end gap-3">
        {mode === 'deposit' && (
          <label className="flex flex-col gap-1 text-xs text-[var(--text-secondary)]">
            <span>Deposit Amount ({currency})</span>
            <input
              type="number"
              min="0"
              step="100"
              dir="ltr"
              value={depositInput}
              onChange={(e) => setDepositInput(e.target.value)}
              className="w-36 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] px-3 py-1.5 text-sm font-mono-tabular text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-brand)]"
            />
          </label>
        )}

        <button
          type="button"
          onClick={handleManualToggle}
          className={`px-3 py-1.5 rounded-xl border text-xs font-semibold transition-colors cursor-pointer ${
            useManualValues
              ? 'border-[var(--accent-brand)] text-[var(--accent-brand)] bg-[var(--bg-canvas)]'
              : 'border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          }`}
        >
          {useManualValues ? 'Using Manual Values (Blink)' : 'Manual Overrides (Blink)'}
        </button>

        <button
          type="button"
          disabled={loading}
          onClick={() => void runCalculation(mode, depositInput, useManualValues, manualValues)}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-[var(--accent-brand)] text-white text-xs font-semibold hover:opacity-90 disabled:opacity-50 cursor-pointer"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Calculate
        </button>
      </div>

      {/* Optional Manual Sleeve Inputs */}
      {useManualValues && (
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 p-3 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)]">
          {(['balanced', 'trend_rider', 'rocket'] as const).map((key) => (
            <label key={key} className="flex flex-col gap-1 text-xs text-[var(--text-secondary)]">
              <span>
                {SLEEVE_LABELS[key]} ({currency})
              </span>
              <input
                type="number"
                min="0"
                step="100"
                dir="ltr"
                value={manualValues[key] ?? ''}
                onChange={(e) =>
                  setManualValues((prev) => ({ ...prev, [key]: e.target.value }))
                }
                className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-subtle)] px-2.5 py-1.5 text-sm font-mono-tabular text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-brand)]"
              />
            </label>
          ))}
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-red-500/35 bg-red-500/10 px-3 py-2 text-xs text-[var(--semantic-crimson)]">
          {error}
        </div>
      )}

      {/* Results Table */}
      {result && (
        <div className="space-y-2.5">
          <div className="overflow-x-auto rounded-xl border border-[var(--border-subtle)]">
            <table className="w-full text-xs font-mono-tabular">
              <thead className="bg-[var(--bg-canvas)] text-[var(--text-muted)] border-b border-[var(--border-subtle)]">
                <tr>
                  <th className="text-start px-3 py-2 font-semibold">Sleeve</th>
                  <th className="text-end px-3 py-2 font-semibold">Current</th>
                  <th className="text-end px-3 py-2 font-semibold">Cur %</th>
                  <th className="text-end px-3 py-2 font-semibold">Target %</th>
                  <th className="text-end px-3 py-2 font-semibold">Drift %</th>
                  <th className="text-end px-3 py-2 font-semibold">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {result.sleeves.map((row) => {
                  const driftPts = row.drift_pct * 100;
                  const actionColor =
                    row.action === 'BUY'
                      ? 'text-[var(--semantic-emerald)]'
                      : row.action === 'SELL'
                        ? 'text-[var(--semantic-crimson)]'
                        : 'text-[var(--text-muted)]';

                  return (
                    <tr key={row.sleeve} className="bg-[var(--bg-surface)]/40">
                      <td className="px-3 py-2.5 font-sans font-semibold text-[var(--text-primary)]">
                        {SLEEVE_LABELS[row.sleeve] || row.sleeve}
                      </td>
                      <td dir="ltr" className="text-end px-3 py-2.5 text-[var(--text-primary)]">
                        {fmtCurrency(row.current_value, currency)}
                      </td>
                      <td dir="ltr" className="text-end px-3 py-2.5 text-[var(--text-secondary)]">
                        {(row.current_pct * 100).toFixed(1)}%
                      </td>
                      <td dir="ltr" className="text-end px-3 py-2.5 text-[var(--text-muted)]">
                        {(row.target_pct * 100).toFixed(1)}%
                      </td>
                      <td dir="ltr" className="text-end px-3 py-2.5">
                        <span className="inline-flex items-center justify-end gap-1">
                          <span
                            className={
                              row.drift_alert
                                ? 'text-amber-400 font-bold'
                                : 'text-[var(--text-secondary)]'
                            }
                          >
                            {driftPts >= 0 ? '+' : ''}
                            {driftPts.toFixed(1)}%
                          </span>
                          {row.drift_alert && (
                            <span
                              title="Drift >= 5% threshold"
                              className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded-full text-[10px] font-bold bg-amber-500/15 text-amber-400 border border-amber-500/35"
                            >
                              <AlertTriangle className="w-2.5 h-2.5" />
                              5%+
                            </span>
                          )}
                        </span>
                      </td>
                      <td dir="ltr" className={`text-end px-3 py-2.5 font-bold ${actionColor}`}>
                        {row.action === 'HOLD'
                          ? 'HOLD'
                          : `${row.action} ${fmtCurrency(Math.abs(row.amount), currency)}`}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div
            dir="ltr"
            className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono-tabular text-[var(--text-muted)] px-1"
          >
            <span>Total Equity: {fmtCurrency(result.total_equity, currency)}</span>
            {result.mode === 'deposit' && (
              <span>
                Deposit: {fmtCurrency(result.deposit_amount, currency)} → Post-Deposit:{' '}
                {fmtCurrency(result.new_total, currency)}
              </span>
            )}
          </div>
        </div>
      )}
    </section>
  );
};
