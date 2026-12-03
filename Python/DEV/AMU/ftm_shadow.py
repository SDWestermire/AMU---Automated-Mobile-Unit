#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
File: ftm_shadow.py
Version: 1.0.0 SHADOW (AMU side)
Date: 08 Nov 2026
Doc: NAPI-V7-COMMS-001 Draft 1.1

AMU-side shadow adapter around FleetTimeManager.
 * Receives raw '+RCV=' lines (from the transport hook), feeds the FTM.
 * Logs every beacon, state transition and periodic status (JSONL + console).
 * Records, for every actual AMU transmission, where it landed in WALL-clock slot
   phase (what main_amu.py uses today) versus FLEET-time slot phase.
 * NEVER blocks, gates or alters transmission. Every public method swallows its
   own exceptions so a shadow fault cannot take the AMU down.
"""
import json
import os
import statistics
import threading
import time
from collections import deque

from fleet_time_manager import (ACCEPTED, FleetTimeManager, FtmConfig)


class FtmShadow:
    def __init__(self, cfg, node_id, *, wall_clock=time.time, mono=time.monotonic,
                 log_dir=None, status_interval_s=30.0, out=print):
        ft_cfg = cfg.get("fleet_time") or {}
        self.enabled = bool(ft_cfg.get("enabled", True))
        self.node_id = str(node_id)
        self.wall, self.mono, self.out = wall_clock, mono, out
        self.status_interval_s = float(ft_cfg.get("status_interval_s", status_interval_s))
        key_hex = str(ft_cfg.get("key_hex") or "").strip()
        key = bytes.fromhex(key_hex) if key_hex else b""
        fc = FtmConfig().update(ft_cfg.get("params") or {})
        fc.mode = "shadow"                         # this adapter is shadow-only
        self.ftm = FleetTimeManager(fc, key=key, mono=mono, require_mac=bool(key),
                                    radio_params=ft_cfg.get("radio") or {})
        self.ftm.on_transition = self._on_transition
        if not key:
            self.out("[FTM SHADOW WARN] no fleet_time.key_hex configured: beacons NOT authenticated")

        timing = cfg.get("radio_timing") or {}
        self.superframe_s = float(timing.get("superframe_s", 14.0))
        node_cfg = (timing.get("node_slots") or {}).get(self.node_id) or {}
        self.windows = [(str(w.get("name", i)), float(w["start_s"]),
                         float(w["start_s"]) + float(w["duration_s"]))
                        for i, w in enumerate(node_cfg.get("windows") or [])]

        self.lock = threading.Lock()
        self.counters = {"bcn_lines": 0, "tx": 0, "tx_agree": 0, "tx_disagree": 0,
                         "tx_unsynced": 0, "tx_wall_in_window": 0, "tx_fleet_in_window": 0}
        self.deltas = deque(maxlen=200)            # fleet - wall, seconds
        self._next_status = self.mono() + self.status_interval_s
        self._fh = None
        if self.enabled:
            directory = log_dir or cfg.get("log_directory") or "./logs"
            try:
                os.makedirs(directory, exist_ok=True)
                stamp = time.strftime("%Y%m%d_%H%M%S")
                self._fh = open(os.path.join(
                    directory, "ftm_shadow_node%s_%s.jsonl" % (self.node_id, stamp)), "a")
            except OSError as error:
                self.out("[FTM SHADOW WARN] log file unavailable: %s" % error)
            self.out("[FTM SHADOW] enabled node=%s windows=%s superframe=%.3fs auth=%s"
                     % (self.node_id, ",".join("%s:%.3f-%.3f" % w for w in self.windows),
                        self.superframe_s, "HMAC" if key else "NONE"))

    # ---- logging ----------------------------------------------------------
    def _log(self, record):
        if self._fh is None:
            return
        record["t_wall"] = round(self.wall(), 3)
        record["t_mono"] = round(self.mono(), 3)
        try:
            self._fh.write(json.dumps(record, separators=(",", ":")) + "\n")
            self._fh.flush()
        except (OSError, ValueError):
            pass

    def _on_transition(self, old, new, reason, now):
        self.out("[FTM SHADOW STATE] %s -> %s (%s)" % (old, new, reason))
        self._log({"ev": "STATE", "old": old, "new": new, "reason": reason})

    # ---- inputs -----------------------------------------------------------
    def on_rx_line(self, line, rx_mono):
        """Transport hook: called with each raw '+RCV=' line and its read time."""
        if not self.enabled:
            return
        try:
            with self.lock:
                result = self.ftm.ingest_rcv_line(line, rx_mono)
                if result in ("NOT_RCV", "NOT_JSON", "NOT_BCN"):
                    return
                self.counters["bcn_lines"] += 1
                b = self.ftm.last_bcn
                self._log({"ev": "BCN", "result": result, "fn": b.get("fn"), "ep": b.get("ep"),
                           "ft": b.get("ft"), "len": b.get("length"),
                           "airtime_s": round(b.get("airtime_s", 0.0), 4),
                           "rssi": b.get("rssi"), "snr": b.get("snr"),
                           "sample": None if result != ACCEPTED else round(b.get("sample", 0.0), 4),
                           "state": self.ftm.state})
                if result != ACCEPTED:
                    self.out("[FTM SHADOW BCN REJECT] %s" % result)
        except Exception as error:
            self.out("[FTM SHADOW ERROR] on_rx_line: %s" % error)

    def poll(self, transport):
        """Call from the main loop (~10 ms). Reads the UART RX side promptly so
        beacon receive timestamps are accurate (see integration notes)."""
        if not self.enabled:
            return
        try:
            poll_rx = getattr(transport, "poll_rx", None)
            if callable(poll_rx):
                poll_rx()
        except Exception as error:
            self.out("[FTM SHADOW ERROR] poll: %s" % error)

    def tick(self):
        if not self.enabled:
            return
        try:
            with self.lock:
                self.ftm.tick()
            now = self.mono()
            if now >= self._next_status:
                self._status()
                while self._next_status <= now:
                    self._next_status += self.status_interval_s
        except Exception as error:
            self.out("[FTM SHADOW ERROR] tick: %s" % error)

    # ---- fleet clock for consumers ----------------------------------------
    def fleet_clock(self):
        """Fleet time in seconds, or None when not SYNCED/HOLDOVER. In Sprint 4 this
        replaces wall_clock in SlotTimingPolicy; today nothing consumes it."""
        return self.ftm.fleet_time()

    # ---- TX observation ---------------------------------------------------
    def _window_of(self, phase):
        for name, start, end in self.windows:
            if start <= phase < end:
                return name
        return None

    def note_tx(self, kind):
        """Record where an actual transmission starts in wall vs fleet phase."""
        if not self.enabled:
            return
        try:
            wall = self.wall()
            fleet = self.ftm.fleet_time()
            wall_phase = wall % self.superframe_s
            wall_win = self._window_of(wall_phase)
            rec = {"ev": "TX", "kind": kind, "wall_phase": round(wall_phase, 3),
                   "wall_window": wall_win}
            with self.lock:
                self.counters["tx"] += 1
                if wall_win is not None:
                    self.counters["tx_wall_in_window"] += 1
                if fleet is None:
                    self.counters["tx_unsynced"] += 1
                    rec["fleet"] = "NOT_SYNCED"
                else:
                    fleet_phase = fleet % self.superframe_s
                    fleet_win = self._window_of(fleet_phase)
                    delta = fleet - wall
                    self.deltas.append(delta)
                    if fleet_win is not None:
                        self.counters["tx_fleet_in_window"] += 1
                    if fleet_win == wall_win:
                        self.counters["tx_agree"] += 1
                    else:
                        self.counters["tx_disagree"] += 1
                    rec.update(fleet_phase=round(fleet_phase, 3), fleet_window=fleet_win,
                               delta_s=round(delta, 4),
                               would_permit=self.ftm.would_permit_tx())
            self._log(rec)
            if fleet is not None and rec.get("fleet_window") != wall_win:
                self.out("[FTM SHADOW TX DISAGREE] kind=%s wall_window=%s fleet_window=%s delta=%+.3fs"
                         % (kind, wall_win, rec.get("fleet_window"), rec.get("delta_s", 0.0)))
        except Exception as error:
            self.out("[FTM SHADOW ERROR] note_tx: %s" % error)

    def wrap_callbacks(self, callbacks):
        """Return a copy of the scheduler callbacks that records note_tx(kind) just
        before each transmission. Behaviour and return values are unchanged."""
        wrapped = {}
        for kind, callback in callbacks.items():
            def make(kind=kind, callback=callback):
                def call():
                    self.note_tx(kind)
                    return callback()
                # RadioTxCounters reads callback.__self__ to find the seq counter.
                call.__self__ = getattr(callback, "__self__", None)
                return call
            wrapped[kind] = make()
        return wrapped

    # ---- reporting --------------------------------------------------------
    def status(self):
        snap = self.ftm.snapshot()
        snap.update(self.counters)
        if self.deltas:
            snap["delta_vs_wall_s"] = round(self.deltas[-1], 4)
            snap["delta_median_s"] = round(statistics.median(self.deltas), 4)
            snap["delta_min_s"] = round(min(self.deltas), 4)
            snap["delta_max_s"] = round(max(self.deltas), 4)
        return snap

    def _status(self, final=False):
        s = self.status()
        self._log(dict(s, ev="STATUS_FINAL" if final else "STATUS"))
        self.out("[FTM SHADOW%s] node=%s state=%s epoch=%s fn=%s age=%ss est_err=%ss "
                 "delta_vs_wall=%ss bcn_ok=%s rej=%s tx=%s agree=%s disagree=%s unsynced=%s"
                 % ("_FINAL" if final else "", self.node_id, s["state"], s["epoch"],
                    s["last_fn"], s["beacon_age_s"], s["est_error_s"],
                    s.get("delta_median_s", "NA"), s["accepted"], s["rejected"],
                    s["tx"], s["tx_agree"], s["tx_disagree"], s["tx_unsynced"]))

    def close(self):
        """Close the log file. Safe to call more than once."""
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def final_summary(self):
        if not self.enabled:
            return
        try:
            self._status(final=True)
        except Exception as error:
            self.out("[FTM SHADOW ERROR] final_summary: %s" % error)
        self.close()
