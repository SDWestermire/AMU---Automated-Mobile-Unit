#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ============================================================================
# File: imu_bno055.py
# Version: 6.0.0.5
# Date: 8 October 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola
# Status: DEVELOPMENT CANDIDATE - GENTLE INIT + CORRECT CAL ORDER
#
# Purpose:
# - Provide a modular CircuitPython BNO055 driver for the AMU Pico.
# - Preserve the initialize(mode_name, ext_crystal) interface.
# - Use gentle legacy-style initialization without a software reset.
# - Report calibration in the locked order: SYS, GYR, ACC, MAG.
# - Support direct Euler-angle and calibration reads over injected I2C.
# - Retain optional offset read/write helpers without loading offsets
#   automatically. The active code.py policy controls whether offsets are used.
#
# Revision 6.0.0.5:
# - Retains corrected calibration order: SYS, GYR, ACC, MAG.
# - Removes the routine software reset from normal initialization.
# - Uses the proven gentle sequence: CONFIG, normal power, page 0, units,
#   clock selection, NDOF, and a two-second settling interval.
# - Does not load saved offsets automatically.
# ============================================================================

import time


# BNO055 default I2C addresses.
BNO055_ADDRESS_A = 0x28
BNO055_ADDRESS_B = 0x29

# Page 0 registers.
CHIP_ID_REG = 0x00
PAGE_ID_REG = 0x07
EULER_H_LSB_REG = 0x1A
CALIB_STAT_REG = 0x35
UNIT_SEL_REG = 0x3B
OPR_MODE_REG = 0x3D
PWR_MODE_REG = 0x3E
SYS_TRIGGER_REG = 0x3F

# Calibration offset block.
ACC_OFFSET_X_LSB_REG = 0x55
OFFSET_BYTE_COUNT = 22

# Expected chip identity.
BNO055_CHIP_ID = 0xA0

# Operation modes.
CONFIGMODE = 0x00
NDOF_MODE = 0x0C

# Power modes.
NORMAL_POWER_MODE = 0x00

# SYS_TRIGGER values.
SOFTWARE_RESET_COMMAND = 0x20
EXTERNAL_CRYSTAL_COMMAND = 0x80
INTERNAL_CLOCK_COMMAND = 0x00

# Timing policy.
CONFIG_MODE_DELAY_S = 0.05
SOFTWARE_RESET_DELAY_S = 0.70
POWER_MODE_DELAY_S = 0.01
EXTERNAL_CRYSTAL_DELAY_S = 0.01
NDOF_SETTLE_DELAY_S = 2.00
I2C_LOCK_RETRY_DELAY_S = 0.001

# Locked telemetry order.
CALIBRATION_ORDER = ("SYS", "GYR", "ACC", "MAG")


