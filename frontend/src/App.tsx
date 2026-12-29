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
  const [selectedSleeve, setSelectedSleeve] = useState<CalmSleeveId | null>('balanced');

  const [comparison, setComparison] = useState<CalmParliamentComparisonResponse | null>(null);
  const [summary, setSummary] = useState<CalmPortfolioSummaryResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [syncing, setSyncing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const hydrateOverview = useCallback(async (forceBust = false) => {
    if (forceBust) {
      setSyncing(true);
    } else {
      setLoading(true);
    }
    setError(null);
    try {
      const [compData, summaryData] = await Promise.all([
        sirixClient.getParliamentComparisonV2(forceBust),
        sirixClient.getPortfolioSummaryV2('balanced', forceBust),
      ]);
      setComparison(compData);
      setSummary(summaryData);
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
      void hydrateOverview(false);
    }
  }, [isAuthenticated, hydrateOverview]);

  const handleRefresh = useCallback(() => {
    if (syncing) return;
    sirixClient.clearLocalCache();
    void hydrateOverview(true);
  }, [syncing, hydrateOverview]);

  const heroMetrics = useMemo(() => {
    const lenses = comparison?.lenses ?? [];
    const totalEquityUsd =
      lenses.length > 0
        ? lenses.reduce((acc, item) => acc + item.total_equity_usd, 0)
        : summary?.total_equity_usd ?? 100000;
    const genesisCapitalUsd =
      lenses.length > 0
        ? lenses.reduce((acc, item) => acc + item.initial_equity_usd, 0)
        : summary?.initial_equity_usd ?? 100000;
    const cumulativeReturnPct =
      genesisCapitalUsd > 0
        ? Number((((totalEquityUsd - genesisCapitalUsd) / genesisCapitalUsd) * 100).toFixed(2))
        : 0;

    const navSeries = (comparison?.aligned_equity_series ?? []).map((p) => p.portfolio_nav);
    const maxDrawdownPct =
      navSeries.length >= 2
        ? computeSeriesMaxDrawdownPct(navSeries)
        : summary?.max_drawdown_pct ?? 0;

    const regimeState: MarketRegimeState =
      comparison?.regime_state ?? summary?.regime_state ?? 'BULL / NORMAL';

    return {
      totalEquityUsd,
      cumulativeReturnPct,
      maxDrawdownPct,
      regimeState,
    };
  }, [comparison, summary]);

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

  const environment = summary?.environment ?? 'PRODUCTION';
  const asOfUtc = comparison?.as_of_utc ?? summary?.as_of_utc ?? null;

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

        {activeTab !== 'overview' && (
          <section className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-10 text-center space-y-2">
            <h1 className="text-sm font-semibold text-slate-200 tracking-wide">
              {activeTab === 'positions'
                ? 'Positions'
                : activeTab === 'sleeves'
                ? 'Sleeves'
                : 'System & Health'}
            </h1>
            <p className="text-xs text-slate-500">
              Read-only view scheduled for the next implementation stage.
            </p>
          </section>
        )}
      </main>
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
