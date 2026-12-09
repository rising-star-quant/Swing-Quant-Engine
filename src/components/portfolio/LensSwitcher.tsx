import React from 'react';
import { LensStatus, StyleLensId } from '../../types/sirix';

interface LensSwitcherProps {
  activeLens: StyleLensId;
  availableStatuses?: Record<StyleLensId, LensStatus>;
  onSelectLens: (lens: StyleLensId) => void;
}

interface LensOption {
  id: StyleLensId;
  label: string;
  subtitle: string;
}

const LENS_OPTIONS: LensOption[] = [
  { id: 'sniper', label: 'Sniper', subtitle: '10d • 1.5x' },
  { id: 'balanced', label: 'Balanced', subtitle: '14d • 2.0x' },
  { id: 'trend_rider', label: 'Trend Rider', subtitle: '60d • ∞ TP' },
];

/**
 * F04 Section 3.1: Lens Switcher Segmented Control (Zone 1 Top Bar)
 * Full-width 3-segment read-only selector directly below the SIRIX header strip.
 */
export const LensSwitcher: React.FC<LensSwitcherProps> = ({
  activeLens,
  availableStatuses,
  onSelectLens,
}) => {
  return (
    <div
      role="tablist"
      aria-label="Style Parliament Strategy Lens"
      dir="ltr"
      className="w-full h-[38px] p-[3px] rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] grid grid-cols-3 gap-1"
    >
      {LENS_OPTIONS.map((option) => {
        const isActive = activeLens === option.id;
        const isAwaiting = availableStatuses?.[option.id] === 'AWAITING_NEXT_EOD';

        return (
          <button
            key={option.id}
            type="button"
            role="tab"
            aria-selected={isActive}
            title={
              isAwaiting
                ? `${option.label} (${option.subtitle}) — AWAITING_NEXT_EOD`
                : `${option.label} (${option.subtitle})`
            }
            onClick={() => onSelectLens(option.id)}
            className={`relative h-full rounded-[9px] px-2 flex items-center justify-center gap-1.5 text-xs transition-all cursor-pointer select-none ${
              isActive
                ? 'bg-[var(--accent-brand)] text-slate-950 font-semibold shadow-xs'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-surface-hover)] font-medium'
            }`}
          >
            <span className="truncate leading-none">{option.label}</span>
            <span
              className={`hidden sm:inline-block font-mono-tabular text-[10px] leading-none px-1.5 py-0.5 rounded ${
                isActive
                  ? 'bg-slate-950/15 text-slate-950'
                  : 'bg-[var(--bg-canvas)] text-[var(--text-muted)]'
              }`}
            >
              {option.subtitle}
            </span>
            {isAwaiting && (
              <span
                aria-label="Awaiting Next EOD"
                className="w-1.5 h-1.5 rounded-full shrink-0"
                style={{
                  backgroundColor: isActive ? '#0F172A' : 'var(--semantic-amber)',
                }}
              />
            )}
          </button>
        );
      })}
    </div>
  );
};
