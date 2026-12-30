import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import {
  CalmParliamentComparisonResponse,
  CalmPortfolioSummaryResponse,
  CalmSleeveId,
  CalmTabId,
  MarketRegimeState,
} from './types/sirix';
import { sirixClient } from './api/client';
import { AuthProvider, useAuth } from './context/AuthContext';
import { PreferencesProvider } from './context/PreferencesContext';
import { LoginScreen } from './components/auth/LoginScreen';
import { CalmTopNavBar } from './components/calm/CalmTopNavBar';
import { CalmHeroBanner } from './components/calm/CalmHeroBanner';
import { CalmSleeveCards } from './components/calm/CalmSleeveCards';
import { CalmComparisonChart } from './components/calm/CalmComparisonChart';
import { CalmSleeveDrawer } from './components/calm/CalmSleeveDrawer';
import { CalmPositionsTab } from './components/calm/CalmPositionsTab';
import { CalmSleevesTab } from './components/calm/CalmSleevesTab';
import { CalmSystemHealthTab } from './components/calm/CalmSystemHealthTab';

function computeSeriesMaxDrawdownPct(values: number[]): number {
  if (values.length < 2) return 0;
  let peak = values[0];
  let maxDd = 0;
  for (const val of values) {
    if (val > peak) peak = val;
    if (peak > 0) {
      const dd = ((val - peak) / peak) * 100;
      if (dd < maxDd) maxDd = dd;
    }
  }
  return Number(maxDd.toFixed(2));
}

