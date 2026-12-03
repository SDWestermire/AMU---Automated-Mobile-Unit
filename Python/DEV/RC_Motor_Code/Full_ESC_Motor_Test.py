# ==========================================================
# RC_VALIDATION_TEST.py
#
# Little Dog RC Preflight Validation
#
# GP0  = Steering
# GP15 = ESC
#
# Validates:
#   Steering Left
#   Steering Center
#   Steering Right
#   Forward Throttle
#   Reverse Throttle
#   ESC Reverse Sequence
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
# PWM Values
# ----------------------------------------------------------

STEER_LEFT   = pulse_to_duty(1.0)
STEER_CENTER = pulse_to_duty(1.5)
STEER_RIGHT  = pulse_to_duty(2.0)

THROTTLE_NEUTRAL = pulse_to_duty(1.5)

THROTTLE_FWD_SLOW = pulse_to_duty(1.60)
THROTTLE_FWD_MED  = pulse_to_duty(1.70)
THROTTLE_FWD_FAST = pulse_to_duty(1.80)

THROTTLE_REV = pulse_to_duty(1.30)

# ----------------------------------------------------------
# Outputs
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
# Functions
# ----------------------------------------------------------

def go_forward(pwm_value, duration=1.5):

    throttle.duty_cycle = pwm_value
    time.sleep(duration)

    throttle.duty_cycle = THROTTLE_NEUTRAL
    time.sleep(2)


def go_reverse():

    # ESC reverse sequence

    throttle.duty_cycle = THROTTLE_NEUTRAL
    time.sleep(1)

    throttle.duty_cycle = THROTTLE_REV
    time.sleep(0.5)

    throttle.duty_cycle = THROTTLE_NEUTRAL
    time.sleep(1)

    throttle.duty_cycle = THROTTLE_REV
    time.sleep(1.5)

    throttle.duty_cycle = THROTTLE_NEUTRAL
    time.sleep(2)


def set_steering(position, label):

    print()
    print(f"STEERING -> {label}")

    steering.duty_cycle = position
    time.sleep(1)


# ----------------------------------------------------------
# Startup
# ----------------------------------------------------------

print()
print("===================================")
print(" LITTLE DOG RC VALIDATION TEST")
print("===================================")
print()

print("ESC ARMING")
time.sleep(5)

# ----------------------------------------------------------
# Round 1
# ----------------------------------------------------------

print("\nROUND 1")
set_steering(STEER_RIGHT, "RIGHT")
go_forward(THROTTLE_FWD_SLOW)

# ----------------------------------------------------------
# Round 2
# ----------------------------------------------------------

print("\nROUND 2")
set_steering(STEER_CENTER, "CENTER")
go_reverse()

# ----------------------------------------------------------
# Round 3
# ----------------------------------------------------------

print("\nROUND 3")
set_steering(STEER_LEFT, "LEFT")
go_forward(THROTTLE_FWD_MED)

# ----------------------------------------------------------
# Round 4
# ----------------------------------------------------------

print("\nROUND 4")
set_steering(STEER_CENTER, "CENTER")
go_reverse()

# ----------------------------------------------------------
# Round 5
# ----------------------------------------------------------

print("\nROUND 5")
set_steering(STEER_RIGHT, "RIGHT")
go_forward(THROTTLE_FWD_FAST)

# ----------------------------------------------------------
# Safe State
# ----------------------------------------------------------

print("\nReturning To Safe State")

steering.duty_cycle = STEER_CENTER
throttle.duty_cycle = THROTTLE_NEUTRAL

print("VALIDATION COMPLETE")

while True:
    time.sleep(1)