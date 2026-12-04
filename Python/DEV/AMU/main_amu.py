#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: main_amu.py
# Version: 6.2.0.2 DEV - FTM SHADOW INTEGRATION
# Date: 15 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Baseline: main_amu.py 6.1.6.1 (30 October 2026).
# 6.2.0.0: refactor only, no behavior change. Classes and helpers moved into modules:
#   amu_config.py        config load, positive_seconds, scheduler_policy
#   amu_radio_init.py    init_lora, init_pico
#   amu_pico_ingest.py   Pico reader, location normalization, logger helpers
#   amu_slot_timing.py   SlotTimingPolicy
#   amu_tx_counters.py   RadioTxCounters
#   amu_scheduler.py     TelemetryScheduler
# 6.2.0.1/6.2.0.2: FTM Shadow added (ftm_shadow.py). Observe-only: it never gates or
#   alters any transmission. Behavior change: the main loop now calls
#   transport.poll_rx() every cycle, so the UART is read between transmissions.
#   FtmShadow startup/runtime faults are isolated; a shadow failure disables
#   shadow only and the AMU continues.
# Carried over unchanged: guard-key defect (F-03), FSM state name always POST
# (F-13), no clock sync (F-01; FTM only observes fleet time, it does not sync or
# gate), HB/FS not transmitted in strict slotted mode.
# DEV bench candidate only. Hardware acceptance testing remains required.

import os
import threading
import time

from amu_config import CONFIG_FILE, load_config, scheduler_policy
from amu_radio_init import init_lora, init_pico
from amu_pico_ingest import init_logger, pico_listener
from amu_slot_timing import SlotTimingPolicy
from amu_tx_counters import RadioTxCounters
from amu_scheduler import TelemetryScheduler
from amu_transport_qos import AMUTransportQoS
from amu_cdc_client import PicoCommandClient
from navigation_guidance import BoundedGuidance
from transport_fs_v2 import TransportFSv2
from fsm import ObjectiveFSM
from ftm_shadow import FtmShadow


def get_fsm_state_name(fsm):
    try:
        if hasattr(fsm, "get_state_name"):
            return str(fsm.get_state_name())
    except Exception:
        pass
    return "POST"


def run_amu_core():
    print("[AMU] Starting AMU core...")
    cfg = load_config(CONFIG_FILE)
    guard, periods = scheduler_policy(cfg)
    node_id = str(cfg["node"]["id"])
    slot_policy = SlotTimingPolicy(cfg, node_id)
    lora = pico = None
    pico_thread = None
    radio_counters = None
    ftm_shadow = None
    stop_event = threading.Event()
    try:
        lora = init_lora(cfg)
        pico = init_pico(cfg)
        pico_commands = PicoCommandClient(pico)
        navigation_cfg = cfg.get("navigation") or {}
        guidance = BoundedGuidance(
            cfg.get("waypoints"),
            waypoint_index=navigation_cfg.get(
                "active_waypoint_index", cfg.get("active_waypoint_index", 0)
            ),
            gps_freshness_s=navigation_cfg.get("gps_freshness_s", 2.0),
            heading_freshness_s=navigation_cfg.get("heading_freshness_s", 2.0),
        )
        logger = init_logger(cfg)
        transport = AMUTransportQoS(cfg, lora)
        try:
            ftm_shadow = FtmShadow(cfg, node_id)
            transport.set_rx_line_callback(ftm_shadow.on_rx_line)
        except Exception as error:
            ftm_shadow = None
            print(f"[FTM SHADOW ERROR] disabled, AMU continues: {error}")
        fs_transport = TransportFSv2(node_id=node_id,
                                     send_callback=transport.send_text_frame)
        fsm = ObjectiveFSM()
        callbacks = {"ATT": transport.send_att, "STATE": transport.send_state,
                     "FS": fs_transport.send_fs}
        if callable(getattr(transport, "send_hb", None)):
            callbacks["HB"] = transport.send_hb
        else:
            print("[AMU SCHED WARN] HB disabled: transport has no send_hb")
        # Shadow wrapper records where real transmissions occur but never gates
        # or alters the callback result. Existing scheduler remains authoritative.
        if ftm_shadow is not None:
            callbacks = ftm_shadow.wrap_callbacks(callbacks)
        radio_counters = RadioTxCounters(report_interval_s=60.0)
        scheduler = TelemetryScheduler(guard, periods, callbacks,
                                       counters=radio_counters,
                                       slot_policy=slot_policy)
        print(f"[AMU] Scheduler policy: guard={guard}s fs={periods['FS']}s "
              f"state={periods['STATE']}s att={periods['ATT']}s hb={periods['HB']}s")
        print("[AMU] Nested telemetry.intervals override legacy interval aliases")
        pico_thread = threading.Thread(
            target=pico_listener,
            args=(pico, logger, transport, fs_transport, stop_event,
                  pico_commands, guidance),
            daemon=True)
        pico_thread.start()
        print("[AMU] Core running")
        while True:
            fs_transport.set_state(get_fsm_state_name(fsm))
            transport.update_navigation(guidance.calculate())
            if ftm_shadow is not None:
                ftm_shadow.poll(transport)
                ftm_shadow.tick()
            scheduler.step()
            radio_counters.report_if_due()
            slot_policy.report_if_due()
            time.sleep(0.01)
    except KeyboardInterrupt:
        print("[AMU] Shutdown requested")
    finally:
        try:
            if radio_counters is not None:
                radio_counters.summary(final=True)
            slot_policy.summary(final=True)
        except Exception as error:
            print(f"[AMU RADIO COUNTER WARN] final summary failed: {error}")
        stop_event.set()
        if ftm_shadow is not None:
            try:
                ftm_shadow.final_summary()
            except Exception as error:
                print(f"[FTM SHADOW ERROR] shutdown: {error}")
        if pico_thread is not None:
            pico_thread.join(timeout=1.5)
        for port in (pico, lora):
            try:
                if port is not None and port.is_open:
                    port.close()
            except Exception:
                pass
        print("[AMU] Shutdown complete")


if __name__ == "__main__":
    print("EXECUTING FILE:", os.path.abspath(__file__))
    run_amu_core()
