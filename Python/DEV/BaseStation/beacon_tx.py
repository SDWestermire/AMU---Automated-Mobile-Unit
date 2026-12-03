#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
File: beacon_tx.py
Version: 1.0.0 SHADOW (Base Station side)
Date: 08 Nov 2026
Doc: NAPI-V7-COMMS-001 Draft 1.1 (Section 6)

Base Station beacon scheduler. Builds, authenticates and sends one BCN per
superframe at a fixed phase offset. Transport-agnostic: it calls send_fn(text).

SHADOW-MODE SCHEDULING
  The deployed slot map (radio_timing, 14 s frame) has no beacon slot. The AMU-04
  windows are reserved and silent (A 4.125-5.375 s, B 9.625-10.875 s), so the
  beacon goes at beacon_offset_s = 4.25 inside the reserved AMU-04 A window. No
  existing AMU window is touched. Final scheduling (beacon at 0.0 s) is Sprint 4.

TIME BASE
  Wall-anchored: fleet_ms = unix-ms at start + monotonic elapsed. This keeps frame
  boundaries aligned with the wall-clock superframe the AMUs use today, so shadow
  comparisons are meaningful, while being immune to later NTP steps.
  'ft' is stamped at the moment the command is written to the serial port.
"""
import json
import os
import threading
import time

from fleet_time_manager import bcn_mac

MAX_BYTES = 160     # hard guard; RYLR998 limit is 240 (+ERR=13), airtime budget is tighter


class BeaconScheduler:
    def __init__(self, params, send_fn, *, wall=time.time, mono=time.monotonic,
                 state_dir=".", log_dir=None, node_id="BASE_1001", out=print):
        p = params or {}
        self.send_fn, self.wall, self.mono, self.out = send_fn, wall, mono, out
        self.node_id = str(node_id)
        self.fl_ms = int(round(float(p.get("frame_s", 14.0)) * 1000))
        self.offset_ms = int(round(float(p.get("beacon_offset_s", 4.25)) * 1000))
        self.slot_map_version = int(p.get("slot_map_version", 1))
        self.late_limit_ms = int(round(float(p.get("late_limit_s", 0.30)) * 1000))
        key_hex = str(p.get("key_hex") or "").strip()
        self.key = bytes.fromhex(key_hex) if key_hex else b""
        if not self.key:
            self.out("[BEACON WARN] no fleet_time.key_hex: beacons are NOT authenticated")
        self.wall0, self.mono0 = self.wall(), self.mono()
        self.epoch = self._next_epoch(state_dir)
        self.seq = 0
        self.last_frame = None
        self.counters = {"sent": 0, "send_failed": 0, "skipped_late": 0, "oversize": 0}
        self._fh = None
        try:
            directory = log_dir or "./logs"
            os.makedirs(directory, exist_ok=True)
            self._fh = open(os.path.join(directory, "beacon_tx_%s.jsonl"
                            % time.strftime("%Y%m%d_%H%M%S")), "a")
        except OSError as error:
            self.out("[BEACON WARN] log file unavailable: %s" % error)
        self.out("[BEACON] epoch=%d frame=%.3fs offset=%.3fs slot_map=%d auth=%s"
                 % (self.epoch, self.fl_ms / 1000.0, self.offset_ms / 1000.0,
                    self.slot_map_version, "HMAC" if self.key else "NONE"))

    @staticmethod
    def _next_epoch(state_dir):
        """Increment and persist the time-base epoch each time the base starts."""
        path = os.path.join(state_dir, "ftm_epoch.json")
        epoch = 0
        try:
            with open(path) as fh:
                epoch = int(json.load(fh).get("epoch", 0))
        except (OSError, ValueError, AttributeError):
            pass
        epoch += 1
        try:
            with open(path, "w") as fh:
                json.dump({"epoch": epoch}, fh)
        except OSError:
            pass
        return epoch

    def fleet_ms(self, now_mono=None):
        now_mono = self.mono() if now_mono is None else now_mono
        return int(round((now_mono - self.mono0 + self.wall0) * 1000.0))

    def build(self, ft_ms):
        p = {"v": 1, "ep": self.epoch, "fn": ft_ms // self.fl_ms, "ft": ft_ms,
             "fl": self.fl_ms, "sm": self.slot_map_version}
        if self.key:
            p["m"] = bcn_mac(self.key, p)
        self.seq += 1
        wire = json.dumps({"type": "BCN", "node_id": self.node_id, "seq": self.seq, "p": p},
                          separators=(",", ":"))
        return p, wire

    def _log(self, record):
        if self._fh is None:
            return
        try:
            self._fh.write(json.dumps(record, separators=(",", ":")) + "\n")
            self._fh.flush()
        except (OSError, ValueError):
            pass

    def tick(self):
        """Call every ~20 ms. Returns the sent record, or None."""
        ft = self.fleet_ms()
        frame = ft // self.fl_ms
        if frame == self.last_frame:
            return None
        phase_ms = ft - frame * self.fl_ms
        if phase_ms < self.offset_ms:
            return None
        self.last_frame = frame
        late_ms = phase_ms - self.offset_ms
        if late_ms > self.late_limit_ms:
            self.counters["skipped_late"] += 1
            self._log({"ev": "SKIP_LATE", "fn": frame, "late_ms": late_ms})
            self.out("[BEACON] frame %d skipped, %d ms late" % (frame, late_ms))
            return None
        stamp = self.fleet_ms()                       # ft at the moment of writing
        p, wire = self.build(stamp)
        size = len(wire.encode("utf-8"))
        if size > MAX_BYTES:
            self.counters["oversize"] += 1
            self.out("[BEACON ERROR] %d bytes exceeds %d; not sent" % (size, MAX_BYTES))
            return None
        ok = False
        try:
            ok = bool(self.send_fn(wire))
        except Exception as error:
            self.out("[BEACON ERROR] send failed: %s" % error)
        self.counters["sent" if ok else "send_failed"] += 1
        record = {"ev": "TX", "ok": ok, "seq": self.seq, "ep": self.epoch, "fn": p["fn"],
                  "ft": p["ft"], "bytes": size, "late_ms": late_ms,
                  "t_wall": round(self.wall(), 3)}
        self._log(record)
        return record

    def close(self):
        """Close the log file. Safe to call more than once."""
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def run_forever(self, stop_event, period_s=0.02):
        """Thread body for the base station: python -c or threading.Thread(target=...)."""
        while not stop_event.is_set():
            try:
                self.tick()
            except Exception as error:
                self.out("[BEACON ERROR] tick: %s" % error)
            stop_event.wait(period_s)
        self._log({"ev": "FINAL", **self.counters})
        self.out("[BEACON_FINAL] epoch=%d %s" % (self.epoch, self.counters))
        self.close()


def make_serial_sender(ser, to_addr=0, lock=None):
    """Write-only AT+SEND (to_addr 0 = broadcast). The response line is left for the
    base's existing RX reader so there is never a second reader on the port.
    Pass the base's serial write lock if one exists."""
    def send(text):
        data = text.encode("utf-8")
        command = ("AT+SEND=%d,%d," % (to_addr, len(data))).encode("ascii") + data + b"\r\n"
        if lock is not None:
            lock.acquire()
        try:
            return ser.write(command) == len(command)
        finally:
            if lock is not None:
                lock.release()
    return send
