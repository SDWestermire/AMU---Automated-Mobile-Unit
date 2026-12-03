# ============================================================================
# File:  logger.py
# Version: 6.1.0
# Date: 24 May 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot
#
# Purpose:


import json
from datetime import datetime

class MessageLogger:
    def __init__(self, filename: str):
        self.file = open(filename, "a", buffering=1)

    def log(self, msg: dict):
        ts = datetime.utcnow().isoformat()
        payload = msg.get("payload", {})

        mission_id = "AUTO"  # placeholder for now

        line = f"{mission_id} {ts} {json.dumps(payload)}"
        self.file.write(line + "\n")
