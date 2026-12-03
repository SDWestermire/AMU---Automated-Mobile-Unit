#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: base_station.py
# Version: 0.1.9.0 DEV - MODULAR ARCHITECTURE
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; map, row layout and shutdown work assisted by Claude
#
# Read-only GUI adapter for the Base Station. The console baseline
# (base_station_readable_DEV.py) is not modified.
# One worker owns the radio and logging; Tk widgets are main-thread only.
# Source freshness is UNKNOWN without source evidence. RX age is not sample age.
# No radio command is ever sent by this application (ASSIGN included).
#
# Capabilities:
#   - ATT/FS authority resolution, schedule-aware link status with hysteresis,
#     transition tracing; passive UART, parser, identity and per-node counters.
#   - Staffer assignment, connection lifecycle, DETECTED context, panel auto-show.
#   - Idle/unassigned roster records render without RX timestamps; unassigned
#     traffic has no operational effect on the Patrol panel (OI-10).
#   - Optional tkmap tile map (base_station_map_view.py, base_station_map_state.py).
#     A missing tkmap package disables maps only; the Base Station still runs.
#
# Presentation (0.1.8.x):
#   - One full-width row per AMU. Left 50%: link/GPS/IMU badges, roster, state,
#     Heading and LOC side by side, 3-line data text. Right 50% "Options", in
#     thirds: [mini map | Show Data / ASSIGN | Clear Data View / unused].
#   - Mini map: tkmap at maximum zoom, centred on the AMU when ASSIGNED with a
#     valid fix, otherwise on map.initial from the YAML.
#   - Header row: [Show All Data] [Stop All Data] [Clear All Data] [Open Map]
#     [Open Map @ AMUs]; the same commands are in Main Menu > Data Views.
#   - Open Map always creates a NEW, independent window (own tiles, view and
#     follow state). "@ AMUs" fits the active AMUs, else the default centre.
#   - Shutdown withdraws the window immediately; worker wait is bounded to 10 s;
#     callbacks never touch widgets once closing.
#
# Modules (all in this folder; no behaviour change from 0.1.8.8):
#   bs_widgets  ToolTip, control_button        bs_policy  build_gui_policy
#   bs_trace    PipelineTrace                  bs_status  IMU authority, quick_fields
#   bs_rxqos    ReceiveQoS                     bs_link    SlottedLinkPolicy, LinkStateController
#   bs_model    Model, StopSerial, records     bs_maps    RowMap, IndependentMapWindow
#   bs_worker   worker() radio/replay thread   bs_panel   Panel (one AMU row)
#   bs_app      Application (window, tick, lifecycle)
#   base_station.py is only the entry point: arguments, config, Tk root.
#
# Change log:
#   0.1.9.0  Split into bs_* modules; threshold policy moved to build_gui_policy().
#   0.1.8.8  Data text: one line per message ("ATT 3.2s | ..."), no blank lines.
#   0.1.8.7  Mini map requests a small width so the Options half fits the window.
#   0.1.8.6  callback_error is safe after root.destroy().
#   0.1.8.5  Independent map windows; guarded shutdown.
#   0.1.8.3  Header row packed before the scrolling rows.
#   0.1.8.2  Options in thirds with per-AMU mini map.
#   0.1.8.1  Heading/LOC share one line.
#   0.1.8.0  Row-based AMU presentation.
#   0.1.7.0  Optional map window (reads Model.map_snapshot() only).

import argparse
import base_station_readable_DEV as core
import os
import tkinter as tk
from bs_app import Application


def main():
    parser=argparse.ArgumentParser(description='Read-only Base Station GUI DEV')
    parser.add_argument('--config',default='baseStation_config.yaml')
    parser.add_argument('--replay',help='Replay parsed Base JSONL log; opens no radio and writes no logs')
    args=parser.parse_args()
    cfg=core.load_config(args.config)
    cfg['_gui_config_path']=os.path.abspath(args.config)
    root=tk.Tk()
    Application(root,cfg,args.replay)
    root.mainloop()

if __name__ == '__main__':
    main()
