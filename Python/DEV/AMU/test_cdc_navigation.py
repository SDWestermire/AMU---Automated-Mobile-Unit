#!/usr/bin/env python3
"""Focused tests for the Pico CDC command contract and advisory guidance."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "Pico_Comm_and_Sensor"))

from amu_cdc_commands import PicoCommandProcessor
from amu_cdc_client import PicoCommandClient
from navigation_guidance import BoundedGuidance


class FakeOutputs:
    def __init__(self):
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1
        return True


class FakeSerial:
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(data)
        return len(data)


class RetryStopOutputs(FakeOutputs):
    def stop(self):
        self.stop_calls += 1
        return self.stop_calls > 1


def command(seq, name, args=None):
    return json.dumps({
        "type": "CMD",
        "seq": seq,
        "cmd": name,
        "args": {} if args is None else args,
    })


def run_tests():
    outputs = FakeOutputs()
    processor = PicoCommandProcessor(outputs=outputs)

    accepted = processor.process_line(command(1, "EMERGENCY_STOP"))
    assert accepted["status"] == "ACCEPTED"
    assert accepted["application"] == "APPLIED"
    assert accepted["applied"] is True
    assert outputs.stop_calls == 1

    duplicate = processor.process_line(command(1, "EMERGENCY_STOP"))
    assert duplicate["duplicate"] is True
    assert outputs.stop_calls == 1

    conflict = processor.process_line(command(1, "START_PATROL"))
    assert conflict["reason"] == "SEQUENCE_REPLAY_CONFLICT"
    stale = processor.process_line(command(0, "STOP"))
    assert stale["status"] == "ACCEPTED"
    assert stale["reason"] == "PREEMPTIVE_STOP"
    motion = processor.process_line(command(2, "START_PATROL"))
    assert motion["status"] == "REJECTED"
    assert motion["reason"] == "MOTION_DISABLED"
    assert outputs.stop_calls == 2

    invalid_json = processor.process_line(b"{")
    assert invalid_json["reason"] == "INVALID_JSON"
    invalid_seq = processor.process_line(command(True, "STOP"))
    assert invalid_seq["reason"] == "INVALID_SEQUENCE"
    invalid_stop_args = processor.process_line(command(3, "STOP", {"speed": 0.1}))
    assert invalid_stop_args["reason"] == "INVALID_ARGUMENTS"
    invalid_args = processor.process_line(command(4, "STOP", []))
    assert invalid_args["reason"] == "INVALID_COMMAND"

    unavailable = PicoCommandProcessor().process_line(command(1, "HALT"))
    assert unavailable["status"] == "ACCEPTED"
    assert unavailable["application"] == "UNAVAILABLE"
    assert unavailable["applied"] is False

    watchdog_outputs = FakeOutputs()
    watchdog = PicoCommandProcessor(
        outputs=watchdog_outputs,
        watchdog_timeout_s=1.0,
    )
    watchdog.tick(0.0, True)
    watchdog.set_outputs_active(0.0)
    watchdog.tick(0.99, True)
    assert watchdog_outputs.stop_calls == 0
    watchdog.tick(1.0, True)
    assert watchdog_outputs.stop_calls == 1
    assert watchdog.last_stop_reason == "WATCHDOG_EXPIRED"
    watchdog.set_outputs_active(2.0)
    watchdog.tick(2.1, False)
    assert watchdog_outputs.stop_calls == 2
    assert watchdog.last_stop_reason == "CDC_DISCONNECTED"
    try:
        PicoCommandProcessor(watchdog_timeout_s=float("nan"))
    except ValueError:
        pass
    else:
        raise AssertionError("non-finite watchdog timeout was accepted")

    retry_outputs = RetryStopOutputs()
    retry_watchdog = PicoCommandProcessor(
        outputs=retry_outputs,
        watchdog_timeout_s=1.0,
    )
    retry_watchdog.tick(0.0, True)
    retry_watchdog.set_outputs_active(0.0)
    retry_watchdog.tick(1.0, True)
    assert retry_outputs.stop_calls == 1
    retry_watchdog.tick(1.1, True)
    assert retry_outputs.stop_calls == 2
    assert retry_watchdog.last_stop_reason == "WATCHDOG_EXPIRED"

    serial_port = FakeSerial()
    client = PicoCommandClient(serial_port)
    seq = client.send_command("HALT")
    assert seq == 1
    assert json.loads(serial_port.writes[0])["seq"] == seq
    client.retry(seq)
    assert serial_port.writes[0] == serial_port.writes[1]
    assert client.handle_ack({"type": "ACK", "seq": 99,
                              "status": "ACCEPTED", "application": "APPLIED"}) is None
    wrong_command_ack = {"type": "ACK", "seq": seq, "cmd": "STOP",
                         "status": "ACCEPTED", "application": "APPLIED"}
    assert client.handle_ack(wrong_command_ack) is None
    ack = {"type": "ACK", "seq": seq, "cmd": "HALT", "status": "ACCEPTED",
           "application": "UNAVAILABLE", "applied": False}
    assert client.handle_ack(ack) == ack
    assert client.pending_sequences() == ()

    guidance = BoundedGuidance([[33.001, -117.0]])
    location = {"fix": True, "lat": 33.0, "lon": -117.0}
    guidance.update_location(location, 10.0)
    guidance.update_heading(359.0, 10.0)
    result = guidance.calculate(10.0)
    assert result["state"] == "GUIDANCE"
    assert result["waypoint_index"] == 0
    assert 0.0 <= result["bearing_deg"] < 360.0
    assert 0.0 < result["heading_error_deg"] <= 1.0
    assert 110.0 <= result["distance_m"] <= 112.0
    assert result["motion_enabled"] is False

    fresh_boundary = guidance.calculate(11.999)
    assert fresh_boundary["state"] == "GUIDANCE"
    assert fresh_boundary["motion_enabled"] is False

    stale_gps = BoundedGuidance([[33.001, -117.0]])
    stale_gps.update_location(location, 10.0)
    stale_gps.update_heading(359.0, 11.5)
    stale_gps_result = stale_gps.calculate(12.0)
    assert stale_gps_result["state"] == "STALE_GPS"
    assert stale_gps_result["bearing_deg"] is None
    assert stale_gps_result["motion_enabled"] is False

    stale_heading = BoundedGuidance([[33.001, -117.0]])
    stale_heading.update_location(location, 11.5)
    stale_heading.update_heading(359.0, 10.0)
    stale_heading_result = stale_heading.calculate(12.0)
    assert stale_heading_result["state"] == "STALE_HEADING"
    assert stale_heading_result["distance_m"] is None
    assert stale_heading_result["motion_enabled"] is False

    waiting_for_fix = BoundedGuidance([[33.001, -117.0]])
    waiting_for_fix.update_location(
        {"fix": False, "lat": None, "lon": None}, 12.0
    )
    waiting = waiting_for_fix.calculate(12.0)
    assert waiting["state"] == "WAITING_FOR_GPS"
    assert waiting["distance_m"] is None

    waiting_for_heading = BoundedGuidance([[33.001, -117.0]])
    waiting_for_heading.update_location(location, 12.0)
    waiting = waiting_for_heading.calculate(12.0)
    assert waiting["state"] == "WAITING_FOR_HEADING"

    for bad_route in ([], [[91, 0]], [[0, 181]]):
        try:
            BoundedGuidance(bad_route)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid waypoint route was accepted")
    try:
        BoundedGuidance([[33.001, -117.0]], gps_freshness_s=float("nan"))
    except ValueError:
        pass
    else:
        raise AssertionError("non-finite GPS freshness was accepted")

    print("PASS: CDC command safety and bounded navigation tests")


if __name__ == "__main__":
    run_tests()
