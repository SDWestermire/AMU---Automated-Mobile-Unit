"""Bounded, advisory waypoint guidance; this module never commands actuators."""

import math
import time
from threading import Lock


_EARTH_RADIUS_M = 6371000.0
DEFAULT_GPS_FRESHNESS_S = 2.0
DEFAULT_HEADING_FRESHNESS_S = 2.0


def _finite_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("{} must be a finite number".format(name))
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("{} must be a finite number".format(name))
    return result


def _coordinate_pair(value, name):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("{} must contain latitude and longitude".format(name))
    lat = _finite_number(value[0], name + " latitude")
    lon = _finite_number(value[1], name + " longitude")
    if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
        raise ValueError("{} is outside geographic bounds".format(name))
    return lat, lon


class BoundedGuidance:
    """Calculates bearing, heading error, and distance for one configured waypoint."""

    def __init__(
        self,
        waypoints,
        waypoint_index=0,
        gps_freshness_s=DEFAULT_GPS_FRESHNESS_S,
        heading_freshness_s=DEFAULT_HEADING_FRESHNESS_S,
    ):
        if not isinstance(waypoints, (list, tuple)) or not waypoints:
            raise ValueError("waypoints must be a non-empty list")
        self.waypoints = tuple(
            _coordinate_pair(point, "waypoint {}".format(index))
            for index, point in enumerate(waypoints)
        )
        self.set_waypoint_index(waypoint_index)
        self.gps_freshness_s = self._positive_seconds(
            gps_freshness_s, "gps_freshness_s"
        )
        self.heading_freshness_s = self._positive_seconds(
            heading_freshness_s, "heading_freshness_s"
        )
        self._location = None
        self._gps_received_at = None
        self._heading_deg = None
        self._heading_received_at = None
        self._lock = Lock()

    @staticmethod
    def _positive_seconds(value, name):
        seconds = _finite_number(value, name)
        if seconds <= 0.0:
            raise ValueError("{} must be greater than zero".format(name))
        return seconds

    def set_waypoint_index(self, waypoint_index):
        if (isinstance(waypoint_index, bool)
                or not isinstance(waypoint_index, int)
                or not 0 <= waypoint_index < len(self.waypoints)):
            raise ValueError("waypoint_index is outside the configured route")
        self.waypoint_index = waypoint_index

    def update_location(self, location, received_at):
        """Store a GPS sample with its monotonic CDC receipt time."""
        if location is not None and not isinstance(location, dict):
            raise ValueError("location must be a mapping or None")
        timestamp = self._receipt_time(received_at, "GPS")
        with self._lock:
            self._location = dict(location) if location is not None else None
            self._gps_received_at = timestamp

    def update_heading(self, heading_deg, received_at):
        """Store an ATT sample with its monotonic CDC receipt time."""
        timestamp = self._receipt_time(received_at, "heading")
        with self._lock:
            self._heading_deg = heading_deg
            self._heading_received_at = timestamp

    @staticmethod
    def _receipt_time(received_at, name):
        timestamp = _finite_number(received_at, name + " receipt time")
        if timestamp < 0.0:
            raise ValueError("{} receipt time cannot be negative".format(name))
        return timestamp

    def calculate(self, now=None):
        """Return guidance only while both separately received sensor samples are fresh."""
        if now is None:
            now = time.monotonic()
        now = self._receipt_time(now, "calculation")

        with self._lock:
            location = self._location
            gps_received_at = self._gps_received_at
            heading_deg = self._heading_deg
            heading_received_at = self._heading_received_at

        if gps_received_at is None:
            return self._not_ready("WAITING_FOR_GPS")
        gps_age = now - gps_received_at
        if gps_age < 0.0 or gps_age >= self.gps_freshness_s:
            return self._not_ready("STALE_GPS")
        if not isinstance(location, dict) or location.get("fix") is not True:
            return self._not_ready("WAITING_FOR_GPS")

        if heading_received_at is None:
            return self._not_ready("WAITING_FOR_HEADING")
        heading_age = now - heading_received_at
        if heading_age < 0.0 or heading_age >= self.heading_freshness_s:
            return self._not_ready("STALE_HEADING")
        if heading_deg is None:
            return self._not_ready("WAITING_FOR_HEADING")

        lat, lon = _coordinate_pair(
            (location.get("lat"), location.get("lon")), "location"
        )
        heading = _finite_number(heading_deg, "heading")
        if not 0.0 <= heading <= 360.0:
            raise ValueError("heading is outside compass bounds")

        target_lat, target_lon = self.waypoints[self.waypoint_index]
        lat1 = math.radians(lat)
        lat2 = math.radians(target_lat)
        delta_lat = lat2 - lat1
        delta_lon = math.radians(target_lon - lon)

        sin_half_lat = math.sin(delta_lat / 2.0)
        sin_half_lon = math.sin(delta_lon / 2.0)
        haversine = (
            sin_half_lat * sin_half_lat
            + math.cos(lat1) * math.cos(lat2) * sin_half_lon * sin_half_lon
        )
        haversine = max(0.0, min(1.0, haversine))
        distance_m = 2.0 * _EARTH_RADIUS_M * math.asin(math.sqrt(haversine))
        bearing = math.degrees(math.atan2(
            math.sin(delta_lon) * math.cos(lat2),
            math.cos(lat1) * math.sin(lat2)
            - math.sin(lat1) * math.cos(lat2) * math.cos(delta_lon),
        )) % 360.0
        heading_error = (bearing - heading + 180.0) % 360.0 - 180.0

        return {
            "state": "GUIDANCE",
            "waypoint_index": self.waypoint_index,
            "bearing_deg": round(bearing, 3),
            "heading_error_deg": round(heading_error, 3),
            "distance_m": round(distance_m, 3),
            "motion_enabled": False,
        }

    def _not_ready(self, state):
        return {
            "state": state,
            "waypoint_index": self.waypoint_index,
            "bearing_deg": None,
            "heading_error_deg": None,
            "distance_m": None,
            "motion_enabled": False,
        }
