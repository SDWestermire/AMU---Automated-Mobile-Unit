# state_snapshot.py
# Version: 6.0.0
# Date: 1 May 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot
#
# Purpose:
#
#
#

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class StateSnapshot:
    seq: int
    timestamp: float  # UTC epoch seconds

    lat: float
    lon: float
    heading_deg: float
    velocity_mps: float

    active_objective: str = "UNKNOWN"

    confidence_position: Optional[float] = None
    confidence_heading: Optional[float] = None
    confidence_velocity: Optional[float] = None

    def to_message(self) -> dict:
        msg = {
            "type": "STATE_SNAPSHOT",
            "seq": self.seq,
            "timestamp": self.timestamp,
            "state": {
                "lat": self.lat,
                "lon": self.lon,
                "heading_deg": self.heading_deg,
                "velocity_mps": self.velocity_mps,
            },
            "objective": self.active_objective,
        }

        if self.confidence_position is not None:
            msg["confidence"] = {
                "position": self.confidence_position,
                "heading": self.confidence_heading,
                "velocity": self.confidence_velocity,
            }

        return msg