class BNO055IMU:
    """Minimal BNO055 driver for the AMU CircuitPython sensor stack."""

    def __init__(
        self,
        i2c,
        address=BNO055_ADDRESS_A,
        debug=False,
    ):
        self.i2c = i2c
        self.addr = int(address)
        self.debug = bool(debug)
        self.mode = CONFIGMODE

    # ------------------------------------------------------------------
    # I2C helpers
    # ------------------------------------------------------------------

    def _lock_i2c(self):
        while not self.i2c.try_lock():
            time.sleep(I2C_LOCK_RETRY_DELAY_S)

    def _write(self, register, data):
        if isinstance(data, int):
            data = bytes([data])

        payload = bytes([register]) + bytes(data)

        self._lock_i2c()
        try:
            self.i2c.writeto(self.addr, payload)
        finally:
            self.i2c.unlock()

    def _read(self, register, length):
        result = bytearray(length)

        self._lock_i2c()
        try:
            self.i2c.writeto_then_readfrom(
                self.addr,
                bytes([register]),
                result,
            )
        finally:
            self.i2c.unlock()

        return result

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    def initialize(self, mode_name="NDOF", ext_crystal=False):
        """
        Initialize the BNO055 using the proven gentle legacy-style sequence.

        Normal initialization deliberately does not issue the BNO055 software
        reset command. This preserves the sensor's live calibration state on a
        warm application restart and avoids unnecessarily clearing the normal
        startup condition commonly observed as SYS=0, GYR=3, ACC=0, MAG=0.

        Saved offsets are not loaded by this method.
        """
        if mode_name != "NDOF":
            raise ValueError(
                "Unsupported BNO055 mode: {}".format(mode_name)
            )

        self.mode = NDOF_MODE

        # Enter CONFIG mode without resetting the sensor.
        self._write(OPR_MODE_REG, CONFIGMODE)
        time.sleep(CONFIG_MODE_DELAY_S)

        # Restore known page, power, and unit selections.
        self._write(PAGE_ID_REG, 0x00)
        self._write(PWR_MODE_REG, NORMAL_POWER_MODE)
        time.sleep(POWER_MODE_DELAY_S)
        self._write(UNIT_SEL_REG, 0x00)

        # Default to the internal clock to match the proven legacy baseline.
        if ext_crystal:
            self._write(SYS_TRIGGER_REG, EXTERNAL_CRYSTAL_COMMAND)
        else:
            self._write(SYS_TRIGGER_REG, INTERNAL_CLOCK_COMMAND)
        time.sleep(EXTERNAL_CRYSTAL_DELAY_S)

        # Enter NDOF and allow a full two-second fusion settling interval.
        self._write(OPR_MODE_REG, self.mode)
        time.sleep(NDOF_SETTLE_DELAY_S)

        chip_id = self._read(CHIP_ID_REG, 1)[0]
        if chip_id != BNO055_CHIP_ID:
            raise RuntimeError(
                "Unexpected BNO055 chip ID: {}".format(hex(chip_id))
            )

        active_mode = self._read(OPR_MODE_REG, 1)[0]
        if active_mode != self.mode:
            raise RuntimeError(
                "NDOF failed: {}".format(hex(active_mode))
            )

    # ------------------------------------------------------------------
    # Sensor data
    # ------------------------------------------------------------------

    @staticmethod
    def _signed_16(value):
        return value - 65536 if value > 32767 else value

    @staticmethod
    def _compass_point(heading):
        directions = (
            "N", "NNE", "NE", "ENE",
            "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW",
            "W", "WNW", "NW", "NNW",
        )
        index = int((heading + 11.25) // 22.5) % 16
        return directions[index]

    def read_euler(self):
        """Return heading, roll, pitch, and compass point."""
        data = self._read(EULER_H_LSB_REG, 6)

        heading_raw = (data[1] << 8) | data[0]
        roll_raw = (data[3] << 8) | data[2]
        pitch_raw = (data[5] << 8) | data[4]

        heading = (heading_raw / 16.0) % 360.0
        roll = self._signed_16(roll_raw) / 16.0
        pitch = self._signed_16(pitch_raw) / 16.0

        return (
            heading,
            roll,
            pitch,
            self._compass_point(heading),
        )

    def read_calibration(self):
        """
        Return calibration in the locked transport order:

            SYS, GYR, ACC, MAG

        Each component is an integer from 0 through 3.
        """
        calibration_byte = self._read(CALIB_STAT_REG, 1)[0]

        sys_cal = (calibration_byte >> 6) & 0x03
        gyro_cal = (calibration_byte >> 4) & 0x03
        accel_cal = (calibration_byte >> 2) & 0x03
        mag_cal = calibration_byte & 0x03

        return sys_cal, gyro_cal, accel_cal, mag_cal

    # ------------------------------------------------------------------
    # Optional offset helpers
    # ------------------------------------------------------------------

    def get_offsets(self):
        """Read and return the 22-byte BNO055 calibration-offset block."""
        current_mode = self._read(OPR_MODE_REG, 1)[0]

        self._write(OPR_MODE_REG, CONFIGMODE)
        time.sleep(CONFIG_MODE_DELAY_S)

        try:
            offsets = bytes(
                self._read(
                    ACC_OFFSET_X_LSB_REG,
                    OFFSET_BYTE_COUNT,
                )
            )
        finally:
            self._write(OPR_MODE_REG, current_mode)
            time.sleep(NDOF_SETTLE_DELAY_S)

        return offsets

    def set_offsets(self, data):
        """
        Write a 22-byte calibration-offset block correctly in CONFIG mode.

        This helper does not load offsets automatically. The active code.py
        no-offset policy deliberately does not call it.
        """
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("Offsets must be bytes or bytearray")

        if len(data) != OFFSET_BYTE_COUNT:
            raise ValueError(
                "Bad offset size: expected {}, got {}".format(
                    OFFSET_BYTE_COUNT,
                    len(data),
                )
            )

        current_mode = self._read(OPR_MODE_REG, 1)[0]

        self._write(OPR_MODE_REG, CONFIGMODE)
        time.sleep(CONFIG_MODE_DELAY_S)

        try:
            self._write(ACC_OFFSET_X_LSB_REG, data)
        finally:
            self._write(OPR_MODE_REG, current_mode)
            time.sleep(NDOF_SETTLE_DELAY_S)
