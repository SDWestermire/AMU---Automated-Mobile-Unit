#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
base_station.py
Version: 6.3.3.1 DEV (SOURCE-LABELLED CONSOLE PRESENTATION)
Date: 11 October 2026
Creator: Steven Westermire
Assisted-by: Microsoft 365 Copilot Nikola

Purpose:
- Load Base Station YAML configuration
- Open RYLR998 serial radio
- Receive parsed +RCV frames from transport_rx_base_station.read_messages()
- Parse modern FS / STATE / ATT / HB JSON telemetry
- Display authoritative E6 telemetry and six-decimal coordinates to console
- Write LOSSLESS JSONL and E6-normalized CSV telemetry files

Notes:
- This module does not modify legacy baseline code.
- Logger compatibility is preserved with logger.MessageLogger(filename).
- E6 coordinates take precedence; legacy float-only messages remain supported.
- Radio source and embedded node identity mismatches are flagged.
- RYLR998 startup commands use bounded retry and named settling delays.
- ATT calibration evidence is preserved in display and CSV output.
- DEV presentation-only patch: timestamp, node, type, sequence, radio source.
- Radio initialization, receive loop, parsers, JSONL and CSV writers unchanged.
- Console timestamps are display time, not source freshness evidence.
- Startup receive preservation and stale/offline alerts remain separate tasks.
"""

import os
import csv
import time
import json
import serial
import yaml
from datetime import datetime

from transport_rx_base_station import read_messages
from base_station_logger import MessageLogger
from base_station_att_parser import attitude_csv_values, parse_attitude_message


# ==========================================================
# RADIO CONTROL CONSTANTS
# ==========================================================
RADIO_STARTUP_SETTLE_S = 1.0
RADIO_COMMAND_SETTLE_S = 0.50
RADIO_COMMAND_RETRY_COUNT = 3
RADIO_COMMAND_RETRY_DELAY_S = 0.50
RADIO_RESPONSE_TIMEOUT_S = 2.0

# ==========================================================
# CONFIG LOADER
# ==========================================================

def load_config(path="baseStation_config.yaml"):
    with open(path, "r") as f:
        return yaml.safe_load(f)


# ==========================================================
# CONFIG HELPERS
# ==========================================================

def _yn_to_bool(value, default=False):
    """Accept Y/N strings or real booleans."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().upper() == "Y"
    return default


# ==========================================================
# RADIO INIT
# ==========================================================

def _send_radio_command(ser, command, response_timeout=RADIO_RESPONSE_TIMEOUT_S):
    """Send one RYLR998 command and require +OK."""
    print(f"[RADIO TX] {command}")
    ser.write((command + "\r\n").encode("ascii"))
    ser.flush()

    deadline = time.monotonic() + response_timeout
    responses = []

    while time.monotonic() < deadline:
        raw = ser.readline()
        if not raw:
            continue

        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue

        responses.append(line)
        print(f"[RADIO RX] {line}")

        if line == "+OK":
            return responses

        if line.startswith("+ERR"):
            raise RuntimeError(f"RYLR998 rejected {command}: {line}")

    detail = "; ".join(responses) if responses else "no response"
    raise TimeoutError(f"RYLR998 did not acknowledge {command}: {detail}")


def _send_radio_command_with_retry(ser, command):
    """Send one command with bounded retry and deterministic pacing."""
    last_error = None

    for attempt_number in range(1, RADIO_COMMAND_RETRY_COUNT + 1):
        try:
            _send_radio_command(ser, command)
            return
        except (TimeoutError, RuntimeError) as error:
            last_error = error
            print(
                f"[RADIO WARN] Attempt {attempt_number}/"
                f"{RADIO_COMMAND_RETRY_COUNT} failed for {command}: {error}"
            )

            if attempt_number < RADIO_COMMAND_RETRY_COUNT:
                ser.reset_input_buffer()
                time.sleep(RADIO_COMMAND_RETRY_DELAY_S)

    raise TimeoutError(
        f"RYLR998 command failed after {RADIO_COMMAND_RETRY_COUNT} "
        f"attempts: {command}; last error: {last_error}"
    )


