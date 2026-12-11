import React, { useEffect, useState, useCallback } from 'react';
import {
  X,
  Scale,
  AlertTriangle,
  RefreshCw,
  ArrowRight,
  Clock,
  Flame,
  TrendingUp,
  Infinity as InfinityIcon,
} from 'lucide-react';
import {
  AlignedEquitySeriesPoint,
  LensComparisonCardDTO,
  ParliamentComparisonResponse,
  StyleLensId,
} from '../../types/sirix';
import { sirixClient } from '../../api/client';
import { usePreferences } from '../../context/PreferencesContext';

interface ParliamentArenaDrawerProps {
  open: boolean;
  activeLens: StyleLensId;
  onSelectLens: (lens: StyleLensId) => void;
  onClose: () => void;
}

const LENS_COLORS: Record<StyleLensId, { stroke: string; badgeBg: string; label: string }> = {
  sniper: {
    stroke: '#38BDF8', // Sky / Cyan
    badgeBg: 'rgba(56, 189, 248, 0.14)',
    label: 'Sniper',
  },
  balanced: {
    stroke: '#10B981', // Emerald
    badgeBg: 'rgba(16, 185, 129, 0.14)',
    label: 'Balanced',
  },
  trend_rider: {
    stroke: '#A78BFA', // Violet
    badgeBg: 'rgba(167, 139, 250, 0.14)',
    label: 'Trend Rider',
  },
};

function formatCurrency(val: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(val);
}

function formatSignedPct(val: number): string {
  return `${val >= 0 ? '+' : ''}${val.toFixed(2)}%`;
}

