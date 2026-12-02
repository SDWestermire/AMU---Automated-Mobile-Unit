# ============================================================================
# File: boot.py
# Version: 6.0.0
# Date: 1 May 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot

import usb_cdc

# Enable both CDC interfaces:
# - console=True  -> REPL / human-readable debug
# - data=True     -> machine-readable telemetry channel
usb_cdc.enable(console=True, data=True)
