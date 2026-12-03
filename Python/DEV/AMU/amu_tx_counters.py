#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: amu_tx_counters.py
# Version: 6.2.0.0 DEV - EXTRACTED FROM main_amu.py 6.1.6.1
# Date: 6 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Purpose: Lightweight scheduler-to-transport TX accounting.
# Behavior is unchanged from main_amu.py 6.1.6.1.

import time


class RadioTxCounters:
    """A callback result of False is a transport failure. A True result or a
    string containing +OK is counted as radio-acknowledged. A normal return
    of None is counted as completed but unverified because the scheduler
    cannot see a response consumed inside AMUTransportQoS. Exceptions are errors.
    """

    def __init__(self, report_interval_s=60.0, clock=time.monotonic):
        self.clock = clock
        self.report_interval_s = float(report_interval_s)
        self.started_at = clock()
        self.next_report = self.started_at + self.report_interval_s
        self.attempted = 0
        self.acknowledged = 0
        self.completed_unverified = 0
        self.failed = 0
        self.exceptions = 0
        self.by_type = {}
        self.last_type = "NONE"
        self.last_seq = "NA"
        self.last_result = "NONE"

    def _bucket(self, kind):
        return self.by_type.setdefault(kind, {
            "attempted": 0, "acknowledged": 0,
            "completed_unverified": 0, "failed": 0, "exceptions": 0,
        })

    @staticmethod
    def _extract_seq(callback):
        owner = getattr(callback, "__self__", None)
        if owner is None:
            return "NA"
        for name in ("seq", "sequence", "tx_seq", "last_seq"):
            value = getattr(owner, name, None)
            if value is not None:
                return value
        return "NA"

    def begin(self, kind, callback):
        self.attempted += 1
        self._bucket(kind)["attempted"] += 1
        self.last_type = kind
        self.last_seq = self._extract_seq(callback)
        self.last_result = "ATTEMPT"

    def finish(self, kind, result, callback):
        self.last_seq = self._extract_seq(callback)
        text = str(result).strip() if result is not None else ""
        if result is False or text.startswith("+ERR"):
            self.failed += 1
            self._bucket(kind)["failed"] += 1
            self.last_result = text or "FALSE"
            print(f"[AMU RADIO NEGATIVE] type={kind} seq={self.last_seq} response={self.last_result}")
        elif result is True or "+OK" in text:
            self.acknowledged += 1
            self._bucket(kind)["acknowledged"] += 1
            self.last_result = text or "+OK"
        else:
            self.completed_unverified += 1
            self._bucket(kind)["completed_unverified"] += 1
            self.last_result = "COMPLETED_UNVERIFIED"

    def fail(self, kind, error, callback):
        self.failed += 1
        self.exceptions += 1
        bucket = self._bucket(kind)
        bucket["failed"] += 1
        bucket["exceptions"] += 1
        self.last_seq = self._extract_seq(callback)
        self.last_result = f"EXCEPTION:{type(error).__name__}"

    def summary(self, final=False):
        elapsed = self.clock() - self.started_at
        parts = []
        for kind in sorted(self.by_type):
            item = self.by_type[kind]
            parts.append(
                f"{kind}={item['attempted']}/{item['acknowledged']}/"
                f"{item['completed_unverified']}/{item['failed']}"
            )
        label = "RADIO_QOS_FINAL" if final else "RADIO_QOS"
        print(
            f"[{label}] elapsed={elapsed:.1f}s "
            f"attempted={self.attempted} acknowledged={self.acknowledged} "
            f"completed_unverified={self.completed_unverified} "
            f"failed={self.failed} exceptions={self.exceptions} "
            f"last_type={self.last_type} last_seq={self.last_seq} "
            f"last_result={self.last_result} "
            f"per_type_attempted/ack/unverified/failed=" + ",".join(parts)
        )

    def report_if_due(self):
        now = self.clock()
        if now < self.next_report:
            return
        self.summary(final=False)
        while self.next_report <= now:
            self.next_report += self.report_interval_s
