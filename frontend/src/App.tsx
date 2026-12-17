import React, { useEffect, useMemo, useState } from "react";
import { api } from "./api/client";
import { AlertTimeline } from "./components/AlertTimeline";
import { DemoControlPanel } from "./components/DemoControlPanel";
import { NextServiceCard } from "./components/NextServiceCard";
import { RiskDashboard } from "./components/RiskDashboard";
import { TransferBreakdown } from "./components/TransferBreakdown";
import { TripForm } from "./components/TripForm";
import type { MobilityProfile, StationsResponse, TripDetailResponse } from "./types";

export default function App() {
  const [meta, setMeta] = useState<StationsResponse | null>(null);
  const [journeyIdx, setJourneyIdx] = useState(0);
  const [scenario, setScenario] = useState("winter_fog_cascade");
  const [mobility, setMobility] = useState<MobilityProfile>("standard");
  const [email, setEmail] = useState("commuter@example.com");
  const [detail, setDetail] = useState<TripDetailResponse | null>(null);
  const [autoPlay, setAutoPlay] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const journeys = useMemo(
    () => (meta ? meta.stations.flatMap((s) => s.sample_journeys) : []),
    [meta]
  );

  const launchTrip = async (jIdx = journeyIdx, sc = scenario, mob = mobility) => {
    if (!journeys[jIdx]) return;
    setAutoPlay(false);
    setError(null);
    try {
      const j = journeys[jIdx];
      const res = await api.createTrip({
        leg1: j.leg1,
        leg2: j.leg2,
        mobility_profile: mob,
        demo_scenario: sc,
        notification: { channel: "email", target: email || "commuter@example.com" },
      });
      setDetail(res);
    } catch (e) {
      setError(String(e));
    }
  };

  useEffect(() => {
    api
      .getStations()
      .then((data) => setMeta(data))
      .catch((e) => setError(String(e)));
  }, []);

  useEffect(() => {
    if (journeys.length > 0 && !detail) {
      launchTrip(0, scenario, mobility);
    }
  }, [journeys.length]);

  useEffect(() => {
    if (!autoPlay || !detail) return;
    const id = setInterval(() => {
      api.tickTrip(detail.trip.trip_id, 1).then(setDetail).catch((e) => setError(String(e)));
    }, 1800);
    return () => clearInterval(id);
  }, [autoPlay, detail?.trip.trip_id]);

  const assessment = detail?.latest_assessment;

  return (
    <div className="min-h-screen bg-fogbg text-slate-100">
      <header className="sticky top-0 z-20 flex h-14 items-center justify-between border-b border-fogborder bg-fogcard/95 px-5 backdrop-blur">
        <div className="flex items-center gap-2.5 font-bold tracking-tight">
          <span>FOG MODE</span>
          <span className="tabular-mono rounded-full border border-fogborder bg-fogelevated px-2.5 py-0.5 text-[11px] text-sky-400">
            AWS WINTER HACKATHON
          </span>
        </div>
        <div className="hidden md:flex items-center gap-1.5 tabular-mono text-[11px] text-slate-400">
          <span className="rounded border border-fogborder bg-fogelevated px-2 py-1 text-slate-200">
            EventBridge (1m)
          </span>
          →
          <span className="rounded border border-fogborder bg-fogelevated px-2 py-1 text-slate-200">Lambda</span>
          →
          <span className="rounded border border-fogborder bg-fogelevated px-2 py-1 text-slate-200">DynamoDB</span>
          →
          <span className="rounded border border-fogborder bg-fogelevated px-2 py-1 text-slate-200">SNS</span>
        </div>
        <button
          type="button"
          onClick={() => launchTrip()}
          className="rounded-lg border border-fogborder bg-fogelevated px-3 py-1.5 text-xs font-semibold hover:border-sky-400"
        >
          Reset Demo
        </button>
      </header>

      {error && (
        <div className="mx-auto max-w-7xl px-5 pt-4">
          <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2 text-xs text-red-300">
            {error}
          </div>
        </div>
      )}

      <main className="mx-auto grid max-w-7xl grid-cols-1 gap-5 p-5 lg:grid-cols-[350px_1fr]">
        <div className="space-y-4">
          <TripForm
            journeys={journeys}
            selectedIdx={journeyIdx}
            mobility={mobility}
            email={email}
            tripId={detail?.trip.trip_id}
            onSelectJourney={(idx) => {
              setJourneyIdx(idx);
              launchTrip(idx, scenario, mobility);
            }}
            onChangeMobility={(m) => {
              setMobility(m);
              if (detail) {
                api.injectOverride(detail.trip.trip_id, { mobility_profile: m }).then(setDetail);
              }
            }}
            onChangeEmail={setEmail}
          />
          {meta && (
            <DemoControlPanel
              scenarios={meta.scenarios}
              activeScenario={scenario}
              tick={assessment?.tick ?? 0}
              autoPlay={autoPlay}
              delayMin={assessment?.telemetry.leg1_reported_delay_min ?? 0}
              stalenessMin={assessment?.telemetry.leg1_staleness_min ?? 1}
              leg2Platform={assessment?.transfer.to_platform || "5"}
              visibility={assessment?.telemetry.visibility ?? "FOG"}
              onSelectScenario={(id) => {
                setScenario(id);
                launchTrip(journeyIdx, id, mobility);
              }}
              onStep={() => detail && api.tickTrip(detail.trip.trip_id, 1).then(setDetail)}
              onToggleAutoPlay={() => setAutoPlay((v) => !v)}
              onInject={(patch) => detail && api.injectOverride(detail.trip.trip_id, patch).then(setDetail)}
            />
          )}
        </div>

        <div className="space-y-4">
          {detail && assessment ? (
            <>
              <RiskDashboard trip={detail.trip} assessment={assessment} />
              <TransferBreakdown trip={detail.trip} assessment={assessment} />
              <NextServiceCard services={assessment.next_services} />
              <AlertTimeline alerts={detail.alerts} evaluations={detail.evaluations} />
            </>
          ) : (
            <div className="rounded-xl border border-fogborder bg-fogcard p-8 text-center text-sm text-slate-400">
              Loading Fog Mode Control Room...
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
