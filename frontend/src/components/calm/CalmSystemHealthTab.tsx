import React from 'react';
import { Clock, Lock, Server } from 'lucide-react';

interface CalmSystemHealthTabProps {
  environment: 'STAGING' | 'PRODUCTION';
  asOfUtc: string | null;
  epochId: string;
  epochAlias: string;
  stateRevisionId: string;
  cashParkingMode: string;
  isLegacyFallback: boolean;
}

export const CalmSystemHealthTab: React.FC<CalmSystemHealthTabProps> = ({
  environment,
  asOfUtc,
  epochId,
  epochAlias,
  stateRevisionId,
  cashParkingMode,
  isLegacyFallback,
}) => {
  const parkingLabel =
    cashParkingMode === '50_SPY_50_SGOV'
      ? '50% SPY / 50% SGOV'
      : cashParkingMode.replace(/_/g, ' ');

  return (
    <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
      {/* GitHub Actions Cron & Sync Status */}
      <section className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 space-y-4">
        <div className="flex items-center gap-2.5 text-slate-200">
          <Clock className="w-4 h-4 text-[#22D3EE]" />
          <h2 className="text-sm font-semibold">GitHub Actions EOD Sync</h2>
        </div>

        <dl className="space-y-3 text-xs">
          <div className="flex items-center justify-between">
            <dt className="text-slate-500">Scheduled Window</dt>
            <dd className="font-mono-tabular text-emerald-400">21:45 UTC (Mon–Fri)</dd>
          </div>
          <div className="flex items-center justify-between">
            <dt className="text-slate-500">Latest Settlement</dt>
            <dd className="font-mono-tabular text-slate-200">{asOfUtc ?? 'Pending EOD'}</dd>
          </div>
          <div className="flex items-center justify-between">
            <dt className="text-slate-500">Environment</dt>
            <dd className="font-mono-tabular text-slate-200">{environment}</dd>
          </div>
        </dl>
      </section>

      {/* Zero-Override Read-Only Lock Verification */}
      <section className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 space-y-4">
        <div className="flex items-center gap-2.5 text-slate-200">
          <Lock className="w-4 h-4 text-emerald-400" />
          <h2 className="text-sm font-semibold">Zero-Override Lock</h2>
        </div>

        <p className="text-xs text-slate-400 leading-relaxed">
          SIRIX telemetry operates under a strict read-only mandate. Manual order routing,
          stop-loss overrides, and live strategy mutations are permanently disabled in this client.
        </p>

        <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-emerald-500/10 border border-emerald-400/25 text-[11px] font-mono-tabular text-emerald-400">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
          READ-ONLY VERIFIED
        </div>
      </section>

      {/* Genesis Epoch & Telemetry State */}
      <section className="rounded-2xl border border-white/[0.07] bg-[#14171F] p-6 space-y-4">
        <div className="flex items-center gap-2.5 text-slate-200">
          <Server className="w-4 h-4 text-slate-300" />
          <h2 className="text-sm font-semibold">Genesis Epoch &amp; State</h2>
        </div>

        <dl className="space-y-3 text-xs">
          <div className="flex items-center justify-between gap-2">
            <dt className="text-slate-500 shrink-0">Epoch ID</dt>
            <dd className="font-mono-tabular text-slate-200 truncate" title={epochId}>
              {epochId}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-slate-500 shrink-0">Epoch Alias</dt>
            <dd className="font-mono-tabular text-slate-300 truncate" title={epochAlias}>
              {epochAlias}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-slate-500 shrink-0">Revision</dt>
            <dd className="font-mono-tabular text-slate-400 truncate" title={stateRevisionId}>
              {stateRevisionId}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-slate-500 shrink-0">Cash Parking</dt>
            <dd className="font-mono-tabular text-slate-200">{parkingLabel}</dd>
          </div>
          {isLegacyFallback && (
            <div className="flex items-center justify-between gap-2">
              <dt className="text-slate-500">State Mode</dt>
              <dd className="font-mono-tabular text-amber-300">Legacy Flat Fallback</dd>
            </div>
          )}
        </dl>
      </section>
    </div>
  );
};
