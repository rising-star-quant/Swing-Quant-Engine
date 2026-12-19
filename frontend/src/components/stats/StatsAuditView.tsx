import React, { useEffect, useMemo, useState } from 'react';
import { RefreshCw, AlertTriangle } from 'lucide-react';
import {
  AuditLensFilter,
  AuditLogResponse,
  ClosedTradeRecord,
  DeskResponse,
  ExitReasonCode,
  StyleLensId,
} from '../../types/sirix';
import { sirixClient } from '../../api/client';
import { fmtPct, LENS_META, LENS_ORDER } from '../desk/deskUtils';

interface StatsAuditViewProps {
  desk: DeskResponse | null;
  loadingDesk: boolean;
}

type ReasonFilter = 'all' | 'TAKE_PROFIT_HIT' | 'CHANDELIER_STOP_HIT' | 'TIME_BARRIER_EXPIRED';

function formatExitReason(code: ExitReasonCode): string {
  switch (code) {
    case 'TAKE_PROFIT_HIT':
      return 'Take Profit';
    case 'CHANDELIER_STOP_HIT':
      return 'Chandelier / Stop';
    case 'TIME_BARRIER_EXPIRED':
      return 'Time Barrier';
    case 'EARNINGS_BLACKOUT_EXIT':
      return 'Earnings Blackout';
    case 'KILL_SWITCH_LIQUIDATION':
      return 'Kill-Switch';
    case 'EPOCH_RESET_LIQUIDATION':
      return 'Epoch Reset';
    default:
      return String(code);
  }
}

