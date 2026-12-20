"""Exhaustive edge-case tests for Risk Engine, Monte Carlo, Plan B, Bedrock Guardrail, Alerts & Calibration."""
from __future__ import annotations

import math
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from common.models import Leg1Info, Leg2Info, NotificationConfig, TelemetryPacket, TripState
from engine.calibration import compute_calibration_metrics
from engine.monte_carlo import compute_adaptive_poll_interval, compute_delay_trend
from engine.plan_b import compute_decision_deadline, compute_plan_b_route
from engine.risk_engine import compute_cost_threshold, evaluate_trip
from handlers.alert_dispatcher import format_alert_message, verify_bedrock_preserves_facts
from handlers.escalation import build_hindi_voice_script, execute_critical_escalation

UTC = timezone.utc


def _trip(arr: datetime, dep: datetime, hub: str = "CNB") -> TripState:
    return TripState(
        trip_id="trp_ex",
        leg1=Leg1Info(train_id="12004", origin="NDLS", interchange=hub, scheduled_arrival=arr, platform="3"),
        leg2=Leg2Info(train_id="12380", interchange=hub, destination="Lucknow Jn (LKO)", scheduled_departure=dep, platform="5"),
        notification=NotificationConfig(channel="email", target="test@example.com", family_contact="+919876543210"),
        created_at=arr - timedelta(hours=1),
        updated_at=arr - timedelta(hours=1),
    )


class TestExhaustiveEngineAndAlerts(unittest.TestCase):
    pass


# --- 1. Risk Engine Sweep: 9 gaps x 6 delays = 54 invariant tests ---
_GAPS = (-1800, -60, -1, 0, 5, 12, 20, 40, 120)
_DELAYS = (-10.0, 0.0, 5.0, 15.0, 45.0, 360.0)
for _g in _GAPS:
    for _d in _DELAYS:
        def _mk(gap=_g, delay=_d):
            def _t(self):
                now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
                arr = now + timedelta(minutes=30)
                dep = arr + timedelta(minutes=gap)
                trip = _trip(arr, dep)
                pkt = TelemetryPacket(
                    leg1_reported_delay_min=delay,
                    leg1_last_updated_at=now - timedelta(minutes=1),
                    leg1_source_confidence="HIGH",
                    leg1_platform="3",
                    leg2_last_updated_at=now - timedelta(minutes=1),
                    leg2_source_confidence="HIGH",
                    leg2_platform="5",
                    visibility="FOG" if delay >= 15 else "CLEAR",
                )
                a, _ = evaluate_trip(trip, pkt, now=now, tick=0)
                self.assertTrue(math.isfinite(a.miss_probability))
                self.assertTrue(math.isfinite(a.expected_slack_min))
                self.assertGreaterEqual(a.miss_probability, 0.0)
                self.assertLessEqual(a.miss_probability, 1.0)
                self.assertGreaterEqual(a.ci_low_pct, 0.0)
                self.assertLessEqual(a.ci_high_pct, 100.0)
                self.assertLessEqual(a.ci_low_pct, a.ci_high_pct)
                self.assertIn(a.status_color, ("GREEN", "YELLOW", "RED"))
                if gap <= 0:
                    self.assertNotEqual(a.risk_state, "SAFE")
                if gap < 0:
                    self.assertEqual(a.make_probability_pct, 0.0)
                    self.assertEqual(a.stay_vs_switch["plan_a"]["probability_pct"], 0.0)
                    self.assertNotEqual(a.recommended_action, "STAY")
            return _t
        setattr(TestExhaustiveEngineAndAlerts, f"test_sweep_g{_g}_d{int(_d)}", _mk())

# --- 2. Cost Threshold Tests (12 tests) ---
for _cf in (0.5, 1.0, 2.0):
    for _cm in (3.0, 10.0):
        for _last in (False, True):
            def _mk(cf=_cf, cm=_cm, last=_last):
                def _t(self):
                    th, ef, em = compute_cost_threshold(cf, cm, is_last_train=last)
                    self.assertGreater(th, 0.0)
                    self.assertLess(th, 1.0)
                    self.assertEqual(ef, cf)
                    self.assertEqual(em, 15.0 if last else cm)
                return _t
            setattr(TestExhaustiveEngineAndAlerts, f"test_cost_cf{int(_cf*10)}_cm{int(_cm)}_l{int(_last)}", _mk())

