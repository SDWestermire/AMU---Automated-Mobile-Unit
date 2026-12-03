#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_maps.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: Map views: embedded per-row mini map and the independent map window.
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import base_station_map_view as mapview


class RowMap:
    """Embedded read-only tkmap canvas for one AMU row (maximum zoom).

    Centres on the AMU's last valid fix when the AMU is ASSIGNED, otherwise on
    the configured default location. Uses MapOverlay truth rules unchanged.
    """
    def __init__(self, parent, mc, node_id):
        self.mc = mc
        self.node_id = str(node_id)
        self.closed = False
        self.opened = False
        self.target = None
        self.tile_model = mapview.make_tile_model(mc)   # raises MapUnavailable
        canvas_class = mapview.make_canvas_class()
        self.canvas = canvas_class(parent, width=80, height=150,
                                   highlightthickness=0, bg='#e8e8e8')
        self.overlay = mapview.MapOverlay(self.canvas, mc.marker_radius_px,
                                          mc.heading_arrow_px)
    def _open(self):
        if self.canvas.winfo_width() < 50:   # not laid out yet; retry next tick
            return False
        self.canvas.open(self.tile_model, zoom=self.tile_model.zoom_max,
                         location=[self.mc.initial_lat, self.mc.initial_lon])
        if self.canvas.tk.call('tk','windowingsystem') == 'x11':
            self.canvas.bind('<Button-4>', self.canvas.on_mouse_wheel, add='+')
            self.canvas.bind('<Button-5>', self.canvas.on_mouse_wheel, add='+')
        self.opened = True
        return True
    def update(self, state, assigned):
        if self.closed:
            return
        if not self.opened and not self._open():
            return
        if self.canvas.mapmodel is None:
            return
        have = bool(assigned and state is not None and state.marker_visible
                    and state.latitude is not None)
        target = ((state.latitude, state.longitude) if have
                  else (self.mc.initial_lat, self.mc.initial_lon))
        if target != self.target:
            self.canvas.go_to(target[0], target[1], self.tile_model.zoom_max)
            self.target = target
        self.overlay.render({self.node_id: state} if have else {}, None)
    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.canvas.destroy()   # stops tkmap tile workers
        except Exception:
            pass

class IndependentMapWindow(mapview.MapWindow):
    """One self-contained map window; start_mode is 'default' or 'amus'.

    MapWindow already builds its own tile model, canvas, overlay, follow
    selector and refresh loop per instance, so separate instances share no
    view state. Only the start position differs here.
    """
    def __init__(self, root, model, mc, trace=None, start_mode='default', serial=1):
        self.start_mode = start_mode
        self.serial = serial
        super().__init__(root, model, mc, trace)
        label = 'AMU positions' if start_mode == 'amus' else 'default centre'
        self.window.title(f'Death Star - Base Station Map {serial} ({label})')
    def _first_center(self):
        if self.closed or self.canvas.mapmodel is None:
            return
        if self.canvas.winfo_width() > 100:
            if self.start_mode == 'amus' and self._visible_states():
                self.fit()
            else:
                self.canvas.go_to(self.mc.initial_lat, self.mc.initial_lon)
            self.centered = True