def init_radio(cfg):
    """Open and deterministically configure the Base Station RYLR998."""
    print("[INIT] Opening serial port...")
    port = cfg.get("serial_port", "/dev/ttyS0")
    baud = int(cfg.get("baud_rate", 115200))
    timeout = float(cfg.get("timeout", 1))
    address = int(cfg.get("base_address", 1001))
    network_id = int(cfg.get("network_id", 6))
    band = int(cfg.get("band", 915000000))

    ser = serial.Serial(
        port=port,
        baudrate=baud,
        timeout=timeout,
        write_timeout=RADIO_RESPONSE_TIMEOUT_S,
    )

    time.sleep(RADIO_STARTUP_SETTLE_S)
    ser.reset_input_buffer()
    ser.reset_output_buffer()

    print(
        f"[RADIO] Applying ADDRESS={address} "
        f"NETWORKID={network_id} BAND={band}"
    )

    commands = (
        f"AT+ADDRESS={address}",
        f"AT+NETWORKID={network_id}",
        f"AT+BAND={band}",
    )

    try:
        for command in commands:
            _send_radio_command_with_retry(ser, command)
            time.sleep(RADIO_COMMAND_SETTLE_S)
    except Exception:
        ser.close()
        raise

    print(
        f"[RADIO] READY on {port} at {baud} baud: "
        f"ADDRESS={address}, NETWORKID={network_id}, BAND={band}"
    )
    return ser

# ==========================================================
# LOGGING INIT
# ==========================================================

