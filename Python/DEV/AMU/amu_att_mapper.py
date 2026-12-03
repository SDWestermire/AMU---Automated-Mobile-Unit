#!/usr/bin/env python3
# ============================================================================
# File: amu_att_mapper.py
# Version: 7.0.0.1
# Date: 8 October 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola
# Status: IN DEVELOPMENT - CALIBRATION-PRESERVING ATT MAPPER
#
# Purpose:
# - Preserve BNO055 calibration evidence from Pico ATT telemetry through the
#   AMU compact LoRa ATT contract.
# - Maintain backward compatibility with existing h/r/p compact fields.
# - Distinguish missing calibration from explicit [0, 0, 0, 0].
# - Provide conservative IMU readiness fields for Fleet Status generation.
#
# Locked calibration order:
#     cal[0] = SYS
#     cal[1] = GYR
#     cal[2] = ACC
#     cal[3] = MAG
# ============================================================================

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

IMU_STATE_INIT = "INIT"
IMU_STATE_OFFLINE = "OFFLINE"
IMU_STATE_UNKNOWN = "UNKNOWN"
IMU_STATE_CALIBRATING = "CALIBRATING"
IMU_STATE_DEGRADED = "DEGRADED"
IMU_STATE_READY = "READY"

ATT_TYPE = "ATT"


def normalize_calibration(calibration):
    """Return [SYS, GYR, ACC, MAG] or None without inventing values."""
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


def extract_attitude_values(pico_message):
    """Accept current Pico ATT names and compact names during transition."""
    if not isinstance(pico_message, dict):
        raise TypeError("Pico ATT message must be a dictionary")

    source_payload = pico_message.get("p")
    if not isinstance(source_payload, dict):
        source_payload = pico_message

    heading = source_payload.get("heading", source_payload.get("h"))
    roll = source_payload.get("roll", source_payload.get("r"))
    pitch = source_payload.get("pitch", source_payload.get("p"))
    calibration = normalize_calibration(source_payload.get("cal"))

    return heading, roll, pitch, calibration


def map_attitude_message(pico_message, node_id, sequence=None):
    """
    Map Pico ATT to compact LoRa ATT while preserving calibration.

    Existing consumers retain h/r/p. New consumers receive:
        cal = [SYS, GYR, ACC, MAG] or None
        cv  = calibration evidence present and valid
    """
    if pico_message.get("type") not in (None, ATT_TYPE):
        raise ValueError("Expected ATT message")

    heading, roll, pitch, calibration = extract_attitude_values(pico_message)

    if sequence is None:
        sequence = pico_message.get("seq")

    return {
        "type": ATT_TYPE,
        "node_id": str(node_id),
        "seq": sequence,
        "p": {
            "h": heading,
            "r": roll,
            "p": pitch,
            "cal": calibration,
            "cv": calibration is not None,
        },
    }


def evaluate_calibration_state(calibration):
    """Classify calibration evidence without promoting missing data."""
    normalized = normalize_calibration(calibration)

    if normalized is None:
        return IMU_STATE_UNKNOWN

    if normalized == [
        CALIBRATION_MIN_VALUE,
        CALIBRATION_MIN_VALUE,
        CALIBRATION_MIN_VALUE,
        CALIBRATION_MIN_VALUE,
    ]:
        return IMU_STATE_CALIBRATING

    if all(value == CALIBRATION_MAX_VALUE for value in normalized):
        return IMU_STATE_READY

    return IMU_STATE_DEGRADED


def calibration_navigation_ready(calibration):
    """Apply named minimum calibration thresholds for navigation readiness."""
    normalized = normalize_calibration(calibration)

    if normalized is None:
        return False

    return (
        normalized[CAL_SYS_INDEX] >= IMU_NAV_MIN_SYS_CAL
        and normalized[CAL_GYR_INDEX] >= IMU_NAV_MIN_GYR_CAL
        and normalized[CAL_ACC_INDEX] >= IMU_NAV_MIN_ACC_CAL
        and normalized[CAL_MAG_INDEX] >= IMU_NAV_MIN_MAG_CAL
    )


def build_imu_fleet_status(attitude_fresh, attitude_data_valid, calibration):
    """
    Build conservative Fleet Status IMU fields.

    imu=1 means fresh, usable attitude data exists.
    conf=1 means the calibration threshold for navigation is satisfied.
    """
    if not attitude_fresh:
        return {
            "imu": 0,
            "conf": 0,
            "imu_state": IMU_STATE_OFFLINE,
        }

    if not attitude_data_valid:
        return {
            "imu": 0,
            "conf": 0,
            "imu_state": IMU_STATE_DEGRADED,
        }

    imu_state = evaluate_calibration_state(calibration)
    navigation_ready = calibration_navigation_ready(calibration)

    return {
        "imu": 1,
        "conf": 1 if navigation_ready else 0,
        "imu_state": imu_state,
    }
