import React from "react";
import type { MobilityProfile, SampleJourney } from "../types";

interface Props {
  journeys: SampleJourney[];
  selectedIdx: number;
  mobility: MobilityProfile;
  email: string;
  tripId?: string;
  onSelectJourney: (idx: number) => void;
  onChangeMobility: (m: MobilityProfile) => void;
  onChangeEmail: (e: string) => void;
}

const PROFILES: { id: MobilityProfile; label: string }[] = [
  { id: "fast", label: "Fast (0.8x)" },
  { id: "standard", label: "Standard" },
  { id: "accessible", label: "Accessible (1.45x)" },
];

export const TripForm: React.FC<Props> = ({
  journeys,
  selectedIdx,
  mobility,
  email,
  tripId,
  onSelectJourney,
  onChangeMobility,
  onChangeEmail,
}) => (
  <div className="rounded-xl border border-fogborder bg-fogcard p-4 space-y-3">
    <div className="flex items-center justify-between text-xs font-bold uppercase tracking-wider text-slate-400">
      <span>1. Journey &amp; Mobility</span>
      <span className="tabular-mono text-sky-400">{tripId || "—"}</span>
    </div>

    <div>
      <label className="block text-xs text-slate-400 mb-1">Two-Leg Route</label>
      <select
        value={selectedIdx}
        onChange={(e) => onSelectJourney(Number(e.target.value))}
        className="w-full rounded-lg border border-fogborder bg-fogbg px-3 py-2 text-sm text-slate-100 focus:border-sky-400 focus:outline-none"
      >
        {journeys.map((j, idx) => (
          <option key={j.label} value={idx}>
            {j.label}
          </option>
        ))}
      </select>
    </div>

    <div>
      <label className="block text-xs text-slate-400 mb-1">Passenger Transfer Profile</label>
      <div className="grid grid-cols-3 gap-1.5">
        {PROFILES.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => onChangeMobility(p.id)}
            className={`rounded-lg border px-2 py-1.5 text-xs font-semibold transition ${
              mobility === p.id
                ? "border-sky-400 bg-fogelevated text-slate-100"
                : "border-fogborder bg-fogbg text-slate-400 hover:text-slate-200"
            }`}
          >
            {p.label}
          </button>
        ))}
      </div>
    </div>

    <div>
      <label className="block text-xs text-slate-400 mb-1">SNS Alert Email</label>
      <input
        type="email"
        value={email}
        onChange={(e) => onChangeEmail(e.target.value)}
        className="w-full rounded-lg border border-fogborder bg-fogbg px-3 py-2 text-sm text-slate-100 focus:border-sky-400 focus:outline-none"
      />
    </div>
  </div>
);
