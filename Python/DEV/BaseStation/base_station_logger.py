#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
base_station_logger.py
Version: 6.2.0 (Node-Aware Dual-Layer Base Station Logger)
Date: 30 May 2026

Project: AMU / Base Station
File: base_station_logger.py
Description:
- Provides Base Station-side dual-layer logging for received AMU telemetry.
- Creates node-aware, timestamped filenames for both .log and .csv outputs.
- Uses compact naming for visual clarity and future automated routing.

Naming convention:
- JSONL/raw telemetry log:
    bs_telemetry_AMU-01_YYMMDDHHMM.log
- Structured CSV telemetry:
    bs_AMU-01_YYMMDDHHMM.csv

Creator: Steven Westermire (Maddog / Gunny)
Co-Author: M365 Copilot Nikola (Microsoft)
Copyright (c) 2025 Steven Westermire. All rights reserved.
"""

import os
import csv
import json
from datetime import datetime
from typing import Any, Dict, Optional


class MessageLogger:
    """
    Base Station dual-layer logger.

    This logger intentionally owns both:
    - JSONL/raw .log telemetry output
    - structured .csv telemetry output

    It supports lazy node-aware file creation. If no explicit AMU name is passed
    at construction time, the first parsed message determines the AMU label.

    Expected use:
        logger = MessageLogger(cfg)
        logger.log(parsed_msg)
        logger.close()

    Backward-compatible use:
        logger = MessageLogger("./logs/some_file.log")
        logger.log(parsed_msg)
    """


    def __init__(self, path=None, enabled=True):
        self.path = path
        self.enabled = enabled and bool(path)
        self.file = None

        if self.enabled:
            try:
                self.file = open(self.path, "a", encoding="utf-8")
            except Exception as e:
                print(f"[LOG ERROR] Failed to open log file: {e}")
                self.enabled = False

    def log(self, message: str):
        if not self.enabled or self.file is None:
            return
        try:
            self.file.write(message + "\n")
            self.file.flush()
        except Exception as e:
            print(f"[LOG ERROR] {e}")

    def close(self):
        try:
            if self.file:
                self.file.close()
        except Exception:
            pass

    # ==========================================================
    # File creation
    # ==========================================================

    def _ensure_files(self, label: str) -> None:
        label = self._safe_label(label or "AMU-UNKNOWN")

        if self.amu_label is None:
            self.amu_label = label

        # If files already exist, no action needed.
        if self.log_file and (self.csv_writer or not self.csv_logging):
            return

        # Requested convention:
        #   bs_telemetry_AMU-01_YYMMDDHHMM.log
        #   bs_AMU-01_YYMMDDHHMM.csv
        if not self.log_path:
            self.log_path = self._dedupe_path(
                os.path.join(self.log_dir, f"bs_telemetry_{label}_{self.run_stamp}.log")
            )

        if not self.csv_path:
            self.csv_path = self._dedupe_path(
                os.path.join(self.log_dir, f"bs_{label}_{self.run_stamp}.csv")
            )

        if self.mission_logging and not self.log_file:
            self.log_file = open(self.log_path, "a", buffering=1, encoding="utf-8")
            print(f"[BASE LOG] LOG enabled: {self.log_path}")

        if self.csv_logging and not self.csv_writer:
            self.csv_file = open(self.csv_path, "w", newline="", buffering=1, encoding="utf-8")
            self.csv_writer = csv.writer(self.csv_file)
            self.csv_writer.writerow([
                "timestamp",
                "type",
                "node_id",
                "seq",
                "state",
                "lat",
                "lon",
                "fix",
                "heading",
                "roll",
                "pitch",
                "rssi",
                "snr",
                "raw",
            ])
            print(f"[BASE LOG] CSV enabled: {self.csv_path}")

    def _dedupe_path(self, path: str) -> str:
        """Avoid overwriting same-minute test files."""
        if not os.path.exists(path):
            return path

        root, ext = os.path.splitext(path)
        idx = 1
        candidate = f"{root}_{idx:02d}{ext}"
        while os.path.exists(candidate):
            idx += 1
            candidate = f"{root}_{idx:02d}{ext}"
        return candidate

    # ==========================================================
    # CSV writer
    # ==========================================================

    def _write_csv(self, msg: Dict[str, Any]) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        msg_type = msg.get("type", "")
        node_id = msg.get("node_id", msg.get("_from", ""))
        seq = msg.get("seq", "")
        state = msg.get("state", "")

        lat = ""
        lon = ""
        fix = ""
        heading = ""
        roll = ""
        pitch = ""

        p = msg.get("p", {}) if isinstance(msg.get("p", {}), dict) else {}

        if msg_type == "STATE":
            lat = p.get("lat", "")
            lon = p.get("lon", "")
            fix = p.get("f", "")

        elif msg_type == "ATT":
            heading = p.get("h", msg.get("heading", ""))
            roll = p.get("r", msg.get("roll", ""))
            pitch = p.get("p", msg.get("pitch", ""))

        elif msg_type == "FS":
            state = msg.get("state", "")

        try:
            self.csv_writer.writerow([
                ts,
                msg_type,
                node_id,
                seq,
                state,
                lat,
                lon,
                fix,
                heading,
                roll,
                pitch,
                msg.get("_rssi", msg.get("rssi", "")),
                msg.get("_snr", msg.get("snr", "")),
                msg.get("raw", self._raw_string(msg)),
            ])
        except Exception as exc:
            print(f"[BASE CSV ERROR] {exc}")

    # ==========================================================
    # Normalization / labels
    # ==========================================================

    def _normalize_message(self, msg: Any) -> Dict[str, Any]:
        if isinstance(msg, dict):
            return dict(msg)
        if isinstance(msg, str):
            try:
                return json.loads(msg)
            except Exception:
                return {"type": "RAW", "raw": msg}
        return {"type": "RAW", "raw": str(msg)}

    def _label_from_message(self, msg: Dict[str, Any]) -> str:
        if self.amu_label:
            return self.amu_label

        # Prefer an explicit friendly node name if future code supplies it.
        for key in ("node_name", "amu_name", "vehicle_name"):
            if msg.get(key):
                return self._safe_label(str(msg[key]))

        node_id = msg.get("node_id", msg.get("_from", "UNKNOWN"))
        try:
            return f"AMU-{int(node_id):02d}"
        except Exception:
            return f"AMU-{node_id}"

    @staticmethod
    def _safe_label(value: str) -> str:
        value = str(value).replace("_", "-")
        cleaned = []
        for ch in value:
            if ch.isalnum() or ch in ("-", "."):
                cleaned.append(ch)
            elif ch.isspace():
                cleaned.append("-")
        result = "".join(cleaned).strip("-.")
        return result or "AMU-UNKNOWN"

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("y", "yes", "true", "1", "on")
        if value is None:
            return default
        return bool(value)

    @staticmethod
    def _raw_string(value: Any) -> str:
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, separators=(",", ":"), default=str)
        except Exception:
            return str(value)
