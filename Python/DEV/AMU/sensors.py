#!/usr/bin/env python3
# -*- coding: utf-8 -*-

## ============================================================================
## sensors.py — AMU Sensor Ingestion Layer
## Version: 6.1.0 (STABILIZED)
## ============================================================================
## PURPOSE:
## - Read NDJSON from Pico over USB CDC
## - Parse ATT and LOC messages
## - Maintain latest sensor state
## - Provide clean interface to AMU core
## ============================================================================

import json
import time
import threading
import serial


class SensorSuite:
    """
    Sensor ingestion layer.

    Compatible with:
        SensorSuite(cfg=cfg, pico_serial=pico_serial)

    Data source:
        Pico NDJSON over /dev/ttyACM*
    """

    def __init__(self, cfg=None, pico_serial=None):

        self.cfg = cfg or {}
        self.ser = pico_serial

        # ✅ IMPORTANT: YOU FOUND THIS PORT
        self.port = self.cfg.get("pico_port", "/dev/ttyACM1")
        self.baud = int(self.cfg.get("pico_baud", 115200))
        self.timeout = float(self.cfg.get("pico_timeout", 1.0))

        self.running = False

        # ---------------- SENSOR STATE ----------------
        self.heading = None
        self.roll = None
        self.pitch = None
        self.compass = None

        self.lat = None
        self.lon = None
        self.gps_fix = False

        # Calibration tuple (sys, accel, gyro, mag)
        self.cal = (0, 0, 0, 0)

        # ---------------- DIAGNOSTICS ----------------
        self.lines_received = 0
        self.parse_errors = 0

        # Start ingest
        self.start()

    # ============================================================
    # START
    # ============================================================

    def start(self):
        if not self.ser:
            try:
                self.ser = serial.Serial(self.port, self.baud, timeout=self.timeout)
                time.sleep(1)
                print(f"[SensorSuite] Listening on {self.port}")
            except Exception as e:
                print(f"[SensorSuite ERROR] Serial open failed: {e}")
                return

        self.running = True
        threading.Thread(target=self._reader_loop, daemon=True).start()

    # ============================================================
    # READER LOOP
    # ============================================================

    def _reader_loop(self):
        while self.running:
            try:
                line = self.ser.readline().decode(errors="ignore").strip()
                if not line:
                    continue

                self.lines_received += 1

                # ✅ debug (optional to leave on)
                print("[RAW CDC]", line)

                data = json.loads(line)

                self._process(data)

            except json.JSONDecodeError:
                self.parse_errors += 1
            except Exception as e:
                print("[SensorSuite ERROR]", e)

    # ============================================================
    # CORE PROCESS (FINAL FIX LOCATION)
    # ============================================================

    def _process(self, data):

        msg_type = data.get("type")

        # -----------------------------
        # ATTITUDE (IMU)
        # -----------------------------
        if msg_type == "ATT":
            self.heading = data.get("heading")
            self.roll = data.get("roll")
            self.pitch = data.get("pitch")
            self.compass = data.get("compass")

            cal = data.get("cal")
            if isinstance(cal, list) and len(cal) == 4:
                self.cal = tuple(cal)

        # -----------------------------
        # LOCATION (GPS)
        # -----------------------------
        elif msg_type == "LOC":
            self.lat = data.get("lat")
            self.lon = data.get("lon")
            self.gps_fix = bool(data.get("fix", False))

    # ============================================================
    # ACCESSORS (USED BY AMU CORE)
    # ============================================================

    def get_state(self):
        return {
            "heading": self.heading,
            "roll": self.roll,
            "pitch": self.pitch,
            "compass": self.compass,
            "lat": self.lat,
            "lon": self.lon,
            "gps_fix": self.gps_fix,
            "cal": self.cal,
        }

    def get_calibration(self):
        return self.cal

    def get_imu_health(self):
        sys, accel, gyro, mag = self.cal

        healthy = sum(v >= 2 for v in (sys, accel, gyro, mag))

        if healthy >= 3:
            return 3
        elif healthy == 2:
            return 2
        return 1

    def diagnostics(self):
        return {
            "lines_received": self.lines_received,
            "parse_errors": self.parse_errors,
        }
