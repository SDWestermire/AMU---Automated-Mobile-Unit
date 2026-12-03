#!/usr/bin/env python3
# ============================================================================
# File: test_calibration_mapper.py
# Version: 7.0.0.1
# Date: 8 October 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola
# Status: DEVELOPMENT TEST
# ============================================================================

from amu_att_mapper import (
    IMU_STATE_CALIBRATING,
    IMU_STATE_READY,
    IMU_STATE_UNKNOWN,
    build_imu_fleet_status,
    map_attitude_message,
)
from base_station_att_parser import parse_attitude_message


def run_tests():
    full = {
        "type": "ATT",
        "seq": 10,
        "heading": 176.25,
        "roll": 2.5,
        "pitch": 3.0,
        "cal": [3, 3, 3, 3],
    }
    mapped_full = map_attitude_message(full, node_id="3")
    parsed_full = parse_attitude_message(mapped_full)
    status_full = build_imu_fleet_status(True, True, parsed_full["cal"])

    assert mapped_full["p"]["cal"] == [3, 3, 3, 3]
    assert mapped_full["p"]["cv"] is True
    assert parsed_full["cal_present"] is True
    assert parsed_full["cal_sys"] == 3
    assert status_full["imu_state"] == IMU_STATE_READY
    assert status_full["conf"] == 1

    zero = dict(full)
    zero["seq"] = 11
    zero["cal"] = [0, 0, 0, 0]
    mapped_zero = map_attitude_message(zero, node_id="3")
    parsed_zero = parse_attitude_message(mapped_zero)
    status_zero = build_imu_fleet_status(True, True, parsed_zero["cal"])

    assert mapped_zero["p"]["cal"] == [0, 0, 0, 0]
    assert mapped_zero["p"]["cv"] is True
    assert status_zero["imu_state"] == IMU_STATE_CALIBRATING
    assert status_zero["conf"] == 0

    missing = dict(full)
    missing["seq"] = 12
    missing.pop("cal")
    mapped_missing = map_attitude_message(missing, node_id="3")
    parsed_missing = parse_attitude_message(mapped_missing)
    status_missing = build_imu_fleet_status(True, True, parsed_missing["cal"])

    assert mapped_missing["p"]["cal"] is None
    assert mapped_missing["p"]["cv"] is False
    assert parsed_missing["cal_present"] is False
    assert parsed_missing["cal_sys"] is None
    assert status_missing["imu_state"] == IMU_STATE_UNKNOWN
    assert status_missing["conf"] == 0

    malformed = dict(full)
    malformed["seq"] = 13
    malformed["cal"] = [3, 3]
    mapped_malformed = map_attitude_message(malformed, node_id="3")
    parsed_malformed = parse_attitude_message(mapped_malformed)

    assert mapped_malformed["p"]["cal"] is None
    assert mapped_malformed["p"]["cv"] is False
    assert parsed_malformed["cal_present"] is False

    legacy = {
        "type": "ATT",
        "node_id": "4",
        "seq": 120,
        "p": {"h": 0.0, "r": -4.69, "p": 1.38},
    }
    parsed_legacy = parse_attitude_message(legacy)

    assert parsed_legacy["heading"] == 0.0
    assert parsed_legacy["cal"] is None
    assert parsed_legacy["cal_present"] is False

    print("PASS: calibration mapper and parser tests")


if __name__ == "__main__":
    run_tests()
