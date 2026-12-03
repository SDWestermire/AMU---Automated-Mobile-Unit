#!/usr/bin/env python3

"""
=============================================================================
RED Sprint 1126-01

monitor_beacon_v2.py

Sequence-Based Synchronization Engine

Status:
    EG01-T05A Implementation

Author:
    NAPI / Gunns / Mr. Nikola

=============================================================================
"""

import csv
import os
import time
import yaml

from enum import Enum
from dataclasses import dataclass
from datetime import datetime


# ============================================================================
# Configuration
# ============================================================================

CONFIG_FILE = "beacon_monitor_config.yaml"


def load_config():

    with open(CONFIG_FILE, "r") as file:
        return yaml.safe_load(file)


_cfg = load_config()

BEACON_INTERVAL_S = float(
    _cfg["beacon_interval_s"]
)

LOGGING_ENABLED = bool(
    _cfg["monitor_beacon_logging"]
)

LOG_DIRECTORY = (
    _cfg["monitor_beacon_log_directory"]
)

LOG_FILENAME = (
    _cfg["monitor_beacon_log_file"]
)

DEBUG_OUTPUT = bool(
    _cfg["enable_debug_output"]
)


# ============================================================================
# States
# ============================================================================

class SyncState(Enum):

    OBSERVED = "OBSERVED"

    HOLDOVER_1 = "HOLDOVER-1"

    HOLDOVER_2 = "HOLDOVER-2"

    HOLDOVER_3 = "HOLDOVER-3"

    SYNC_LOST = "SYNC LOST"

    REACQUIRE_PENDING = "REACQUIRE PENDING"


# ============================================================================
# Snapshot
# ============================================================================

@dataclass(frozen=True)
class SyncSnapshot:

    sync_state: str

    last_observed_sequence: int | None

    next_expected_sequence: int | None

    consecutive_misses: int

    phase_error_ms: float

    estimated_uncertainty_ms: float


# ============================================================================
# Monitor
# ============================================================================

class BeaconMonitor:

    def __init__(self):

        self.beacon_interval_s = (
            BEACON_INTERVAL_S
        )

        self.sync_state = (
            SyncState.SYNC_LOST
        )

        self.last_sequence = None

        self.expected_sequence = None

        self.last_observation_ns = None

        self.consecutive_misses = 0

        self.reacquire_count = 0

        self.phase_error_ms = 0.0

        self.estimated_uncertainty_ms = 0.0

        self.log_writer = None
        self.log_file = None

        self._initialize_logging()

    # ----------------------------------------------------------------------
    # Logging
    # ----------------------------------------------------------------------

    def _initialize_logging(self):

        if not LOGGING_ENABLED:
            return

        os.makedirs(
            LOG_DIRECTORY,
            exist_ok=True
        )

        path = os.path.join(
            LOG_DIRECTORY,
            LOG_FILENAME
        )

        self.log_file = open(
            path,
            "w",
            newline="",
            encoding="utf-8"
        )

        self.log_writer = csv.writer(
            self.log_file
        )

        self.log_writer.writerow([
            "wall_time",
            "monotonic_ns",
            "event",
            "sync_state",
            "beacon_sequence",
            "expected_sequence",
            "consecutive_misses",
            "estimated_uncertainty_ms"
        ])

        self.log_file.flush()

    def _log_event(
        self,
        event,
        sequence=None
    ):

        if not self.log_writer:
            return

        snapshot = self.snapshot()

        self.log_writer.writerow([

            datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S.%f"
            )[:-3],

            time.monotonic_ns(),

            event,

            snapshot.sync_state,

            sequence,

            snapshot.next_expected_sequence,

            snapshot.consecutive_misses,

            snapshot.estimated_uncertainty_ms
        ])

        self.log_file.flush()

    # ----------------------------------------------------------------------
    # Observe
    # ----------------------------------------------------------------------

    def observe(self, sequence):

        now_ns = time.monotonic_ns()

        self.last_observation_ns = now_ns

        #
        # Initial acquisition
        #
        if self.sync_state == SyncState.SYNC_LOST:

            self.sync_state = (
                SyncState.REACQUIRE_PENDING
            )

            self.reacquire_count = 1

            self.last_sequence = sequence

            self.expected_sequence = sequence + 1

            self.consecutive_misses = 0

            self._log_event(
                "BEACON_OBSERVED",
                sequence
            )

            return

        #
        # Reacquisition
        #
        if self.sync_state == SyncState.REACQUIRE_PENDING:

            self.reacquire_count += 1

            self.last_sequence = sequence

            self.expected_sequence = sequence + 1

            self.consecutive_misses = 0

            if self.reacquire_count >= 2:

                self.sync_state = (
                    SyncState.OBSERVED
                )

                self.reacquire_count = 0

            self._log_event(
                "BEACON_OBSERVED",
                sequence
            )

            return

        #
        # Historical sequence authority
        #
        gap = (
            sequence -
            self.expected_sequence
        )

        if gap <= 0:

            self.sync_state = (
                SyncState.OBSERVED
            )

            self.consecutive_misses = 0

        elif gap == 1:

            self.sync_state = (
                SyncState.HOLDOVER_1
            )

            self.consecutive_misses = 1

            self._log_event(
                "MISSED_BCN",
                self.expected_sequence
            )

        elif gap == 2:

            self.sync_state = (
                SyncState.HOLDOVER_2
            )

            self.consecutive_misses = 2

            self._log_event(
                "MISSED_BCN",
                self.expected_sequence
            )

        elif gap == 3:

            self.sync_state = (
                SyncState.HOLDOVER_3
            )

            self.consecutive_misses = 3

            self._log_event(
                "MISSED_BCN",
                self.expected_sequence
            )

        else:

            self.sync_state = (
                SyncState.SYNC_LOST
            )

            self.consecutive_misses = gap

            self._log_event(
                "MISSED_BCN",
                self.expected_sequence
            )

        self.last_sequence = sequence

        self.expected_sequence = (
            sequence + 1
        )

        self.estimated_uncertainty_ms = (
            self.consecutive_misses
            * self.beacon_interval_s
            * 1000.0
        )

        self._log_event(
            "BEACON_OBSERVED",
            sequence
        )

    # ----------------------------------------------------------------------
    # Service
    # ----------------------------------------------------------------------

    def service(self):

        #
        # Silence detection only
        #
        if self.last_observation_ns is None:
            return

        now_ns = time.monotonic_ns()

        elapsed_s = (
            now_ns -
            self.last_observation_ns
        ) / 1e9

        previous_state = self.sync_state

        #
        # Complete BCN silence.
        #
        if elapsed_s >= (
            self.beacon_interval_s * 4
        ):

            self.sync_state = (
                SyncState.SYNC_LOST
            )

            if previous_state != self.sync_state:

                self._log_event(
                    "STATE_CHANGE"
                )

    # ----------------------------------------------------------------------
    # Snapshot
    # ----------------------------------------------------------------------

    def snapshot(self):

        return SyncSnapshot(

            sync_state=(
                self.sync_state.value
            ),

            last_observed_sequence=(
                self.last_sequence
            ),

            next_expected_sequence=(
                self.expected_sequence
            ),

            consecutive_misses=(
                self.consecutive_misses
            ),

            phase_error_ms=(
                self.phase_error_ms
            ),

            estimated_uncertainty_ms=(
                self.estimated_uncertainty_ms
            )
        )

    # ----------------------------------------------------------------------
    # Close
    # ----------------------------------------------------------------------

    def close(self):

        if self.log_file:

            self.log_file.close()