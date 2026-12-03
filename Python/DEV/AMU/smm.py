#smm.py
# transport.py
# Version: 6.0.0
# Date: 1 May 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot

# Purpose:
# Responsibilities:
#- Maintain a kinematic reference state (where the AMU is expected to be)
#- Advance that reference each loop tick using a unicycle motion model
#- Accept IMU heading and GPS anchors as authoritative external inputs
#- Provide arithmetic-capable ReferenceState for filter layer consumption
#
# This module does NOT:
# - Form belief (that is the filter layer's job)
# - Read sensors directly
# - Issue commands
# - Publish to transport
# - Apply corrections (corrections are observations; the filter applies them)
# 
# Design:
#    Unicycle kinematic model:
#         x(t+dt)  = x(t) + v * cos(θ) * dt
#         y(t+dt)  = y(t) + v * sin(θ) * dt
#         θ(t+dt)  = θ(t) + ω * dt          (fallback only; BNO055 heading preferred)
# 
#     GPS lat/lon injected via inject_gps() — stored as anchor, consumed on next step().
#     IMU heading injected via inject_heading() — replaces integrated θ directly.
# 
#     The SMM advances continuously. GPS and IMU injections are non-blocking
#   and take effect on the next step() call.

import math
import time
from dataclasses import dataclass
from typing import Optional, Dict, Any


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Earth radius for lat/lon <-> meter conversions
_EARTH_RADIUS_M = 6_371_000.0

# Heading wrap sentinel
_FULL_CIRCLE = 360.0


# ---------------------------------------------------------------------------
# ReferenceState
# ---------------------------------------------------------------------------

@dataclass
class ReferenceState:
    """
    The SMM's authoritative expectation of AMU position and motion.

    Arithmetic support (__sub__, __add__) allows the filter layer to compute:
        error  = observed - reference_state
        belief = reference_state + shaped_error

    Units:
        lat / lon       : decimal degrees
        heading_deg     : 0–360, clockwise from north
        velocity_mps    : meters per second (scalar, forward)
        yaw_rate_dps    : degrees per second (positive = clockwise)
        timestamp       : UTC epoch seconds
    """

    lat: float
    lon: float
    heading_deg: float
    velocity_mps: float
    yaw_rate_dps: float = 0.0
    timestamp: float = 0.0

    # ------------------------------------------------------------------
    # Arithmetic — enables core loop idiom:
    #   error  = observed - reference_state
    #   belief = reference_state + shaped_error
    # ------------------------------------------------------------------

    def __sub__(self, other: "ReferenceState") -> "ReferenceState":
        """
        Compute element-wise difference (self − other).
        Heading difference is wrapped to (−180, +180].
        Result timestamp is self.timestamp.
        """
        return ReferenceState(
            lat=self.lat - other.lat,
            lon=self.lon - other.lon,
            heading_deg=_wrap_heading_delta(self.heading_deg - other.heading_deg),
            velocity_mps=self.velocity_mps - other.velocity_mps,
            yaw_rate_dps=self.yaw_rate_dps - other.yaw_rate_dps,
            timestamp=self.timestamp,
        )

    def __add__(self, other: "ReferenceState") -> "ReferenceState":
        """
        Combine two ReferenceState values element-wise (self + other).
        Heading is wrapped back to [0, 360).
        Result timestamp is self.timestamp.
        """
        return ReferenceState(
            lat=self.lat + other.lat,
            lon=self.lon + other.lon,
            heading_deg=_wrap_heading(self.heading_deg + other.heading_deg),
            velocity_mps=self.velocity_mps + other.velocity_mps,
            yaw_rate_dps=self.yaw_rate_dps + other.yaw_rate_dps,
            timestamp=self.timestamp,
        )

    def __repr__(self) -> str:
        return (
            f"ReferenceState(lat={self.lat:.6f}, lon={self.lon:.6f}, "
            f"hdg={self.heading_deg:.1f}°, v={self.velocity_mps:.2f}m/s)"
        )


