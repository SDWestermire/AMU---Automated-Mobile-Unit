# ==========================================================
# RC_STEERING_TEST.py
#
# ARRMA Little Dog
#
# Steering Characterization Test
#
# GP27 -> STR(S)
#
# ==========================================================

import time
import board
import pwmio

# ----------------------------------------------------------
# Configuration
# ----------------------------------------------------------

STEERING_PIN = board.GP0

PWM_FREQ = 50

#
# 50Hz RC PWM
#
# 20ms period
#
# 1.0ms pulse  = full left
# 1.5ms pulse  = center
# 2.0ms pulse  = full right
#

FULL_LEFT = int((1.0 / 20.0) * 65535)
CENTER    = int((1.5 / 20.0) * 65535)
FULL_RIGHT = int((2.0 / 20.0) * 65535)

# ----------------------------------------------------------
# Initialize PWM
# ----------------------------------------------------------

steering = pwmio.PWMOut(
    STEERING_PIN,
    frequency=PWM_FREQ,
    duty_cycle=CENTER
)

print()
print("================================")
print(" ARRMA STEERING TEST")
print("================================")
print()

print("GP27 ACTIVE")
print("Centering Servo")
print()

steering.duty_cycle = CENTER

time.sleep(3)

while True:

    print("LEFT")
    steering.duty_cycle = FULL_LEFT
    time.sleep(2)

    print("CENTER")
    steering.duty_cycle = CENTER
    time.sleep(2)

    print("RIGHT")
    steering.duty_cycle = FULL_RIGHT
    time.sleep(2)

    print("CENTER")
    steering.duty_cycle = CENTER
    time.sleep(2)