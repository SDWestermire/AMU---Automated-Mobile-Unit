# ============================================================================
# File: code.py
# Version: 6.0.0.5
# Date: 8 October 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola
# Status: IN DEVELOPMENT - NO-SAVED-OFFSETS A/B TEST
#
# Purpose:
# - Publish Pico GPS and BNO055 telemetry over USB CDC using NDJSON.
# - Preserve six-decimal GPS coordinates using integer microdegrees.
# - Keep human console output separate from the machine data channel.
# - Preserve GPS telemetry when the IMU is unavailable.
#
# Revision 6.0.0.3:
# - Preserved all 6.0.0.2 GPS E6 and compatibility fields.
# - Created one persistent shared I2C bus for the application's lifetime.
# - Corrected calibration order to SYS/GYR/ACC/MAG end to end.
# - Deliberately disables saved IMU offset loading for controlled A/B testing.
# - BNO055 calibrates naturally in the current installed environment.
# - Compatible with legacy driver initialize(mode_name, ext_crystal).
# - Adds IMU boot-failure and runtime-failure degraded operation.
# - Retries IMU initialization every five seconds without recreating I2C.
# - STATE and LOC continue while the IMU is unavailable.
# - Added sequence values to ATT and LOC.
# - Added machine-readable IMU health and retry-state fields to STATE.
# ============================================================================

import time
import json
import usb_cdc
import board
import busio

from imu_bno055 import BNO055IMU
from GPS_LatLon import poll_gps_data
from amu_cdc_commands import PicoCommandProcessor

TX_INTERVAL_S = 0.5
IMU_RETRY_INTERVAL_S = 5.0
MAX_COMMAND_LINE_BYTES = 1024
MAX_COMMAND_READ_BYTES_PER_CYCLE = 512
CODE_VERSION = "PICO_SENSOR_6.0.0.5_NO_OFFSETS"
GPS_PARSER_VERSION = "GPS_LATLON_6.0.0.2.2"
COORDINATE_ENCODING = "E6_MICRODEGREES"
MICRODEGREE_SCALE = 1000000
SAVED_OFFSET_LOADING_ENABLED = False

I2C_SDA_PIN = board.GP0
I2C_SCL_PIN = board.GP1


def cprint(*args):
    if not usb_cdc.console:
        return
    try:
        line = " ".join(str(item) for item in args) + "\n"
        usb_cdc.console.write(line.encode("utf-8"))
    except Exception:
        pass


def write_ndjson(obj):
    if not usb_cdc.data:
        return
    try:
        usb_cdc.data.write((json.dumps(obj) + "\n").encode("utf-8"))
    except Exception as exc:
        cprint("[ERR] CDC write:", exc)


def poll_commands(processor, command_buffer):
    data = usb_cdc.data
    connected = bool(data and getattr(data, "connected", False))
    stop_application = processor.tick(time.monotonic(), connected)
    if stop_application in ("FAILED", "UNAVAILABLE"):
        cprint("[SAFETY WARN] safe-stop {}: {}".format(
            processor.last_stop_reason, stop_application))
    if not connected:
        command_buffer.clear()
        return

    try:
        waiting = data.in_waiting
        if waiting <= 0:
            return
        chunk = data.read(min(waiting, MAX_COMMAND_READ_BYTES_PER_CYCLE))
    except Exception as exc:
        cprint("[ERR] CDC command read:", exc)
        stop_application = processor.tick(time.monotonic(), False)
        if stop_application in ("FAILED", "UNAVAILABLE"):
            cprint("[SAFETY WARN] safe-stop {}: {}".format(
                processor.last_stop_reason, stop_application))
        command_buffer.clear()
        return

    if not chunk:
        return
    command_buffer.extend(chunk)
    while True:
        try:
            newline = command_buffer.index(b"\n")
        except ValueError:
            if len(command_buffer) > MAX_COMMAND_LINE_BYTES:
                command_buffer.clear()
                write_ndjson({
                    "type": "ACK",
                    "seq": None,
                    "cmd": None,
                    "status": "REJECTED",
                    "application": "NOT_APPLIED",
                    "applied": False,
                    "reason": "LINE_TOO_LONG",
                })
            return

        if newline > MAX_COMMAND_LINE_BYTES:
            del command_buffer[:newline + 1]
            write_ndjson({
                "type": "ACK",
                "seq": None,
                "cmd": None,
                "status": "REJECTED",
                "application": "NOT_APPLIED",
                "applied": False,
                "reason": "LINE_TOO_LONG",
            })
            continue

        line = bytes(command_buffer[:newline]).strip()
        del command_buffer[:newline + 1]
        if line:
            write_ndjson(processor.process_line(line))


