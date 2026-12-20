import {
  BenchmarkKey,
  ChartTimeframeId,
  DeskEquityPoint,
  StyleLensId,
} from '../../types/sirix';

export const LENS_ORDER: StyleLensId[] = ['sniper', 'balanced', 'trend_rider'];

export const LENS_META: Record<
  StyleLensId,
  { name: string; colorVar: string; subtleBgVar: string }
> = {
  sniper: {
    name: 'Sniper',
    colorVar: 'var(--semantic-cyan)',
    subtleBgVar: 'var(--accent-brand-subtle)',
  },
  balanced: {
    name: 'Balanced',
    colorVar: 'var(--semantic-emerald)',
    subtleBgVar: 'var(--semantic-emerald-subtle)',
  },
  trend_rider: {
    name: 'Trend Rider',
    colorVar: 'var(--semantic-violet)',
    subtleBgVar: 'var(--semantic-violet-subtle)',
  },
};

export interface TimeframeDef {
  id: ChartTimeframeId;
  label: string;
  calendarDays: number | null;
  minBarsRequired: number;
}

export const TIMEFRAMES: TimeframeDef[] = [
  { id: '1D', label: '1D', calendarDays: 1, minBarsRequired: 2 },
  { id: '1W', label: '1W', calendarDays: 7, minBarsRequired: 2 },
  { id: '1M', label: '1M', calendarDays: 30, minBarsRequired: 5 },
  { id: '3M', label: '3M', calendarDays: 90, minBarsRequired: 20 },
  { id: '6M', label: '6M', calendarDays: 182, minBarsRequired: 60 },
  { id: 'YTD', label: 'YTD', calendarDays: null, minBarsRequired: 2 },
  { id: '1Y', label: '1Y', calendarDays: 365, minBarsRequired: 120 },
  { id: '5Y', label: '5Y', calendarDays: 1825, minBarsRequired: 400 },
  { id: 'ALL', label: 'ALL', calendarDays: 99999, minBarsRequired: 2 },
];

export interface RebasedEquityPoint {
  date: string;
  sniper: number;
  balanced: number;
  trend_rider: number;
  iwm: number;
  mdy: number | null;
  spy: number | null;
}

export function fmtPct(val: number | null | undefined, showPlus = true): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  const sign = val > 0 && showPlus ? '+' : '';
  return `${sign}${val.toFixed(2)}%`;
}

export function fmtPct1(val: number | null | undefined, showPlus = true): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  const sign = val > 0 && showPlus ? '+' : '';
  return `${sign}${val.toFixed(1)}%`;
}

export function isTimeframeAvailable(
  series: DeskEquityPoint[],
  tf: TimeframeDef
): boolean {
  if (series.length < 2) return tf.id === 'ALL';
  if (tf.id === 'ALL' || tf.id === '1D' || tf.id === '1W' || tf.id === 'YTD') {
    return series.length >= 2;
  }
  return series.length >= tf.minBarsRequired;
}

export function getAvailableBenchmarks(series: DeskEquityPoint[]): BenchmarkKey[] {
  const keys: BenchmarkKey[] = ['iwm'];
  if (series.some((pt) => pt.benchmark_mdy_norm !== null && pt.benchmark_mdy_norm !== undefined)) {
    keys.push('mdy');
  }
  if (series.some((pt) => pt.benchmark_spy_norm !== null && pt.benchmark_spy_norm !== undefined)) {
    keys.push('spy');
  }
  return keys;
}

export function sliceEquitySeries(
  series: DeskEquityPoint[],
  tfId: ChartTimeframeId
): DeskEquityPoint[] {
  if (series.length <= 2) return series;
  if (tfId === '1D') {
    return series.slice(-2);
  }
  if (tfId === 'ALL') {
    return series;
  }
  const lastDateStr = series[series.length - 1].date;
  if (tfId === 'YTD') {
    const yearPrefix = `${lastDateStr.slice(0, 4)}-01-01`;
    const idx = series.findIndex((pt) => pt.date >= yearPrefix);
    if (idx <= 0) return series;
    return series.slice(Math.max(0, idx - 1));
  }
  const tf = TIMEFRAMES.find((t) => t.id === tfId);
  if (!tf || tf.calendarDays === null) return series;
  const lastTs = new Date(`${lastDateStr}T00:00:00Z`).getTime();
  const cutoffTs = lastTs - tf.calendarDays * 86400 * 1000;
  const sliced = series.filter(
    (pt) => new Date(`${pt.date}T00:00:00Z`).getTime() >= cutoffTs
  );
  return sliced.length >= 2 ? sliced : series.slice(-2);
}

/**
 * Strictly re-bases all lens curves and benchmark series to 0.00% at index 0
 * of the selected timeframe (V2-02 Section 4.2).
 */
export function computeRebasedSeries(
  series: DeskEquityPoint[],
  tfId: ChartTimeframeId
): RebasedEquityPoint[] {
  const sliced = sliceEquitySeries(series, tfId);
  if (sliced.length === 0) return [];
  const base = sliced[0];
  const baseSniper = base.sniper_nav > 0 ? base.sniper_nav : 100000;
  const baseBalanced = base.balanced_nav > 0 ? base.balanced_nav : 100000;
  const baseTrend = base.trend_rider_nav > 0 ? base.trend_rider_nav : 100000;
  const baseIwm = base.benchmark_iwm_norm > 0 ? base.benchmark_iwm_norm : 100;
  const baseMdy =
    base.benchmark_mdy_norm != null && base.benchmark_mdy_norm > 0
      ? base.benchmark_mdy_norm
      : null;
  const baseSpy =
    base.benchmark_spy_norm != null && base.benchmark_spy_norm > 0
      ? base.benchmark_spy_norm
      : null;

  return sliced.map((pt) => ({
    date: pt.date,
    sniper: Number((((pt.sniper_nav / baseSniper) - 1) * 100).toFixed(2)),
    balanced: Number((((pt.balanced_nav / baseBalanced) - 1) * 100).toFixed(2)),
    trend_rider: Number((((pt.trend_rider_nav / baseTrend) - 1) * 100).toFixed(2)),
    iwm: Number((((pt.benchmark_iwm_norm / baseIwm) - 1) * 100).toFixed(2)),
    mdy:
      baseMdy != null && pt.benchmark_mdy_norm != null
        ? Number((((pt.benchmark_mdy_norm / baseMdy) - 1) * 100).toFixed(2))
        : null,
    spy:
      baseSpy != null && pt.benchmark_spy_norm != null
        ? Number((((pt.benchmark_spy_norm / baseSpy) - 1) * 100).toFixed(2))
        : null,
  }));
}