# ---------------------------------------------------------------------------
# Heading math helpers
# ---------------------------------------------------------------------------

def _wrap_heading(deg: float) -> float:
    """Wrap heading to [0, 360)."""
    return deg % _FULL_CIRCLE


def _wrap_heading_delta(delta: float) -> float:
    """Wrap a heading difference to (−180, +180]."""
    delta = delta % _FULL_CIRCLE
    if delta > 180.0:
        delta -= _FULL_CIRCLE
    return delta


def _deg_to_rad(deg: float) -> float:
    return deg * math.pi / 180.0


# ---------------------------------------------------------------------------
# Coordinate helpers
# ---------------------------------------------------------------------------

def _meters_to_lat_delta(meters: float) -> float:
    """Convert a north/south distance in meters to degrees of latitude."""
    return meters / _EARTH_RADIUS_M * (180.0 / math.pi)


def _meters_to_lon_delta(meters: float, lat_deg: float) -> float:
    """Convert an east/west distance in meters to degrees of longitude."""
    cos_lat = math.cos(_deg_to_rad(lat_deg))
    if abs(cos_lat) < 1e-9:
        return 0.0
    return meters / (_EARTH_RADIUS_M * cos_lat) * (180.0 / math.pi)


# ---------------------------------------------------------------------------
# SyntheticMotionModel
# ---------------------------------------------------------------------------