const MultiLineParliamentChart: React.FC<{
  series: AlignedEquitySeriesPoint[];
  mode: 'return' | 'nav';
}> = ({ series, mode }) => {
  if (!series || series.length === 0) {
    return (
      <div className="h-48 flex items-center justify-center text-xs text-[var(--text-muted)]">
        Awaiting multi-lens equity history...
      </div>
    );
  }

  const width = 680;
  const height = 220;
  const padLeft = 18;
  const padRight = 68;
  const padTop = 18;
  const padBottom = 28;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const getValue = (pt: AlignedEquitySeriesPoint, key: StyleLensId | 'iwm'): number => {
    if (key === 'iwm') {
      return mode === 'return' ? Number((pt.benchmark_iwm_norm - 100).toFixed(2)) : pt.benchmark_iwm_norm * 1000;
    }
    if (mode === 'return') {
      return key === 'sniper'
        ? pt.sniper_return_pct
        : key === 'balanced'
        ? pt.balanced_return_pct
        : pt.trend_rider_return_pct;
    }
    return key === 'sniper'
      ? pt.sniper_nav
      : key === 'balanced'
      ? pt.balanced_nav
      : pt.trend_rider_nav;
  };

  const allVals: number[] = [];
  series.forEach((pt) => {
    allVals.push(
      getValue(pt, 'sniper'),
      getValue(pt, 'balanced'),
      getValue(pt, 'trend_rider'),
      getValue(pt, 'iwm')
    );
  });

  const rawMin = Math.min(...allVals);
  const rawMax = Math.max(...allVals);
  const pad = Math.max(mode === 'return' ? 0.5 : 500, (rawMax - rawMin) * 0.15);
  const minVal = rawMin - pad;
  const maxVal = rawMax + pad;
  const span = Math.max(0.01, maxVal - minVal);

  const xForIdx = (idx: number) =>
    series.length === 1 ? padLeft + plotW / 2 : padLeft + (idx / (series.length - 1)) * plotW;
  const yForVal = (v: number) => padTop + plotH - ((v - minVal) / span) * plotH;

  const buildPath = (key: StyleLensId | 'iwm') =>
    series
      .map((pt, i) => `${i === 0 ? 'M' : 'L'} ${xForIdx(i).toFixed(1)} ${yForVal(getValue(pt, key)).toFixed(1)}`)
      .join(' ');

  const baselineVal = mode === 'return' ? 0 : 100000;
  const showBaseline = baselineVal >= minVal && baselineVal <= maxVal;

  return (
    <div dir="ltr" className="w-full">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-52 sm:h-56 overflow-visible select-none"
        role="img"
        aria-label="Multi-Lens Comparative Equity Curve Overlay"
      >
        {/* Horizontal Grid Lines */}
        {[0.15, 0.5, 0.85].map((ratio, idx) => {
          const y = padTop + plotH * ratio;
          const v = maxVal - span * ratio;
          const label =
            mode === 'return'
              ? `${v >= 0 ? '+' : ''}${v.toFixed(1)}%`
              : `$${(v / 1000).toFixed(1)}k`;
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
                y={y + 3}
                fill="var(--text-muted)"
                fontSize="9.5"
                fontFamily="JetBrains Mono, monospace"
              >
                {label}
              </text>
            </g>
          );
        })}

        {/* Zero / $100k Baseline */}
        {showBaseline && (
          <line
            x1={padLeft}
            y1={yForVal(baselineVal)}
            x2={width - padRight}
            y2={yForVal(baselineVal)}
            stroke="var(--border-strong)"
            strokeDasharray="4 4"
            strokeWidth="1"
          />
        )}

        {/* Benchmark IWM Reference Line */}
        <path
          d={buildPath('iwm')}
          fill="none"
          stroke="var(--text-muted)"
          strokeWidth="1.25"
          strokeDasharray="4 3"
          opacity={0.7}
        />

        {/* Three Style Parliament Lens Curves */}
        {(['sniper', 'balanced', 'trend_rider'] as StyleLensId[]).map((lid) => (
          <g key={lid}>
            <path
              d={buildPath(lid)}
              fill="none"
              stroke={LENS_COLORS[lid].stroke}
              strokeWidth="2.25"
              strokeLinejoin="round"
              strokeLinecap="round"
            />
            {series.map((pt, i) => {
              if (i !== series.length - 1 && series.length > 6) return null;
              return (
                <circle
                  key={`${lid}-${pt.date}`}
                  cx={xForIdx(i)}
                  cy={yForVal(getValue(pt, lid))}
                  r={i === series.length - 1 ? 3.5 : 2}
                  fill={LENS_COLORS[lid].stroke}
                />
              );
            })}
          </g>
        ))}

        {/* X-Axis Dates */}
        {series.map((pt, i) => {
          const step = Math.max(1, Math.ceil(series.length / 6));
          if (i !== 0 && i !== series.length - 1 && i % step !== 0) return null;
          return (
            <text
              key={pt.date}
              x={xForIdx(i)}
              y={height - 6}
              textAnchor="middle"
              fill="var(--text-muted)"
              fontSize="9"
              fontFamily="JetBrains Mono, monospace"
            >
              {pt.date.slice(5)}
            </text>
          );
        })}
      </svg>

      {/* Legend */}
      <div className="mt-2 flex flex-wrap items-center justify-center gap-4 text-[11px] font-mono-tabular">
        {(['sniper', 'balanced', 'trend_rider'] as StyleLensId[]).map((lid) => {
          const last = series[series.length - 1];
          const val = getValue(last, lid);
          return (
            <span key={lid} className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
              <span
                className="w-2.5 h-2.5 rounded-full"
                style={{ backgroundColor: LENS_COLORS[lid].stroke }}
              />
              <strong className="text-[var(--text-primary)]">{LENS_COLORS[lid].label}</strong>
              <span>
                ({mode === 'return' ? formatSignedPct(val) : formatCurrency(val)})
              </span>
            </span>
          );
        })}
        <span className="inline-flex items-center gap-1.5 text-[var(--text-muted)]">
          <span className="w-3 h-0.5 border-t border-dashed border-[var(--text-muted)]" />
          IWM Benchmark
        </span>
      </div>
    </div>
  );
};

