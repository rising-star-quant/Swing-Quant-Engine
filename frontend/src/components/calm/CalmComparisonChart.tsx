import React, { useMemo, useState } from 'react';
import { CalmAlignedEquityPoint, CalmTimeframe } from '../../types/sirix';

interface CalmComparisonChartProps {
  series: CalmAlignedEquityPoint[];
}

const TIMEFRAMES: CalmTimeframe[] = ['1D', '1W', '1M', '3M', 'YTD', 'ALL'];

function sliceByTimeframe(
  points: CalmAlignedEquityPoint[],
  timeframe: CalmTimeframe
): CalmAlignedEquityPoint[] {
  if (points.length <= 2 || timeframe === 'ALL') return points;

  const lastDateStr = points[points.length - 1].date;
  const lastDate = new Date(`${lastDateStr}T00:00:00Z`);
  if (Number.isNaN(lastDate.getTime())) return points;

  let cutoff: Date;
  if (timeframe === '1D') {
    return points.slice(-2);
  } else if (timeframe === '1W') {
    cutoff = new Date(lastDate.getTime() - 7 * 86400 * 1000);
  } else if (timeframe === '1M') {
    cutoff = new Date(lastDate.getTime() - 30 * 86400 * 1000);
  } else if (timeframe === '3M') {
    cutoff = new Date(lastDate.getTime() - 90 * 86400 * 1000);
  } else {
    cutoff = new Date(Date.UTC(lastDate.getUTCFullYear(), 0, 1));
  }

  const cutoffIso = cutoff.toISOString().slice(0, 10);
  const filtered = points.filter((pt) => pt.date >= cutoffIso);
  return filtered.length >= 2 ? filtered : points.slice(-2);
}

function formatSignedPct(val: number): string {
  const sign = val > 0 ? '+' : '';
  return `${sign}${val.toFixed(2)}%`;
}

