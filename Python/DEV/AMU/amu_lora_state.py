
# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""
AMU LoRa-safe STATE encoder
Ensures STATE payload fits RYLR frame limits.
Date:  27 May 2026
"""

import json
from typing import Dict

# Conservative RYLR-safe payload limit
MAX_LORA_PAYLOAD_BYTES = 220


def encode_compact_state(full_state: Dict) -> Dict:
    """
    Reduce full STATE payload to LoRa-safe compact version.
    Returns a DICT (not JSON string).
    """

    compact = {
        # Mission / state
        "st": full_state.get("objective", ""),

        # Navigation
        "hd": int(full_state.get("heading", 0)),
        "la": round(float(full_state.get("lat", 0.0)), 5),
        "lo": round(float(full_state.get("lon", 0.0)), 5),

        # Health
        "fx": int(bool(full_state.get("gps_fix", False))),
    }

    # Validate size before returning
    encoded = json.dumps(compact, separators=(",", ":"))
    size = len(encoded.encode("utf-8"))

    if size > MAX_LORA_PAYLOAD_BYTES:
        raise ValueError(
            f"Compact STATE too large for LoRa ({size} bytes)"
        )

    return compact
