import React, { useEffect, useState } from 'react';
import {
  X,
  RefreshCw,
  LogOut,
  AlertOctagon,
  Settings,
} from 'lucide-react';
import {
  BenchmarkKey,
  SupportedLanguage,
  SupportedTheme,
} from '../../types/sirix';
import { usePreferences } from '../../context/PreferencesContext';
import { useAuth } from '../../context/AuthContext';

interface SettingsDrawerProps {
  open: boolean;
  benchmarkKey: BenchmarkKey;
  availableBenchmarks: BenchmarkKey[];
  forceSyncing: boolean;
  onSelectBenchmark: (bm: BenchmarkKey) => void;
  onForceSync: () => void;
  onClose: () => void;
}

const THEMES: { id: SupportedTheme; label: string }[] = [
  { id: 'obsidian-dark', label: 'Obsidian Dark' },
  { id: 'sirius-ice-light', label: 'Sirius Light' },
  { id: 'midnight-sapphire', label: 'Sapphire' },
];

export const SettingsDrawer: React.FC<SettingsDrawerProps> = ({
  open,
  benchmarkKey,
  availableBenchmarks,
  forceSyncing,
  onSelectBenchmark,
  onForceSync,
  onClose,
}) => {
  const { preferences, language, theme, setLanguage, setTheme, updateGuardrails } = usePreferences();
  const { accountTier, logout } = useAuth();
  const [confirmingKillSwitch, setConfirmingKillSwitch] = useState(false);
  const [savingKillSwitch, setSavingKillSwitch] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const isExpert = accountTier === 'EXPERT';
  const killSwitchActive = preferences.guardrails.kill_switch_active;

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const handleToggleKillSwitch = async (activate: boolean) => {
    setSavingKillSwitch(true);
    setStatusMsg(null);
    try {
      await updateGuardrails({ kill_switch_active: activate });
      setConfirmingKillSwitch(false);
      setStatusMsg(
        activate
          ? 'Engine buys paused (Kill-Switch active).'
          : 'Engine resumed (ARMED_READY).'
      );
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : 'Failed to update Kill-Switch.');
    } finally {
      setSavingKillSwitch(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/65 backdrop-blur-xs flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="System Settings"
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-md rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-surface)] p-5 space-y-5 shadow-2xl max-h-[90vh] overflow-y-auto"
      >
        {/* Header */}
        <div className="flex items-center justify-between pb-3 border-b border-[var(--border-subtle)]">
          <div className="flex items-center gap-2 text-base font-bold text-[var(--text-primary)]">
            <Settings className="w-4 h-4 text-[var(--accent-brand)]" />
            <span>Settings</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Settings"
            className="p-1.5 rounded-lg border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="space-y-4 text-xs">
          {/* Theme Palette */}
          <div className="space-y-2">
            <div className="font-semibold text-sm text-[var(--text-primary)]">Theme Palette</div>
            <div className="grid grid-cols-3 gap-1.5">
              {THEMES.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => void setTheme(item.id)}
                  className={`px-2.5 py-2 rounded-xl border font-semibold cursor-pointer transition-colors ${
                    theme === item.id
                      ? 'bg-[var(--accent-brand)] text-slate-950 border-[var(--accent-brand)]'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>

          {/* Interface Language (English default, optional Hebrew) */}
          <div className="flex items-center justify-between gap-3">
            <div>
              <div className="font-semibold text-sm text-[var(--text-primary)]">Language</div>
              <div className="text-[var(--text-muted)]">English (LTR) default</div>
            </div>
            <div className="inline-flex rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5 gap-0.5">
              {(['en', 'he'] as SupportedLanguage[]).map((lang) => (
                <button
                  key={lang}
                  type="button"
                  onClick={() => void setLanguage(lang)}
                  className={`px-3 py-1.5 rounded-lg font-semibold cursor-pointer ${
                    language === lang
                      ? 'bg-[var(--accent-brand)] text-slate-950'
                      : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {lang === 'en' ? 'EN' : 'עברית'}
                </button>
              ))}
            </div>
          </div>

          {/* Default Benchmark Index */}
          <div className="flex items-center justify-between gap-3">
            <div>
              <div className="font-semibold text-sm text-[var(--text-primary)]">
                Benchmark Index
              </div>
              <div className="text-[var(--text-muted)]">Dashed reference curve on chart</div>
            </div>
            <div
              dir="ltr"
              className="inline-flex rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-0.5 gap-0.5"
            >
              {availableBenchmarks.map((bm) => (
                <button
                  key={bm}
                  type="button"
                  onClick={() => onSelectBenchmark(bm)}
                  className={`px-3 py-1.5 rounded-lg font-mono-tabular font-semibold cursor-pointer ${
                    benchmarkKey === bm
                      ? 'bg-[var(--accent-brand)] text-slate-950'
                      : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  {bm.toUpperCase()}
                </button>
              ))}
            </div>
          </div>

          {/* Session & Sync Actions */}
          <div className="pt-3 border-t border-[var(--border-subtle)] flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={onForceSync}
              disabled={forceSyncing}
              className="px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--accent-brand)] font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-60"
            >
              <RefreshCw className={`w-3.5 h-3.5 text-[var(--accent-brand)] ${forceSyncing ? 'animate-spin' : ''}`} />
              <span>Force Sync</span>
            </button>

            <button
              type="button"
              onClick={() => {
                onClose();
                logout();
              }}
              className="px-3 py-2 rounded-xl border border-[var(--border-subtle)] text-[var(--semantic-crimson)] hover:bg-[var(--semantic-crimson-subtle)] font-semibold inline-flex items-center gap-1.5 cursor-pointer"
            >
              <LogOut className="w-3.5 h-3.5" />
              <span>Sign Out</span>
            </button>
          </div>

          {/* Discreet / Tucked Advanced Controls: Engine Kill-Switch (V2-06 Section 3) */}
          <details className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3">
            <summary className="cursor-pointer font-semibold text-[var(--text-muted)] hover:text-[var(--text-secondary)] select-none">
              Advanced Controls (Engine Kill-Switch)
            </summary>
            <div className="mt-3 pt-3 border-t border-[var(--border-subtle)] space-y-3">
              <p className="text-[var(--text-secondary)] leading-relaxed">
                Activating the Kill-Switch pauses new buy allocations across all 3 lenses during the
                daily EOD engine run. Existing open positions continue to be managed by Chandelier
                Stop, Take-Profit, and Time Barrier exits.
              </p>

              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 font-mono-tabular font-semibold">
                  <AlertOctagon
                    className={`w-3.5 h-3.5 ${
                      killSwitchActive
                        ? 'text-[var(--semantic-crimson)]'
                        : 'text-[var(--semantic-emerald)]'
                    }`}
                  />
                  <span
                    className={
                      killSwitchActive
                        ? 'text-[var(--semantic-crimson)]'
                        : 'text-[var(--semantic-emerald)]'
                    }
                  >
                    {killSwitchActive ? 'HALTED_KILL_SWITCH' : 'ARMED_READY'}
                  </span>
                </span>
                {!isExpert && (
                  <span className="text-[var(--text-muted)]">EXPERT tier required</span>
                )}
              </div>

              {statusMsg && (
                <p className="text-xs text-[var(--accent-brand)] font-medium">{statusMsg}</p>
              )}

              {killSwitchActive ? (
                <button
                  type="button"
                  disabled={!isExpert || savingKillSwitch}
                  onClick={() => void handleToggleKillSwitch(false)}
                  className="px-3.5 py-2 rounded-xl bg-[var(--semantic-emerald)] text-slate-950 font-semibold cursor-pointer disabled:opacity-40"
                >
                  Resume Engine
                </button>
              ) : !confirmingKillSwitch ? (
                <button
                  type="button"
                  disabled={!isExpert || savingKillSwitch}
                  onClick={() => setConfirmingKillSwitch(true)}
                  className="px-3.5 py-2 rounded-xl border border-[var(--semantic-crimson)] bg-[var(--semantic-crimson-subtle)] text-[var(--semantic-crimson)] font-semibold cursor-pointer disabled:opacity-40"
                >
                  Pause Engine Buys
                </button>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={savingKillSwitch}
                    onClick={() => void handleToggleKillSwitch(true)}
                    className="px-3.5 py-2 rounded-xl bg-[var(--semantic-crimson)] text-white font-semibold cursor-pointer disabled:opacity-60"
                  >
                    Confirm Pause
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmingKillSwitch(false)}
                    className="px-3 py-2 rounded-xl border border-[var(--border-subtle)] text-[var(--text-secondary)] cursor-pointer"
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
          </details>
        </div>
      </div>
    </div>
  );
};
