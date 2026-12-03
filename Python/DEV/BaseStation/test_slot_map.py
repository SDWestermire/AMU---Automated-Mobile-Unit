#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: test_slot_map.py
# Version: 1.0.0 DEV
# Date: 16 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
#
# Run from the folder that holds slot_map.py and slot_map.yaml:
#     python3 test_slot_map.py
# Tests that exercise existing modules (amu_slot_timing, slot_attribution, bs_link,
# beacon_tx, fleet_time_manager) run when those files are importable from the same
# folder and are reported as skipped otherwise.

import copy
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import slot_map as S

MAP_PATH = os.path.join(HERE, "slot_map.yaml")

# Positions 1-4 exactly as deployed in slot_map_version 1 (AMU_0x_botcar_config.yaml).
V1_WINDOWS = {
    "1": [("A", 0.000, 1.25, "STATE"), ("B", 5.500, 1.25, "ATT")],
    "2": [("A", 1.375, 1.25, "STATE"), ("B", 6.875, 1.25, "ATT")],
    "3": [("A", 2.750, 1.25, "STATE"), ("B", 8.250, 1.25, "ATT")],
    "4": [("A", 4.125, 1.25, "STATE"), ("B", 9.625, 1.25, "ATT")],
}


def load():
    sm, _ = S.load_slot_map(MAP_PATH)
    return copy.deepcopy(sm)


def restamped(sm):
    """Return sm with a correct fingerprint (so tests isolate one fault at a time)."""
    sm = copy.deepcopy(sm)
    sm["fingerprint"] = S.fingerprint(sm)
    return sm


def legacy_amu_cfg(node, **overrides):
    """An AMU config as it exists today: the map is embedded and slot_map_version is 1."""
    node_slots = {}
    for n, wins in V1_WINDOWS.items():
        node_slots[n] = {"enabled": n == str(node),
                         "windows": [{"name": nm, "start_s": st, "duration_s": du,
                                      "default_message": msg} for nm, st, du, msg in wins]}
    rt = {"mode": "slotted", "slot_map_version": 1, "superframe_s": 14.0,
          "minimum_tx_budget_s": 1.0, "max_transmissions_per_window": 1,
          "strict_window_messages": True, "supervisory_policy": "reserved_not_transmitted",
          "message_selection_version": 2, "node_slots": node_slots,
          "base_station_window": {"start_s": 11.0, "duration_s": 2.0},
          "final_guard": {"start_s": 13.0, "duration_s": 1.0}}
    rt.update(overrides)
    return {"node": {"id": node}, "radio_timing": rt,
            "fleet_time": {"key_hex": "00112233445566778899aabbccddeeff", "radio": dict(S.DEFAULT_RADIO)}}


