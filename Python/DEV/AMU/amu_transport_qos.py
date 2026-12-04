#!/usr/bin/env python3

# -*- coding: utf-8 -*-

# ============================================================================
# File: amu_transport_qos.py
# Version: 7.0.7.2 DEV (FTM SHADOW RX HOOK)
# Creator: Steven Westermire
# Date: 15 November 2026
# Assisted-by: Microsoft 365 Copilot Nikola; 7.0.7.0 change assisted by Claude
# Purpose:
# - Config-driven transport
# - No internal YAML loads
# - Clean instance-based state
# - Compatible with main_amu orchestration
# - E6 integer coordinates authoritative; legacy float fallback retained
# - Unavailable coordinates remain null and are never replaced with 0.0
# - LoRa ATT values are rounded to two decimal places
# - Each AT+SEND waits for and validates the RYLR998 response
# - One bounded retry is permitted only for explicit configured errors
# - Timeout means delivery UNKNOWN, not rejected; no timeout retransmission
# - DEV response cap defaults to 1.0 s; raw RX diagnostics retained
# - This does not repair missing UART RX or guarantee radio acceptance
# - ATT preserves CAL in SYS/GYR/ACC/MAG order
# - This class exclusively owns all runtime RYLR998 writes and responses
# - 7.0.7.0: STATE with a valid E6 fix omits the redundant decimal lat/lon and
#   enc fields (138 -> about 91 bytes, shorter than ATT). With no fix, or a
#   legacy float fix, the full payload is sent exactly as before.
#   telemetry.state_compact_payload: false restores the full form.
# - 7.0.7.1: FTM Shadow observe-only RX callback (set_rx_line_callback) and
#   nonblocking poll_rx(). Does not change AT+SEND behavior.
# - 7.0.7.2: RX callbacks carry the monotonic time of the serial read (not of
#   callback dispatch); poll_rx() logs non-RCV lines instead of dropping them.
# ============================================================================

import time
import json
import math
from threading import Lock


