import React, { useEffect, useState } from 'react';
import { ArrowDownCircle, ArrowUpCircle, CheckCircle2, Sparkles } from 'lucide-react';
import { DeskLensSnapshot, StyleLensId } from '../../types/sirix';
import { fmtPct1, LENS_META } from './deskUtils';

interface TodayOrdersZoneProps {
  lens: DeskLensSnapshot;
  asOfEod: string;
  killSwitchActive: boolean;
  onSelectTicker: (ticker: string) => void;
}

const CHECKLIST_PREFIX = 'sirix_v2_checked_orders_';

function loadChecklist(asOfEod: string): Record<string, boolean> {
  try {
    // Prune older EOD checklist keys cleanly (V2-01 Section 4)
    const activeKey = `${CHECKLIST_PREFIX}${asOfEod}`;
    for (let i = localStorage.length - 1; i >= 0; i -= 1) {
      const k = localStorage.key(i);
      if (k && k.startsWith(CHECKLIST_PREFIX) && k !== activeKey) {
        localStorage.removeItem(k);
      }
    }
    const raw = localStorage.getItem(activeKey);
    return raw ? (JSON.parse(raw) as Record<string, boolean>) : {};
  } catch {
    return {};
  }
}

export const TodayOrdersZone: React.FC<TodayOrdersZoneProps> = ({
  lens,
  asOfEod,
  killSwitchActive,
  onSelectTicker,
}) => {
  const [checkedMap, setCheckedMap] = useState<Record<string, boolean>>(() =>
    loadChecklist(asOfEod)
  );

  useEffect(() => {
    setCheckedMap(loadChecklist(asOfEod));
  }, [asOfEod]);

  const toggleChecked = (key: string) => {
    setCheckedMap((prev) => {
      const next = { ...prev, [key]: !prev[key] };
      try {
        localStorage.setItem(`${CHECKLIST_PREFIX}${asOfEod}`, JSON.stringify(next));
      } catch {
        // Ignore storage quota issues
      }
      return next;
    });
  };

  const meta = LENS_META[lens.lens_id];
  const sellList = lens.today_orders.sell;
  const buyList = lens.today_orders.buy;
  const totalOrders = sellList.length + buyList.length;

  // Awaiting Next EOD edge state (V2-01 Section 5)
  if (lens.lens_status === 'AWAITING_NEXT_EOD') {
    return (
      <section className="rounded-xl border sirix-surface px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-medium text-[var(--text-secondary)]">
          Awaiting next EOD cycle for <strong className="text-[var(--text-primary)]">{meta.name}</strong>
        </span>
        <span dir="ltr" className="font-mono-tabular text-[var(--text-muted)]">
          EOD {asOfEod}
        </span>
      </section>
    );
  }

  // Quiet Day -> Ultra-clean 1-line collapsed strip ("0 Today", V2-01 Section 2.1)
  if (totalOrders === 0) {
    return (
      <section
        aria-label="Today's Orders"
        className="rounded-xl border sirix-surface px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs"
      >
        <div className="flex flex-wrap items-center gap-2">
          <CheckCircle2 className="w-4 h-4 text-[var(--semantic-emerald)] shrink-0" />
          <span className="font-semibold text-[var(--text-primary)]">
            Today&apos;s Orders ({meta.name}): 0 Today
          </span>
          <span className="text-[var(--text-muted)]">· 0 Sell · 0 Buy</span>
          {killSwitchActive && (
            <span className="px-2 py-0.5 rounded bg-[var(--semantic-crimson-subtle)] text-[var(--semantic-crimson)] font-semibold">
              Engine buys paused (Kill-Switch active in Settings)
            </span>
          )}
        </div>
        <span dir="ltr" className="font-mono-tabular text-[var(--text-muted)]">
          EOD {asOfEod}
        </span>
      </section>
    );
  }

  // Active Day -> Two-column SELL / BUY panel (V2-01 Section 2.2)
  return (
    <section
      aria-label="Today's Orders"
      className="rounded-2xl border border-[var(--accent-brand)]/50 bg-[var(--bg-surface)] p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className="w-2.5 h-2.5 rounded-full shrink-0"
            style={{ backgroundColor: meta.colorVar }}
          />
          <h2 className="text-sm font-bold text-[var(--text-primary)]">
            Today&apos;s Orders — {meta.name}
          </h2>
          <span
            dir="ltr"
            className="px-2 py-0.5 rounded-full text-xs font-mono-tabular font-semibold bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-secondary)]"
          >
            {sellList.length} Sell · {buyList.length} Buy
          </span>
        </div>
        <span dir="ltr" className="text-xs font-mono-tabular text-[var(--text-muted)]">
          EOD {asOfEod}
        </span>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {/* SELL TODAY (Full Exit — clean, no dollar/R clutter) */}
        <div className="rounded-xl border border-[var(--semantic-crimson)]/40 bg-[var(--bg-canvas)] p-3.5 space-y-2.5">
          <div className="flex items-center justify-between text-xs font-bold text-[var(--semantic-crimson)]">
            <span className="inline-flex items-center gap-1.5">
              <ArrowDownCircle className="w-4 h-4" />
              SELL TODAY (Full Exit)
            </span>
            <span dir="ltr" className="font-mono-tabular">
              {sellList.length}
            </span>
          </div>

          {sellList.length === 0 ? (
            <p className="text-xs text-[var(--text-muted)] py-1">0 stocks to sell today</p>
          ) : (
            <div className="space-y-2">
              {sellList.map((order) => {
                const key = `sell:${lens.lens_id}:${order.ticker}`;
                const done = Boolean(checkedMap[key]);
                return (
                  <div
                    key={key}
                    className={`flex items-center justify-between gap-2 px-3 py-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] transition-opacity ${
                      done ? 'opacity-55 line-through' : ''
                    }`}
                  >
                    <label className="flex items-center gap-2.5 cursor-pointer min-w-0">
                      <input
                        type="checkbox"
                        checked={done}
                        onChange={() => toggleChecked(key)}
                        aria-label={`Mark ${order.ticker} sold`}
                        className="w-4 h-4 accent-[var(--accent-brand)] cursor-pointer shrink-0"
                      />
                      <span
                        dir="ltr"
                        className="font-bold font-mono-tabular text-sm text-[var(--text-primary)]"
                      >
                        {order.ticker}
                      </span>
                      <span
                        dir="ltr"
                        className="text-xs font-mono-tabular px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[var(--text-muted)]"
                      >
                        {order.universe}
                      </span>
                    </label>
                    <span className="text-xs font-medium text-[var(--semantic-crimson)] shrink-0">
                      {order.exit_reason}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* BUY TODAY (New Entry — Target Allocation %, SL/TP %, Horizon, Consensus) */}
        <div className="rounded-xl border border-[var(--semantic-emerald)]/40 bg-[var(--bg-canvas)] p-3.5 space-y-2.5">
          <div className="flex items-center justify-between text-xs font-bold text-[var(--semantic-emerald)]">
            <span className="inline-flex items-center gap-1.5">
              <ArrowUpCircle className="w-4 h-4" />
              BUY TODAY (New Entry)
            </span>
            <span dir="ltr" className="font-mono-tabular">
              {buyList.length}
            </span>
          </div>

          {buyList.length === 0 ? (
            <div className="space-y-1 py-1">
              <p className="text-xs text-[var(--text-muted)]">0 stocks to buy today</p>
              {killSwitchActive && (
                <p className="text-xs text-[var(--semantic-crimson)]">
                  Engine buys paused (Kill-Switch active in Settings)
                </p>
              )}
            </div>
          ) : (
            <div className="space-y-2">
              {buyList.map((order) => {
                const key = `buy:${lens.lens_id}:${order.ticker}`;
                const done = Boolean(checkedMap[key]);
                const consensusNames = order.consensus_lenses
                  .map((l: StyleLensId) => LENS_META[l].name)
                  .join(' + ');

                return (
                  <div
                    key={key}
                    onClick={() => onSelectTicker(order.ticker)}
                    className={`px-3 py-2.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--accent-brand)] transition-all space-y-1.5 cursor-pointer ${
                      done ? 'opacity-55' : ''
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <input
                          type="checkbox"
                          checked={done}
                          onClick={(e) => e.stopPropagation()}
                          onChange={() => toggleChecked(key)}
                          aria-label={`Mark ${order.ticker} bought`}
                          className="w-4 h-4 accent-[var(--accent-brand)] cursor-pointer shrink-0"
                        />
                        <span
                          dir="ltr"
                          className={`font-bold font-mono-tabular text-sm text-[var(--text-primary)] ${
                            done ? 'line-through' : ''
                          }`}
                        >
                          {order.ticker}
                        </span>
                        <span
                          dir="ltr"
                          className="text-xs font-mono-tabular px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[var(--text-muted)]"
                        >
                          {order.universe}
                        </span>
                        {order.consensus_lenses.length > 0 && (
                          <span
                            title={`Consensus: also in ${consensusNames}`}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-xs font-semibold bg-[var(--accent-brand-subtle)] text-[var(--accent-brand)]"
                          >
                            <Sparkles className="w-3 h-3" />
                            {order.consensus_lenses.length + 1}/3
                          </span>
                        )}
                      </div>
                      <span
                        dir="ltr"
                        className="px-2 py-0.5 rounded-md text-xs font-mono-tabular font-bold bg-[var(--accent-brand-subtle)] text-[var(--text-primary)] shrink-0"
                      >
                        Alloc {order.weight_pct.toFixed(1)}%
                      </span>
                    </div>

                    <div
                      dir="ltr"
                      className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono-tabular text-[var(--text-secondary)] ps-6"
                    >
                      <span>
                        SL {fmtPct1(order.stop_distance_pct)} · TP{' '}
                        {order.tp_distance_pct !== null
                          ? fmtPct1(order.tp_distance_pct)
                          : '∞'}
                      </span>
                      <span>Horizon {order.max_holding_days}d</span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </section>
  );
};