class TestShippedMap(unittest.TestCase):
    def test_validates_clean(self):
        errors, warnings = S.validate(load())
        self.assertEqual(errors, [])

    def test_fingerprint_is_stamped(self):
        sm = load()
        self.assertEqual(sm["fingerprint"], S.fingerprint(sm))

    def test_positions_1_to_4_unchanged_from_v1(self):
        sm = load()
        for node, wins in V1_WINDOWS.items():
            got = [(w["name"], w["start_s"], w["duration_s"], w["message"])
                   for w in sm["nodes"][node]["windows"]]
            self.assertEqual(got, wins, "AMU-%s window moved" % node)
        self.assertEqual(sm["base_window"], {"start_s": 11.0, "duration_s": 2.0})
        self.assertEqual(sm["final_guard"], {"start_s": 13.0, "duration_s": 1.0})
        self.assertEqual(sm["superframe_s"], 14.0)

    def test_nobody_but_the_base_transmits_while_the_beacon_is_on_air(self):
        sm = load()
        rt = S.to_radio_timing(sm)
        bw = rt["beacon_window"]
        step = 0.005
        t = bw["start_s"]
        while t < bw["start_s"] + bw["duration_s"]:
            for node, data in rt["node_slots"].items():
                for w in data["windows"]:
                    self.assertFalse(w["start_s"] <= t < w["start_s"] + w["duration_s"],
                                     "AMU-%s window %s is open at %.3f s" % (node, w["name"], t))
            t += step

    def test_beacon_fits_with_margin(self):
        sm = load()
        bw = sm["beacon_window"]
        air = S.lora_airtime_s(S.sample_beacon_bytes())
        end = bw["start_s"] + bw["tx_offset_s"] + air
        self.assertLess(end, bw["start_s"] + bw["duration_s"])
        self.assertGreater(bw["start_s"] + bw["duration_s"] - end, S.MIN_BEACON_MARGIN_S)

    def test_old_shadow_position_is_rejected(self):
        """The 4.25 s shadow placement (inside AMU-04 window A) must never validate."""
        sm = load()
        sm["beacon_window"] = {"start_s": 4.125, "duration_s": 1.0, "tx_offset_s": 0.125}
        errors, _ = S.validate(restamped(sm))
        self.assertTrue(any("BEACON COLLISION" in e for e in errors), errors)
        self.assertTrue(any("inside base_window" in e for e in errors), errors)


class TestValidator(unittest.TestCase):
    def errors(self, mutate):
        sm = load()
        mutate(sm)
        return S.validate(restamped(sm))[0]

    def test_overlap(self):
        e = self.errors(lambda s: s["nodes"]["2"]["windows"][0].update(start_s=1.0))
        self.assertTrue(any("OVERLAP" in x for x in e), e)

    def test_guard_time(self):
        e = self.errors(lambda s: s["nodes"]["2"]["windows"][0].update(start_s=1.30))
        self.assertTrue(any("GUARD" in x for x in e), e)

    def test_window_outside_superframe(self):
        e = self.errors(lambda s: s["nodes"]["4"]["windows"][1].update(start_s=13.5))
        self.assertTrue(any("outside" in x for x in e), e)

    def test_bad_message(self):
        e = self.errors(lambda s: s["nodes"]["1"]["windows"][0].update(message="HB"))
        self.assertTrue(any("message must be" in x for x in e), e)

    def test_beacon_too_late_in_window(self):
        e = self.errors(lambda s: s["beacon_window"].update(tx_offset_s=0.60))
        self.assertTrue(any("after beacon_window ends" in x for x in e), e)

    def test_changed_content_without_stamp(self):
        sm = load()
        sm["nodes"]["1"]["windows"][0]["duration_s"] = 1.2
        errors, _ = S.validate(sm)               # fingerprint left stale on purpose
        self.assertTrue(any("fingerprint" in x for x in errors), errors)

    def test_missing_beacon_window_is_an_error_for_v2(self):
        sm = load()
        del sm["beacon_window"]
        errors, _ = S.validate(restamped(sm))
        self.assertTrue(errors)

    def test_garbage_does_not_raise(self):
        for bad in ({}, {"version": "x"}, {"version": 2, "superframe_s": "a"}):
            errors, _ = S.validate(bad)
            self.assertTrue(errors)

    def test_version_bump_discipline(self):
        old = load()
        new = copy.deepcopy(old)
        new["guard_s"] = 0.1
        self.assertTrue(S.check_version_bump(old, new)[0])
        new["version"] = 3
        self.assertFalse(S.check_version_bump(old, new)[0])
        same = copy.deepcopy(old)
        same["version"] = 3
        self.assertTrue(S.check_version_bump(old, same)[1])


