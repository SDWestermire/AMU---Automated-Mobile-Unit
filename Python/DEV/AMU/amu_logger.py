#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
amu_logger.py
Version: 6.3.2 (E6 / LOSSLESS / MOTHER-ALIGNED)
Date: 9 September 2026

Project: AMU / botCar
Creator: Steven Westermire (Maddog / Gunny)
Co-Author: M365 Copilot Nikola (Microsoft)
Copyright (c) 2025 Steven Westermire. All rights reserved.

Purpose:
- Create node-specific, session-specific AMU JSONL and normalized CSV logs.
- Preserve every input message without assigning a false FS classification.
- Make lat_e6 and lon_e6 authoritative when available.
- Retain six-decimal coordinates and GPS/IMU quality metadata.
- Include fields that map cleanly into Mother telemetry ingestion.

LOSSLESS:
- Raw normalized JSON is retained in the .log file and CSV raw field.
- Historical logger versions and historical logs remain retained.
"""

import os
import csv
import json
import time
from datetime import datetime
from typing import Any, Dict, Optional


class AMULogger:
    """Config-driven dual-layer AMU logger."""

    CSV_FIELDS = [
        "logged_dt", "sys_timestamp", "record_type", "node_id", "seq", "state",
        "lat_e6", "lon_e6", "lat", "lon", "gps_fix", "coordinate_encoding",
        "gps_source", "gps_utc", "fix_quality", "satellites", "hdop",
        "heading", "roll", "pitch", "compass",
        "cal_sys", "cal_gyr", "cal_acc", "cal_mag", "imu_health",
        "imu", "gps", "conf", "imu_state", "anom",
        "code_version", "gps_parser_version",
        "mission_id", "route_id", "objective_id", "gps_state_id", "event_id",
        "msg_type_id", "rssi", "snr", "mission_guid", "node_guid", "route_guid",
        "detail", "raw",
    ]

    def __init__(self, cfg: Optional[Dict[str, Any]] = None):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.mission_logging = self._as_bool(self.cfg.get("mission_logging", True), True)
        self.csv_logging = self._as_bool(self.cfg.get("csv_logging", True), True)
        self.telemetry_csv_logging = self._as_bool(
            self.cfg.get("telemetry_csv_logging", self.csv_logging), self.csv_logging
        )

        self.log_dir = self.cfg.get("log_directory", "./logs")
        os.makedirs(self.log_dir, exist_ok=True)
        node_cfg = self.cfg.get("node", {}) if isinstance(self.cfg.get("node", {}), dict) else {}
        self.node_id = str(node_cfg.get("id", self.cfg.get("node_id", "unknown")))
        self.node_name = self._safe_name(str(node_cfg.get("name", "AMU_" + self.node_id)))
        self.run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.log_path = os.path.join(self.log_dir, f"amu_{self.node_name}_{self.run_stamp}.log")
        self.csv_path = os.path.join(self.log_dir, f"amu_{self.node_name}_{self.run_stamp}.csv")

        self.log_file = None
        self.csv_file = None
        self.csv_writer = None

        if self.mission_logging:
            self.log_file = open(self.log_path, "w", buffering=1, encoding="utf-8")
            print(f"[AMU LOG] LOG enabled: {self.log_path}")
        else:
            print("[AMU LOG] LOG disabled by config")

        if self.csv_logging or self.telemetry_csv_logging:
            self.csv_file = open(self.csv_path, "w", newline="", buffering=1, encoding="utf-8")
            self.csv_writer = csv.DictWriter(
                self.csv_file, fieldnames=self.CSV_FIELDS, extrasaction="ignore"
            )
            self.csv_writer.writeheader()
            print(f"[AMU LOG] CSV enabled: {self.csv_path}")
        else:
            print("[AMU LOG] CSV disabled by config")

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("y", "yes", "true", "1", "on")
        return default if value is None else bool(value)

    @staticmethod
    def _safe_name(value: str) -> str:
        cleaned = []
        for char in value:
            if char.isalnum() or char in ("_", "-", "."):
                cleaned.append(char)
            elif char.isspace():
                cleaned.append("_")
        return "".join(cleaned).strip("._-") or "AMU"

    @staticmethod
    def _json_default(value: Any) -> str:
        return str(value)

    def _raw_string(self, value: Any) -> str:
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, default=self._json_default, separators=(",", ":"))
        except Exception:
            return str(value)

    def _normalize_message(self, msg: Any) -> Dict[str, Any]:
        if isinstance(msg, dict):
            data = dict(msg)
        elif isinstance(msg, str):
            try:
                decoded = json.loads(msg)
                data = decoded if isinstance(decoded, dict) else {"type": "RAW", "raw": msg}
            except Exception:
                data = {"type": "RAW", "raw": msg}
        else:
            data = {"type": "RAW", "raw": str(msg)}

        msg_type = str(data.get("type", "UNKNOWN") or "UNKNOWN").upper()
        data["type"] = msg_type
        if "node_id" not in data:
            data["node_id"] = self.node_id
        return data

    @staticmethod
    def _valid_e6(lat_e6: Any, lon_e6: Any, fix: bool) -> bool:
        return (
            fix is True
            and isinstance(lat_e6, int) and not isinstance(lat_e6, bool)
            and isinstance(lon_e6, int) and not isinstance(lon_e6, bool)
            and -90000000 <= lat_e6 <= 90000000
            and -180000000 <= lon_e6 <= 180000000
        )

    def _coordinates(self, msg: Dict[str, Any], payload: Dict[str, Any], msg_type: str):
        source = msg if msg_type == "LOC" else payload
        fix_key = "fix" if msg_type == "LOC" else "f"
        fix = source.get(fix_key, False) is True
        lat_e6 = source.get("lat_e6")
        lon_e6 = source.get("lon_e6")

        if self._valid_e6(lat_e6, lon_e6, fix):
            return lat_e6, lon_e6, lat_e6 / 1000000.0, lon_e6 / 1000000.0, True, "E6_MICRODEGREES"

        lat = source.get("lat")
        lon = source.get("lon")
        if (
            fix and isinstance(lat, (int, float)) and not isinstance(lat, bool)
            and isinstance(lon, (int, float)) and not isinstance(lon, bool)
            and -90.0 <= float(lat) <= 90.0
            and -180.0 <= float(lon) <= 180.0
        ):
            return None, None, float(lat), float(lon), True, "LEGACY_FLOAT"

        return None, None, None, None, False, "NONE"

    def _csv_row(self, msg: Dict[str, Any], raw: str) -> Dict[str, Any]:
        now = datetime.now()
        msg_type = msg.get("type", "UNKNOWN")
        payload = msg.get("p", {}) if isinstance(msg.get("p", {}), dict) else {}
        row = {field: "" for field in self.CSV_FIELDS}
        row.update({
            "logged_dt": now.strftime("%Y-%m-%d %H:%M:%S"),
            "sys_timestamp": time.time_ns() // 1000000,
            "record_type": msg_type,
            "node_id": msg.get("node_id", self.node_id),
            "seq": msg.get("seq", ""),
            "state": msg.get("state", ""),
            "mission_id": msg.get("mission_id", self.cfg.get("mission_id", "")),
            "route_id": msg.get("route_id", ""),
            "objective_id": msg.get("objective_id", ""),
            "gps_state_id": msg.get("gps_state_id", ""),
            "event_id": msg.get("event_id", ""),
            "msg_type_id": msg.get("msg_type_id", ""),
            "rssi": msg.get("rssi", msg.get("_rssi", "")),
            "snr": msg.get("snr", msg.get("_snr", "")),
            "mission_guid": msg.get("mission_guid", ""),
            "node_guid": msg.get("node_guid", ""),
            "route_guid": msg.get("route_guid", ""),
            "detail": self._raw_string(msg.get("detail", {})) if msg.get("detail") else "",
            "raw": raw,
        })

        if msg_type in ("STATE", "LOC"):
            lat_e6, lon_e6, lat, lon, fix, encoding = self._coordinates(msg, payload, msg_type)
            row.update({
                "lat_e6": "" if lat_e6 is None else lat_e6,
                "lon_e6": "" if lon_e6 is None else lon_e6,
                "lat": "" if lat is None else f"{lat:.6f}",
                "lon": "" if lon is None else f"{lon:.6f}",
                "gps_fix": 1 if fix else 0,
                "coordinate_encoding": encoding,
                "gps_source": msg.get("source", ""),
                "gps_utc": msg.get("utc", ""),
                "fix_quality": msg.get("fix_quality", ""),
                "satellites": msg.get("satellites", ""),
                "hdop": msg.get("hdop", ""),
                "code_version": msg.get("code_version", ""),
                "gps_parser_version": msg.get("gps_parser_version", ""),
            })

        if msg_type == "ATT":
            cal = msg.get("cal", msg.get("calibration", []))
            if not isinstance(cal, (list, tuple)):
                cal = []
            cal_values = list(cal) + [""] * 4
            row.update({
                "heading": msg.get("heading", payload.get("h", "")),
                "roll": msg.get("roll", payload.get("r", "")),
                "pitch": msg.get("pitch", payload.get("p", "")),
                "compass": msg.get("compass", ""),
                "cal_sys": cal_values[0],
                "cal_gyr": cal_values[1],
                "cal_acc": cal_values[2],
                "cal_mag": cal_values[3],
                "imu_health": 1 if cal_values[:4] == [3, 3, 3, 3] else 0,
                "code_version": msg.get("code_version", ""),
            })

        if msg_type == "FS":
            row.update({
                "imu": msg.get("imu", ""),
                "gps": msg.get("gps", ""),
                "conf": msg.get("conf", ""),
                "imu_state": msg.get("imu_state", ""),
                "anom": msg.get("anom", ""),
                "imu_health": msg.get("imu", ""),
                "gps_fix": msg.get("gps", ""),
            })
        return row

    def log(self, msg: Any) -> None:
        parsed = self._normalize_message(msg)
        raw = self._raw_string(parsed)

        if self.log_file:
            try:
                # One valid JSON object per line with the actual type in the object.
                self.log_file.write(raw + "\n")
                self.log_file.flush()
            except Exception as exc:
                print(f"[AMU LOG ERROR] {exc}")

        if self.csv_writer:
            try:
                self.csv_writer.writerow(self._csv_row(parsed, raw))
                self.csv_file.flush()
            except Exception as exc:
                print(f"[AMU CSV ERROR] {exc}")

    def write(self, msg: Any) -> None:
        self.log(msg)

    def log_line(self, msg: Any) -> None:
        self.log(msg)

    def log_raw(self, msg: Any) -> None:
        self.log(msg)

    def close(self) -> None:
        for handle in (self.log_file, self.csv_file):
            try:
                if handle:
                    handle.flush()
                    handle.close()
            except Exception:
                pass


if __name__ == "__main__":
    # Minimal offline smoke demonstration. Hardware is not required.
    demo_cfg = {
        "log_directory": "./logs",
        "node": {"id": 1, "name": "AMU_01"},
        "mission_logging": True,
        "csv_logging": True,
    }
    logger = AMULogger(demo_cfg)
    logger.log({
        "type": "LOC", "lat_e6": 33686528, "lon_e6": -117789792,
        "lat": 33.6865, "lon": -117.79, "fix": True,
        "coordinate_encoding": "E6_MICRODEGREES", "source": "GPGGA",
        "utc": "183819.00", "fix_quality": 2, "satellites": 11,
        "hdop": 0.92, "code_version": "PICO_SENSOR_6.0.0.2",
        "gps_parser_version": "GPS_LATLON_6.0.0.2.2",
    })
    logger.log({
        "type": "ATT", "heading": 124.75, "roll": 0.3125,
        "pitch": 0.25, "compass": "SE", "cal": [3, 3, 3, 3],
        "code_version": "PICO_SENSOR_6.0.0.2",
    })
    logger.close()
