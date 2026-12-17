import React from "react";
import type { RiskAssessment, TripState } from "../types";

interface Props {
  trip: TripState;
  assessment: RiskAssessment;
}

export const TransferBreakdown: React.FC<Props> = ({ trip, assessment }) => {
  const scale = 30.0;
  const leg1Pos = Math.min(96, Math.max(4, (assessment.telemetry.leg1_projected_delay_min / scale) * 100));
  const xferW = Math.min(100 - leg1Pos, (assessment.transfer.total_mu_min / scale) * 100);
  const sigmaHalf = (assessment.total_sigma_min / scale) * 100;
  const schedGap =
    (new Date(trip.leg2.scheduled_departure).getTime() - new Date(trip.leg1.scheduled_arrival).getTime()) / 60000 +
    assessment.telemetry.leg2_reported_delay_min;
  const leg2Pos = Math.min(98, Math.max(6, (schedGap / scale) * 100));
  const drift = Math.max(
    0,
    assessment.telemetry.leg1_projected_delay_min - assessment.telemetry.leg1_reported_delay_min
  );
  const slackColor =
    assessment.expected_slack_min >= 4
      ? "text-emerald-400"
      : assessment.expected_slack_min >= 0
      ? "text-amber-400"
      : "text-red-400";

  return (
    <div className="rounded-xl border border-fogborder bg-fogcard p-5">
      <div className="flex items-center justify-between text-xs font-bold uppercase tracking-wider text-slate-400 mb-3">
        <span>Connection Timeline &amp; Patchy-Signal Uncertainty Band (±1σ)</span>
        <span className="tabular-mono text-sky-400">σ_total = ±{assessment.total_sigma_min.toFixed(1)}m</span>
      </div>

      <div className="relative h-14 overflow-hidden rounded-lg border border-fogborder bg-fogbg">
        <div
          className="absolute top-2 bottom-2 rounded border border-dashed border-sky-400/70 bg-sky-400/20 transition-all duration-300"
          style={{ left: `${Math.max(0, leg1Pos - sigmaHalf)}%`, width: `${Math.min(100, sigmaHalf * 2)}%` }}
        />
        <div
          className="tabular-mono absolute top-3.5 bottom-3.5 flex items-center justify-center overflow-hidden rounded border border-amber-400/80 bg-amber-400/30 text-[10px] font-bold text-amber-200 transition-all duration-300"
          style={{ left: `${leg1Pos}%`, width: `${Math.max(2, xferW)}%` }}
        >
          {assessment.transfer.total_mu_min.toFixed(1)}m
        </div>
        <div
          className="absolute top-1 bottom-1 w-0.5 bg-sky-400 transition-all duration-300"
          style={{ left: `${leg1Pos}%` }}
        />
        <div
          className="absolute top-0 bottom-0 w-0.5 bg-red-500 transition-all duration-300"
          style={{ left: `${leg2Pos}%` }}
        />
      </div>

      <div className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
        <div className="rounded-lg border border-fogborder bg-fogbg p-3">
          <div className="text-[11px] uppercase text-slate-400">Reported Delay</div>
          <div className="tabular-mono mt-1 text-lg font-bold">
            +{assessment.telemetry.leg1_reported_delay_min.toFixed(1)}m
          </div>
        </div>
        <div className="rounded-lg border border-fogborder bg-fogbg p-3">
          <div className="text-[11px] uppercase text-slate-400">Fog Drift Added</div>
          <div className="tabular-mono mt-1 text-lg font-bold">+{drift.toFixed(1)}m</div>
        </div>
        <div className="rounded-lg border border-fogborder bg-fogbg p-3">
          <div className="text-[11px] uppercase text-slate-400">Platform Transfer</div>
          <div className="tabular-mono mt-1 text-lg font-bold">{assessment.transfer.total_mu_min.toFixed(1)}m</div>
        </div>
        <div className="rounded-lg border border-fogborder bg-fogbg p-3">
          <div className="text-[11px] uppercase text-slate-400">Expected Slack</div>
          <div className={`tabular-mono mt-1 text-lg font-bold ${slackColor}`}>
            {assessment.expected_slack_min >= 0 ? "+" : ""}
            {assessment.expected_slack_min.toFixed(1)}m
          </div>
        </div>
      </div>
    </div>
  );
};