# --- 3. Delay Trend Tests (10 tests) ---
for _i, (_hist, _exp_dir) in enumerate([
    ([], "STABLE"),
    ([5.0], "STABLE"),
    ([5.0, 5.0, 5.0], "STABLE"),
    ([2.0, 4.0, 6.0, 8.0], "INCREASING"),
    ([1.0, 5.0, 10.0], "INCREASING"),
    ([10.0, 6.0, 2.0], "DECREASING"),
    ([20.0, 15.0, 10.0, 5.0], "DECREASING"),
    ([5.0, 5.5, 6.0], "STABLE"),
    ([10.0, 9.5, 9.0], "STABLE"),
    ([0.0, 10.0], "INCREASING"),
]):
    def _mk(hist=_hist, exp=_exp_dir):
        return lambda self: self.assertEqual(compute_delay_trend(hist)[0], exp)
    setattr(TestExhaustiveEngineAndAlerts, f"test_trend_{_i:02d}", _mk())

# --- 4. Adaptive Poll Interval Grid (12 tests) ---
for _trem in (5.0, 25.0, 60.0, 180.0):
    for _col in ("GREEN", "YELLOW", "RED"):
        def _mk(tr=_trem, col=_col):
            def _t(self):
                iv = compute_adaptive_poll_interval(tr, col)
                self.assertIn(iv, (2, 5, 15))
                if tr <= 30 or col in ("YELLOW", "RED"):
                    self.assertEqual(iv, 2)
                elif tr <= 90:
                    self.assertEqual(iv, 5)
                else:
                    self.assertEqual(iv, 15)
            return _t
        setattr(TestExhaustiveEngineAndAlerts, f"test_poll_t{int(_trem)}_{_col}", _mk())

# --- 5. Plan B Routing & Decision Deadline (14 tests) ---
for _hub in ("CNB", "Kanpur Central (CNB)", "NDLS", "LKO", "PRYJ", "AGC", "pryj", "UNKNOWN_X"):
    def _mk(hub=_hub):
        def _t(self):
            pb = compute_plan_b_route(hub, "Dest", "99999")
            if hub == "UNKNOWN_X":
                self.assertIsNone(pb)
            else:
                self.assertIsNotNone(pb)
                self.assertGreater(pb.confidence_pct, 0)
        return _t
    setattr(TestExhaustiveEngineAndAlerts, f"test_plan_b_{_hub.replace(' ', '_').replace('(', '').replace(')', '')}", _mk())

_DL_CASES = [
    (60, 8.0, 5.0, False, False, False),
    (30, 8.0, 2.0, False, True, False),   # CNB offset=25m -> 5m left (<=8 imminent, >2 not bypass)
    (26, 8.0, 2.0, False, True, True),    # 1m left (<=2 bypass)
    (25, 8.0, 2.0, True, False, False),   # 0m left (passed)
    (10, 8.0, 2.0, True, False, False),   # past
    (None, 8.0, 2.0, False, False, False),
]
for _i, (_mins, _buf, _nxt, _passed, _imm, _byp) in enumerate(_DL_CASES):
    def _mk(mins=_mins, buf=_buf, nxt=_nxt, passed=_passed, imm=_imm, byp=_byp):
        def _t(self):
            now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
            pb = None if mins is None else compute_plan_b_route("CNB", "LKO", "12380")
            arr = now + timedelta(minutes=mins or 0)
            dl = compute_decision_deadline(arr, now, pb, decision_buffer_min=buf, next_tick_min=nxt)
            self.assertEqual(dl.deadline_passed, passed)
            self.assertEqual(dl.deadline_imminent, imm)
            self.assertEqual(dl.bypass_cooldown, byp)
        return _t
    setattr(TestExhaustiveEngineAndAlerts, f"test_deadline_{_i:02d}", _mk())

# --- 6. Bedrock Guardrail (10 tests) ---
_BASE_DETAIL = {
    "alert_type": "AT_RISK",
    "miss_probability": 0.72,
    "leg1": {"train_id": "12004"},
    "leg2": {"train_id": "12380"},
    "next_services": [{"train_id": "12180"}],
}
for _i, (_d, _txt, _exp) in enumerate([
    (_BASE_DETAIL, "Train 12004 late -> Train 12380 72% risk. Backup Train 12180.", True),
    (_BASE_DETAIL, "", False),
    (_BASE_DETAIL, "short", False),
    (_BASE_DETAIL, "Train 99999 late -> Train 12380 72% risk. Backup Train 12180.", False),
    (_BASE_DETAIL, "Train 12004 late -> missing leg2 72% risk. Backup Train 12180.", False),
    (_BASE_DETAIL, "Train 12004 late -> Train 12380 72% risk. No backup listed.", False),
    (_BASE_DETAIL, "Train 12004 late -> Train 12380 15% risk. Backup Train 12180.", False),
    ({**_BASE_DETAIL, "alert_type": "RECOVERY"}, "All clear! Train 12004 -> Train 12380 is now SAFE. Backup 12180.", True),
    ({**_BASE_DETAIL, "next_services": []}, "Train 12004 late -> Train 12380 72% risk. No backup trains.", True),
    (_BASE_DETAIL, "   \n  ", False),
]):
    def _mk(d=_d, txt=_txt, exp=_exp):
        return lambda self: self.assertEqual(verify_bedrock_preserves_facts(d, txt), exp)
    setattr(TestExhaustiveEngineAndAlerts, f"test_bedrock_guardrail_{_i:02d}", _mk())

