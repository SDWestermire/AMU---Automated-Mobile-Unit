#!/usr/bin/env python3

"""
=============================================================================
RED Sprint 1126-01
EG01-T05

monitor_beacon_state_test.py

Purpose:
    Validate BCN transport, parser, lifecycle,
    HOLDOVER transitions, SYNC LOST transitions,
    and reacquisition transitions.

Author:
    NAPI / Gunns / Mr. Nikola
=============================================================================
"""

import re
import serial
import time

from dataclasses import asdict

from monitor_beacon_v2 import BeaconMonitor


PORT = "/dev/ttyS0"
BAUDRATE = 115200


BCN_PATTERN = re.compile(
    r"^\+RCV=(\d+),(\d+),(BCN\|(\d+)),(-?\d+),(-?\d+)$"
)


def parse_rcv_message(line):

    match = BCN_PATTERN.match(line)

    if not match:
        return None

    return {
        "source": int(match.group(1)),
        "declared_length": int(match.group(2)),
        "payload": match.group(3),
        "sequence": int(match.group(4)),
        "rssi": int(match.group(5)),
        "snr": int(match.group(6)),
    }


def display_state(monitor):

    snapshot = monitor.snapshot()

    print(asdict(snapshot))


def main():

    monitor = BeaconMonitor()

    print("===================================")
    print("RED Sprint 1126-01")
    print("Monitor Beacon State Test")
    print("===================================")
    print(f"Port: {PORT}")
    print()

    print("INITIAL STATE")

    display_state(monitor)

    print()

    radio = serial.Serial(
        PORT,
        BAUDRATE,
        timeout=1
    )

    last_state = monitor.snapshot().sync_state

    try:

        while True:

            raw = radio.readline()

            #
            # No packet received.
            #
            if not raw:

                previous_state = monitor.snapshot().sync_state

                monitor.service()

                current_state = monitor.snapshot().sync_state

                if current_state != previous_state:

                    print()
                    print(
                        "STATE CHANGE:"
                    )

                    print(
                        f"{previous_state}"
                        f" -> "
                        f"{current_state}"
                    )

                    display_state(monitor)

                continue

            #
            # Packet received.
            #
            line = raw.decode(
                errors="ignore"
            ).strip()

            print()
            print(f"RAW: {line}")

            parsed = parse_rcv_message(line)

            if not parsed:

                print("IGNORED")

                continue

            sequence = parsed["sequence"]

            print(
                f"RECEIVED BCN|{sequence}"
            )

            monitor.observe(sequence)

            print(
                f"RSSI={parsed['rssi']} "
                f"SNR={parsed['snr']}"
            )

            print("STATE:")

            display_state(monitor)

            last_state = (
                monitor.snapshot().sync_state
            )

    except KeyboardInterrupt:

        print()
        print("Test terminated.")

    finally:

        radio.close()


if __name__ == "__main__":
    main()