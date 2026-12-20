import React from 'react';
import {
  X,
  Sparkles,
  ShieldCheck,
  AlertTriangle,
  Infinity as InfinityIcon,
} from 'lucide-react';
import {
  DailyCandleBar,
  DeskResponse,
  PositionDeepDiveResponse,
  StyleLensId,
} from '../../types/sirix';
import { fmtPct, fmtPct1, LENS_META } from '../desk/deskUtils';

interface PositionInspectorProps {
  deepDive: PositionDeepDiveResponse | null;
  desk?: DeskResponse | null;
  loading: boolean;
  onJumpToConsensusLens?: (lens: StyleLensId, ticker: string) => void;
  onClose: () => void;
}

const SevenDayCandlestickChart: React.FC<{
  candles: DailyCandleBar[];
  takeProfit: number | null;
  tpDistPct: number | null;
  entryPrice: number;
  chandelierStop: number | null;
  stopDistPct: number | null;
}> = ({ candles, takeProfit, tpDistPct, entryPrice, chandelierStop, stopDistPct }) => {
  if (!candles || candles.length === 0) return null;

  const width = 520;
  const height = 210;
  const padLeft = 14;
  const padRight = 68;
  const padTop = 18;
  const padBottom = 26;
  const plotWidth = width - padLeft - padRight;
  const plotHeight = height - padTop - padBottom;

  const prices: number[] = [entryPrice];
  candles.forEach((c) => {
    prices.push(c.high, c.low);
  });
  if (takeProfit !== null) prices.push(takeProfit);
  if (chandelierStop !== null) prices.push(chandelierStop);

  const minPrice = Math.min(...prices) * 0.992;
  const maxPrice = Math.max(...prices) * 1.008;
  const priceSpan = Math.max(0.01, maxPrice - minPrice);

  const yForPrice = (p: number) =>
    padTop + plotHeight - ((p - minPrice) / priceSpan) * plotHeight;

  const stepX = plotWidth / candles.length;
  const candleWidth = Math.min(24, stepX * 0.52);

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="w-full h-48 sm:h-52 overflow-visible select-none"
      role="img"
      aria-label="7-Day OHLC Candlestick Chart with Triple-Barrier Overlays"
    >
      {[0.2, 0.5, 0.8].map((ratio, idx) => {
        const y = padTop + plotHeight * ratio;
        const labelPrice = maxPrice - priceSpan * ratio;
        return (
          <g key={idx}>
            <line
              x1={padLeft}
              y1={y}
              x2={width - padRight}
              y2={y}
              stroke="var(--border-subtle)"
              strokeDasharray="2 4"
              strokeWidth="1"
            />
            <text
              x={width - padRight + 6}
              y={y + 4}
              fill="var(--text-muted)"
              fontSize="12"
              fontFamily="JetBrains Mono, monospace"
            >
              ${labelPrice.toFixed(1)}
            </text>
          </g>
        );
      })}

      {/* Take-Profit Ceiling Line */}
      {takeProfit !== null && (
        <g>
          <line
            x1={padLeft}
            y1={yForPrice(takeProfit)}
            x2={width - padRight}
            y2={yForPrice(takeProfit)}
            stroke="var(--semantic-emerald)"
            strokeWidth="1.5"
            strokeDasharray="5 3"
          />
          <text
            x={padLeft + 4}
            y={yForPrice(takeProfit) - 5}
            fill="var(--semantic-emerald)"
            fontSize="12"
            fontWeight="600"
            fontFamily="JetBrains Mono, monospace"
          >
            TP {tpDistPct !== null ? fmtPct1(tpDistPct) : `$${takeProfit.toFixed(1)}`}
          </text>
        </g>
      )}

      {/* Entry Anchor Line */}
      <g>
        <line
          x1={padLeft}
          y1={yForPrice(entryPrice)}
          x2={width - padRight}
          y2={yForPrice(entryPrice)}
          stroke="var(--text-muted)"
          strokeWidth="1"
          strokeDasharray="3 3"
        />
        <text
          x={padLeft + 4}
          y={yForPrice(entryPrice) - 4}
          fill="var(--text-secondary)"
          fontSize="12"
          fontFamily="JetBrains Mono, monospace"
        >
          Entry ${entryPrice.toFixed(2)}
        </text>
      </g>

      {/* Chandelier Stop Floor Line */}
      {chandelierStop !== null && (
        <g>
          <line
            x1={padLeft}
            y1={yForPrice(chandelierStop)}
            x2={width - padRight}
            y2={yForPrice(chandelierStop)}
            stroke="var(--semantic-amber)"
            strokeWidth="1.5"
            strokeDasharray="5 3"
          />
          <text
            x={padLeft + 4}
            y={yForPrice(chandelierStop) + 14}
            fill="var(--semantic-amber)"
            fontSize="12"
            fontWeight="600"
            fontFamily="JetBrains Mono, monospace"
          >
            Stop {stopDistPct !== null ? fmtPct1(stopDistPct) : `$${chandelierStop.toFixed(1)}`}
          </text>
        </g>
      )}

      {/* Daily OHLC Candlesticks */}
      {candles.map((bar, i) => {
        const cx = padLeft + stepX * i + stepX / 2;
        const isBull = bar.close >= bar.open;
        const color = isBull ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)';
        const highY = yForPrice(bar.high);
        const lowY = yForPrice(bar.low);
        const openY = yForPrice(bar.open);
        const closeY = yForPrice(bar.close);
        const bodyTop = Math.min(openY, closeY);
        const bodyHeight = Math.max(3, Math.abs(closeY - openY));

        return (
          <g key={bar.date}>
            <line x1={cx} y1={highY} x2={cx} y2={lowY} stroke={color} strokeWidth="1.5" />
            <rect
              x={cx - candleWidth / 2}
              y={bodyTop}
              width={candleWidth}
              height={bodyHeight}
              rx={2}
              fill={color}
            />
            <text
              x={cx}
              y={height - 6}
              textAnchor="middle"
              fill="var(--text-muted)"
              fontSize="12"
              fontFamily="JetBrains Mono, monospace"
            >
              {bar.date.slice(5)}
            </text>
          </g>
        );
      })}
    </svg>
  );
};

