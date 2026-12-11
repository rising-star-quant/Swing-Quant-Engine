import React from 'react';
import { ShieldCheck, SlidersHorizontal } from 'lucide-react';
import { LensPolicyBadgeDTO, StyleLensId } from '../../types/sirix';
import { ALL_DEFAULT_LENSES } from '../../api/client';

interface LensSwitcherProps {
  activeLens: StyleLensId;
  availableLenses?: LensPolicyBadgeDTO[];
  onSelectLens: (lens: StyleLensId) => void;
  disabled?: boolean;
}

const LENS_SHORT_NAMES: Record<StyleLensId, string> = {
  sniper: 'Sniper',
  balanced: 'Balanced',
  trend_rider: 'Trend Rider',
};

export const LensSwitcher: React.FC<LensSwitcherProps> = ({
  activeLens,
  availableLenses,
  onSelectLens,
  disabled = false,
}) => {
  const lenses =
    availableLenses && availableLenses.length > 0 ? availableLenses : ALL_DEFAULT_LENSES;
  const activePolicy = lenses.find((l) => l.lens_id === activeLens) || lenses[1] || lenses[0];

  return (
    <section
      aria-label="Style Parliament Lens Switcher"
      className="space-y-2"
    >
      {/* Full-width 3-segment pill container (F04 Section 3.1) */}
      <div
        role="tablist"
        aria-label="Strategy Lenses"
        dir="ltr"
        className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-[3px] grid grid-cols-3 gap-1 min-h-[42px]"
      >
        {lenses.map((lens) => {
          const isActive = lens.lens_id === activeLens;
          return (
            <button
              key={lens.lens_id}
              type="button"
              role="tab"
              aria-selected={isActive}
              disabled={disabled}
              onClick={() => onSelectLens(lens.lens_id)}
              className={`rounded-lg px-2 py-1.5 flex flex-col items-center justify-center transition-all cursor-pointer disabled:opacity-60 ${
                isActive
                  ? 'bg-[var(--accent-brand)] text-slate-950 shadow-sm'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-surface-hover)]'
              }`}
            >
              <span className="text-xs font-bold leading-tight tracking-tight truncate max-w-full">
                {LENS_SHORT_NAMES[lens.lens_id]}
              </span>
              <span
                className={`text-[10px] font-mono-tabular leading-tight mt-0.5 ${
                  isActive ? 'text-slate-900/85 font-semibold' : 'text-[var(--text-muted)]'
                }`}
              >
                {lens.compact_subtitle}
              </span>
            </button>
          );
        })}
      </div>

      {/* Live Engine Policy Readout Strip (Strictly Read-Only / Zero-Override) */}
      {activePolicy && (
        <div
          dir="ltr"
          className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 rounded-lg bg-[var(--bg-surface)]/70 border border-[var(--border-subtle)] text-[11px] font-mono-tabular text-[var(--text-secondary)]"
        >
          <div className="inline-flex items-center gap-1.5 min-w-0">
            <SlidersHorizontal className="w-3 h-3 text-[var(--accent-brand)] shrink-0" />
            <span className="font-semibold text-[var(--text-primary)]">
              {activePolicy.display_name}
            </span>
            <span className="text-[var(--text-muted)]">•</span>
            <span className="truncate">{activePolicy.entry_gate_label}</span>
          </div>
          <div className="inline-flex items-center gap-2 text-[10px] text-[var(--text-muted)] shrink-0">
            <span>
              SL {activePolicy.stop_atr_mult}x / Chandelier {activePolicy.chandelier_atr_mult}x
            </span>
            <span>•</span>
            <span>Max {activePolicy.max_positions_cap} pos</span>
            <span
              title="Read-Only Lens Switching — Zero-Override Mandate Enforced"
              className="inline-flex items-center gap-0.5 text-[var(--semantic-emerald)]"
            >
              <ShieldCheck className="w-3 h-3" />
            </span>
          </div>
        </div>
      )}
    </section>
  );
};
