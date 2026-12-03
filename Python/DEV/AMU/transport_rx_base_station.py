#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# ============================================================================
# File: transport_rx_base_station.py
# Version: 6.3.1 (E6 PRESERVATION / SOURCE VALIDATION)
# Creator: Steven Westermire
# Date: 9 September 2026
# Assisted-by: Microsoft 365 Copilot Nikola
#
# Purpose:
# - Read RYLR998 +RCV frames without corrupting comma-bearing JSON payloads.
# - Validate declared payload byte length.
# - Preserve E6 coordinate fields exactly.
# - Attach radio source, RSSI, SNR, and receive anomaly metadata.
# ============================================================================

import serial
from typing import Iterator, Dict, Any

_IGNORE_PREFIXES = (
    "+OK", "+ERR", "AT", "+READY",
    "+NETWORKID", "+ADDRESS", "+BAND",
    "+PARAMETER", "+CRFOP", "+MODE",
)


def read_messages(
    serial_port=None,
    baud_rate: int = 115200,
    timeout: float = 1.0,
    ser=None,
) -> Iterator[Dict[str, Any]]:
    """Yield normalized RYLR998 receive envelopes."""
    if ser is None:
        ser = serial.Serial(serial_port, baud_rate, timeout=timeout)

    while True:
        try:
            raw = ser.readline()
            if not raw:
                continue

            raw_line = raw.decode("utf-8", errors="replace").strip()
            if not raw_line:
                continue
            if raw_line.startswith(_IGNORE_PREFIXES):
                continue
            if not raw_line.startswith("+RCV="):
                print(f"[UNHANDLED] {raw_line}")
                continue

            try:
                body = raw_line[len("+RCV="):]
                first_parts = body.split(",", 2)
                if len(first_parts) != 3:
                    raise ValueError("invalid +RCV header")

                from_addr_s, length_s, remainder = first_parts
                payload_s, rssi_s, snr_s = remainder.rsplit(",", 2)

                from_addr = int(from_addr_s)
                declared_length = int(length_s)
                actual_length = len(payload_s.encode("utf-8"))

                anomalies = []
                if actual_length != declared_length:
                    anomalies.append(
                        f"PAYLOAD_LENGTH_MISMATCH:{declared_length}!={actual_length}"
                    )

                yield {
                    "from": from_addr,
                    "length": declared_length,
                    "actual_length": actual_length,
                    "data": payload_s,
                    "rssi": int(rssi_s),
                    "snr": int(snr_s),
                    "rx_anomalies": anomalies,
                    "raw_rcv": raw_line,
                }

            except Exception as parse_error:
                print(f"[PARSE ERROR] {parse_error}")
                print(f"[BAD LINE] {raw_line}")

        except Exception as rx_error:
            print(f"[RX ERROR] {rx_error}")
