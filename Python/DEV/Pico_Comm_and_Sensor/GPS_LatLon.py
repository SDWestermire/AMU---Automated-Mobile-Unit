# ============================================================================
# File: GPS_LatLon.py
# Version: 6.0.0.2.2
# Date: 7 September 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola
# Status: IN DEVELOPMENT - CIRCUITPYTHON BYTEARRAY-COMPATIBILITY TEST
#
# Purpose:
# - Read NMEA GPS data on Pico UART GP4/GP5 at 9600 baud.
# - Reconstruct sentences split across multiple UART reads.
# - Separate multiple sentences delivered in one UART read.
# - Reject malformed, checksum-invalid, or no-fix sentences.
# - Preserve six decimal places for Pico-to-RPi USB CDC telemetry.
# - Provide compatibility through poll_lat_lon() and get_lat_lon().
#
# Revision 6.0.0.2:
# - Added a persistent module-level UART receive buffer.
# - Retains incomplete NMEA fragments for the next polling cycle.
# - Extracts complete $...*XX sentences without relying on readline boundaries.
# - Discards leading garbage and bounds the retained buffer size.
# - Continues scanning after malformed or checksum-invalid sentences.
# - Returns only fresh, checksum-valid fixes parsed during the current poll.
#
# LOSSLESS Note:
# - Version 6.0.0.1 remains retained as the strict non-buffered baseline.
# - Version 6.0.0.2.1 remains retained as the bytearray-deletion failure baseline.
#
# Revision 6.0.0.2.2:
# - Replaced unsupported CircuitPython bytearray item/slice deletion with
#   compatible bytearray reassignment and line-ending index trimming.
# ============================================================================

import board
import busio
import time

DEBUG = False
GPS_PRECISION = 6
UART_READ_SIZE = 128
MAX_BUFFER_BYTES = 2048
DEFAULT_POLL_WINDOW_S = 0.35

# Persistent receive buffer. Incomplete data remains here for the next call.
_rx_buffer = bytearray()

try:
    gps_uart = busio.UART(
        tx=board.GP4,
        rx=board.GP5,
        baudrate=9600,
        timeout=0.05,
        receiver_buffer_size=2048,
    )
except Exception as exc:
    if DEBUG:
        print("[GPS] UART init failed:", exc)
    gps_uart = None


def _debug(*args):
    if DEBUG:
        print(*args)


def reset_rx_buffer():
    """Clear only the software reconstruction buffer."""
    global _rx_buffer
    _rx_buffer = bytearray()


def nmea_checksum_valid(sentence):
    """Return True only for a complete NMEA sentence with a valid checksum."""
    if not sentence or not sentence.startswith("$") or "*" not in sentence:
        return False

    body, supplied = sentence[1:].split("*", 1)
    supplied = supplied[:2]
    if len(supplied) != 2:
        return False

    checksum = 0
    for char in body:
        checksum ^= ord(char)

    try:
        return checksum == int(supplied, 16)
    except ValueError:
        return False


def _append_uart_bytes():
    """Read available UART bytes and append them to the persistent buffer."""
    global _rx_buffer

    if gps_uart is None:
        return 0

    try:
        waiting = gps_uart.in_waiting
    except Exception:
        waiting = 0

    read_size = min(max(waiting, 1), UART_READ_SIZE)

    try:
        chunk = gps_uart.read(read_size)
    except Exception as exc:
        _debug("[GPS] UART read error:", exc)
        return 0

    if not chunk:
        return 0

    _rx_buffer.extend(chunk)

    # Prevent unlimited growth after extended corruption or wiring trouble.
    if len(_rx_buffer) > MAX_BUFFER_BYTES:
        last_dollar = _rx_buffer.rfind(b"$")
        if last_dollar >= 0:
            _rx_buffer = _rx_buffer[last_dollar:]
        else:
            _rx_buffer = bytearray()

        if len(_rx_buffer) > MAX_BUFFER_BYTES:
            _rx_buffer = _rx_buffer[-MAX_BUFFER_BYTES:]

        _debug("[GPS] RX buffer bounded to", len(_rx_buffer), "bytes")

    return len(chunk)


def _extract_next_sentence():
    """Remove and return one complete $...*XX sentence from the buffer."""
    global _rx_buffer

    while True:
        start = _rx_buffer.find(b"$")
        if start < 0:
            # No possible sentence start exists. Discard garbage.
            if _rx_buffer:
                _debug("[GPS] Discarding garbage bytes:", len(_rx_buffer))
                _rx_buffer = bytearray()
            return None

        if start > 0:
            _rx_buffer = bytearray(_rx_buffer[start:])

        # If another '$' occurs before a checksum marker, the first fragment
        # was incomplete. Drop it and restart from the newer sentence.
        next_start = _rx_buffer.find(b"$", 1)
        star = _rx_buffer.find(b"*", 1)

        if next_start >= 0 and (star < 0 or next_start < star):
            _debug("[GPS] Dropping incomplete fragment:", bytes(_rx_buffer[:next_start]))
            _rx_buffer = bytearray(_rx_buffer[next_start:])
            # Restart naturally at the top of the enclosing while loop.
        else:
            if star < 0:
                return None

            # A complete checksum requires '*' followed by exactly two hex bytes.
            if len(_rx_buffer) < star + 3:
                return None

            candidate_bytes = bytes(_rx_buffer[:star + 3])
            _rx_buffer = bytearray(_rx_buffer[star + 3:])

            # Remove line-ending bytes without unsupported bytearray deletion.
            trim_index = 0
            while (
                trim_index < len(_rx_buffer)
                and _rx_buffer[trim_index] in (10, 13)
            ):
                trim_index += 1
            if trim_index:
                _rx_buffer = bytearray(_rx_buffer[trim_index:])

            try:
                candidate = candidate_bytes.decode("ascii")
            except UnicodeError:
                _debug("[GPS] Rejected non-ASCII candidate")
            else:
                return candidate


