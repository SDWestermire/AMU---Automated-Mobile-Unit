#!/usr/bin/env python3
# ============================================================================
# File: base_station_att_parser.py
# Version: 7.0.0.1
# Date: 8 October 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola
# Status: IN DEVELOPMENT - CALIBRATION-PRESERVING BASE STATION PARSER
# ============================================================================

CALIBRATION_COMPONENT_COUNT = 4
CALIBRATION_MIN_VALUE = 0
CALIBRATION_MAX_VALUE = 3
CAL_SYS_INDEX = 0
CAL_GYR_INDEX = 1
CAL_ACC_INDEX = 2
CAL_MAG_INDEX = 3

ATT_CSV_FIELDS = (
    "heading", "roll", "pitch", "cal_sys", "cal_gyr",
    "cal_acc", "cal_mag", "cal_present",
)


def normalize_calibration(calibration):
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


def parse_attitude_payload(payload):
    if not isinstance(payload, dict):
        raise TypeError("ATT payload must be a dictionary")

    calibration = normalize_calibration(payload.get("cal"))
    cal_present = calibration is not None

    return {
        "heading": payload.get("h", payload.get("heading")),
        "roll": payload.get("r", payload.get("roll")),
        "pitch": payload.get("p", payload.get("pitch")),
        "cal": calibration,
        "cal_sys": calibration[CAL_SYS_INDEX] if cal_present else None,
        "cal_gyr": calibration[CAL_GYR_INDEX] if cal_present else None,
        "cal_acc": calibration[CAL_ACC_INDEX] if cal_present else None,
        "cal_mag": calibration[CAL_MAG_INDEX] if cal_present else None,
        "cal_present": cal_present,
    }


def parse_attitude_message(message):
    if not isinstance(message, dict):
        raise TypeError("ATT message must be a dictionary")
    if message.get("type") != "ATT":
        raise ValueError("Expected ATT message")

    parsed = parse_attitude_payload(message.get("p", {}))
    parsed.update({
        "type": "ATT",
        "node_id": message.get("node_id"),
        "seq": message.get("seq"),
    })
    return parsed


def attitude_csv_values(parsed_attitude):
    return {field: parsed_attitude.get(field) for field in ATT_CSV_FIELDS}
