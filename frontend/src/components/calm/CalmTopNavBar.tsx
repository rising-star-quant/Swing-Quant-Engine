import React from 'react';
import { RefreshCw } from 'lucide-react';
import { CalmTabId } from '../../types/sirix';

interface CalmTopNavBarProps {
  activeTab: CalmTabId;
  onSelectTab: (tab: CalmTabId) => void;
  environment: 'STAGING' | 'PRODUCTION';
  asOfUtc: string | null;
  syncing: boolean;
  onRefresh: () => void;
}

const NAV_TABS: { id: CalmTabId; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'positions', label: 'Positions' },
  { id: 'sleeves', label: 'Sleeves' },
  { id: 'system', label: 'System & Health' },
];

function formatUtcClock(iso: string | null): string {
  if (!iso) return '--:-- UTC';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return '21:45 UTC';
  const hh = String(parsed.getUTCHours()).padStart(2, '0');
  const mm = String(parsed.getUTCMinutes()).padStart(2, '0');
  return `${hh}:${mm} UTC`;
}

export const CalmTopNavBar: React.FC<CalmTopNavBarProps> = ({
  activeTab,
  onSelectTab,
  environment,
  asOfUtc,
  syncing,
  onRefresh,
}) => {
  const isStaging = environment === 'STAGING';

  return (
    <header className="sticky top-0 z-30 border-b border-white/[0.07] bg-[#0F1115]/95 backdrop-blur-md">
      <div className="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
        {/* Brand */}
        <button
          type="button"
          onClick={() => onSelectTab('overview')}
          className="flex items-center gap-2.5 text-left cursor-pointer shrink-0 group"
        >
          <span className="w-2 h-2 rounded-full bg-[#22D3EE] shadow-[0_0_10px_rgba(34,211,238,0.65)]" />
          <span className="font-mono-tabular text-sm font-semibold tracking-[0.22em] text-slate-100 group-hover:text-[#22D3EE] transition-colors">
            SIRIX
          </span>
        </button>

        {/* 4-Tab Navigation */}
        <nav
          aria-label="Primary navigation"
          className="flex items-center gap-1 overflow-x-auto no-scrollbar"
        >
          {NAV_TABS.map((tab) => {
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => onSelectTab(tab.id)}
                className={`px-3.5 py-2 rounded-lg text-xs sm:text-sm font-medium transition-colors whitespace-nowrap cursor-pointer ${
                  isActive
                    ? 'bg-white/[0.06] text-[#22D3EE] border border-[#22D3EE]/30'
                    : 'text-slate-400 hover:text-slate-200 hover:bg-white/[0.03] border border-transparent'
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </nav>

        {/* Utility Cluster: Environment Badge + Sync Indicator */}
        <div className="flex items-center gap-3 shrink-0">
          <span
            className={`px-2.5 py-1 rounded-md text-[11px] font-mono-tabular font-medium tracking-wider border ${
              isStaging
                ? 'bg-amber-500/10 text-amber-300/90 border-amber-400/25'
                : 'bg-white/[0.04] text-slate-300 border-white/[0.09]'
            }`}
          >
            {environment}
          </span>

          <div
            className="hidden sm:flex items-center gap-2 px-2.5 py-1 rounded-md bg-white/[0.03] border border-white/[0.06]"
            title={asOfUtc ?? 'Latest EOD sync timestamp'}
          >
            <span className="w-2 h-2 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.6)]" />
            <span className="font-mono-tabular text-[11px] text-slate-300">
              {formatUtcClock(asOfUtc)}
            </span>
          </div>

          <button
            type="button"
            onClick={onRefresh}
            disabled={syncing}
            aria-label="Refresh telemetry"
            className="p-2 rounded-lg border border-white/[0.07] text-slate-400 hover:text-slate-100 hover:border-white/[0.15] transition-colors cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncing ? 'animate-spin text-[#22D3EE]' : ''}`} />
          </button>
        </div>
      </div>
    </header>
  );
};
