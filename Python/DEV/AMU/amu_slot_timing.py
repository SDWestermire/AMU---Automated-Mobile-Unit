#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: amu_slot_timing.py
# Version: 6.2.0.0 DEV - EXTRACTED FROM main_amu.py 6.1.6.1
# Date: 6 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Purpose: Config-driven shared-wall-clock superframe authorization gate.
# time.time() establishes a common phase across Raspberry Pi systems.
# time.monotonic() remains authoritative for transaction duration and QoS.
# Behavior is unchanged from main_amu.py 6.1.6.1.
# Open item (review F-01): nothing synchronizes the wall clock between AMUs.

import time
from amu_config import positive_seconds


class SlotTimingPolicy:

    def __init__(self, cfg, node_id, wall_clock=time.time,
                 monotonic_clock=time.monotonic):
        timing = cfg.get("radio_timing") or {}
        self.mode = str(timing.get("mode", "unslotted")).strip().lower()
        if self.mode not in ("slotted", "unslotted"):
            raise ValueError("radio_timing.mode must be slotted or unslotted")
        self.node_id = str(node_id)
        self.wall_clock = wall_clock
        self.monotonic_clock = monotonic_clock
        self.slot_map_version = int(timing.get("slot_map_version", 0))
        self.superframe_s = positive_seconds(
            timing.get("superframe_s", 14.0), "radio_timing.superframe_s")
        self.minimum_tx_budget_s = positive_seconds(
            timing.get("minimum_tx_budget_s", 1.0),
            "radio_timing.minimum_tx_budget_s")
        self.max_transmissions_per_window = int(
            timing.get("max_transmissions_per_window", 1))
        self.strict_window_messages = bool(
            timing.get("strict_window_messages", self.mode == "slotted"))
        self.supervisory_policy = str(
            timing.get("supervisory_policy", "reserved_not_transmitted")
        ).strip().lower()
        if self.max_transmissions_per_window < 1:
            raise ValueError("max_transmissions_per_window must be at least 1")

        raw_slots = timing.get("node_slots") or {}
        node_cfg = raw_slots.get(self.node_id) or raw_slots.get(int(node_id)) or {}
        self.enabled = bool(node_cfg.get("enabled", False))
        self.windows = []
        for index, item in enumerate(node_cfg.get("windows") or []):
            start_s = float(item["start_s"])
            duration_s = positive_seconds(
                item["duration_s"], f"node {self.node_id} window duration")
            end_s = start_s + duration_s
            if start_s < 0.0 or end_s > self.superframe_s:
                raise ValueError(
                    f"node {self.node_id} window lies outside superframe")
            default_message = str(
                item.get("default_message", "")
            ).upper() or None
            if self.strict_window_messages and default_message not in ("STATE", "ATT"):
                raise ValueError(
                    f"strict slotted window {item.get('name', index)} for node "
                    f"{self.node_id} must declare STATE or ATT")
            self.windows.append({
                "index": index,
                "name": str(item.get("name", index)),
                "start_s": start_s,
                "end_s": end_s,
                "duration_s": duration_s,
                "default_message": default_message,
            })
        if self.mode == "slotted" and (not self.enabled or not self.windows):
            raise ValueError(
                f"node {self.node_id} has no enabled slotted timing assignment")
        self._validate_nonoverlap()

        self.started_at = monotonic_clock()
        self.next_report = self.started_at + 60.0
        self.last_window_key = None
        self.transmissions_by_window = {}
        self.counters = {
            "superframes_observed": 0,
            "slot_entries": 0,
            "tx_attempted": 0,
            "tx_completed": 0,
            "tx_deferred": 0,
            "budget_blocked": 0,
            "slot_overruns": 0,
            "tx_failed": 0,
        }
        self.max_transaction_s = 0.0
        self.minimum_post_tx_remaining_s = None
        self.last_frame = None
        self.last_slot = "NONE"

    def _validate_nonoverlap(self):
        ordered = sorted(self.windows, key=lambda item: item["start_s"])
        for previous, current in zip(ordered, ordered[1:]):
            if current["start_s"] < previous["end_s"]:
                raise ValueError(
                    f"overlapping windows for node {self.node_id}: "
                    f"{previous['name']} and {current['name']}")

    def phase(self, wall_now=None):
        wall_now = self.wall_clock() if wall_now is None else wall_now
        frame = int(wall_now // self.superframe_s)
        phase = wall_now - frame * self.superframe_s
        return frame, phase

    def current_window(self, wall_now=None):
        if self.mode != "slotted":
            return None
        frame, phase = self.phase(wall_now)
        for window in self.windows:
            if window["start_s"] <= phase < window["end_s"]:
                return frame, phase, window
        return None

    def authorization(self, wall_now=None):
        """Return (allowed, reason, context) without changing scheduler state."""
        if self.mode != "slotted":
            return True, "UNSLOTTED", None
        current = self.current_window(wall_now)
        if current is None:
            return False, "OUTSIDE_OWNED_WINDOW", None
        frame, phase, window = current
        key = (frame, window["index"])
        used = self.transmissions_by_window.get(key, 0)
        remaining = window["end_s"] - phase
        context = {
            "frame": frame,
            "phase": phase,
            "window": window,
            "key": key,
            "used": used,
            "remaining": remaining,
        }
        if used >= self.max_transmissions_per_window:
            return False, "WINDOW_LIMIT", context
        if remaining < self.minimum_tx_budget_s:
            return False, "INSUFFICIENT_BUDGET", context
        return True, "AUTHORIZED", context

    def note_observation(self, context):
        if not context:
            return
        key = context["key"]
        frame = context["frame"]
        if self.last_frame != frame:
            if self.last_frame is not None and frame > self.last_frame:
                self.counters["superframes_observed"] += frame - self.last_frame
            self.last_frame = frame
        if self.last_window_key != key:
            self.counters["slot_entries"] += 1
            self.last_window_key = key
            self.last_slot = context["window"]["name"]
        # Keep only recent frame accounting; keys older than two frames are final.
        for old_key in list(self.transmissions_by_window):
            if old_key[0] < frame - 2:
                del self.transmissions_by_window[old_key]

    def record_attempt(self, context):
        self.note_observation(context)
        self.counters["tx_attempted"] += 1
        self.transmissions_by_window[context["key"]] = \
            self.transmissions_by_window.get(context["key"], 0) + 1

    def record_result(self, context, started_wall, completed_wall, success):
        transaction_s = max(0.0, completed_wall - started_wall)
        self.max_transaction_s = max(self.max_transaction_s, transaction_s)
        remaining = context["window"]["end_s"] - completed_wall % self.superframe_s
        if remaining < -self.superframe_s / 2.0:
            remaining += self.superframe_s
        if self.minimum_post_tx_remaining_s is None:
            self.minimum_post_tx_remaining_s = remaining
        else:
            self.minimum_post_tx_remaining_s = min(
                self.minimum_post_tx_remaining_s, remaining)
        if remaining < 0.0 or int(started_wall // self.superframe_s) != \
                int(completed_wall // self.superframe_s):
            self.counters["slot_overruns"] += 1
            print(
                f"[SLOT OVERRUN] node={self.node_id} "
                f"frame={context['frame']} slot={context['window']['name']} "
                f"transaction={transaction_s:.3f}s remaining={remaining:.3f}s")
        if success:
            self.counters["tx_completed"] += 1
        else:
            self.counters["tx_failed"] += 1

    def record_deferred(self, reason, context):
        self.counters["tx_deferred"] += 1
        if reason == "INSUFFICIENT_BUDGET":
            self.counters["budget_blocked"] += 1
        self.note_observation(context)

    def summary(self, final=False):
        label = "SLOT_QOS_FINAL" if final else "SLOT_QOS"
        frame, phase = self.phase()
        minimum = "NA" if self.minimum_post_tx_remaining_s is None \
            else f"{self.minimum_post_tx_remaining_s:.3f}"
        c = self.counters
        print(
            f"[{label}] node={self.node_id} mode={self.mode} "
            f"slot_map={self.slot_map_version} frame={frame} phase={phase:.3f} "
            f"slot_entries={c['slot_entries']} tx_attempted={c['tx_attempted']} "
            f"tx_completed={c['tx_completed']} tx_failed={c['tx_failed']} "
            f"tx_deferred={c['tx_deferred']} budget_blocked={c['budget_blocked']} "
            f"overruns={c['slot_overruns']} max_transaction={self.max_transaction_s:.3f} "
            f"min_post_tx_remaining={minimum} last_slot={self.last_slot}")

    def report_if_due(self):
        now = self.monotonic_clock()
        if now < self.next_report:
            return
        self.summary(final=False)
        while self.next_report <= now:
            self.next_report += 60.0
