#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_status.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: Pure status helpers: IMU authority resolution and the Heading/LOC quick fields.
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import base_station_readable_DEV as core
import math


COMPASS_POINTS = ('N','NNE','NE','ENE','E','ESE','SE','SSE',
                  'S','SSW','SW','WSW','W','WNW','NW','NNW')

def heading_text(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 'UNKNOWN'
    degrees = value % 360.0
    return f'{COMPASS_POINTS[int((degrees + 11.25) // 22.5) % 16]} | {degrees:.2f} deg MAG'

def normalize_fs_imu_state(fs):
    state = str((fs or {}).get('imu_state') or '').strip().upper()
    if str((fs or {}).get('imu')) == '0':
        return 'OFFLINE'
    return state if state in ('READY','CALIBRATING','DEGRADED','OFFLINE') else 'UNKNOWN'

def resolve_imu_authority(att_msg, att_age, fs_msg, fs_age, policy):
    """Resolve direct ATT evidence and FS-declared health without erasing either.

    Returns a mapping suitable for display and trace. ATT proves that data is
    available; FS expresses the AMU Mission Controller's health declaration.
    """
    authority = policy.get('imu_authority') or {}
    labels = authority.get('labels') or {}
    att_present = att_msg is not None and att_age is not None
    attitude = core.parse_attitude_message(att_msg) if att_present else {}
    valid_att = att_present and all(
        isinstance(attitude.get(key),(int,float))
        and not isinstance(attitude.get(key),bool)
        and math.isfinite(attitude[key])
        for key in ('heading','roll','pitch'))
    att_fresh = valid_att and att_age < policy['att']
    att_evidence = ('CURRENT' if att_fresh else 'INVALID' if att_present and not valid_att
                    else 'STALE' if att_present else 'NOT RECEIVED')
    fs_fresh = fs_msg is not None and fs_age is not None and fs_age < policy['fs']
    fs_state = normalize_fs_imu_state(fs_msg) if fs_fresh else 'UNKNOWN'
    conflict = False

    if att_fresh:
        if fs_state == 'OFFLINE':
            conflict = True
            status = labels.get('conflict_data_available','CONFLICT - DATA AVAILABLE')
            color = 'yellow'
        elif fs_state == 'CALIBRATING':
            status = labels.get('calibrating_data_available','CALIBRATING - DATA AVAILABLE')
            color = 'yellow'
        elif fs_state == 'DEGRADED':
            status = labels.get('degraded_data_available','DEGRADED - DATA AVAILABLE')
            color = 'yellow'
        else:
            cal = attitude.get('cal')
            status = labels.get('ready','READY') if cal == [3,3,3,3] \
                else labels.get('calibrating_data_available','CALIBRATING - DATA AVAILABLE')
            color = 'green' if cal == [3,3,3,3] else 'yellow'
    elif fs_state == 'READY':
        status = labels.get('stale_fs_ready','DATA STALE - FS READY')
        color = 'yellow'
    elif fs_state in ('CALIBRATING','DEGRADED'):
        status = fs_state
        color = 'yellow'
    elif fs_state == 'OFFLINE':
        status = labels.get('offline','OFFLINE')
        color = 'red'
    else:
        status = labels.get('unknown','UNKNOWN')
        color = 'gray'

    return {
        'status': status,
        'color': color,
        'att_evidence': att_evidence,
        'fs_declaration': fs_state,
        'conflict': conflict,
        'attitude': attitude,
        'att_fresh': att_fresh,
        'fs_fresh': fs_fresh,
    }

def quick_fields(node, now, policy, receiver_active=True, session=None):
    if not node:
        return 'Heading: UNKNOWN', 'LOC: UNKNOWN'
    messages, times = node['messages'], node['times']
    fs = messages.get('FS', {})
    old_session = session is not None and node.get('session') != session
    result = []
    for kind in ('ATT', 'STATE'):
        label = 'Heading' if kind == 'ATT' else 'LOC'
        if kind not in messages:
            result.append(f'{label}: UNKNOWN'); continue
        age = max(0.0, now - times[kind])
        if kind == 'ATT':
            value = heading_text(core.parse_attitude_message(messages[kind]).get('heading'))
            stale = age >= policy['att']
        else:
            _, _, lat, lon, fix, enc = core._state_coordinates(messages[kind].get('p', {}))
            value = f'{lat:.6f}, {lon:.6f}' if fix else 'NO VALID FIX'
            stale = age >= policy['gps'] or str(fs.get('gps')) == '0'
        old_type = session is not None and node.get('sessions',{}).get(kind)!=session
        marker = 'LAST KNOWN | ' if stale or not receiver_active or old_session or old_type else ''
        result.append(f'{label}: {marker}{value} | RX age {age:.1f}s')
    return tuple(result)
