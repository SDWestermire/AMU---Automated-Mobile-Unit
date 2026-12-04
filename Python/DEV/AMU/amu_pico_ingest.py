#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: amu_pico_ingest.py
# Version: 6.2.0.0 DEV - EXTRACTED FROM main_amu.py 6.1.6.1
# Date: 6 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Purpose: Single Pico CDC reader. Parses NDJSON, logs every message, and
# feeds the transport and FS state. Includes E6/legacy location normalization.
# Behavior is unchanged from main_amu.py 6.1.6.1.

import json
import time
from amu_logger import AMULogger


def init_logger(cfg):
    try:
        return AMULogger(cfg)
    except TypeError:
        return AMULogger(cfg.get("log_directory", "./logs"))


def log_message(logger, msg):
    try:
        for method in ("log", "write", "log_line"):
            if hasattr(logger, method):
                getattr(logger, method)(msg)
                break
    except Exception as error:
        print(f"[LOGGER WARN] {error}")


def parse_pico_line(raw):
    try:
        msg = json.loads(raw.strip())
        return msg if isinstance(msg, dict) else None
    except (ValueError, TypeError):
        return None


def is_valid_e6(lat_e6, lon_e6, fix):
    return (fix is True and isinstance(lat_e6, int) and not isinstance(lat_e6, bool)
            and isinstance(lon_e6, int) and not isinstance(lon_e6, bool)
            and -90000000 <= lat_e6 <= 90000000
            and -180000000 <= lon_e6 <= 180000000)


def normalize_location_fields(source, fix_key="fix"):
    source = source if isinstance(source, dict) else {}
    fix = source.get(fix_key, False) is True
    lat_e6, lon_e6 = source.get("lat_e6"), source.get("lon_e6")
    result = {key: source.get(key) for key in (
        "source", "utc", "fix_quality", "satellites", "hdop",
        "code_version", "gps_parser_version")}
    result.update(lat_e6=None, lon_e6=None, lat=None, lon=None,
                  fix=False, coordinate_encoding="NONE")
    if is_valid_e6(lat_e6, lon_e6, fix):
        result.update(lat_e6=lat_e6, lon_e6=lon_e6,
                      lat=lat_e6 / 1000000.0, lon=lon_e6 / 1000000.0,
                      fix=True, coordinate_encoding="E6_MICRODEGREES")
    else:
        lat, lon = source.get("lat"), source.get("lon")
        if (fix and isinstance(lat, (int, float)) and not isinstance(lat, bool)
                and isinstance(lon, (int, float)) and not isinstance(lon, bool)
                and -90 <= lat <= 90 and -180 <= lon <= 180):
            result.update(lat=float(lat), lon=float(lon), fix=True,
                          coordinate_encoding="LEGACY_FLOAT")
    return result


def normalize_state_payload_to_loc(msg):
    return normalize_location_fields(msg.get("p", {}), fix_key="f")


def pico_listener(
    pico,
    logger,
    transport,
    fs_transport,
    stop_event=None,
    command_client=None,
    guidance=None,
):
    print("[AMU] Pico listener active")

    def update_guidance():
        if guidance is None:
            return
        try:
            navigation = guidance.calculate(time.monotonic())
        except ValueError as error:
            print(f"[GUIDANCE WARN] invalid sensor input: {error}")
            navigation = {
                "state": "INVALID_INPUT",
                "waypoint_index": guidance.waypoint_index,
                "bearing_deg": None,
                "heading_error_deg": None,
                "distance_m": None,
                "motion_enabled": False,
            }
        transport.update_navigation(navigation)

    while stop_event is None or not stop_event.is_set():
        try:
            raw = pico.readline().decode("utf-8", errors="ignore").strip()
            if not raw:
                continue
            print(f"[RAW CDC] {raw}")
            msg = parse_pico_line(raw)
            if not msg:
                continue
            log_message(logger, msg)
            kind = msg.get("type")
            if kind == "ATT":
                transport.update_state(att=msg)
                if guidance is not None:
                    guidance.update_heading(msg.get("heading"), time.monotonic())
                fs_transport.update_sensors(
                    heading=msg.get("heading"), roll=msg.get("roll"),
                    pitch=msg.get("pitch"), calibration=msg.get("cal"), gps_fix=None)
                update_guidance()
            elif kind in ("LOC", "STATE"):
                loc = (normalize_location_fields(msg) if kind == "LOC"
                       else normalize_state_payload_to_loc(msg))
                transport.update_state(loc=loc)
                if guidance is not None:
                    guidance.update_location(loc, time.monotonic())
                if kind == "LOC" and loc["coordinate_encoding"] == "E6_MICRODEGREES":
                    print(f"[AMU GPS E6] lat_e6={loc['lat_e6']} lon_e6={loc['lon_e6']} fix={loc['fix']}")
                fs_transport.update_sensors(heading=None, gps_fix=loc.get("fix", False))
                update_guidance()
            elif kind == "ACK" and command_client is not None:
                if command_client.handle_ack(msg) is None:
                    print(f"[AMU CDC WARN] unmatched command ACK seq={msg.get('seq')}")
        except Exception as error:
            if stop_event is not None and stop_event.is_set():
                break
            print(f"[PICO ERROR] {error}")
            time.sleep(0.10)
