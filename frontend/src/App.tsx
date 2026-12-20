import React, { useState, useEffect, useCallback, useMemo } from 'react';
import {
  TrendingUp,
  BarChart3,
  Search,
  Settings,
  Sparkles,
  RefreshCw,
  Flag,
  AlertTriangle,
  X,
} from 'lucide-react';
import {
  AccountTier,
  BenchmarkKey,
  DeskResponse,
  EpochChangeEvent,
  PositionDeepDiveResponse,
  StyleLensId,
} from './types/sirix';
import { sirixClient } from './api/client';
import { PreferencesProvider, usePreferences } from './context/PreferencesContext';
import { AuthProvider, useAuth } from './context/AuthContext';
import { LoginScreen } from './components/auth/LoginScreen';
import { HomeDeskView } from './components/desk/HomeDeskView';
import { getAvailableBenchmarks } from './components/desk/deskUtils';
import { PositionInspector } from './components/inspector/PositionInspector';
import { StatsAuditView } from './components/stats/StatsAuditView';
import { UniverseSearchView } from './components/search/UniverseSearchView';
import { SettingsDrawer } from './components/preferences/SettingsDrawer';

type ActiveWorkspaceTab = 'home' | 'stats' | 'scan';

const ACTIVE_LENS_STORAGE_KEY = 'sirix_v2_active_lens';
const BENCHMARK_STORAGE_KEY = 'sirix_v2_benchmark_key';

function loadStoredLens(): StyleLensId {
  try {
    const val = localStorage.getItem(ACTIVE_LENS_STORAGE_KEY);
    if (val === 'sniper' || val === 'balanced' || val === 'trend_rider') return val;
  } catch {
    // Ignore storage read failure
  }
  return 'balanced';
}

function loadStoredBenchmark(): BenchmarkKey {
  try {
    const val = localStorage.getItem(BENCHMARK_STORAGE_KEY);
    if (val === 'iwm' || val === 'mdy' || val === 'spy') return val;
  } catch {
    // Ignore storage read failure
  }
  return 'iwm';
}

