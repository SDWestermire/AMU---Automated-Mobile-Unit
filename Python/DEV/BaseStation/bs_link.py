#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_link.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: Schedule-aware link policy and the per-node LINK state controller (hysteresis).
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import math
import time


class SlottedLinkPolicy:
    """Shared timing interpretation for Base Station status and research trace."""
    def __init__(self, config):
        timing = config or {}
        self.mode = str(timing.get('mode','unslotted')).lower()
        self.slot_map_version = int(timing.get('slot_map_version',0))
        self.superframe_s = float(timing.get('superframe_s',14.0))
        if not math.isfinite(self.superframe_s) or self.superframe_s <= 0:
            raise ValueError('radio_timing.superframe_s must be positive')
        self.nodes = {}
        for node_id, data in (timing.get('node_slots') or {}).items():
            windows=[]
            for item in data.get('windows') or []:
                start=float(item['start_s']); duration=float(item['duration_s'])
                end=start+duration
                if start < 0 or duration <= 0 or end > self.superframe_s:
                    raise ValueError(f'invalid timing window for node {node_id}')
                windows.append({'name':str(item.get('name','?')),
                                'start_s':start,'end_s':end})
            windows.sort(key=lambda item:item['start_s'])
            for left,right in zip(windows,windows[1:]):
                if left['end_s'] > right['start_s']:
                    raise ValueError(f'overlapping timing windows for node {node_id}')
            self.nodes[str(node_id)]={'enabled':bool(data.get('enabled',False)),
                                      'windows':windows}

    def enabled(self,node_id):
        data=self.nodes.get(str(node_id))
        return self.mode == 'slotted' and bool(data and data['enabled'])

    def frame_phase(self,wall_now=None):
        wall_now=time.time() if wall_now is None else wall_now
        frame=int(wall_now//self.superframe_s)
        return frame,wall_now-frame*self.superframe_s

    def next_window(self,node_id,wall_now=None):
        wall_now=time.time() if wall_now is None else wall_now
        data=self.nodes.get(str(node_id)) or {'windows':[]}
        frame,phase=self.frame_phase(wall_now)
        for window in data['windows']:
            if phase < window['start_s']:
                return {'frame':frame,'name':window['name'],
                        'in_s':window['start_s']-phase}
            if window['start_s'] <= phase < window['end_s']:
                return {'frame':frame,'name':window['name'],'in_s':0.0}
        if data['windows']:
            window=data['windows'][0]
            return {'frame':frame+1,'name':window['name'],
                    'in_s':self.superframe_s-phase+window['start_s']}
        return None

    def missed_windows_since(self,node_id,last_rx_wall,wall_now=None):
        wall_now=time.time() if wall_now is None else wall_now
        data=self.nodes.get(str(node_id)) or {'windows':[]}
        if not data['windows'] or last_rx_wall is None or wall_now <= last_rx_wall:
            return 0
        first_frame=int(last_rx_wall//self.superframe_s)-1
        last_frame=int(wall_now//self.superframe_s)
        missed=0
        for frame in range(first_frame,last_frame+1):
            base=frame*self.superframe_s
            for window in data['windows']:
                start=base+window['start_s']; end=base+window['end_s']
                # A window is missed only when it started after the last RX and
                # has fully completed by the current evaluation time.
                if start > last_rx_wall and end <= wall_now:
                    missed+=1
        return missed

class LinkStateController:
    """Per-node communications state with warning hysteresis and trace evidence."""
    WARNING_STATES=frozenset(('DEGRADED','CONTACT LOST'))
    def __init__(self,node_id,trace,policy,slot_policy,started_monotonic,lifecycle_callback=None):
        self.node_id=str(node_id);self.trace=trace;self.policy=policy
        self.slot_policy=slot_policy;self.started=started_monotonic
        self.lifecycle_callback=lifecycle_callback
        self.committed='N/A';self.candidate=None;self.candidate_since=None

    def _trace(self,stage,now,desired,reason,node,last_kind,age,missed,next_slot):
        cfg=self.policy.get('link_trace') or {}
        key={'LINK_CANDIDATE':'log_candidate_transitions',
             'LINK_COMMITTED':'log_committed_transitions',
             'LINK_SUPPRESSED':'log_suppressed_transitions'}.get(stage)
        if not cfg.get('enabled',False) or (key and not cfg.get(key,False)):
            return
        _,phase=self.slot_policy.frame_phase()
        self.trace.event(stage,self.node_id,old=self.committed,new=desired,
                         reason=reason,rx_age=age,last_kind=last_kind,
                         phase=phase,next_slot=(next_slot or {}).get('name'),
                         next_slot_in=(next_slot or {}).get('in_s'),
                         missed_windows=missed)

    def evaluate(self,node,now,receiver_active=True,session=None):
        labels=self.policy['comm_labels']
        if not receiver_active:
            return 'RECEIVER STOPPED',0,'RECEIVER_STOPPED',None
        if not node:
            return 'N/A',0,'NO_ROSTER_RECORD',None
        assignment=(node.get('assignment') or {}).get('status','UNASSIGNED')
        connection=(node.get('connection') or {}).get('status','NOT CONNECTED')
        if assignment != 'ASSIGNED':
            self.committed='N/A';self.candidate=None;self.candidate_since=None
            return 'N/A',0,'UNASSIGNED',None
        if connection in ('CONNECTING','CONNECTION FAILED','NOT CONNECTED'):
            self.committed='N/A';self.candidate=None;self.candidate_since=None
            return 'N/A',0,connection.replace(' ','_'),None
        if not node.get('last') or (session is not None and node.get('session')!=session):
            return 'N/A',0,'AWAITING_SESSION_RX',None

        age=max(0.0,now-node['last'])
        last_kind=max(node['times'],key=node['times'].get) if node.get('times') else None
        wall_now=time.time();last_rx_wall=wall_now-age
        missed=self.slot_policy.missed_windows_since(self.node_id,last_rx_wall,wall_now) \
            if self.slot_policy.enabled(self.node_id) else 0
        next_slot=self.slot_policy.next_window(self.node_id,wall_now)
        if self.slot_policy.enabled(self.node_id):
            if missed >= self.policy['contact_lost_after_missed_windows']:
                desired=labels['contact_lost'];reason='MISSED_WINDOWS'
            elif missed >= self.policy['degraded_after_missed_windows']:
                desired=labels['degraded'];reason='MISSED_WINDOW'
            elif age <= self.policy['link_online']:
                desired=labels['online'];reason='RECENT_VALID_RX'
            else:
                desired=labels['queued'];reason='SCHEDULED_SILENCE'
        else:
            if age <= self.policy['link_online']:
                desired=labels['online'];reason='RECENT_VALID_RX'
            elif age <= self.policy['link_stale']:
                desired=labels['degraded'];reason='RX_AGE'
            else:
                desired=labels['contact_lost'];reason='RX_AGE'
        return self._commit(desired,now,reason,node,last_kind,age,missed,next_slot)

    def _commit(self,desired,now,reason,node,last_kind,age,missed,next_slot=None):
        if desired == self.committed:
            if self.candidate is not None:
                self._trace('LINK_SUPPRESSED',now,self.candidate,'CONDITION_CLEARED',
                            node,last_kind,age,missed,next_slot)
                self.candidate=None;self.candidate_since=None
            return self.committed,missed,reason,next_slot
        hold=self.policy['status_transition_hold'] if desired in self.WARNING_STATES else 0.0
        if hold > 0:
            if self.candidate != desired:
                if self.candidate is not None:
                    self._trace('LINK_SUPPRESSED',now,self.candidate,'REPLACED',
                                node,last_kind,age,missed,next_slot)
                self.candidate=desired;self.candidate_since=now
                self._trace('LINK_CANDIDATE',now,desired,reason,node,last_kind,age,missed,next_slot)
                return self.committed,missed,'HYSTERESIS',next_slot
            if now-self.candidate_since < hold:
                return self.committed,missed,'HYSTERESIS',next_slot
        old=self.committed
        self._trace('LINK_COMMITTED',now,desired,reason,node,last_kind,age,missed,next_slot)
        if desired == self.policy['comm_labels']['contact_lost'] and old != desired:
            self.trace.event('CONNECTION_LOST',self.node_id,old='CONNECTED',new='CONNECTION LOST',
                             reason=reason,missed_windows=missed,rx_age=age)
            if self.lifecycle_callback:
                self.lifecycle_callback(self.node_id,reason)
        elif old == self.policy['comm_labels']['contact_lost'] and desired == self.policy['comm_labels']['online']:
            self.trace.event('CONNECTION_RECOVERED',self.node_id,old='CONNECTION LOST',new='CONNECTED',
                             reason=reason,missed_windows=missed,rx_age=age)
        self.committed=desired
        self.candidate=None;self.candidate_since=None
        return self.committed,missed,reason,next_slot
