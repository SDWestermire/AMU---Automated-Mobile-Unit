#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_panel.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: Panel: one full-width AMU row (badges, data text, Options in thirds).
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import base_station_readable_DEV as core
import tkinter as tk
from tkinter import ttk
from bs_maps import RowMap
from bs_status import quick_fields, resolve_imu_authority
from bs_widgets import ToolTip, control_button


class Panel:
    def __init__(self, parent, node_id, row, col, assignment_command=None, map_cfg=None):
        self.node_id = str(node_id)
        self.assignment_command = assignment_command
        self.showing = False
        self.last_connection_status = 'NOT CONNECTED'
        self.revision = -1
        self.clear_revision = -1
        # Row presentation: one full-width row per AMU, split 50% / 50%.
        self.frame = ttk.LabelFrame(parent, text=f'AMU-{node_id:02}', padding=6)
        self.frame.grid(row=row,column=0,sticky='nsew',padx=8,pady=4)
        self.frame.columnconfigure(0,weight=1,uniform='rowhalf')
        self.frame.columnconfigure(1,weight=1,uniform='rowhalf')
        self.frame.rowconfigure(0,weight=1)
        # ---- left half: all data ----
        left = ttk.Frame(self.frame)
        left.grid(row=0,column=0,sticky='nsew',padx=(0,6))
        left.columnconfigure(0,weight=1)
        left.rowconfigure(4,weight=1)
        header = ttk.Frame(left);header.grid(row=0,column=0,sticky='ew')
        self.badges = {}
        for name in ('LINK','GPS','IMU'):
            label=tk.Label(header,text=f'{name}: UNKNOWN',bg='#d9dde2',fg='#202020',padx=6,pady=3)
            label.pack(side='left',padx=(0,4));self.badges[name]=label
        self.roster=ttk.Label(left,text='Assignment: UNASSIGNED | Schedule: UNSCHEDULED | Connection: NOT CONNECTED | Purpose: NONE',wraplength=560,justify='left')
        self.roster.grid(row=1,column=0,sticky='w',pady=(4,2))
        self.state=ttk.Label(left,text='STOPPED | Select a view, then Show Data')
        self.state.grid(row=2,column=0,sticky='w',pady=(0,2))
        quick=ttk.Frame(left);quick.grid(row=3,column=0,sticky='ew',pady=(0,4))
        quick.columnconfigure(0,weight=1,uniform='quickhalf')
        quick.columnconfigure(1,weight=1,uniform='quickhalf')
        self.heading=ttk.Label(quick,text='Heading: UNKNOWN',relief='sunken',padding=3)
        self.heading.grid(row=0,column=0,sticky='ew',padx=(0,3))
        self.location=ttk.Label(quick,text='LOC: UNKNOWN',relief='sunken',padding=3)
        self.location.grid(row=0,column=1,sticky='ew',padx=(3,0))
        body=ttk.Frame(left);body.grid(row=4,column=0,sticky='nsew');body.rowconfigure(0,weight=1);body.columnconfigure(0,weight=1)
        self.text=tk.Text(body,wrap='word',font=('DejaVu Sans Mono',10),state='disabled',height=3,width=10,bg='#f7f9fb')
        self.text.grid(row=0,column=0,sticky='nsew')
        scroll=ttk.Scrollbar(body,command=self.text.yview);scroll.grid(row=0,column=1,sticky='ns');self.text.configure(yscrollcommand=scroll.set)
        # ---- right half: Options, divided into thirds ----
        right = ttk.LabelFrame(self.frame,text='Options',padding=6)
        right.grid(row=0,column=1,sticky='nsew')
        for col in range(3):right.columnconfigure(col,weight=1,uniform='optthird')
        right.rowconfigure(1,weight=1);right.rowconfigure(2,weight=1)
        # First third: mini map (spans all rows).
        self.rowmap=None
        map_holder=ttk.Frame(right)
        map_holder.grid(row=0,column=0,rowspan=3,sticky='nsew',padx=(0,4))
        map_holder.columnconfigure(0,weight=1);map_holder.rowconfigure(0,weight=1)
        try:
            if map_cfg is not None and map_cfg.enabled:
                self.rowmap=RowMap(map_holder,map_cfg,self.node_id)
                self.rowmap.canvas.grid(row=0,column=0,sticky='nsew')
            else:
                ttk.Label(map_holder,text='Map disabled',anchor='center').grid(row=0,column=0,sticky='nsew')
        except Exception as error:
            self.rowmap=None
            ttk.Label(map_holder,text='Map unavailable:\n'+str(error),anchor='center',wraplength=240,justify='center').grid(row=0,column=0,sticky='nsew')
        # View selector: thin row above the buttons (second and third thirds).
        viewbar=ttk.Frame(right);viewbar.grid(row=0,column=1,columnspan=2,sticky='ew',pady=(0,3))
        viewbar.columnconfigure(1,weight=1)
        ttk.Label(viewbar,text='View:').grid(row=0,column=0,sticky='w',padx=(0,4))
        self.view=tk.StringVar(value='Preflight')
        self.select=ttk.Combobox(viewbar,textvariable=self.view,values=('Preflight','Patrol','Diagnostic'),state='readonly',width=15)
        self.select.grid(row=0,column=1,sticky='ew')
        # Second third: Show Data (top), ASSIGN (bottom).
        self.toggle=control_button(right, 'Show Data', self.toggle_data, 'Show or freeze this AMU detailed view. Reception continues.')
        self.toggle.grid(row=1,column=1,sticky='nsew',padx=2,pady=2)
        self.assign_button=control_button(right,'ASSIGN',self.toggle_assignment,'Assign or unassign this Patrol roster position. No radio command is sent.')
        self.assign_button.grid(row=2,column=1,sticky='nsew',padx=2,pady=2)
        # Third third: Clear Data (top), UNUSED (bottom).
        self.clear_button=control_button(right, 'Clear Data View', self.clear, 'Clear and stop this detailed view. Show Data resumes with latest received values.')
        self.clear_button.grid(row=1,column=2,sticky='nsew',padx=2,pady=2)
        self.unused_button=tk.Button(right,text='UNUSED',state='disabled',padx=8,pady=3)
        self.unused_button.grid(row=2,column=2,sticky='nsew',padx=2,pady=2)
        self.select.bind('<<ComboboxSelected>>', self.view_changed)
        ToolTip(self.select, 'Select Preflight, Patrol or Diagnostic. Changing view stops this row until Show Data.')
        self.last_node=None
        self.trace=None;self.trace_key=None
        self.link_controller=None;self.authority_key=None
    def update_map(self, state, assigned):
        if self.rowmap is not None:
            try:
                self.rowmap.update(state, assigned)
            except Exception as error:
                if self.trace:
                    self.trace.event('ROW_MAP_ERROR', self.node_id, error=repr(error))
    def close_map(self):
        if self.rowmap is not None:
            self.rowmap.close()
    def control_event(self, action):
        if self.trace:
            self.trace.event('UI_CONTROL', self.node_id, action=action,
                             showing=self.showing, view=self.view.get())
    def toggle_assignment(self):
        if self.assignment_command:
            assigned=bool(self.last_node and (self.last_node.get('assignment') or {}).get('status')=='ASSIGNED')
            self.assignment_command(self.node_id,not assigned)

    def toggle_data(self):
        self.set_showing(not self.showing)
    def view_changed(self, event=None):
        self.set_showing(False)
        self.revision = -1
        self.state.configure(text='STOPPED | '+self.view.get()+' selected | Click Show Data')
        self.control_event('SELECT_VIEW')
    def set_showing(self, value):
        self.showing=bool(value)
        self.toggle.configure(text='Stop Data' if value else 'Show Data')
        self.select.configure(state='readonly')
        self.state.configure(text=('SHOWING | '+self.view.get()) if value else 'STOPPED | Reception and logging continue')
        self.control_event('SHOW' if value else 'STOP')
        if value:
            self.clear_revision=-1;self.revision=-1
    def clear(self):
        self.set_showing(False)
        self.control_event('CLEAR')
        self.state.configure(text='CLEARED / STOPPED | Click Show Data to resume')
        self.clear_revision=self.last_node['revision'] if self.last_node else 0
        self.replace('')
    def replace(self, text):
        self.text.configure(state='normal');self.text.delete('1.0','end');self.text.insert('1.0',text);self.text.configure(state='disabled')
    def badge(self,name,status,color):
        self.badges[name].configure(text=f'{name}: {status}',bg=color)
    def refresh(self,node,now,policy,receiver_active=True,session=None):
        self.last_node=node
        if self.trace:
            key=(node['revision'] if node else None,self.showing,self.view.get(),receiver_active)
            if key!=self.trace_key:
                self.trace.event('PANEL_VISIT',self.node_id,revision=key[0],showing=self.showing,view=self.view.get(),receiver_active=receiver_active)
                self.trace_key=key
        assignment=(node.get('assignment') or {}).get('status','UNASSIGNED') if node else 'UNASSIGNED'
        schedule=node.get('operational_schedule','UNSCHEDULED') if node else 'UNSCHEDULED'
        connection=(node.get('connection') or {}).get('status','NOT CONNECTED') if node else 'NOT CONNECTED'
        purpose=node.get('connection_purpose','NONE') if node else 'NONE'
        self.roster.configure(text=f'Assignment: {assignment} | Schedule: {schedule} | Connection: {connection} | Purpose: {purpose}')
        self.assign_button.configure(text='UNASSIGN' if assignment=='ASSIGNED' else 'ASSIGN')
        gray='#d9dde2';green='#b9dfc1';yellow='#ffe3a0';red='#f2b7b7'

        # OI-10: an open Patrol position is intentionally idle. Lower-layer
        # evidence may exist, but it must not alter or populate the Patrol view.
        if not node or assignment != 'ASSIGNED':
            self.heading.configure(text='Heading: UNKNOWN')
            self.location.configure(text='LOC: UNKNOWN')
            for name in self.badges:self.badge(name,'UNKNOWN',gray)
            self.badge('LINK','N/A',gray)
            self.last_connection_status=connection
            return []

        # An assigned asset that has not produced its first valid frame is also
        # outside RX-age and missed-window processing.
        if node.get('last') is None:
            self.heading.configure(text='Heading: UNKNOWN')
            self.location.configure(text='LOC: UNKNOWN')
            for name in self.badges:self.badge(name,'UNKNOWN',gray)
            self.badge('LINK','N/A',gray)
            self.last_connection_status=connection
            return []

        heading, location = quick_fields(node,now,policy,receiver_active,session)
        self.heading.configure(text=heading);self.location.configure(text=location)
        if connection=='CONNECTED' and self.last_connection_status!='CONNECTED' and purpose=='PATROL':
            if not self.showing:
                self.set_showing(True)
                if self.trace:self.trace.event('PANEL_AUTO_SHOW',self.node_id,reason='CONNECTION_ESTABLISHED',view=self.view.get())
        self.last_connection_status=connection
        messages,times=node['messages'],node['times']
