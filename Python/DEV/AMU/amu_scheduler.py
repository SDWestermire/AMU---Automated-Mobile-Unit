#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: amu_scheduler.py
# Version: 6.2.0.0 DEV - EXTRACTED FROM main_amu.py 6.1.6.1
# Date: 6 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Purpose: Telemetry scheduler. Monotonic deadlines, deterministic window
# ownership (Window A=STATE, Window B=ATT) in strict slotted mode. HB and FS
# cannot preempt operational windows in strict mode.
# Behavior is unchanged from main_amu.py 6.1.6.1.

import math
import random
import time
from amu_tx_counters import RadioTxCounters


class TelemetryScheduler:

    def __init__(self, guard, periods, callbacks, counters=None,
                 slot_policy=None, clock=time.monotonic, wall_clock=time.time):
        self.guard = guard
        self.counters = counters or RadioTxCounters(clock=clock)
        self.periods = periods
        self.callbacks = callbacks
        self.clock = clock
        self.wall_clock = wall_clock
        self.slot_policy = slot_policy
        start = clock()
        if slot_policy is not None and slot_policy.mode == "slotted":
            startup_offsets = {key: 0.0 for key in callbacks}
            print(
                f"[AMU SLOT POLICY] node={slot_policy.node_id} "
                f"map={slot_policy.slot_map_version} "
                f"superframe={slot_policy.superframe_s:.3f}s "
                f"windows=" + ",".join(
                    f"{item['name']}:{item['start_s']:.3f}-{item['end_s']:.3f}"
                    for item in slot_policy.windows))
            print(
                f"[AMU WINDOW OWNERSHIP] strict={slot_policy.strict_window_messages} "
                f"supervisory_policy={slot_policy.supervisory_policy} "
                f"mapping=" + ",".join(
                    f"{item['name']}={item['default_message']}"
                    for item in slot_policy.windows))
        else:
            startup_offsets = {
                "ATT": random.uniform(0.0, 2.0),
                "STATE": random.uniform(0.0, 2.0),
                "FS": random.uniform(0.0, 5.0),
                "HB": random.uniform(0.0, 10.0),
            }
        self.deadlines = {}
        for key in callbacks:
            offset = startup_offsets.get(key, 0.0)
            self.deadlines[key] = start + offset
            print(f"[AMU STARTUP OFFSET] {key}={offset:.2f}s")
        self.radio_ready = start
        self._last_defer_key = None

    def _select_kind(self, due, context):
        if context:
            preferred = context["window"].get("default_message")
            if self.slot_policy is not None and self.slot_policy.strict_window_messages:
                # Deterministic ownership: Window A=STATE and Window B=ATT.
                # HB and FS are intentionally not allowed to consume either window.
                return preferred if preferred in due else None
            if preferred in due:
                return preferred
        return min(due, key=lambda key: self.deadlines[key])

    def step(self):
        now = self.clock()
        if now < self.radio_ready:
            return None
        due = [key for key in self.callbacks if now >= self.deadlines[key]]
        if not due:
            return None

        context = None
        if self.slot_policy is not None:
            allowed, reason, context = self.slot_policy.authorization(
                self.wall_clock())
            if not allowed:
                if context and reason == "INSUFFICIENT_BUDGET":
                    defer_key = (context["key"], reason)
                    if defer_key != self._last_defer_key:
                        self.slot_policy.record_deferred(reason, context)
                        self._last_defer_key = defer_key
                return None
            self.slot_policy.note_observation(context)
            self._last_defer_key = None

        kind = self._select_kind(due, context)
        if kind is None:
            # A non-owned due message may not substitute for the window owner.
            return None
        deadline = self.deadlines[kind]
        slot_text = ""
        if context:
            slot_text = (
                f" frame={context['frame']} slot={context['window']['name']} "
                f"phase={context['phase']:.3f} remaining={context['remaining']:.3f}")
        print(
            f"[AMU DEBUG] Sending {kind} "
            f"overdue={max(0.0, now-deadline):.3f}s{slot_text}")

        started = now
        started_wall = self.wall_clock()
        callback = self.callbacks[kind]
        if self.slot_policy is not None and context:
            self.slot_policy.record_attempt(context)
        self.counters.begin(kind, callback)
        success = False
        try:
            result = callback()
            self.counters.finish(kind, result, callback)
            success = result is not False
            if result is False:
                print(f"[AMU TX WARN] {kind} transport returned False")
        except Exception as error:
            self.counters.fail(kind, error, callback)
            print(f"[AMU TX ERROR] {kind}: {error}")
        finally:
            completed = self.clock()
            completed_wall = self.wall_clock()
            if self.slot_policy is not None and context:
                self.slot_policy.record_result(
                    context, started_wall, completed_wall, success)
            period = self.periods[kind]
            skipped = max(1, math.floor((completed - deadline) / period) + 1)
            self.deadlines[kind] = deadline + skipped * period
            self.radio_ready = completed + self.guard
            print(f"[AMU SCHED] {kind} transaction={completed-started:.3f}s")
        return kind