const SirixCalmShell: React.FC = () => {
  const { isAuthenticated, authInitializing } = useAuth();

  const [activeTab, setActiveTab] = useState<CalmTabId>('overview');
  const [selectedSleeve, setSelectedSleeve] = useState<CalmSleeveId | null>(null);

  const [comparison, setComparison] = useState<CalmParliamentComparisonResponse | null>(null);
  const [summaries, setSummaries] = useState<
    Partial<Record<CalmSleeveId, CalmPortfolioSummaryResponse>>
  >({});
  const [loading, setLoading] = useState<boolean>(true);
  const [syncing, setSyncing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const hydrateAll = useCallback(async (forceBust = false) => {
    if (forceBust) {
      setSyncing(true);
    } else {
      setLoading(true);
    }
    setError(null);
    try {
      const [compData, balancedSum, trendSum, rocketSum] = await Promise.all([
        sirixClient.getParliamentComparisonV2(forceBust),
        sirixClient.getPortfolioSummaryV2('balanced', forceBust),
        sirixClient.getPortfolioSummaryV2('trend_rider', forceBust),
        sirixClient.getPortfolioSummaryV2('rocket', forceBust),
      ]);
      setComparison(compData);
      setSummaries({
        balanced: balancedSum,
        trend_rider: trendSum,
        rocket: rocketSum,
      });
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : 'Unable to load SIRIX telemetry from API.'
      );
    } finally {
      setLoading(false);
      setSyncing(false);
    }
  }, []);

  useEffect(() => {
    if (isAuthenticated) {
      void hydrateAll(false);
    }
  }, [isAuthenticated, hydrateAll]);

  const handleRefresh = useCallback(() => {
    if (syncing) return;
    sirixClient.clearLocalCache();
    void hydrateAll(true);
  }, [syncing, hydrateAll]);

  const primarySummary = summaries.balanced ?? null;

  const heroMetrics = useMemo(() => {
    const lenses = comparison?.lenses ?? [];
    const totalEquityUsd =
      lenses.length > 0
        ? lenses.reduce((acc, item) => acc + item.total_equity_usd, 0)
        : primarySummary?.total_equity_usd ?? 100000;
    const genesisCapitalUsd =
      lenses.length > 0
        ? lenses.reduce((acc, item) => acc + item.initial_equity_usd, 0)
        : primarySummary?.initial_equity_usd ?? 100000;
    const cumulativeReturnPct =
      genesisCapitalUsd > 0
        ? Number((((totalEquityUsd - genesisCapitalUsd) / genesisCapitalUsd) * 100).toFixed(2))
        : 0;

    const combinedNavSeries = (comparison?.aligned_equity_series ?? [])
      .map((p) => {
        const sleeveSum =
          (Number(p.balanced_nav) || 0) +
          (Number(p.trend_rider_nav) || 0) +
          (Number(p.rocket_nav) || 0);
        return sleeveSum > 0 ? sleeveSum : Number(p.portfolio_nav) || 0;
      })
      .filter((val) => val > 0);
    const portfolioCurve = [
      ...(genesisCapitalUsd > 0 ? [genesisCapitalUsd] : []),
      ...combinedNavSeries,
      ...(totalEquityUsd > 0 ? [totalEquityUsd] : []),
    ];
    const maxDrawdownPct =
      portfolioCurve.length >= 2
        ? computeSeriesMaxDrawdownPct(portfolioCurve)
        : Number(Math.min(0, cumulativeReturnPct).toFixed(2));

    const regimeState: MarketRegimeState =
      comparison?.regime_state ?? primarySummary?.regime_state ?? 'BULL / NORMAL';

    return {
      totalEquityUsd,
      cumulativeReturnPct,
      maxDrawdownPct,
      regimeState,
    };
  }, [comparison, primarySummary]);

  if (authInitializing) {
    return (
      <div className="min-h-screen bg-[#0F1115] text-slate-200 flex items-center justify-center">
        <div className="flex items-center gap-2.5 text-xs font-mono-tabular text-slate-400">
          <RefreshCw className="w-4 h-4 text-[#22D3EE] animate-spin" />
          <span>Syncing SIRIX session...</span>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <LoginScreen />;
  }

  const environment = primarySummary?.environment ?? 'PRODUCTION';
  const asOfUtc = comparison?.as_of_utc ?? primarySummary?.as_of_utc ?? null;
  const cashParkingMode = primarySummary?.cash_parking_mode ?? '50_SPY_50_SGOV';
  const selectedCard =
    selectedSleeve && comparison
      ? comparison.lenses.find((c) => c.lens_id === selectedSleeve) ?? null
      : null;
  const selectedSummary = selectedSleeve ? summaries[selectedSleeve] ?? null : null;

  return (
    <div className="min-h-screen bg-[#0F1115] text-slate-100 flex flex-col">
      <CalmTopNavBar
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        environment={environment}
        asOfUtc={asOfUtc}
        syncing={syncing}
        onRefresh={handleRefresh}
      />

      <main className="flex-1 max-w-6xl w-full mx-auto px-4 sm:px-6 py-8 space-y-6">
        {error && (
          <div className="rounded-xl border border-rose-400/25 bg-rose-500/10 px-4 py-3 text-xs font-mono-tabular text-rose-300">
            {error}
          </div>
        )}

        {activeTab === 'overview' && (
          <>
            {loading && !comparison ? (
              <div className="space-y-6 animate-pulse">
                <div className="h-32 rounded-2xl bg-[#14171F] border border-white/[0.06]" />
                <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
                  <div className="h-44 rounded-2xl bg-[#14171F] border border-white/[0.06]" />
                  <div className="h-44 rounded-2xl bg-[#14171F] border border-white/[0.06]" />
                  <div className="h-44 rounded-2xl bg-[#14171F] border border-white/[0.06]" />
                </div>
                <div className="h-72 rounded-2xl bg-[#14171F] border border-white/[0.06]" />
              </div>
            ) : (
              <>
                {/* Layer 1: Hero Banner (3-Second Glance) */}
                <CalmHeroBanner
                  totalEquityUsd={heroMetrics.totalEquityUsd}
                  cumulativeReturnPct={heroMetrics.cumulativeReturnPct}
                  regimeState={heroMetrics.regimeState}
                  maxDrawdownPct={heroMetrics.maxDrawdownPct}
                />

                {/* Layer 2: Sleeve Summary Cards (3-Column Grid) */}
                <CalmSleeveCards
                  lenses={comparison?.lenses ?? []}
                  selectedSleeve={selectedSleeve}
                  onSelectSleeve={setSelectedSleeve}
                />

                {/* Primary Comparison Chart: Portfolio (Cyan) vs SPY (Muted Gray) */}
                <CalmComparisonChart series={comparison?.aligned_equity_series ?? []} />
              </>
            )}
          </>
        )}

        {activeTab === 'positions' && (
          <CalmPositionsTab
            lenses={comparison?.lenses ?? []}
            summaries={summaries}
            regimeState={heroMetrics.regimeState}
            cashParkingMode={cashParkingMode}
          />
        )}

        {activeTab === 'sleeves' && (
          <CalmSleevesTab
            lenses={comparison?.lenses ?? []}
            regimeState={heroMetrics.regimeState}
            onInspectSleeve={setSelectedSleeve}
          />
        )}

        {activeTab === 'system' && (
          <CalmSystemHealthTab
            environment={environment}
            asOfUtc={asOfUtc}
            epochId={primarySummary?.epoch_id ?? String(comparison?.epoch_id ?? 1)}
            epochAlias={comparison?.epoch_alias ?? 'Genesis Epoch'}
            stateRevisionId={comparison?.state_revision_id ?? 'epoch_1_genesis'}
            cashParkingMode={cashParkingMode}
            isLegacyFallback={Boolean(comparison?.is_legacy_fallback)}
          />
        )}
      </main>

      {/* Layer 3: Slide-Over Detail Drawer (Progressive Disclosure) */}
      <CalmSleeveDrawer
        sleeveId={selectedSleeve}
        card={selectedCard}
        summary={selectedSummary}
        regimeState={heroMetrics.regimeState}
        cashParkingMode={cashParkingMode}
        onClose={() => setSelectedSleeve(null)}
      />
    </div>
  );
};

export const App: React.FC = () => {
  return (
    <PreferencesProvider>
      <AuthProvider>
        <SirixCalmShell />
      </AuthProvider>
    </PreferencesProvider>
  );
};

export default App;