export const StatsAuditView: React.FC<StatsAuditViewProps> = ({ desk, loadingDesk }) => {
  const [audit, setAudit] = useState<AuditLogResponse | null>(null);
  const [loadingAudit, setLoadingAudit] = useState<boolean>(true);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [lensFilter, setLensFilter] = useState<AuditLensFilter>('all');
  const [reasonFilter, setReasonFilter] = useState<ReasonFilter>('all');

  const fetchAudit = async () => {
    setLoadingAudit(true);
    setAuditError(null);
    try {
      const res = await sirixClient.getAuditLog('all');
      setAudit(res);
    } catch (err) {
      setAuditError(err instanceof Error ? err.message : 'Failed to load closed trades audit log.');
    } finally {
      setLoadingAudit(false);
    }
  };

  useEffect(() => {
    void fetchAudit();
  }, []);

  const filteredTrades = useMemo(() => {
    if (!audit) return [];
    return audit.trades.filter((tr: ClosedTradeRecord) => {
      if (tr.exit_reason === 'EPOCH_RESET_LIQUIDATION') return false;
      if (lensFilter !== 'all' && tr.lens_id !== lensFilter) return false;
      if (reasonFilter !== 'all' && tr.exit_reason !== reasonFilter) return false;
      return true;
    });
  }, [audit, lensFilter, reasonFilter]);

  return (
    <div className="space-y-5">
      {/* 1. Comparative 3-Lens KPI Matrix (Percentages Only, V2-04 Section 2) */}
      <section className="rounded-2xl border sirix-surface p-4 sm:p-5 space-y-3">
        <div>
          <h1 className="text-base font-bold text-[var(--text-primary)]">
            Comparative Lens Performance (%)
          </h1>
          <p className="text-xs text-[var(--text-secondary)]">
            Live multi-lens statistics across Sniper, Balanced, and Trend Rider (percentages only)
          </p>
        </div>

        {loadingDesk || !desk ? (
          <div className="h-56 rounded-xl bg-[var(--bg-canvas)] animate-pulse" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs sm:text-sm border-collapse min-w-[480px]">
              <thead>
                <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                  <th className="py-2.5 text-start font-medium">Metric</th>
                  {LENS_ORDER.map((lid) => (
                    <th key={lid} className="py-2.5 text-center font-bold text-[var(--text-primary)]">
                      <span className="inline-flex items-center gap-1.5">
                        <span
                          className="w-2.5 h-2.5 rounded-full"
                          style={{ backgroundColor: LENS_META[lid].colorVar }}
                        />
                        {LENS_META[lid].name}
                      </span>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="font-mono-tabular">
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Cumulative Return</td>
                  {LENS_ORDER.map((lid) => {
                    const v = desk.lenses[lid].cumulative_return_pct;
                    return (
                      <td
                        key={lid}
                        dir="ltr"
                        className="py-2.5 text-center font-bold"
                        style={{
                          color: v >= 0 ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)',
                        }}
                      >
                        {fmtPct(v)}
                      </td>
                    );
                  })}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Daily Change (EOD)</td>
                  {LENS_ORDER.map((lid) => {
                    const v = desk.lenses[lid].daily_return_pct;
                    return (
                      <td
                        key={lid}
                        dir="ltr"
                        className="py-2.5 text-center"
                        style={{
                          color: v >= 0 ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)',
                        }}
                      >
                        {fmtPct(v)}
                      </td>
                    );
                  })}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Max Drawdown</td>
                  {LENS_ORDER.map((lid) => (
                    <td
                      key={lid}
                      dir="ltr"
                      className="py-2.5 text-center font-semibold text-[var(--semantic-crimson)]"
                    >
                      {fmtPct(desk.lenses[lid].max_drawdown_pct, false)}
                    </td>
                  ))}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Win Rate</td>
                  {LENS_ORDER.map((lid) => (
                    <td key={lid} dir="ltr" className="py-2.5 text-center font-semibold">
                      {desk.lenses[lid].win_rate_pct.toFixed(1)}%
                    </td>
                  ))}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Avg Winner</td>
                  {LENS_ORDER.map((lid) => (
                    <td
                      key={lid}
                      dir="ltr"
                      className="py-2.5 text-center text-[var(--semantic-emerald)]"
                    >
                      {fmtPct(desk.lenses[lid].avg_winner_pct)}
                    </td>
                  ))}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Avg Loser</td>
                  {LENS_ORDER.map((lid) => (
                    <td
                      key={lid}
                      dir="ltr"
                      className="py-2.5 text-center text-[var(--semantic-crimson)]"
                    >
                      {fmtPct(desk.lenses[lid].avg_loser_pct, false)}
                    </td>
                  ))}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Avg Hold Duration</td>
                  {LENS_ORDER.map((lid) => (
                    <td key={lid} dir="ltr" className="py-2.5 text-center">
                      {desk.lenses[lid].avg_hold_days.toFixed(1)}d
                    </td>
                  ))}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Portfolio Heat</td>
                  {LENS_ORDER.map((lid) => (
                    <td key={lid} dir="ltr" className="py-2.5 text-center">
                      {desk.lenses[lid].portfolio_heat_pct.toFixed(1)}% /{' '}
                      {desk.lenses[lid].max_heat_cap_pct.toFixed(0)}%
                    </td>
                  ))}
                </tr>
                <tr className="border-b border-[var(--border-subtle)]/60">
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Closed Trades</td>
                  {LENS_ORDER.map((lid) => (
                    <td key={lid} dir="ltr" className="py-2.5 text-center">
                      {desk.lenses[lid].closed_trades_count}
                    </td>
                  ))}
                </tr>
                <tr>
                  <td className="py-2.5 font-sans text-[var(--text-secondary)]">Policy</td>
                  {LENS_ORDER.map((lid) => (
                    <td
                      key={lid}
                      dir="ltr"
                      className="py-2.5 text-center text-xs text-[var(--text-muted)]"
                    >
                      {desk.lenses[lid].policy_summary}
                    </td>
                  ))}
                </tr>
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 2. Unified Closed Trades Audit Log (Clean Full-Exit Columns, V2-04 Section 3) */}
      <section className="rounded-2xl border sirix-surface p-4 sm:p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-bold text-[var(--text-primary)]">
              Closed Trades Audit Log
            </h2>
            <p className="text-xs text-[var(--text-secondary)]">
              Full-position exits across all lenses · clean percentage view ({filteredTrades.length}{' '}
              trades)
            </p>
          </div>

          <button
            type="button"
            onClick={() => void fetchAudit()}
            disabled={loadingAudit}
            className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-xs font-medium inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-60"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingAudit ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>
        </div>

        {/* Lens & Exit Reason Filters */}
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            {(['all', ...LENS_ORDER] as AuditLensFilter[]).map((f) => (
              <button
                key={f}
                type="button"
                onClick={() => setLensFilter(f)}
                className={`px-2.5 py-1 rounded-lg border font-semibold cursor-pointer transition-colors ${
                  lensFilter === f
                    ? 'bg-[var(--accent-brand)] text-slate-950 border-[var(--accent-brand)]'
                    : 'border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                {f === 'all' ? 'All Lenses' : LENS_META[f].name}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ['all', 'All Exits'],
                ['TAKE_PROFIT_HIT', 'Take Profit'],
                ['CHANDELIER_STOP_HIT', 'Chandelier / Stop'],
                ['TIME_BARRIER_EXPIRED', 'Time Barrier'],
              ] as [ReasonFilter, string][]
            ).map(([val, label]) => (
              <button
                key={val}
                type="button"
                onClick={() => setReasonFilter(val)}
                className={`px-2.5 py-1 rounded-lg border font-medium cursor-pointer transition-colors ${
                  reasonFilter === val
                    ? 'border-[var(--accent-brand)] bg-[var(--accent-brand-subtle)] text-[var(--accent-brand)]'
                    : 'border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {auditError ? (
          <div className="rounded-xl border border-[var(--semantic-crimson)] bg-[var(--semantic-crimson-subtle)] p-4 text-xs flex items-center gap-2 text-[var(--semantic-crimson)]">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>{auditError}</span>
          </div>
        ) : loadingAudit ? (
          <div className="h-44 rounded-xl bg-[var(--bg-canvas)] animate-pulse" />
        ) : filteredTrades.length === 0 ? (
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-6 text-center text-xs text-[var(--text-muted)]">
            No closed trades match the selected filters.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs sm:text-sm border-collapse min-w-[520px]">
              <thead>
                <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)]">
                  <th className="py-2 text-start font-medium">Ticker</th>
                  <th className="py-2 text-start font-medium">Lens</th>
                  <th className="py-2 text-start font-medium">Exit Date</th>
                  <th className="py-2 text-center font-medium">Days</th>
                  <th className="py-2 text-start font-medium">Exit Reason</th>
                  <th className="py-2 text-end font-medium">Return</th>
                </tr>
              </thead>
              <tbody>
                {filteredTrades.map((tr) => {
                  const lid: StyleLensId = tr.lens_id || 'balanced';
                  const meta = LENS_META[lid];
                  const isPos = tr.realized_pnl_pct >= 0;
                  return (
                    <tr
                      key={`${lid}-${tr.trade_id}-${tr.exit_date}`}
                      className="border-b border-[var(--border-subtle)]/60"
                    >
                      <td className="py-2.5 font-mono-tabular font-bold" dir="ltr">
                        {tr.ticker}{' '}
                        <span className="text-xs font-normal text-[var(--text-muted)]">
                          {tr.universe}
                        </span>
                      </td>
                      <td className="py-2.5">
                        <span className="inline-flex items-center gap-1.5 text-xs font-medium">
                          <span
                            className="w-2 h-2 rounded-full"
                            style={{ backgroundColor: meta.colorVar }}
                          />
                          {meta.name}
                        </span>
                      </td>
                      <td className="py-2.5 font-mono-tabular text-[var(--text-secondary)]" dir="ltr">
                        {tr.exit_date}
                      </td>
                      <td className="py-2.5 text-center font-mono-tabular" dir="ltr">
                        {tr.days_held}d
                      </td>
                      <td className="py-2.5 text-xs text-[var(--text-secondary)]">
                        {formatExitReason(tr.exit_reason)}
                      </td>
                      <td
                        className="py-2.5 text-end font-mono-tabular font-bold"
                        dir="ltr"
                        style={{
                          color: isPos ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)',
                        }}
                      >
                        {fmtPct(tr.realized_pnl_pct)}
                      </td>
                    </tr>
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
