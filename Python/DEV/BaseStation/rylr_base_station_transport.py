#!/usr/bin/env python3
# -*- coding: utf-8 -*-
## ============================================================================
## File: rylr_base_station_transport.py
## Version: 6.1.1
## Date: 18 May 2026
## Creator: Steven Westermire
## Assisted-by: Microsoft 365 Copilot Nikola
## ============================================================================
#
# Purpose:
#   - Base Station RYLR serial transport
#   - Own serial lifecycle and AT initialization
#   - Send ACK / NACK responses to AMU uplinks
#
# Fix log v6.1.1:
#   - _send_at(): added time.sleep(0.1) settle delay after write before
#     reading response. RYLR998 requires 50-100ms to process AT commands.
#     Without this, readline() returns empty and _send_at() times out,
#     blocking radio init indefinitely.
#
# Fix log v6.1.0:
#   - send_ack(): added
#   - send_nack(): added
#   - send_message(): added as general-purpose TX path
#   - _send_at(): +ERR=17 retry hardening
# ============================================================================

from __future__ import annotations

import serial
import time
from threading import Lock
from typing import Any, Dict, Optional

from protocol_v1 import (
    MSG_ACK,
    MSG_NACK,
    DELIVERY_BEST_EFFORT,
    DELIVERY_ACK_REQUIRED,
    make_envelope,
    encode_message,
    ack_payload,
    nack_payload,
    next_seq,
)


