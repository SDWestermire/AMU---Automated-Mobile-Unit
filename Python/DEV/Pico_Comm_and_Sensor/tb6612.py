# ============================================================================
# File: tb6612fng_motor_test.py
# Project: AMU (Advanced Autonomous Mobile Unit)
# Component: Raspberry Pi Pico (CircuitPython)
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Version: 1.0
# Date: 2026-03-01
#
# Purpose:
#   Single-motor functional test for TB6612FNG motor driver.
#   Tests one wheel (Motor A channel) through forward, reverse,
#   coast, and brake states with variable speed via PWM.
#
# Pin Assignments (Motor A channel):
#   PWMA  →  GP11  (Physical Pin 15)  PWM speed control
#   AIN2  →  GP12  (Physical Pin 16)  Direction bit 2
#   AIN1  →  GP13  (Physical Pin 17)  Direction bit 1
#   STBY  →  GP14  (Physical Pin 19)  Standby enable (HIGH = active)
#
# TB6612FNG Truth Table (Motor A):
#   AIN1  AIN2  PWM   →  Output
#   HIGH  LOW   PWM   →  FORWARD
#   LOW   HIGH  PWM   →  REVERSE
#   LOW   LOW   any   →  COAST (free spin)
#   HIGH  HIGH  any   →  BRAKE (short circuit stop)
#   any   any   LOW   →  COAST
#
# Wiring Notes:
#   VM   → Battery positive (motor voltage, NOT 3.3V)
#   VCC  → 3.3V logic supply from Pico 3V3 pin
#   GND  → Common ground (Pico GND + battery GND joined)
#   STBY → GP14 via 10kΩ pull-up OR direct GPIO HIGH
#   AO1/AO2 → Motor terminals (swap to reverse physical direction)
#
# Safety Notes:
#   - Confirm STBY is HIGH before expecting motor movement
#   - Motor GND and Pico GND must share common ground
#   - VM is motor battery voltage — do NOT connect to Pico 3.3V
#   - Stall current must be within TB6612FNG 1.2A continuous spec
#
# Vol 14 References:
#   TB6612FNG standard, Motor Command Contract, STBY pin requirement
# ============================================================================

import board
import pwmio
import digitalio
import time

# ── Debug toggle ─────────────────────────────────────────────────────────────
DEBUG = True

def dprint(*args):
    if DEBUG:
        print("[TB6612]", *args)

# ── Pin definitions ───────────────────────────────────────────────────────────
# Motor A channel
PWMA_PIN = board.GP11    # Physical Pin 15 — PWM speed control
AIN2_PIN = board.GP12    # Physical Pin 16 — Direction bit 2
AIN1_PIN = board.GP13    # Physical Pin 17 — Direction bit 1
STBY_PIN = board.GP14    # Physical Pin 19 — Standby (HIGH = motors enabled)

# ── PWM configuration ─────────────────────────────────────────────────────────
PWM_FREQ_HZ = 20000      # 20kHz — above human hearing, clean motor response
                          # TB6612FNG supports up to 100kHz PWM

# ── Hardware init ─────────────────────────────────────────────────────────────

# PWMA — PWM output for speed control
pwm_a = pwmio.PWMOut(PWMA_PIN, frequency=PWM_FREQ_HZ, duty_cycle=0)

# AIN1, AIN2 — digital direction outputs
ain1 = digitalio.DigitalInOut(AIN1_PIN)
ain1.direction = digitalio.Direction.OUTPUT
ain1.value = False

ain2 = digitalio.DigitalInOut(AIN2_PIN)
ain2.direction = digitalio.Direction.OUTPUT
ain2.value = False

# STBY — must be HIGH to enable motor outputs
# LOW = all motor outputs disabled regardless of AIN/PWM state
stby = digitalio.DigitalInOut(STBY_PIN)
stby.direction = digitalio.Direction.OUTPUT
stby.value = False      # start with motors disabled — safety first

dprint("Hardware initialized.")
dprint(f"PWMA=GP11  AIN2=GP12  AIN1=GP13  STBY=GP14")
dprint(f"PWM frequency: {PWM_FREQ_HZ}Hz")

# ── Helper: speed conversion ──────────────────────────────────────────────────

def speed_to_duty(speed_pct: float) -> int:
    """
    Convert speed percentage (0.0 to 100.0) to 16-bit PWM duty cycle.
    0.0   = motor stopped (duty = 0)
    100.0 = full speed   (duty = 65535)
    Clamps input to valid range.
    """
    clamped = max(0.0, min(100.0, speed_pct))
    return int((clamped / 100.0) * 65535)

# ── Motor control functions ───────────────────────────────────────────────────

def motor_enable():
    """Pull STBY HIGH — enables TB6612FNG motor outputs."""
    stby.value = True
    dprint("STBY HIGH — motors enabled.")

def motor_disable():
    """Pull STBY LOW — disables all motor outputs (coast)."""
    stby.value = False
    dprint("STBY LOW — motors disabled.")

def forward(speed_pct: float = 50.0):
    """
    Motor A FORWARD at speed_pct (0-100).
    AIN1=HIGH  AIN2=LOW  PWM=duty
    """
    ain1.value = True
    ain2.value = False
    pwm_a.duty_cycle = speed_to_duty(speed_pct)
    dprint(f"FORWARD  speed={speed_pct:.1f}%  duty={pwm_a.duty_cycle}")

