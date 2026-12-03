#!/usr/bin/env python3
"""
=============================================================================
NAPI RED Sprint 1126-01
Beacon Transmitter
BT-02 Diagnostic Edition 
Version: 0.1
Date:  7 Nov 2026

Purpose:
    Publish BCN|SEQ synchronization messages and provide
    detailed radio diagnostics.

Author:
    Gunns / Mr. Nikola

Status:
    RED Sprint 1126-01
=============================================================================
"""

import csv
import serial
import time
from pathlib import Path
from datetime import datetime

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

PORT = "/dev/ttyUSB0"
BAUDRATE = 115200

DESTINATION = 3

BEACON_COUNT = 100
BEACON_INTERVAL = 14.0

OUTPUT_FILE = (
    Path.home()
    / "Documents"
    / f"beacon_log_{datetime.now():%Y%m%d_%H%M%S}.csv"
)

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def raw_command(radio, command, timeout_s=2.0):
    print()
    print(f"SENDING: {repr(command)}")

    radio.reset_input_buffer()
    radio.write(command.encode())
    radio.flush()

    start = time.time()
    response_bytes = bytearray()

    while (time.time() - start) < timeout_s:

        waiting = radio.in_waiting

        if waiting:
            response_bytes.extend(
                radio.read(waiting)
            )

            decoded_so_far = response_bytes.decode(
                errors="ignore"
            )

            #
            # Return immediately when radio
            # acknowledges receipt.
            #
            if "+OK" in decoded_so_far:
                break

        time.sleep(0.01)

    response = bytes(response_bytes)

    print(f"RESPONSE RAW : {repr(response)}")

    try:
        decoded = response.decode(
            errors="ignore"
        )
    except Exception:
        decoded = ""

    print(f"RESPONSE TEXT: {repr(decoded)}")

    return decoded


def radio_self_test(radio):

    print()
    print("===================================")
    print("RADIO VALIDATION")
    print("===================================")

    response = raw_command(
        radio,
        "AT\r\n"
    )

    if "+OK" not in response:
        raise RuntimeError(
            "RYLR998 failed AT validation."
        )

    print()
    print("RADIO VALIDATION PASS")
    print()


def build_beacon(sequence):
    return f"BCN|{sequence}"


def send_beacon(radio, sequence):

    payload = build_beacon(sequence)

    length = len(payload)

    command = (
        f"AT+SEND="
        f"{DESTINATION},"
        f"{length},"
        f"{payload}\r\n"
    )

    response = raw_command(
        radio,
        command
    )

    return payload, response


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():

    print()
    print("NAPI Beacon Transmitter")
    print("-----------------------")
    print(f"Port:            {PORT}")
    print(f"Baud:            {BAUDRATE}")
    print(f"Destination:     {DESTINATION}")
    print(f"Beacon Count:    {BEACON_COUNT}")
    print(f"Beacon Interval: {BEACON_INTERVAL}")
    print(f"Output File:     {OUTPUT_FILE}")
    print()

    radio = serial.Serial(
        PORT,
        BAUDRATE,
        timeout=2
    )

    print("Serial Port Opened")
    print()

    #
    # Capture anything already waiting.
    #
    time.sleep(1)

    startup = radio.read_all()

    print(
        "STARTUP BUFFER:",
        repr(startup)
    )

    radio_self_test(radio)

    with open(
        OUTPUT_FILE,
        "w",
        newline=""
    ) as logfile:

        writer = csv.writer(logfile)

        writer.writerow([
            "timestamp",
            "sequence",
            "payload",
            "response"
        ])

        #
        # Absolute-time scheduler.
        #
        # Prevents the TX cycle from becoming:
        #
        #   radio_delay + 14s
        #
        # and keeps transmissions on a true
        # 14-second cadence.
        #
        next_tx = time.time()

        for sequence in range(
            1,
            BEACON_COUNT + 1
        ):

            now = time.time()

            if now < next_tx:
                time.sleep(
                    next_tx - now
                )

            payload, response = send_beacon(
                radio,
                sequence
            )

            timestamp = datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S.%f"
            )[:-3]

            print()
            print(
                f"{timestamp} | "
                f"SEQ={sequence:03d} | "
                f"PAYLOAD={payload}"
            )

            writer.writerow([
                timestamp,
                sequence,
                payload,
                response
            ])

            logfile.flush()

            next_tx += BEACON_INTERVAL

    print()
    print("Beacon transmission complete.")

    radio.close()


if __name__ == "__main__":
    main()