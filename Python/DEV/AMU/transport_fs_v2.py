"""
transport_fs_v2.py
Version: 7.1.3 (CAL-AWARE FS THROUGH SHARED LORA OWNER)
Date:    8 October 2026
Creator: Steven Westermire
Assisted-by: Microsoft 365 Copilot Nikola

Purpose:
- Build compact Fleet Status health frames.
- Evaluate fresh ATT, CAL, and GPS evidence conservatively.
- Delegate all RYLR998 writes and response reads to AMUTransportQoS.
"""

import math
import time
from threading import Lock

CALIBRATION_COMPONENT_COUNT = 4
CALIBRATION_MIN_VALUE = 0
CALIBRATION_MAX_VALUE = 3
CAL_SYS_INDEX = 0
CAL_GYR_INDEX = 1
CAL_ACC_INDEX = 2
CAL_MAG_INDEX = 3
IMU_NAV_MIN_SYS_CAL = 2
IMU_NAV_MIN_GYR_CAL = 3
IMU_NAV_MIN_ACC_CAL = 2
IMU_NAV_MIN_MAG_CAL = 2
IMU_ATTITUDE_FRESHNESS_LIMIT_S = 2.0

IMU_STATE_OFFLINE = "OFFLINE"
IMU_STATE_UNKNOWN = "UNKNOWN"
IMU_STATE_CALIBRATING = "CALIBRATING"
IMU_STATE_DEGRADED = "DEGRADED"
IMU_STATE_READY = "READY"


class TransportFSv2:
    def __init__(self, node_id="1", send_callback=None):
        self._lock = Lock()
        self.node_id = str(node_id)
        self._send_callback = send_callback
        self.seq = 0
        self.current_state = "POST"
        self._sensor_calibration = None
        self._sensor_attitude_valid = False
        self._last_attitude_monotonic = None
        self._sensor_gps_fix = False
        print("[FS] FSv2 v7.1.3 loaded with shared LoRa transaction owner")

    def set_state(self, state):
        if state:
            self.current_state = str(state)

    @staticmethod
    def _normalize_calibration(calibration):
        if not isinstance(calibration, (list, tuple)):
            return None
        if len(calibration) != CALIBRATION_COMPONENT_COUNT:
            return None
        normalized = []
        for value in calibration:
            try:
                integer_value = int(value)
            except (TypeError, ValueError):
                return None
            if not CALIBRATION_MIN_VALUE <= integer_value <= CALIBRATION_MAX_VALUE:
                return None
            normalized.append(integer_value)
        return normalized

    @staticmethod
    def _attitude_values_valid(heading, roll, pitch):
        return all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            for value in (heading, roll, pitch)
        )

    @staticmethod
    def _calibration_navigation_ready(calibration):
        if calibration is None:
            return False
        return (
            calibration[CAL_SYS_INDEX] >= IMU_NAV_MIN_SYS_CAL
            and calibration[CAL_GYR_INDEX] >= IMU_NAV_MIN_GYR_CAL
            and calibration[CAL_ACC_INDEX] >= IMU_NAV_MIN_ACC_CAL
            and calibration[CAL_MAG_INDEX] >= IMU_NAV_MIN_MAG_CAL
        )

    @staticmethod
    def _calibration_state(calibration):
        if calibration is None:
            return IMU_STATE_UNKNOWN
        if calibration == [0, 0, 0, 0]:
            return IMU_STATE_CALIBRATING
        if all(value == CALIBRATION_MAX_VALUE for value in calibration):
            return IMU_STATE_READY
        return IMU_STATE_DEGRADED

    def update_sensors(
        self,
        heading=None,
        roll=None,
        pitch=None,
        calibration=None,
        gps_fix=None,
    ):
        attitude_supplied = (
            heading is not None or roll is not None or pitch is not None
        )
        if attitude_supplied:
            self._sensor_calibration = self._normalize_calibration(calibration)
            self._sensor_attitude_valid = self._attitude_values_valid(
                heading, roll, pitch
            )
            self._last_attitude_monotonic = time.monotonic()
        if gps_fix is not None:
            self._sensor_gps_fix = bool(gps_fix)

    def _next_seq(self):
        self.seq += 1
        return self.seq

    def _build_fs(self):
        seq = self._next_seq()
        gps = 1 if self._sensor_gps_fix else 0
        attitude_fresh = (
            self._last_attitude_monotonic is not None
            and time.monotonic() - self._last_attitude_monotonic
            <= IMU_ATTITUDE_FRESHNESS_LIMIT_S
        )

        if not attitude_fresh:
            imu = 0
            conf = 0
            imu_state = IMU_STATE_OFFLINE
        elif not self._sensor_attitude_valid:
            imu = 0
            conf = 0
            imu_state = IMU_STATE_DEGRADED
        else:
            imu = 1
            imu_state = self._calibration_state(self._sensor_calibration)
            ready = self._calibration_navigation_ready(
                self._sensor_calibration
            )
            conf = 1 if ready and gps == 1 else 0

        frame = (
            f"FS|{self.node_id}|{seq}|{self.current_state}"
            f"|imu={imu}|gps={gps}|conf={conf}"
            f"|imu_state={imu_state}|anom=0"
        )
        return seq, frame

    def write(self, *args, **kwargs):
        sequence, frame = self._build_fs()
        with self._lock:
            print(f"[FS ] {frame}")
            if self._send_callback is None:
                print("[FS WARN] No shared radio send callback is bound")
                return frame
            sent = self._send_callback(
                frame=frame,
                message_type="FS",
                sequence=sequence,
            )
            if sent:
                print(f"[FS ACCEPTED] seq={sequence}")
            else:
                print(f"[FS REJECTED] seq={sequence}")
        return frame

    def send_fs(self):
        return self.write()
