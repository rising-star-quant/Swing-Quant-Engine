import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  X,
  BarChart3,
  RefreshCw,
  AlertTriangle,
  Clock,
  ArrowUpRight,
  ShieldCheck,
  Hourglass,
} from 'lucide-react';
import {
  AlignedEquitySeriesPoint,
  LensComparisonCardDTO,
  ParliamentComparisonResponse,
  StyleLensId,
} from '../../types/sirix';
import { sirixClient } from '../../api/client';
import { usePreferences } from '../../context/PreferencesContext';
import { TermTooltip } from '../common/TermTooltip';

interface ParliamentArenaDrawerProps {
  open: boolean;
  activeLens: StyleLensId;
  onSelectLens: (lens: StyleLensId) => void;
  onClose: () => void;
}

const LENS_META: Record<
  StyleLensId,
  { subtitle: string; color: string; bgSubtle: string; borderColor: string }
> = {
  sniper: {
    subtitle: '10d • 1.5x',
    color: 'var(--semantic-amber)',
    bgSubtle: 'var(--semantic-amber-subtle)',
    borderColor: 'var(--semantic-amber)',
  },
  balanced: {
    subtitle: '14d • 2.0x',
    color: 'var(--accent-brand)',
    bgSubtle: 'var(--accent-brand-subtle)',
    borderColor: 'var(--accent-brand)',
  },
  trend_rider: {
    subtitle: '60d • ∞ TP',
    color: 'var(--semantic-emerald)',
    bgSubtle: 'var(--semantic-emerald-subtle)',
    borderColor: 'var(--semantic-emerald)',
  },
};

type ChartSeriesKey = 'sniper' | 'balanced' | 'trend_rider' | 'iwm';
type ChartScaleMode = 'return_pct' | 'nav_usd';

const EPOCH_DRIFT_THRESHOLD_MS = 24 * 60 * 60 * 1000;

function formatCurrencyCompact(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  }).format(value);
}

function formatSignedPct(value: number): string {
  return `${value >= 0 ? '+' : ''}${value.toFixed(2)}%`;
}

function formatSignedR(value: number): string {
  return `${value >= 0 ? '+' : ''}${value.toFixed(2)}R`;
}

function getSeriesRawValue(point: AlignedEquitySeriesPoint, key: ChartSeriesKey): number {
  switch (key) {
    case 'sniper':
      return point.sniper_nav;
    case 'balanced':
      return point.balanced_nav;
    case 'trend_rider':
      return point.trend_rider_nav;
    case 'iwm':
      return point.benchmark_iwm_norm;
  }
}

interface MultiLineEquityChartProps {
  points: AlignedEquitySeriesPoint[];
  scaleMode: ChartScaleMode;
  visibleSeries: Record<ChartSeriesKey, boolean>;
  benchmarkLabel: string;
}

