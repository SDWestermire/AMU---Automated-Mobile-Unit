#!/usr/bin/env python3
"""Self-test for fleet_time_manager / ftm_shadow / beacon_tx.  Run: python3 ftm_selftest.py"""
import json, os, random, shutil, tempfile, unittest
from fleet_time_manager import *
from fleet_time_manager import R_MAC, R_REPLAY, R_FN, R_FORMAT, R_LEN
from beacon_tx import BeaconScheduler, make_serial_sender
from ftm_shadow import FtmShadow
from slot_attribution import SlotAttribution

KEY = bytes.fromhex("00112233445566778899aabbccddeeff")

class Clock:
    def __init__(self, t=1000.0): self.t = t
    def __call__(self): return self.t

def bcn(fn, ep=1, fl=14000, key=KEY, off_ms=4250):
    p = {"v": 1, "ep": ep, "fn": fn, "ft": fn * fl + off_ms, "fl": fl, "sm": 1}
    if key: p["m"] = bcn_mac(key, p)
    return p

def rcv(p, seq=1, rssi=-40, snr=7):
    wire = json.dumps({"type": "BCN", "node_id": "BASE_1001", "seq": seq, "p": p}, separators=(",", ":"))
    return "+RCV=1001,%d,%s,%d,%d" % (len(wire.encode()), wire, rssi, snr)

def feed(f, clock, n, start_fn=100, gap=14.0, delay=0.7, **kw):
    for i in range(n):
        fn = start_fn + i
        clock.t += gap
        f.on_beacon(bcn(fn, **kw), clock.t + delay, 0.7)

class FtmTests(unittest.TestCase):
    def mk(self, **cfg):
        c = Clock(); fc = FtmConfig().update(cfg)
        return FleetTimeManager(fc, key=KEY, mono=c), c

    def test_state_path_and_holdover(self):
        f, c = self.mk()
        self.assertEqual(f.state, UNSYNCED)
        feed(f, c, 3); self.assertEqual(f.state, SYNCING)
        feed(f, c, 1, start_fn=103); self.assertEqual(f.state, SYNCED)
        self.assertIsNotNone(f.fleet_time())
        c.t += 50; f.tick(); self.assertEqual(f.state, HOLDOVER)
        self.assertTrue(f.would_permit_tx())
        c.t += 1800; f.tick(); self.assertEqual(f.state, UNSYNCED)
        self.assertFalse(f.would_permit_tx()); self.assertIsNone(f.fleet_time())

    def test_shadow_never_gates_active_does(self):
        f, c = self.mk()
        self.assertEqual(f.cfg.mode, "shadow")
        self.assertTrue(f.tx_permitted()); self.assertFalse(f.would_permit_tx())
        f.cfg.mode = "active"; self.assertFalse(f.tx_permitted())

    def test_reject_reasons(self):
        f, c = self.mk()
        bad = bcn(100); bad["m"] = "0" * 16
        self.assertEqual(f.on_beacon(bad, c.t, .7), R_MAC)
        p = bcn(100); p["fn"] = 99; p["m"] = bcn_mac(KEY, p)
        self.assertEqual(f.on_beacon(p, c.t, .7), R_FN)
        self.assertEqual(f.on_beacon({"v": 2}, c.t, .7), R_FORMAT)
        self.assertEqual(f.on_beacon(bcn(100), c.t, .7), ACCEPTED)
        self.assertEqual(f.on_beacon(bcn(99), c.t, .7), R_REPLAY)
        self.assertEqual(f.rejects[R_MAC], 1)

    def test_epoch_change_reacquires(self):
        f, c = self.mk()
        feed(f, c, 5); self.assertEqual(f.state, SYNCED)
        feed(f, c, 1, start_fn=5, ep=2); self.assertEqual(f.state, SYNCING)

    def test_forward_step_reacquires(self):
        f, c = self.mk()
        feed(f, c, 5); self.assertEqual(f.state, SYNCED)
        for i in range(3):   # base clock jumped +5 s relative to what we held
            c.t += 14
            p = bcn(105 + i); p["ft"] += 5000; p["m"] = bcn_mac(KEY, p)
            f.on_beacon(p, c.t + 0.7, 0.7)
        self.assertEqual(f.state, SYNCING)

    def test_late_samples_do_not_pull_offset_down(self):
        f, c = self.mk()
        feed(f, c, 5, delay=0.05)
        before = f.offset
        feed(f, c, 3, start_fn=105, delay=0.9)       # heavily delayed receptions
        self.assertGreaterEqual(f.offset, before - 0.01)

    def test_parse_rcv_with_commas_and_ingest(self):
        p = bcn(200)
        line = rcv(p)
        r = parse_rcv(line); self.assertEqual(r["rssi"], -40); self.assertEqual(r["declared_len"], r["len"])
        f, c = self.mk()
        self.assertEqual(f.ingest_rcv_line(line, c.t), ACCEPTED)
        self.assertEqual(f.ingest_rcv_line('+RCV=1,5,hello,-30,7', c.t), "NOT_JSON")
        self.assertEqual(f.ingest_rcv_line('+OK', c.t), "NOT_RCV")
        self.assertEqual(f.ingest_rcv_line(line.replace(",%d," % r["declared_len"], ",9,", 1), c.t), R_LEN)

    def test_beacon_size_under_limits(self):
        b = BeaconScheduler({"key_hex": KEY.hex()}, lambda t: True, state_dir=tempfile.mkdtemp(), log_dir=tempfile.mkdtemp(), out=lambda *a: None)
        _, wire = b.build(1778000000000)
        b.close()
        self.assertLess(len(wire.encode()), 160)

class BeaconTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.sent = []; self.made = []
        self.wall = Clock(1_780_000_000.0 - (1_780_000_000.0 % 14.0))   # frame boundary
        self.mono = Clock(500.0)
    def tearDown(self):
        for b in self.made: b.close()
        shutil.rmtree(self.d, ignore_errors=True)
    def mk(self, **p):
        b = BeaconScheduler(dict({"key_hex": KEY.hex()}, **p), lambda t: self.sent.append(t) or True,
                            wall=self.wall, mono=self.mono, state_dir=self.d, log_dir=self.d, out=lambda *a: None)
        self.made.append(b)
        return b

    def test_fires_once_per_frame_at_offset(self):
        b = self.mk()
        fired = []
        for i in range(0, 14 * 5 * 50):          # 5 frames @ 20 ms
            self.mono.t += 0.02
            if b.tick(): fired.append(self.mono.t - 500.0)
        self.assertEqual(len(fired), 5)
        for t in fired: self.assertAlmostEqual((t % 14.0), 4.25, delta=0.03)
        self.assertEqual(b.counters["sent"], 5)

    def test_late_frame_skipped(self):
        b = self.mk()
        self.mono.t += 6.0                       # first look is 1.75 s after the offset
        self.assertIsNone(b.tick()); self.assertEqual(b.counters["skipped_late"], 1)

    def test_epoch_persists_and_increments(self):
        a = self.mk(); b = self.mk()
        self.assertEqual((a.epoch, b.epoch), (1, 2))

    def test_serial_sender_is_write_only(self):
        class S:
            def __init__(s): s.buf = b""
            def write(s, d): s.buf += d; return len(d)
        s = S(); self.assertTrue(make_serial_sender(s, 0)("{\"a\":1}"))
        self.assertEqual(s.buf, b"AT+SEND=0,7,{\"a\":1}\r\n")

