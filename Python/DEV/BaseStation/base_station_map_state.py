#!/usr/bin/env python3
"""Read-only map-state adapter, independent of Tk, radio and tile providers.

File: base_station_map_state.py
Version: 0.1.0.1 DEV
Date: 16 October 2026
Creator: Steven Westermire
Assisted-by: Microsoft 365 Copilot Nikola

Receipt freshness is NOT sensor sample freshness. No vehicle commands.
Call accept() for every parsed event to retain every observed valid fix, or
update_from_snapshot() for a coalesced GUI snapshot (intermediate fixes may
already have been overwritten by the upstream model).
All timestamps use the SAME process-local monotonic clock as Model.times.
Single-owner object: call from one thread or protect externally with a lock.
"""
from dataclasses import dataclass, field
from math import isfinite
from numbers import Real
from typing import Any, Dict, Mapping, Optional, Tuple
import time

__version__ = "0.1.0.1"
COMPASS = ('N','NNE','NE','ENE','E','ESE','SE','SSE',
           'S','SSW','SW','WSW','W','WNW','NW','NNW')


def canonical_node_id(value):
    """Normalize numeric IDs without accepting arbitrary labels or booleans."""
    if isinstance(value, bool) or value is None:
        raise ValueError('Missing or invalid node ID')
    text = str(value).strip()
    if not text.isascii() or not text.isdecimal():
        raise ValueError('Expected numeric radio/node ID')
    number = int(text)
    if not 0 <= number <= 65535:
        raise ValueError('Node ID outside radio address range')
    return str(number)


def _number(value):
    return (float(value) if isinstance(value, Real) and not isinstance(value, bool)
            and isfinite(value) else None)


def _flag(value):
    if value is True or value == 1 or value == '1':
        return True
    if value is False or value == 0 or value == '0':
        return False
    return None


def _coordinates(payload):
    if _flag(payload.get('f')) is not True:
        return None
    # An explicitly present but invalid E6 pair must not silently fall back.
    if 'lat_e6' in payload or 'lon_e6' in payload:
        lat, lon = _number(payload.get('lat_e6')), _number(payload.get('lon_e6'))
        if lat is None or lon is None or not lat.is_integer() or not lon.is_integer():
            return None
        lat, lon = lat / 1_000_000, lon / 1_000_000
    else:
        lat, lon = _number(payload.get('lat')), _number(payload.get('lon'))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


@dataclass(frozen=True)
class MapPolicy:
    position_rx_stale_s: float = 15.0
    heading_rx_stale_s: float = 10.0
    health_rx_stale_s: float = 15.0
    # Explicitly supplied, east-positive. No lookup or guessed local correction.
    declination_deg_east: Optional[float] = None

    def __post_init__(self):
        for value in (self.position_rx_stale_s, self.heading_rx_stale_s,
                      self.health_rx_stale_s):
            if _number(value) is None or value <= 0:
                raise ValueError('Stale thresholds must be finite and positive')
        if self.declination_deg_east is not None:
            value = _number(self.declination_deg_east)
            if value is None or abs(value) > 180:
                raise ValueError('Invalid east-positive declination')


@dataclass(frozen=True)
class VehicleMapState:
    node_id: str
    label: str
    mode: str
    position_status: str
    heading_status: str
    latitude: Optional[float]
    longitude: Optional[float]
    position_rx_age_s: Optional[float]
    heading_rx_age_s: Optional[float]
    magnetic_heading_deg: Optional[float]
    compass: Optional[str]
    true_heading_deg: Optional[float]
    marker_visible: bool
    arrow_visible: bool
    calibration: Optional[Tuple[int, int, int, int]]
    source_freshness: str = 'UNKNOWN'
    issues: Tuple[str, ...] = ()


@dataclass
class _Node:
    events: Dict[str, Tuple[dict, float, Any]] = field(default_factory=dict)
    last_fix: Optional[Tuple[float, float, float, Any]] = None
    issues: Tuple[str, ...] = ()


