#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
File: fleet_time_manager.py
Version: 1.1.0 SHADOW
Date: 08 Nov 2026
Doc: NAPI-V7-COMMS-001 Draft 1.1 (Sections 5-7)

Fleet Time Manager (FTM). Pure logic, no I/O, injected time source.
FleetTime = monotonic() + fleet_offset. The OS clock is never modified.

SHADOW MODE (cfg.mode == "shadow", the default in this version)
  * The FTM runs, validates beacons, keeps state and logs everything.
  * It NEVER gates transmission: tx_permitted() always returns True.
  * would_permit_tx() returns what the gate WOULD have decided, for comparison.
  * Nothing here talks to the radio or changes AMU/base scheduling.
Set cfg.mode = "active" only in Sprint 4 (fleet-time scheduling).
"""
import hashlib
import hmac
import json
import math
import time
from collections import Counter, deque

UNSYNCED, SYNCING, SYNCED, HOLDOVER = "UNSYNCED", "SYNCING", "SYNCED", "HOLDOVER"

ACCEPTED = "ACCEPTED"
R_FORMAT, R_FN, R_MAC, R_REPLAY, R_LEN = (
    "BAD_FORMAT", "BAD_FN", "BAD_MAC", "REPLAY", "LEN_MISMATCH")


class FtmConfig:
    mode = "shadow"         # "shadow" (advisory only) | "active" (gates TX)
    n_min = 4               # valid beacons needed to leave SYNCING
    window_s = 120.0        # SYNCING sample window
    jitter_max_s = 1.0      # worst-case RX delay; sample spread / outlier bound
    filter_n = 8            # max-filter depth in SYNCED/HOLDOVER
    decay_s = 0.001         # max downward offset move per beacon (drift tracking)
    hold_enter_s = 42.0     # BCN age (3 frames) -> HOLDOVER
    hold_max_s = 1800.0     # BCN age -> UNSYNCED (TX would be inhibited)
    acq_timeout_s = 112.0   # SYNCING with no valid BCN -> UNSYNCED
    drift_ppm = 50.0        # assumed worst-case crystal drift
    base_err_s = 0.10       # error floor right after a sync
    tx_error_max_s = 0.25   # est_error above this -> TX would be inhibited
    uart_latency_s = 0.0    # RX-path latency constant; calibrate from shadow logs
    step_streak = 3         # consecutive large disagreements -> re-acquire

    def update(self, values):
        """Apply a dict of overrides (e.g. from YAML). Unknown keys are ignored."""
        for key, value in (values or {}).items():
            if key.startswith("_") or not hasattr(self, key) or callable(getattr(self, key)):
                continue
            current = getattr(self, key)
            setattr(self, key, type(current)(value))
        return self


def bcn_mac(key, p):
    """First 8 bytes (16 hex chars) of HMAC-SHA256 over v|ep|fn|ft|fl|sm."""
    msg = "%s|%s|%s|%s|%s|%s" % (p["v"], p["ep"], p["fn"], p["ft"], p["fl"], p["sm"])
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def lora_airtime_s(payload_bytes, sf=9, bw_hz=125000, cr=1, preamble=12,
                   crc=True, explicit_header=True):
    """Semtech LoRa time-on-air estimate. Defaults are RYLR998 module defaults
    (AT+PARAMETER=9,7,1,12). Read the real values back with AT+PARAMETER? and
    pass them in; verify against measured RX timing (see calibration notes)."""
    tsym = (2 ** sf) / float(bw_hz)
    de = 1 if tsym > 0.016 else 0
    ih = 0 if explicit_header else 1
    num = 8 * payload_bytes - 4 * sf + 28 + (16 if crc else 0) - 20 * ih
    symbols = 8 + max(math.ceil(num / (4.0 * (sf - 2 * de))) * (cr + 4), 0)
    return (preamble + 4.25) * tsym + symbols * tsym


def parse_rcv(line):
    """Parse '+RCV=<addr>,<len>,<data>,<rssi>,<snr>'; data may contain commas."""
    if not isinstance(line, str) or not line.startswith("+RCV="):
        return None
    try:
        addr_s, len_s, rest = line[5:].split(",", 2)
        data, rssi_s, snr_s = rest.rsplit(",", 2)
        return {"from": int(addr_s), "declared_len": int(len_s),
                "len": len(data.encode("utf-8")), "data": data,
                "rssi": int(rssi_s), "snr": int(snr_s)}
    except (ValueError, TypeError):
        return None


class FleetTimeManager:
    def __init__(self, cfg=None, key=b"", mono=time.monotonic,
                 require_mac=True, radio_params=None):
        self.cfg = cfg or FtmConfig()
        self.key = key
        self.mono = mono
        self.require_mac = require_mac
        self.radio = dict(radio_params or {})
        self.on_transition = None          # optional callback(old, new, reason, now)
        self.accepted = 0
        self.rejects = Counter()
        self.history = deque(maxlen=50)    # (mono, old, new, reason)
        self.last_bcn = {}
        self.state = UNSYNCED
        self.state_since = self.mono()
        self._reset("INIT")

    # ---- state plumbing ---------------------------------------------------
    def _set_state(self, new, reason, now=None):
        if new == self.state:
            return
        now = self.mono() if now is None else now
        old, self.state, self.state_since = self.state, new, now
        self.history.append((now, old, new, reason))
        if self.on_transition is not None:
            try:
                self.on_transition(old, new, reason, now)
            except Exception as error:      # shadow code must never break the host
                print("[FTM WARN] on_transition failed: %s" % error)

    def _reset(self, reason):
        self.offset, self.epoch, self.last_fn = None, None, None
        self.samples = deque(maxlen=64)
        self.last_good = None
        self.big_streak = 0
        self._set_state(UNSYNCED, reason)

    def _reset_keep_epoch(self, reason):
        epoch = self.epoch
        self._reset(reason)
        self.epoch = epoch

    # ---- beacon validation ------------------------------------------------
    def _validate(self, p):
        """Return None if valid, else a reject-reason string."""
        try:
            if p["v"] != 1 or p["fl"] <= 0:
                return R_FORMAT
            if p["ft"] // p["fl"] != p["fn"]:
                return R_FN
            if self.require_mac and not hmac.compare_digest(bcn_mac(self.key, p), str(p["m"])):
                return R_MAC
            if self.epoch == p["ep"] and self.last_fn is not None and p["fn"] < self.last_fn:
                return R_REPLAY
        except (KeyError, TypeError, ValueError):
            return R_FORMAT
        return None

    # ---- main entry: one received BCN payload -----------------------------
    def on_beacon(self, p, rx_mono, airtime_s):
        """p is the BCN 'p' dict. Returns ACCEPTED or a reject-reason string."""
        c = self.cfg
        reason = self._validate(p)
        if reason is not None:
            self.rejects[reason] += 1
            return reason
        self.accepted += 1
        if self.epoch is not None and p["ep"] != self.epoch:
            self._reset("EPOCH_CHANGE")
        self.epoch, self.last_fn, self.last_good = p["ep"], p["fn"], rx_mono
        # Delays only ever make rx_mono later, so every sample under-estimates
        # the true offset; the MAX of recent samples is the least-delayed one.
        sample = p["ft"] / 1000.0 - (rx_mono - airtime_s - c.uart_latency_s)
        self.samples.append((rx_mono, sample))
        self.last_bcn.update(sample=sample, rx_mono=rx_mono, airtime_s=airtime_s,
                             fn=p["fn"], ep=p["ep"], ft=p["ft"])
        if self.state == UNSYNCED:
            self._set_state(SYNCING, "FIRST_BCN", rx_mono)
        if self.state == SYNCING:
            recent = [s for t, s in self.samples if rx_mono - t <= c.window_s]
            if len(recent) >= c.n_min and max(recent) - min(recent) <= c.jitter_max_s:
                self.offset, self.big_streak = max(recent), 0
                self._set_state(SYNCED, "N_MIN_REACHED", rx_mono)
            return ACCEPTED
        # SYNCED or HOLDOVER. Samples are one-sided (delay only lowers them), so a
        # sample far ABOVE the offset means our offset is wrong, not that it was late.
        if sample - self.offset > c.jitter_max_s:
            self.big_streak += 1
            if self.big_streak >= c.step_streak or self.state == HOLDOVER:
                self.samples.clear()
                self.samples.append((rx_mono, sample))
                self.offset, self.big_streak = None, 0
                self._set_state(SYNCING, "OFFSET_STEP", rx_mono)
            return ACCEPTED
        self.big_streak = 0
        target = max(s for _, s in list(self.samples)[-c.filter_n:])
        self.offset = max(target, self.offset - c.decay_s)
        self._set_state(SYNCED, "BCN_REFRESH", rx_mono)
        return ACCEPTED

    def ingest_rcv_line(self, line, rx_mono):
        """Convenience for hosts: take a raw '+RCV=' line, ignore non-BCN traffic."""
        rcv = parse_rcv(line)
        if rcv is None:
            return "NOT_RCV"
        try:
            msg = json.loads(rcv["data"])
        except ValueError:
            return "NOT_JSON"
        if not isinstance(msg, dict) or msg.get("type") != "BCN":
            return "NOT_BCN"
        self.last_bcn.update(rssi=rcv["rssi"], snr=rcv["snr"], length=rcv["len"],
                             from_addr=rcv["from"])
        if rcv["len"] != rcv["declared_len"]:
            self.rejects[R_LEN] += 1
            return R_LEN
        p = msg.get("p")
        if not isinstance(p, dict):
            self.rejects[R_FORMAT] += 1
            return R_FORMAT
        return self.on_beacon(p, rx_mono, lora_airtime_s(rcv["len"], **self.radio))

    # ---- periodic tick (call every loop) ----------------------------------
    def tick(self):
        if self.last_good is None:
            return self.state
        now = self.mono()
        age, c = now - self.last_good, self.cfg
        if self.state == SYNCED and age > c.hold_enter_s:
            self._set_state(HOLDOVER, "BCN_AGE", now)
        if self.state == HOLDOVER and age > c.hold_max_s:
            self.offset = None
            self._reset_keep_epoch("HOLDOVER_EXPIRED")
        if self.state == SYNCING and age > c.acq_timeout_s:
            self._reset_keep_epoch("ACQ_TIMEOUT")
        return self.state

    # ---- consumers --------------------------------------------------------
    def fleet_time(self, now=None):
        if self.offset is None or self.state not in (SYNCED, HOLDOVER):
            return None
        return (self.mono() if now is None else now) + self.offset

    def est_error(self):
        if self.offset is None or self.last_good is None:
            return float("inf")
        return self.cfg.base_err_s + (self.mono() - self.last_good) * self.cfg.drift_ppm * 1e-6

    def would_permit_tx(self):
        """What the TX gate WOULD decide. Always real, in both modes."""
        return self.state == SYNCED or (
            self.state == HOLDOVER and self.est_error() <= self.cfg.tx_error_max_s)

    def tx_permitted(self):
        """The gate hosts should call. SHADOW: always True (advisory only)."""
        if self.cfg.mode != "active":
            return True
        return self.would_permit_tx()

    def next_window(self, frame_len_s, window_start_s, window_len_s, airtime_s):
        """Monotonic time to start TX in the next usable window (TX centred in window)."""
        ft = self.fleet_time()
        if ft is None:
            return None
        start_in = window_start_s + (window_len_s - airtime_s) / 2.0
        k = int(ft // frame_len_s)
        for f in (k, k + 1):
            t = f * frame_len_s + start_in
            if t - ft > 0.05:
                return self.mono() + (t - ft)
        return None

    def snapshot(self, now=None):
        now = self.mono() if now is None else now
        err = self.est_error()
        return {
            "mode": self.cfg.mode, "state": self.state, "epoch": self.epoch,
            "last_fn": self.last_fn, "offset_s": self.offset,
            "beacon_age_s": None if self.last_good is None else round(now - self.last_good, 3),
            "est_error_s": None if err == float("inf") else round(err, 4),
            "n_samples": len(self.samples), "accepted": self.accepted,
            "rejected": dict(self.rejects), "would_permit_tx": self.would_permit_tx(),
            "time_in_state_s": round(now - self.state_since, 3),
            "transitions": len(self.history),
            "rssi": self.last_bcn.get("rssi"), "snr": self.last_bcn.get("snr"),
        }