def reverse(speed_pct: float = 50.0):
    """
    Motor A REVERSE at speed_pct (0-100).
    AIN1=LOW  AIN2=HIGH  PWM=duty
    """
    ain1.value = False
    ain2.value = True
    pwm_a.duty_cycle = speed_to_duty(speed_pct)
    dprint(f"REVERSE  speed={speed_pct:.1f}%  duty={pwm_a.duty_cycle}")

def coast():
    """
    Motor A COAST — free spin, no braking.
    AIN1=LOW  AIN2=LOW  PWM=any
    Motor spins down naturally under its own inertia.
    """
    ain1.value = False
    ain2.value = False
    pwm_a.duty_cycle = 0
    dprint("COAST — free spin.")

def brake():
    """
    Motor A BRAKE — short circuit stop.
    AIN1=HIGH  AIN2=HIGH  PWM=any
    Motor stops quickly. Use for controlled stops.
    Do not hold brake indefinitely at high current.
    """
    ain1.value = True
    ain2.value = True
    pwm_a.duty_cycle = 0
    dprint("BRAKE — hard stop.")

def stop():
    """
    Safe stop — PWM to zero then brake.
    Preferred over direct brake() from high speed.
    """
    pwm_a.duty_cycle = 0
    time.sleep(0.05)
    brake()
    dprint("STOP — PWM zeroed then brake applied.")

# ── Test sequence ─────────────────────────────────────────────────────────────

def run_test_sequence():
    """
    Full functional test sequence for Motor A channel.
    Exercises forward, reverse, variable speed, coast, and brake.
    Observe wheel behavior at each step and confirm against expected output.
    Press Ctrl+C to abort at any point — cleanup runs automatically.
    """
    dprint("=" * 50)
    dprint("TB6612FNG Motor A — Functional Test Sequence")
    dprint("=" * 50)
    dprint("Confirm wiring before enabling:")
    dprint("  VM  = motor battery (NOT 3.3V)")
    dprint("  VCC = 3.3V from Pico")
    dprint("  GND = common ground")
    dprint("  AO1/AO2 = motor terminals")
    dprint("Starting in 3 seconds...")
    time.sleep(3)

    # ── Step 1: Enable standby ────────────────────────────────────────────────
    dprint("\nStep 1: Enable STBY — motors active")
    motor_enable()
    time.sleep(0.5)

    # ── Step 2: Forward slow ──────────────────────────────────────────────────
    dprint("\nStep 2: FORWARD 25% speed — confirm wheel direction")
    dprint("Expected: wheel turns forward slowly")
    forward(25.0)
    time.sleep(2.0)

    # ── Step 3: Forward medium ────────────────────────────────────────────────
    dprint("\nStep 3: FORWARD 50% speed")
    forward(50.0)
    time.sleep(2.0)

    # ── Step 4: Forward full ──────────────────────────────────────────────────
    dprint("\nStep 4: FORWARD 100% speed — listen for stall noise")
    dprint("If motor sounds strained, check VM voltage and motor spec")
    forward(100.0)
    time.sleep(2.0)

    # ── Step 5: Brake ─────────────────────────────────────────────────────────
    dprint("\nStep 5: BRAKE — hard stop from full speed")
    dprint("Expected: wheel stops immediately")
    brake()
    time.sleep(1.0)

    # ── Step 6: Reverse slow ──────────────────────────────────────────────────
    dprint("\nStep 6: REVERSE 25% speed — confirm opposite direction")
    reverse(25.0)
    time.sleep(2.0)

    # ── Step 7: Reverse medium ────────────────────────────────────────────────
    dprint("\nStep 7: REVERSE 50% speed")
    reverse(50.0)
    time.sleep(2.0)

    # ── Step 8: Coast from reverse ────────────────────────────────────────────
    dprint("\nStep 8: COAST from 50% reverse")
    dprint("Expected: wheel spins down gradually — no hard stop")
    coast()
    time.sleep(2.0)

    # ── Step 9: Speed ramp up ─────────────────────────────────────────────────
    dprint("\nStep 9: FORWARD speed ramp 0% → 100% over 5 seconds")
    for pct in range(0, 101, 5):
        forward(float(pct))
        dprint(f"  Ramp: {pct}%")
        time.sleep(0.1)
    time.sleep(1.0)

    # ── Step 10: Speed ramp down ──────────────────────────────────────────────
    dprint("\nStep 10: FORWARD speed ramp 100% → 0% over 5 seconds")
    for pct in range(100, -1, -5):
        forward(float(pct))
        dprint(f"  Ramp: {pct}%")
        time.sleep(0.1)

    # ── Step 11: Safe stop and disable ───────────────────────────────────────
    dprint("\nStep 11: STOP and disable STBY")
    stop()
    time.sleep(0.5)
    motor_disable()

    dprint("\n" + "=" * 50)
    dprint("Test sequence COMPLETE.")
    dprint("If all steps behaved as expected: Motor A channel PASS.")
    dprint("If direction was reversed: swap AO1/AO2 motor terminals.")
    dprint("=" * 50)

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    try:
        run_test_sequence()
    except KeyboardInterrupt:
        dprint("\nAborted by operator — running cleanup.")
    finally:
        # Always clean up safely regardless of how we exit
        pwm_a.duty_cycle = 0
        ain1.value = False
        ain2.value = False
        stby.value = False
        dprint("Cleanup complete. STBY LOW. PWM zero. All outputs LOW.")
        dprint("Motor is in safe state.")

if __name__ == "__main__":
    main()

# ── Change Log ────────────────────────────────────────────────────────────────
# 2026-03-01 v1.0  Initial release. Single motor A functional test.
#                  GP11=PWMA  GP12=AIN2  GP13=AIN1  GP14=STBY
