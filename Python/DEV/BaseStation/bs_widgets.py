#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_widgets.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: Small Tk helpers: hover tooltip and the standard control button.
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import tkinter as tk


class ToolTip:
    """Local Tk tooltip; no IDE bindings or radio side effects."""
    def __init__(self, widget, text):
        self.widget, self.text, self.window, self.pending = widget, text, None, None
        widget.bind('<Enter>', self.schedule, add='+')
        widget.bind('<Leave>', self.hide, add='+')
        widget.bind('<ButtonPress>', self.hide, add='+')
    def schedule(self, event=None):
        self.hide()
        self.pending = self.widget.after(600, self.show)
    def show(self):
        self.pending = None
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_geometry('+%d+%d' % (self.widget.winfo_rootx()+12,
                                          self.widget.winfo_rooty()+28))
        tk.Label(self.window, text=self.text, background='#fff6c7',
                 foreground='black', relief='solid', borderwidth=1,
                 padx=6, pady=4).pack()
    def hide(self, event=None):
        if self.pending is not None:
            self.widget.after_cancel(self.pending)
            self.pending = None
        if self.window is not None:
            self.window.destroy()
            self.window = None

def control_button(parent, text, command, tip):
    """Explicit local command binding; normal left click or keyboard activation."""
    button = tk.Button(parent, text=text, command=command, takefocus=True,
                       padx=8, pady=3)
    button.tooltip = ToolTip(button, tip)
    return button