#SPRINT TASK 1
        age=max(0.0,now-node['last'])
        warnings=[]
        if self.link_controller is not None:
            link,missed,link_reason,next_slot=self.link_controller.evaluate(
                node,now,receiver_active,session)
        else:
            link='ONLINE' if age <= policy['link_online'] else 'DEGRADED'
            missed=0;link_reason='FALLBACK';next_slot=None
        labels=policy['comm_labels']
        link_color=(
            green if link in (labels['online'],labels['queued'])
            else yellow if link in (labels['awaiting_contact'],labels['degraded'])
            else gray if link == 'N/A'
            else red
        )
        self.badge('LINK',link,link_color)
        if link in (labels['degraded'],labels['contact_lost']):
            warnings.append(
                f'AMU-{int(self.node_id):02} LINK {link} | RX age {age:.1f}s '
                f'| missed windows {missed}')
        fs=messages.get('FS',{});fs_fresh='FS' in times and now-times['FS']<policy['fs']
        gps_msg=messages.get('STATE');gps_age=now-times['STATE'] if 'STATE' in times else None
        gps_status='UNKNOWN';gps_color=gray
        if gps_age is not None:
            fix=core._state_coordinates(gps_msg.get('p',{}))[4]
            gps_status='RX STALE' if gps_age>=policy['gps'] else 'FIX' if fix else 'NO FIX'
            gps_color=red if gps_age>=policy['gps'] else green if fix else yellow
        if str(fs.get('gps'))=='0':gps_status='UNAVAILABLE';gps_color=red
        if not receiver_active or (session is not None and node.get('sessions',{}).get('STATE')!=session):
            if gps_age is not None:gps_status='LAST KNOWN';gps_color=yellow
        self.badge('GPS',gps_status,gps_color)
        att_msg=messages.get('ATT');att_age=now-times['ATT'] if 'ATT' in times else None
        fs_age=now-times['FS'] if 'FS' in times else None
        authority=resolve_imu_authority(att_msg,att_age,fs if fs else None,fs_age,policy)
        imu_status=authority['status']
        imu_color={'green':green,'yellow':yellow,'red':red,'gray':gray}[authority['color']]
        authority_key=(authority['att_evidence'],authority['fs_declaration'],
                       authority['status'],authority['conflict'])
        if self.trace and authority_key != self.authority_key:
            self.trace.event('IMU_AUTHORITY',self.node_id,
                             att_evidence=authority['att_evidence'],
                             fs_declaration=authority['fs_declaration'],
                             resolved=authority['status'],conflict=authority['conflict'])
            self.authority_key=authority_key
        if not receiver_active or (session is not None and node.get('sessions',{}).get('ATT')!=session):
            if att_age is not None:imu_status='LAST KNOWN';imu_color=yellow
        self.badge('IMU',imu_status,imu_color)
        for name,status,color in (('GPS',gps_status,gps_color),('IMU',imu_status,imu_color)):
            if color==red:warnings.append(f'AMU-{int(self.node_id):02} {name} {status}')
        if authority['conflict']:
            warnings.append(
                f'AMU-{int(self.node_id):02} IMU {authority["status"]} '
                f'| ATT {authority["att_evidence"]} | FS {authority["fs_declaration"]}')
        elif authority['fs_declaration'] in ('DEGRADED','CALIBRATING'):
            warnings.append(f'AMU-{int(self.node_id):02} IMU {authority["status"]}')
        for msg in messages.values():
            if msg.get('identity_match') not in (None,'MATCH') or msg.get('anomalies'):
                warnings.append(f'AMU-{int(self.node_id):02} IDENTITY / FRAME ANOMALY (last known)');break
        if self.showing and receiver_active and node['revision']>self.clear_revision:
            if self.view.get()=='Diagnostic':
                content='Last 150 received events (not transmit diagnostics)\n\n'+'\n'.join(line for revision,line in node['history'] if revision>self.clear_revision)
            else:
                wanted=('ATT','STATE') if self.view.get()=='Preflight' else ('FS','HB','ATT','STATE')
                lines=[f'Last contact RX age: {age:.1f}s']
                for kind in wanted:
                    if kind in messages:
                        lines.append(f'{kind} {now-times[kind]:.1f}s | '+core.format_console_message(messages[kind],timestamp='LAST RX'))
                    else:lines.append(f'{kind}: not received')
                content='\n'.join(lines)
            self.replace(content)
            if self.trace and self.revision!=node['revision']:
                self.trace.event('PANEL_TEXT_SET',self.node_id,revision=node['revision'],view=self.view.get())
                self.revision=node['revision']
        return warnings