def init_logging(cfg):
    """
    Create per-run .log and .csv files.

    Returns:
        logger, csv_fh, csv_writer
    """
    log_dir = cfg.get("log_directory", "./logs")
    os.makedirs(log_dir, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    log_path = os.path.join(log_dir, f"base_station_{stamp}.log")
    csv_path = os.path.join(log_dir, f"base_station_{stamp}.csv")

    logger = MessageLogger(log_path)

    csv_fh = open(csv_path, "w", newline="", buffering=1)
    csv_writer = csv.writer(csv_fh)

    csv_writer.writerow([
        "timestamp",
        "type",
        "node_id",
        "seq",
        "state",
        "lat_e6",
        "lon_e6",
        "lat",
        "lon",
        "fix",
        "coordinate_encoding",
        "heading",
        "roll",
        "pitch",
        "cal_sys",
        "cal_gyr",
        "cal_acc",
        "cal_mag",
        "cal_present",
        "rssi",
        "snr",
        "source_address",
        "identity_match",
        "anomalies",
        "raw",
    ])

    print(f"[BASE] LOG enabled: {log_path}")
    print(f"[BASE] CSV enabled: {csv_path}")

    return logger, csv_fh, csv_writer


# ==========================================================
# MESSAGE PARSER
# ==========================================================

def _identity_status(parsed, from_addr):
    """Return identity match state and add a non-destructive anomaly marker."""
    node = parsed.get("node_id")
    if node in (None, "") or from_addr is None:
        return "UNKNOWN"
    match = str(node) == str(from_addr)
    if not match:
        parsed.setdefault("anomalies", []).append(
            f"NODE_SOURCE_MISMATCH:{node}!={from_addr}"
        )
    return "MATCH" if match else "MISMATCH"


def parse_message(msg):
    """Normalize FS or JSON telemetry while preserving E6 and radio metadata."""
    if not msg:
        return None

    payload = msg.get("data", "")
    from_addr = msg.get("from")
    anomalies = list(msg.get("rx_anomalies", []) or [])

    if isinstance(payload, str) and payload.startswith("FS|"):
        parts = payload.split("|")
        parsed = {
            "type": "FS",
            "node_id": parts[1] if len(parts) > 1 else "",
            "seq": parts[2] if len(parts) > 2 else "",
            "state": parts[3] if len(parts) > 3 else "",
            "raw": payload,
            "_from": from_addr,
            "_rssi": msg.get("rssi"),
            "_snr": msg.get("snr"),
            "_declared_length": msg.get("length"),
            "_actual_length": msg.get("actual_length"),
            "anomalies": anomalies,
        }
        for item in parts[4:]:
            if "=" in item:
                key, value = item.split("=", 1)
                parsed[key] = value
        parsed["identity_match"] = _identity_status(parsed, from_addr)
        return parsed

    if isinstance(payload, str) and payload.startswith("{"):
        try:
            parsed = json.loads(payload)
            parsed["_from"] = from_addr
            parsed["_rssi"] = msg.get("rssi")
            parsed["_snr"] = msg.get("snr")
            parsed["_declared_length"] = msg.get("length")
            parsed["_actual_length"] = msg.get("actual_length")
            parsed["raw"] = payload
            parsed["anomalies"] = anomalies
            parsed["identity_match"] = _identity_status(parsed, from_addr)
            return parsed
        except Exception as error:
            anomalies.append(f"JSON_PARSE_ERROR:{error}")
            return {
                "type": "UNKNOWN",
                "raw": payload,
                "_from": from_addr,
                "_rssi": msg.get("rssi"),
                "_snr": msg.get("snr"),
                "anomalies": anomalies,
                "identity_match": "UNKNOWN",
            }

    return None


# ==========================================================
# DISPLAY HELPERS
# ==========================================================

def _state_coordinates(payload):
    """Return normalized E6, decimal coordinates, fix, and encoding."""
    payload = payload if isinstance(payload, dict) else {}
    lat_e6 = payload.get("lat_e6")
    lon_e6 = payload.get("lon_e6")
    fix = payload.get("f", False) is True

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
        return lat_e6, lon_e6, lat_e6 / 1000000.0, lon_e6 / 1000000.0, True, "E6"

    lat = payload.get("lat")
    lon = payload.get("lon")
    if fix and isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        return None, None, float(lat), float(lon), True, "LEGACY_FLOAT"

    return None, None, None, None, False, "NONE"


def _console_text(value, default="?"):
    """ASCII, single-line console fields; never alter stored telemetry."""
    if value is None or value == "":
        return default
    text = str(value).encode("ascii", errors="backslashreplace").decode("ascii")
    return "".join(char if 32 <= ord(char) <= 126 else " " for char in text)


def _console_node(value):
    if value is None or value == "":
        return "AMU-?"
    text = _console_text(value)
    return "AMU-" + (text.zfill(2) if text.isdigit() else text)


def _console_number(value):
    if value is None or isinstance(value, bool):
        return "?"
    try:
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            return "?"
        return f"{number:.2f}"
    except (ValueError, TypeError, OverflowError):
        return _console_text(value)


def _console_flag(value):
    if value is True or value == 1 or value == "1":
        return "YES"
    if value is False or value == 0 or value == "0":
        return "NO"
    return "?" if value is None else _console_text(value)


def format_console_message(parsed, timestamp=None):
    """Presentation only: payload identity plus radio source on every line.

    Timestamp is local display time, not source sample time or latency proof.
    No stale/offline inference is introduced by this formatter.
    """
    if not parsed:
        return None
    stamp = timestamp or datetime.now().strftime("%H:%M:%S")
    node = parsed.get("node_id")
    source = parsed.get("_from")
    if node is None or node == "":
        node = source
    kind = _console_text(parsed.get("type"), "UNKNOWN")
    seq = _console_text(parsed.get("seq"))
    prefix = (f"{stamp} {_console_node(node):<7} {kind:<5} "
              f"#{seq:<4} SRC:{_console_text(source)}")
    identity = parsed.get("identity_match", "UNKNOWN")
    identity_note = ""
    if identity != "MATCH":
        identity_note = (f" ID:{_console_text(identity)} "
                         f"PAYLOAD:{_console_text(parsed.get('node_id'))} "
                         f"RADIO:{_console_text(source)}")
    payload = parsed.get("p")
    payload = payload if isinstance(payload, dict) else {}
    if kind == "ATT":
        attitude = parse_attitude_message(parsed)
        cal = attitude.get("cal")
        cal_text = ("/".join(_console_text(v) for v in cal)
                    if isinstance(cal, (list, tuple)) and len(cal) == 4 else "?")
        detail = (f"H:{_console_number(attitude.get('heading'))} "
                  f"R:{_console_number(attitude.get('roll'))} "
                  f"P:{_console_number(attitude.get('pitch'))} CAL:{cal_text} "
                  f"CAL_PRESENT:{_console_flag(attitude.get('cal_present'))}")
    elif kind == "STATE":
        lat_e6, lon_e6, lat, lon, fix, enc = _state_coordinates(payload)
        coordinates = f"LAT:{lat:.6f} LON:{lon:.6f}" if fix else "LAT:? LON:?"
        detail = f"{coordinates} FIX:{_console_flag(fix)} ENC:{enc}"
    elif kind == "FS":
        detail = (f"STATE:{_console_text(parsed.get('state'))} "
                  f"IMU:{_console_text(parsed.get('imu_state'))} "
                  f"IMU_PRESENT:{_console_flag(parsed.get('imu'))} "
                  f"GPS:{_console_flag(parsed.get('gps'))} "
                  f"CONF:{_console_flag(parsed.get('conf'))} "
                  f"ANOM_COUNT:{_console_text(parsed.get('anom'))}")
    elif kind == "HB":
        detail = (f"GPS_FIX:{_console_flag(payload.get('f'))} "
                  f"IMU:{_console_text(payload.get('imu'))}")
    else:
        detail = "RAW:" + _console_text(parsed.get("raw"), "<no payload>")
    anomalies = parsed.get("anomalies") or []
    anomaly_note = (" ANOM:" + ";".join(_console_text(x) for x in anomalies)
                    if anomalies else "")
    return f"{prefix} {detail}{identity_note}{anomaly_note}"


def display_message(parsed):
    """Print one source-labelled line; reception and raw logging unchanged."""
    line = format_console_message(parsed)
    if line is not None:
        print(line)


# ==========================================================
# LOG WRITE HELPERS
# ==========================================================

def write_json_log(logger, parsed):
    """
    Write JSONL using current logger.py implementation.

    logger.py exposes logger.file, so use that safely without assuming future
    method names.
    """
    try:
        logger.file.write(json.dumps(parsed) + "\n")
        logger.file.flush()
    except Exception as e:
        print(f"[LOG ERROR] {e}")


def write_csv_row(csv_writer, parsed):
    """Write one normalized E6-aware row to CSV."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    msg_type = parsed.get("type", "")
    node_id = parsed.get("node_id", parsed.get("_from", ""))
    seq = parsed.get("seq", "")
    state = parsed.get("state", "")

    lat_e6 = lon_e6 = lat = lon = fix = encoding = ""
    heading = roll = pitch = ""
    cal_sys = cal_gyr = cal_acc = cal_mag = cal_present = ""
    payload = parsed.get("p", {}) or {}

    if msg_type == "STATE":
        e6_lat, e6_lon, dec_lat, dec_lon, gps_fix, enc = _state_coordinates(payload)
        lat_e6 = "" if e6_lat is None else e6_lat
        lon_e6 = "" if e6_lon is None else e6_lon
        lat = "" if dec_lat is None else f"{dec_lat:.6f}"
        lon = "" if dec_lon is None else f"{dec_lon:.6f}"
        fix = gps_fix
        encoding = enc
    elif msg_type == "ATT":
        attitude = parse_attitude_message(parsed)
        attitude_csv = attitude_csv_values(attitude)
        heading = attitude_csv.get("heading", "")
        roll = attitude_csv.get("roll", "")
        pitch = attitude_csv.get("pitch", "")
        cal_sys = attitude_csv.get("cal_sys")
        cal_gyr = attitude_csv.get("cal_gyr")
        cal_acc = attitude_csv.get("cal_acc")
        cal_mag = attitude_csv.get("cal_mag")
        cal_present = attitude_csv.get("cal_present")
        cal_sys = "" if cal_sys is None else cal_sys
        cal_gyr = "" if cal_gyr is None else cal_gyr
        cal_acc = "" if cal_acc is None else cal_acc
        cal_mag = "" if cal_mag is None else cal_mag
        cal_present = "" if cal_present is None else cal_present

    anomalies = ";".join(parsed.get("anomalies", []) or [])
    try:
        csv_writer.writerow([
            ts, msg_type, node_id, seq, state,
            lat_e6, lon_e6, lat, lon, fix, encoding,
            heading, roll, pitch,
            cal_sys, cal_gyr, cal_acc, cal_mag, cal_present,
            parsed.get("_rssi", parsed.get("rssi", "")),
            parsed.get("_snr", parsed.get("snr", "")),
            parsed.get("_from", ""),
            parsed.get("identity_match", "UNKNOWN"),
            anomalies,
            parsed.get("raw", ""),
        ])
    except Exception as error:
        print(f"[CSV ERROR] {error}")


# ==========================================================
# MAIN LOOP
# ==========================================================

def run_base():
    print("[BASE] Starting Base Station...\n")

    cfg = load_config()
    ser = init_radio(cfg)

    mission_logging = _yn_to_bool(cfg.get("mission_logging", "Y"), default=True)
    csv_logging = _yn_to_bool(cfg.get("csv_logging", "Y"), default=True)

    logger = None
    csv_fh = None
    csv_writer = None

    if mission_logging or csv_logging:
        logger, csv_fh, csv_writer = init_logging(cfg)
    else:
        print("[BASE] Logging disabled by config")

    try:
        for msg in read_messages(ser=ser):
            parsed = parse_message(msg)

            if not parsed:
                continue

            display_message(parsed)

            # --------------------------------------------------
            # Step 5: write every successfully parsed message
            # after display.
            # --------------------------------------------------
            if mission_logging and logger:
                write_json_log(logger, parsed)

            if csv_logging and csv_writer:
                write_csv_row(csv_writer, parsed)

    except KeyboardInterrupt:
        print("[BASE] Shutdown requested")

    finally:
        try:
            if ser and ser.is_open:
                ser.close()
        except Exception:
            pass

        try:
            if logger and getattr(logger, "file", None):
                logger.file.close()
        except Exception:
            pass

        try:
            if csv_fh:
                csv_fh.close()
        except Exception:
            pass

        print("[BASE] Shutdown complete")


# ==========================================================
# ENTRY
# ==========================================================

if __name__ == "__main__":
    run_base()