class EndToEnd(unittest.TestCase):
    """Base -> lossy/jittery link -> AMU shadow. AMU wall clock is skewed vs base."""
    def run_sim(self, loss, wall_skew, seed=1, hours=1.0):
        rnd = random.Random(seed); d = tempfile.mkdtemp()
        true = [1_780_000_000.0]                       # true time (s)
        base_mono0 = 7000.0; amu_mono0 = 123.0
        base_mono = lambda: base_mono0 + (true[0] - 1_780_000_000.0)
        amu_mono = lambda: amu_mono0 + (true[0] - 1_780_000_000.0) * (1 + 30e-6)
        amu_wall = lambda: true[0] + wall_skew
        sent = []
        base = BeaconScheduler({"key_hex": KEY.hex()}, lambda t: sent.append(t) or True,
                               wall=lambda: true[0], mono=base_mono, state_dir=d, log_dir=d, out=lambda *a: None)
        cfg = {"fleet_time": {"key_hex": KEY.hex(), "status_interval_s": 1e9},
               "radio_timing": {"superframe_s": 14.0, "node_slots": {"2": {"windows": [
                   {"name": "A", "start_s": 1.375, "duration_s": 1.25}, {"name": "B", "start_s": 6.875, "duration_s": 1.25}]}}},
               "log_directory": d}
        shadow = FtmShadow(cfg, 2, wall_clock=amu_wall, mono=amu_mono, log_dir=d, out=lambda *a: None)
        deltas = []
        end = true[0] + hours * 3600
        while true[0] < end:
            true[0] += 0.02
            n0 = len(sent)
            base.tick()
            if len(sent) > n0 and rnd.random() > loss:          # beacon survives the link
                line_true = true[0]
                delay = 0.75 + rnd.uniform(0.0, 0.7)             # airtime(~0.73) + RX read delay
                pending = (line_true + delay, sent[-1])
                shadow._pending = getattr(shadow, "_pending", []) + [pending]
            for item in list(getattr(shadow, "_pending", [])):
                if true[0] >= item[0]:
                    shadow._pending.remove(item)
                    wire = item[1]
                    line = "+RCV=1001,%d,%s,-40,7" % (len(wire.encode()), wire)
                    shadow.on_rx_line(line, amu_mono())
            shadow.tick()
            f = shadow.fleet_clock()
            if f is not None and true[0] > 1_780_000_000.0 + 900: deltas.append(f - true[0])
        base.close(); shadow.close()
        shutil.rmtree(d, ignore_errors=True)
        return shadow, deltas

    def test_sync_accuracy_at_45pct_loss_with_skewed_amu_wall_clock(self):
        shadow, deltas = self.run_sim(loss=0.45, wall_skew=0.8)
        self.assertEqual(shadow.ftm.state, SYNCED)
        err = sorted(abs(x) for x in deltas)
        print("\n  45%% loss: fleet-vs-true |err| p50=%.0f ms p99=%.0f ms max=%.0f ms; rejected=%s"
              % (err[len(err)//2]*1e3, err[int(len(err)*.99)]*1e3, err[-1]*1e3, shadow.ftm.rejects))
        self.assertLess(err[int(len(err) * .99)], 0.25)           # inside tx_error_max
        self.assertEqual(sum(shadow.ftm.rejects.values()), 0)

    def test_shadow_detects_skewed_wall_clock(self):
        shadow, _ = self.run_sim(loss=0.0, wall_skew=0.8, hours=0.2)
        # note_tx() compares fleet vs wall: delta should reveal the 0.8 s skew
        for _ in range(20): shadow.note_tx("STATE")
        s = shadow.status()
        print("  skewed wall clock: reported median delta_vs_wall = %+.3f s (injected -0.800 s)" % s["delta_median_s"])
        self.assertAlmostEqual(s["delta_median_s"], -0.8, delta=0.15)

class AttributionTests(unittest.TestCase):
    CFG = {"superframe_s": 14.0, "node_slots": {
        "1": {"enabled": True, "windows": [{"name": "A", "start_s": 0.0, "duration_s": 1.25}, {"name": "B", "start_s": 5.5, "duration_s": 1.25}]},
        "2": {"enabled": True, "windows": [{"name": "A", "start_s": 1.375, "duration_s": 1.25}, {"name": "B", "start_s": 6.875, "duration_s": 1.25}]},
        "3": {"enabled": True, "windows": [{"name": "A", "start_s": 2.75, "duration_s": 1.25}, {"name": "B", "start_s": 8.25, "duration_s": 1.25}]},
        "4": {"enabled": False, "windows": [{"name": "A", "start_s": 4.125, "duration_s": 1.25}, {"name": "B", "start_s": 9.625, "duration_s": 1.25}]}}}
    def test_soak_arrival_phases_map_to_owner(self):
        a = SlotAttribution(self.CFG)
        base = 1_780_000_000.0 - (1_780_000_000.0 % 14.0)
        # arrival phases measured in the 08 Nov soak: N1 0.57/6.12, N2 1.95/7.50, N3 3.32/8.87
        for phase, node in ((0.57, "1"), (6.12, "1"), (1.95, "2"), (7.5, "2"), (3.32, "3"), (8.87, "3"), (4.7, "4")):
            self.assertEqual(a.describe(base + phase)["node"], node, phase)
        self.assertEqual(a.describe(base + 12.0)["node"], "?")
        self.assertEqual(a.describe(base + 12.0)["slot"], "OUTSIDE")
        self.assertFalse(a.describe(base + 4.7)["slot_enabled"])

if __name__ == "__main__":
    unittest.main(verbosity=1)