def get_initialization_offsets():
    """
    Return no saved offsets for this controlled A/B test.

    The existing imu_offsets.bin file, if present, is deliberately ignored
    and is not modified or deleted.
    """
    cprint("[TEST] Saved IMU offsets disabled")
    cprint("[TEST] BNO055 will calibrate in the current environment")
    return None

def init_imu(i2c):
    imu = BNO055IMU(i2c=i2c, debug=False)
    imu.initialize(
        "NDOF",
        ext_crystal=True,
    )
    return imu


def try_init_imu(i2c):
    try:
        imu = init_imu(i2c)
        cprint("[OK] BNO055 initialized in NDOF mode")
        return imu
    except Exception as exc:
        cprint("[WARN] BNO055 initialization failed:", exc)
        return None


def empty_gps_snapshot(source_data=None):
    source_data = source_data or {}
    return {
        "lat": None,
        "lon": None,
        "lat_e6": None,
        "lon_e6": None,
        "fix": False,
        "source": source_data.get("source"),
        "utc": source_data.get("utc"),
        "fix_quality": source_data.get("fix_quality"),
        "satellites": source_data.get("satellites"),
        "hdop": source_data.get("hdop"),
    }


def build_gps_snapshot():
    data = poll_gps_data(max_lines=20)
    if data is None:
        return empty_gps_snapshot()

    lat = data.get("lat")
    lon = data.get("lon")
    lat_e6 = data.get("lat_e6")
    lon_e6 = data.get("lon_e6")

    if lat_e6 is None and lat is not None:
        lat_e6 = int(round(float(lat) * MICRODEGREE_SCALE))
    if lon_e6 is None and lon is not None:
        lon_e6 = int(round(float(lon) * MICRODEGREE_SCALE))

    integer_coordinates_valid = (
        isinstance(lat_e6, int)
        and isinstance(lon_e6, int)
        and -90000000 <= lat_e6 <= 90000000
        and -180000000 <= lon_e6 <= 180000000
    )

    valid = data.get("fix") is True and integer_coordinates_valid
    if not valid:
        return empty_gps_snapshot(data)

    if lat is None:
        lat = lat_e6 / MICRODEGREE_SCALE
    if lon is None:
        lon = lon_e6 / MICRODEGREE_SCALE

    return {
        "lat_e6": lat_e6,
        "lon_e6": lon_e6,
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "fix": True,
        "source": data.get("source"),
        "utc": data.get("utc"),
        "fix_quality": data.get("fix_quality"),
        "satellites": data.get("satellites"),
        "hdop": data.get("hdop"),
    }


def build_state_message(seq, gps, imu_online, imu_retry_due_s):
    return {
        "type": "STATE",
        "seq": seq,
        "imu_online": imu_online,
        "imu_retry_due_s": imu_retry_due_s,
        "p": {
            "lat_e6": gps["lat_e6"],
            "lon_e6": gps["lon_e6"],
            "lat": gps["lat"],
            "lon": gps["lon"],
            "f": gps["fix"],
        },
        "code_version": CODE_VERSION,
    }


