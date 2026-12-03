# ==========================================================
# ARRMA_VT_001_CircuitPython.py
#
# ARRMA Little Dog
# Vehicle Test VT-001
#
# Creator: Steven Westermire
#
# Objective:
#   Safe outdoor mobility validation
#
# Validates:
#   ESC Arm
#   Steering Right
#   Steering Left
#   Steering Center
#   Controlled Forward Motion
#   Controlled Reverse Motion
#   Safe Stop
#
# No GPS
# No IMU
# No Navigation
# No FSM
# No Communications
#
# ==========================================================

import time
import board
import pwmio

# ----------------------------------------------------------
# Helper
# ----------------------------------------------------------

def pulse_to_duty(ms):
    return int((ms / 20.0) * 65535)

# ----------------------------------------------------------
# Steering PWM
# ----------------------------------------------------------

STEER_LEFT = pulse_to_duty(1.0)
STEER_CENTER = pulse_to_duty(1.5)
STEER_RIGHT = pulse_to_duty(2.0)

# ----------------------------------------------------------
# ESC PWM
# ----------------------------------------------------------

THROTTLE_NEUTRAL = pulse_to_duty(1.50)

# Slowest proven forward speed
THROTTLE_FWD_SLOW = pulse_to_duty(1.65)

# Reverse speed
THROTTLE_REV = pulse_to_duty(1.65)

# ----------------------------------------------------------
# Hardware Outputs
# ----------------------------------------------------------

steering = pwmio.PWMOut(
    board.GP0,
    frequency=50,
    duty_cycle=STEER_CENTER
)

throttle = pwmio.PWMOut(
    board.GP15,
    frequency=50,
    duty_cycle=THROTTLE_NEUTRAL
)

# ----------------------------------------------------------
# Motion Helpers
# ----------------------------------------------------------

def set_steering(position, label):

    print()
    print(f"STEERING -> {label}")

    steering.duty_cycle = position
    time.sleep(1)


def stop_vehicle():

    throttle.duty_cycle = THROTTLE_NEUTRAL
    steering.duty_cycle = STEER_CENTER


def forward_slow(duration):

    print()
    print(f"FORWARD SLOW -> {duration} SEC")

    throttle.duty_cycle = THROTTLE_FWD_SLOW

    time.sleep(duration)

    throttle.duty_cycle = THROTTLE_NEUTRAL


def reverse_slow(duration):

    print()
    print(f"REVERSE SLOW -> {duration} SEC")

    #
    # ESC reverse enable sequence
    #

    throttle.duty_cycle = THROTTLE_NEUTRAL
    time.sleep(1)

    throttle.duty_cycle = THROTTLE_REV
    time.sleep(1.0)

    throttle.duty_cycle = THROTTLE_NEUTRAL
    time.sleep(1)

    throttle.duty_cycle = THROTTLE_REV

    time.sleep(duration)

    throttle.duty_cycle = THROTTLE_NEUTRAL

# ----------------------------------------------------------
# Main Test
# ----------------------------------------------------------

print()
print("===================================")
print(" ARRMA VT-001")
print(" VEHICLE MOBILITY VALIDATION")
print("===================================")

# ----------------------------------------------------------
# ESC ARMING
# ----------------------------------------------------------

print()
print("ESC ARMING")

stop_vehicle()

time.sleep(5)

# ----------------------------------------------------------
# Functional Check
# ----------------------------------------------------------

print()
print("SYSTEM CHECK")

set_steering(STEER_RIGHT,  "RIGHT")
set_steering(STEER_CENTER, "CENTER")
set_steering(STEER_LEFT,   "LEFT")
set_steering(STEER_CENTER, "CENTER")

# ----------------------------------------------------------
# Forward Validation
# ----------------------------------------------------------

forward_slow(5)

time.sleep(2)

# ----------------------------------------------------------
# Reverse Validation
# ----------------------------------------------------------

reverse_slow(5)

time.sleep(2)

# ----------------------------------------------------------
# Vehicle Reposition Window
# ----------------------------------------------------------

print()
print("REPOSITION WINDOW")
print("10 SECOND PAUSE")

time.sleep(10)

# ----------------------------------------------------------
# Straight Roll Test
# ----------------------------------------------------------

print()
print("STRAIGHT ROLL TEST")

forward_slow(10)

# ----------------------------------------------------------
# Safe Stop
# ----------------------------------------------------------

print()
print("RETURNING TO SAFE STATE")

stop_vehicle()

print()
print("VT-001 COMPLETE")

while True:
    time.sleep(1)