class TestApply(unittest.TestCase):
    def apply(self, cfg, role="amu", **kw):
        log = []
        S.apply_slot_map(cfg, role=role, path=MAP_PATH, log=log.append, **kw)
        return log

    def test_amu_gets_shared_geometry_and_keeps_unit_policy(self):
        cfg = legacy_amu_cfg(3)
        log = self.apply(cfg)
        rt = cfg["radio_timing"]
        self.assertEqual(rt["slot_map_version"], 2)
        self.assertEqual(rt["minimum_tx_budget_s"], 1.0)
        self.assertTrue(rt["strict_window_messages"])
        self.assertEqual(rt["node_slots"]["3"]["windows"][0],
                         {"name": "A", "start_s": 2.75, "duration_s": 1.25, "default_message": "STATE"})
        self.assertEqual(cfg["_slot_map"]["fingerprint"], load()["fingerprint"])
        drift = [l for l in log if "differs" in l]
        self.assertEqual(len(drift), 1, drift)            # only slot_map_version 1 -> 2
        self.assertIn("slot_map_version 1 -> 2", drift[0])

    def test_embedded_drift_is_reported(self):
        cfg = legacy_amu_cfg(2)
        cfg["radio_timing"]["node_slots"]["2"]["windows"][0]["start_s"] = 1.5
        cfg["radio_timing"]["superframe_s"] = 10.0
        log = "\n".join(self.apply(cfg))
        self.assertIn("superframe_s 10.0 -> 14.0", log)
        self.assertIn("node 2 window A start_s 1.5 -> 1.375", log)
        self.assertEqual(cfg["radio_timing"]["superframe_s"], 14.0)

    def test_stale_fleet_time_keys_are_reported_and_ignored(self):
        cfg = legacy_amu_cfg(1)
        cfg["fleet_time"].update(slot_map_version=1, frame_s=14.0, beacon_offset_s=4.25)
        log = "\n".join(self.apply(cfg, role="base"))
        self.assertIn("fleet_time.slot_map_version=1 is IGNORED", log)
        self.assertIn("fleet_time.beacon_offset_s=4.25 is IGNORED", log)
        params = S.beacon_params(cfg)
        self.assertEqual(params["beacon_offset_s"], 11.125)
        self.assertEqual(params["slot_map_version"], 2)
        self.assertEqual(params["frame_s"], 14.0)

    def test_active_nodes_only_changes_enabled_flags(self):
        cfg = legacy_amu_cfg(1)
        cfg["radio_timing"]["active_nodes"] = [1, 2]
        self.apply(cfg, role="base")
        flags = {n: d["enabled"] for n, d in cfg["radio_timing"]["node_slots"].items()}
        self.assertEqual(flags, {"1": True, "2": True, "3": False, "4": False})
        self.assertNotIn("active_nodes", cfg["radio_timing"])

    def test_default_enables_every_position(self):
        cfg = legacy_amu_cfg(1)
        self.apply(cfg, role="base")
        self.assertTrue(all(d["enabled"] for d in cfg["radio_timing"]["node_slots"].values()))

    def test_amu_not_in_map_is_refused(self):
        cfg = legacy_amu_cfg(1)
        cfg["node"]["id"] = 9
        with self.assertRaises(S.SlotMapError):
            self.apply(cfg)

    def test_missing_file_legacy_fallback_and_strict(self):
        cfg = legacy_amu_cfg(1)
        log = []
        cwd = os.getcwd()
        env = os.environ.pop(S.ENV_PATH, None)
        real_find = S.find_slot_map
        S.find_slot_map = lambda path=None: None
        try:
            S.apply_slot_map(cfg, role="amu", log=log.append)
            self.assertTrue(cfg["_slot_map"]["legacy"])
            self.assertTrue(any("EMBEDDED" in l for l in log), log)
            self.assertEqual(S.beacon_params(cfg).get("slot_map_version"), None)   # untouched legacy keys
            with self.assertRaises(S.SlotMapError):
                S.apply_slot_map(legacy_amu_cfg(1), role="amu", strict=True, log=log.append)
            with self.assertRaises(S.SlotMapError):                                 # nothing to fall back to
                S.apply_slot_map({"node": {"id": 1}}, role="amu", log=log.append)
        finally:
            S.find_slot_map = real_find
            if env:
                os.environ[S.ENV_PATH] = env
            os.chdir(cwd)

    def test_invalid_map_is_fatal(self):
        sm = load()
        sm["nodes"]["2"]["windows"][0]["start_s"] = 1.0
        bad = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
        import yaml
        yaml.safe_dump({"slot_map": restamped(sm)}, bad)
        bad.close()
        try:
            with self.assertRaises(S.SlotMapError):
                S.apply_slot_map(legacy_amu_cfg(1), role="amu", path=bad.name, log=lambda m: None)
        finally:
            os.unlink(bad.name)

    def test_airtime_matches_fleet_time_manager(self):
        try:
            import fleet_time_manager as ftm
        except ImportError:
            self.skipTest("fleet_time_manager not importable here")
        for size in (20, 91, 96, 138, 145, 160, 240):
            self.assertAlmostEqual(S.lora_airtime_s(size), ftm.lora_airtime_s(size), places=9)


