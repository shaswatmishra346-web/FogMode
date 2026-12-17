import React from "react";
import type { NextServiceOption } from "../types";

export const NextServiceCard: React.FC<{ services: NextServiceOption[] }> = ({ services }) => (
  <div className="rounded-xl border border-fogborder bg-fogcard p-5">
    <div className="flex items-center justify-between text-xs font-bold uppercase tracking-wider text-slate-400 mb-3">
      <span>Next Viable Connecting Services</span>
      <span className="tabular-mono text-slate-500">3h Window</span>
    </div>

    {services.length === 0 ? (
      <div className="text-sm text-slate-400">No viable backup services found within 3 hours.</div>
    ) : (
      <div className="space-y-2.5">
        {services.map((svc) => (
          <div
            key={svc.train_id}
            className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-sky-400/35 bg-fogelevated px-4 py-3"
          >
            <div>
              <div className="tabular-mono text-sm font-bold text-slate-100">
                Train {svc.train_id} · {svc.train_name}
              </div>
              <div className="text-xs text-slate-400 mt-0.5">
                Departs {svc.departure_time.slice(11, 16)} UTC · Platform {svc.platform || "TBD"} ·{" "}
                {svc.wait_minutes} min wait
              </div>
            </div>
            <span className="tabular-mono rounded-full border border-emerald-500/40 bg-emerald-500/15 px-3 py-1 text-xs font-bold text-emerald-400">
              {svc.confidence_pct}% catch
            </span>
          </div>
        ))}
      </div>
    )}
  </div>
);
