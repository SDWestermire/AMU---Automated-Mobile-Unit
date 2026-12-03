"""
fusionValidator_v2.py
Version: 2.0.0

Enhancements:
- IMU readiness decoupled from system calibration
- Adds imu_confidence + imu_state classification
- Maintains original API behavior
"""

import time


class FusionValidatorV2:
    def __init__(self):
        self.last_imu = None
        self.last_gps = None

        self.imu_ready = False
        self.gps_ready = False
        self.system_ready = False

        # ✅ NEW
        self.imu_confidence = 0
        self.imu_state = "UNKNOWN"

        self.anomaly_flags = {
            "gps_null_with_fix": False,
            "imu_not_calibrated": False,
            "stale_gps": False,
            "stale_imu": False,
        }

        self.max_staleness = 3.0

    # -----------------------------
    # IMU PROCESSING (UPGRADED)
    # -----------------------------
    def update_imu(self, att_msg: dict):
        now = time.time()
        att_msg["ts"] = att_msg.get("ts", now)

        self.last_imu = att_msg

        cal = att_msg.get("cal", [0, 0, 0, 0])

        sys_cal = cal[0]
        gyro_cal = cal[1]
        accel_cal = cal[2]
        mag_cal = cal[3]

        # ✅ SENSOR READINESS (REAL-WORLD LOGIC)
        gyro_ok = gyro_cal >= 2
        accel_ok = accel_cal >= 2
        mag_ok = mag_cal >= 2

        self.imu_ready = gyro_ok and accel_ok and mag_ok

        # ✅ CONFIDENCE TRACKING
        self.imu_confidence = sys_cal

        # ✅ STATE CLASSIFICATION
        if sys_cal >= 2:
            self.imu_state = "STABLE"
        elif sys_cal == 1:
            self.imu_state = "DECAY"
        else:
            self.imu_state = "UNSTABLE"

        # ✅ ANOMALY FLAG (ONLY TRUE SENSOR FAILURE)
        self.anomaly_flags["imu_not_calibrated"] = not self.imu_ready

        return self.imu_ready

    # -----------------------------
    # GPS PROCESSING (unchanged)
    # -----------------------------
    def update_gps(self, loc_msg: dict):
        now = time.time()
        loc_msg["ts"] = loc_msg.get("ts", now)

        self.last_gps = loc_msg

        lat = loc_msg.get("lat")
        lon = loc_msg.get("lon")
        fix = loc_msg.get("fix", False)

        if fix and lat is not None and lon is not None:
            self.gps_ready = True
            self.anomaly_flags["gps_null_with_fix"] = False
        else:
            self.gps_ready = False

            if fix and (lat is None or lon is None):
                self.anomaly_flags["gps_null_with_fix"] = True

        return self.gps_ready

    # -----------------------------
    def _check_staleness(self):
        now = time.time()

        if self.last_imu:
            self.anomaly_flags["stale_imu"] = (now - self.last_imu["ts"]) > self.max_staleness
        else:
            self.anomaly_flags["stale_imu"] = True

        if self.last_gps:
            self.anomaly_flags["stale_gps"] = (now - self.last_gps["ts"]) > self.max_staleness
        else:
            self.anomaly_flags["stale_gps"] = True

    # -----------------------------
    def evaluate(self):
        self._check_staleness()

        self.system_ready = (
            self.imu_ready and
            self.gps_ready and
            not self.anomaly_flags["stale_imu"] and
            not self.anomaly_flags["stale_gps"]
        )

        return {
            "imu_ready": self.imu_ready,
            "gps_ready": self.gps_ready,
            "system_ready": self.system_ready,
            "imu_confidence": self.imu_confidence,
            "imu_state": self.imu_state,
            "anomalies": self.anomaly_flags.copy()
        }

    # -----------------------------
    def get_validated_state(self):
        if not self.evaluate()["system_ready"]:
            return None

        return {
            "lat": self.last_gps["lat"],
            "lon": self.last_gps["lon"],
            "heading": self.last_imu["heading"],
            "roll": self.last_imu["roll"],
            "pitch": self.last_imu["pitch"],
            "ts": time.time()
        }