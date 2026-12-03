#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: amu_config.py
# Version: 6.2.0.0 DEV - EXTRACTED FROM main_amu.py 6.1.6.1
# Date: 6 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Purpose: AMU configuration loading and scheduler policy derivation.
# Behavior is unchanged from main_amu.py 6.1.6.1.
# Known carried-over defect (review F-03): radio_guard_s is read from the top
# level of the YAML, but the YAML nests it under telemetry:. The effective
# guard therefore falls back to the legacy tx_interval. Not changed here.

import math
import yaml

CONFIG_FILE = "botcar_config.yaml"


def load_config(path=CONFIG_FILE):
    with open(path, "r") as stream:
        cfg = yaml.safe_load(stream)
    if not isinstance(cfg, dict):
        raise ValueError("AMU configuration must be a mapping")
    return cfg


def positive_seconds(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive number")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be finite and greater than zero")
    return result


def scheduler_policy(cfg):
    telemetry = cfg.get("telemetry") or {}
    intervals = telemetry.get("intervals") or {}
    guard = positive_seconds(
        cfg.get("radio_guard_s", cfg.get("tx_interval", 0.20)), "radio_guard_s")
    periods = {
        "ATT": intervals.get("att_interval_s", cfg.get("att_interval_s", 1.3)),
        "STATE": intervals.get("state_interval_s", cfg.get("pos_interval_s", 1.0)),
        "FS": intervals.get("fs_interval_s", cfg.get("hb_interval_s", 30.0)),
        "HB": intervals.get("hb_interval_s", cfg.get("hb_interval_s", 30.0)),
    }
    return guard, {key: positive_seconds(value, key) for key, value in periods.items()}
