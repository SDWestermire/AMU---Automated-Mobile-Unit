#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ============================================================================
# File: slot_map.py
# Version: 1.0.0 DEV
# Date: 16 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# ============================================================================
"""
Single-source slot map: loader, validator, config merger and command line tool.

Why this exists
  The 14 s superframe geometry was copied into five YAML files (four AMU
  configs and the Base config) and had drifted (per-node 'enabled' flags,
  version numbers kept in two places). The FTM shadow beacon was then placed at
  4.25 s, inside AMU-04's window A. This module makes one file, slot_map.yaml,
  authoritative and refuses to run on a map that overlaps, lacks guard time or
  does not fit the beacon.

How it plugs in (no consumer changes)
  apply_slot_map(cfg, role=...) rewrites cfg["radio_timing"] into exactly the
  shape SlotTimingPolicy, SlotAttribution, SlottedLinkPolicy and FtmShadow
  already read. Behaviour keys that belong to a unit (mode,
  minimum_tx_budget_s, strict_window_messages, ...) stay in the unit config.

Command line
  python3 slot_map.py                          validate slot_map.yaml, show frame
  python3 slot_map.py --stamp                  recompute and write the fingerprint
  python3 slot_map.py --compare OLD.yaml       a changed map must bump version
  python3 slot_map.py --check-config A.yaml..  merge into each config, report drift
Exit status is 0 only when there are no errors.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys

try:
    import yaml
except ImportError:                                   # pragma: no cover
    yaml = None

SLOT_MAP_FILE = "slot_map.yaml"
ENV_PATH = "NAPI_SLOT_MAP"
NODE_MESSAGES = ("STATE", "ATT")
DEFAULT_RADIO = {"sf": 9, "bw_hz": 125000, "cr": 1, "preamble": 12}
BEACON_MAX_BYTES = 160          # = beacon_tx.MAX_BYTES
DEFAULT_LATE_LIMIT_S = 0.30     # = beacon_tx late_limit_s default
MIN_BEACON_MARGIN_S = 0.05
EPS = 1e-9


class SlotMapError(ValueError):
    """The slot map (or a config using it) is unusable. Never swallow this."""


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------

def _num(value, name):
    if isinstance(value, bool):
        raise SlotMapError("%s must be a number" % name)
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise SlotMapError("%s must be a number, got %r" % (name, value))
    if not math.isfinite(result):
        raise SlotMapError("%s must be finite" % name)
    return result


def _mapping(value, name):
    if not isinstance(value, dict):
        raise SlotMapError("%s must be a mapping" % name)
    return value


def lora_airtime_s(payload_bytes, sf=9, bw_hz=125000, cr=1, preamble=12,
                   crc=True, explicit_header=True):
    """Semtech time-on-air. Same formula as fleet_time_manager.lora_airtime_s;
    duplicated so this module has no dependencies (test_slot_map cross-checks)."""
    tsym = (2 ** sf) / float(bw_hz)
    de = 1 if tsym > 0.016 else 0
    ih = 0 if explicit_header else 1
    num = 8 * payload_bytes - 4 * sf + 28 + (16 if crc else 0) - 20 * ih
    symbols = 8 + max(math.ceil(num / (4.0 * (sf - 2 * de))) * (cr + 4), 0)
    return (preamble + 4.25) * tsym + symbols * tsym


def sample_beacon_bytes():
    """Wire size of a BCN with worst-realistic field widths (as beacon_tx builds it)."""
    p = {"v": 1, "ep": 999, "fn": 999999999, "ft": 9999999999999, "fl": 14000,
         "sm": 99, "m": "0" * 16}
    wire = json.dumps({"type": "BCN", "node_id": "BASE_1001", "seq": 99999, "p": p},
                      separators=(",", ":"))
    return len(wire.encode("utf-8"))


# ----------------------------------------------------------------------------
# Loading, fingerprint
# ----------------------------------------------------------------------------

def find_slot_map(path=None):
    """explicit path > $NAPI_SLOT_MAP > ./slot_map.yaml > next to this module."""
    candidates = [path, os.environ.get(ENV_PATH), SLOT_MAP_FILE,
                  os.path.join(os.path.dirname(os.path.abspath(__file__)), SLOT_MAP_FILE)]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def load_slot_map(path=None):
    """Return (slot_map_dict, absolute_path). Raises SlotMapError."""
    if yaml is None:
        raise SlotMapError("PyYAML is required to load %s" % SLOT_MAP_FILE)
    found = find_slot_map(path)
    if found is None:
        raise SlotMapError("%s not found (searched %s, $%s, ./, module dir)"
                           % (SLOT_MAP_FILE, path, ENV_PATH))
    with open(found, "r") as stream:
        doc = yaml.safe_load(stream)
    if not isinstance(doc, dict) or not isinstance(doc.get("slot_map"), dict):
        raise SlotMapError("%s must contain a top-level 'slot_map:' mapping" % found)
    return doc["slot_map"], found


def _norm(value):
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 6)
    if isinstance(value, dict):
        return {str(k): _norm(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_norm(v) for v in value]
    return str(value)


def fingerprint(sm):
    """16 hex chars of SHA-256 over the canonical content (fingerprint excluded)."""
    body = {k: v for k, v in sm.items() if k != "fingerprint"}
    text = json.dumps(_norm(body), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def stamp(path=None):
    """Rewrite the fingerprint line in place (comments are preserved)."""
    sm, found = load_slot_map(path)
    fp = fingerprint(sm)
    with open(found, "r") as stream:
        text = stream.read()
    new_text, count = re.subn(r'(?m)^(\s*fingerprint:\s*).*$', r'\g<1>"%s"' % fp, text, count=1)
    if count != 1:
        raise SlotMapError("no 'fingerprint:' line to update in %s" % found)
    with open(found, "w") as stream:
        stream.write(new_text)
    return fp


# ----------------------------------------------------------------------------
# Parsing and validation
# ----------------------------------------------------------------------------

def _parse(sm):
    """Normalise to floats and tuples. Raises SlotMapError on structural faults."""
    _mapping(sm, "slot_map")
    version = sm.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise SlotMapError("version must be an integer >= 1")
    superframe = _num(sm.get("superframe_s"), "superframe_s")
    if superframe <= 0:
        raise SlotMapError("superframe_s must be positive")
    guard = _num(sm.get("guard_s", 0.125), "guard_s")
    if guard < 0:
        raise SlotMapError("guard_s must not be negative")

    nodes = {}
    for node_id, data in _mapping(sm.get("nodes"), "nodes").items():
        node_id = str(node_id)
        if not node_id.isdigit():
            raise SlotMapError("node id %r must be a positive integer" % node_id)
        windows = []
        names = set()
        for index, item in enumerate(_mapping(data, "node %s" % node_id).get("windows") or []):
            label = "node %s window %d" % (node_id, index)
            _mapping(item, label)
            name = str(item.get("name", index))
            if name in names:
                raise SlotMapError("node %s has two windows named %r" % (node_id, name))
            names.add(name)
            start = _num(item.get("start_s"), label + " start_s")
            duration = _num(item.get("duration_s"), label + " duration_s")
            message = str(item.get("message", "")).upper()
            windows.append({"node": node_id, "name": name, "start_s": start,
                            "end_s": start + duration, "duration_s": duration,
                            "message": message})
        nodes[node_id] = windows

    def block(key, required=True):
        raw = sm.get(key)
        if raw is None:
            if required:
                raise SlotMapError("%s is required" % key)
            return None
        _mapping(raw, key)
        start = _num(raw.get("start_s"), key + ".start_s")
        duration = _num(raw.get("duration_s"), key + ".duration_s")
        return {"start_s": start, "duration_s": duration, "end_s": start + duration, "raw": raw}

    base = block("base_window")
    guard_block = block("final_guard")
    beacon = block("beacon_window", required=version >= 2)
    if beacon is not None:
        beacon["tx_offset_s"] = _num(beacon["raw"].get("tx_offset_s", 0.0),
                                     "beacon_window.tx_offset_s")
    return {"version": version, "superframe_s": superframe, "guard_s": guard,
            "nodes": nodes, "base": base, "final_guard": guard_block, "beacon": beacon}


def validate(sm, *, radio=None, beacon_bytes=None, beacon_max_bytes=BEACON_MAX_BYTES,
             late_limit_s=DEFAULT_LATE_LIMIT_S, check_fingerprint=True):
    """Return (errors, warnings), both lists of strings. Never raises on bad data."""
    errors, warnings = [], []
    try:
        p = _parse(sm)
    except SlotMapError as error:
        return ["structure: %s" % error], warnings

    sf, guard = p["superframe_s"], p["guard_s"]
    radio = dict(DEFAULT_RADIO, **(radio or {}))

    if check_fingerprint:
        recorded = str(sm.get("fingerprint", ""))
        actual = fingerprint(sm)
        if recorded != actual:
            errors.append("fingerprint is %r but content hashes to %r: the map changed "
                          "without 'python3 slot_map.py --stamp' (and a version bump)"
                          % (recorded, actual))

    reserved = []        # (start, end, label) that may never overlap each other
    tx_windows = []      # (start, end, label) that need guard time between them
    if not p["nodes"]:
        errors.append("no nodes defined")
    for node_id, windows in sorted(p["nodes"].items(), key=lambda kv: int(kv[0])):
        if not windows:
            errors.append("node %s has no windows" % node_id)
        for w in windows:
            label = "node %s window %s" % (node_id, w["name"])
            if w["duration_s"] <= 0:
                errors.append("%s: duration must be positive" % label)
            if w["start_s"] < 0 or w["end_s"] > sf + EPS:
                errors.append("%s (%.3f-%.3f) lies outside the %.3f s superframe"
                              % (label, w["start_s"], w["end_s"], sf))
            if w["message"] not in NODE_MESSAGES:
                errors.append("%s: message must be one of %s, got %r"
                              % (label, "/".join(NODE_MESSAGES), w["message"] or None))
            reserved.append((w["start_s"], w["end_s"], label))
            tx_windows.append((w["start_s"], w["end_s"], label))

    base, final_guard, beacon = p["base"], p["final_guard"], p["beacon"]
    for key, blk in (("base_window", base), ("final_guard", final_guard)):
        if blk["duration_s"] <= 0:
            errors.append("%s: duration must be positive" % key)
        if blk["start_s"] < 0 or blk["end_s"] > sf + EPS:
            errors.append("%s (%.3f-%.3f) lies outside the superframe"
                          % (key, blk["start_s"], blk["end_s"]))
        reserved.append((blk["start_s"], blk["end_s"], key))

    # No two reserved intervals may overlap.
    ordered = sorted(reserved)
    for (s1, e1, l1), (s2, e2, l2) in zip(ordered, ordered[1:]):
        if s2 < e1 - EPS:
            errors.append("OVERLAP: %s (%.3f-%.3f) and %s (%.3f-%.3f)"
                          % (l1, s1, e1, l2, s2, e2))

    if beacon is not None:
        tx_start = beacon["start_s"] + beacon["tx_offset_s"]
        if beacon["duration_s"] <= 0:
            errors.append("beacon_window: duration must be positive")
        if beacon["tx_offset_s"] < 0 or beacon["tx_offset_s"] >= beacon["duration_s"]:
            errors.append("beacon_window.tx_offset_s must be inside the window")
        for s, e, label in tx_windows:
            if beacon["start_s"] < e - EPS and s < beacon["end_s"] - EPS:
                errors.append("BEACON COLLISION: beacon_window (%.3f-%.3f) overlaps %s (%.3f-%.3f)"
                              % (beacon["start_s"], beacon["end_s"], label, s, e))
        if beacon["start_s"] < base["start_s"] - EPS or beacon["end_s"] > base["end_s"] + EPS:
            errors.append("beacon_window (%.3f-%.3f) must lie inside base_window (%.3f-%.3f): "
                          "the Base is the only transmitter allowed there"
                          % (beacon["start_s"], beacon["end_s"], base["start_s"], base["end_s"]))
        tx_windows.append((beacon["start_s"], beacon["end_s"], "beacon_window"))

        nominal = sample_beacon_bytes() if beacon_bytes is None else int(beacon_bytes)
        air = lora_airtime_s(nominal, **radio)
        end = tx_start + air
        margin = beacon["end_s"] - end
        if margin < -EPS:
            errors.append("beacon (%d B, %.3f s on air) ends at %.3f s, after beacon_window ends (%.3f s)"
                          % (nominal, air, end, beacon["end_s"]))
        elif margin < MIN_BEACON_MARGIN_S:
            warnings.append("beacon ends only %.3f s before beacon_window closes" % margin)
        worst = tx_start + float(late_limit_s) + lora_airtime_s(int(beacon_max_bytes), **radio)
        if worst > base["end_s"] + EPS:
            errors.append("worst-case beacon (late %.2f s, %d B) ends at %.3f s, past the Base "
                          "window end (%.3f s)" % (late_limit_s, beacon_max_bytes, worst, base["end_s"]))
        elif worst > beacon["end_s"] + EPS:
            warnings.append("worst-case beacon ends at %.3f s, past beacon_window but inside "
                            "the Base window" % worst)

    # Guard time between consecutive transmit windows, cyclic.
    tx_sorted = sorted(tx_windows)
    pairs = list(zip(tx_sorted, tx_sorted[1:]))
    if tx_sorted:
        first, last = tx_sorted[0], tx_sorted[-1]
        pairs.append((last, (first[0] + sf, first[1] + sf, first[2])))
    for (s1, e1, l1), (s2, e2, l2) in pairs:
        gap = s2 - e1
        if -EPS <= gap < guard - EPS:
            errors.append("GUARD: only %.3f s between %s and %s (guard_s is %.3f)"
                          % (gap, l1, l2, guard))
    return errors, warnings


def check_version_bump(old, new):
    """A changed map must carry a higher version. Returns (errors, warnings)."""
    errors, warnings = [], []

    def content(sm):                       # the version number itself is not "content"
        return fingerprint({k: v for k, v in sm.items() if k != "version"})

    changed = content(old) != content(new)
    old_v, new_v = old.get("version"), new.get("version")
    if changed and not (isinstance(old_v, int) and isinstance(new_v, int) and new_v > old_v):
        errors.append("content changed but version did not increase (%r -> %r)" % (old_v, new_v))
    if not changed and old_v != new_v:
        warnings.append("version changed (%r -> %r) with identical content" % (old_v, new_v))
    return errors, warnings


# ----------------------------------------------------------------------------
# Merge into a unit config
# ----------------------------------------------------------------------------

def to_radio_timing(sm, local=None, active_nodes=None):
    """Build the cfg['radio_timing'] dict the existing code expects."""
    p = _parse(sm)
    rt = dict(local or {})
    rt.pop("active_nodes", None)
    active = None if active_nodes is None else {str(n) for n in active_nodes}
    node_slots = {}
    for node_id, windows in sorted(p["nodes"].items(), key=lambda kv: int(kv[0])):
        node_slots[node_id] = {
            "enabled": active is None or node_id in active,
            "windows": [{"name": w["name"], "start_s": w["start_s"],
                         "duration_s": w["duration_s"], "default_message": w["message"]}
                        for w in windows],
        }
    rt["superframe_s"] = p["superframe_s"]
    rt["node_slots"] = node_slots
    rt["base_station_window"] = {"start_s": p["base"]["start_s"],
                                 "duration_s": p["base"]["duration_s"]}
    rt["final_guard"] = {"start_s": p["final_guard"]["start_s"],
                         "duration_s": p["final_guard"]["duration_s"]}
    if p["beacon"] is not None:
        rt["beacon_window"] = {"start_s": p["beacon"]["start_s"],
                               "duration_s": p["beacon"]["duration_s"],
                               "tx_offset_s": p["beacon"]["tx_offset_s"]}
    rt["slot_map_version"] = p["version"]
    rt["slot_map_fingerprint"] = fingerprint(sm)
    return rt


def geometry_drift(local, derived):
    """Describe where a unit's embedded copy of the map disagrees with the file.
    'enabled' flags are deliberately not compared (they are no longer geometry)."""
    notes = []
    if not isinstance(local, dict):
        return notes
    if "slot_map_version" in local and int(local["slot_map_version"]) != derived["slot_map_version"]:
        notes.append("slot_map_version %s -> %s" % (local["slot_map_version"], derived["slot_map_version"]))
    try:
        if "superframe_s" in local and abs(float(local["superframe_s"]) - derived["superframe_s"]) > EPS:
            notes.append("superframe_s %s -> %s" % (local["superframe_s"], derived["superframe_s"]))
        for key in ("base_station_window", "final_guard"):
            if key in local:
                for field in ("start_s", "duration_s"):
                    if abs(float(local[key][field]) - derived[key][field]) > EPS:
                        notes.append("%s.%s %s -> %s" % (key, field, local[key][field], derived[key][field]))
        for node_id, data in (local.get("node_slots") or {}).items():
            node_id = str(node_id)
            want = (derived["node_slots"].get(node_id) or {}).get("windows")
            if want is None:
                notes.append("node %s is not in slot_map.yaml" % node_id)
                continue
            have = (data or {}).get("windows") or []
            if len(have) != len(want):
                notes.append("node %s has %d windows, slot_map.yaml has %d" % (node_id, len(have), len(want)))
                continue
            for h, w in zip(have, want):
                for field in ("start_s", "duration_s"):
                    if abs(float(h[field]) - w[field]) > EPS:
                        notes.append("node %s window %s %s %s -> %s"
                                     % (node_id, w["name"], field, h[field], w[field]))
                hm = str(h.get("default_message", w["default_message"])).upper()
                if hm != w["default_message"]:
                    notes.append("node %s window %s message %s -> %s"
                                 % (node_id, w["name"], hm, w["default_message"]))
        for node_id in derived["node_slots"]:
            if local.get("node_slots") and node_id not in {str(k) for k in local["node_slots"]}:
                notes.append("node %s missing from the embedded copy" % node_id)
    except (KeyError, TypeError, ValueError) as error:
        notes.append("embedded radio_timing is malformed (%s)" % error)
    return notes


def apply_slot_map(cfg, *, role, path=None, strict=False, log=print):
    """Merge slot_map.yaml into cfg['radio_timing'] in place and return cfg.

    role   "amu" or "base" (only used for the log line and sanity checks).
    strict True: a missing slot_map.yaml is an error. False (default, for
           migration): fall back to the radio_timing embedded in the config
           and say so loudly.
    A map that fails validation always raises; a unit must not run on it.
    """
    if role not in ("amu", "base"):
        raise SlotMapError("role must be 'amu' or 'base'")
    local = cfg.get("radio_timing") or {}
    try:
        sm, source = load_slot_map(path)
    except SlotMapError as error:
        missing = find_slot_map(path) is None
        if strict or not missing or not local.get("node_slots"):
            raise
        log("[SLOT MAP WARN] %s; USING THE EMBEDDED radio_timing (legacy v%s). "
            "Drift between units is possible." % (error, local.get("slot_map_version", "?")))
        cfg["_slot_map"] = {"legacy": True, "version": local.get("slot_map_version"),
                            "fingerprint": None, "source": None}
        return cfg

    ft = cfg.get("fleet_time") or {}
    errors, warnings = validate(sm, late_limit_s=float(ft.get("late_limit_s", DEFAULT_LATE_LIMIT_S)),
                                radio=ft.get("radio") if role == "amu" else None)
    for note in warnings:
        log("[SLOT MAP WARN] %s" % note)
    if errors:
        raise SlotMapError("%s is invalid: %s" % (source, "; ".join(errors)))

    derived = to_radio_timing(sm, local, local.get("active_nodes"))
    for note in geometry_drift(local, derived):
        log("[SLOT MAP WARN] embedded radio_timing differs from %s and is IGNORED: %s" % (source, note))
    for key, want in (("slot_map_version", derived["slot_map_version"]),
                      ("frame_s", derived["superframe_s"])):
        if key in ft and abs(float(ft[key]) - float(want)) > EPS:
            log("[SLOT MAP WARN] fleet_time.%s=%s is IGNORED; the slot map says %s" % (key, ft[key], want))
    if "beacon_offset_s" in ft and "beacon_window" in derived:
        want = derived["beacon_window"]["start_s"] + derived["beacon_window"]["tx_offset_s"]
        if abs(float(ft["beacon_offset_s"]) - want) > EPS:
            log("[SLOT MAP WARN] fleet_time.beacon_offset_s=%s is IGNORED; the slot map puts the "
                "beacon at %.3f s" % (ft["beacon_offset_s"], want))

    if role == "amu":
        node = str((cfg.get("node") or {}).get("id", ""))
        if str(derived.get("mode", local.get("mode", ""))).lower() == "slotted" \
                and node not in derived["node_slots"]:
            raise SlotMapError("AMU node %r has no position in %s" % (node, source))

    cfg["radio_timing"] = derived
    cfg["_slot_map"] = {"legacy": False, "version": derived["slot_map_version"],
                        "fingerprint": derived["slot_map_fingerprint"], "source": source}
    beacon = derived.get("beacon_window")
    log("[SLOT MAP] v%d fp=%s role=%s nodes=%s beacon=%s source=%s"
        % (derived["slot_map_version"], derived["slot_map_fingerprint"], role,
           ",".join(derived["node_slots"]),
           "%.3fs" % (beacon["start_s"] + beacon["tx_offset_s"]) if beacon else "none", source))
    return cfg


def beacon_params(cfg):
    """fleet_time parameters for BeaconScheduler, derived from the slot map so the
    beacon phase, frame length and 'sm' can never disagree with the AMUs.
    Key, late_limit_s and beacon_to_addr still come from cfg['fleet_time']."""
    ft = dict(cfg.get("fleet_time") or {})
    info = cfg.get("_slot_map") or {}
    if info.get("legacy"):
        return ft
    rt = cfg.get("radio_timing") or {}
    window = rt.get("beacon_window")
    if not window or "slot_map_version" not in rt:
        raise SlotMapError("radio_timing has no beacon_window: call apply_slot_map() first")
    ft["frame_s"] = rt["superframe_s"]
    ft["beacon_offset_s"] = window["start_s"] + window["tx_offset_s"]
    ft["slot_map_version"] = rt["slot_map_version"]
    return ft


# ----------------------------------------------------------------------------
# Presentation
# ----------------------------------------------------------------------------

def render_timeline(sm, resolution_s=0.25):
    p = _parse(sm)
    cells = int(round(p["superframe_s"] / resolution_s))
    bar = [" "] * cells

    def paint(start, end, char):
        lo = int(math.floor(start / resolution_s + 1e-9))
        hi = int(math.ceil(end / resolution_s - 1e-9))
        for i in range(max(0, lo), min(cells, hi)):
            bar[i] = char

    paint(p["base"]["start_s"], p["base"]["end_s"], "-")
    paint(p["final_guard"]["start_s"], p["final_guard"]["end_s"], "_")
    for node_id, windows in p["nodes"].items():
        for w in windows:
            paint(w["start_s"], w["end_s"], node_id[-1])
    if p["beacon"]:
        paint(p["beacon"]["start_s"] + p["beacon"]["tx_offset_s"],
              p["beacon"]["start_s"] + p["beacon"]["tx_offset_s"]
              + lora_airtime_s(sample_beacon_bytes()), "B")
    ruler = "".join(str(int(i * resolution_s) % 10) if abs(i * resolution_s - round(i * resolution_s)) < 1e-9
                    else " " for i in range(cells))
    lines = ["slot map v%d  superframe %.3f s  (1 char = %.2f s)" % (p["version"], p["superframe_s"], resolution_s),
             "|" + "".join(bar) + "|",
             " " + ruler,
             "digits = AMU window owner, B = beacon on air, - = Base window, _ = final guard", ""]
    rows = []
    for node_id, windows in p["nodes"].items():
        for w in windows:
            rows.append((w["start_s"], w["end_s"], "AMU-%s" % node_id, w["name"], w["message"]))
    if p["beacon"]:
        rows.append((p["beacon"]["start_s"], p["beacon"]["end_s"], "BASE", "BCN",
                     "beacon at %.3f" % (p["beacon"]["start_s"] + p["beacon"]["tx_offset_s"])))
    rows.append((p["base"]["start_s"], p["base"]["end_s"], "BASE", "-", "reserved"))
    rows.append((p["final_guard"]["start_s"], p["final_guard"]["end_s"], "-", "-", "final guard"))
    for start, end, owner, name, note in sorted(rows):
        lines.append("  %6.3f - %6.3f  %-7s %-4s %s" % (start, end, owner, name, note))
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# Config checking (migration and fleet consistency)
# ----------------------------------------------------------------------------

def _key_problems(key_hex):
    if key_hex is None or str(key_hex).strip() == "":
        return ["fleet_time.key_hex is empty: beacons would NOT be authenticated"], None
    text = str(key_hex).strip()
    problems = []
    if text.startswith("<") or text.endswith(">"):
        problems.append("key_hex is wrapped in angle brackets (bytes.fromhex will fail)")
        text = text.strip("<>")
    try:
        raw = bytes.fromhex(text)
    except ValueError:
        return problems + ["key_hex is not valid hex"], None
    if len(raw) < 16:
        problems.append("key_hex is %d bytes; use 16 (python3 -c \"import secrets;"
                        "print(secrets.token_hex(16))\")" % len(raw))
    return problems, hashlib.sha256(raw).hexdigest()[:8]


def check_config(path, slot_map_path=None):
    """Merge the map into one config file; return (role, lines, problems, facts)."""
    if yaml is None:
        raise SlotMapError("PyYAML is required")
    with open(path, "r") as stream:
        cfg = yaml.safe_load(stream)
    if not isinstance(cfg, dict):
        return "?", [], ["%s is not a YAML mapping" % path], {}
    role = "amu" if isinstance(cfg.get("node"), dict) else "base"
    lines, problems = [], []
    facts = {"role": role, "version": None, "fingerprint": None, "key_id": None}
    try:
        apply_slot_map(cfg, role=role, path=slot_map_path, strict=True, log=lines.append)
        info = cfg["_slot_map"]
        facts.update(version=info["version"], fingerprint=info["fingerprint"])
        rt = cfg["radio_timing"]
        budget = float(rt.get("minimum_tx_budget_s", 1.0))
        if role == "amu":
            node = str(cfg["node"]["id"])
            for w in rt["node_slots"][node]["windows"]:
                if w["duration_s"] < budget:
                    problems.append("minimum_tx_budget_s %.3f exceeds window %s (%.3f s): it could never transmit"
                                    % (budget, w["name"], w["duration_s"]))
    except (SlotMapError, KeyError, TypeError, ValueError) as error:
        problems.append(str(error))
    key_problems, key_id = _key_problems((cfg.get("fleet_time") or {}).get("key_hex"))
    problems.extend(key_problems)
    facts["key_id"] = key_id
    return role, lines, problems, facts


# ----------------------------------------------------------------------------
# Command line
# ----------------------------------------------------------------------------

def _main(argv=None):
    parser = argparse.ArgumentParser(description="NAPI slot map tool")
    parser.add_argument("--map", help="path to slot_map.yaml")
    parser.add_argument("--stamp", action="store_true", help="recompute and write the fingerprint")
    parser.add_argument("--compare", metavar="OLD", help="require a version bump versus OLD slot_map.yaml")
    parser.add_argument("--check-config", nargs="+", metavar="CFG", help="merge into these configs and report")
    args = parser.parse_args(argv)
    status = 0
    try:
        if args.stamp:
            print("fingerprint written: %s" % stamp(args.map))
        sm, source = load_slot_map(args.map)
        errors, warnings = validate(sm)
        print("source: %s" % source)
        print(render_timeline(sm))
        print("fingerprint: %s   beacon wire: %d B (%.3f s on air)"
              % (fingerprint(sm), sample_beacon_bytes(), lora_airtime_s(sample_beacon_bytes())))
        for note in warnings:
            print("WARN  %s" % note)
        for note in errors:
            print("ERROR %s" % note)
        status = 1 if errors else 0

        if args.compare:
            old, _ = load_slot_map(args.compare)
            e, w = check_version_bump(old, sm)
            for note in w:
                print("WARN  %s" % note)
            for note in e:
                print("ERROR %s" % note)
            status = status or (1 if e else 0)

        if args.check_config:
            print("")
            seen = {"version/fingerprint": set(), "key_id": set()}
            for path in args.check_config:
                role, lines, problems, facts = check_config(path, args.map)
                print("%s [%s]" % (path, role))
                for line in lines:
                    print("   " + line)
                for problem in problems:
                    print("   ERROR %s" % problem)
                    status = 1
                seen["version/fingerprint"].add((facts["version"], facts["fingerprint"]))
                if facts["key_id"]:
                    seen["key_id"].add(facts["key_id"])
            if len(seen["version/fingerprint"]) > 1:
                print("ERROR configs resolve to different slot maps: %s" % sorted(map(str, seen["version/fingerprint"])))
                status = 1
            if len(seen["key_id"]) > 1:
                print("ERROR configs carry %d different fleet keys (key ids %s)"
                      % (len(seen["key_id"]), sorted(seen["key_id"])))
                status = 1
            if status == 0:
                print("OK: %d configs agree on slot map and fleet key" % len(args.check_config))
    except SlotMapError as error:
        print("ERROR %s" % error)
        status = 1
    return status


if __name__ == "__main__":
    sys.exit(_main())
