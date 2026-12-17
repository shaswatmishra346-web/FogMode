import React from "react";
import type { AlertRecord, RiskAssessment } from "../types";

interface Props {
  alerts: AlertRecord[];
  evaluations: RiskAssessment[];
}

export const AlertTimeline: React.FC<Props> = ({ alerts, evaluations }) => (
  <div className="space-y-4">
    <div className="rounded-xl border border-fogborder bg-fogcard p-5">
      <div className="flex items-center justify-between text-xs font-bold uppercase tracking-wider text-slate-400 mb-3">
        <span>SNS Alerts Dispatched</span>
        <span className="tabular-mono text-slate-300">{alerts.length} sent</span>
      </div>
      {alerts.length === 0 ? (
        <div className="text-sm text-slate-400">No alerts sent yet — anti-spam &amp; stale-signal guards active.</div>
      ) : (
        <div className="space-y-2.5">
          {[...alerts].reverse().map((a) => (
            <div
              key={a.alert_id}
              className={`rounded-lg border p-3 ${
                a.alert_type === "RECOVERY"
                  ? "border-emerald-500/35 bg-emerald-500/10"
                  : "border-red-500/40 bg-red-500/10"
              }`}
            >
              <div className="flex items-center justify-between text-xs font-bold">
                <span className="text-slate-100">{a.subject}</span>
                <span className="tabular-mono text-slate-400">{a.sns_message_id}</span>
              </div>
              <pre className="tabular-mono mt-2 whitespace-pre-wrap text-xs text-slate-300">{a.body}</pre>
            </div>
          ))}
        </div>
      )}
    </div>

    <div className="rounded-xl border border-fogborder bg-fogcard p-5">
      <div className="flex items-center justify-between text-xs font-bold uppercase tracking-wider text-slate-400 mb-3">
        <span>EventBridge Evaluation Log</span>
        <span className="tabular-mono text-slate-500">DynamoDB Snapshots</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr className="border-b border-fogborder text-slate-400 uppercase">
              <th className="py-2 pr-3">Tick</th>
              <th className="py-2 pr-3">State</th>
              <th className="py-2 pr-3">P(miss)</th>
              <th className="py-2 pr-3">Slack</th>
              <th className="py-2 pr-3">Signal</th>
              <th className="py-2">Action</th>
            </tr>
          </thead>
          <tbody className="tabular-mono divide-y divide-fogborder">
            {[...evaluations].reverse().map((ev) => (
              <tr key={`${ev.tick}-${ev.evaluated_at}`}>
                <td className="py-2 pr-3 text-slate-300">#{ev.tick}</td>
                <td className="py-2 pr-3 font-bold text-slate-100">{ev.risk_state}</td>
                <td className="py-2 pr-3">{Math.round(ev.miss_probability * 100)}%</td>
                <td className="py-2 pr-3">
                  {ev.expected_slack_min >= 0 ? "+" : ""}
                  {ev.expected_slack_min.toFixed(1)}m
                </td>
                <td className="py-2 pr-3">
                  {ev.telemetry.leg1_freshness} ({Math.round(ev.telemetry.leg1_staleness_min)}m)
                </td>
                <td className={`py-2 ${ev.should_alert ? "text-red-400 font-bold" : "text-slate-400"}`}>
                  {ev.should_alert
                    ? `SNS: ${ev.alert_type}`
                    : ev.suppression_reason
                    ? "Suppressed"
                    : "Monitor"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  </div>
);
