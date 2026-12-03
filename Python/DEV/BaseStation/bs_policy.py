#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_policy.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: build_gui_policy(): GUI threshold, label and IMU-authority policy from the YAML.
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import math


def build_gui_policy(cfg):
    """GUI thresholds, labels and authority options from the YAML (validated).

    Raises ValueError on invalid thresholds, exactly as Application.__init__ did.
    """
    gui=cfg.get('gui') or {}

    labels=gui.get('communications_labels') or {}
    missed=gui.get('missed_window_policy') or {}
    trace_cfg=gui.get('link_state_trace') or {}
    imu_cfg=(cfg.get('sensor_authority') or {}).get('imu') or {}
    policy={
        'link_online':float(gui.get('link_online_s',5)),
        'link_stale':float(gui.get('link_stale_s',15)),
        'link_lost':float(gui.get('link_lost_s',60)),
        'att':float(gui.get('att_rx_stale_s',30)),
        'gps':float(gui.get('gps_rx_stale_s',45)),
        'fs':float(gui.get('fs_rx_stale_s',90)),
        'status_transition_hold':float(gui.get('status_transition_hold_s',0.75)),
        'startup_acquisition':float(gui.get('startup_acquisition_s',22.0)),
        'degraded_after_missed_windows':int(missed.get('degraded_after_missed_windows',1)),
        'contact_lost_after_missed_windows':int(missed.get('contact_lost_after_missed_windows',3)),
        'comm_labels':{
            'awaiting_contact':str(labels.get('awaiting_contact','AWAITING CONTACT')),
            'online':str(labels.get('online','ONLINE')),
            'queued':str(labels.get('queued','QUEUED')),
            'degraded':str(labels.get('degraded','DEGRADED')),
            'contact_lost':str(labels.get('contact_lost','CONTACT LOST')),
        },
        'link_trace':trace_cfg,
        'imu_authority':{
            'preserve_fresh_att_on_fs_offline':bool(imu_cfg.get('preserve_fresh_att_on_fs_offline',True)),
            'expose_conflict':bool(imu_cfg.get('expose_conflict',True)),
            'labels':imu_cfg.get('resolution_labels') or {},
        },
    }

    if any(not math.isfinite(v) or v<=0 for v in (policy['link_online'],policy['link_stale'],policy['link_lost'],policy['att'],policy['gps'],policy['fs'],policy['status_transition_hold'],policy['startup_acquisition'])):
        raise ValueError('GUI thresholds must be positive')

    if not (1 <= policy['degraded_after_missed_windows'] <
            policy['contact_lost_after_missed_windows']):
        raise ValueError('missed-window thresholds are invalid')

    if not (
        policy['link_online'] <
        policy['link_stale'] <
        policy['link_lost']
    ):
        raise ValueError(
            'LINK thresholds must satisfy: '
            'link_online_s < link_stale_s < link_lost_s'
        )
    return policy

