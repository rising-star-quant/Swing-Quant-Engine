import React, { useMemo, useState } from 'react';
import { Sparkles } from 'lucide-react';
import {
  BenchmarkKey,
  ChartTimeframeId,
  DeskResponse,
  PositionDeepDiveResponse,
  StyleLensId,
} from '../../types/sirix';
import { PositionInspector } from '../inspector/PositionInspector';
import {
  computeRebasedSeries,
  getAvailableBenchmarks,
  LENS_ORDER,
} from './deskUtils';
import { LensSelectorStrip } from './LensSelectorStrip';
import { TodayOrdersZone } from './TodayOrdersZone';
import { MultiLensChart } from './MultiLensChart';
import { LensPortfolioList } from './LensPortfolioList';
import { RocketLensPanel } from './RocketLensPanel';
import { RebalanceCalculator } from './RebalanceCalculator';

interface HomeDeskViewProps {
  desk: DeskResponse | null;
  loading: boolean;
  activeLens: StyleLensId;
  benchmarkKey: BenchmarkKey;
  selectedTicker: string | null;
  deepDive: PositionDeepDiveResponse | null;
  loadingDeepDive: boolean;
  onSelectLens: (lens: StyleLensId) => void;
  onSelectBenchmark: (bm: BenchmarkKey) => void;
  onSelectTicker: (ticker: string) => void;
  onJumpToConsensusLens: (lens: StyleLensId, ticker: string) => void;
  onClearTicker: () => void;
}

export const HomeDeskView: React.FC<HomeDeskViewProps> = ({
  desk,
  loading,
  activeLens,
  benchmarkKey,
  selectedTicker,
  deepDive,
  loadingDeepDive,
  onSelectLens,
  onSelectBenchmark,
  onSelectTicker,
  onJumpToConsensusLens,
  onClearTicker,
}) => {
  const [timeframe, setTimeframe] = useState<ChartTimeframeId>('1Y');
  const [showBenchmark, setShowBenchmark] = useState<boolean>(true);
  const [visibleLenses, setVisibleLenses] = useState<Record<StyleLensId, boolean>>({
    sniper: true,
    balanced: true,
    trend_rider: true,
  });
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [rocketSelected, setRocketSelected] = useState<boolean>(false);

  const rebasedSeries = useMemo(
    () => (desk ? computeRebasedSeries(desk.equity_series, timeframe) : []),
    [desk, timeframe]
  );

  const activePoint = useMemo(() => {
    if (rebasedSeries.length === 0) return null;
    if (hoverIndex !== null && hoverIndex >= 0 && hoverIndex < rebasedSeries.length) {
      return rebasedSeries[hoverIndex];
    }
    return rebasedSeries[rebasedSeries.length - 1];
  }, [rebasedSeries, hoverIndex]);

  const handleSelectLens = (lid: StyleLensId) => {
    setRocketSelected(false);
    setVisibleLenses((prev) => ({ ...prev, [lid]: true }));
    onSelectLens(lid);
  };

  const handleSelectRocket = () => {
    if (!desk?.rocket) return;
    setRocketSelected(true);
  };

  const handleToggleLensVisibility = (lid: StyleLensId) => {
    setVisibleLenses((prev) => {
      const visibleCount = LENS_ORDER.filter((k) => prev[k]).length;
      if (prev[lid] && visibleCount <= 1) return prev;
      return { ...prev, [lid]: !prev[lid] };
    });
  };

  const handleCycleBenchmark = () => {
    if (!desk) return;
    const avail = getAvailableBenchmarks(desk.equity_series);
    if (avail.length <= 1) return;
    const idx = avail.indexOf(benchmarkKey);
    const next = avail[(idx + 1) % avail.length];
    onSelectBenchmark(next);
  };

  if (loading || !desk) {
    return (
      <div className="space-y-4 animate-pulse" aria-busy="true">
        <div className="grid grid-cols-3 gap-3">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-28 rounded-2xl border sirix-surface" />
          ))}
        </div>
        <div className="h-12 rounded-xl border sirix-surface" />
        <div className="h-72 rounded-2xl border sirix-surface" />
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
          <div className="lg:col-span-5 h-64 rounded-2xl border sirix-surface" />
          <div className="hidden lg:block lg:col-span-7 h-64 rounded-2xl border sirix-surface" />
        </div>
      </div>
    );
  }

  const activeLensSnapshot = desk.lenses[activeLens];
  const isRocketActive = Boolean(rocketSelected && desk.rocket);

  return (
    <div className="space-y-4">
      {/* 1. Lens Selector Strip (V2-02 + Rocket V3 15% Satellite Tab) */}
      <LensSelectorStrip
        lenses={desk.lenses}
        activeLens={activeLens}
        timeframe={timeframe}
        activePoint={activePoint}
        onSelectLens={handleSelectLens}
        rocket={desk.rocket ?? null}
        rocketActive={isRocketActive}
        onSelectRocket={handleSelectRocket}
      />

      {isRocketActive && desk.rocket ? (
        <RocketLensPanel rocket={desk.rocket} />
      ) : (
        <>
          {/* 2. Today's SELL / BUY Orders (Active Lens Only — auto-collapses on 0 Today, V2-01) */}
          <TodayOrdersZone
            lens={activeLensSnapshot}
            asOfEod={desk.as_of_eod}
            killSwitchActive={desk.kill_switch_active}
            onSelectTicker={onSelectTicker}
          />

          {/* 3. Hero Multi-Lens Interactive Line Chart (1D..ALL Re-based 0.0% + Dashed Benchmark, V2-02) */}
          <MultiLensChart
            rawSeries={desk.equity_series}
            rebasedSeries={rebasedSeries}
            activeLens={activeLens}
            visibleLenses={visibleLenses}
            timeframe={timeframe}
            showBenchmark={showBenchmark}
            benchmarkKey={benchmarkKey}
            hoverIndex={hoverIndex}
            onToggleLensVisibility={handleToggleLensVisibility}
            onSelectTimeframe={(tf) => {
              setTimeframe(tf);
              setHoverIndex(null);
            }}
            onToggleBenchmark={() => setShowBenchmark((prev) => !prev)}
            onCycleBenchmark={handleCycleBenchmark}
            onHoverIndexChange={setHoverIndex}
          />

          {/* 4. Selected Lens Portfolio Structure + Desktop Sticky Inspector (V2-03) */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
            <div className="lg:col-span-5">
              <LensPortfolioList
                lens={activeLensSnapshot}
                selectedTicker={selectedTicker}
                onSelectTicker={onSelectTicker}
              />
            </div>

            <div className="hidden lg:block lg:col-span-7 lg:sticky lg:top-20">
              {selectedTicker ? (
                <PositionInspector
                  deepDive={deepDive}
                  desk={desk}
                  loading={loadingDeepDive}
                  onJumpToConsensusLens={onJumpToConsensusLens}
                  onClose={onClearTicker}
                />
              ) : (
                <div className="rounded-2xl border sirix-surface p-8 text-center space-y-2 min-h-[300px] flex flex-col items-center justify-center">
                  <Sparkles className="w-7 h-7 text-[var(--accent-brand)] opacity-80" />
                  <p className="text-sm font-semibold text-[var(--text-primary)]">
                    Select an open position to inspect its Triple-Barrier levels
                  </p>
                </div>
              )}
            </div>
          </div>
        </>
      )}

      {/* 5. Dual-Mode Rebalance Calculator (Read-Only, F04.X) */}
      <RebalanceCalculator />
    </div>
  );
};