def _parse_coordinate(raw_value, direction, degree_digits):
    if not raw_value or not direction:
        return None

    try:
        degrees = int(raw_value[:degree_digits])
        minutes = float(raw_value[degree_digits:])
    except (ValueError, TypeError):
        return None

    if minutes < 0.0 or minutes >= 60.0:
        return None

    value = degrees + minutes / 60.0
    direction = direction.upper()

    if direction in ("S", "W"):
        value = -value
    elif direction not in ("N", "E"):
        return None

    return round(value, GPS_PRECISION)


def _parse_lat_lon(raw_lat, lat_dir, raw_lon, lon_dir):
    lat = _parse_coordinate(raw_lat, lat_dir, 2)
    lon = _parse_coordinate(raw_lon, lon_dir, 3)

    if lat is None or lon is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None

    return lat, lon


def _float_or_none(value):
    try:
        return float(value) if value != "" else None
    except (ValueError, TypeError):
        return None


def _int_or_none(value):
    try:
        return int(value) if value != "" else None
    except (ValueError, TypeError):
        return None


def parse_nmea(sentence):
    """Return a validated GPS dictionary, or None."""
    if not nmea_checksum_valid(sentence):
        _debug("[GPS] Rejected checksum:", sentence)
        return None

    data = sentence.split("*", 1)[0].split(",")
    message_type = data[0]

    try:
        if message_type == "$GPGGA":
            if len(data) < 10:
                return None

            fix_quality = _int_or_none(data[6])
            if fix_quality is None or fix_quality <= 0:
                return None

            coords = _parse_lat_lon(data[2], data[3], data[4], data[5])
            if coords is None:
                return None

            return {
                "lat": coords[0],
                "lon": coords[1],
                "fix": True,
                "utc": data[1] or None,
                "source": "GPGGA",
                "fix_quality": fix_quality,
                "satellites": _int_or_none(data[7]),
                "hdop": _float_or_none(data[8]),
            }

        if message_type == "$GPRMC":
            if len(data) < 7 or data[2] != "A":
                return None

            coords = _parse_lat_lon(data[3], data[4], data[5], data[6])
            if coords is None:
                return None

            return {
                "lat": coords[0],
                "lon": coords[1],
                "fix": True,
                "utc": data[1] or None,
                "source": "GPRMC",
                "fix_quality": 1,
                "satellites": None,
                "hdop": None,
            }

        if message_type == "$GPGLL":
            if len(data) < 7 or data[6] != "A":
                return None

            coords = _parse_lat_lon(data[1], data[2], data[3], data[4])
            if coords is None:
                return None

            return {
                "lat": coords[0],
                "lon": coords[1],
                "fix": True,
                "utc": data[5] or None,
                "source": "GPGLL",
                "fix_quality": 1,
                "satellites": None,
                "hdop": None,
            }

    except (IndexError, ValueError, TypeError) as exc:
        _debug("[GPS] Parse error:", exc, sentence)

    return None


def poll_gps_data(max_lines=20, poll_window_s=DEFAULT_POLL_WINDOW_S):
    """
    Return the newest fresh, checksum-valid GPS fix parsed during this poll.

    Incomplete UART data stays in _rx_buffer for the following call. No
    previous coordinate is returned when the current poll yields no valid fix.
    """
    if gps_uart is None:
        return None

    newest = None
    parsed_sentences = 0
    deadline = time.monotonic() + poll_window_s

    while time.monotonic() < deadline and parsed_sentences < max_lines:
        _append_uart_bytes()

        extracted_any = False
        while parsed_sentences < max_lines:
            sentence = _extract_next_sentence()
            if sentence is None:
                break

            extracted_any = True
            parsed_sentences += 1
            parsed = parse_nmea(sentence)
            if parsed is not None:
                newest = parsed

        if newest is not None and not extracted_any:
            break

        if not extracted_any:
            time.sleep(0.005)

    return newest


def poll_lat_lon(max_lines=20):
    """Compatibility helper returning (lat, lon), or None."""
    data = poll_gps_data(max_lines=max_lines)
    if data is None:
        return None
    return data["lat"], data["lon"]


def get_lat_lon():
    """Blocking compatibility helper returning only a newly parsed valid fix."""
    while True:
        coords = poll_lat_lon(max_lines=20)
        if coords is not None:
            return coords
        time.sleep(0.05)


def coords_changed(new, old, threshold=0.000001):
    if new is None:
        return False
    if old is None:
        return True
    return (
        abs(new[0] - old[0]) >= threshold
        or abs(new[1] - old[1]) >= threshold
    )


if __name__ == "__main__":
    print("[GPS] Buffered validated GPS monitor v6.0.0.2 started")

    while True:
        gps = poll_gps_data(max_lines=30, poll_window_s=0.75)

        if gps is None:
            print("[GPS] NO FRESH VALID FIX | buffered_bytes={}".format(
                len(_rx_buffer)
            ))
        else:
            print(
                "[GPS] lat={:.6f} lon={:.6f} src={} utc={} "
                "quality={} sats={} hdop={} buffered_bytes={}".format(
                    gps["lat"],
                    gps["lon"],
                    gps["source"],
                    gps["utc"],
                    gps["fix_quality"],
                    gps["satellites"],
                    gps["hdop"],
                    len(_rx_buffer),
                )
            )

        time.sleep(0.25)
