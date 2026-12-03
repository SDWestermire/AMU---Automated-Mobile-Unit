#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ============================================================================
# File: protocol_v1_1.py
# Version: 6.2.2 DEV - WIRE CONTRACT (DOCUMENTATION + REFERENCE BUILDERS)
# Date: 16 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Baseline: protocol_v1.py 6.2.1 (REPAIRED). Legacy helpers are retained
#           unchanged so existing callers keep working.
# ============================================================================
"""
NAMPI AMU <-> Base Station wire contract, as transmitted TODAY.

STATUS
  * Nothing imports this module yet. The live frames are built in
    amu_transport_qos.py (AMU), transport_fs_v2.py (FS) and beacon_tx.py (BCN),
    and parsed in base_station_readable_DEV.py. This file DOCUMENTS those
    formats and provides reference builders/parsers plus a self-test, so the
    AMU and Base can later import one definition (NEXT-AMU-CODE sprint).
  * The reference builders are written to produce byte-identical output to the
    AMU transport. Run `python3 protocol_v1_1.py` to check.

FRAME FORMATS (uplink, AMU -> Base)
  All JSON frames use compact separators and KEEP nulls (json.dumps, as the AMU
  sends them). Envelope: {"type","node_id","seq","p"}.

  STATE  p = {lat_e6, lon_e6, f}                       compact (valid E6 fix)
         p = {lat_e6, lon_e6, lat, lon, f, enc}        full (no fix / legacy)
  ATT    p = {h, r, p, cal, cv}   values rounded to 2 dp; cal = [SYS,GYR,ACC,MAG]
  HB     p = {f, imu}
  FS     text: FS|node|seq|state|imu=I|gps=G|conf=C|imu_state=S|anom=N
  BCN    (Base -> AMUs, broadcast) JSON, p = {v,ep,fn,ft,fl,sm,m}; authoritative
         builder is beacon_tx.py, validator is fleet_time_manager.py.

  seq is a per-AMU counter, unbounded, shared by STATE/ATT/HB; FS has its own.
  Coordinates: lat_e6/lon_e6 are integer microdegrees and are authoritative.
  A missing coordinate is null, never 0.0.

LEGACY / FUTURE (downlink; NOT on air today)
  make_envelope, ack_payload, nack_payload, next_seq (wraps at 65535) and the
  DELIVERY_* constants are retained for the future Base -> AMU command path.
  They add fields ("mid", "t", "ack", "reason") that the Base parser does not
  yet handle.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, Optional

# ----------------------------------------------------------------------------
# PROTOCOL CONSTANTS
# ----------------------------------------------------------------------------

PROTO_VER = 1

MSG_HB = "HB"
MSG_ATT = "ATT"
MSG_STATE = "STATE"
MSG_FS = "FS"
MSG_BCN = "BCN"
MSG_EVENT = "EVENT"      # reserved: mapped in QoS table, no sender yet
MSG_ACK = "ACK"          # reserved: downlink
MSG_NACK = "NACK"        # reserved: downlink

UPLINK_TYPES = frozenset((MSG_STATE, MSG_ATT, MSG_HB, MSG_FS))

DELIVERY_BEST_EFFORT = 3
DELIVERY_ACK_REQUIRED = 2

MAX_PAYLOAD_BYTES = 240          # RYLR998 hard limit (+ERR=13 above this)
SAFE_PAYLOAD_BYTES = 160         # airtime budget used by beacon_tx.MAX_BYTES

CAL_COMPONENTS = ("SYS", "GYR", "ACC", "MAG")   # locked order
E6_SCALE = 1_000_000
E6_LAT_LIMIT = 90 * E6_SCALE
E6_LON_LIMIT = 180 * E6_SCALE

FS_IMU_STATES = ("READY", "CALIBRATING", "DEGRADED", "OFFLINE", "UNKNOWN")

# ----------------------------------------------------------------------------
# LEGACY HELPERS (unchanged from 6.2.1)
# ----------------------------------------------------------------------------

def now_ts() -> int:
    return int(time.time())


def strip_nulls(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def encode_message(message: Dict[str, Any]) -> str:
    """Legacy encoder: DROPS top-level nulls. Not what the AMU sends today."""
    clean = strip_nulls(message)
    return json.dumps(clean, separators=(",", ":"))


def decode_message(raw: str) -> Dict[str, Any]:
    return json.loads(raw)


def next_seq(store: Dict[str, int], channel: str = "default") -> int:
    store[channel] = (store.get(channel, 0) % 65535) + 1
    return store[channel]


def make_envelope(
    *,
    msg_type: str,
    node_id: str,
    seq: int,
    payload: Dict[str, Any],
    mission_id: Optional[str] = None,
    timestamp: Optional[int] = None,
) -> Dict[str, Any]:
    """Downlink-style envelope (adds mid/t). Uplink frames use build_* below."""
    return {
        "type": msg_type,
        "node_id": str(node_id),
        "seq": int(seq),
        "p": strip_nulls(payload),
        "mid": mission_id,
        "t": timestamp if timestamp else now_ts(),
    }


def ack_payload(seq: int) -> Dict[str, Any]:
    return {"ack": int(seq)}


def nack_payload(seq: int, reason: str = "UNKNOWN") -> Dict[str, Any]:
    return {"ack": int(seq), "reason": str(reason)}


def hb_payload(*, status: str = "READY", gps_fix: bool = False,
               imu_health: int = 0) -> Dict[str, Any]:
    """Legacy HB payload. NOT the on-air HB (see build_hb)."""
    return {"status": status, "gps": bool(gps_fix), "imu": int(imu_health)}


def att_payload(*, heading: float, roll: float, pitch: float) -> Dict[str, Any]:
    """Legacy ATT payload. NOT the on-air ATT (see build_att)."""
    return {"h": round(float(heading), 3), "r": round(float(roll), 3),
            "p": round(float(pitch), 3)}


def state_payload(*, objective: str, lat: float, lon: float, gps_fix: bool,
                  heading: Optional[float] = None) -> Dict[str, Any]:
    """Legacy STATE payload. NOT the on-air STATE (see build_state)."""
    return {
        "objective": str(objective),
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "f": bool(gps_fix),
        "h": round(float(heading), 3) if heading is not None else None,
    }


# ----------------------------------------------------------------------------
# SIZE / WIRE ENCODING
# ----------------------------------------------------------------------------

def encode_wire(frame: Dict[str, Any]) -> str:
    """Encode a JSON frame exactly as AMUTransportQoS.send_lora does (nulls kept)."""
    return json.dumps(frame, separators=(",", ":"))


def wire_size(text: str) -> int:
    return len(text.encode("utf-8"))


def message_size(message: Dict[str, Any]) -> int:
    return len(encode_message(message).encode("utf-8"))


def is_within_limit(message: Dict[str, Any]) -> bool:
    return message_size(message) <= MAX_PAYLOAD_BYTES


def wire_within_limit(text: str, limit: int = MAX_PAYLOAD_BYTES) -> bool:
    return wire_size(text) <= limit


# ----------------------------------------------------------------------------
# CALIBRATION / E6 HELPERS
# ----------------------------------------------------------------------------

def normalize_calibration(cal: Any) -> Optional[List[int]]:
    """[SYS,GYR,ACC,MAG] with each 0..3, else None. Never invents values."""
    if not isinstance(cal, (list, tuple)) or len(cal) != len(CAL_COMPONENTS):
        return None
    out = []
    for value in cal:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
        if not 0 <= number <= 3:
            return None
        out.append(number)
    return out


def valid_e6(lat_e6: Any, lon_e6: Any) -> bool:
    return (isinstance(lat_e6, int) and not isinstance(lat_e6, bool)
            and isinstance(lon_e6, int) and not isinstance(lon_e6, bool)
            and -E6_LAT_LIMIT <= lat_e6 <= E6_LAT_LIMIT
            and -E6_LON_LIMIT <= lon_e6 <= E6_LON_LIMIT)


def _round2(value: Any) -> Optional[float]:
    return None if value is None else round(float(value), 2)


# ----------------------------------------------------------------------------
# ON-AIR FRAME BUILDERS (mirror amu_transport_qos.py 7.0.7.x)
# ----------------------------------------------------------------------------

def build_state(node_id: Any, seq: int, *, lat_e6: Optional[int],
                lon_e6: Optional[int], fix: bool,
                lat: Optional[float] = None, lon: Optional[float] = None,
                enc: str = "NONE", compact: bool = True) -> Dict[str, Any]:
    """STATE frame. Compact form only when an E6 fix is present."""
    if compact and enc == "E6" and lat_e6 is not None and lon_e6 is not None:
        return {"type": MSG_STATE, "node_id": str(node_id), "seq": seq,
                "p": {"lat_e6": lat_e6, "lon_e6": lon_e6, "f": fix}}
    return {"type": MSG_STATE, "node_id": str(node_id), "seq": seq,
            "p": {"lat_e6": lat_e6, "lon_e6": lon_e6, "lat": lat, "lon": lon,
                  "f": fix, "enc": enc}}


def build_att(node_id: Any, seq: int, *, heading: Any, roll: Any, pitch: Any,
              cal: Any) -> Dict[str, Any]:
    """ATT frame. cal is normalised; cv says whether calibration is valid."""
    calibration = normalize_calibration(cal)
    return {"type": MSG_ATT, "node_id": str(node_id), "seq": seq,
            "p": {"h": _round2(heading), "r": _round2(roll), "p": _round2(pitch),
                  "cal": calibration, "cv": calibration is not None}}


def build_hb(node_id: Any, seq: int, *, gps_fix: bool,
             imu: Any = None) -> Dict[str, Any]:
    """HB frame. imu is null today (no IMU health carried; review F-24)."""
    return {"type": MSG_HB, "node_id": str(node_id), "seq": seq,
            "p": {"f": gps_fix, "imu": imu}}


def build_fs_frame(node_id: Any, seq: int, state: str, *, imu: int, gps: int,
                   conf: int, imu_state: str, anom: int = 0) -> str:
    """FS text frame, identical to transport_fs_v2.TransportFSv2._build_fs."""
    return (f"FS|{node_id}|{seq}|{state}|imu={imu}|gps={gps}|conf={conf}"
            f"|imu_state={imu_state}|anom={anom}")


# ----------------------------------------------------------------------------
# PARSING (mirrors base_station_readable_DEV.parse_message field names)
# ----------------------------------------------------------------------------

def parse_fs_frame(text: str) -> Optional[Dict[str, Any]]:
    """Parse an FS text frame to the same keys the Base parser produces."""
    if not isinstance(text, str) or not text.startswith("FS|"):
        return None
    parts = text.split("|")
    parsed: Dict[str, Any] = {
        "type": MSG_FS,
        "node_id": parts[1] if len(parts) > 1 else "",
        "seq": parts[2] if len(parts) > 2 else "",
        "state": parts[3] if len(parts) > 3 else "",
        "raw": text,
    }
    for item in parts[4:]:
        if "=" in item:
            key, value = item.split("=", 1)
            parsed[key] = value
    return parsed


def parse_wire(text: str) -> Optional[Dict[str, Any]]:
    """Parse one on-air payload (JSON frame or FS text). None if unrecognised."""
    if not isinstance(text, str):
        return None
    if text.startswith("FS|"):
        return parse_fs_frame(text)
    if text.startswith("{"):
        try:
            frame = json.loads(text)
        except ValueError:
            return None
        return frame if isinstance(frame, dict) else None
    return None


# ----------------------------------------------------------------------------
# VALIDATION
# ----------------------------------------------------------------------------

def validate_frame(frame: Optional[Dict[str, Any]]) -> List[str]:
    """Return a list of contract violations (empty list = valid)."""
    if not isinstance(frame, dict):
        return ["not a frame"]
    problems: List[str] = []
    kind = frame.get("type")
    if kind not in UPLINK_TYPES and kind != MSG_BCN:
        problems.append(f"unknown type {kind!r}")
        return problems
    if not str(frame.get("node_id", "")).strip():
        problems.append("missing node_id")
    if kind == MSG_FS:
        for key in ("imu", "gps", "conf", "imu_state", "anom"):
            if key not in frame:
                problems.append(f"FS missing {key}")
        if frame.get("imu_state") not in FS_IMU_STATES:
            problems.append(f"FS bad imu_state {frame.get('imu_state')!r}")
        return problems
    seq = frame.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        problems.append("seq must be a non-negative integer")
    payload = frame.get("p")
    if not isinstance(payload, dict):
        problems.append("p must be an object")
        return problems
    if kind == MSG_STATE:
        if "f" not in payload:
            problems.append("STATE missing f")
        has_e6 = "lat_e6" in payload or "lon_e6" in payload
        if payload.get("f") is True and has_e6 \
                and not valid_e6(payload.get("lat_e6"), payload.get("lon_e6")):
            problems.append("STATE fix=true with invalid E6 coordinates")
        for key in ("lat", "lon"):
            if payload.get(key) == 0.0 and payload.get("f") is not True:
                problems.append(f"STATE {key}=0.0 without fix (must be null)")
    elif kind == MSG_ATT:
        for key in ("h", "r", "p", "cal", "cv"):
            if key not in payload:
                problems.append(f"ATT missing {key}")
        cal = payload.get("cal")
        if cal is not None and normalize_calibration(cal) is None:
            problems.append("ATT cal must be 4 ints 0..3 in SYS,GYR,ACC,MAG order")
        if payload.get("cv") is True and cal is None:
            problems.append("ATT cv=true but cal is null")
        for key in ("h", "r", "p"):
            value = payload.get(key)
            if value is not None and not (
                    isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value)):
                problems.append(f"ATT {key} not a finite number")
    elif kind == MSG_HB:
        if "f" not in payload:
            problems.append("HB missing f")
    elif kind == MSG_BCN:
        for key in ("v", "ep", "fn", "ft", "fl", "sm"):
            if key not in payload:
                problems.append(f"BCN missing {key}")
    return problems


# ----------------------------------------------------------------------------
# SELF-TEST  (python3 protocol_v1_1.py)
# ----------------------------------------------------------------------------

def _selftest() -> None:
    # --- STATE compact (must equal amu_transport_qos.build_state output) ----
    st = build_state(1, 7, lat_e6=33686528, lon_e6=-117789792, fix=True, enc="E6")
    wire = encode_wire(st)
    assert wire == ('{"type":"STATE","node_id":"1","seq":7,"p":'
                    '{"lat_e6":33686528,"lon_e6":-117789792,"f":true}}'), wire
    assert wire_size(wire) < SAFE_PAYLOAD_BYTES
    assert validate_frame(parse_wire(wire)) == []

    # --- STATE full with no fix: nulls are KEPT on air ----------------------
    nofix = build_state(2, 8, lat_e6=None, lon_e6=None, fix=False, enc="NONE")
    wire = encode_wire(nofix)
    assert '"lat_e6":null' in wire and '"enc":"NONE"' in wire, wire
    assert validate_frame(parse_wire(wire)) == []
    # legacy encoder would drop only TOP-LEVEL nulls; payload nulls survive
    assert encode_message(nofix) == wire

    # --- STATE invalid cases -------------------------------------------------
    bad = build_state(1, 9, lat_e6=91_000_000, lon_e6=0, fix=True, enc="E6")
    assert validate_frame(bad)
    zero = build_state(1, 10, lat_e6=None, lon_e6=None, fix=False,
                       lat=0.0, lon=0.0, enc="NONE")
    assert any("0.0" in p for p in validate_frame(zero))

    # --- ATT with calibration -----------------------------------------------
    att = build_att(1, 11, heading=124.756, roll=0.3125, pitch=0.25,
                    cal=(3, 3, 3, 3))
    assert att["p"] == {"h": 124.76, "r": 0.31, "p": 0.25,
                        "cal": [3, 3, 3, 3], "cv": True}
    assert validate_frame(parse_wire(encode_wire(att))) == []
    miss = build_att(1, 12, heading=1, roll=2, pitch=3, cal=None)
    assert miss["p"]["cal"] is None and miss["p"]["cv"] is False
    zero_cal = build_att(1, 13, heading=1, roll=2, pitch=3, cal=[0, 0, 0, 0])
    assert zero_cal["p"]["cv"] is True            # explicit zeros != missing
    short = build_att(1, 14, heading=1, roll=2, pitch=3, cal=[3, 3])
    assert short["p"]["cal"] is None and short["p"]["cv"] is False
    unavailable = build_att(1, 15, heading=None, roll=None, pitch=None, cal=None)
    assert unavailable["p"]["h"] is None          # None preserved, not 0.0

    # --- HB -------------------------------------------------------------------
    hb = build_hb(1, 16, gps_fix=True)
    assert encode_wire(hb) == ('{"type":"HB","node_id":"1","seq":16,'
                               '"p":{"f":true,"imu":null}}')
    assert validate_frame(hb) == []

    # --- FS text --------------------------------------------------------------
    fs = build_fs_frame(1, 5, "POST", imu=1, gps=1, conf=1,
                        imu_state="READY", anom=0)
    assert fs == "FS|1|5|POST|imu=1|gps=1|conf=1|imu_state=READY|anom=0"
    parsed = parse_wire(fs)
    assert parsed["type"] == "FS" and parsed["imu_state"] == "READY"
    assert parsed["node_id"] == "1" and parsed["seq"] == "5"
    assert validate_frame(parsed) == []
    assert validate_frame(parse_wire(fs.replace("READY", "BOGUS")))

    # --- limits / unknowns ----------------------------------------------------
    assert validate_frame({"type": "NOPE", "node_id": "1"})
    assert parse_wire("garbage") is None and parse_wire("{bad json") is None
    assert not wire_within_limit("x" * 241)
    assert wire_within_limit("x" * 240)

    # --- legacy helpers still behave -----------------------------------------
    store: Dict[str, int] = {}
    assert [next_seq(store, "a") for _ in range(2)] == [1, 2]
    store["a"] = 65535
    assert next_seq(store, "a") == 1
    env = make_envelope(msg_type=MSG_ACK, node_id=1, seq=3,
                        payload=ack_payload(9), timestamp=1)
    assert env["p"] == {"ack": 9} and env["t"] == 1
    assert nack_payload(4)["reason"] == "UNKNOWN"

    print("PASS: protocol_v1_1 self-test")


if __name__ == "__main__":
    _selftest()
