import React from "react";
import type { RiskAssessment, TripState } from "../types";

interface Props {
  trip: TripState;
  assessment: RiskAssessment;
}

const STATE_STYLES: Record<string, string> = {
  SAFE: "bg-emerald-500/15 text-emerald-400 border-emerald-500/40",
  WATCH: "bg-amber-500/15 text-amber-400 border-amber-500/40",
  AT_RISK: "bg-red-500/15 text-red-400 border-red-500/50",
  MISSED: "bg-red-500/20 text-red-300 border-red-500/60",
  COMPLETED: "bg-slate-700/40 text-slate-300 border-slate-600",
};

const FRESH_STYLES: Record<string, string> = {
  LIVE: "bg-emerald-500/10 text-emerald-400 border-emerald-500/35",
  PATCHY: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  STALE: "bg-red-500/15 text-red-300 border-red-500/60 border-dashed",
};

export const RiskDashboard: React.FC<Props> = ({ trip, assessment }) => (
  <div className="rounded-xl border border-fogborder bg-fogcard p-5">
    <div className="flex flex-wrap items-center justify-between gap-4">
      <div>
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <span
            className={`tabular-mono rounded-lg border px-3 py-1 text-sm font-extrabold tracking-wider ${
              STATE_STYLES[assessment.risk_state]
            }`}
          >
            {assessment.risk_state.replace("_", " ")}
          </span>
          <span
            className={`tabular-mono rounded-full border px-2.5 py-0.5 text-xs font-bold ${
              FRESH_STYLES[assessment.telemetry.leg1_freshness]
            }`}
          >
            {assessment.telemetry.leg1_freshness} ({Math.round(assessment.telemetry.leg1_staleness_min)}m old)
          </span>
          <span className="tabular-mono rounded-full border border-fogborder bg-fogelevated px-2.5 py-0.5 text-xs font-semibold text-sky-400">
            {assessment.telemetry.visibility}
          </span>
        </div>
        <div className="text-sm text-slate-400">
          Train <span className="tabular-mono text-slate-200">{trip.leg1.train_id}</span> →{" "}
          <span className="tabular-mono text-slate-200">{trip.leg2.train_id}</span> at{" "}
          <span className="font-semibold text-slate-200">{trip.leg1.interchange}</span> (Plat{" "}
          {assessment.transfer.from_platform || "TBD"} → Plat {assessment.transfer.to_platform || "TBD"})
        </div>
      </div>

      <div className="text-right">
        <div className="text-[11px] uppercase tracking-wider text-slate-400">Miss Probability</div>
        <div className="tabular-mono text-4xl font-extrabold text-slate-100">
          {Math.round(assessment.miss_probability * 100)}%
        </div>
      </div>
    </div>

    <div className="mt-4 rounded-lg border-l-4 border-sky-400 bg-fogelevated px-4 py-3 text-sm text-slate-200">
      {assessment.explanation}
    </div>
  </div>
);