# --- 7. Alert Formatting Grid: 2 langs x 4 alert types x 2 cancelled = 16 tests ---
for _lang in ("en", "hi"):
    for _atype in ("AT_RISK", "MISSED", "ESCALATION", "RECOVERY"):
        for _canc in (False, True):
            def _mk(lang=_lang, atype=_atype, canc=_canc):
                def _t(self):
                    det = {
                        "alert_type": atype,
                        "miss_probability": 0.85,
                        "expected_slack_min": -6.0,
                        "transfer_min": 8.0,
                        "staleness_min": 5.0,
                        "freshness": "PATCHY",
                        "leg2_cancelled": canc,
                        "stranded_risk": canc,
                        "fallback_advice": "Check bus" if canc else None,
                        "tdr_deadline_utc": "2026-12-20T18:00:00+00:00" if atype != "RECOVERY" else None,
                        "decision_deadline_message": "Decide within 10 min",
                        "decision_deadline_message_hi": "10 min mein decide karein",
                        "stay_vs_switch": {"summary_line": "Plan A: 15% / Plan B: 92%"},
                        "recommended_action": "SWITCH",
                        "leg1": {"train_id": "12004", "interchange": "CNB", "platform": "3"},
                        "leg2": {"train_id": "12380", "destination": "LKO", "platform": "7"},
                        "next_services": [],
                        "notification": {"language": lang},
                    }
                    subj, body = format_alert_message(det)
                    self.assertIn("12004", body)
                    self.assertIn("12380", body)
                    self.assertTrue(bool(subj))
                    if atype != "RECOVERY" and canc:
                        self.assertIn("CANCEL", body.upper())
                return _t
            setattr(TestExhaustiveEngineAndAlerts, f"test_fmt_{_lang}_{_atype}_c{int(_canc)}", _mk())

# --- 8. Calibration & Escalation (8 tests) ---
for _i, (_recs, _max_brier) in enumerate([
    ([], 0.0),
    ([{"predicted_make_prob": 1.0, "made_connection": True}], 0.0),
    ([{"predicted_make_prob": 0.0, "made_connection": False}], 0.0),
    ([{"predicted_make_prob": 1.0, "made_connection": False}], 1.0),
    ([{"predicted_make_prob": 0.5, "made_connection": True}, {"predicted_make_prob": 0.5, "made_connection": False}], 0.25),
    ([{"predicted_make_prob": 0.9, "made_connection": True}, {"predicted_make_prob": 0.1, "made_connection": False}], 0.01),
]):
    def _mk(recs=_recs, mb=_max_brier):
        def _t(self):
            res = compute_calibration_metrics(recs)
            self.assertEqual(len(res["buckets"]), 10)
            self.assertAlmostEqual(res["brier_score"], mb, places=3)
            self.assertGreaterEqual(res["expected_calibration_error"], 0.0)
            self.assertLessEqual(res["expected_calibration_error"], 1.0)
        return _t
    setattr(TestExhaustiveEngineAndAlerts, f"test_calibration_{_i:02d}", _mk())

setattr(TestExhaustiveEngineAndAlerts, "test_escalation_with_family", lambda self: self.assertEqual(
    execute_critical_escalation(
        trip_id="t1", leg1_id="12004", leg2_id="12380", interchange="CNB", destination="LKO",
        passenger_target="+919876543210", family_contact="+919999988888", plan_b_summary="Etawah",
    )["steps"][2]["status"], "FAMILY_NOTIFIED"
))
setattr(TestExhaustiveEngineAndAlerts, "test_escalation_without_family", lambda self: self.assertEqual(
    execute_critical_escalation(
        trip_id="t1", leg1_id="12004", leg2_id="12380", interchange="CNB", destination="LKO",
        passenger_target="+919876543210", family_contact=None,
    )["steps"][2]["status"], "SKIPPED_NO_CONTACT"
))


if __name__ == "__main__":
    unittest.main()
