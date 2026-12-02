# ==========================================================
# pico2BEC.py
#
# ARRMA Little Dog
#
# Steering + Throttle Characterization Test
#
# GP0 -> STR(S)
# GP2 -> THR(S)
#
# ==========================================================

import time
import board
import pwmio

# ----------------------------------------------------------
# Configuration
# ----------------------------------------------------------

STEERING_PIN = board.GP0
THROTTLE_PIN = board.GP2

PWM_FREQ = 50

#
# Steering
#

FULL_LEFT = int((1.0 / 20.0) * 65535)
CENTER = int((1.5 / 20.0) * 65535)
FULL_RIGHT = int((2.0 / 20.0) * 65535)

#
# Throttle Characterization
#

THROTTLE_NEUTRAL = CENTER

THR_165 = int((1.65 / 20.0) * 65535)
THR_168 = int((1.68 / 20.0) * 65535)
THR_170 = int((1.70 / 20.0) * 65535)
THR_172 = int((1.72 / 20.0) * 65535)
THR_174 = int((1.74 / 20.0) * 65535)
THR_176 = int((1.76 / 20.0) * 65535)

# ----------------------------------------------------------
# PWM Outputs
# ----------------------------------------------------------

steering = pwmio.PWMOut(
    STEERING_PIN,
    frequency=PWM_FREQ,
    duty_cycle=CENTER
)

throttle = pwmio.PWMOut(
    THROTTLE_PIN,
    frequency=PWM_FREQ,
    duty_cycle=THROTTLE_NEUTRAL
)

# ----------------------------------------------------------
# Startup
# ----------------------------------------------------------

print()
print("=======================================")
print(" ARRMA LITTLE DOG")
print(" ESC CHARACTERIZATION")
print("=======================================")
print()

print("Center Steering")
steering.duty_cycle = CENTER

print("Throttle Neutral")
throttle.duty_cycle = THROTTLE_NEUTRAL

print()
print("Waiting 5 seconds for ESC arm...")
print()

time.sleep(5)

# ----------------------------------------------------------
# ESC CHARACTERIZATION
# ----------------------------------------------------------

tests = [
    ("1.65ms", THR_165),
    ("1.68ms", THR_168),
    ("1.70ms", THR_170),
    ("1.72ms", THR_172),
    ("1.74ms", THR_174),
    ("1.76ms", THR_176),
]

for label, pulse in tests:

    print("--------------------------------")
    print("Throttle Test:", label)
    print("--------------------------------")

    throttle.duty_cycle = pulse

    #
    # Observe motor engagement
    #
    time.sleep(1)

# ----------------------------------------------------------
# HOLD HIGHEST TEST VALUE
# ----------------------------------------------------------

print()
print("Holding 1.76ms")
print("Observe Motor Behavior")
print()

throttle.duty_cycle = THR_176

time.sleep(3)

# ----------------------------------------------------------
# STEERING UNDER THROTTLE
# ----------------------------------------------------------

print()
print("Steering LEFT")
print()

steering.duty_cycle = FULL_LEFT
time.sleep(2)

print()
print("Steering CENTER")
print()

steering.duty_cycle = CENTER
time.sleep(2)

print()
print("Steering RIGHT")
print()

steering.duty_cycle = FULL_RIGHT
time.sleep(2)

print()
print("Steering CENTER")
print()

steering.duty_cycle = CENTER
time.sleep(2)

# ----------------------------------------------------------
# RETURN TO SAFE STATE
# ----------------------------------------------------------

print()
print("Returning To Neutral")
print()

steering.duty_cycle = CENTER
throttle.duty_cycle = THROTTLE_NEUTRAL

time.sleep(3)

print()
print("TEST COMPLETE")
print("Vehicle Returned To Neutral")
print()

while True:
    time.sleep(1)