class RYLRTransport:
    """
    Base Station transport adapter for RYLR998 / RYLR890.

    Public interface expected by base_station.py:
      send_ack(peer_id, reply_to_seq, ack_for_type, to_addr)
      send_nack(peer_id, reply_to_seq, nack_for_type, reason, to_addr)
      send_message(msg_dict)
      close()
    """

    def __init__(
        self,
        *,
        serial_port: str = "/dev/ttyS0",
        baud_rate: int = 115200,
        timeout: float = 1.0,
        address: int = 1001,
        network_id: int = 6,
        band: int = 915000000,
        node_id: Optional[str] = None,
        retry_count: int = 3,
        debug: bool = True,
        # Silently accept any extra kwargs from base_station.py
        **_ignored,
    ):
        self.serial_port = serial_port
        self.baud_rate   = baud_rate
        self.timeout     = timeout
        self.address     = int(address)
        self.network_id  = int(network_id)
        self.band        = int(band)
        self.node_id     = node_id or f"BASE_{address}"
        self.retry_count = int(retry_count)
        self.debug       = debug

        self._seq: Dict[str, int] = {}
        self._lock = Lock()
        self._ser: Optional[serial.Serial] = None

        self._open_and_init()

    # ------------------------------------------------------------------
    # Serial / Radio init
    # ------------------------------------------------------------------

    def _open_and_init(self) -> None:
        self._ser = serial.Serial(
            self.serial_port,
            self.baud_rate,
            timeout=self.timeout,
        )
        time.sleep(0.3)   # allow module to settle after port open
        self._init_radio()

    def _init_radio(self) -> None:
        self._send_at("AT")
        self._send_at(f"AT+ADDRESS={self.address}")
        self._send_at(f"AT+NETWORKID={self.network_id}")
        self._send_at(f"AT+BAND={self.band}")

        if self.debug:
            print(
                f"[BASE RADIO] addr={self.address} "
                f"net={self.network_id} band={self.band}"
            )

    def _send_at(self, cmd: str, *, retries: int = 3) -> bool:
        """
        Send one AT command and wait for +OK or +ERR response.

        CRITICAL: time.sleep(0.1) after write is required.
        The RYLR998 needs 50-100ms to process an AT command before it
        begins transmitting its response. Without this settle delay,
        readline() returns empty and the function times out, blocking
        radio initialisation indefinitely.
        """
        assert self._ser is not None

        if self.debug:
            print(f"[BASE AT] {cmd}")

        with self._lock:
            for attempt in range(1, retries + 1):
                self._ser.write((cmd + "\r\n").encode("utf-8"))
                time.sleep(0.1)                    # ← RYLR settle delay

                deadline = time.time() + 1.5
                while time.time() < deadline:
                    raw = self._ser.readline()
                    if not raw:
                        continue
                    line = raw.decode("utf-8", errors="replace").strip()
                    if self.debug:
                        print(f"[BASE AT RX] {line}")
                    if line == "+OK":
                        return True
                    if line.startswith("+ERR=17"):
                        # Radio busy — back off and retry
                        time.sleep(0.15 * attempt)
                        break
                    if line.startswith("+ERR"):
                        return False

        return False

    def close(self) -> None:
        if self._ser and self._ser.is_open:
            self._ser.close()
            self._ser = None

    # ------------------------------------------------------------------
    # Low-level TX
    # ------------------------------------------------------------------

    def _radio_send(self, *, to_addr: int, text: str) -> bool:
        payload_len = len(text.encode("utf-8"))
        cmd = f"AT+SEND={to_addr},{payload_len},{text}"

        for attempt in range(1, self.retry_count + 1):
            if self.debug:
                print(f"[BASE TX] attempt {attempt}/{self.retry_count} -> addr={to_addr}")
            if self._send_at(cmd):
                if self.debug:
                    print(f"[BASE TX] OK")
                return True
            time.sleep(0.2 * attempt)

        if self.debug:
            print(f"[BASE TX] FAILED after {self.retry_count} attempts")
        return False

    # ------------------------------------------------------------------
    # Public TX API
    # ------------------------------------------------------------------

    def send_message(self, msg: Dict[str, Any], *, to_addr: Optional[int] = None) -> bool:
        """
        Encode and transmit a fully-formed protocol_v1 envelope.
        to_addr overrides the default target address if supplied.
        """
        try:
            wire = encode_message(msg)
        except ValueError as e:
            print(f"[BASE RADIO OUT] abort encode: {e}")
            return False

        if self.debug:
            print(f"[BASE RADIO OUT] {len(wire.encode())} bytes: {wire}")

        target = to_addr if to_addr is not None else self.address
        return self._radio_send(to_addr=target, text=wire)

    def send_ack(
        self,
        *,
        peer_id: str,
        reply_to_seq: Optional[int],
        ack_for_type: str,
        to_addr: Optional[int] = None,
    ) -> bool:
        """
        Send a protocol_v1 ACK to the AMU.

        Called by base_station.py for every DELIVERY_ACK_REQUIRED uplink:
            transport.send_ack(
                peer_id=peer_id,
                reply_to_seq=reply_to_seq,
                ack_for_type=msg_type,
                to_addr=from_addr,
            )
        """
        msg = make_envelope(
            msg_type=MSG_ACK,
            delivery_class=DELIVERY_BEST_EFFORT,
            node_id=self.node_id,
            peer_id=peer_id,
            seq=next_seq(self._seq, "ack"),
            reply_to_seq=reply_to_seq,
            payload=ack_payload(ack_for_type=ack_for_type),
        )
        return self.send_message(msg, to_addr=to_addr)

    def send_nack(
        self,
        *,
        peer_id: str,
        reply_to_seq: Optional[int],
        nack_for_type: str,
        reason: str,
        to_addr: Optional[int] = None,
    ) -> bool:
        """Send a protocol_v1 NACK to the AMU."""
        msg = make_envelope(
            msg_type=MSG_NACK,
            delivery_class=DELIVERY_ACK_REQUIRED,
            node_id=self.node_id,
            peer_id=peer_id,
            seq=next_seq(self._seq, "nack"),
            reply_to_seq=reply_to_seq,
            payload=nack_payload(nack_for_type=nack_for_type, reason=reason),
        )
        return self.send_message(msg, to_addr=to_addr)
