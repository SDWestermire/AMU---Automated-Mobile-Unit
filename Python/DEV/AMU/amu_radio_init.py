#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: amu_radio_init.py
# Version: 6.2.0.0 DEV - EXTRACTED FROM main_amu.py 6.1.6.1
# Date: 6 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Purpose: Open and configure the RYLR998 (LoRa) and Pico CDC serial ports.
# Behavior is unchanged from main_amu.py 6.1.6.1.
# Pico binding is still /dev/ttyACM1 fallback; auto-discovery is NOT implemented.

import time
import serial


def drain_serial(ser, max_reads=20):
    try:
        for _ in range(max_reads):
            if ser.in_waiting <= 0:
                break
            ser.readline()
    except Exception:
        pass


def send_at(ser, cmd, settle_s=0.10):
    try:
        ser.write((cmd.strip() + "\r\n").encode("utf-8"))
        time.sleep(settle_s)
        if ser.in_waiting > 0:
            response = ser.readline().decode("utf-8", errors="ignore").strip()
            if response:
                print(f"[AMU RADIO] {cmd.strip()} -> {response}")
    except Exception as error:
        print(f"[AMU RADIO WARN] {cmd.strip()} err={error}")


def init_lora(cfg):
    ser = serial.Serial(cfg["serial_port"], int(cfg["baud_rate"]), timeout=1)
    time.sleep(1)
    node = int(cfg["node"]["id"])
    network = int(cfg.get("network_id", 6))
    band = int(cfg.get("band", 915000000))
    base = int(cfg["base_station"]["address"])
    print(f"[AMU] LoRa serial opened: {ser.port}")
    print(f"[AMU] Radio contract: ADDRESS={node}, NETWORKID={network}, BAND={band}, BASE={base}")
    drain_serial(ser)
    for command in (f"AT+ADDRESS={node}", f"AT+NETWORKID={network}", f"AT+BAND={band}"):
        send_at(ser, command)
    drain_serial(ser)
    return ser


def init_pico(cfg):
    port = cfg.get("pico_cdc_port") or "/dev/ttyACM1"
    ser = serial.Serial(port, int(cfg.get("baud_rate", 115200)), timeout=1)
    time.sleep(1)
    try:
        ser.reset_input_buffer()
    except Exception as error:
        print(f"[AMU CDC WARN] Input-buffer reset failed: {error}")
    print(f"[AMU] Pico CDC serial opened: {ser.port}")
    print("[AMU GPS CONTRACT] E6 input enabled; legacy float fallback retained")
    return ser