class MapStateStore:
    """Bounded by configured fleet IDs; session changes discard old map state.

    Receiver status comes from the application, not inferred from traffic.
    Ready = live; Replay = accelerated replay; Replay complete = hidden overlays.
    Stopped/Stopping/Initializing/Error hide all vehicle overlays and coordinates.
    """
    def __init__(self, node_ids=None, policy=None):
        self.policy = policy or MapPolicy()
        self._ids = set()
        self._nodes = {}
        self._session = None
        self._status = 'Stopped'
        
        if node_ids:
            for node_id in node_ids:
                key = canonical_node_id(node_id)
                self._ids.add(key)
                self._nodes[key] = _Node()
                
    def set_receiver(self, status, session):
        if session is None:
            raise ValueError('Explicit receiver session required')
        if session != self._session:
            self._nodes = {key: _Node() for key in self._ids}
            self._session = session
        self._status = str(status)

    def accept(self, message, received_at, session):
        """Return True for accepted ATT/STATE/FS; False for excluded input.

        Never infer receipt time from wall-clock log strings. Equal receipt
        timestamps are deduplicated per type; use high-resolution monotonic time.
        Identity mismatches/anomalies quarantine this node until a clean event.
        """
        stamp = _number(received_at)
        if stamp is None or stamp < 0:
            raise ValueError('received_at must be nonnegative monotonic seconds')
        if session != self._session or self._status not in ('Ready', 'Replay'):
            return False
        try:
            key = canonical_node_id(message.get('node_id', message.get('_from')))
        except ValueError:
            return False
        if key not in self._nodes:
            self._nodes[key] = _Node()
            self._ids.add(key)
        node = self._nodes[key]
        issues = []
        if '_from' in message:
            try:
                if canonical_node_id(message['_from']) != key:
                    issues.append('IDENTITY_MISMATCH')
            except ValueError:
                issues.append('INVALID_RADIO_SOURCE')
        if message.get('identity_match') not in (None, 'MATCH'):
            issues.append('IDENTITY_UNVERIFIED')
        if message.get('anomalies'):
            issues.append('FRAME_ANOMALY')
        if issues:
            node.issues = tuple(issues)
            return False
        kind = message.get('type')
        if kind not in ('ATT', 'STATE', 'FS'):
            return False
        old = node.events.get(kind)
        if old and stamp <= old[1]:
            return False
        # Copy only scalar fields consumed here; no mutable input references.
        p = message.get('p')
        p = p if isinstance(p, Mapping) else {}
        cal = p.get('cal')
        clean = {'p': {k: p.get(k) for k in ('f','lat_e6','lon_e6','lat','lon','h') if k in p},
                 'cal': tuple(cal) if isinstance(cal, (list, tuple)) else None,
                 'imu_state': message.get('imu_state'),
                 'imu': message.get('imu'), 'gps': message.get('gps')}
        node.events[kind] = clean, stamp, session
        node.issues = ()
        if kind == 'STATE':
            coords = _coordinates(clean['p'])
            if coords:
                node.last_fix = coords[0], coords[1], stamp, session
        return True

    def update_from_snapshot(self, nodes, radio):
        """Adapter for uploaded Model.snapshot() dictionaries; no input mutation.

        Requires radio.session and per-type sessions/times. A polling adapter
        cannot recover valid fixes overwritten before the snapshot was taken.
        Canonical-key collisions are rejected, not merged silently.
        """
        self.set_receiver(radio.get('status', 'Stopped'), radio.get('session'))
        seen = set()
        for raw_key, node in nodes.items():
            try:
                key = canonical_node_id(raw_key)
            except ValueError:
                continue
            if key in seen:
                raise ValueError('Duplicate canonical node key: ' + key)
            seen.add(key)
            for kind, msg in node.get('messages', {}).items():
                stamp = node.get('times', {}).get(kind)
                session = node.get('sessions', {}).get(kind)
                if stamp is not None and session == self._session:
                    try:
                        msg_key = canonical_node_id(msg.get('node_id', msg.get('_from')))
                    except ValueError:
                        continue
                    if msg_key != key:
                        if key in self._nodes:
                            self._nodes[key].issues = ('SNAPSHOT_KEY_MISMATCH',)
                        continue
                    self.accept(msg, stamp, session)

    def snapshot(self, now=None):
        """Return fresh immutable records, including never-received fleet nodes."""
        now = time.monotonic() if now is None else _number(now)
        if now is None or now < 0:
            raise ValueError('now must be nonnegative monotonic seconds')
        return {key: self._view(key, node, now) for key, node in self._nodes.items()}

    def _view(self, key, node, now):
        active = self._status in ('Ready', 'Replay')
        mode = 'REPLAY' if self._status.startswith('Replay') else 'LIVE' if active else 'RECEIVER ' + self._status.upper()
        position_status, heading_status = 'NOT_RECEIVED', 'NOT_RECEIVED'
        lat = lon = pa = ha = mag = true = compass = calibration = None
        issues = list(node.issues)
        fs = node.events.get('FS')
        health = fs[0] if fs and 0 <= now-fs[1] < self.policy.health_rx_stale_s else {}
        state = node.events.get('STATE')
        att = node.events.get('ATT')
        if node.last_fix:
            lat, lon, stamp, _ = node.last_fix
            pa = now-stamp
            position_status = 'RECENT_RX'
            if pa < 0:
                issues.append('CLOCK_ORDER');position_status = 'LAST_KNOWN'
            elif pa >= self.policy.position_rx_stale_s:
                position_status = 'LAST_KNOWN'
            if state and _coordinates(state[0]['p']) is None:
                position_status = 'LAST_KNOWN'
            if _flag(health.get('gps')) is False:
                position_status = 'LAST_KNOWN'
        elif state:
            position_status = 'NO_VALID_FIX'
        if att:
            payload, stamp, _ = att
            ha = now-stamp
            mag = _number(payload['p'].get('h'))
            cal = payload['cal']
            if cal and len(cal)==4 and all(type(v) is int and 0 <= v <= 3 for v in cal):
                calibration = cal
            if mag is None:
                heading_status = 'INVALID'
            else:
                mag %= 360
                compass = COMPASS[int((mag+11.25)//22.5)%16]
                heading_status = 'RECENT_RX'
                if ha < 0:
                    issues.append('CLOCK_ORDER');heading_status = 'LAST_KNOWN'
                elif ha >= self.policy.heading_rx_stale_s:
                    heading_status = 'LAST_KNOWN'
                if health.get('imu_state')=='OFFLINE' or _flag(health.get('imu')) is False:
                    heading_status = 'LAST_KNOWN'
                if self.policy.declination_deg_east is not None:
                    true = (mag+self.policy.declination_deg_east)%360
        if not active:
            lat=lon=mag=true=compass=calibration=None
            position_status=heading_status='HIDDEN'
        marker = active and lat is not None and not issues
        arrow = marker and position_status=='RECENT_RX' and heading_status=='RECENT_RX' and true is not None
        return VehicleMapState(key, 'AMU-'+key.zfill(2), mode, position_status,
            heading_status, lat, lon, pa, ha, mag, compass, true, marker, arrow,
            calibration, issues=tuple(issues))
