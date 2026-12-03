#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: bs_rxqos.py
# Version: 0.1.9.0 DEV
# Date: 7 November 2026
# Creator: Steven Westermire
# Assisted-by: Microsoft 365 Copilot Nikola; split from base_station.py 0.1.8.8 assisted by Claude
# Purpose: ReceiveQoS: receive-path counters, sequence-gap accounting and console reports.
# Code is moved unchanged from base_station.py 0.1.8.8 unless noted.

import collections
import threading
import time


class ReceiveQoS:
    """Passive receive instrumentation; never reads, writes, or sleeps on the radio."""
    OPERATIONAL_TYPES = frozenset(('ATT', 'STATE', 'HB'))

    def __init__(self, trace=None, report_interval_s=60.0):
        self.lock = threading.Lock()
        self.trace = trace
        self.started = time.monotonic()
        self.report_interval_s = float(report_interval_s)
        self.next_report = self.started + self.report_interval_s
        self.system = collections.Counter()
        self.error_codes = collections.Counter()
        self.nodes = {}

    @staticmethod
    def _new_space():
        return {
            'last_seq': None,
            'received': 0,
            'gap_events': 0,
            'estimated_missing': 0,
            'duplicates': 0,
            'out_of_order': 0,
            'resets': 0,
            'recent': collections.deque(maxlen=256),
            'recent_set': set(),
        }

    def _node(self, node_id):
        key = str(node_id or '?')
        return self.nodes.setdefault(key, {
            'operational': self._new_space(),
            'fs': self._new_space(),
            'types': collections.Counter(),
            'last_any': None,
            'last_by_type': {},
            'max_gap_by_type': collections.defaultdict(float),
        })

    @staticmethod
    def _remember(space, seq):
        if len(space['recent']) == space['recent'].maxlen:
            old = space['recent'].popleft()
            space['recent_set'].discard(old)
        space['recent'].append(seq)
        space['recent_set'].add(seq)

    def raw_line(self, raw):
        now = time.monotonic()
        with self.lock:
            if not raw:
                self.system['serial_timeouts'] += 1
                return
            self.system['uart_lines'] += 1
            self.system['uart_bytes'] += len(raw)
            try:
                text = raw.decode('utf-8', errors='strict').strip()
            except UnicodeDecodeError:
                self.system['decode_errors'] += 1
                text = raw.decode('utf-8', errors='replace').strip()
                self._negative('RX_DECODE_ERROR', raw=repr(raw[:160]))
            if not text:
                self.system['empty_lines'] += 1
            elif text.startswith('+RCV='):
                self.system['rcv_lines'] += 1
            elif text.startswith('+ERR='):
                self.system['radio_errors'] += 1
                code = text.split('=', 1)[1].strip() or 'UNKNOWN'
                self.error_codes[code] += 1
                if code == '12':
                    self.system['err12_crc'] += 1
                self._negative('RX_RADIO_ERROR', code=code, raw=text)
            else:
                self.system['unexpected_lines'] += 1
                self._negative('RX_UNEXPECTED_LINE', raw=text[:240])
        self.report_if_due(now)

    def envelope(self, envelope):
        with self.lock:
            self.system['envelopes'] += 1
            declared = envelope.get('length')
            if declared is None:
                self.system['envelope_missing_length'] += 1

    def parse_rejected(self, envelope):
        with self.lock:
            self.system['parse_rejected'] += 1
            self._negative('RX_PARSE_REJECTED', source=envelope.get('from', '?'))

    def parsed(self, msg):
        now = time.monotonic()
        kind = str(msg.get('type', 'UNKNOWN'))
        node_id = str(msg.get('node_id') or msg.get('_from') or '?')
        source = str(msg.get('_from', '?'))
        with self.lock:
            self.system['parsed'] += 1
            if kind not in self.OPERATIONAL_TYPES and kind != 'FS':
                self.system['unknown_message_type'] += 1
            if node_id == '?':
                self.system['missing_node_id'] += 1
            if source != '?' and node_id != '?' and source != node_id:
                self.system['identity_mismatch'] += 1
                self._negative('RX_IDENTITY_MISMATCH', source=source, node=node_id)
            if msg.get('identity_match') not in (None, 'MATCH'):
                self.system['identity_mismatch'] += 1
            if msg.get('anomalies'):
                self.system['frame_anomaly'] += 1
            declared = msg.get('_declared_length')
            actual = msg.get('_actual_length')
            if declared is not None and actual is not None and declared != actual:
                self.system['length_mismatch'] += 1
            node = self._node(node_id)
            previous = node['last_by_type'].get(kind)
            if previous is not None:
                node['max_gap_by_type'][kind] = max(
                    node['max_gap_by_type'][kind], now - previous)
            node['last_by_type'][kind] = now
            node['last_any'] = now
            node['types'][kind] += 1
            if kind in self.OPERATIONAL_TYPES:
                self._sequence(node['operational'], msg.get('seq'), node_id, 'OP')
            elif kind == 'FS':
                self._sequence(node['fs'], msg.get('seq'), node_id, 'FS')
        self.report_if_due(now)

    def _sequence(self, space, value, node_id, label):
        try:
            seq = int(value)
        except (TypeError, ValueError):
            self.system['invalid_sequence'] += 1
            self._negative('RX_INVALID_SEQUENCE', node=node_id, space=label, value=repr(value))
            return
        space['received'] += 1
        last = space['last_seq']
        if seq in space['recent_set']:
            space['duplicates'] += 1
            self.system['duplicates'] += 1
            self._negative('RX_DUPLICATE', node=node_id, space=label, seq=seq)
            return
        if last is None:
            space['last_seq'] = seq
        elif seq == last + 1:
            space['last_seq'] = seq
        elif seq > last + 1:
            missing = seq - last - 1
            space['gap_events'] += 1
            space['estimated_missing'] += missing
            self.system['gap_events'] += 1
            self.system['estimated_missing'] += missing
            self._negative('RX_SEQUENCE_GAP', node=node_id, space=label,
                           previous=last, current=seq, missing=missing)
            space['last_seq'] = seq
        elif seq <= 10 and last >= 50:
            space['resets'] += 1
            self.system['sequence_resets'] += 1
            self._negative('RX_SEQUENCE_RESET', node=node_id, space=label,
                           previous=last, current=seq)
            space['recent'].clear()
            space['recent_set'].clear()
            space['last_seq'] = seq
        else:
            space['out_of_order'] += 1
            self.system['out_of_order'] += 1
            self._negative('RX_OUT_OF_ORDER', node=node_id, space=label,
                           previous=last, current=seq)
        self._remember(space, seq)

    def _negative(self, stage, **details):
        if self.trace:
            self.trace.event(stage, details.pop('node', '?'), **details)
        detail = ' '.join(f'{k}={v}' for k, v in details.items())
        print(f'[{stage}] {detail}'.rstrip())

    def report_if_due(self, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            if now < self.next_report:
                return
            self._print_locked(final=False, now=now)
            while self.next_report <= now:
                self.next_report += self.report_interval_s

    def final_summary(self):
        with self.lock:
            self._print_locked(final=True, now=time.monotonic())

    def _print_locked(self, final, now):
        label = 'BASE_RX_QOS_FINAL' if final else 'BASE_RX_QOS'
        c = self.system
        error_text = ','.join(f'{k}:{v}' for k, v in sorted(self.error_codes.items())) or 'none'
        print(
            f'[{label}] elapsed={now-self.started:.1f}s uart_lines={c["uart_lines"]} '
            f'uart_bytes={c["uart_bytes"]} rcv_lines={c["rcv_lines"]} '
            f'envelopes={c["envelopes"]} parsed={c["parsed"]} '
            f'serial_timeouts={c["serial_timeouts"]} err12={c["err12_crc"]} '
            f'radio_errors={c["radio_errors"]} decode_errors={c["decode_errors"]} '
            f'unexpected={c["unexpected_lines"]} parse_rejected={c["parse_rejected"]} '
            f'identity_mismatch={c["identity_mismatch"]} length_mismatch={c["length_mismatch"]} '
            f'gap_events={c["gap_events"]} estimated_missing={c["estimated_missing"]} '
            f'duplicates={c["duplicates"]} out_of_order={c["out_of_order"]} '
            f'resets={c["sequence_resets"]} errors_by_code={error_text}'
        )
        for node_id in sorted(self.nodes):
            node = self.nodes[node_id]
            op, fs = node['operational'], node['fs']
            age = 'NA' if node['last_any'] is None else f'{now-node["last_any"]:.2f}'
            types = ','.join(f'{k}:{v}' for k, v in sorted(node['types'].items()))
            print(
                f'[NODE_RX_QOS{"_FINAL" if final else ""}] node={node_id} '
                f'op_received={op["received"]} op_last={op["last_seq"]} '
                f'op_gap_events={op["gap_events"]} op_missing={op["estimated_missing"]} '
                f'op_duplicates={op["duplicates"]} op_out_of_order={op["out_of_order"]} '
                f'op_resets={op["resets"]} fs_received={fs["received"]} fs_last={fs["last_seq"]} '
                f'fs_gap_events={fs["gap_events"]} fs_missing={fs["estimated_missing"]} '
                f'fs_duplicates={fs["duplicates"]} fs_out_of_order={fs["out_of_order"]} '
                f'fs_resets={fs["resets"]} last_any_age={age} types={types}'
            )
