import React, { useEffect, useMemo, useState } from 'react';
import {
  Search,
  CheckCircle2,
  XCircle,
  ArrowUpRight,
  Filter,
  AlertTriangle,
} from 'lucide-react';
import {
  DeskResponse,
  LensSearchDecision,
  StyleLensId,
  TickerSearchResult,
} from '../../types/sirix';
import { sirixClient } from '../../api/client';
import { LENS_META, LENS_ORDER } from '../desk/deskUtils';

interface UniverseSearchViewProps {
  activeLens: StyleLensId;
  desk?: DeskResponse | null;
  onInspectHeldTicker: (ticker: string, lens?: StyleLensId) => void;
}

const FALLBACK_QUICK_TICKERS = ['CSCO', 'XERS', 'DUOL', 'CAVA', 'GKOS', 'NVAX'];

export const UniverseSearchView: React.FC<UniverseSearchViewProps> = ({
  activeLens,
  desk,
  onInspectHeldTicker,
}) => {
  const quickTickers = useMemo(() => {
    if (!desk) return FALLBACK_QUICK_TICKERS;
    const consensus: string[] = [];
    const others: string[] = [];
    const seen = new Set<string>();
    LENS_ORDER.forEach((lid) => {
      desk.lenses[lid].holdings.forEach((h) => {
        if (seen.has(h.ticker)) return;
        seen.add(h.ticker);
        if (h.consensus_lenses.length > 0) consensus.push(h.ticker);
        else others.push(h.ticker);
      });
    });
    const combined = [...consensus, ...others, ...FALLBACK_QUICK_TICKERS];
    return Array.from(new Set(combined)).slice(0, 7);
  }, [desk]);

  const [query, setQuery] = useState<string>(quickTickers[0] || 'CSCO');
  const [result, setResult] = useState<TickerSearchResult | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [searchError, setSearchError] = useState<string | null>(null);

  const runSearch = async (tickerToSearch: string) => {
    const cleaned = tickerToSearch.trim().toUpperCase();
    if (!cleaned) return;
    setLoading(true);
    setSearchError(null);
    try {
      const res = await sirixClient.searchUniverseTicker(cleaned, activeLens);
      setResult(res);
    } catch (err) {
      setResult(null);
      setSearchError(
        err instanceof Error
          ? err.message
          : `Ticker '${cleaned}' was not found in the RUT or MID screening universes.`
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void runSearch(query);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void runSearch(query);
  };

  const renderStatusPill = (status: LensSearchDecision['status']) => {
    switch (status) {
      case 'HELD':
        return (
          <span className="px-2 py-0.5 rounded-full text-xs font-bold bg-[var(--accent-brand-subtle)] text-[var(--accent-brand)]">
            HELD
          </span>
        );
      case 'PASS':
        return (
          <span className="px-2 py-0.5 rounded-full text-xs font-bold bg-[var(--semantic-emerald-subtle)] text-[var(--semantic-emerald)]">
            PASS ✓
          </span>
        );
      case 'QUEUE':
        return (
          <span className="px-2 py-0.5 rounded-full text-xs font-bold bg-[var(--semantic-amber-subtle)] text-[var(--semantic-amber)]">
            QUEUE
          </span>
        );
      default:
        return (
          <span className="px-2 py-0.5 rounded-full text-xs font-bold bg-[var(--semantic-crimson-subtle)] text-[var(--semantic-crimson)]">
            REJECT ✕
          </span>
        );
    }
  };

  return (
    <div className="max-w-4xl mx-auto space-y-5">
      {/* 1. Search Header & Input */}
      <section className="rounded-2xl border sirix-surface p-5 space-y-4">
        <div>
          <div className="flex items-center gap-2 text-xs text-[var(--accent-brand)] font-semibold uppercase tracking-wider mb-1">
            <Filter className="w-3.5 h-3.5" />
            <span>RUT • MID 3-Lens Screening Lookup</span>
          </div>
          <h1 className="text-lg sm:text-xl font-bold text-[var(--text-primary)]">
            3-Lens Screening Transparency
          </h1>
          <p className="text-xs sm:text-sm text-[var(--text-secondary)] mt-1">
            Inspect how any ticker fared across the shared 4-stage funnel and all three strategy
            lenses simultaneously.
          </p>
        </div>

        <form onSubmit={handleSubmit} className="flex flex-col sm:flex-row gap-2.5">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-[var(--text-muted)] absolute left-3.5 top-3" />
            <input
              type="text"
              dir="ltr"
              value={query}
              onChange={(e) => setQuery(e.target.value.toUpperCase())}
              placeholder="Enter ticker (e.g., CSCO, XERS, DUOL)..."
              className="w-full pl-10 pr-4 py-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-sm font-mono-tabular text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-brand)]"
            />
          </div>
          <button
            type="submit"
            disabled={loading}
            className="px-5 py-2.5 rounded-xl bg-[var(--accent-brand)] text-slate-950 font-semibold text-sm hover:opacity-95 transition-opacity cursor-pointer disabled:opacity-60"
          >
            Scan
          </button>
        </form>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-[var(--text-muted)]">Quick pick:</span>
          {quickTickers.map((tk) => (
            <button
              key={tk}
              type="button"
              onClick={() => {
                setQuery(tk);
                void runSearch(tk);
              }}
              dir="ltr"
              className={`px-2.5 py-1 rounded-lg border font-mono-tabular cursor-pointer transition-colors ${
                query === tk
                  ? 'border-[var(--accent-brand)] bg-[var(--accent-brand-subtle)] text-[var(--text-primary)] font-bold'
                  : 'border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              {tk}
            </button>
          ))}
        </div>
      </section>

      {/* 2. Error / Outside-Universe Card */}
      {searchError && !loading && (
        <section className="rounded-2xl border border-[var(--semantic-amber)]/50 bg-[var(--bg-surface)] p-5 space-y-2">
          <div className="flex items-center gap-2 text-sm font-bold text-[var(--semantic-amber)]">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>Ticker Outside Active Scan Universe</span>
          </div>
          <p className="text-xs text-[var(--text-secondary)]">{searchError}</p>
        </section>
      )}

      {/* 3. Result Card + Simultaneous 3-Lens Decision Matrix (V2-05) */}
      {loading ? (
        <div className="h-64 rounded-2xl border sirix-surface animate-pulse" />
      ) : (
        result && (
          <section className="rounded-2xl border sirix-surface p-5 space-y-5">
            {/* Ticker Header */}
            <div className="flex flex-wrap items-start justify-between gap-3 pb-3 border-b border-[var(--border-subtle)]">
              <div>
                <div className="flex items-center gap-2">
                  <span dir="ltr" className="text-xl font-bold font-mono-tabular">
                    {result.query_ticker}
                  </span>
                  <span
                    dir="ltr"
                    className="text-xs font-mono-tabular px-2 py-0.5 rounded border border-[var(--border-subtle)] text-[var(--text-muted)]"
                  >
                    {result.universe}
                  </span>
                </div>
                <div className="text-xs text-[var(--text-secondary)] mt-0.5">
                  {result.company_name} · EOD {result.as_of_date}
                </div>
              </div>

              {result.conviction_score !== null && (
                <div dir="ltr" className="text-xs font-mono-tabular text-[var(--text-secondary)]">
                  Conviction <strong className="text-[var(--text-primary)]">{result.conviction_score.toFixed(1)}</strong>
                </div>
              )}
            </div>

            {/* Headline & Explanation */}
            <div className="space-y-1">
              <div className="text-sm font-semibold text-[var(--text-primary)]">
                {result.headline_verdict}
              </div>
              <p className="text-xs text-[var(--text-secondary)] leading-relaxed">
                {result.plain_English_explanation}
              </p>
            </div>

            {/* Simultaneous 3-Lens Decision Matrix */}
            {result.lens_decisions && (
              <div className="space-y-2">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                  3-Lens Decision Matrix
                </h2>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                  {LENS_ORDER.map((lid) => {
                    const meta = LENS_META[lid];
                    const dec = result.lens_decisions?.[lid];
                    if (!dec) return null;
                    return (
                      <div
                        key={lid}
                        className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3.5 flex flex-col justify-between gap-2.5"
                      >
                        <div className="space-y-2">
                          <div className="flex items-center justify-between gap-2">
                            <span className="inline-flex items-center gap-1.5 text-sm font-bold text-[var(--text-primary)]">
                              <span
                                className="w-2.5 h-2.5 rounded-full"
                                style={{ backgroundColor: meta.colorVar }}
                              />
                              {meta.name}
                            </span>
                            {renderStatusPill(dec.status)}
                          </div>
                          <p className="text-xs text-[var(--text-secondary)] leading-relaxed">
                            {dec.reason}
                          </p>
                        </div>

                        {dec.status === 'HELD' && (
                          <button
                            type="button"
                            onClick={() => onInspectHeldTicker(result.query_ticker, lid)}
                            className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--accent-brand)] hover:underline cursor-pointer"
                          >
                            <span>View in Home</span>
                            <ArrowUpRight className="w-3.5 h-3.5" />
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Gate Checks Breakdown */}
            {result.gate_checks.length > 0 && (
              <div className="space-y-2 pt-1">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                  4-Stage Screening Funnel
                </h2>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
                  {result.gate_checks.map((gc, idx) => (
                    <div
                      key={idx}
                      className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 flex items-start gap-2.5"
                    >
                      {gc.passed ? (
                        <CheckCircle2 className="w-4 h-4 text-[var(--semantic-emerald)] shrink-0 mt-0.5" />
                      ) : (
                        <XCircle className="w-4 h-4 text-[var(--semantic-crimson)] shrink-0 mt-0.5" />
                      )}
                      <div className="min-w-0 space-y-0.5">
                        <div className="font-semibold text-[var(--text-primary)]">{gc.stage}</div>
                        <div className="text-[var(--text-secondary)]">
                          {gc.metric_value} ·{' '}
                          <span className="text-[var(--text-muted)]">{gc.threshold_required}</span>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </section>
        )
      )}
    </div>
  );
};
