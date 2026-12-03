#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_trace.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: PipelineTrace: bounded event trace and per-stage counts for the GUI.
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import collections
import json
import os
import threading
import time
from datetime import datetime


class PipelineTrace:
    """DEV-only bounded in-memory trace, exported on clean application close.
    No extra UART reader, RF commands, or synchronous per-frame disk writes.
    """
    def __init__(self):
        self.lock=threading.Lock()
        self.events=collections.deque(maxlen=20000)
        self.counts=collections.Counter()
        self.dropped=0
    def event(self,stage,node='?',**details):
        with self.lock:
            if len(self.events)==self.events.maxlen:self.dropped+=1
            self.counts[(str(node),stage)]+=1
            self.events.append(dict(timestamp=datetime.now().isoformat(timespec='milliseconds'),
                                    monotonic=time.monotonic(),stage=stage,node=str(node),**details))
    def summary(self):
        with self.lock:
            return ' | '.join(f'{node}/{stage}={count}' for (node,stage),count in sorted(self.counts.items()))
    def export(self,directory):
        os.makedirs(directory,exist_ok=True)
        path=os.path.join(directory,'gui_pipeline_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.jsonl')
        with self.lock:
            events=list(self.events);counts=[dict(node=n,stage=s,count=c) for (n,s),c in self.counts.items()];dropped=self.dropped
        with open(path,'x',encoding='utf-8') as stream:
            stream.write(json.dumps(dict(stage='SUMMARY',counts=counts,dropped=dropped))+'\n')
            for event in events:stream.write(json.dumps(event)+'\n')
        return path
