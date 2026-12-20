import React, { useMemo, useRef } from 'react';
import {
  BenchmarkKey,
  ChartTimeframeId,
  DeskEquityPoint,
  StyleLensId,
} from '../../types/sirix';
import {
  fmtPct,
  fmtPct1,
  getAvailableBenchmarks,
  isTimeframeAvailable,
  LENS_META,
  LENS_ORDER,
  RebasedEquityPoint,
  TIMEFRAMES,
} from './deskUtils';

interface MultiLensChartProps {
  rawSeries: DeskEquityPoint[];
  rebasedSeries: RebasedEquityPoint[];
  activeLens: StyleLensId;
  visibleLenses: Record<StyleLensId, boolean>;
  timeframe: ChartTimeframeId;
  showBenchmark: boolean;
  benchmarkKey: BenchmarkKey;
  hoverIndex: number | null;
  onToggleLensVisibility: (lens: StyleLensId) => void;
  onSelectTimeframe: (tf: ChartTimeframeId) => void;
  onToggleBenchmark: () => void;
  onCycleBenchmark: () => void;
  onHoverIndexChange: (idx: number | null) => void;
}

export const MultiLensChart: React.FC<MultiLensChartProps> = ({
  rawSeries,
  rebasedSeries,
  activeLens,
  visibleLenses,
  timeframe,
  showBenchmark,
  benchmarkKey,
  hoverIndex,
  onToggleLensVisibility,
  onSelectTimeframe,
  onToggleBenchmark,
  onCycleBenchmark,
  onHoverIndexChange,
}) => {
  const hitAreaRef = useRef<SVGRectElement | null>(null);
  const availableBenchmarks = useMemo(() => getAvailableBenchmarks(rawSeries), [rawSeries]);
  const effectiveBenchmark: BenchmarkKey = availableBenchmarks.includes(benchmarkKey)
    ? benchmarkKey
    : 'iwm';

  const visibleKeys = useMemo(
    () => LENS_ORDER.filter((lid) => visibleLenses[lid]),
    [visibleLenses]
  );

  if (rebasedSeries.length < 2) {
    return (
      <section className="rounded-2xl border sirix-surface p-5 text-center space-y-2">
        <h2 className="text-sm font-bold text-[var(--text-primary)]">
          Multi-Lens Performance (%)
        </h2>
        <p className="text-xs text-[var(--text-muted)]">
          Awaiting second EOD session to plot comparative curves.
        </p>
      </section>
    );
  }

  const activeIdx =
    hoverIndex !== null && hoverIndex >= 0 && hoverIndex < rebasedSeries.length
      ? hoverIndex
      : rebasedSeries.length - 1;
  const inspectPt = rebasedSeries[activeIdx];
  const inspectBmVal = inspectPt[effectiveBenchmark] ?? inspectPt.iwm;

  // Compute Y-axis bounds across all visible curves + optional benchmark
  const allVals: number[] = [0];
  rebasedSeries.forEach((pt) => {
    visibleKeys.forEach((lid) => allVals.push(pt[lid]));
    if (showBenchmark) {
      const bmVal = pt[effectiveBenchmark];
      if (bmVal !== null && bmVal !== undefined) {
        allVals.push(bmVal);
      }
    }
  });
  const rawMin = Math.min(...allVals);
  const rawMax = Math.max(...allVals);
  const pad = Math.max(0.4, (rawMax - rawMin) * 0.14);
  const minVal = rawMin - pad;
  const maxVal = rawMax + pad;
  const span = Math.max(0.1, maxVal - minVal);

  const W = 740;
  const H = 250;
  const pL = 16;
  const pR = 66;
  const pT = 18;
  const pB = 30;
  const plotW = W - pL - pR;
  const plotH = H - pT - pB;

  const xAt = (idx: number) =>
    rebasedSeries.length <= 1
      ? pL + plotW / 2
      : pL + (idx / (rebasedSeries.length - 1)) * plotW;
  const yAt = (v: number) => pT + plotH - ((v - minVal) / span) * plotH;

  const buildPath = (getter: (pt: RebasedEquityPoint) => number | null) => {
    let cmd = '';
    rebasedSeries.forEach((pt, idx) => {
      const val = getter(pt);
      if (val === null || val === undefined) return;
      cmd += `${cmd === '' ? 'M' : ' L'} ${xAt(idx).toFixed(1)} ${yAt(val).toFixed(1)}`;
    });
    return cmd;
  };

  const zeroY = yAt(0);
  const showZero = 0 >= minVal && 0 <= maxVal;

  const xTickIndices =
    rebasedSeries.length <= 6
      ? rebasedSeries.map((_, i) => i)
      : [
          0,
          Math.floor(rebasedSeries.length * 0.25),
          Math.floor(rebasedSeries.length * 0.5),
          Math.floor(rebasedSeries.length * 0.75),
          rebasedSeries.length - 1,
        ];

  const orderedLenses = [
    ...visibleKeys.filter((k) => k !== activeLens),
    ...visibleKeys.filter((k) => k === activeLens),
  ];

  const handlePointerX = (clientX: number) => {
    const el = hitAreaRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const idx = Math.round(ratio * (rebasedSeries.length - 1));
    if (idx !== hoverIndex) {
      onHoverIndexChange(idx);
    }
  };

  const bmLabel = effectiveBenchmark.toUpperCase();

  return (
    <section
      aria-label="Multi-Lens Performance Chart"
      className="rounded-2xl border sirix-surface p-4 sm:p-5 space-y-3"
    >
      {/* Top Row: Title + Re-based Date Readout + Benchmark Controls */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm sm:text-base font-bold text-[var(--text-primary)]">
            Multi-Lens Performance (%)
          </h2>
          <p className="text-xs text-[var(--text-secondary)]">
            Re-based to 0.0% at start ·{' '}
            <span dir="ltr" className="font-mono-tabular font-semibold text-[var(--text-primary)]">
              {inspectPt.date}
            </span>
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <button
            type="button"
            onClick={onToggleBenchmark}
            className={`px-2.5 py-1 rounded-lg border transition-colors cursor-pointer inline-flex items-center gap-1.5 ${
              showBenchmark
                ? 'border-[var(--accent-brand)] bg-[var(--accent-brand-subtle)] text-[var(--text-primary)] font-semibold'
                : 'border-[var(--border-subtle)] text-[var(--text-muted)]'
            }`}
          >
            <span className="w-3.5 border-t-2 border-dashed border-current" />
            <span dir="ltr" className="font-mono-tabular">
              {bmLabel}
            </span>
            <span dir="ltr" className="font-mono-tabular">
              {fmtPct(inspectBmVal)}
            </span>
          </button>

          {showBenchmark && availableBenchmarks.length > 1 && (
            <button
              type="button"
              onClick={onCycleBenchmark}
              title="Switch benchmark index"
              className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] font-mono-tabular cursor-pointer"
            >
              {availableBenchmarks
                .filter((b) => b !== effectiveBenchmark)
                .map((b) => b.toUpperCase())
                .join(' / ')}{' '}
              ⇄
            </button>
          )}
        </div>
      </div>

      {/* Interactive Lens Visibility Legend Readouts */}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {LENS_ORDER.map((lid) => {
          const meta = LENS_META[lid];
          const vis = visibleLenses[lid];
          const isAct = lid === activeLens;
          const val = inspectPt[lid];
          const isPos = val >= 0;

          return (
            <button
              key={lid}
              type="button"
              onClick={() => onToggleLensVisibility(lid)}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border transition-all cursor-pointer ${
                vis
                  ? isAct
                    ? 'border-[var(--accent-brand)] bg-[var(--accent-brand-subtle)]'
                    : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)]'
                  : 'border-[var(--border-subtle)] opacity-45'
              }`}
            >
              <span
                className="w-2.5 h-2.5 rounded-full shrink-0"
                style={{ backgroundColor: meta.colorVar }}
              />
              <span className="font-semibold text-[var(--text-primary)]">{meta.name}</span>
              <span
                dir="ltr"
                className="font-mono-tabular font-bold"
                style={{
                  color: isPos ? 'var(--semantic-emerald)' : 'var(--semantic-crimson)',
                }}
              >
                {fmtPct(val)}
              </span>
            </button>
          );
        })}
      </div>

      {/* SVG Multi-Lens Line Chart (Always Line Chart — including 1D) */}
      <div dir="ltr" className="w-full">
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="w-full h-56 sm:h-64 overflow-visible select-none touch-none"
          role="img"
          aria-label="Multi-Lens Comparative Return Percentage Line Chart"
        >
          {/* Horizontal Grid Lines */}
          {[0.15, 0.5, 0.85].map((ratio, idx) => {
            const y = pT + plotH * ratio;
            const v = maxVal - span * ratio;
            return (
              <g key={idx}>
                <line
                  x1={pL}
                  y1={y}
                  x2={W - pR}
                  y2={y}
                  stroke="var(--border-subtle)"
                  strokeDasharray="3 4"
                  strokeWidth="1"
                />
                <text
                  x={W - pR + 8}
                  y={y + 4}
                  fill="var(--text-muted)"
                  fontSize="12"
                  fontFamily="JetBrains Mono, monospace"
                >
                  {fmtPct1(v)}
                </text>
              </g>
            );
          })}

          {/* 0.0% Baseline */}
          {showZero && (
            <line
              x1={pL}
              y1={zeroY}
              x2={W - pR}
              y2={zeroY}
              stroke="var(--border-strong)"
              strokeWidth="1.2"
            />
          )}

          {/* Dashed Benchmark Reference Line */}
          {showBenchmark && (
            <path
              d={buildPath((pt) => pt[effectiveBenchmark])}
              fill="none"
              stroke="var(--text-muted)"
              strokeWidth="1.8"
              strokeDasharray="6 5"
              strokeLinecap="round"
              opacity={0.85}
            />
          )}

          {/* Simultaneous Lens Curves (Active Lens Emphasized on Top) */}
          {orderedLenses.map((lid) => {
            const isAct = lid === activeLens;
            const col = LENS_META[lid].colorVar;
            return (
              <g key={lid}>
                <path
                  d={buildPath((pt) => pt[lid])}
                  fill="none"
                  stroke={col}
                  strokeWidth={isAct ? 3.2 : 1.9}
                  strokeOpacity={isAct ? 1 : 0.65}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                />
                <circle
                  cx={xAt(activeIdx)}
                  cy={yAt(inspectPt[lid])}
                  r={isAct ? 5 : 3.5}
                  fill={col}
                  stroke="var(--bg-surface)"
                  strokeWidth="1.5"
                />
              </g>
            );
          })}

          {/* Benchmark Marker */}
          {showBenchmark && inspectPt[effectiveBenchmark] !== null && (
            <circle
              cx={xAt(activeIdx)}
              cy={yAt(inspectPt[effectiveBenchmark] as number)}
              r="3.2"
              fill="var(--text-muted)"
            />
          )}

          {/* Vertical Crosshair Guide */}
          <line
            x1={xAt(activeIdx)}
            y1={pT}
            x2={xAt(activeIdx)}
            y2={pT + plotH}
            stroke="var(--text-muted)"
            strokeOpacity={0.45}
            strokeDasharray="2 3"
            strokeWidth="1"
          />

          {/* X-Axis Dates */}
          {xTickIndices.map((idx) => (
            <text
              key={`${idx}-${rebasedSeries[idx].date}`}
              x={xAt(idx)}
              y={H - 6}
              textAnchor="middle"
              fill="var(--text-muted)"
              fontSize="12"
              fontFamily="JetBrains Mono, monospace"
            >
              {rebasedSeries[idx].date.slice(5)}
            </text>
          ))}

          {/* Interactive Pointer Hit Area */}
          <rect
            ref={hitAreaRef}
            x={pL}
            y={pT}
            width={plotW}
            height={plotH}
            fill="transparent"
            style={{ cursor: 'crosshair' }}
            onMouseMove={(e) => handlePointerX(e.clientX)}
            onMouseLeave={() => onHoverIndexChange(null)}
            onTouchMove={(e) => {
              if (e.touches[0]) handlePointerX(e.touches[0].clientX);
            }}
            onTouchEnd={() => onHoverIndexChange(null)}
          />
        </svg>
      </div>

      {/* Timeframe Selector Bar (1D .. ALL) */}
      <div
        dir="ltr"
        className="pt-2.5 border-t border-[var(--border-subtle)] flex items-center justify-between gap-1 overflow-x-auto"
      >
        {TIMEFRAMES.map((tf) => {
          const available = isTimeframeAvailable(rawSeries, tf);
          const isAct = timeframe === tf.id;
          return (
            <button
              key={tf.id}
              type="button"
              disabled={!available}
              onClick={() => onSelectTimeframe(tf.id)}
              title={
                !available
                  ? `${tf.label} requires ${tf.minBarsRequired}+ trading days of live history`
                  : `View ${tf.label} re-based to 0.0%`
              }
              className={`px-2.5 py-1.5 rounded-lg text-xs font-mono-tabular font-semibold whitespace-nowrap transition-colors ${
                !available
                  ? 'opacity-35 cursor-not-allowed text-[var(--text-muted)]'
                  : isAct
                  ? 'bg-[var(--accent-brand)] text-slate-950 cursor-pointer'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-surface-hover)] cursor-pointer'
              }`}
            >
              {tf.label}
            </button>
          );
        })}
      </div>
    </section>
  );
};
