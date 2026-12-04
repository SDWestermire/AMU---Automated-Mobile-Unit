"""Fail-closed command handling for the Pico USB CDC data channel."""

import json
import math
import time


_STOP_COMMANDS = ("HALT", "STOP", "EMERGENCY_STOP")
_MOTION_COMMANDS = (
    "START_PATROL",
    "GOTO_WAYPOINT",
    "SET_MODE",
    "ASSIST",
    "RETURN_HOME",
    "CANCEL_ASSIST",
)


def _is_sequence(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _ack(seq, command, status, application, reason=None):
    result = {
        "type": "ACK",
        "seq": seq,
        "cmd": command,
        "status": status,
        "application": application,
        "applied": application == "APPLIED",
    }
    if reason:
        result["reason"] = reason
    return result


class PicoCommandProcessor:
    """Validates sequenced commands; motion remains deliberately unsupported."""

    def __init__(self, outputs=None, watchdog_timeout_s=None):
        if watchdog_timeout_s is not None:
            if (isinstance(watchdog_timeout_s, bool)
                    or not isinstance(watchdog_timeout_s, (int, float))
                    or not math.isfinite(float(watchdog_timeout_s))
                    or watchdog_timeout_s <= 0):
                raise ValueError("watchdog_timeout_s must be positive or None")
        self.outputs = outputs
        self.watchdog_timeout_s = watchdog_timeout_s
        self.last_seq = None
        self._last_request = None
        self._last_ack = None
        self._last_connected = None
        self._outputs_active = False
        self._last_keepalive = None
        self.last_stop_reason = None

    def _safe_stop(self, reason):
        self.last_stop_reason = reason
        if self.outputs is None or not callable(getattr(self.outputs, "stop", None)):
            return "UNAVAILABLE"
        try:
            result = self.outputs.stop()
        except Exception:
            return "FAILED"
        if result is False:
            return "FAILED"
        self._outputs_active = False
        self._last_keepalive = None
        return "APPLIED"

    def process_line(self, raw, now=None):
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            message = json.loads(raw)
        except (ValueError, TypeError, UnicodeError):
            return _ack(None, None, "REJECTED", "NOT_APPLIED", "INVALID_JSON")

        if not isinstance(message, dict) or message.get("type") != "CMD":
            return _ack(None, None, "REJECTED", "NOT_APPLIED", "INVALID_MESSAGE")

        seq = message.get("seq")
        command = message.get("cmd")
        args = message.get("args", {})
        if not _is_sequence(seq):
            return _ack(None, command, "REJECTED", "NOT_APPLIED", "INVALID_SEQUENCE")
        if not isinstance(command, str) or not isinstance(args, dict):
            return _ack(seq, command, "REJECTED", "NOT_APPLIED", "INVALID_COMMAND")

        request = {"cmd": command, "args": args}
        if (command in _STOP_COMMANDS and not args
                and self.last_seq is not None and seq < self.last_seq):
            application = self._safe_stop(command)
            return _ack(seq, command, "ACCEPTED", application, "PREEMPTIVE_STOP")
        if seq == self.last_seq:
            if request == self._last_request and self._last_ack is not None:
                duplicate_ack = dict(self._last_ack)
                duplicate_ack["duplicate"] = True
                return duplicate_ack
            if command in _STOP_COMMANDS and not args:
                application = self._safe_stop(command)
                return _ack(seq, command, "ACCEPTED", application, "PREEMPTIVE_STOP")
            return _ack(seq, command, "REJECTED", "NOT_APPLIED", "SEQUENCE_REPLAY_CONFLICT")
        if self.last_seq is not None and seq < self.last_seq:
            return _ack(seq, command, "REJECTED", "NOT_APPLIED", "STALE_SEQUENCE")

        self.last_seq = seq
        self._last_request = request
        if command in _STOP_COMMANDS:
            if args:
                response = _ack(seq, command, "REJECTED", "NOT_APPLIED", "INVALID_ARGUMENTS")
            else:
                application = self._safe_stop(command)
                response = _ack(seq, command, "ACCEPTED", application)
        elif command == "PING":
            if args:
                response = _ack(seq, command, "REJECTED", "NOT_APPLIED", "INVALID_ARGUMENTS")
            else:
                if now is None:
                    now = time.monotonic()
                self.keepalive(now)
                response = _ack(seq, command, "ACCEPTED", "NOT_APPLIED")
        elif command in _MOTION_COMMANDS:
            response = _ack(seq, command, "REJECTED", "NOT_APPLIED", "MOTION_DISABLED")
        else:
            response = _ack(seq, command, "REJECTED", "NOT_APPLIED", "UNKNOWN_COMMAND")

        self._last_ack = response
        return response

    def set_outputs_active(self, now):
        """Arm watchdog accounting after a future supported driver applies motion."""
        self._outputs_active = True
        self._last_keepalive = now

    def keepalive(self, now):
        if self._outputs_active:
            self._last_keepalive = now

    def tick(self, now, connected):
        """Stop on CDC link loss or watchdog expiry; never queues commands."""
        if not connected:
            if self._last_connected is not False or self._outputs_active:
                application = self._safe_stop("CDC_DISCONNECTED")
                self._last_connected = False
                return application
            self._last_connected = False
            return None

        self._last_connected = True
        if (self._outputs_active
                and self.watchdog_timeout_s is not None
                and self._last_keepalive is not None
                and now - self._last_keepalive >= self.watchdog_timeout_s):
            return self._safe_stop("WATCHDOG_EXPIRED")
        return None
