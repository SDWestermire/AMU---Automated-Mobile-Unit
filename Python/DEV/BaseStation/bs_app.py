#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_app.py
# Version: 0.1.9.2 DEV
# Date: 18 November 2026
# 0.1.9.2 GUI-002: main window requests input focus after launch (Wayland/XWayland).
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: Application: window, menus, header buttons, tick loop, lifecycle and shutdown.
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import base_station_map_view as mapview
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
from bs_link import LinkStateController, SlottedLinkPolicy
from bs_maps import IndependentMapWindow
from bs_model import Model
from bs_panel import Panel
from bs_policy import build_gui_policy
from bs_widgets import control_button
from bs_worker import worker


class Application:
    def __init__(self,root,cfg,replay=None):
        self.map_windows=[];self.map_serial=0
        self.root=root;self.cfg=cfg;self.model=Model(cfg);self.stop=threading.Event();self.closing=False;self.transition=False;self.replay=replay
        self.policy=build_gui_policy(cfg)
        self.slot_policy=SlottedLinkPolicy(cfg.get('radio_timing') or {})
        self.application_started=time.monotonic()
        self.assignment_cfg=cfg.get('mission_assignment') or {}
        self.acquisition_timeout=float(self.assignment_cfg.get('acquisition_timeout_s',22.0))
        # 0.1.7.0: Map window configuration (validated; raises on bad values).
        self.map_cfg=mapview.MapConfig.from_cfg(cfg)

        root.title('Death Star - Base Station Alpha - DEV 0.1.9.0 MODULAR')
        root.report_callback_exception = self.callback_error
        root.geometry(f'{min(1800,root.winfo_screenwidth()-80)}x{min(1080,root.winfo_screenheight()-100)}')
        root.minsize(700,500)
        menu=tk.Menu(root);main=tk.Menu(menu,tearoff=False);views=tk.Menu(main,tearoff=False)
        for view in ('Preflight','Patrol','Diagnostic'):
            views.add_command(label=view,command=lambda v=view:self.select_all_view(v))
        views.add_separator()
        views.add_command(label='Show All Data',command=lambda:self.all_show(True))
        views.add_command(label='Stop All Data',command=lambda:self.all_show(False))
        views.add_command(label='Clear All Data',command=lambda:self.all_clear())
        main.add_cascade(label='Data Views',menu=views)
        main.add_command(label='Open Map',command=self.open_map)
        main.add_command(label='Open Map @ AMUs',command=self.open_map_at_amus)
        self.main_menu=main
        main.add_separator()
        main.add_command(label='Restart Receiver',command=self.restart_receiver)
        main.add_command(label='Shutdown Receiver',command=self.shutdown_receiver)
        main.add_command(label='Shutdown and Close',command=self.close);menu.add_cascade(label='Main Menu',menu=main)
        about=tk.Menu(menu,tearoff=False);about.add_command(label='LoRa',command=self.about);menu.add_cascade(label='About',menu=about);root.configure(menu=menu)
        top=ttk.Frame(root,padding=10);top.pack(fill='x')
        self.global_buttons = {}
        for label,fn in [('Show All Data',lambda:self.all_show(True)),('Stop All Data',lambda:self.all_show(False)),('Clear All Data',self.all_clear)]:
            button=control_button(top,label,fn,'Presentation only. Clear also stops views until Show Data.')
            button.pack(side='left',padx=5)
            self.global_buttons[label]=button
        map_button=control_button(top,'Open Map',self.open_map,'Open the tile map window. Read-only; no radio command is sent.')
        map_button.pack(side='left',padx=5)
        self.global_buttons['Open Map']=map_button
        amu_map_button=control_button(top,'Open Map @ AMUs',self.open_map_at_amus,'Open a new, independent map window fitted to the active AMU positions (default centre if none). Read-only.')
        amu_map_button.pack(side='left',padx=5)
        self.global_buttons['Open Map @ AMUs']=amu_map_button
        self.radio_label=tk.Label(top,text='LoRa: Initializing',bg='#ffe3a0',padx=8,pady=5);self.radio_label.pack(side='right')
        self.notice=ttk.Label(root,text='MISSION ASSIGNMENT DEV | All Patrol positions start UNASSIGNED | No radio command is sent by ASSIGN',padding=6);self.notice.pack(fill='x')
        self.fault=ttk.Label(root,text='No received fault evidence yet',padding=10,wraplength=1600);self.fault.pack(fill='x',side='bottom')
        middle=ttk.Frame(root);middle.pack(side='top',fill='both',expand=True)
        scrollbar=ttk.Scrollbar(middle,orient='vertical');scrollbar.pack(side='right',fill='y')
        canvas=tk.Canvas(middle,highlightthickness=0);canvas.pack(side='left',fill='both',expand=True)
        scrollbar.configure(command=canvas.yview);canvas.configure(yscrollcommand=scrollbar.set)
        grid=ttk.Frame(canvas);window=canvas.create_window((0,0),window=grid,anchor='nw')
        grid.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda e:canvas.itemconfigure(window,width=max(e.width,700)))
        grid.columnconfigure(0,weight=1)
        for row in range(4):grid.rowconfigure(row,weight=1)
        self.panels=[Panel(grid,n,n-1,0,self.set_assignment,self.map_cfg) for n in range(1,5)]
        for panel in self.panels:
            panel.trace=self.model.trace
            panel.link_controller=LinkStateController(
                panel.node_id,self.model.trace,self.policy,self.slot_policy,
                self.application_started,self.model.mark_connection_lost)
        root.protocol('WM_DELETE_WINDOW',self.close)
        self.thread=None
        self.start_receiver()
        root.after(250,self.tick)
        root.after(300,self.take_focus)
        root.after(1200,self.take_focus)   # second try: compositor may ignore the first
        if self.map_cfg.enabled and self.map_cfg.open_on_start:
            root.after(500,self.open_map)
            
    def take_focus(self):
        """GUI-002: give the main window input focus after launch (Wayland/XWayland)."""
        if self.closing:
            return
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            self.root.attributes('-topmost', True)
            self.root.after(150, self._clear_topmost)
        except Exception:
            pass
    def _clear_topmost(self):
        if self.closing:
            return
        try:
            self.root.attributes('-topmost', False)
        except Exception:
            pass

    def open_map(self):

        self.map_windows = [
            w for w in self.map_windows
            if not getattr(w, "closed", True)
        ]

        for w in self.map_windows:
            if getattr(w, "start_mode", None) == "default":
                w.window.lift()
                w.window.focus_force()

                try:
                    self.model.trace.event(
                        "MAP_WINDOW_RAISED",
                        mode="default"
                    )
                except Exception:
                    pass

                return

        self.map_serial += 1

        window = IndependentMapWindow(
            self.root,
            self.model,
            self.map_cfg,
            self.model.trace,
            start_mode="default",
            serial=self.map_serial
        )

        self.map_windows.append(window)
        
    def open_map_at_amus(self):

        self.map_windows = [
            w for w in self.map_windows
            if not getattr(w, "closed", True)
        ]

        for w in self.map_windows:
            if getattr(w, "start_mode", None) == "amus":
                w.window.lift()
                w.window.focus_force()

                try:
                    self.model.trace.event(
                        "MAP_WINDOW_RAISED",
                        mode="amus"
                    )
                except Exception:
                    pass

                return

        self.map_serial += 1

        window = IndependentMapWindow(
            self.root,
            self.model,
            self.map_cfg,
            self.model.trace,
            start_mode="amus",
            serial=self.map_serial
        )

        self.map_windows.append(window)
        
    def callback_error(self, exception_type, exception, tb):
        import traceback
        detail=''.join(traceback.format_exception(exception_type, exception, tb))
        print('[GUI CALLBACK ERROR]', detail)
        try:self.model.trace.event('UI_CALLBACK_ERROR', error=detail)
        except Exception:pass
        if self.closing:return   # widgets are being destroyed; do not touch them
        try:self.fault.configure(text='CONTROL ERROR: '+str(exception)+' | See shell and trace')
        except Exception:pass
    def set_lifecycle_busy(self, busy):
        self.transition = busy
        for label in ('Restart Receiver','Shutdown Receiver','Shutdown and Close'):
            self.main_menu.entryconfigure(label,state='disabled' if busy else 'normal')
    def start_receiver(self):
        if self.closing or (self.thread is not None and self.thread.is_alive()):
            return
        self.stop = threading.Event()
        self.model.begin_session()
        self.thread = threading.Thread(target=worker,args=(self.model,self.stop,self.cfg,self.replay),daemon=True)
        self.thread.start()
        self.notice.configure(text='READ ONLY | Receiver running | Show/Stop/Clear affect presentation only')
        self.set_lifecycle_busy(False)
    def restart_receiver(self):
        self.stop_receiver(restart=True)
    def shutdown_receiver(self):
        self.stop_receiver(restart=False)
    def stop_receiver(self,restart=False):
        if self.transition or self.closing:
            return
        self.set_lifecycle_busy(True)
        self.all_show(False)
        for panel in self.panels:
            panel.state.configure(text='RECEIVER STOPPING | Frozen view is LAST KNOWN')
        self.stop.set()
        self.model.radio_update(status='Stopping')
        self.notice.configure(text='Stopping receiver: waiting for serial and log closure. GUI remains open.')
        self.wait_receiver(restart)
    def wait_receiver(self,restart):
        if self.thread is not None and self.thread.is_alive():
            self.root.after(100,lambda:self.wait_receiver(restart));return
        self.model.radio_update(status='Stopped')
        for panel in self.panels:
            panel.state.configure(text='RECEIVER STOPPED | Frozen view is LAST KNOWN')
        self.notice.configure(text='RECEIVER STOPPED | Displayed values are LAST KNOWN | Restart Receiver to resume')
        if restart and not self.closing:
            # Baseline filenames have one-second precision: avoid restart overwrite.
            self.root.after(1100,self.start_receiver)
        else:
            self.set_lifecycle_busy(False)
    def set_assignment(self,node_id,assigned):
        self.model.assignment_update(node_id,assigned,source='STAFFER',assigned_by='STAFFER')

    def select_all_view(self,view):
        for panel in self.panels:
            panel.view.set(view)
            panel.view_changed()
    def all_show(self,value):
        self.model.trace.event('UI_CONTROL', action='SHOW_ALL' if value else 'STOP_ALL')
        for panel in self.panels:panel.set_showing(value)
    def all_clear(self):
        self.model.trace.event('UI_CONTROL', action='CLEAR_ALL')
        for panel in self.panels:panel.clear()
    def tick(self):
        if self.closing:return
        try:self.tick_body()
        except Exception as error:
            self.model.trace.event('GUI_CALLBACK_ERROR',error=repr(error))
            self.fault.configure(text='GUI CALLBACK ERROR: '+repr(error))
            self.root.after(250,self.tick)
    def tick_body(self):
        if self.closing:return
        now=time.monotonic();self.model.update_connection_timeouts(now,self.acquisition_timeout);nodes,radio=self.model.snapshot();warnings=[]
        self.radio_label.configure(text=f'LoRa: {radio["status"]} | Received: {radio["count"]}', bg='#f2b7b7' if radio['status']=='Error' else '#b9dfc1' if radio['status']=='Ready' else '#ffe3a0')
        active=radio['status'] in ('Ready','Replay','Replay complete')
        for panel in self.panels:
            try:
                warnings.extend(panel.refresh(nodes.get(panel.node_id),now,self.policy,active,radio.get('session')))
            except Exception as error:
                self.model.trace.event('PANEL_RENDER_ERROR',panel.node_id,error=repr(error))
                warnings.append('AMU-'+panel.node_id+' DISPLAY ERROR: '+str(error))
        try:
            map_states=self.model.map_snapshot()
            assigned_status=self.model.assignment_status()
            for panel in self.panels:
                panel.update_map(map_states.get(panel.node_id),assigned_status.get(panel.node_id)=='ASSIGNED')
        except Exception as error:
            self.model.trace.event('ROW_MAP_ERROR',error=repr(error))
        if not active:warnings.insert(0,'RECEIVER '+radio['status'].upper()+' | Cached data is LAST KNOWN')
        unknown=set(nodes)-{'1','2','3','4'}
        if unknown:warnings.append('Unmapped nodes logged: '+', '.join(sorted(unknown)))
        if radio.get('error'):warnings.insert(0,'RADIO ERROR: '+radio['error'])
        self.fault.configure(text=' | '.join(dict.fromkeys(warnings)) if warnings else 'No current received fault indication | Source freshness may be unknown')
        self.root.after(250,self.tick)
    def about(self):
        _,radio=self.model.snapshot();popup=tk.Toplevel(self.root);popup.title('About LoRa - read only');popup.geometry('650x400')
        text=tk.Text(popup,wrap='word',font=('DejaVu Sans Mono',11));text.pack(fill='both',expand=True,padx=10,pady=10)
        def refresh():
            _,data=self.model.snapshot();text.configure(state='normal');text.delete('1.0','end')
            text.insert('end','Snapshot only. No radio commands or port reopen.\n\n'+'\n'.join(f'{k}: {v}' for k,v in data.items())+'\n\nPipeline counts:\n'+self.model.trace.summary());text.configure(state='disabled')
        ttk.Button(popup,text='Refresh',command=refresh).pack(side='left',padx=10,pady=8);ttk.Button(popup,text='Close',command=popup.destroy).pack(side='right',padx=10,pady=8);refresh()
    def close(self):
        if self.closing:return
        self.closing=True
        try:self.root.withdraw()   # never show a half-torn-down window while the worker stops
        except Exception:pass
        for step in (lambda:self.set_lifecycle_busy(True),lambda:self.all_show(False)):
            try:step()
            except Exception as error:self.model.trace.event('CLOSE_STEP_ERROR',error=repr(error))
        for map_window in list(self.map_windows):
            try:map_window.close()
            except Exception as error:self.model.trace.event('CLOSE_STEP_ERROR',error=repr(error))
        for panel in self.panels:
            try:panel.close_map()
            except Exception as error:self.model.trace.event('CLOSE_STEP_ERROR',error=repr(error))
        self.stop.set()
        self.close_deadline=time.monotonic()+10.0
        self.wait_close()
    def wait_close(self):
        alive=self.thread is not None and self.thread.is_alive()
        if alive and time.monotonic()<self.close_deadline:
            self.root.after(100,self.wait_close);return
        if alive:print('[GUI] Radio worker did not stop within 10 s; closing anyway (daemon thread).')
        try:
            path=self.model.trace.export(self.cfg.get('log_directory','./logs'))
            print('[GUI TRACE] Saved:',path)
        except Exception as error:
            print('[GUI TRACE ERROR]',error)
        try:self.root.destroy()
        except Exception:pass