const MultiLineEquityChart: React.FC<MultiLineEquityChartProps> = ({
  points,
  scaleMode,
  visibleSeries,
  benchmarkLabel,
}) => {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const normalized = useMemo(() => {
    if (points.length === 0) return [];
    const base = points[0];
    const baseSniper = base.sniper_nav > 0 ? base.sniper_nav : 100000;
    const baseBalanced = base.balanced_nav > 0 ? base.balanced_nav : 100000;
    const baseTrend = base.trend_rider_nav > 0 ? base.trend_rider_nav : 100000;
    const baseIwm = base.benchmark_iwm_norm > 0 ? base.benchmark_iwm_norm : 100000;

    return points.map((p) => ({
      date: p.date,
      raw: p,
      values: {
        sniper:
          scaleMode === 'return_pct'
            ? ((p.sniper_nav / baseSniper) - 1) * 100
            : p.sniper_nav,
        balanced:
          scaleMode === 'return_pct'
            ? ((p.balanced_nav / baseBalanced) - 1) * 100
            : p.balanced_nav,
        trend_rider:
          scaleMode === 'return_pct'
            ? ((p.trend_rider_nav / baseTrend) - 1) * 100
            : p.trend_rider_nav,
        iwm:
          scaleMode === 'return_pct'
            ? ((p.benchmark_iwm_norm / baseIwm) - 1) * 100
            : p.benchmark_iwm_norm,
      },
    }));
  }, [points, scaleMode]);

  if (normalized.length === 0) {
    return (
      <div className="rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-canvas)] py-10 px-4 text-center text-xs text-[var(--text-muted)]">
        No aligned historical equity observations available yet.
      </div>
    );
  }

  const width = 740;
  const height = 248;
  const padLeft = 58;
  const padRight = 18;
  const padTop = 18;
  const padBottom = 30;
  const plotWidth = width - padLeft - padRight;
  const plotHeight = height - padTop - padBottom;

  const activeKeys: ChartSeriesKey[] = (
    ['sniper', 'balanced', 'trend_rider', 'iwm'] as ChartSeriesKey[]
  ).filter((k) => visibleSeries[k]);

  const allValues: number[] = [];
  normalized.forEach((row) => {
    activeKeys.forEach((k) => {
      allValues.push(row.values[k]);
    });
  });

  if (allValues.length === 0) {
    allValues.push(0);
  }

  let minVal = Math.min(...allValues);
  let maxVal = Math.max(...allValues);
  if (Math.abs(maxVal - minVal) < 0.0001) {
    const pad = scaleMode === 'return_pct' ? 1.5 : Math.max(1000, Math.abs(minVal) * 0.02);
    minVal -= pad;
    maxVal += pad;
  } else {
    const span = maxVal - minVal;
    minVal -= span * 0.1;
    maxVal += span * 0.1;
  }

  const xForIdx = (idx: number) => {
    if (normalized.length === 1) return padLeft + plotWidth / 2;
    return padLeft + (idx / (normalized.length - 1)) * plotWidth;
  };

  const yForVal = (val: number) =>
    padTop + ((maxVal - val) / (maxVal - minVal)) * plotHeight;

  const buildPath = (key: ChartSeriesKey) =>
    normalized
      .map((row, idx) => `${idx === 0 ? 'M' : 'L'} ${xForIdx(idx).toFixed(2)} ${yForVal(row.values[key]).toFixed(2)}`)
      .join(' ');

  const gridTicks = [0, 0.25, 0.5, 0.75, 1].map((t) => maxVal - t * (maxVal - minVal));

  const seriesMeta: Array<{
    key: ChartSeriesKey;
    label: string;
    stroke: string;
    strokeWidth: number;
    dashed?: boolean;
  }> = [
    { key: 'iwm', label: benchmarkLabel, stroke: 'var(--text-muted)', strokeWidth: 1.6, dashed: true },
    { key: 'sniper', label: 'Sniper', stroke: 'var(--semantic-amber)', strokeWidth: 2 },
    { key: 'trend_rider', label: 'Trend Rider', stroke: 'var(--semantic-emerald)', strokeWidth: 2 },
    { key: 'balanced', label: 'Balanced', stroke: 'var(--accent-brand)', strokeWidth: 2.5 },
  ];

  const activeIdx = hoverIdx !== null && hoverIdx < normalized.length ? hoverIdx : normalized.length - 1;
  const activeRow = normalized[activeIdx];

  const handlePointerMove = (e: React.MouseEvent<SVGSVGElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = ((e.clientX - rect.left) / rect.width) * width;
    const clamped = Math.max(padLeft, Math.min(width - padRight, relX));
    const ratio = (clamped - padLeft) / Math.max(plotWidth, 1);
    const idx = Math.round(ratio * (normalized.length - 1));
    setHoverIdx(Math.max(0, Math.min(normalized.length - 1, idx)));
  };

  const formatMetric = (val: number) =>
    scaleMode === 'return_pct' ? formatSignedPct(val) : formatCurrencyCompact(val);

  const labelStep = Math.max(1, Math.floor((normalized.length - 1) / 4));
  const xLabelIndices: number[] = [];
  for (let i = 0; i < normalized.length; i += labelStep) {
    xLabelIndices.push(i);
  }
  if (xLabelIndices[xLabelIndices.length - 1] !== normalized.length - 1) {
    xLabelIndices.push(normalized.length - 1);
  }

  return (
    <div dir="ltr" className="space-y-2.5">
      {/* Live Crosshair Readout Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] font-mono-tabular">
        <span className="text-[var(--text-muted)] font-semibold">{activeRow.date}</span>
        <div className="flex flex-wrap items-center gap-3">
          {visibleSeries.sniper && (
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[var(--semantic-amber)]" />
              <span className="text-[var(--text-secondary)]">Sniper:</span>
              <span className="font-semibold text-[var(--text-primary)]">
                {formatMetric(activeRow.values.sniper)}
              </span>
            </span>
          )}
          {visibleSeries.balanced && (
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[var(--accent-brand)]" />
              <span className="text-[var(--text-secondary)]">Balanced:</span>
              <span className="font-semibold text-[var(--text-primary)]">
                {formatMetric(activeRow.values.balanced)}
              </span>
            </span>
          )}
          {visibleSeries.trend_rider && (
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[var(--semantic-emerald)]" />
              <span className="text-[var(--text-secondary)]">Trend Rider:</span>
              <span className="font-semibold text-[var(--text-primary)]">
                {formatMetric(activeRow.values.trend_rider)}
              </span>
            </span>
          )}
          {visibleSeries.iwm && (
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2.5 h-0.5 bg-[var(--text-muted)]" />
              <span className="text-[var(--text-secondary)]">IWM:</span>
              <span className="font-semibold text-[var(--text-secondary)]">
                {formatMetric(activeRow.values.iwm)}
              </span>
            </span>
          )}
        </div>
      </div>

      {/* Synchronized Multi-Line SVG Canvas */}
      <div className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="w-full h-auto block select-none cursor-crosshair"
          role="img"
          aria-label="Synchronized multi-lens equity curve overlay versus IWM benchmark"
          onMouseMove={handlePointerMove}
          onMouseLeave={() => setHoverIdx(null)}
        >
          {/* Horizontal Grid Lines & Y-Axis Labels */}
          {gridTicks.map((tick, idx) => {
            const y = yForVal(tick);
            const isZeroLine = scaleMode === 'return_pct' && Math.abs(tick) < 0.05;
            return (
              <g key={idx}>
                <line
                  x1={padLeft}
                  y1={y}
                  x2={width - padRight}
                  y2={y}
                  stroke={isZeroLine ? 'var(--border-strong)' : 'var(--border-subtle)'}
                  strokeDasharray={isZeroLine ? undefined : '3 3'}
                  strokeWidth={isZeroLine ? 1.2 : 1}
                />
                <text
                  x={padLeft - 8}
                  y={y + 3.5}
                  textAnchor="end"
                  fill="var(--text-muted)"
                  fontSize="10"
                  fontFamily="JetBrains Mono, monospace"
                >
                  {scaleMode === 'return_pct'
                    ? `${tick >= 0 ? '+' : ''}${tick.toFixed(1)}%`
                    : `$${(tick / 1000).toFixed(1)}k`}
                </text>
              </g>
            );
          })}

          {/* Baseline 0% reference when in return_pct mode */}
          {scaleMode === 'return_pct' && minVal < 0 && maxVal > 0 && (
            <line
              x1={padLeft}
              y1={yForVal(0)}
              x2={width - padRight}
              y2={yForVal(0)}
              stroke="var(--border-strong)"
              strokeWidth="1"
              strokeDasharray="2 2"
            />
          )}

          {/* Multi-Line Paths */}
          {seriesMeta.map((series) => {
            if (!visibleSeries[series.key]) return null;
            return (
              <path
                key={series.key}
                d={buildPath(series.key)}
                fill="none"
                stroke={series.stroke}
                strokeWidth={series.strokeWidth}
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeDasharray={series.dashed ? '5 4' : undefined}
              />
            );
          })}

          {/* Active Crosshair Line & Dots */}
          <line
            x1={xForIdx(activeIdx)}
            y1={padTop}
            x2={xForIdx(activeIdx)}
            y2={height - padBottom}
            stroke="var(--border-strong)"
            strokeWidth="1"
            strokeDasharray="3 3"
          />

          {seriesMeta.map((series) => {
            if (!visibleSeries[series.key]) return null;
            const cx = xForIdx(activeIdx);
            const cy = yForVal(activeRow.values[series.key]);
            return (
              <circle
                key={`dot-${series.key}`}
                cx={cx}
                cy={cy}
                r={series.key === 'balanced' ? 4 : 3.2}
                fill={series.stroke}
                stroke="var(--bg-canvas)"
                strokeWidth="1.5"
              />
            );
          })}

          {/* X-Axis Trading Date Ticks */}
          {xLabelIndices.map((idx) => (
            <text
              key={`x-${idx}`}
              x={xForIdx(idx)}
              y={height - 10}
              textAnchor={
                idx === 0
                  ? 'start'
                  : idx === normalized.length - 1
                  ? 'end'
                  : 'middle'
              }
              fill="var(--text-muted)"
              fontSize="10"
              fontFamily="JetBrains Mono, monospace"
            >
              {normalized[idx].date.slice(5)}
            </text>
          ))}
        </svg>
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
  const { t, language } = usePreferences();
  const [data, setData] = useState<ParliamentComparisonResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [scaleMode, setScaleMode] = useState<ChartScaleMode>('return_pct');
  const [visibleSeries, setVisibleSeries] = useState<Record<ChartSeriesKey, boolean>>({
    sniper: true,
    balanced: true,
    trend_rider: true,
    iwm: true,
  });

  const loadComparison = useCallback(async (forceBust = false) => {
    setLoading(true);
    setError(null);
    try {
      const response = await sirixClient.getParliamentComparison(forceBust);
      setData(response);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : 'Failed to load Style Parliament comparison telemetry.'
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      void loadComparison(false);
    }
  }, [open, loadComparison]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [open, onClose]);

  // Detect Epoch Drift > 24h across ACTIVE lenses & clip chart to common trading date
  const { staleLensIds, hasEpochDrift, clippedSeries } = useMemo(() => {
    if (!data) {
      return {
        staleLensIds: new Set<StyleLensId>(),
        hasEpochDrift: false,
        clippedSeries: [] as AlignedEquitySeriesPoint[],
      };
    }

    const activeTimestamps: Array<{ lensId: StyleLensId; ts: number; dateStr: string }> = [];
    data.lenses.forEach((lens) => {
      if (lens.lens_status === 'ACTIVE' && lens.as_of_utc) {
        const parsed = Date.parse(lens.as_of_utc);
        if (!Number.isNaN(parsed)) {
          activeTimestamps.push({
            lensId: lens.lens_id,
            ts: parsed,
            dateStr: lens.as_of_utc.slice(0, 10),
          });
        }
      }
    });

    const staleSet = new Set<StyleLensId>();
    let commonDateCutoff: string | null = null;

    if (activeTimestamps.length >= 2) {
      const maxTs = Math.max(...activeTimestamps.map((x) => x.ts));
      activeTimestamps.forEach((entry) => {
        if (maxTs - entry.ts > EPOCH_DRIFT_THRESHOLD_MS) {
          staleSet.add(entry.lensId);
        }
      });
      if (staleSet.size > 0) {
        commonDateCutoff = activeTimestamps
          .map((x) => x.dateStr)
          .sort()[0];
      }
    }

    const series = data.aligned_equity_series || [];
    const clipped =
      commonDateCutoff !== null
        ? series.filter((pt) => pt.date <= commonDateCutoff!)
        : series;

    return {
      staleLensIds: staleSet,
      hasEpochDrift: staleSet.size > 0,
      clippedSeries: clipped.length > 0 ? clipped : series,
    };
  }, [data]);

  const toggleSeries = (key: ChartSeriesKey) => {
    setVisibleSeries((prev) => {
      const next = { ...prev, [key]: !prev[key] };
      if (!next.sniper && !next.balanced && !next.trend_rider && !next.iwm) {
        return prev;
      }
      return next;
    });
  };

  if (!open) return null;

  const renderLensCard = (card: LensComparisonCardDTO) => {
    const meta = LENS_META[card.lens_id];
    const isSelected = card.lens_id === activeLens;
    const isAwaiting = card.lens_status === 'AWAITING_NEXT_EOD';
    const isStale = staleLensIds.has(card.lens_id);
    const positiveReturn = card.cumulative_return_pct >= 0;

    return (
      <div
        key={card.lens_id}
        className={`min-w-[260px] sm:min-w-0 snap-start rounded-xl border p-4 flex flex-col justify-between gap-3.5 transition-all bg-[var(--bg-canvas)] ${
          isSelected
            ? 'border-[var(--accent-brand)] ring-1 ring-[var(--accent-brand)]/40'
            : 'border-[var(--border-subtle)]'
        }`}
      >
        <div className="space-y-3">
          {/* Card Header */}
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span
                  className="w-2.5 h-2.5 rounded-full shrink-0"
                  style={{ backgroundColor: meta.color }}
                />
                <h3 className="text-sm font-bold text-[var(--text-primary)] truncate">
                  {card.display_name}
                </h3>
              </div>
              <div
                dir="ltr"
                className="text-[11px] font-mono-tabular text-[var(--text-muted)] mt-0.5"
              >
                {meta.subtitle}
              </div>
            </div>

            <div className="flex flex-col items-end gap-1 shrink-0">
              {isSelected && (
                <span className="px-2 py-0.5 rounded text-[9px] font-mono-tabular font-bold uppercase tracking-wider bg-[var(--accent-brand-subtle)] text-[var(--accent-brand)] border border-[var(--accent-brand)]/40">
                  {t.parliament.activeLensTag}
                </span>
              )}
              {isAwaiting && (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[9px] font-mono-tabular font-bold uppercase bg-[var(--semantic-amber-subtle)] text-[var(--semantic-amber)] border border-[var(--semantic-amber)]/40">
                  <Hourglass className="w-2.5 h-2.5" />
                  {t.parliament.awaitingNextEodBadge}
                </span>
              )}
              {!isAwaiting && isStale && (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[9px] font-mono-tabular font-bold bg-[var(--semantic-amber-subtle)] text-[var(--semantic-amber)] border border-[var(--semantic-amber)]/40">
                  <Clock className="w-2.5 h-2.5" />
                  {t.parliament.staleEpochBadge}
                </span>
              )}
            </div>
          </div>

          {isAwaiting ? (
            <div className="rounded-lg border border-dashed border-[var(--semantic-amber)]/40 bg-[var(--semantic-amber-subtle)]/40 p-3 text-xs text-[var(--text-secondary)] leading-relaxed">
              {t.parliament.awaitingNextEodTitle}
            </div>
          ) : (
            <>
              {/* Primary Total Return & Equity */}
              <div className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-subtle)] p-3">
                <div className="text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                  {t.parliament.totalReturn}
                </div>
                <div className="flex items-baseline justify-between gap-2 mt-1">
                  <span
                    dir="ltr"
                    className={`text-xl font-bold font-mono-tabular ${
                      positiveReturn
                        ? 'text-[var(--semantic-emerald)]'
                        : 'text-[var(--semantic-crimson)]'
                    }`}
                  >
                    {formatSignedPct(card.cumulative_return_pct)}
                  </span>
                  <span
                    dir="ltr"
                    className="text-xs font-mono-tabular text-[var(--text-secondary)]"
                  >
                    {formatCurrencyCompact(card.total_equity_usd)}
                  </span>
                </div>
              </div>

              {/* 3-Metric Comparative Grid */}
              <div className="grid grid-cols-3 gap-2">
                <div className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-subtle)] p-2">
                  <div className="text-[10px] text-[var(--text-muted)] truncate">
                    {t.parliament.winRate}
                  </div>
                  <div
                    dir="ltr"
                    className="text-xs font-mono-tabular font-bold text-[var(--text-primary)] mt-0.5"
                  >
                    {card.win_rate_pct.toFixed(1)}%
                  </div>
                </div>
                <div className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-subtle)] p-2">
                  <div className="text-[10px] text-[var(--text-muted)] truncate">
                    {t.parliament.avgWinnerR}
                  </div>
                  <div
                    dir="ltr"
                    className="text-xs font-mono-tabular font-bold text-[var(--semantic-emerald)] mt-0.5"
                  >
                    {formatSignedR(card.avg_winner_r)}
                  </div>
                </div>
                <div className="rounded-lg bg-[var(--bg-surface)] border border-[var(--border-subtle)] p-2">
                  <div className="text-[10px] text-[var(--text-muted)] truncate">
                    {t.parliament.maxDrawdown}
                  </div>
                  <div
                    dir="ltr"
                    className="text-xs font-mono-tabular font-bold text-[var(--semantic-crimson)] mt-0.5"
                  >
                    {card.max_drawdown_pct.toFixed(2)}%
                  </div>
                </div>
              </div>

              {/* Heat & Capacity Telemetry */}
              <div className="flex items-center justify-between text-[11px] font-mono-tabular text-[var(--text-secondary)] pt-1 border-t border-[var(--border-subtle)]">
                <span>{t.parliament.heatAndPositions}</span>
                <span dir="ltr" className="text-[var(--text-primary)] font-semibold">
                  {card.portfolio_heat_pct.toFixed(1)}% / {card.max_heat_cap_pct.toFixed(1)}% •{' '}
                  {card.open_positions_count}/{card.max_positions_cap}
                </span>
              </div>
            </>
          )}
        </div>

        {/* Read-Only Switch Context CTA */}
        <button
          type="button"
          onClick={() => {
            onSelectLens(card.lens_id);
            onClose();
          }}
          className={`w-full py-2 px-3 rounded-lg text-xs font-semibold inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
            isSelected
              ? 'bg-[var(--bg-surface)] border border-[var(--border-strong)] text-[var(--text-primary)]'
              : 'bg-[var(--accent-brand-subtle)] border border-[var(--accent-brand)]/40 text-[var(--accent-brand)] hover:bg-[var(--accent-brand)] hover:text-slate-950'
          }`}
        >
          <span>{t.parliament.inspectLensBtn}</span>
          <ArrowUpRight className="w-3.5 h-3.5" />
        </button>
      </div>
    );
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/70 backdrop-blur-xs flex items-end sm:items-center justify-center sm:p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label={t.parliament.drawerTitle}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-5xl max-h-[92vh] rounded-t-2xl sm:rounded-2xl border sirix-surface flex flex-col overflow-hidden shadow-2xl"
      >
        {/* Header Strip */}
        <div className="px-5 py-4 border-b border-[var(--border-subtle)] flex items-start justify-between gap-4 shrink-0">
          <div className="space-y-1 min-w-0">
            <div className="flex items-center gap-2">
              <BarChart3 className="w-4 h-4 text-[var(--accent-brand)] shrink-0" />
              <h2 className="text-base font-bold text-[var(--text-primary)] truncate">
                {t.parliament.drawerTitle}
              </h2>
              {data && (
                <span
                  dir="ltr"
                  className="hidden sm:inline-flex items-center px-2 py-0.5 rounded text-[10px] font-mono-tabular font-semibold bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[var(--text-secondary)]"
                >
                  Epoch #{data.epoch_id}
                </span>
              )}
            </div>
            <p className="text-xs text-[var(--text-secondary)]">
              {t.parliament.drawerSubtitle}
            </p>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => void loadComparison(true)}
              disabled={loading}
              aria-label="Refresh Parliament comparison"
              className="p-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--accent-brand)] text-[var(--text-secondary)] cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close Parliament Arena"
              className="p-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--border-strong)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Scrollable Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-6">
          {error && (
            <div
              role="alert"
              className="rounded-xl border border-[var(--semantic-crimson)] bg-[var(--semantic-crimson-subtle)] px-4 py-3 flex items-center justify-between gap-3 text-xs"
            >
              <div className="flex items-center gap-2 text-[var(--semantic-crimson)]">
                <AlertTriangle className="w-4 h-4 shrink-0" />
                <span>{error}</span>
              </div>
              <button
                type="button"
                onClick={() => void loadComparison(true)}
                className="px-3 py-1 rounded-lg bg-[var(--semantic-crimson)] text-white font-semibold cursor-pointer"
              >
                Retry
              </button>
            </div>
          )}

          {loading && !data ? (
            <div className="py-16 flex flex-col items-center justify-center gap-3 text-xs text-[var(--text-secondary)]">
              <RefreshCw className="w-5 h-5 text-[var(--accent-brand)] animate-spin" />
              <span className="font-mono-tabular">Loading Style Parliament telemetry...</span>
            </div>
          ) : data ? (
            <>
              {/* Epoch Drift Warning Banner (> 24h lag across active lenses) */}
              {hasEpochDrift && (
                <div
                  role="status"
                  className="rounded-xl border border-[var(--semantic-amber)]/50 bg-[var(--semantic-amber-subtle)] px-4 py-2.5 flex items-center gap-2.5 text-xs text-[var(--semantic-amber)]"
                >
                  <Clock className="w-4 h-4 shrink-0" />
                  <span>{t.parliament.staleEpochClipNote}</span>
                </div>
              )}

              {/* Top Section: 3-Column Comparative Matrix (Horizontal scroll on <640px, 3-col grid on >=640px) */}
              <section aria-label="Style Parliament Comparative Matrix">
                <div className="flex overflow-x-auto snap-x snap-mandatory gap-3 pb-1 sm:grid sm:grid-cols-3 sm:overflow-visible sm:pb-0">
                  {data.lenses.map(renderLensCard)}
                </div>
              </section>

              {/* Bottom Section: Synchronized Multi-Line Equity Curve Overlay */}
              <section
                aria-label="Synchronized Multi-Line Equity Curve Overlay"
                className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h3 className="text-sm font-bold text-[var(--text-primary)]">
                      {t.parliament.equityOverlayTitle}
                    </h3>
                    <p className="text-[11px] text-[var(--text-secondary)]">
                      {t.parliament.equityOverlaySubtitle}
                    </p>
                  </div>

                  {/* Scale Mode Toggle (% Return vs USD NAV) */}
                  <div
                    dir="ltr"
                    className="inline-flex items-center rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5 text-[11px] font-mono-tabular"
                  >
                    <button
                      type="button"
                      onClick={() => setScaleMode('return_pct')}
                      className={`px-2.5 py-1 rounded-md font-semibold cursor-pointer transition-colors ${
                        scaleMode === 'return_pct'
                          ? 'bg-[var(--accent-brand)] text-slate-950'
                          : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                      }`}
                    >
                      % Return
                    </button>
                    <button
                      type="button"
                      onClick={() => setScaleMode('nav_usd')}
                      className={`px-2.5 py-1 rounded-md font-semibold cursor-pointer transition-colors ${
                        scaleMode === 'nav_usd'
                          ? 'bg-[var(--accent-brand)] text-slate-950'
                          : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                      }`}
                    >
                      NAV ($)
                    </button>
                  </div>
                </div>

                {/* Series Filter Checkboxes */}
                <div dir="ltr" className="flex flex-wrap items-center gap-2">
                  {(
                    [
                      { key: 'sniper' as ChartSeriesKey, label: 'Sniper', color: 'var(--semantic-amber)' },
                      { key: 'balanced' as ChartSeriesKey, label: 'Balanced', color: 'var(--accent-brand)' },
                      { key: 'trend_rider' as ChartSeriesKey, label: 'Trend Rider', color: 'var(--semantic-emerald)' },
                      { key: 'iwm' as ChartSeriesKey, label: t.parliament.benchmarkIwm, color: 'var(--text-muted)' },
                    ]
                  ).map((item) => {
                    const active = visibleSeries[item.key];
                    const latestPoint = clippedSeries[clippedSeries.length - 1];
                    const firstPoint = clippedSeries[0];
                    const deltaPct =
                      latestPoint && firstPoint && getSeriesRawValue(firstPoint, item.key) > 0
                        ? ((getSeriesRawValue(latestPoint, item.key) /
                            getSeriesRawValue(firstPoint, item.key)) -
                            1) *
                          100
                        : 0;

                    return (
                      <button
                        key={item.key}
                        type="button"
                        onClick={() => toggleSeries(item.key)}
                        className={`inline-flex items-center gap-2 px-2.5 py-1 rounded-lg border text-[11px] font-mono-tabular transition-all cursor-pointer ${
                          active
                            ? 'bg-[var(--bg-canvas)] border-[var(--border-strong)] text-[var(--text-primary)]'
                            : 'bg-transparent border-[var(--border-subtle)] text-[var(--text-muted)] opacity-55'
                        }`}
                      >
                        <span
                          className={`inline-block ${
                            item.key === 'iwm' ? 'w-3 h-0.5' : 'w-2 h-2 rounded-full'
                          }`}
                          style={{ backgroundColor: item.color }}
                        />
                        <span className="font-semibold">{item.label}</span>
                        <span className="text-[10px] text-[var(--text-secondary)]">
                          {formatSignedPct(deltaPct)}
                        </span>
                      </button>
                    );
                  })}
                </div>

                <MultiLineEquityChart
                  points={clippedSeries}
                  scaleMode={scaleMode}
                  visibleSeries={visibleSeries}
                  benchmarkLabel={t.parliament.benchmarkIwm}
                />
              </section>
            </>
          ) : null}
        </div>

        {/* Strict Zero-Override Read-Only Footer */}
        <div className="px-5 py-3 border-t border-[var(--border-subtle)] bg-[var(--bg-canvas)] flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--text-muted)] shrink-0">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-3.5 h-3.5 text-[var(--accent-brand)] shrink-0" />
            <span>{t.parliament.readOnlyFooter}</span>
          </div>
          <TermTooltip term="Zero-Override" language={language} />
        </div>
      </div>
    </div>
  );
};