export const ParliamentArenaDrawer: React.FC<ParliamentArenaDrawerProps> = ({
  open,
  activeLens,
  onSelectLens,
  onClose,
}) => {
  const { language } = usePreferences();
  const [data, setData] = useState<ParliamentComparisonResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [chartMode, setChartMode] = useState<'return' | 'nav'>('return');

  const isHebrew = language === 'he';

  const loadComparison = useCallback(async (forceBust = false) => {
    setLoading(true);
    setError(null);
    try {
      const res = await sirixClient.getParliamentComparison(forceBust);
      setData(res);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : 'Failed to load Style Parliament comparison.'
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    void loadComparison(false);
  }, [open, loadComparison]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/65 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Style Parliament Arena Comparison"
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-4xl h-full sirix-canvas border-l border-[var(--border-strong)] flex flex-col overflow-hidden shadow-2xl"
      >
        {/* Header */}
        <div className="p-5 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Scale className="w-5 h-5 text-[var(--accent-brand)]" />
            <div>
              <h2 className="text-base sm:text-lg font-bold text-[var(--text-primary)]">
                {isHebrew
                  ? 'זירת השוואת הפרלמנט — Style Parliament Arena'
                  : 'Style Parliament Arena — Lens Comparison'}
              </h2>
              <p className="text-xs text-[var(--text-secondary)]">
                {isHebrew
                  ? 'השוואה מקבילה של Sniper, Balanced ו-Trend Rider על אותו יקום מניות יומי (קריאה בלבד)'
                  : 'Side-by-side statistical comparison across Sniper, Balanced, and Trend Rider (Read-Only)'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void loadComparison(true)}
              disabled={loading}
              className="p-2 rounded-lg border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-60"
              title="Refresh comparison"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close comparison drawer"
              className="p-2 rounded-lg border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {error ? (
            <div
              role="alert"
              className="rounded-xl border border-[var(--semantic-crimson)] bg-[var(--semantic-crimson-subtle)] p-4 text-xs space-y-2"
            >
              <div className="flex items-center gap-2 font-semibold text-[var(--semantic-crimson)]">
                <AlertTriangle className="w-4 h-4" />
                <span>{error}</span>
              </div>
              <button
                type="button"
                onClick={() => void loadComparison(true)}
                className="px-3 py-1.5 rounded-lg bg-[var(--semantic-crimson)] text-white font-semibold cursor-pointer"
              >
                Retry
              </button>
            </div>
          ) : loading || !data ? (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 animate-pulse">
              {[1, 2, 3].map((i) => (
                <div key={i} className="h-64 rounded-xl sirix-surface border" />
              ))}
            </div>
          ) : (
            <>
              {/* Top Section — 3-Column Comparative Matrix (F04 Section 3.4) */}
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3.5">
                {data.lenses.map((card: LensComparisonCardDTO) => {
                  const isCurrent = card.lens_id === activeLens;
                  const accent = LENS_COLORS[card.lens_id];
                  const isRetPos = card.cumulative_return_pct >= 0;

                  return (
                    <div
                      key={card.lens_id}
                      className={`rounded-xl border p-4 flex flex-col justify-between space-y-3 transition-all ${
                        isCurrent
                          ? 'border-[var(--accent-brand)] bg-[var(--bg-surface-hover)] shadow-md'
                          : 'sirix-surface'
                      }`}
                    >
                      <div className="space-y-2.5">
                        {/* Card Header & Edge Badges */}
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <div className="flex items-center gap-2">
                              <span
                                className="w-2.5 h-2.5 rounded-full shrink-0"
                                style={{ backgroundColor: accent.stroke }}
                              />
                              <h3 className="text-sm font-bold text-[var(--text-primary)]">
                                {card.display_name}
                              </h3>
                            </div>
                            <div
                              dir="ltr"
                              className="text-[10px] font-mono-tabular text-[var(--text-muted)] mt-0.5"
                            >
                              {card.policy.entry_gate_label}
                            </div>
                          </div>

                          {card.is_stale_epoch && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono-tabular font-semibold bg-[var(--semantic-amber-subtle)] text-[var(--semantic-amber)]">
                              <AlertTriangle className="w-3 h-3" />
                              Stale Epoch
                            </span>
                          )}
                          {card.status === 'AWAITING_NEXT_EOD' && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono-tabular font-semibold bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-muted)]">
                              <Clock className="w-3 h-3" />
                              Awaiting EOD
                            </span>
                          )}
                        </div>

                        {/* NAV & Total Return */}
                        <div className="pt-2 border-t border-[var(--border-subtle)]">
                          <div
                            dir="ltr"
                            className="text-xl font-bold font-mono-tabular text-[var(--text-primary)]"
                          >
                            {formatCurrency(card.total_equity_usd)}
                          </div>
                          <div
                            dir="ltr"
                            className="text-xs font-mono-tabular font-semibold mt-0.5"
                            style={{
                              color: isRetPos
                                ? 'var(--semantic-emerald)'
                                : 'var(--semantic-crimson)',
                            }}
                          >
                            {formatSignedPct(card.cumulative_return_pct)}{' '}
                            <span className="text-[var(--text-muted)] font-normal">
                              ({isHebrew ? 'תשואה מצטברת' : 'Total Return'})
                            </span>
                          </div>
                        </div>

                        {/* Key Comparative KPIs Grid */}
                        <div className="grid grid-cols-2 gap-2 text-xs pt-1">
                          <div className="p-2 rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)]">
                            <div className="text-[10px] text-[var(--text-muted)]">Win Rate</div>
                            <div dir="ltr" className="font-mono-tabular font-bold text-sm">
                              {card.win_rate_pct.toFixed(1)}%
                            </div>
                          </div>
                          <div className="p-2 rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)]">
                            <div className="text-[10px] text-[var(--text-muted)]">Avg Winner</div>
                            <div dir="ltr" className="font-mono-tabular font-bold text-sm text-[var(--accent-brand)]">
                              {card.avg_winner_r > 0 ? `+${card.avg_winner_r.toFixed(2)}R` : '—'}
                            </div>
                          </div>
                          <div className="p-2 rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)]">
                            <div className="text-[10px] text-[var(--text-muted)]">Max Drawdown</div>
                            <div dir="ltr" className="font-mono-tabular font-bold text-sm text-[var(--semantic-crimson)]">
                              {card.max_drawdown_pct.toFixed(2)}%
                            </div>
                          </div>
                          <div className="p-2 rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)]">
                            <div className="text-[10px] text-[var(--text-muted)] flex items-center gap-1">
                              <Flame className="w-3 h-3 text-[var(--semantic-amber)]" />
                              Heat
                            </div>
                            <div dir="ltr" className="font-mono-tabular font-bold text-sm">
                              {card.portfolio_heat_pct.toFixed(1)}% / {card.max_heat_cap_pct.toFixed(0)}%
                            </div>
                          </div>
                        </div>

                        {/* Policy & Open Positions Strip */}
                        <div
                          dir="ltr"
                          className="text-[11px] font-mono-tabular text-[var(--text-secondary)] space-y-1 pt-1"
                        >
                          <div className="flex justify-between">
                            <span className="text-[var(--text-muted)]">Open Positions</span>
                            <strong>
                              {card.open_positions_count} / {card.max_positions_cap}
                            </strong>
                          </div>
                          <div className="flex justify-between">
                            <span className="text-[var(--text-muted)]">Horizon / TP</span>
                            <span className="inline-flex items-center gap-1">
                              {card.policy.max_holding_days}d •{' '}
                              {card.policy.profit_atr_mult !== null ? (
                                `${card.policy.profit_atr_mult}x ATR`
                              ) : (
                                <span className="inline-flex items-center gap-0.5 text-[var(--semantic-emerald)]">
                                  <InfinityIcon className="w-3 h-3" /> Uncapped
                                </span>
                              )}
                            </span>
                          </div>
                          <div className="flex justify-between">
                            <span className="text-[var(--text-muted)]">Chandelier Stop</span>
                            <span>{card.policy.chandelier_atr_mult}x ATR</span>
                          </div>
                        </div>
                      </div>

                      {/* Switch To Lens Button */}
                      <button
                        type="button"
                        onClick={() => {
                          onSelectLens(card.lens_id);
                          onClose();
                        }}
                        className={`w-full py-2 px-3 rounded-lg text-xs font-semibold inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
                          isCurrent
                            ? 'bg-[var(--accent-brand)] text-slate-950'
                            : 'bg-[var(--bg-canvas)] border border-[var(--border-strong)] text-[var(--text-primary)] hover:border-[var(--accent-brand)]'
                        }`}
                      >
                        <span>
                          {isCurrent
                            ? isHebrew
                              ? 'מסלול פעיל כעת'
                              : 'Currently Viewing'
                            : isHebrew
                            ? `עבור ל-${LENS_COLORS[card.lens_id].label}`
                            : `Inspect ${LENS_COLORS[card.lens_id].label}`}
                        </span>
                        {!isCurrent && <ArrowRight className="w-3.5 h-3.5" />}
                      </button>
                    </div>
                  );
                })}
              </div>

              {/* Bottom Section — Multi-Line Equity Curve Overlay (F04 Section 3.4) */}
              <div className="rounded-xl border sirix-surface p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <TrendingUp className="w-4 h-4 text-[var(--accent-brand)]" />
                    <div>
                      <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                        {isHebrew
                          ? 'השוואת עקומות הון מסונכרנות (vs. IWM)'
                          : 'Synchronized Multi-Lens Equity Overlay (vs. IWM)'}
                      </h3>
                      <p className="text-[11px] text-[var(--text-muted)]">
                        Epoch #{data.epoch_id} • {data.epoch_alias}
                      </p>
                    </div>
                  </div>

                  <div
                    dir="ltr"
                    className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5 text-[11px] font-mono-tabular"
                  >
                    <button
                      type="button"
                      onClick={() => setChartMode('return')}
                      className={`px-2.5 py-1 rounded-md cursor-pointer ${
                        chartMode === 'return'
                          ? 'bg-[var(--accent-brand)] text-slate-950 font-semibold'
                          : 'text-[var(--text-secondary)]'
                      }`}
                    >
                      Return %
                    </button>
                    <button
                      type="button"
                      onClick={() => setChartMode('nav')}
                      className={`px-2.5 py-1 rounded-md cursor-pointer ${
                        chartMode === 'nav'
                          ? 'bg-[var(--accent-brand)] text-slate-950 font-semibold'
                          : 'text-[var(--text-secondary)]'
                      }`}
                    >
                      NAV $
                    </button>
                  </div>
                </div>

                <MultiLineParliamentChart series={data.aligned_equity_series} mode={chartMode} />
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