const SirixTerminalShell: React.FC = () => {
  const {
    isAuthenticated,
    authInitializing,
    accountTier,
    isSandbox,
    switchTier,
  } = useAuth();
  const { preferences, refreshPreferences } = usePreferences();

  const [activeTab, setActiveTab] = useState<ActiveWorkspaceTab>('home');
  const [activeLens, setActiveLens] = useState<StyleLensId>(loadStoredLens);
  const [benchmarkKey, setBenchmarkKey] = useState<BenchmarkKey>(loadStoredBenchmark);
  const [desk, setDesk] = useState<DeskResponse | null>(null);
  const [loadingDesk, setLoadingDesk] = useState<boolean>(true);
  const [apiError, setApiError] = useState<string | null>(null);
  const [forceSyncing, setForceSyncing] = useState<boolean>(false);
  const [epochToast, setEpochToast] = useState<EpochChangeEvent | null>(null);

  const [selectedTicker, setSelectedTicker] = useState<string | null>(null);
  const [deepDive, setDeepDive] = useState<PositionDeepDiveResponse | null>(null);
  const [loadingDeepDive, setLoadingDeepDive] = useState<boolean>(false);
  const [mobileInspectorOpen, setMobileInspectorOpen] = useState<boolean>(false);
  const [settingsOpen, setSettingsOpen] = useState<boolean>(false);

  const killSwitchActive =
    preferences.guardrails.kill_switch_active || Boolean(desk?.kill_switch_active);

  const availableBenchmarks = useMemo(
    () => (desk ? getAvailableBenchmarks(desk.equity_series) : (['iwm'] as BenchmarkKey[])),
    [desk]
  );

  // Hydrate unified Multi-Lens Desk payload in one atomic fetch (V2-07)
  const fetchDesk = useCallback(async (forceBust = false) => {
    setLoadingDesk(true);
    setApiError(null);
    try {
      const data = await sirixClient.getDesk(forceBust);
      setDesk(data);
    } catch (err) {
      const message =
        err instanceof Error
          ? err.message
          : `Failed to fetch live desk telemetry from ${sirixClient.getApiOriginDisplay()}.`;
      setApiError(message);
    } finally {
      setLoadingDesk(false);
    }
  }, []);

  // Ensure selectedTicker always belongs to activeLens holdings
  useEffect(() => {
    if (!desk) return;
    const holdings = desk.lenses[activeLens]?.holdings || [];
    if (holdings.length === 0) {
      setSelectedTicker(null);
      setDeepDive(null);
      return;
    }
    setSelectedTicker((prev) =>
      prev && holdings.some((h) => h.ticker === prev) ? prev : holdings[0].ticker
    );
  }, [desk, activeLens]);

  const handleSelectLens = useCallback((lens: StyleLensId) => {
    setActiveLens(lens);
    try {
      localStorage.setItem(ACTIVE_LENS_STORAGE_KEY, lens);
    } catch {
      // Ignore storage write failure
    }
  }, []);

  const handleSelectBenchmark = useCallback((bm: BenchmarkKey) => {
    setBenchmarkKey(bm);
    try {
      localStorage.setItem(BENCHMARK_STORAGE_KEY, bm);
    } catch {
      // Ignore storage write failure
    }
  }, []);

  const handleForceSync = useCallback(async () => {
    if (forceSyncing) return;
    setForceSyncing(true);
    try {
      sirixClient.clearLocalCache();
      await Promise.allSettled([refreshPreferences(), fetchDesk(true)]);
    } finally {
      setForceSyncing(false);
    }
  }, [forceSyncing, refreshPreferences, fetchDesk]);

  useEffect(() => {
    if (isAuthenticated) {
      void fetchDesk(false);
    }
  }, [isAuthenticated, accountTier, preferences.guardrails.kill_switch_active, fetchDesk]);

  // E.1 Layer 4: Epoch-Change Guard Subscriber
  useEffect(() => {
    const unsubscribe = sirixClient.subscribeEpochChange((event) => {
      setDesk(null);
      setDeepDive(null);
      setSelectedTicker(null);
      setEpochToast(event);
      void refreshPreferences().catch(() => undefined);
      void fetchDesk(true);
    });
    return unsubscribe;
  }, [refreshPreferences, fetchDesk]);

  // Re-check live state on visibilitychange (PWA wake)
  useEffect(() => {
    if (!isAuthenticated) return;
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        void fetchDesk(true);
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => document.removeEventListener('visibilitychange', handleVisibilityChange);
  }, [isAuthenticated, fetchDesk]);

  // Fetch Deep Dive when selectedTicker or activeLens changes
  useEffect(() => {
    if (!isAuthenticated || !selectedTicker) {
      setDeepDive(null);
      return;
    }
    const holdings = desk?.lenses[activeLens]?.holdings || [];
    if (desk && !holdings.some((h) => h.ticker === selectedTicker)) {
      return;
    }
    let active = true;
    setLoadingDeepDive(true);
    sirixClient
      .getPositionDeepDive(selectedTicker, activeLens)
      .then((res) => {
        if (active) setDeepDive(res);
      })
      .catch(() => {
        if (active) setDeepDive(null);
      })
      .finally(() => {
        if (active) setLoadingDeepDive(false);
      });
    return () => {
      active = false;
    };
  }, [isAuthenticated, selectedTicker, activeLens, accountTier, desk]);

  if (authInitializing) {
    return (
      <div className="min-h-screen sirix-canvas flex items-center justify-center">
        <div className="flex items-center gap-2.5 text-xs font-mono-tabular text-[var(--text-secondary)]">
          <RefreshCw className="w-4 h-4 text-[var(--accent-brand)] animate-spin" />
          <span>Syncing SIRIX session...</span>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <LoginScreen />;
  }

  const handleSelectHolding = (ticker: string) => {
    setSelectedTicker(ticker);
    setMobileInspectorOpen(true);
  };

  const handleJumpToConsensusLens = (lens: StyleLensId, ticker: string) => {
    handleSelectLens(lens);
    setSelectedTicker(ticker);
    setActiveTab('home');
  };

  const handleInspectFromSearch = (ticker: string, lens?: StyleLensId) => {
    if (lens) handleSelectLens(lens);
    setSelectedTicker(ticker);
    setActiveTab('home');
    setMobileInspectorOpen(true);
  };

  const navItems: { id: ActiveWorkspaceTab; label: string; icon: React.ReactNode }[] = [
    { id: 'home', label: 'Home', icon: <TrendingUp className="w-4 h-4" /> },
    { id: 'stats', label: 'Stats & Audit', icon: <BarChart3 className="w-4 h-4" /> },
    { id: 'scan', label: 'Scan', icon: <Search className="w-4 h-4" /> },
  ];

  const isStaging = desk?.environment === 'staging';

  return (
    <div className="min-h-screen sirix-canvas flex flex-col">
      {/* Top Global Header (V2-00 Section 3.1) */}
      <header className="sticky top-0 z-30 h-14 px-4 sm:px-6 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]/95 backdrop-blur-md flex items-center justify-between gap-3">
        {/* Start: Brand + EOD Date + Environment / Kill-Switch Badges */}
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            type="button"
            onClick={() => setActiveTab('home')}
            className="inline-flex items-center gap-1.5 font-mono-tabular font-extrabold tracking-wider text-sm sm:text-base text-[var(--accent-brand)] cursor-pointer shrink-0"
          >
            <Sparkles className="w-4 h-4" />
            <span dir="ltr">SIRIX</span>
          </button>

          {desk?.as_of_eod && (
            <span
              dir="ltr"
              className="px-2 py-0.5 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-xs font-mono-tabular text-[var(--text-secondary)] shrink-0"
            >
              EOD {desk.as_of_eod}
            </span>
          )}

          {isStaging && (
            <span
              dir="ltr"
              className="px-2 py-0.5 rounded-md bg-[var(--semantic-amber-subtle)] border border-[var(--semantic-amber)]/50 text-xs font-mono-tabular font-bold text-[var(--semantic-amber)] shrink-0"
            >
              STAGING
            </span>
          )}

          {isSandbox && (
            <span
              dir="ltr"
              className="px-2 py-0.5 rounded-md bg-[var(--semantic-amber-subtle)] text-xs font-mono-tabular font-bold text-[var(--semantic-amber)] shrink-0"
            >
              SANDBOX
            </span>
          )}

          {killSwitchActive && (
            <button
              type="button"
              onClick={() => setSettingsOpen(true)}
              className="px-2 py-0.5 rounded-md bg-[var(--semantic-crimson-subtle)] text-xs font-mono-tabular font-bold text-[var(--semantic-crimson)] cursor-pointer shrink-0"
            >
              HALTED
            </button>
          )}
        </div>

        {/* Center: Desktop 3-Tab Navigation */}
        <nav
          aria-label="Primary Navigation"
          className="hidden lg:flex items-center gap-1 rounded-xl bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-1"
        >
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setActiveTab(item.id)}
              className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold inline-flex items-center gap-1.5 transition-colors cursor-pointer ${
                activeTab === item.id
                  ? 'bg-[var(--accent-brand)] text-slate-950'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
        </nav>

        {/* End: Sandbox Tier Switcher (sandbox only) + Force Sync + Settings ⚙️ */}
        <div className="flex items-center gap-2 shrink-0">
          {isSandbox && (
            <div
              dir="ltr"
              className="hidden sm:inline-flex items-center rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5"
            >
              {(['FREE', 'PRO', 'EXPERT'] as AccountTier[]).map((tier) => (
                <button
                  key={tier}
                  type="button"
                  onClick={() => switchTier(tier)}
                  className={`px-2 py-1 rounded-md text-xs font-mono-tabular font-semibold cursor-pointer ${
                    accountTier === tier
                      ? 'bg-[var(--accent-brand)] text-slate-950'
                      : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {tier}
                </button>
              ))}
            </div>
          )}

          <button
            type="button"
            onClick={handleForceSync}
            disabled={forceSyncing}
            title="Force Sync (Clear local cache & fetch fresh live state)"
            className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--accent-brand)] text-xs font-medium inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-60"
          >
            <RefreshCw
              className={`w-3.5 h-3.5 text-[var(--accent-brand)] ${
                forceSyncing ? 'animate-spin' : ''
              }`}
            />
            <span className="hidden sm:inline">Sync</span>
          </button>

          <button
            type="button"
            onClick={() => setSettingsOpen(true)}
            aria-label="Open Settings"
            className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--accent-brand)] text-xs font-medium inline-flex items-center gap-1.5 cursor-pointer"
          >
            <Settings className="w-3.5 h-3.5 text-[var(--accent-brand)]" />
            <span className="hidden sm:inline">Settings</span>
          </button>
        </div>
      </header>

      {/* Fail-Loud API Error Banner */}
      {apiError && (
        <div
          role="alert"
          className="mx-4 sm:mx-6 mt-3 rounded-xl border border-[var(--semantic-crimson)] bg-[var(--semantic-crimson-subtle)] px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs"
        >
          <div className="flex items-start gap-2.5 text-[var(--semantic-crimson)] min-w-0">
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
            <div className="space-y-0.5 min-w-0">
              <div className="font-semibold">
                Live SIRIX Backend Telemetry Sync Failed ({sirixClient.getApiOriginDisplay()})
              </div>
              <div className="text-[var(--text-primary)] break-words">{apiError}</div>
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleForceSync}
              disabled={forceSyncing}
              className="px-3 py-1.5 rounded-lg bg-[var(--semantic-crimson)] text-white font-semibold cursor-pointer disabled:opacity-60"
            >
              Retry Live Sync
            </button>
            <button
              type="button"
              onClick={() => setApiError(null)}
              aria-label="Dismiss API error banner"
              className="p-1 rounded-md text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* New Epoch Toast Banner */}
      {epochToast && (
        <div
          role="status"
          aria-live="polite"
          className="mx-4 sm:mx-6 mt-3 rounded-xl border border-[var(--accent-brand)] bg-[var(--accent-brand-subtle)] px-4 py-2.5 flex items-center justify-between gap-3 text-xs"
        >
          <div className="flex items-center gap-2.5 text-[var(--text-primary)]">
            <Flag className="w-4 h-4 text-[var(--accent-brand)] shrink-0" />
            <span>
              <strong className="text-[var(--accent-brand)]">New Epoch Activated:</strong> Epoch #
              {epochToast.newEpochId} · {epochToast.newEpochAlias}
            </span>
          </div>
          <button
            type="button"
            onClick={() => setEpochToast(null)}
            aria-label="Dismiss epoch notification"
            className="p-1 rounded-md text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Main Workspace */}
      <main className="flex-1 p-4 sm:p-6 pb-20 lg:pb-8 max-w-7xl w-full mx-auto">
        {activeTab === 'home' && (
          <HomeDeskView
            desk={desk}
            loading={loadingDesk}
            activeLens={activeLens}
            benchmarkKey={benchmarkKey}
            selectedTicker={selectedTicker}
            deepDive={deepDive}
            loadingDeepDive={loadingDeepDive}
            onSelectLens={handleSelectLens}
            onSelectBenchmark={handleSelectBenchmark}
            onSelectTicker={handleSelectHolding}
            onJumpToConsensusLens={handleJumpToConsensusLens}
            onClearTicker={() => setSelectedTicker(null)}
          />
        )}

        {activeTab === 'stats' && <StatsAuditView desk={desk} loadingDesk={loadingDesk} />}

        {activeTab === 'scan' && (
          <UniverseSearchView
            activeLens={activeLens}
            desk={desk}
            onInspectHeldTicker={handleInspectFromSearch}
          />
        )}
      </main>

      {/* Mobile Slide-Up Bottom Sheet Inspector (< 1024px) */}
      {mobileInspectorOpen && selectedTicker && (
        <div
          className="fixed inset-0 z-40 lg:hidden bg-black/65 backdrop-blur-xs flex flex-col justify-end"
          onClick={() => setMobileInspectorOpen(false)}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="max-h-[86vh] overflow-y-auto rounded-t-2xl sirix-canvas p-2.5"
          >
            <div className="w-10 h-1 rounded-full bg-[var(--border-strong)] mx-auto my-2" />
            <PositionInspector
              deepDive={deepDive}
              desk={desk}
              loading={loadingDeepDive}
              onJumpToConsensusLens={handleJumpToConsensusLens}
              onClose={() => setMobileInspectorOpen(false)}
            />
          </div>
        </div>
      )}

      {/* Mobile Persistent 3-Tab Bottom Navigation Bar (< 1024px) */}
      <nav
        aria-label="Mobile Bottom Navigation"
        className="fixed bottom-0 left-0 right-0 z-30 h-16 border-t border-[var(--border-subtle)] bg-[var(--bg-surface)]/95 backdrop-blur-md grid grid-cols-3 lg:hidden"
      >
        {navItems.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setActiveTab(item.id)}
            className={`flex flex-col items-center justify-center gap-1 text-xs font-semibold cursor-pointer ${
              activeTab === item.id
                ? 'text-[var(--accent-brand)]'
                : 'text-[var(--text-secondary)]'
            }`}
          >
            {item.icon}
            <span>{item.label}</span>
          </button>
        ))}
      </nav>

      {/* Header Settings Drawer / Modal (V2-06 — includes discreet Kill-Switch) */}
      <SettingsDrawer
        open={settingsOpen}
        benchmarkKey={benchmarkKey}
        availableBenchmarks={availableBenchmarks}
        forceSyncing={forceSyncing}
        onSelectBenchmark={handleSelectBenchmark}
        onForceSync={handleForceSync}
        onClose={() => setSettingsOpen(false)}
      />
    </div>
  );
};

export function App() {
  return (
    <PreferencesProvider>
      <AuthProvider>
        <SirixTerminalShell />
      </AuthProvider>
    </PreferencesProvider>
  );
}

export default App;
