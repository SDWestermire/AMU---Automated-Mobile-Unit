#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_worker.py
# Version: 0.1.9.1 DEV
# Date: 16 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: worker(): the single radio/logging thread (live receive or JSONL replay).
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.
#
# 0.1.9.1 (from the 0.1.9.0 copy repaired on 16 Nov 2026):
#   * ftm is bound before the try block, so finally can never hit an unbound name.
#   * The BASE_RX_QOS final summary is restored. The repaired copy had it commented
#     out, so no final receive-QoS line was printed at shutdown (visible in the
#     16 Nov run: last output was the 901 s periodic summary).
#   * Each shutdown step has its own try/except and its own label, so a failure in
#     one cannot hide another (the repaired copy printed RX_QOS_FINAL_ERROR for an
#     FTM stop failure).
#   * FTM debug prints removed; base_ftm_hooks.start() already logs what it did.

import base_ftm_hooks as ftmh
import base_station_readable_DEV as core
import json
from datetime import datetime
from bs_model import RadioReadFailure, StopRequested, StopSerial


def worker(model, stop, cfg, replay=None):
    ftm = None
    ser = logger = csv_fh = writer = None
    try:
        if replay:
            model.radio_update(status='Replay', config='No radio opened', replay=replay)
            with open(replay, encoding='utf-8') as stream:
                for line in stream:
                    if stop.wait(.25):
                        break
                    if line.strip():
                        model.accept(json.loads(line))
            model.radio_update(status='Replay complete')
            return
        model.radio_update(port=cfg.get('serial_port'), baud=cfg.get('baud_rate'),
                           address=cfg.get('base_address',1001), network=cfg.get('network_id'), band=cfg.get('band'),
                           config=cfg.get('_gui_config_path','baseStation_config.yaml'), settings='Configured; not read back')
        ser = core.init_radio(cfg)

        # Beacon (write-only) and slot attribution. Returns None when unavailable;
        # a fault here must never stop reception.
        ftm = ftmh.start(cfg, ser, stop, rx_qos=model.rx_qos)

        model.radio_update(status='Ready', initialized=datetime.now().strftime('%H:%M:%S'),
                           settings='Startup commands acknowledged; not read back')
        mission = core._yn_to_bool(cfg.get('mission_logging','Y'), True)
        csv_enabled = core._yn_to_bool(cfg.get('csv_logging','Y'), True)
        if mission or csv_enabled:
            logger, csv_fh, writer = core.init_logging(cfg)
        for envelope in core.read_messages(ser=StopSerial(ser, stop, model.trace, model.rx_qos)):
            if stop.is_set():
                break
            model.trace.event('ENVELOPE',envelope.get('from','?'),length=envelope.get('length'))
            model.rx_qos.envelope(envelope)
            parsed = core.parse_message(envelope)
            if not parsed:
                model.trace.event('PARSE_REJECTED',envelope.get('from','?'))
                model.rx_qos.parse_rejected(envelope)
                continue
            model.rx_qos.parsed(parsed)
            model.trace.event('PARSED',parsed.get('node_id','?'),source=parsed.get('_from'),kind=parsed.get('type'),seq=parsed.get('seq'))
            # Preserve baseline logging schema; do not let GUI rendering block RX.
            if mission and logger:
                core.write_json_log(logger, parsed)
                model.trace.event('JSON_LOG_CALL_RETURNED',parsed.get('node_id','?'))
            if csv_enabled and writer:
                core.write_csv_row(writer, parsed)
                model.trace.event('CSV_LOG_CALL_RETURNED',parsed.get('node_id','?'))
            model.accept(parsed)
    except StopRequested:
        pass
    except (Exception, RadioReadFailure) as error:
        model.trace.event('WORKER_ERROR',error=str(error))
        model.radio_update(status='Error', error=str(error))
    finally:
        # 1. Stop the beacon thread before the port is closed.
        try:
            if ftm is not None:
                ftmh.stop(ftm)
        except Exception as error:
            model.trace.event('FTM_STOP_ERROR', error=repr(error))
            print('[FTM_STOP_ERROR]', error)

        # 2. Final receive-QoS summary.
        try:
            model.rx_qos.final_summary()
        except Exception as error:
            model.trace.event('RX_QOS_FINAL_ERROR', error=repr(error))
            print('[RX_QOS_FINAL_ERROR]', error)

        # 3. Close the port and log files.
        for obj in (ser, getattr(logger,'file',None), csv_fh):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        if stop.is_set():
            model.radio_update(status='Stopped')
