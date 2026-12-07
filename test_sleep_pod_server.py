"""Regression tests for sleep_pod_server.FleetManager: restart persistence and safety rules.
Temp DB and temp audio dir; TTS stubbed (no network). Run: python -m pytest -q test_sleep_pod_server.py"""
import http.client
import json
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import sleep_pod_server as s  # noqa: E402
import sleep_intelligence  # noqa: E402


class FleetRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pod_test_"))
        self._synth, self._ann = s.synthesize, s.ANNOUNCE_DIR
        s.synthesize = lambda script, out: True
        s.ANNOUNCE_DIR = self.tmp / "ann"

    def tearDown(self):
        s.synthesize, s.ANNOUNCE_DIR = self._synth, self._ann
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fleet(self, name="f.db", profile="airport", demo=False):
        f = s.FleetManager(db_path=self.tmp / name, profile=profile)
        f.demo = demo
        if demo:
            f.seed_demo_revenue()
        return f

    def free_pod(self, f):
        return next(k for k, r in f.pods.items() if r["status"] == "available")

    # ---- revenue -------------------------------------------------------------
    def test_live_site_revenue_starts_at_zero(self):
        self.assertEqual(self.fleet().revenue_today_thb, 0)

    def test_revenue_survives_restart_and_demo_seed_never_overwrites_takings(self):
        f = self.fleet()
        ok, msg = f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": self.free_pod(f), "guest_name": "T",
                                  "mins_to_boarding": 90, "by": "staff"})
        self.assertTrue(ok, msg)
        self.assertEqual(f.revenue_today_thb, 900)
        self.assertEqual(self.fleet(demo=True).revenue_today_thb, 900)

    def test_demo_seed_only_where_revenue_is_shown(self):
        self.assertEqual(self.fleet("a.db", demo=True).revenue_today_thb, s.DEMO_REVENUE_SEED_THB)
        self.assertEqual(self.fleet("c.db", "corporate_nap", demo=True).revenue_today_thb, 0)

    # ---- restart keeps seeded demo guests leaving ---------------------------
    def test_restart_does_not_turn_seeded_demo_guests_into_permanent_guests(self):
        f = self.fleet()
        seeded = [k for k, r in f.pods.items() if r["status"] == "occupied" and "sim_guest" not in r]
        self.assertTrue(seeded, "fixture: the airport seed has occupied demo pods")
        for k in seeded:
            f._persist_pod(f.pods[k])
        f2 = self.fleet()
        stuck = [k for k in seeded if k in f2.pods and f2.pods[k].get("status") == "occupied"
                 and "sim_guest" in f2.pods[k] and not f2.pods[k]["sim_guest"]]
        self.assertEqual(stuck, [], "restored demo guests must still be eligible for sim_people to leave")

    # ---- safety bypass -------------------------------------------------------
    def test_safety_bypass_relocks_itself(self):
        f = self.fleet()
        pid = self.free_pod(f)
        ok, msg = f.admin_action({"op": "toggle_safety", "pod_id": pid})
        self.assertTrue(ok, msg)
        self.assertFalse(f.pods[pid]["safety_lock"])
        f.step_fleet(1.0)
        self.assertFalse(f.pods[pid]["safety_lock"], "not before the limit")
        f.pods[pid]["bypass_until"] = time.monotonic() - 1
        f.step_fleet(1.0)
        self.assertTrue(f.pods[pid]["safety_lock"])

    def test_bypass_survives_restart_with_an_expiry(self):
        f = self.fleet()
        pid = self.free_pod(f)
        f.admin_action({"op": "toggle_safety", "pod_id": pid})
        f2 = self.fleet()
        self.assertFalse(f2.pods[pid]["safety_lock"])
        self.assertIn("bypass_until", f2.pods[pid])

    # ---- MedGemma shift summary never comes back empty ----------------------
    def test_empty_model_reply_retries_then_falls_back_to_real_numbers(self):
        calls = []

        def empty(messages, **kw):
            calls.append(kw)
            return {"message": {"content": ""}, "done_reason": "length"}
        saved = s.call_ollama_chat
        s.call_ollama_chat = empty
        try:
            f = self.fleet()
            f.run_medgemma_admin(mode="fleet")
        finally:
            s.call_ollama_chat = saved
        self.assertEqual(len(calls), 2, "one normal call + one plain-text retry")
        self.assertTrue(all(kw.get("num_predict") for kw in calls), "every call is length-capped")
        self.assertIn("MedGemma ไม่ได้ตอบ", f.ai_report)
        self.assertIn(f"{len(f.pods)} ตู้", f.ai_report)

    # ---- zeep app pushes ------------------------------------------------------
    def _zeep_sleeper(self):
        f = self.fleet()
        pid = self.free_pod(f)
        f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "guest_name": "T", "mins_to_boarding": 180, "by": "staff"})
        return f, pid

    def push(self, f, pid, **kw):
        body = {"pod_id": pid, "pair_token": f.pods[pid]["pair_token"], "bpm": 62, "spo2": 97, "resp_rpm": 15, "temp_c": 25, "humidity_rh": 60, "co2_ppm": 800,
                "light_lux": 1, "noise_dba": 40, "apnea_events": 0, "sleep_score": 70, "stage_code": "N1",
                "stages_pct": {"wake": 10, "n1": 40, "n2": 30, "n3": 10, "rem": 10}, "contact": True}
        body.update(kw)
        return f.ingest_zeep_payload(body)

    def test_snoring_push_in_light_sleep_does_not_move_the_bed(self):
        f, pid = self._zeep_sleeper()
        f.pods[pid]["wake_phase"] = "sleep"
        h0 = f.pods[pid]["target_head_deg"]
        ok, _ = self.push(f, pid, snore_db=63, stage_code="N1")
        self.assertTrue(ok)
        self.assertEqual(f.pods[pid]["target_head_deg"], h0, "light sleep: wait for N3/REM")
        self.push(f, pid, snore_db=63, stage_code="N3")
        f.step_fleet(1.0)
        self.assertGreaterEqual(f.pods[pid]["target_head_deg"], 10.0, "deep sleep: the stage-aware rule raises it")

    def test_ai_auto_waits_for_n3_rem_like_the_server_before_lifting_a_snorer(self):
        f, pid = self._zeep_sleeper()
        f.pods[pid]["wake_phase"] = "sleep"
        f.zsie.auto[pid] = True
        for _ in range(20):   # 20 ticks of snoring in N1, well inside the 10-minute wait
            self.push(f, pid, snore_db=64, stage_code="N1")
            f.zsie.last_auto.pop(pid, None)   # let the AI act on every tick
            f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["target_head_deg"], 0.0, "N1 is easy to wake from: nobody lifts the bed")
        self.push(f, pid, snore_db=64, stage_code="REM")
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["target_head_deg"], float(s.HOBE_TARGET_DEG), "REM: the server lifts it")

    def test_apnoea_with_low_oxygen_still_lifts_the_head(self):
        f, pid = self._zeep_sleeper()
        f.pods[pid]["wake_phase"] = "sleep"
        self.push(f, pid, spo2=s.SPO2_WARNING - 2, apnea_events=s.SNORE_APNEA_EVENTS, stage_code="N2")
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["alert_cause"], "spo2_low", "fixture: the higher alert wins")
        self.assertEqual(f.pods[pid]["target_head_deg"], float(s.HOBE_TARGET_DEG))

    def test_repeated_pushes_do_not_flood_the_audit_log(self):
        f, pid = self._zeep_sleeper()
        before = sum(1 for e in f.audit_log if e["level"] == "ZEEP_SYNC")
        for _ in range(10):
            self.push(f, pid)
        after = sum(1 for e in f.audit_log if e["level"] == "ZEEP_SYNC")
        self.assertEqual(after - before, 1)
        self.push(f, pid, co2_ppm=1300)   # something new happens -> logged
        self.assertEqual(sum(1 for e in f.audit_log if e["level"] == "ZEEP_SYNC") - before, 2)

    # ---- zeep app channel (paired phone) and Bluetooth sync -------------------
    def _paired(self, profile="corporate_nap"):
        f = self.fleet(f"{profile}.db", profile)
        pid = self.free_pod(f)
        ok, msg = f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "guest_name": "T", "mins_to_boarding": 90, "by": "staff"})
        self.assertTrue(ok, msg)
        return f, pid, f.pairing_info(pid)["token"]

    def test_paired_app_controls_the_pod_where_the_console_is_view_only(self):
        f, pid, token = self._paired("corporate_nap")
        self.assertFalse(f.admin_action({"op": "pod_control", "pod_id": pid, "key": "ac", "value": True, "temp": 22})[0],
                         "staff console stays view-only")
        ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": token, "key": "ac", "value": True, "temp": 22})
        self.assertTrue(ok, msg)
        self.assertEqual(f.pods[pid]["controls"]["ac_temp"], 22)
        self.assertIn("ac", f.pods[pid]["manual_hold"], "AI must not undo the person's own setting")

    def test_wrong_or_old_token_is_refused(self):
        f, pid, token = self._paired("airport")
        self.assertFalse(f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": "guess", "key": "star", "value": True})[0])
        f.admin_action({"op": "checkout", "pod_id": pid, "confirm_left": True})
        self.assertIsNone(f.pairing_info(pid))
        self.assertFalse(f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": token, "key": "star", "value": True})[0],
                         "the token dies with the stay")

    def test_new_stay_gets_a_new_token(self):
        f, pid, token = self._paired("airport")
        f.admin_action({"op": "checkout", "pod_id": pid, "confirm_left": True})
        f.pods[pid]["status"] = "available"
        f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "guest_name": "U", "mins_to_boarding": 90, "by": "staff"})
        self.assertNotEqual(f.pairing_info(pid)["token"], token)

    def test_app_cannot_run_staff_operations(self):
        f, pid, token = self._paired("airport")
        for op in ("checkout", "toggle_safety", "start_uvc", "ask_medgemma"):
            self.assertFalse(f.app_action({"op": op, "pod_id": pid, "pair_token": token})[0], op)

    def test_token_survives_a_restart(self):
        f, pid, token = self._paired("airport")
        f._persist_pod(f.pods[pid])
        f2 = self.fleet("airport.db", "airport")
        self.assertEqual(f2.pairing_info(pid)["token"], token)

    def test_bluetooth_settings_are_mirrored_and_held(self):
        f, pid, _ = self._paired("airport")
        ok, msg = f.ingest_zeep_payload({"pod_id": pid, "pair_token": f.pods[pid]["pair_token"], "bpm": 62, "spo2": 97, "resp_rpm": 15, "temp_c": 25,
                                         "humidity_rh": 60, "co2_ppm": 800, "light_lux": 1, "noise_dba": 40,
                                         "apnea_events": 0, "sleep_score": 70, "stage_code": "N1", "contact": True,
                                         "stages_pct": {"wake": 10, "n1": 40, "n2": 30, "n3": 10, "rem": 10},
                                         "controls": {"ac": True, "ac_temp": 21, "brightness": 3}})
        self.assertTrue(ok, msg)
        c = f.pods[pid]["controls"]
        self.assertEqual((c["ac_temp"], c["brightness"]), (21, 3))
        self.assertIn("Bluetooth", f.pods[pid]["note"])
        self.assertTrue({"ac", "light"} <= set(f.pods[pid]["manual_hold"]))

    # ---- empty-pod bed safety and the app-link status ---------------------------
    def test_empty_pod_bed_needs_open_door_and_confirmation(self):
        f = self.fleet()
        pid = self.free_pod(f)
        f._controls(f.pods[pid])["door"] = "closed"
        ok, msg = f.admin_action({"op": "set_angles", "pod_id": pid, "head": 15, "knee": 5})
        self.assertFalse(ok)
        self.assertIn("เปิดประตู", msg)
        f._controls(f.pods[pid])["door"] = "open"
        ok, msg = f.admin_action({"op": "set_angles", "pod_id": pid, "head": 15, "knee": 5})
        self.assertFalse(ok, "door open is not enough: someone must confirm they looked")
        ok, msg = f.admin_action({"op": "set_angles", "pod_id": pid, "head": 15, "knee": 5, "confirm_empty": True})
        self.assertTrue(ok, msg)
        self.assertEqual(f.pods[pid]["target_head_deg"], 15)

    def test_stopping_an_empty_pod_bed_never_asks(self):
        f = self.fleet()
        pid = self.free_pod(f)
        f._controls(f.pods[pid])["door"] = "closed"
        r = f.pods[pid]
        ok, msg = f.admin_action({"op": "set_angles", "pod_id": pid, "head": r["head_deg"], "knee": r["knee_deg"]})
        self.assertTrue(ok, msg)

    def test_check_in_moves_no_motor_while_the_guest_climbs_in(self):
        for profile in ("airport", "corporate_nap", "beauty_clinic", "home"):
            with self.subTest(profile=profile):
                f = self.fleet(f"bed_{profile}.db", profile)
                pid = self.free_pod(f)
                r = f.pods[pid]
                body = {"op": "checkin", "pod_id": pid, "guest_name": "T", "mins_to_boarding": 60, "by": "staff",
                        "flight_no": "TG910", "treatment": next(iter(f.P["session"].get("treatments") or {""}))}
                ok, msg = f.admin_action(body)
                self.assertTrue(ok, msg)
                self.assertEqual((r["target_head_deg"], r["target_knee_deg"]), (r["head_deg"], r["knee_deg"]))
                self.assertEqual((r["target_head_deg"], r["target_knee_deg"]), (0.0, 0.0))

    def test_every_profile_names_a_known_check_in_bed(self):
        from deployment_profiles import PROFILES
        for name, p in PROFILES.items():
            self.assertIn(p["session"]["checkin_bed"], s.BED_PRESETS, name)

    def test_the_app_can_choose_the_zero_g_relax_position_and_the_ai_leaves_it(self):
        f, pid = self._zeep_sleeper()
        tok = f.pods[pid]["pair_token"]
        ok, msg = f.app_action({"op": "set_angles", "pod_id": pid, "pair_token": tok, "preset": "zero_g"})
        self.assertTrue(ok, msg)
        self.assertEqual((f.pods[pid]["target_head_deg"], f.pods[pid]["target_knee_deg"]), s.BED_PRESETS["zero_g"])
        self.assertGreater(f.pods[pid]["manual_hold"]["bed"], time.monotonic(), "a chosen position is held")
        with self.assertRaises(ValueError):   # malformed: 400 over HTTP, like a non-numeric angle
            f.app_action({"op": "set_angles", "pod_id": pid, "pair_token": tok, "preset": "upside_down"})

    def test_app_link_reflects_what_was_actually_heard(self):
        f, pid = self._zeep_sleeper()
        self.assertEqual(f._app_link(f.pods[pid]), "none")
        self.push(f, pid)
        self.assertEqual(f._app_link(f.pods[pid]), "live")
        f.pods[pid]["zeep_override"]["ts_mono"] -= 600
        self.assertEqual(f._app_link(f.pods[pid]), "none")
        self.assertEqual(f._app_link(f.pods[self.free_pod(f)]), "idle")

    def test_self_clean_pod_seeded_mid_turnover_becomes_available(self):
        f = self.fleet(profile="security_shift")
        pid = next(k for k, r in f.pods.items() if r["status"] != "occupied")   # nobody sleeping in it
        r = f.pods[pid]
        r.update({"status": "cleaning", "uvc_progress": 0, "auto_uvc_at": None})
        for _ in range(120):
            f.step_fleet(1.0)
            if r["status"] == "available":
                break
        self.assertEqual(r["status"], "available")

    def test_sleep_help_flags_who_cannot_sleep(self):
        f, pid = self._zeep_sleeper()
        r = f.pods[pid]
        r["wake_phase"], r["awake_run_s"], r["coach_state"], r["report"] = "sleep", 0.0, None, None
        self.assertIsNone(f._sleep_help(r))
        r["awake_run_s"] = 11 * 60
        self.assertEqual(f._sleep_help(r), {"kind": "awake", "min": 11})
        r["awake_run_s"], r["coach_state"] = 0.0, "ready"
        self.assertEqual(f._sleep_help(r)["kind"], "coached")
        r["coach_state"], r["wake_phase"], r["report"] = None, "awake", {"screen_concern": True}
        self.assertEqual(f._sleep_help(r), {"kind": "screen"})
        self.assertIsNone(f._sleep_help(f.pods[self.free_pod(f)]))
        pod = next(p for p in f.snapshot()["pods"] if p["pod_id"] == pid)
        self.assertEqual(pod["sleep_help"], {"kind": "screen"})

    def test_profiles_without_bypass_refuse_it(self):
        for prof in ("corporate_nap", "security_shift", "beauty_clinic", "home"):
            f = self.fleet(f"{prof}.db", prof)
            ok, _ = f.admin_action({"op": "toggle_safety", "pod_id": self.free_pod(f)})   # empty: only the bypass flag decides
            self.assertFalse(ok, prof)


    # ---- alert priority (classify_alert + the fleet tick that uses it) --------
    def alert(self, **kw):
        base = dict(feed_stale=False, contact=True, spo2=97, bpm=62, wake_escalate=False, kss=None,
                    wake_phase="sleep", snoring=False, co2_ppm=800)
        base.update(kw)
        return s.classify_alert(**base)

    def test_normal_sleeper_raises_nothing(self):
        self.assertEqual(self.alert(), ("none", "none"))

    def test_low_oxygen_and_abnormal_pulse_are_critical(self):
        self.assertEqual(self.alert(spo2=80), ("spo2_critical", "critical"))
        self.assertEqual(self.alert(bpm=35), ("hr_abnormal", "critical"))
        self.assertEqual(self.alert(bpm=150), ("hr_abnormal", "critical"))
        self.assertEqual(self.alert(spo2=90), ("spo2_low", "warning"))

    def test_wake_window_never_hides_a_clinical_alert(self):
        for phase in s.WAKE_PHASES:
            self.assertEqual(self.alert(wake_phase=phase, spo2=85, snoring=True)[1], "critical", phase)
            self.assertEqual(self.alert(wake_phase=phase, spo2=90)[1], "warning", phase)
        self.assertEqual(self.alert(wake_phase="window", snoring=True), ("wake_window", "boarding"),
                         "snoring alone still yields to the wake sequence")

    def test_lost_feed_outranks_everything(self):
        self.assertEqual(self.alert(feed_stale=True, contact=True, wake_phase="window"), ("feed_lost", "critical"))

    def test_fleet_shows_low_oxygen_from_the_app_as_critical(self):
        f, pid = self._zeep_sleeper()
        f.pods[pid]["wake_phase"] = "window"
        self.assertTrue(self.push(f, pid, spo2=85, apnea_events=12, noise_dba=70)[0])
        f.step_fleet(1.0)
        v = f.pods[pid]["vitals"]
        self.assertEqual(v["alert_level"], "critical")
        self.assertIn("SpO2 85", v["alert_reason"])

    def test_silent_app_is_a_lost_feed_not_simulated_healthy_data(self):
        f, pid = self._zeep_sleeper()
        self.assertTrue(self.push(f, pid)[0])
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["source_tag"], "ZEEP_LIVE")
        f.pods[pid]["zeep_override"]["ts_mono"] -= s.ZEEP_FEED_STALE_S + 1
        f.step_fleet(1.0)
        v = f.pods[pid]["vitals"]
        self.assertEqual((v["alert_level"], v["source_tag"], v["sensor_contact"]), ("critical", "ZEEP_STALE", False))
        self.assertEqual(v["spo2"], 0, "no invented reading after the feed stops")


    # ---- helpers for the defect tests below ------------------------------------
    def live_sleeper(self, profile="airport", phase="sleep", **fleet_kw):
        f = s.FleetManager(db_path=self.tmp / f"live_{profile}.db", profile=profile, **fleet_kw)
        pid = self.free_pod(f)
        mins = s.get_profile(profile)["session"]["max_minutes"] or 180   # what 180 used to be silently clipped to
        ok, msg = f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "guest_name": "T", "mins_to_boarding": mins, "by": "staff"})
        self.assertTrue(ok, msg)
        f.pods[pid]["wake_phase"] = phase
        return f, pid

    def serve(self, f, hosts=None):
        srv = s.ThreadingHTTPServer(("127.0.0.1", 0), s.make_handler(f, hosts or s.allowed_hosts("127.0.0.1")))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def http(self, port, method, path, body=None, host=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {"Host": host or f"127.0.0.1:{port}"}
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        out = resp.status, resp.read()
        conn.close()
        return out

    # ---- 1. UV-C never starts on a person -----------------------------------------
    def test_console_cannot_claim_a_sleeping_guest_left_by_themselves(self):
        f, pid = self.live_sleeper()
        ok, msg = f.admin_action({"op": "checkout", "pod_id": pid, "by": "self"})
        self.assertFalse(ok, msg)
        self.assertEqual(f.pods[pid]["status"], "occupied")

    def test_uvc_waits_while_the_ended_stays_strap_is_still_worn(self):
        f, pid = self.live_sleeper("security_shift", phase="winddown")
        token = f.pods[pid]["pair_token"]
        self.assertTrue(self.push(f, pid)[0])
        ok, msg = f.admin_action({"op": "checkout", "pod_id": pid, "confirm_left": True})
        self.assertTrue(ok, msg)
        for _ in range(60):   # self_clean would auto-start UV-C 30 s after check-out
            self.push(f, pid, pair_token=token)   # refused as telemetry, still proof someone wears the strap
            f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["uvc_progress"], 0, "UV-C must not run on a person")
        self.assertFalse(f.admin_action({"op": "start_uvc", "pod_id": pid})[0])
        f.pods[pid]["contact_seen_mono"] -= s.ZEEP_FEED_STALE_S + 1   # the strap went quiet
        for _ in range(40):
            f.step_fleet(1.0)
        self.assertGreater(f.pods[pid]["uvc_progress"], 0, "once nothing says someone is inside, UV-C runs")

    # ---- 2. auth: Host allowlist, ingest token, ingest controls through the rules ------
    def test_requests_naming_another_host_are_refused(self):
        f = self.fleet()
        port = self.serve(f)
        self.assertEqual(self.http(port, "GET", "/api/fleet/state", host="evil.example")[0], 403)
        self.assertEqual(self.http(port, "GET", "/api/fleet/state", host=f"evil.example:{port}")[0], 403)
        self.assertEqual(self.http(port, "POST", "/api/fleet/action", {"op": "x"}, host="evil.example")[0], 403)
        self.assertEqual(self.http(port, "GET", "/api/fleet/state")[0], 200)
        self.assertEqual(self.http(port, "GET", "/api/fleet/state", host=f"localhost:{port}")[0], 200)
        port2 = self.serve(f, s.allowed_hosts("127.0.0.1", ["pods.example"]))
        self.assertEqual(self.http(port2, "GET", "/api/fleet/state", host="pods.example")[0], 200)

    def test_ingest_needs_the_pods_pairing_token(self):
        f, pid = self._zeep_sleeper()
        for bad in (None, "", "guess", 123):
            ok, _ = self.push(f, pid, pair_token=bad)
            self.assertFalse(ok, bad)
        self.assertIsNone(f.pods[pid].get("zeep_override"), "a refused push changes nothing")
        port = self.serve(f)
        status, _ = self.http(port, "POST", "/api/zeep/ingest", {"pod_id": pid, "bpm": 60})
        self.assertEqual(status, 403)

    def test_ingest_controls_obey_the_in_bed_rules(self):
        f, pid = self.live_sleeper(phase="sleep")
        c = f.pods[pid]["controls"]
        c.update(ac=True, brightness=50, warm=False)
        ok, _ = self.push(f, pid, controls={"ac": False, "brightness": 90, "warm": True})
        self.assertTrue(ok)
        self.assertEqual((c["ac"], c["brightness"], c["warm"]), (True, 50, False),
                         "no AC off / bright light while asleep, whichever channel asks")
        self.push(f, pid, controls={"ac_temp": 23, "brightness": 5})
        self.assertEqual((c["ac_temp"], c["brightness"]), (23, 5), "allowed settings still mirror")

    # ---- 3. view-only consoles ----------------------------------------------------
    def test_view_only_console_cannot_bypass_the_safety_lock_of_an_occupied_pod(self):
        f, pid = self.live_sleeper("security_shift")
        ok, msg = f.admin_action({"op": "toggle_safety", "pod_id": pid})
        self.assertFalse(ok, msg)
        self.assertTrue(f.pods[pid]["safety_lock"])

    # ---- 4. --no-demo -------------------------------------------------------------
    def test_real_site_starts_empty_and_has_no_simulation_tools(self):
        for prof in ("airport", "corporate_nap", "home"):
            f = s.FleetManager(db_path=self.tmp / f"real_{prof}.db", profile=prof, demo=False)
            self.assertEqual([k for k, r in f.pods.items() if r["status"] == "occupied"], [], prof)
        pid = self.free_pod(f)
        f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "guest_name": "T", "by": "staff"})
        self.assertFalse(f.admin_action({"op": "simulate_incident", "pod_id": pid, "incident": "snore_distress"})[0])
        answers = {"q_sleep": 4, "q_refreshed": 4, "q_temp": "ok"}
        f.pods[pid]["survey_pending"] = True   # the survey opens after the wake ramp (see the asleep-survey test)
        self.assertFalse(f.admin_action({"op": "survey", "pod_id": pid, **answers})[0], "staff cannot answer for them")
        ok, msg = f.app_action({"op": "survey", "pod_id": pid, "pair_token": f.pods[pid]["pair_token"], **answers})
        self.assertTrue(ok, msg)

    def test_demo_incident_never_overwrites_a_live_app_feed(self):
        f, pid = self._zeep_sleeper()
        f.demo = True   # the demo tool exists here; it must still leave a real app user's feed alone
        self.push(f, pid)
        self.assertFalse(f.admin_action({"op": "simulate_incident", "pod_id": pid, "incident": "deep_sleep"})[0])
        self.assertIsNotNone(f.pods[pid]["zeep_override"])

    # ---- 5. bad input gets a 400/413 JSON reply --------------------------------------
    def test_wrong_typed_fields_get_a_400_reply_not_a_dropped_connection(self):
        f = self.fleet()
        port = self.serve(f)
        pid = self.free_pod(f)
        for field in ({"flight_no": 123}, {"boarding_time": ["10:00"]}, {"alarm_time": {"h": 6}}):
            status, body = self.http(port, "POST", "/api/fleet/action",
                                     {"op": "checkin", "flight_no": "TG910", "pod_id": pid, "mins_to_boarding": 120, **field})
            self.assertEqual(status, 400, field)
            self.assertFalse(json.loads(body)["ok"])
        self.assertEqual(f.pods[pid]["status"], "available")

    def test_oversized_body_is_refused_with_413(self):
        port = self.serve(self.fleet())
        raw = json.dumps({"op": "noop", "pad": "a" * (s.MAX_BODY_BYTES + 1)}).encode()
        self.assertEqual(self.http(port, "POST", "/api/fleet/action", raw=raw)[0], 413)

    # ---- 6. health privacy where the employer runs the console ----------------------
    def test_employer_consoles_never_see_physiology(self):
        for prof in ("security_shift", "corporate_nap"):
            f, pid = self.live_sleeper(prof)
            self.assertTrue(self.push(f, pid, spo2=85, bpm=58)[0])
            f.step_fleet(1.0)
            pod = next(p for p in f.snapshot()["pods"] if p["pod_id"] == pid)
            self.assertEqual(pod["alert_level"], "critical", "the urgency still shows")
            self.assertNotIn("SpO2", pod["alert_reason"])
            alert = next(a for a in f.build_fleet_summary_tool()["active_alerts"] if a["pod_id"] == pid)
            self.assertEqual((alert["bpm"], alert["spo2"]), (None, None))
            self.assertNotIn("85", alert["reason"])
            self.push(f, pid, spo2=97, snore_db=66, stage_code="N3")
            f.step_fleet(1.0)
            log = " | ".join(e["message"] for e in f.audit_log)
            self.assertNotIn("dB", log, prof)
            self.assertNotIn("กรน", log, prof)
            f.ai_traces[pid] = {"stay_id": f.pods[pid]["stay_id"], "content": "SpO2 85", "tokens": [], "status": "spoken"}
            self.assertNotIn("content", f.ai_trace_view(pid))
            self.assertFalse(f.admin_action({"op": "ai_think", "pod_id": pid})[0])

    def test_clinic_and_airport_still_see_health(self):
        f, pid = self.live_sleeper("airport")
        self.push(f, pid, spo2=85)
        f.step_fleet(1.0)
        pod = next(p for p in f.snapshot()["pods"] if p["pod_id"] == pid)
        self.assertIn("SpO2 85", pod["alert_reason"])

    # ---- 7. restart: deadlines keep running while the server is down ------------------
    def test_downtime_counts_against_the_deadline_and_coaching_is_remembered(self):
        f, pid = self.live_sleeper()
        f.pods[pid]["coach_n"] = 2
        with mock.patch("time.time", return_value=time.time() - 600):   # last save was 10 min ago
            f._persist_pod(f.pods[pid])
        f2 = s.FleetManager(db_path=self.tmp / "live_airport.db", profile="airport")
        left_min = (f2.pods[pid]["boarding_at_s"] - f2.ops_clock_s) / 60
        self.assertAlmostEqual(left_min, 170, delta=0.5)
        self.assertEqual(f2.pods[pid]["coach_n"], 2)

    def test_check_in_door_still_closes_after_a_restart_inside_its_timer(self):
        f, pid = self.live_sleeper("corporate_nap", phase="winddown")
        self.assertEqual(f.pods[pid]["controls"]["door"], "open")
        f._persist_pod(f.pods[pid])                       # the server stops before the 20 s door timer fires
        f2 = s.FleetManager(db_path=self.tmp / "live_corporate_nap.db", profile="corporate_nap")
        f2.step_fleet(1.0)
        self.assertEqual(f2.pods[pid]["controls"]["door"], "open", "the timer resumes; it does not fire at once")
        for _ in range(24):
            f2.step_fleet(1.0)
        self.assertEqual(f2.pods[pid]["controls"]["door"], "closed")
        self.assertTrue(f2.pods[pid]["welcome_done"])

    def test_restart_closes_a_check_in_door_left_open_by_an_older_save(self):
        f, pid = self.live_sleeper("corporate_nap", phase="sleep")
        f.pods[pid]["door_close_at"] = None               # an old save: the timer was never persisted
        f._persist_pod(f.pods[pid])
        f2 = s.FleetManager(db_path=self.tmp / "live_corporate_nap.db", profile="corporate_nap")
        f2.step_fleet(1.0)
        self.assertEqual(f2.pods[pid]["controls"]["door"], "closed")

    def test_learning_and_surveys_survive_a_restart(self):
        f = s.FleetManager(db_path=self.tmp / "learn.db", profile="airport", demo=False)
        for i in range(25):
            f.zsie.observe("BKK-01", {"sensor_contact": True, "sleep_score": 90, "temp_c": 23.2, "bpm": 60,
                                      "source_tag": "ZEEP_LIVE"}, True, now=1000.0 + i * 10.0)
        with f._connect_db() as conn:
            for simulated in (0, 1, None):   # only the real row may come back; NULL = before the flag, unknown
                conn.execute("INSERT INTO sleep_sessions (pod_id, end_ts, avg_temp_c, q_sleep, q_refreshed, source, "
                             "simulated) VALUES ('BKK-01', '2026-12-07 08:00:00', 23.2, 5, 4, 'survey', ?)", (simulated,))
            conn.commit()
        f._zsie_saved = -1e9
        f.step_fleet(1.0)                                   # the periodic save, not an explicit call
        f2 = s.FleetManager(db_path=self.tmp / "learn.db", profile="airport", demo=False)
        self.assertEqual(f2.zsie.temp_table(), f.zsie.temp_table())
        self.assertEqual(len(f2.zsie.bank), 25)
        self.assertEqual((f2.zsie.survey_view() or {}).get("n"), 1)

    def saved_session_flag(self, f, pid):
        ok, msg = f.admin_action({"op": "checkout", "pod_id": pid, "by": "staff", "confirm_left": True})
        self.assertTrue(ok, msg)
        with f._connect_db() as conn:
            return conn.execute("SELECT simulated FROM sleep_sessions WHERE pod_id = ? ORDER BY id DESC LIMIT 1",
                                (pid,)).fetchone()[0]

    def test_story_readings_are_labelled_simulated_and_teach_nothing(self):
        f, pid = self._zeep_sleeper()
        body = {"pod_id": pid, "pair_token": f.pods[pid]["pair_token"], "bpm": 62, "spo2": 97, "temp_c": 23.2,
                "co2_ppm": 800, "sleep_score": 84, "stage_code": "N2", "contact": True}
        self.assertTrue(f.ingest_zeep_payload(body, simulated=True)[0])
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["source_tag"], "ZEEP_SIM")
        self.assertTrue(f.zsie.bank, "fixture: the reading reached the AI")
        self.assertEqual(f.zsie.temp_table(), [], "a scripted reading must not enter the temperature statistics")
        self.assertEqual(f.zsie.export_state()["bank"], [], "and must not be kept across a restart")
        self.assertEqual(self.saved_session_flag(f, pid), 1)

    def test_an_app_cannot_mark_its_own_data_simulated_and_a_real_stay_is_saved_real(self):
        f, pid = self._zeep_sleeper()
        self.assertTrue(self.push(f, pid, simulated=True)[0])   # a payload key, not the keyword
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["source_tag"], "ZEEP_LIVE")
        self.assertEqual(self.saved_session_flag(f, pid), 0)

    def test_a_demo_stay_is_saved_simulated_unless_the_app_fed_it(self):
        f = self.fleet("demo.db", demo=True)
        sim_pid = self.free_pod(f)
        f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": sim_pid, "guest_name": "S",
                        "mins_to_boarding": 180, "by": "staff"})
        app_pid = self.free_pod(f)
        f.admin_action({"op": "checkin", "flight_no": "TG911", "pod_id": app_pid, "guest_name": "A",
                        "mins_to_boarding": 180, "by": "staff"})
        self.assertTrue(self.push(f, app_pid)[0])
        f.step_fleet(1.0)
        self.assertEqual(f.pods[sim_pid]["vitals"]["source_tag"], "POD_SIM")
        self.assertEqual(self.saved_session_flag(f, sim_pid), 1)
        self.assertEqual(self.saved_session_flag(f, app_pid), 0)

    # ---- 8. a layout change keeps live stays ----------------------------------------------
    def test_pod_count_change_keeps_occupied_pods(self):
        f, pid = self.live_sleeper()
        token = f.pods[pid]["pair_token"]
        prof = s.get_profile("airport")
        prof["sites"] = [dict(site, count=site["count"] + 1) for site in prof["sites"]]
        with mock.patch.object(s, "get_profile", lambda name: prof):
            f2 = s.FleetManager(db_path=self.tmp / "live_airport.db", profile="airport")
        self.assertEqual(len(f2.pods), len(f.pods) + len(prof["sites"]))
        self.assertEqual((f2.pods[pid]["status"], f2.pods[pid]["guest_name"]), ("occupied", "T"))
        self.assertEqual(f2.pairing_info(pid)["token"], token)

    # ---- 9. one DB transaction per tick ----------------------------------------------
    def test_a_tick_saves_every_pod_in_one_connection(self):
        f = s.FleetManager(db_path=self.tmp / "batch.db", profile="airport", time_scale=60.0)
        f.step_fleet(1.0)
        opened = []
        real = f._connect_db
        f._connect_db = lambda: opened.append(1) or real()
        f.step_fleet(1.0)   # at x60 every occupied pod's countdown changes this tick
        self.assertLessEqual(len(opened), 3, f"{len(opened)} connections in one tick")
        mins = {k: r["mins_to_boarding"] for k, r in f.pods.items() if r["status"] == "occupied"}
        f2 = s.FleetManager(db_path=self.tmp / "batch.db", profile="airport")
        self.assertEqual({k: f2.pods[k]["mins_to_boarding"] for k in mins}, mins, "the batch reached the DB")

    # ---- 10. one clock: --time-scale applies everywhere --------------------------------
    @staticmethod
    def clock_min(hhmm):
        h, m = map(int, hhmm.split(":"))
        return h * 60 + m

    def assertClockNear(self, hhmm, wall_ts, tol_min=1):
        lt = s._lt(wall_ts)
        d = (self.clock_min(hhmm) - (lt.tm_hour * 60 + lt.tm_min)) % 1440
        self.assertLessEqual(min(d, 1440 - d), tol_min, f"{hhmm} vs {time.strftime('%H:%M', lt)}")

    def test_boarding_time_defaults_to_when_the_countdown_ends(self):
        f = self.fleet()
        pid = self.free_pod(f)
        f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "guest_name": "T", "mins_to_boarding": 150, "by": "staff"})
        self.assertClockNear(f.pods[pid]["boarding_time"], time.time() + 150 * 60)

    def test_home_alarm_is_counted_on_the_scaled_clock(self):
        f = s.FleetManager(db_path=self.tmp / "home60.db", profile="home", time_scale=60.0)
        pid = self.free_pod(f)
        alarm = time.strftime("%H:%M", s._lt(time.time() + 7 * 60))   # 7 real minutes = 7 scaled hours
        ok, msg = f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "alarm_time": alarm, "by": "staff"})
        self.assertTrue(ok, msg)
        self.assertTrue(355 <= f.pods[pid]["mins_to_boarding"] <= 421, f.pods[pid]["mins_to_boarding"])

    def test_seeded_wake_times_follow_the_time_scale(self):
        f = s.FleetManager(db_path=self.tmp / "nap60.db", profile="corporate_nap", time_scale=60.0)
        occ = [r for r in f.pods.values() if r["status"] == "occupied"]
        self.assertTrue(occ)
        for r in occ:
            self.assertClockNear(r["boarding_time"], time.time() + r["mins_to_boarding"] * 60 / 60.0)

    def test_heart_rate_tracker_runs_on_the_scaled_clock(self):
        f, pid = self.live_sleeper(time_scale=60.0)
        seen = []
        for _ in range(25):   # 25 ticks at x60 = 1500 s of pod time, past the 1200 s bed-action cooldown
            self.push(f, pid, bpm=120)
            f.step_fleet(1.0)
            seen.append(f.pods[pid]["vitals"]["advisory"].split(" ")[0])
        self.assertEqual(seen[0], "HEAD_UP_8_DEG")
        self.assertIn("COOLDOWN_HOLD", seen)
        self.assertIn("HEAD_UP_8_DEG", seen[1:], "cooldown measured in pod time, not a fixed 4x clock")

    # ---- 11. deep-sleep bed lock and the AI head limit ---------------------------------
    def test_manual_bed_moves_are_refused_in_n3(self):
        f, pid = self.live_sleeper()
        token = f.pods[pid]["pair_token"]
        self.push(f, pid, stage_code="N3")
        f.step_fleet(1.0)
        h0 = f.pods[pid]["target_head_deg"]
        self.assertFalse(f.admin_action({"op": "set_angles", "pod_id": pid, "head": 20, "knee": 0})[0])
        self.assertFalse(f.app_action({"op": "set_angles", "pod_id": pid, "pair_token": token, "head": 20, "knee": 0})[0])
        self.assertFalse(f._execute_ai(f.pods[pid], pid, {"title": "t", "action": [{"op": "set_angles", "head": 20}]})[0])
        self.assertEqual(f.pods[pid]["target_head_deg"], h0)
        self.push(f, pid, stage_code="N2")
        f.step_fleet(1.0)
        self.assertTrue(f.app_action({"op": "set_angles", "pod_id": pid, "pair_token": token, "head": 20, "knee": 0})[0])

    def test_console_and_app_obey_the_same_deep_sleep_signals_as_the_ai(self):
        f, pid = self.live_sleeper()
        token = f.pods[pid]["pair_token"]
        self.push(f, pid, stage_code="N2")
        f.step_fleet(1.0)
        f.pods[pid]["vitals"]["latent"] = {"label": "deep_sleep"}   # only the latent says deep sleep
        self.assertFalse(f.admin_action({"op": "set_angles", "pod_id": pid, "head": 20, "knee": 0})[0])
        self.assertFalse(f.app_action({"op": "set_angles", "pod_id": pid, "pair_token": token, "head": 20, "knee": 0})[0])
        self.assertFalse(f._execute_ai(f.pods[pid], pid, {"title": "t", "action": [{"op": "set_angles", "head": 20}]})[0])

    def test_ai_never_raises_the_head_past_the_sleep_limit_while_in_bed(self):
        f, pid = self.live_sleeper()
        self.push(f, pid, stage_code="N2")
        f.step_fleet(1.0)
        ok, _ = f._execute_ai(f.pods[pid], pid, {"title": "t", "action": [{"op": "set_angles", "head": 26}]})
        self.assertTrue(ok)
        self.assertEqual(f.pods[pid]["target_head_deg"], s.SLEEP_HEAD_MAX_DEG)

    # ---- 12. ambient noise is not snoring --------------------------------------------
    def test_loud_room_is_not_snoring_and_missing_score_is_not_invented(self):
        f, pid = self.live_sleeper()
        body = {"pod_id": f"{pid}", "pair_token": f.pods[pid]["pair_token"], "noise_dba": 72, "stage_code": "N3"}
        self.assertTrue(f.ingest_zeep_payload(body)[0])
        h0 = f.pods[pid]["target_head_deg"]
        f.step_fleet(1.0)
        v = f.pods[pid]["vitals"]
        self.assertNotEqual(v["alert_level"], "warning")
        self.assertEqual(f.pods[pid]["target_head_deg"], h0, "no anti-snore move for a loud room")
        self.assertEqual((v["noise_dba"], v["snore_db"], v["sleep_score"]), (72.0, None, None))

    # ---- 13. one snoring threshold and one head target --------------------------------
    def test_snoring_threshold_and_head_target_are_single_constants(self):
        f, pid = self.live_sleeper()
        f.pods[pid]["welcome_done"] = True   # door closed: tonight's report is recording
        self.push(f, pid, snore_db=s.SNORE_DB - 1, stage_code="N3")
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["alert_cause"], "none")
        moves = []
        with mock.patch.object(s.sleep_report, "note_bed_move", moves.append, create=True):
            self.push(f, pid, snore_db=s.SNORE_DB, stage_code="N3")
            f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["alert_cause"], "snoring")
        self.assertEqual(f.pods[pid]["target_head_deg"], s.HOBE_TARGET_DEG)
        self.assertEqual(len(moves), 1, "the night report hears that the bed really moved")
        with mock.patch.object(s, "SNORE_DB", 50.0):
            self.push(f, pid, snore_db=52, stage_code="N1")
            f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["alert_cause"], "snoring", "the rule reads the constant")

    # ---- 14. docs describe the five profiles, not a fixed fleet -------------------------
    def test_docs_do_not_claim_a_fixed_100_pod_thai_fleet(self):
        self.assertNotIn("100", s.__doc__)
        for tool in s.ADMIN_TOOLS_SCHEMA:
            self.assertNotIn("100", tool["function"]["description"])
        self.assertNotIn("runtime_policy", Path(s.__file__).read_text(encoding="utf-8"))

    # ---- E2E 1. a live site never shows a simulated sleeper -----------------------------
    def test_live_site_shows_no_vitals_until_the_app_sends_any(self):
        f = s.FleetManager(db_path=self.tmp / "nodemo.db", profile="airport", demo=False)
        pid = self.free_pod(f)
        ok, msg = f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": "T", "flight_no": "TG910",
                                  "mins_to_boarding": 180, "by": "staff"})
        self.assertTrue(ok, msg)
        f.step_fleet(1.0)
        v = f.pods[pid]["vitals"]
        self.assertEqual(v["source_tag"], "ZEEP_WAITING")
        self.assertEqual((v["bpm"], v["spo2"], v["stage_code"], v["sleep_score"]), (None, None, None, None))
        self.assertFalse(v["sensor_contact"], "no strap reading: the bed must not move")
        self.assertEqual(v["alert_level"], "none", "grace period right after check-in")
        self.assertIn("ZEEP_WAITING", sleep_intelligence.NOT_LEARNED_SOURCES, "learning must not ingest it")
        f.pods[pid]["checkin_mono"] -= s.ZEEP_FEED_STALE_S + 1
        f.step_fleet(1.0)
        v = f.pods[pid]["vitals"]
        self.assertEqual((v["alert_level"], v["alert_cause"]), ("critical", "feed_lost"))
        self.assertTrue(self.push(f, pid)[0])
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["source_tag"], "ZEEP_LIVE")

    def test_live_site_smart_wake_waits_for_force_time_without_a_stage(self):
        f = s.FleetManager(db_path=self.tmp / "nodemo2.db", profile="airport", demo=False)
        pid = self.free_pod(f)
        f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": "T", "flight_no": "TG910",
                        "mins_to_boarding": 180, "by": "staff"})
        r = f.pods[pid]
        r["wake_phase"] = "window"
        r["boarding_at_s"] = f.ops_clock_s + (s.get_profile("airport")["wake"]["force_min"] + 5) * 60
        f.step_fleet(1.0)
        self.assertEqual(r["wake_phase"], "window", "a fake N1 must not trigger the light-sleep wake")

    def test_demo_site_still_simulates(self):
        f = s.FleetManager(db_path=self.tmp / "demo.db", profile="airport", demo=True)
        pid = next(k for k, r in f.pods.items() if r["status"] == "occupied")
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["vitals"]["source_tag"], "POD_SIM")

    # ---- E2E 2. the phone never receives the fleet ----------------------------------------
    def test_ingest_replies_never_carry_other_pods(self):
        f = self.fleet()
        a, b = [k for k, r in f.pods.items() if r["status"] == "available"][:2]
        for pid, name in ((a, "Guest Alpha"), (b, "Guest Bravo")):
            ok, msg = f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": name, "flight_no": "TG910",
                                      "mins_to_boarding": 180, "by": "staff"})
            self.assertTrue(ok, msg)
        port = self.serve(f)
        good = {"pod_id": a, "pair_token": f.pods[a]["pair_token"], "bpm": 60}
        bodies = [good, {**good, "pair_token": "guess"}, {"pod_id": a, "bpm": 60}, {"pod_id": "ZZZ-99", "bpm": 60},
                  {**good, "spo2": 500}, {**good, "controls": {"brightness": "x"}}, {}]
        others = [k for k in f.pods if k != a]
        for body in bodies:
            status, raw = self.http(port, "POST", "/api/zeep/ingest", body)
            text = raw.decode("utf-8")
            reply = json.loads(text)
            self.assertNotIn("state", reply, body)
            self.assertNotIn("Guest Bravo", text, body)
            self.assertNotIn("Guest Alpha", text, "not even the sender's own name is needed")
            leaked = [k for k in others if re.search(rf"\b{re.escape(k)}\b", text)]
            self.assertEqual(leaked, [], body)
        status, raw = self.http(port, "POST", "/api/zeep/ingest", good)
        reply = json.loads(raw)
        self.assertEqual((status, reply["ok"], reply["pod"]["pod_id"]), (200, True, a))

    # ---- E2E 3. the survey waits for the wake-up ------------------------------------------
    def test_survey_is_refused_while_asleep_and_accepted_after_waking(self):
        f, pid = self.live_sleeper(phase="sleep")
        token = f.pods[pid]["pair_token"]
        answers = {"q_sleep": 4, "q_refreshed": 4, "q_temp": "ok"}
        ok, msg = f.app_action({"op": "survey", "pod_id": pid, "pair_token": token, **answers})
        self.assertFalse(ok)
        self.assertIn("หลังตื่น", msg)
        self.assertFalse(f.pods[pid]["survey_done"])
        self.assertFalse(f._session(f.pods[pid])["saved"], "an early answer must not end the session")
        f.pods[pid]["wake_phase"], f.pods[pid]["survey_pending"] = "awake", True
        ok, msg = f.app_action({"op": "survey", "pod_id": pid, "pair_token": token, **answers})
        self.assertTrue(ok, msg)

    # ---- E2E 4. a feature the profile switched off is off on every channel -----------------
    def test_profile_feature_flags_refuse_controls_on_every_channel(self):
        for prof, keys in (("security_shift", ("aroma", "steam", "star")), ("corporate_nap", ("aroma",))):
            f, pid = self.live_sleeper(prof, phase="sleep")
            token = f.pods[pid]["pair_token"]
            c = f.pods[pid]["controls"]
            for key in keys:
                ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": token, "key": key, "value": True})
                self.assertFalse(ok, f"{prof} app {key}")
                self.assertIn("ไม่มีให้ใช้", msg)
                ok, _ = f._pod_control(f.pods[pid], pid, {"key": key, "value": True})   # AI / console path
                self.assertFalse(ok, f"{prof} direct {key}")
            self.assertEqual(c["aroma_until"], 0.0, prof)
            if "star" in keys:
                self.assertTrue(self.push(f, pid, controls={"star": True})[0])
                self.assertFalse(c["star"], "Bluetooth report is not mirrored either")
                self.assertIn("ไฟดาว", f.pods[pid]["note"])
        f, pid = self.live_sleeper("airport", phase="sleep")   # a profile that has them still works
        ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": f.pods[pid]["pair_token"],
                                "key": "star", "value": True})
        self.assertTrue(ok, msg)

    # ---- E2E 5. beauty clinic: the sensitive-treatment cabin holds on every channel ---------
    def test_sensitive_treatment_locks_ac_and_refuses_aroma_everywhere(self):
        f = s.FleetManager(db_path=self.tmp / "clinic.db", profile="beauty_clinic")
        pid = self.free_pod(f)
        ok, msg = f.admin_action({"op": "checkin", "flight_no": "TG910", "pod_id": pid, "guest_name": "T", "mins_to_boarding": 30,
                                  "treatment": "laser", "by": "staff"})
        self.assertTrue(ok, msg)
        token, c = f.pods[pid]["pair_token"], f.pods[pid]["controls"]
        self.assertTrue(f.pods[pid]["ac_locked"])
        self.assertEqual(c["ac_temp"], 22)
        for payload in ({"key": "ac_temp", "value": 23}, {"key": "ac", "value": True, "temp": 25}, {"key": "aroma", "value": True}):
            ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": token, **payload})
            self.assertFalse(ok, payload)
            ok, msg = f.admin_action({"op": "pod_control", "pod_id": pid, **payload})
            self.assertFalse(ok, payload)
        self.assertTrue(self.push(f, pid, controls={"ac_temp": 25})[0])
        self.assertEqual(c["ac_temp"], 22, "a Bluetooth change is not mirrored over the clinical set point")
        self.assertEqual(c["aroma_until"], 0.0)
        self.assertTrue(f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": token, "key": "star", "value": True})[0])

    # ---- E2E 6. dim warm light in a dark cabin, and refusals that name the control ---------
    def test_sleeper_can_turn_on_dim_warm_light_after_wind_down(self):
        f, pid = self.live_sleeper("airport", phase="winddown")
        r = f.pods[pid]
        r["winddown_t0"] = f.ops_clock_s - s.get_profile("airport")["winddown"]["minutes"] * 60 - 1
        f.step_fleet(1.0)
        self.assertEqual(r["wake_phase"], "sleep")
        self.assertLessEqual(r["controls"]["brightness"], 30, "lights-out leaves a dim setting")
        ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": r["pair_token"], "key": "warm", "value": True})
        self.assertTrue(ok, msg)

    def test_in_bed_refusal_names_the_refused_control(self):
        f, pid = self.live_sleeper("airport", phase="sleep")
        r = f.pods[pid]
        r["controls"].update(brightness=50, warm=False, ac=True)
        tok = r["pair_token"]
        ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": tok, "key": "warm", "value": True})
        self.assertFalse(ok)
        self.assertIn("ไฟวอร์ม", msg)
        self.assertNotIn("ปิดแอร์", msg)
        ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": tok, "key": "brightness", "value": 90})
        self.assertIn("90%", msg)
        ok, msg = f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": tok, "key": "ac", "value": False})
        self.assertIn("ปิดแอร์", msg)

    # ---- E2E 7. check-in refuses what it cannot honour instead of changing it silently -----
    def test_check_in_refuses_invalid_input_instead_of_clipping_or_inventing(self):
        cases = (("corporate_nap", {"mins_to_boarding": 180}, "ระยะเวลา"),
                 ("security_shift", {"mins_to_boarding": 60}, "ระยะเวลา"),
                 ("security_shift", {"mins_to_boarding": 2}, "ระยะเวลา"),
                 ("beauty_clinic", {"mins_to_boarding": 30, "treatment": "tattoo"}, "หัตถการ"),
                 ("beauty_clinic", {"mins_to_boarding": 30, "treatment": ["laser"]}, "หัตถการ"),
                 ("airport", {"mins_to_boarding": 180}, "เที่ยวบิน"),
                 ("airport", {"mins_to_boarding": "soon", "flight_no": "TG910"}, "mins_to_boarding"))
        for prof, extra, word in cases:
            f = self.fleet(f"ci_{prof}.db", prof)
            pid = self.free_pod(f)
            ok, msg = f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": "T", "by": "staff", **extra})
            self.assertFalse(ok, (prof, extra))
            self.assertIn(word, msg, (prof, extra))
            self.assertEqual(f.pods[pid]["status"], "available", "nothing changed")
        f = self.fleet("ci_ok.db", "security_shift")
        ok, msg = f.admin_action({"op": "checkin", "pod_id": self.free_pod(f), "mins_to_boarding": 25, "by": "staff"})
        self.assertTrue(ok, msg)

    def test_demo_bookings_are_always_valid_check_ins(self):
        for prof in ("airport", "corporate_nap", "security_shift", "beauty_clinic", "home"):
            f = self.fleet(f"sim_{prof}.db", prof)
            free = [k for k, r in f.pods.items() if r["status"] == "available"][:5]
            self.assertTrue(free, prof)
            for pid in free:
                ok, msg = f.admin_action(f._sim_booking(pid))
                self.assertTrue(ok, (prof, msg))

    # ---- E2E 9. bad input replies and pod id case -----------------------------------------
    def test_bad_input_reply_names_the_field_without_python_text(self):
        f, pid = self.live_sleeper("airport", phase="awake")
        port = self.serve(f)
        status, raw = self.http(port, "POST", "/api/fleet/action", {"op": "set_angles", "pod_id": pid, "head": "abc"})
        msg = json.loads(raw)["message"]
        self.assertEqual(status, 400)
        self.assertIn("head", msg)
        self.assertNotIn("could not convert", msg)
        status, raw = self.http(port, "POST", "/api/fleet/action", {"op": "pod_control", "pod_id": pid, "key": "brightness", "value": "x"})
        self.assertEqual(status, 400)
        self.assertIn("brightness", json.loads(raw)["message"])
        status, raw = self.http(port, "POST", "/api/fleet/action", raw=b"{not json")
        msg = json.loads(raw)["message"]
        self.assertEqual(status, 400)
        self.assertNotIn("Expecting", msg)

    def test_console_pod_id_is_not_case_sensitive(self):
        f = self.fleet()
        pid = self.free_pod(f)
        ok, msg = f.admin_action({"op": "checkin", "pod_id": f"  {pid.lower()} ", "guest_name": "T", "flight_no": "TG910",
                                  "mins_to_boarding": 180, "by": "staff"})
        self.assertTrue(ok, msg)
        self.assertEqual(f.pods[pid]["status"], "occupied")

    # ---- Owner A. who may wake from a view-only console is a profile flag -------------------
    def test_view_only_wake_follows_the_profile_flag(self):
        f, pid = self.live_sleeper("corporate_nap", phase="sleep")
        ok, msg = f.admin_action({"op": "boarding_wakeup", "pod_id": pid})
        self.assertFalse(ok, msg)
        self.assertNotEqual(f.pods[pid]["wake_phase"], "waking")
        self.assertFalse(f.admin_action({"op": "urgent_wake", "pod_id": pid})[0])
        self.assertTrue(f.admin_action({"op": "pod_control", "pod_id": pid, "key": "door", "value": "open"})[0],
                        "egress still allowed")
        self.assertFalse(s.get_profile("corporate_nap")["ui"]["staff_wake"])
        f, pid = self.live_sleeper("security_shift", phase="sleep")   # the shift supervisor recalls a guard
        self.assertTrue(f.admin_action({"op": "urgent_wake", "pod_id": pid})[0])
        f, pid = self.live_sleeper("security_shift", phase="sleep")
        self.assertTrue(f.admin_action({"op": "boarding_wakeup", "pod_id": pid})[0])
        f, pid = self.live_sleeper("airport", phase="sleep")          # full-control console unaffected
        self.assertTrue(f.admin_action({"op": "boarding_wakeup", "pod_id": pid})[0])

    # ---- Owner B. a door opened in wind-down closes at lights-out, not after ---------------
    def test_door_opened_in_wind_down_closes_at_lights_out_but_not_later(self):
        f, pid = self.live_sleeper("airport", phase="winddown")
        r = f.pods[pid]
        tok = r["pair_token"]
        self.assertTrue(f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": tok, "key": "door", "value": "open"})[0])
        self.assertIsNone(r["door_close_at"], "the person's choice cleared the check-in timer")
        r["winddown_t0"] = f.ops_clock_s - s.get_profile("airport")["winddown"]["minutes"] * 60 - 1
        f.step_fleet(1.0)
        self.assertEqual((r["wake_phase"], r["controls"]["door"]), ("sleep", "closed"))
        self.assertTrue(any("ปิดประตู" in e["message"] for e in f.audit_log if e["pod_id"] == pid))
        self.assertTrue(f.app_action({"op": "pod_control", "pod_id": pid, "pair_token": tok, "key": "door", "value": "open"})[0])
        for _ in range(5):
            f.step_fleet(1.0)
        self.assertEqual(r["controls"]["door"], "open", "after lights-out the door is the person's choice")

    # ---- Owner C. privacy sites do not show bed angles of an occupied pod --------------------
    def test_privacy_consoles_do_not_show_bed_angles(self):
        for prof in ("corporate_nap", "security_shift"):
            f, pid = self.live_sleeper(prof, phase="sleep")
            self.push(f, pid, snore_db=66, stage_code="N3")
            f.step_fleet(1.0)
            self.assertGreater(f.pods[pid]["target_head_deg"], 0, "fixture: the snoring rule raised the head")
            snap = f.snapshot(selected_pod_id=pid)
            pod = next(p for p in snap["pods"] if p["pod_id"] == pid)
            for k in ("head_deg", "knee_deg", "target_head_deg", "target_knee_deg"):
                self.assertIsNone(pod[k], (prof, k))
            self.assertEqual(snap["selected_history"], [])
            self.assertNotIn("head_deg", f.build_pod_detail_tool(pid))
            free = next(p for p in snap["pods"] if p["status"] == "available")
            self.assertIsNotNone(free["head_deg"], "an empty pod's bed stays visible for housekeeping")
            view = f.app_view(pid)
            self.assertIsNotNone(view["head_deg"], "the sleeper's own app still sees the bed")
        f, pid = self.live_sleeper("airport", phase="sleep")
        pod = next(p for p in f.snapshot()["pods"] if p["pod_id"] == pid)
        self.assertIsNotNone(pod["head_deg"])

    # ---- E2E run 2, bug 1: privacy consoles never read a bed move in the log or a note --------
    def _ai_snore_then_wake(self, prof):
        f, pid = self.live_sleeper(prof, phase="sleep")
        tok = f.pods[pid]["pair_token"]
        ok, msg = f.app_action({"op": "ai_auto", "pod_id": pid, "pair_token": tok, "value": True})
        self.assertTrue(ok, msg)
        self.assertTrue(self.push(f, pid, snore_db=66, stage_code="REM")[0])   # REM: the bed rule lifts at once
        f.step_fleet(1.0)
        self.assertGreater(f.pods[pid]["target_head_deg"], 6.0, "fixture: the snoring rule raised the head")
        f._start_wake(f.pods[pid], pid, "test")
        texts = [json.dumps(f.snapshot(selected_pod_id=pid), ensure_ascii=False)]
        f.pods[pid]["wake_t0"] = f.ops_clock_s - f.pods[pid]["wake_ramp_min"] * 60 - 1
        f.step_fleet(1.0)
        self.assertEqual(f.pods[pid]["wake_phase"], "awake", "fixture: the wake ramp finished")
        texts.append(json.dumps(f.snapshot(selected_pod_id=pid), ensure_ascii=False))
        texts.append(" | ".join(e["message"] for e in f.audit_log))
        return " || ".join(texts)

    def test_privacy_sites_never_show_a_bed_move_in_any_console_text(self):
        for prof in ("corporate_nap", "security_shift"):
            text = self._ai_snore_then_wake(prof)
            for word in ("หัวเตียง", "ปรับเตียง", "ขยับเตียง"):   # the welcome speech's generic "bed from the app" is fine
                self.assertNotIn(word, text, prof)
            self.assertIsNone(re.search(r"\d+(\.\d+)?°(?!C)", text), prof)
            for op in ("urgent_wake", "boarding_wakeup"):   # the console's own reply to a wake command is console text too
                f = self.fleet(f"wake_{prof}_{op}.db", prof)
                pid = self.free_pod(f)
                self.assertTrue(f.admin_action({"op": "checkin", "pod_id": pid, "mins_to_boarding": 20, "by": "staff"})[0])
                ok, msg = f.admin_action({"op": op, "pod_id": pid})
                self.assertNotIn("เตียง", msg, (prof, op))
                if prof == "security_shift":
                    self.assertTrue(ok, ("fixture: security staff may wake", op, msg))
        text = self._ai_snore_then_wake("airport")
        self.assertIn("ยกหัวเตียง 10°", text, "the airport console still shows the bed move")
        self.assertIn("หัวเตียง 20°", text, "airport's wake angle")

    # ---- E2E run 2, bug 2: a GET pod id is not case-sensitive ---------------------------------
    def test_get_pod_id_is_normalised_on_every_get(self):
        f, pid = self.live_sleeper()
        port = self.serve(f)
        other = list(f.pods)[-1]
        status, raw = self.http(port, "GET", f"/api/fleet/state?pod=%20{other.lower()}%20")
        self.assertEqual((status, json.loads(raw)["selected_pod_id"]), (200, other))
        stay = f.pods[pid]["stay_id"]
        s.ANNOUNCE_DIR.mkdir(parents=True, exist_ok=True)
        (s.ANNOUNCE_DIR / f"{pid}_{stay}_welcome.mp3").write_bytes(b"ID3")
        self.assertEqual(self.http(port, "GET", f"/api/pod/announcement?pod={pid.lower()}&kind=welcome")[0], 200)
        self.assertEqual(self.http(port, "GET", f"/api/pod/pairing?pod={pid.lower()}")[0], 200)
        self.assertEqual(self.http(port, "GET", f"/api/ai/trace?pod={pid.lower()}")[0], 200)

    # ---- E2E run 2, bug 3: check-in refuses values it would otherwise mangle ------------------
    def test_checkin_refuses_odd_values_instead_of_mangling_them(self):
        f = self.fleet("ci.db", "corporate_nap")
        port = self.serve(f)
        pid = self.free_pod(f)
        base = {"op": "checkin", "pod_id": pid, "mins_to_boarding": 25, "by": "staff"}
        status, raw = self.http(port, "POST", "/api/fleet/action", {**base, "guest_name": {"a": 1}})
        self.assertEqual(status, 400)
        self.assertIn("guest_name", json.loads(raw)["message"])
        for bad, field in (({"mins_to_boarding": 25.9}, "mins_to_boarding"), ({"lang": "xx"}, "lang"),
                           ({"lang": 5}, "lang")):
            ok, msg = f.admin_action({**base, **bad})
            self.assertFalse(ok, bad)
            self.assertIn(field, msg)
        self.assertEqual(f.pods[pid]["status"], "available", "nothing was half-applied")
        ok, msg = f.admin_action({**base, "mins_to_boarding": 25.0, "lang": "en", "guest_name": "Ann"})
        self.assertTrue(ok, msg)
        self.assertEqual((f.pods[pid]["mins_to_boarding"], f.pods[pid]["lang"], f.pods[pid]["guest_name"]), (25, "en", "Ann"))

    # ---- E2E run 2, bugs 4 + 5: ingest malformed -> 400, refused by a rule -> 409; clear texts -------
    def test_ingest_malformed_is_400_and_implausible_is_409(self):
        f, pid = self.live_sleeper()
        port = self.serve(f)
        good = {"pod_id": pid, "pair_token": f.pods[pid]["pair_token"], "bpm": 60}
        for bad, field in (({"controls": [1]}, "controls"), ({"bpm": "abc"}, "bpm"),
                           ({"controls": {"brightness": "abc"}}, "controls.brightness"),
                           ({"controls": {"ac": "yes"}}, "controls.ac"), ({"controls": {"door": 1}}, "controls.door"),
                           ({"contact": "false"}, "contact")):
            status, raw = self.http(port, "POST", "/api/zeep/ingest", {**good, **bad})
            self.assertEqual(status, 400, bad)
            self.assertIn(field, json.loads(raw)["message"], bad)
        self.assertIsNone(f.pods[pid].get("zeep_override"), "a malformed packet changes nothing")
        status, raw = self.http(port, "POST", "/api/zeep/ingest", {**good, "spo2": 500})
        self.assertEqual(status, 409)
        self.assertIn("spo2", json.loads(raw)["message"])

    def test_error_texts_name_the_problem_not_internal_ranges(self):
        f, pid = self.live_sleeper("airport", phase="awake")
        port = self.serve(f)
        for path, body, field in (
                ("/api/fleet/action", {"op": "pod_control", "pod_id": pid, "key": "brightness", "value": "nan"}, "brightness"),
                ("/api/zeep/ingest", {"pod_id": pid, "pair_token": f.pods[pid]["pair_token"],
                                      "controls": {"brightness": "nan"}}, "controls.brightness"),
                ("/api/zeep/ingest", {"pod_id": pid, "pair_token": f.pods[pid]["pair_token"], "bpm": "inf"}, "bpm")):
            status, raw = self.http(port, "POST", path, body)
            msg = json.loads(raw)["message"]
            self.assertEqual(status, 400, body)
            self.assertIn(f"{field} ต้องเป็นตัวเลข", msg)
            self.assertNotIn("1000000", msg)
        ok, msg = f.admin_action({"pod_id": pid})
        self.assertFalse(ok)
        self.assertIn("op", msg)
        ok, msg = f.app_action({"pod_id": pid, "pair_token": f.pods[pid]["pair_token"]})
        self.assertFalse(ok)
        self.assertIn("op", msg)


if __name__ == "__main__":
    unittest.main()