export const CalmComparisonChart: React.FC<CalmComparisonChartProps> = ({ series }) => {
  const [timeframe, setTimeframe] = useState<CalmTimeframe>('ALL');
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const rebased = useMemo(() => {
    const sliced = sliceByTimeframe(series, timeframe);
    if (sliced.length === 0) return [];
    const basePortfolio = sliced[0].portfolio_nav || 100000;
    const baseSpy = sliced[0].spy_norm || 100;
    return sliced.map((pt) => ({
      date: pt.date,
      portfolioPct: ((pt.portfolio_nav - basePortfolio) / basePortfolio) * 100,
      spyPct: ((pt.spy_norm - baseSpy) / baseSpy) * 100,
      portfolioNav: pt.portfolio_nav,
    }));
  }, [series, timeframe]);

  const activePoint =
    hoverIdx !== null && rebased[hoverIdx]
      ? rebased[hoverIdx]
      : rebased.length > 0
      ? rebased[rebased.length - 1]
      : null;

  const width = 880;
  const height = 260;
  const padX = 16;
  const padTop = 20;
  const padBottom = 26;

  const { portfolioPath, spyPath, zeroY, minPct, maxPct, coords } = useMemo(() => {
    if (rebased.length < 2) {
      return {
        portfolioPath: '',
        spyPath: '',
        zeroY: height / 2,
        minPct: -1,
        maxPct: 1,
        coords: [] as { x: number; py: number; sy: number }[],
      };
    }

    const allVals = rebased.flatMap((d) => [d.portfolioPct, d.spyPct, 0]);
    const rawMin = Math.min(...allVals);
    const rawMax = Math.max(...allVals);
    const pad = Math.max(0.5, (rawMax - rawMin) * 0.14);
    const minV = rawMin - pad;
    const maxV = rawMax + pad;
    const span = maxV - minV || 1;
    const plotW = width - padX * 2;
    const plotH = height - padTop - padBottom;

    const toY = (v: number) => padTop + (1 - (v - minV) / span) * plotH;
    const pts = rebased.map((d, idx) => ({
      x: padX + (idx / (rebased.length - 1)) * plotW,
      py: toY(d.portfolioPct),
      sy: toY(d.spyPct),
    }));

    const pPath = pts
      .map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.py.toFixed(1)}`)
      .join(' ');
    const sPath = pts
      .map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.sy.toFixed(1)}`)
      .join(' ');

    return {
      portfolioPath: pPath,
      spyPath: sPath,
      zeroY: toY(0),
      minPct: minV,
      maxPct: maxV,
      coords: pts,
    };
  }, [rebased]);

  const activeCoord =
    hoverIdx !== null && coords[hoverIdx]
      ? coords[hoverIdx]
      : coords.length > 0
      ? coords[coords.length - 1]
      : null;

  return (
    <section
      aria-label="Portfolio vs SPY Performance Chart"
      className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 sm:p-7"
    >
      {/* Header Row: Legend + Timeframe Pills */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 mb-6">
        <div className="flex flex-wrap items-center gap-5">
          <div className="flex items-center gap-2">
            <span className="w-3 h-0.5 rounded-full bg-[#22D3EE]" />
            <span className="text-xs font-medium text-slate-200">Portfolio</span>
            {activePoint && (
              <span
                className={`font-mono-tabular text-xs font-semibold ${
                  activePoint.portfolioPct >= 0 ? 'text-emerald-400' : 'text-rose-400'
                }`}
              >
                {formatSignedPct(activePoint.portfolioPct)}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            <span className="w-3 h-0.5 rounded-full bg-slate-500" />
            <span className="text-xs font-medium text-slate-400">SPY</span>
            {activePoint && (
              <span className="font-mono-tabular text-xs text-slate-400">
                {formatSignedPct(activePoint.spyPct)}
              </span>
            )}
          </div>

          {activePoint && (
            <span className="font-mono-tabular text-[11px] text-slate-500">
              {activePoint.date}
            </span>
          )}
        </div>

        {/* Timeframe Selector Pills */}
        <div className="inline-flex items-center gap-1 p-1 rounded-lg bg-[#0F1115] border border-white/[0.06] self-start sm:self-auto">
          {TIMEFRAMES.map((tf) => {
            const active = timeframe === tf;
            return (
              <button
                key={tf}
                type="button"
                onClick={() => {
                  setTimeframe(tf);
                  setHoverIdx(null);
                }}
                className={`px-2.5 py-1 rounded-md text-[11px] font-mono-tabular font-medium transition-colors cursor-pointer ${
                  active
                    ? 'bg-white/[0.08] text-[#22D3EE]'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {tf}
              </button>
            );
          })}
        </div>
      </div>

      {/* SVG Line Chart */}
      {rebased.length < 2 ? (
        <div className="h-56 flex items-center justify-center text-xs font-mono-tabular text-slate-500">
          Awaiting sufficient EOD history to plot Portfolio vs. SPY.
        </div>
      ) : (
        <div className="relative">
          <svg
            viewBox={`0 0 ${width} ${height}`}
            className="w-full h-60 sm:h-64 select-none"
            onMouseLeave={() => setHoverIdx(null)}
            onMouseMove={(e) => {
              const rect = e.currentTarget.getBoundingClientRect();
              const relX = ((e.clientX - rect.left) / rect.width) * width;
              const clamped = Math.max(padX, Math.min(width - padX, relX));
              const ratio = (clamped - padX) / (width - padX * 2);
              const idx = Math.round(ratio * (rebased.length - 1));
              setHoverIdx(Math.max(0, Math.min(rebased.length - 1, idx)));
            }}
          >
            {/* Subtle Zero Baseline */}
            <line
              x1={padX}
              y1={zeroY}
              x2={width - padX}
              y2={zeroY}
              stroke="rgba(255,255,255,0.08)"
              strokeDasharray="4 4"
              strokeWidth="1"
            />

            {/* Y-Axis Edge Labels */}
            <text
              x={padX}
              y={padTop - 6}
              fill="#64748B"
              fontSize="10"
              className="font-mono-tabular"
            >
              {formatSignedPct(maxPct)}
            </text>
            <text
              x={padX}
              y={height - 8}
              fill="#64748B"
              fontSize="10"
              className="font-mono-tabular"
            >
              {formatSignedPct(minPct)}
            </text>

            {/* SPY Benchmark Line (Muted Gray) */}
            <path
              d={spyPath}
              fill="none"
              stroke="#64748B"
              strokeWidth="1.75"
              strokeDasharray="5 4"
              strokeLinecap="round"
              strokeLinejoin="round"
            />

            {/* Portfolio Line (Bright Cyan #22D3EE) */}
            <path
              d={portfolioPath}
              fill="none"
              stroke="#22D3EE"
              strokeWidth="2.4"
              strokeLinecap="round"
              strokeLinejoin="round"
            />

            {/* Hover Crosshair & Active Dots */}
            {activeCoord && (
              <>
                {hoverIdx !== null && (
                  <line
                    x1={activeCoord.x}
                    y1={padTop}
                    x2={activeCoord.x}
                    y2={height - padBottom}
                    stroke="rgba(255,255,255,0.12)"
                    strokeWidth="1"
                  />
                )}
                <circle
                  cx={activeCoord.x}
                  cy={activeCoord.sy}
                  r="3.5"
                  fill="#64748B"
                  stroke="#0F1115"
                  strokeWidth="1.5"
                />
                <circle
                  cx={activeCoord.x}
                  cy={activeCoord.py}
                  r="4.5"
                  fill="#22D3EE"
                  stroke="#0F1115"
                  strokeWidth="2"
                />
              </>
            )}
          </svg>

          {/* X-Axis Start / End Date Labels */}
          <div className="mt-1 flex items-center justify-between text-[11px] font-mono-tabular text-slate-500 px-1">
            <span>{rebased[0]?.date}</span>
            <span>{rebased[rebased.length - 1]?.date}</span>
          </div>
        </div>
      )}
    </section>
  );
};
