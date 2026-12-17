import React from "react";
import type { ScenarioMeta, VisibilityLevel } from "../types";

interface Props {
  scenarios: ScenarioMeta[];
  activeScenario: string;
  tick: number;
  autoPlay: boolean;
  delayMin: number;
  stalenessMin: number;
  leg2Platform: string;
  visibility: VisibilityLevel;
  onSelectScenario: (id: string) => void;
  onStep: () => void;
  onToggleAutoPlay: () => void;
  onInject: (patch: {
    leg1_delay_min?: number;
    leg1_staleness_min?: number;
    leg2_platform?: string;
    visibility?: VisibilityLevel;
  }) => void;
}

export const DemoControlPanel: React.FC<Props> = ({
  scenarios,
  activeScenario,
  tick,
  autoPlay,
  delayMin,
  stalenessMin,
  leg2Platform,
  visibility,
  onSelectScenario,
  onStep,
  onToggleAutoPlay,
  onInject,
}) => (
  <div className="rounded-xl border border-fogborder bg-fogcard p-4 space-y-3">
    <div className="flex items-center justify-between text-xs font-bold uppercase tracking-wider text-slate-400">
      <span>2. Hackathon Scenarios</span>
      <span className="tabular-mono text-sky-400">Tick {tick}</span>
    </div>

    <div className="space-y-2">
      {scenarios.map((sc) => (
        <button
          key={sc.id}
          type="button"
          onClick={() => onSelectScenario(sc.id)}
          className={`w-full rounded-lg border p-2.5 text-left transition ${
            activeScenario === sc.id
              ? "border-sky-400 bg-fogelevated"
              : "border-fogborder bg-fogbg hover:border-slate-600"
          }`}
        >
          <div className="text-sm font-semibold text-slate-100">{sc.name}</div>
          <div className="text-xs text-slate-400 mt-0.5">{sc.summary}</div>
        </button>
      ))}
    </div>

    <div className="flex gap-2 pt-1">
      <button
        type="button"
        onClick={onStep}
        className="flex-1 rounded-lg bg-sky-400 px-3 py-2 text-sm font-bold text-slate-950 hover:bg-sky-300"
      >
        Step +1 Min
      </button>
      <button
        type="button"
        onClick={onToggleAutoPlay}
        className="flex-1 rounded-lg border border-fogborder bg-fogelevated px-3 py-2 text-sm font-semibold text-slate-100 hover:border-slate-500"
      >
        {autoPlay ? "Pause" : "Auto-Play"}
      </button>
    </div>

    <div className="border-t border-fogborder pt-3 space-y-3">
      <div className="text-xs font-bold uppercase tracking-wider text-slate-400">
        Live Chaos Overrides (Inject)
      </div>

      <div>
        <div className="flex justify-between text-xs mb-1">
          <span className="text-slate-400">Leg 1 Delay</span>
          <span className="tabular-mono text-slate-200">{Math.round(delayMin)}m</span>
        </div>
        <input
          type="range"
          min={0}
          max={25}
          value={Math.round(delayMin)}
          onChange={(e) => onInject({ leg1_delay_min: Number(e.target.value) })}
          className="w-full accent-sky-400"
        />
      </div>

      <div>
        <div className="flex justify-between text-xs mb-1">
          <span className="text-slate-400">Signal Staleness (Patchy)</span>
          <span className="tabular-mono text-slate-200">{Math.round(stalenessMin)}m</span>
        </div>
        <input
          type="range"
          min={0}
          max={20}
          value={Math.round(stalenessMin)}
          onChange={(e) => onInject({ leg1_staleness_min: Number(e.target.value) })}
          className="w-full accent-sky-400"
        />
      </div>

      <div className="grid grid-cols-2 gap-2">
        <div>
          <label className="block text-xs text-slate-400 mb-1">Leg 2 Platform</label>
          <select
            value={leg2Platform}
            onChange={(e) => onInject({ leg2_platform: e.target.value })}
            className="w-full rounded-lg border border-fogborder bg-fogbg px-2 py-1.5 text-xs text-slate-100"
          >
            <option value="2">Plat 2 (Near)</option>
            <option value="5">Plat 5 (Footbridge)</option>
            <option value="7">Plat 7 (Concourse)</option>
            <option value="9">Plat 9 (Far)</option>
            <option value="TBD">Unannounced</option>
          </select>
        </div>
        <div>
          <label className="block text-xs text-slate-400 mb-1">Visibility</label>
          <select
            value={visibility}
            onChange={(e) => onInject({ visibility: e.target.value as VisibilityLevel })}
            className="w-full rounded-lg border border-fogborder bg-fogbg px-2 py-1.5 text-xs text-slate-100"
          >
            <option value="CLEAR">CLEAR</option>
            <option value="FOG">WINTER FOG</option>
          </select>
        </div>
      </div>
    </div>
  </div>
);