class TestExistingConsumers(unittest.TestCase):
    """The merged radio_timing must satisfy the code that already reads it."""

    def merged(self, node=3, role="amu"):
        cfg = legacy_amu_cfg(node)
        S.apply_slot_map(cfg, role=role, path=MAP_PATH, log=lambda m: None)
        return cfg

    def test_slot_timing_policy(self):
        try:
            from amu_slot_timing import SlotTimingPolicy
        except ImportError:
            self.skipTest("amu_slot_timing not importable here")
        beacon_phase = 11.2
        for node in (1, 2, 3, 4):
            cfg = self.merged(node)
            policy = SlotTimingPolicy(cfg, node)            # strict mode validates every window
            self.assertEqual([w["name"] for w in policy.windows], ["A", "B"])
            for w in policy.windows:
                ok, why, _ = policy.authorization(1_800_000_000 // 14 * 14 + w["start_s"] + 0.05)
                self.assertTrue(ok, (node, w["name"], why))
            ok, why, _ = policy.authorization(1_800_000_000 // 14 * 14 + beacon_phase)
            self.assertFalse(ok)
            self.assertEqual(why, "OUTSIDE_OWNED_WINDOW")

    def test_slot_attribution(self):
        try:
            from slot_attribution import SlotAttribution
        except ImportError:
            self.skipTest("slot_attribution not importable here")
        attr = SlotAttribution(self.merged(1, "base")["radio_timing"])
        base = 1_800_000_000 // 14 * 14
        self.assertEqual(attr.owner_of(base + 3.0)[:2], ("3", "A"))
        self.assertEqual(attr.owner_of(base + 9.0)[:2], ("3", "B"))
        self.assertIsNone(attr.owner_of(base + 11.5))
        self.assertEqual(attr.describe(base + 11.5)["slot"], "OUTSIDE")

    def test_slotted_link_policy(self):
        try:
            from bs_link import SlottedLinkPolicy
        except ImportError:
            self.skipTest("bs_link not importable here")
        policy = SlottedLinkPolicy(self.merged(1, "base")["radio_timing"])
        self.assertTrue(all(policy.enabled(n) for n in (1, 2, 3, 4)))
        base = 1_800_000_000 // 14 * 14
        nxt = policy.next_window(3, base + 3.0)
        self.assertEqual((nxt["name"], nxt["in_s"]), ("A", 0.0))
        self.assertEqual(policy.missed_windows_since(3, base + 4.0, base + 14.0), 1)   # B3 at 8.25-9.5

    def test_beacon_scheduler_uses_the_base_window(self):
        try:
            from beacon_tx import BeaconScheduler
            from fleet_time_manager import bcn_mac
        except ImportError:
            self.skipTest("beacon_tx / fleet_time_manager not importable here")
        cfg = self.merged(1, "base")
        cfg["fleet_time"]["beacon_enabled"] = True
        params = S.beacon_params(cfg)
        sent = []
        clock = {"mono": 1000.0}
        frame0 = 1_800_000_000 // 14 * 14
        wall = lambda: frame0 + 9.0 + (clock["mono"] - 1000.0)       # frame phase 9.0 at start
        tmp = tempfile.mkdtemp()
        out = []
        sched = BeaconScheduler(params, lambda text: sent.append(text) or True,
                                wall=wall, mono=lambda: clock["mono"], state_dir=tmp,
                                log_dir=tmp, out=out.append)
        records = []
        for _ in range(int(30 / 0.02)):                                # 30 s of 20 ms ticks
            clock["mono"] += 0.02
            r = sched.tick()
            if r:
                records.append(r)
        sched.close()
        self.assertEqual(len(records), 2, records)
        import json
        for r, text in zip(records, sent):
            phase_ms = r["ft"] % 14000
            self.assertTrue(11125 <= phase_ms <= 11125 + 60, phase_ms)
            msg = json.loads(text)
            self.assertEqual(msg["p"]["sm"], 2)
            self.assertEqual(msg["p"]["fl"], 14000)
            self.assertLessEqual(len(text.encode()), 160)
            self.assertEqual(msg["p"]["m"], bcn_mac(bytes.fromhex(cfg["fleet_time"]["key_hex"]), msg["p"]))
            end = phase_ms / 1000.0 + S.lora_airtime_s(len(text.encode()))
            self.assertLess(end, 12.0)


class TestConfigChecker(unittest.TestCase):
    def write(self, folder, name, text):
        path = os.path.join(folder, name)
        with open(path, "w") as stream:
            stream.write(text)
        return path

    def cfg_text(self, node, key):
        node_block = "node:\n  id: %s\n" % node if node else ""
        return (node_block + "radio_timing:\n  mode: slotted\n  minimum_tx_budget_s: 1.0\n"
                "fleet_time:\n  key_hex: \"%s\"\n" % key)

    def run_cli(self, *paths):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            status = S._main(["--map", MAP_PATH, "--check-config"] + list(paths))
        return status, buf.getvalue()

    def test_consistent_fleet_passes(self):
        d = tempfile.mkdtemp()
        key = "00112233445566778899aabbccddeeff"
        paths = [self.write(d, "a1.yaml", self.cfg_text(1, key)), self.write(d, "a4.yaml", self.cfg_text(4, key)),
                 self.write(d, "base.yaml", self.cfg_text(None, key))]
        status, out = self.run_cli(*paths)
        self.assertEqual(status, 0, out)
        self.assertIn("OK: 3 configs agree", out)

    def test_angle_bracket_key_is_flagged(self):
        d = tempfile.mkdtemp()
        status, out = self.run_cli(self.write(d, "a1.yaml", self.cfg_text(1, "<00112233445566778899aabbccddeeff>")))
        self.assertEqual(status, 1)
        self.assertIn("angle brackets", out)

    def test_different_keys_are_flagged_without_printing_them(self):
        d = tempfile.mkdtemp()
        k1, k2 = "00112233445566778899aabbccddeeff", "ffeeddccbbaa99887766554433221100"
        status, out = self.run_cli(self.write(d, "a1.yaml", self.cfg_text(1, k1)),
                                   self.write(d, "base.yaml", self.cfg_text(None, k2)))
        self.assertEqual(status, 1)
        self.assertIn("2 different fleet keys", out)
        self.assertNotIn(k1, out)
        self.assertNotIn(k2, out)

    def test_budget_larger_than_window_is_flagged(self):
        d = tempfile.mkdtemp()
        text = self.cfg_text(1, "00112233445566778899aabbccddeeff").replace("1.0", "1.5")
        status, out = self.run_cli(self.write(d, "a1.yaml", text))
        self.assertEqual(status, 1)
        self.assertIn("could never transmit", out)


if __name__ == "__main__":
    unittest.main(verbosity=1)