class AMUTransportQoS:
    """
    QoS-aware transport layer for AMU telemetry.
    Behavior is controlled entirely by injected config.
    """

    # ----------------------------------------------------------------------
    # INIT
    # ----------------------------------------------------------------------

    def __init__(self, cfg, serial_port):
        self.cfg = cfg
        self.ser = serial_port
        self._radio_transaction_lock = Lock()

        # Identity (from config)
        self.NODE_ID = str(cfg["node"]["id"])
        self.BASE_ADDR = int(cfg["base_station"]["address"])

        # QoS config (non-blocking for now)
        self.QOS_CFG = cfg.get("telemetry_qos", {})
        self.QOS_CLASSES = self.QOS_CFG.get("classes", {})
        self.QOS_MAPPING = self.QOS_CFG.get("mapping", {})

        # State container (shared telemetry state)
        self.CURRENT_STATE = {
            "lat_e6": None,
            "lon_e6": None,
            "lat": None,
            "lon": None,
            "coordinate_encoding": "NONE",
            "heading": None,
            "roll": None,
            "pitch": None,
            "cal": None,
            "cal_valid": False,
            "gps_fix": False
        }
        self.CURRENT_NAVIGATION = {}

        # Sequence counter
        self.seq = 0

        # 7.0.7.0: compact STATE payload (default on).
        telemetry_cfg = cfg.get("telemetry") or {}
        self.state_compact_payload = (
            telemetry_cfg.get("state_compact_payload", True) is not False)

        # DEV latency ceiling is separate from legacy response timeout.
        requested = self._seconds(cfg.get("lora_response_timeout_s", 1.0), "lora_response_timeout_s")
        ceiling = self._seconds(cfg.get("lora_response_wait_cap_s", 1.0), "lora_response_wait_cap_s")
        self.response_timeout_s = min(requested, ceiling)
        self.retry_delay_s = self._seconds(cfg.get("lora_retry_delay_s", 0.10), "lora_retry_delay_s", allow_zero=True)
        self.max_retries = min(1, max(0, int(cfg.get("lora_max_retries", 1))))
        self.retryable_responses = {"+ERR=10", "+ERR=17"}
        self.write_timeout_s = self._seconds(cfg.get("lora_write_timeout_s", 1.0), "lora_write_timeout_s")
        self.ser.write_timeout = self.write_timeout_s
        self._rx_buffer = bytearray()
        # Optional FTM Shadow raw-line consumer. The transport remains the only
        # serial reader; this callback only observes complete lines.
        self._rx_line_callback = None
        self._rx_read_mono = None   # monotonic time of the latest serial read
        self.last_tx_status = None
        self.last_tx_response = None
        self.radio_counters = {
            "attempted": 0, "accepted": 0, "timeout": 0,
            "rejected": 0, "write_incomplete": 0, "io_error": 0,
            "retries": 0,
        }
        self.radio_by_type = {
            name: {"attempted": 0, "accepted": 0, "timeout": 0,
                   "rejected": 0, "write_incomplete": 0, "io_error": 0}
            for name in ("ATT", "STATE", "HB", "FS")
        }
        self._radio_report_interval_s = 60.0
        self._next_radio_report = time.monotonic() + self._radio_report_interval_s
        self.last_tx_detail = {}

        self.transport_stats = {
            "count": 0,
            "total_ms": 0.0,
            "max_ms": 0.0,

            "ATT": {"count": 0, "total_ms": 0.0, "max_ms": 0.0},
            "STATE": {"count": 0, "total_ms": 0.0, "max_ms": 0.0},
            "HB": {"count": 0, "total_ms": 0.0, "max_ms": 0.0},
            "FS": {"count": 0, "total_ms": 0.0, "max_ms": 0.0},
        }

        print(f"[LORA POLICY] response={self.response_timeout_s}s requested={requested}s "
              f"cap={ceiling}s retries={self.max_retries} timeout_retry=DISABLED "
              f"state_compact_payload={self.state_compact_payload}")

    @staticmethod
    def _seconds(value, name, allow_zero=False):
        if isinstance(value, bool):
            raise ValueError(f"{name} must be numeric")
        result = float(value)
        if not math.isfinite(result) or result < 0 or (not allow_zero and result == 0):
            raise ValueError(f"{name} has invalid seconds value")
        return result

    # ----------------------------------------------------------------------
    # STATE UPDATE
    # ----------------------------------------------------------------------

    def update_state(self, att=None, loc=None):
        """
        Update internal state from sensor inputs
        """

        if att:
            self.CURRENT_STATE["heading"] = att.get("heading")
            self.CURRENT_STATE["roll"] = att.get("roll")
            self.CURRENT_STATE["pitch"] = att.get("pitch")

            calibration = self._normalize_calibration(att.get("cal"))
            self.CURRENT_STATE["cal"] = calibration
            self.CURRENT_STATE["cal_valid"] = calibration is not None

        if loc:
            fix = loc.get("fix", False) is True
            lat_e6 = loc.get("lat_e6")
            lon_e6 = loc.get("lon_e6")

            valid_e6 = (
                fix
                and isinstance(lat_e6, int)
                and not isinstance(lat_e6, bool)
                and isinstance(lon_e6, int)
                and not isinstance(lon_e6, bool)
                and -90000000 <= lat_e6 <= 90000000
                and -180000000 <= lon_e6 <= 180000000
            )

            if valid_e6:
                self.CURRENT_STATE["lat_e6"] = lat_e6
                self.CURRENT_STATE["lon_e6"] = lon_e6
                self.CURRENT_STATE["lat"] = lat_e6 / 1000000.0
                self.CURRENT_STATE["lon"] = lon_e6 / 1000000.0
                self.CURRENT_STATE["coordinate_encoding"] = "E6"
                self.CURRENT_STATE["gps_fix"] = True
            else:
                lat = loc.get("lat")
                lon = loc.get("lon")
                valid_legacy = (
                    fix
                    and isinstance(lat, (int, float))
                    and not isinstance(lat, bool)
                    and isinstance(lon, (int, float))
                    and not isinstance(lon, bool)
                    and -90.0 <= float(lat) <= 90.0
                    and -180.0 <= float(lon) <= 180.0
                )

                self.CURRENT_STATE["lat_e6"] = None
                self.CURRENT_STATE["lon_e6"] = None
                self.CURRENT_STATE["lat"] = float(lat) if valid_legacy else None
                self.CURRENT_STATE["lon"] = float(lon) if valid_legacy else None
                self.CURRENT_STATE["coordinate_encoding"] = (
                    "LEGACY_FLOAT" if valid_legacy else "NONE"
                )
                self.CURRENT_STATE["gps_fix"] = bool(valid_legacy)

    def update_navigation(self, navigation):
        """Store advisory guidance separately from the established radio payload."""
        if not isinstance(navigation, dict):
            raise TypeError("navigation state must be a mapping")
        self.CURRENT_NAVIGATION = dict(navigation)

    def get_navigation_state(self):
        return dict(self.CURRENT_NAVIGATION)

    # ----------------------------------------------------------------------
    # SEQUENCE
    # ----------------------------------------------------------------------

    def next_seq(self):
        self.seq += 1
        return self.seq

    # ----------------------------------------------------------------------
    # MESSAGE BUILDERS
    # ----------------------------------------------------------------------

    def build_hb(self):
        return {
            "type": "HB",
            "node_id": self.NODE_ID,
            "seq": self.next_seq(),
            "p": {
                "f": self.CURRENT_STATE["gps_fix"],
                "imu": None
            }
        }

    def build_state(self):
        state = self.CURRENT_STATE
        if (self.state_compact_payload
                and state["coordinate_encoding"] == "E6"
                and state["lat_e6"] is not None
                and state["lon_e6"] is not None):
            # Short airtime: E6 integers are authoritative; f marks a valid fix.
            return {
                "type": "STATE",
                "node_id": self.NODE_ID,
                "seq": self.next_seq(),
                "p": {
                    "lat_e6": state["lat_e6"],
                    "lon_e6": state["lon_e6"],
                    "f": state["gps_fix"],
                },
            }
        return {
            "type": "STATE",
            "node_id": self.NODE_ID,
            "seq": self.next_seq(),
            "p": {
                # Authoritative E6 integer fields.
                "lat_e6": state["lat_e6"],
                "lon_e6": state["lon_e6"],

                # Transitional decimal fields retained for legacy receivers.
                "lat": state["lat"],
                "lon": state["lon"],
                "f": state["gps_fix"],
                "enc": state["coordinate_encoding"],
            }
        }

    @staticmethod
    def _normalize_calibration(calibration):
        """Return [SYS, GYR, ACC, MAG] or None without inventing values."""
        component_count = 4
        minimum_value = 0
        maximum_value = 3

        if not isinstance(calibration, (list, tuple)):
            return None
        if len(calibration) != component_count:
            return None

        normalized = []
        for value in calibration:
            try:
                integer_value = int(value)
            except (TypeError, ValueError):
                return None
            if not minimum_value <= integer_value <= maximum_value:
                return None
            normalized.append(integer_value)

        return normalized

    @staticmethod
    def _round_att_value(value):
        """Return a two-decimal LoRa value while preserving None as unavailable."""
        if value is None:
            return None
        return round(float(value), 2)

    def build_att(self):
        return {
            "type": "ATT",
            "node_id": self.NODE_ID,
            "seq": self.next_seq(),
            "p": {
                "h": self._round_att_value(self.CURRENT_STATE["heading"]),
                "r": self._round_att_value(self.CURRENT_STATE["roll"]),
                "p": self._round_att_value(self.CURRENT_STATE["pitch"]),
                "cal": self.CURRENT_STATE.get("cal"),
                "cv": self.CURRENT_STATE.get("cal_valid", False),
            },
        }

    # ----------------------------------------------------------------------
    # SEND (LOW-LEVEL)
    # ----------------------------------------------------------------------

    def set_rx_line_callback(self, callback):
        """Install an optional raw-line observer for FTM Shadow.

        The callback receives ``(line, rx_monotonic)``. It can be removed by
        passing None. Callback failures are isolated from operational radio I/O.
        """
        self._rx_line_callback = callback if callable(callback) else None

    def _notify_rx_line(self, line, rx_mono=None):
        callback = self._rx_line_callback
        if callback is None or not line:
            return
        try:
            if rx_mono is None:
                rx_mono = self._rx_read_mono
            if rx_mono is None:
                rx_mono = self._seconds_now()
            callback(line, rx_mono)
        except Exception as error:
            print(f"[FTM SHADOW ERROR] RX callback: {error}")

    @staticmethod
    def _seconds_now():
        return time.monotonic()

    def poll_rx(self):
        """Nonblocking receive poll for Beacon/Fleet-Time shadow observation.

        The transaction lock is acquired without waiting. If a normal telemetry
        transaction owns the radio, that transaction remains authoritative and
        will dispatch any received BCN line itself.
        """
        if not self._radio_transaction_lock.acquire(blocking=False):
            return 0
        previous_timeout = self.ser.timeout
        try:
            self.ser.timeout = 0
            lines = self._collect_rx_lines()
            for line in lines:
                self._notify_rx_line(line)
                if not line.startswith("+RCV="):
                    print(f"[LORA RX UNASSIGNED] poll: {line}")
            return len(lines)
        except Exception as error:
            print(f"[FTM SHADOW ERROR] poll_rx: {error}")
            return 0
        finally:
            self.ser.timeout = previous_timeout
            self._radio_transaction_lock.release()

    def _collect_rx_lines(self):
        """Nonblocking byte collection, accepting CR, LF, or CRLF framing.

        Caller owns the transaction lock and has temporarily set timeout=0.
        Preserve fragments between reads; never reset the RX buffer silently.
        """
        count = min(int(self.ser.in_waiting), 4096)
        if count:
            chunk = self.ser.read(count)
            self._rx_read_mono = time.monotonic()   # stamp before any printing
            print(f"[LORA RX RAW] {chunk!r}")
            self._rx_buffer.extend(chunk)
        lines = []
        while True:
            positions = [p for p in (self._rx_buffer.find(b"\r"),
                                     self._rx_buffer.find(b"\n")) if p >= 0]
            if not positions:
                break
            pos = min(positions)
            line = bytes(self._rx_buffer[:pos]).decode("utf-8", errors="replace").strip()
            del self._rx_buffer[:pos + 1]
            if line:
                lines.append(line)
        if len(self._rx_buffer) > 8192:
            print(f"[LORA RX WARN] Oversized unterminated fragment: {bytes(self._rx_buffer)!r}")
            self._rx_buffer.clear()
        return lines

    def _read_radio_response(self):
        """Bounded polling; serial readline timeout cannot extend the deadline."""
        deadline = time.monotonic() + self.response_timeout_s

        while True:
            lines = self._collect_rx_lines()

            if lines:
                print(f"[LORA WAIT RX] lines={lines}")
            else:
                print(
                    f"[LORA WAIT] "
                    f"in_waiting={self.ser.in_waiting}"
                )

            terminal = None
            for response in lines:
                self._notify_rx_line(response)
                print(f"[LORA RX LINE] {response}")
                if terminal is None and (response == "+OK" or response.startswith("+ERR")):
                    terminal = response
                else:
                    print(f"[LORA INFO] Nonterminal/extra response: {response}")

                print(
                    f"[LORA RESPONSE CLASSIFY] "
                    f"response={response}"
                )

            if terminal is not None:
                return terminal
            remaining = deadline - time.monotonic()

            if remaining <= 0:
                if self._rx_buffer:
                    print(f"[LORA RX PARTIAL] {bytes(self._rx_buffer)!r}")

                print(
                    f"[LORA RESPONSE TIMEOUT] "
                    f"waited={self.response_timeout_s}s "
                    f"buffer_len={len(self._rx_buffer)}"
                )

                return "TIMEOUT"

            time.sleep(min(0.005, remaining))

    def _count_radio(self, field, message_type):
        self.radio_counters[field] += 1
        bucket = self.radio_by_type.get(message_type)
        if bucket is not None and field in bucket:
            bucket[field] += 1

    def _print_radio_summary(self, final=False):
        label = "LORA_QOS_FINAL" if final else "LORA_QOS"
        c = self.radio_counters
        parts = []
        for name in ("ATT", "STATE", "HB", "FS"):
            b = self.radio_by_type[name]
            parts.append(f"{name}={b['attempted']}/{b['accepted']}/{b['timeout']}/{b['rejected']}/{b['write_incomplete']}/{b['io_error']}")
        print(f"[{label}] attempted={c['attempted']} accepted={c['accepted']} "
              f"timeout={c['timeout']} rejected={c['rejected']} "
              f"write_incomplete={c['write_incomplete']} io_error={c['io_error']} "
              f"retries={c['retries']} last_status={self.last_tx_status} "
              f"last_response={self.last_tx_response} "
              "per_type_attempted/accepted/timeout/rejected/write/io=" + ",".join(parts))

    def _report_radio_if_due(self):
        now = time.monotonic()
        if now >= self._next_radio_report:
            self._print_radio_summary(final=False)
            while self._next_radio_report <= now:
                self._next_radio_report += self._radio_report_interval_s

    def final_radio_summary(self):
        self._print_radio_summary(final=True)

    def _send_payload_transaction(self, payload, message_type, sequence):
        """Single runtime owner. Timeout is ambiguous: do not resend that frame.

        +OK is local module acceptance, NOT Base Station delivery confirmation.
        RYLR replies have no sequence ID; very late replies remain an attribution
        limitation. Available pre-existing replies are logged before each write.
        """
        payload_bytes = payload.encode("utf-8")
        command = f"AT+SEND={self.BASE_ADDR},{len(payload_bytes)},{payload}\r\n".encode("utf-8")
        with self._radio_transaction_lock:
            previous_timeout = self.ser.timeout
            started = time.monotonic()
            try:
                self.ser.timeout = 0
                for attempt in range(self.max_retries + 1):
                    self._count_radio("attempted", message_type)
                    if attempt > 0:
                        self.radio_counters["retries"] += 1
                    for old in self._collect_rx_lines():
                        self._notify_rx_line(old)
                        print(f"[LORA RX UNASSIGNED] Before send: {old}")
                    print(f"[LORA SEND] type={message_type} seq={sequence} "
                          f"attempt={attempt+1} bytes={len(payload_bytes)} command={command.decode().strip()}")

                    print(
                        f"[SERIAL INFO] "
                        f"port={getattr(self.ser, 'port', 'UNKNOWN')} "
                        f"baud={getattr(self.ser, 'baudrate', 'UNKNOWN')}"
                    )

                    written = self.ser.write(command)

                    print(
                        f"[SERIAL WRITE] "
                        f"requested={len(command)} "
                        f"written={written}"
                    )

                    if written != len(command):
                        self.last_tx_status = "WRITE_INCOMPLETE"
                        self.last_tx_response = f"WRITE_INCOMPLETE:{written}/{len(command)}"
                        self._count_radio("write_incomplete", message_type)
                        print(f"[TX ERROR] Incomplete write {written}/{len(command)}; not retrying")
                        return False

                    # Do not flush(): write_timeout does not bound flush().
                    # Read the actual RYLR998 response. Never synthesize +OK.
                    response = self._read_radio_response()
                    self.last_tx_response = response
                    print(f"[SERIAL RX RESULT] response={response} in_waiting={self.ser.in_waiting}")
                    print(f"[LORA RESPONSE] {response}")
                    if response == "+OK":
                        self.last_tx_status = "LOCAL_ACCEPTED"
                        self._count_radio("accepted", message_type)
                        print(f"[LORA ACCEPTED] type={message_type} seq={sequence} local_only=True")
                        return True
                    if response == "TIMEOUT":
                        self.last_tx_status = "DELIVERY_UNKNOWN"
                        self._count_radio("timeout", message_type)
                        print(f"[LORA UNCONFIRMED] type={message_type} seq={sequence} "
                              "local_response_missing; delivery UNKNOWN; no retransmission")
                        return False
                    self.last_tx_status = "LOCAL_REJECTED"
                    self._count_radio("rejected", message_type)
                    print(f"[LORA REJECTED] type={message_type} seq={sequence} response={response}")
                    if attempt < self.max_retries and response in self.retryable_responses:
                        print(f"[LORA RETRY] Explicit error {response}; delay={self.retry_delay_s}s")
                        time.sleep(self.retry_delay_s)
                        continue
                    return False
            except Exception as exc:
                self.last_tx_status = "IO_ERROR_DELIVERY_UNKNOWN"
                self.last_tx_response = f"EXCEPTION:{type(exc).__name__}"
                self._count_radio("io_error", message_type)
                print(f"[TX ERROR] type={message_type} seq={sequence} error={exc}; no blind retry")
                return False

            finally:
                self.ser.timeout = previous_timeout

                elapsed_s = time.monotonic() - started
                elapsed_ms = elapsed_s * 1000.0

                self.last_tx_detail = {
                    "type": message_type,
                    "seq": sequence,
                    "status": self.last_tx_status,
                    "response": self.last_tx_response,
                    "duration_s": round(elapsed_s, 3),
                    "duration_ms": round(elapsed_ms, 1),
                }

                # ----------------------------------------------------------
                # Transport Statistics
                # ----------------------------------------------------------

                self.transport_stats["count"] += 1
                self.transport_stats["total_ms"] += elapsed_ms
                self.transport_stats["max_ms"] = max(
                    self.transport_stats["max_ms"],
                    elapsed_ms,
                )

                bucket = self.transport_stats.get(message_type)

                if bucket is not None:
                    bucket["count"] += 1
                    bucket["total_ms"] += elapsed_ms
                    bucket["max_ms"] = max(
                        bucket["max_ms"],
                        elapsed_ms,
                    )

                print(
                    f"[LORA TRANSACTION] "
                    f"type={message_type} "
                    f"seq={sequence} "
                    f"status={self.last_tx_status} "
                    f"duration_ms={elapsed_ms:.1f}"
                )

                self._report_radio_if_due()

                # ----------------------------------------------------------
                # Periodic Statistics Dump
                # ----------------------------------------------------------

                if self.transport_stats["count"] % 25 == 0:

                    overall_avg = (
                        self.transport_stats["total_ms"]
                        / self.transport_stats["count"]
                    )

                    print("\n================ TRANSPORT STATS ================")

                    print(
                        f"TOTAL "
                        f"count={self.transport_stats['count']} "
                        f"avg_ms={overall_avg:.1f} "
                        f"max_ms={self.transport_stats['max_ms']:.1f}"
                    )

                    for name in ("ATT", "STATE", "HB", "FS"):

                        b = self.transport_stats[name]

                        if b["count"] == 0:
                            continue

                        avg = b["total_ms"] / b["count"]

                        print(
                            f"{name:<6} "
                            f"count={b['count']:<5} "
                            f"avg_ms={avg:.1f} "
                            f"max_ms={b['max_ms']:.1f}"
                        )

                    print("=================================================\n")

        return False

    def send_lora(self, msg: dict):
        """Serialize and transmit one JSON telemetry message."""
        payload = json.dumps(msg, separators=(",", ":"))
        return self._send_payload_transaction(
            payload=payload,
            message_type=str(msg.get("type", "UNKNOWN")),
            sequence=msg.get("seq", "?"),
        )

    def send_text_frame(self, frame, message_type="FS", sequence="?"):
        """Transmit a compact text frame through the shared radio owner."""
        return self._send_payload_transaction(
            payload=str(frame),
            message_type=str(message_type),
            sequence=sequence,
        )

    # ----------------------------------------------------------------------
    # TRANSMIT API (CALLED BY MAIN)
    # ----------------------------------------------------------------------

    def send_hb(self):
        return self.send_lora(self.build_hb())

    def send_state(self):
        print("[AMU TX CONFIRM] send_state() called")
        return self.send_lora(self.build_state())

    def send_att(self):
        print("[AMU TX CONFIRM] send_att() called")
        return self.send_lora(self.build_att())