def build_location_message(seq, gps):
    return {
        "type": "LOC",
        "seq": seq,
        "lat_e6": gps["lat_e6"],
        "lon_e6": gps["lon_e6"],
        "lat": gps["lat"],
        "lon": gps["lon"],
        "fix": gps["fix"],
        "coordinate_encoding": COORDINATE_ENCODING,
        "source": gps["source"],
        "utc": gps["utc"],
        "fix_quality": gps["fix_quality"],
        "satellites": gps["satellites"],
        "hdop": gps["hdop"],
        "code_version": CODE_VERSION,
        "gps_parser_version": GPS_PARSER_VERSION,
    }


def main():
    cprint("[BOOT]", CODE_VERSION)
    cprint("[SAFETY] Motion commands disabled; no production motor driver configured")

    # The application owns one persistent I2C instance. Device drivers receive
    # this object and must not recreate the bus during reads or recovery.
    i2c = busio.I2C(
        scl=I2C_SCL_PIN,
        sda=I2C_SDA_PIN,
    )

    get_initialization_offsets()
    imu = try_init_imu(i2c)
    next_imu_retry = time.monotonic() + IMU_RETRY_INTERVAL_S
    command_processor = PicoCommandProcessor()
    command_buffer = bytearray()
    seq = 0

    while True:
        cycle_start = time.monotonic()
        poll_commands(command_processor, command_buffer)

        if imu is None and cycle_start >= next_imu_retry:
            cprint("[INFO] Retrying BNO055 initialization")
            imu = try_init_imu(i2c)
            next_imu_retry = time.monotonic() + IMU_RETRY_INTERVAL_S

        gps = build_gps_snapshot()
        imu_online = imu is not None
        retry_due_s = None
        if not imu_online:
            retry_due_s = max(0.0, next_imu_retry - time.monotonic())
            retry_due_s = round(retry_due_s, 1)

        state_message = build_state_message(
            seq,
            gps,
            imu_online,
            retry_due_s,
        )
        location_message = build_location_message(seq, gps)

        # STATE and LOC are independent of IMU health and always publish.
        write_ndjson(state_message)

        if imu is not None:
            try:
                heading, roll, pitch, compass = imu.read_euler()
                sys_status, gyro, accel, mag = imu.read_calibration()

                attitude_message = {
                    "type": "ATT",
                    "seq": seq,
                    "heading": heading,
                    "roll": roll,
                    "pitch": pitch,
                    "yaw": heading,
                    "compass": compass,
                    "cal": [sys_status, gyro, accel, mag],
                    "code_version": CODE_VERSION,
                }
                write_ndjson(attitude_message)

                if gps["fix"]:
                    gps_text = "GPS_E6={},{}, GPS={:.6f},{:.6f} {}".format(
                        gps["lat_e6"],
                        gps["lon_e6"],
                        gps["lat"],
                        gps["lon"],
                        gps["source"],
                    )
                else:
                    gps_text = "GPS=NO_FIX"

                cprint(
                    "TX#{} HDG={:.2f} {} ROLL={:.2f} PITCH={:.2f} "
                    "CAL={}/{}/{}/{} {}".format(
                        seq,
                        heading,
                        compass,
                        roll,
                        pitch,
                        sys_status,
                        gyro,
                        accel,
                        mag,
                        gps_text,
                    )
                )
            except Exception as exc:
                cprint("[ERROR] IMU read failed; GPS continues:", exc)
                imu = None
                next_imu_retry = time.monotonic() + IMU_RETRY_INTERVAL_S
        else:
            cprint(
                "TX#{} IMU=OFFLINE GPS_FIX={} RETRY_DUE_S={}".format(
                    seq,
                    gps["fix"],
                    retry_due_s,
                )
            )

        write_ndjson(location_message)

        seq += 1
        poll_commands(command_processor, command_buffer)
        elapsed = time.monotonic() - cycle_start
        if elapsed < TX_INTERVAL_S:
            time.sleep(TX_INTERVAL_S - elapsed)


if __name__ == "__main__":
    main()