class SyntheticMotionModel:
    """
    Kinematic unicycle motion model for AMU reference state propagation.

    Initialization:
        cfg keys (all optional):
            initial_lat       float   Starting latitude  (default 0.0)
            initial_lon       float   Starting longitude (default 0.0)
            initial_heading   float   Starting heading degrees (default 0.0)
            initial_velocity  float   Starting velocity m/s   (default 0.0)
            nominal_velocity  float   Patrol cruise speed m/s (default 0.5)
            gps_anchor_weight float   0.0–1.0 blend toward GPS on inject
                                      (default 0.0 = SMM holds position;
                                       filter layer does the correction)

    Sensor injection:
        inject_heading(deg)         — IMU BNO055 fused heading (authoritative θ)
        inject_gps(lat, lon)        — GPS fix (stored; consumed on next step)
        inject_velocity(mps)        — wheel odometry or commanded speed

    Core loop interface:
        step(dt, objective) -> ReferenceState
        configure_nominal_motion()  — called by FSM PatrolState.on_enter()
    """

    def __init__(self, cfg: Dict[str, Any] = None):
        cfg = cfg or {}

        # --- Reference state ---
        self._lat: float = cfg.get("initial_lat", 0.0)
        self._lon: float = cfg.get("initial_lon", 0.0)
        self._heading_deg: float = cfg.get("initial_heading", 0.0)
        self._velocity_mps: float = cfg.get("initial_velocity", 0.0)
        self._yaw_rate_dps: float = 0.0

        # --- Motion policy ---
        self._nominal_velocity_mps: float = cfg.get("nominal_velocity", 0.5)

        # --- Pending injections (thread-safe: GIL sufficient for RPi use) ---
        self._pending_heading: Optional[float] = None   # degrees
        self._pending_gps: Optional[tuple] = None       # (lat, lon)
        self._pending_velocity: Optional[float] = None  # m/s

        # --- Diagnostics ---
        self._step_count: int = 0
        self._last_gps_inject_step: int = -1
        self._last_heading_inject_step: int = -1

    # ------------------------------------------------------------------
    # FSM lifecycle hook
    # ------------------------------------------------------------------

    def configure_nominal_motion(self) -> None:
        """
        Called by FSM PatrolState.on_enter().
        Sets velocity to nominal patrol cruise speed.
        Does not alter heading or position.
        """
        self._velocity_mps = self._nominal_velocity_mps

    # ------------------------------------------------------------------
    # Sensor injection (non-blocking; applied on next step)
    # ------------------------------------------------------------------

    def inject_heading(self, heading_deg: float) -> None:
        """
        Inject BNO055 fused heading (degrees, 0–360).
        This is the authoritative heading source.
        Applied at the start of the next step() call.
        """
        self._pending_heading = _wrap_heading(heading_deg)

    def inject_gps(self, lat: float, lon: float) -> None:
        """
        Inject a validated GPS fix.
        Stored as a pending anchor; consumed on next step().
        The filter layer is the primary correction mechanism —
        GPS here nudges the SMM origin to prevent long-term drift
        in dead reckoning across multi-hour patrols.
        """
        self._pending_gps = (lat, lon)

    def inject_velocity(self, velocity_mps: float) -> None:
        """
        Inject commanded or measured forward velocity (m/s).
        Applied at start of next step().
        """
        self._pending_velocity = max(0.0, velocity_mps)

    # ------------------------------------------------------------------
    # Core step
    # ------------------------------------------------------------------

    def step(self, dt: float, objective=None) -> ReferenceState:
        """
        Advance the reference state by dt seconds.

        Order of operations:
            1. Apply pending sensor injections
            2. Propagate kinematic model
            3. Return frozen ReferenceState

        Args:
            dt          : Loop timestep in seconds
            objective   : Current FSMState (reserved for future
                          objective-aware motion policies)

        Returns:
            ReferenceState — the expected AMU state at this tick
        """
        self._step_count += 1

        # 1. Apply pending injections
        self._apply_pending_injections()

        # 2. Kinematic propagation (unicycle model)
        #    BNO055 heading is authoritative (inject_heading sets _heading_deg).
        #    yaw_rate is integrated only as fallback when heading is not injected.
        if dt > 0:
            heading_rad = _deg_to_rad(self._heading_deg)
            distance_m = self._velocity_mps * dt

            # Δlat, Δlon in degrees
            north_m = distance_m * math.cos(heading_rad)
            east_m  = distance_m * math.sin(heading_rad)

            self._lat += _meters_to_lat_delta(north_m)
            self._lon += _meters_to_lon_delta(east_m, self._lat)

            # Heading integration (fallback path; BNO055 injection preferred)
            # Only applied if no IMU inject arrived this step
            if self._last_heading_inject_step != self._step_count:
                self._heading_deg = _wrap_heading(
                    self._heading_deg + self._yaw_rate_dps * dt
                )

        # 3. Return snapshot
        return ReferenceState(
            lat=self._lat,
            lon=self._lon,
            heading_deg=self._heading_deg,
            velocity_mps=self._velocity_mps,
            yaw_rate_dps=self._yaw_rate_dps,
            timestamp=time.time(),
        )

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def diagnostics(self) -> Dict[str, Any]:
        """
        Return a dict summarising current SMM internal state.
        Useful for OBSERVATION_SNAPSHOT or debug logging.
        Not for STATE_SNAPSHOT (that is belief, not reference).
        """
        return {
            "smm_lat": self._lat,
            "smm_lon": self._lon,
            "smm_heading_deg": self._heading_deg,
            "smm_velocity_mps": self._velocity_mps,
            "smm_yaw_rate_dps": self._yaw_rate_dps,
            "smm_step_count": self._step_count,
            "smm_last_gps_inject_step": self._last_gps_inject_step,
            "smm_last_heading_inject_step": self._last_heading_inject_step,
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _apply_pending_injections(self) -> None:
        """Consume any pending sensor injections before propagation."""

        # IMU heading — authoritative, replaces integrated value
        if self._pending_heading is not None:
            self._heading_deg = self._pending_heading
            self._pending_heading = None
            self._last_heading_inject_step = self._step_count

        # GPS anchor — nudges SMM origin; filter layer does fine correction
        if self._pending_gps is not None:
            lat, lon = self._pending_gps
            self._lat = lat
            self._lon = lon
            self._pending_gps = None
            self._last_gps_inject_step = self._step_count

        # Commanded velocity
        if self._pending_velocity is not None:
            self._velocity_mps = self._pending_velocity
            self._pending_velocity = None
