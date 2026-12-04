"""Pi-side command writer and ACK correlator for the Pico CDC data channel."""

import json
import threading


class PicoCommandClient:
    def __init__(self, serial_port, initial_seq=0):
        if isinstance(initial_seq, bool) or not isinstance(initial_seq, int) or initial_seq < 0:
            raise ValueError("initial_seq must be a non-negative integer")
        self.serial_port = serial_port
        self._seq = initial_seq
        self._pending = {}
        self._lock = threading.Lock()

    def send_command(self, command, args=None):
        if not isinstance(command, str) or not command:
            raise ValueError("command must be a non-empty string")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise ValueError("command args must be a mapping")

        with self._lock:
            self._seq += 1
            seq = self._seq
            frame = json.dumps({
                "type": "CMD",
                "seq": seq,
                "cmd": command,
                "args": args,
            }, separators=(",", ":")) + "\n"
            encoded = frame.encode("utf-8")
            self._pending[seq] = (encoded, command)
            try:
                written = self.serial_port.write(encoded)
                if written is not None and written != len(encoded):
                    raise IOError("incomplete CDC command write")
            except Exception:
                self._pending.pop(seq, None)
                raise
            return seq

    def retry(self, seq):
        """Resend the identical pending frame so Pico replay protection applies."""
        with self._lock:
            pending = self._pending.get(seq)
            if pending is None:
                raise KeyError("no pending command for sequence {}".format(seq))
            frame = pending[0]
            written = self.serial_port.write(frame)
            if written is not None and written != len(frame):
                raise IOError("incomplete CDC command retry")

    def handle_ack(self, message):
        if not isinstance(message, dict) or message.get("type") != "ACK":
            return None
        seq = message.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            return None
        if not isinstance(message.get("cmd"), str):
            return None
        if message.get("status") not in ("ACCEPTED", "REJECTED"):
            return None
        if message.get("application") not in (
                "NOT_APPLIED", "UNAVAILABLE", "APPLIED", "FAILED"):
            return None
        with self._lock:
            pending = self._pending.get(seq)
            if pending is None or message.get("cmd") != pending[1]:
                return None
            del self._pending[seq]
        return message

    def pending_sequences(self):
        with self._lock:
            return tuple(sorted(self._pending))