export const PositionInspector: React.FC<PositionInspectorProps> = ({
  deepDive,
  desk,
  loading,
  onJumpToConsensusLens,
  onClose,
}) => {
  if (loading || !deepDive) {
    return (
      <div className="rounded-2xl border sirix-surface p-5 space-y-4 animate-pulse min-h-[440px]">
        <div className="h-8 w-1/2 rounded bg-[var(--bg-canvas)]" />
        <div className="h-48 rounded-xl bg-[var(--bg-canvas)]" />
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
          {[1, 2, 3, 4].map((i) => (
            <div key={i} className="h-20 rounded-xl bg-[var(--bg-canvas)]" />
          ))}
        </div>
      </div>
    );
  }

  const activeLensId: StyleLensId = deepDive.lens_id || 'balanced';
  const lensMeta = LENS_META[activeLensId];
  const isPos = deepDive.unrealized_pnl_pct >= 0;

  // Resolve exact percentage metrics (preferring server-computed v2 fields, falling back cleanly)
  const deskHolding = desk?.lenses[activeLensId]?.holdings.find(
    (h) => h.ticker === deepDive.ticker
  );
  const weightPct = deepDive.weight_pct ?? deskHolding?.weight_pct ?? null;
  const stopDistPct =
    deepDive.stop_distance_pct ??
    deskHolding?.stop_distance_pct ??
    deepDive.triple_barrier.chandelier_stop_pct;
  const tpDistPct =
    deepDive.tp_distance_pct ??
    deskHolding?.tp_distance_pct ??
    deepDive.triple_barrier.take_profit_pct;
  const consensusPeers: StyleLensId[] =
    deepDive.consensus_lenses && deepDive.consensus_lenses.length > 0
      ? deepDive.consensus_lenses
      : deskHolding?.consensus_lenses || [];

  const horizonPct = Math.min(
    100,
    Math.round((deepDive.days_held / Math.max(1, deepDive.max_hold_days)) * 100)
  );
  const isUncapped = deepDive.triple_barrier.take_profit_price === null;

  return (
    <section
      aria-label={`Position Inspector for ${deepDive.ticker}`}
      className="rounded-2xl border sirix-surface p-5 space-y-4"
    >
      {/* Header: Ticker, Lens Badge, Unrealized % & Allocation Weight % */}
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span
              dir="ltr"
              className="text-xl font-bold font-mono-tabular text-[var(--text-primary)]"
            >
              {deepDive.ticker}
            </span>
            <span
              dir="ltr"
              className="text-xs font-mono-tabular px-2 py-0.5 rounded border border-[var(--border-subtle)] text-[var(--text-muted)]"
            >
              {deepDive.universe}
            </span>
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-2 py-0.5 rounded-full bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-primary)]">
              <span
                className="w-2 h-2 rounded-full"
                style={{ backgroundColor: lensMeta.colorVar }}
              />
              {lensMeta.name}
            </span>
          </div>
          <div className="text-xs text-[var(--text-secondary)] mt-1 truncate">
            {deepDive.company_name} · Entry{' '}
            <span dir="ltr" className="font-mono-tabular">
              {deepDive.entry_date}
            </span>
          </div>
        </div>

        <div className="flex items-center gap-3 shrink-0">
          <div className="text-end">
            <div
              dir="ltr"
              className="text-lg font-bold font-mono-tabular"
              style={{
                color: isPos ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)',
              }}
            >
              {fmtPct(deepDive.unrealized_pnl_pct)}
            </div>
            {weightPct !== null && (
              <div className="text-xs font-mono-tabular text-[var(--text-secondary)]">
                Weight:{' '}
                <strong dir="ltr" className="text-[var(--text-primary)]">
                  {weightPct.toFixed(1)}%
                </strong>
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Position Inspector"
            className="p-1.5 rounded-lg border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* Cross-Lens Consensus Strip (V2-03 Section 5.2) */}
      {consensusPeers.length > 0 && (
        <div className="rounded-xl border border-[var(--accent-brand)]/40 bg-[var(--accent-brand-subtle)] p-3 space-y-2 text-xs">
          <div className="font-bold text-[var(--accent-brand)] inline-flex items-center gap-1.5">
            <Sparkles className="w-3.5 h-3.5" />
            <span>Consensus Stock — Also held in:</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {consensusPeers.map((peerLid) => {
              const peerMeta = LENS_META[peerLid];
              const peerHolding = desk?.lenses[peerLid]?.holdings.find(
                (h) => h.ticker === deepDive.ticker
              );
              return (
                <button
                  key={peerLid}
                  type="button"
                  onClick={() => onJumpToConsensusLens?.(peerLid, deepDive.ticker)}
                  className="inline-flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-[var(--bg-surface)] border border-[var(--border-subtle)] hover:border-[var(--accent-brand)] text-xs font-mono-tabular cursor-pointer transition-colors"
                >
                  <span
                    className="w-2 h-2 rounded-full"
                    style={{ backgroundColor: peerMeta.colorVar }}
                  />
                  <strong className="text-[var(--text-primary)]">{peerMeta.name}</strong>
                  {peerHolding && (
                    <span dir="ltr" className="text-[var(--text-secondary)]">
                      Alloc {peerHolding.weight_pct.toFixed(1)}% · {peerHolding.days_held}/
                      {peerHolding.max_holding_days}d · SL {fmtPct1(peerHolding.stop_distance_pct)}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* 7-Day OHLC Candlestick Chart */}
      <div dir="ltr" className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3">
        <SevenDayCandlestickChart
          candles={deepDive.recent_candles}
          takeProfit={deepDive.triple_barrier.take_profit_price}
          tpDistPct={tpDistPct}
          entryPrice={deepDive.triple_barrier.entry_price}
          chandelierStop={deepDive.triple_barrier.chandelier_stop_price}
          stopDistPct={stopDistPct}
        />
      </div>

      {/* Percentage-First Triple-Barrier Telemetry Grid (V2-03 Section 5.4) */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3 space-y-1">
          <div className="text-[var(--text-muted)]">Allocation</div>
          <div dir="ltr" className="text-sm font-bold font-mono-tabular text-[var(--text-primary)]">
            {weightPct !== null ? `${weightPct.toFixed(1)}%` : '—'}
          </div>
          <div dir="ltr" className="text-xs font-mono-tabular text-[var(--text-muted)]">
            Last ${deepDive.triple_barrier.current_price.toFixed(2)}
          </div>
        </div>

        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3 space-y-1">
          <div className="text-[var(--text-muted)]">Chandelier Stop</div>
          <div dir="ltr" className="text-sm font-bold font-mono-tabular text-[var(--semantic-amber)]">
            {stopDistPct !== null ? fmtPct1(stopDistPct) : '—'}
          </div>
          <div dir="ltr" className="text-xs font-mono-tabular text-[var(--text-muted)]">
            {deepDive.triple_barrier.chandelier_stop_price !== null
              ? `$${deepDive.triple_barrier.chandelier_stop_price.toFixed(2)}`
              : 'PRO'}
          </div>
        </div>

        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3 space-y-1">
          <div className="text-[var(--text-muted)]">Take Profit</div>
          <div dir="ltr" className="text-sm font-bold font-mono-tabular text-[var(--semantic-emerald)]">
            {isUncapped ? (
              <span className="inline-flex items-center gap-1">
                <InfinityIcon className="w-3.5 h-3.5" /> Uncapped
              </span>
            ) : tpDistPct !== null ? (
              fmtPct1(tpDistPct)
            ) : (
              '—'
            )}
          </div>
          <div dir="ltr" className="text-xs font-mono-tabular text-[var(--text-muted)]">
            {isUncapped
              ? 'Chandelier Only'
              : deepDive.triple_barrier.take_profit_price !== null
              ? `$${deepDive.triple_barrier.take_profit_price.toFixed(2)}`
              : 'PRO'}
          </div>
        </div>

        <div className="rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-3 space-y-1">
          <div className="text-[var(--text-muted)]">Time Barrier</div>
          <div dir="ltr" className="text-sm font-bold font-mono-tabular text-[var(--text-primary)]">
            {deepDive.days_held} / {deepDive.max_hold_days}d
          </div>
          <div dir="ltr" className="text-xs font-mono-tabular text-[var(--text-muted)]">
            {horizonPct}% elapsed
          </div>
        </div>
      </div>

      {/* Footer Rationale & Earnings Status */}
      <div className="pt-2 border-t border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-secondary)]">
        <span className="inline-flex items-center gap-1.5">
          {deepDive.earnings_blackout_SAFE ? (
            <>
              <ShieldCheck className="w-3.5 h-3.5 text-[var(--semantic-emerald)]" />
              <span>Earnings Blackout Clear</span>
            </>
          ) : (
            <>
              <AlertTriangle className="w-3.5 h-3.5 text-[var(--semantic-amber)]" />
              <span>Earnings Blackout Active</span>
            </>
          )}
        </span>
        {deepDive.conviction_score !== null && (
          <span dir="ltr" className="font-mono-tabular text-[var(--text-muted)]">
            Conviction {deepDive.conviction_score.toFixed(1)}
          </span>
        )}
      </div>
    </section>
  );
};
