# Version: 0.1.9.1 DEV
# Date: 17 November 2026
#
# 0.1.9.1
# GUI-001 Assignment Decoupling
#
# Assignment no longer initiates acquisition attempts.
# Assignment and connectivity are now independent states.
# Connectivity is established only after telemetry is observed.

import base_station_map_view as mapview
import base_station_readable_DEV as core
import collections
import threading
import time
from base_station_map_state import MapStateStore
from datetime import datetime
from bs_rxqos import ReceiveQoS
from bs_trace import PipelineTrace


class StopRequested(BaseException):
    pass

class RadioReadFailure(BaseException):
    pass

class StopSerial:
    def __init__(self, serial, stop, trace=None, rx_qos=None):
        self.serial, self.stop, self.trace, self.rx_qos = serial, stop, trace, rx_qos
    def readline(self):
        if self.stop.is_set():
            raise StopRequested()
        try:
            raw=self.serial.readline()
            if self.rx_qos:
                self.rx_qos.raw_line(raw)
            if raw and self.trace:
                text=raw.decode('utf-8',errors='replace').strip()
                source=text[5:].split(',',1)[0] if text.startswith('+RCV=') else '?'
                self.trace.event('RAW_UART',source,raw=text)
            return raw
        except Exception as error:
            raise RadioReadFailure(str(error)) from error

def new_vehicle_record(node_id, assignment_cfg=None):
    """Create one independent Patrol-roster record.

    A timing slot is not an assignment. Every panel starts UNASSIGNED,
    UNSCHEDULED, NOT CONNECTED, and outside link-loss processing.
    """
    cfg = assignment_cfg or {}
    return {
        'node_id': str(node_id),
        'messages': {},
        'times': {},
        'sessions': {},
        'history': collections.deque(maxlen=150),
        'revision': 0,
        'last': None,
        'session': None,
        'assignment': {
            'status': str(cfg.get('default_assignment_status','UNASSIGNED')),
            'source': 'INTERNAL DEFAULT',
            'assigned_at': None,
            'assigned_by': None,
        },
        'operational_schedule': str(cfg.get('default_schedule_status','UNSCHEDULED')),
        'connection_purpose': str(cfg.get('default_connection_purpose','NONE')),
        'connection': {
            'status': str(cfg.get('default_connection_status','NOT CONNECTED')),
            'contact_established': False,
            'connect_started_at': None,
            'first_contact_at': None,
            'last_contact_at': None,
            'failed_at': None,
            'lost_at': None,
        },
        'packet_stats': {
            'last_seq': None,
            'expected_seq': None,
            'received_packets': 0,
            'missed_packets': 0,
            'duplicate_packets': 0,
            'out_of_order_packets': 0,
            'loss_percent': 0.0,
        },
    }

class Model:
    def __init__(self, cfg=None):
        self.lock = threading.Lock()
        self.assignment_cfg = (cfg or {}).get('mission_assignment') or {}
        self.nodes = {str(node_id): new_vehicle_record(node_id, self.assignment_cfg)
                      for node_id in range(1, 5)}
        self.session = 0
        self.trace=PipelineTrace()
        self.rx_qos=ReceiveQoS(self.trace)
        self.radio = {'status':'Initializing', 'count':0, 'last_rx':None, 'error':None, 'session':0}
        # Map state shares this model lock; never accesses Tk or the radio.
        # 0.1.7.0: fleet IDs and stale/declination policy come from the map:
        # section of the YAML so never-received AMUs appear in snapshots.
        self.map_state = MapStateStore(
            node_ids=[str(node_id) for node_id in range(1, 5)],
            policy=mapview.build_map_policy(cfg or {}))
        self.map_state.set_receiver('Initializing', self.session)
    def accept(self, msg):
        now = time.monotonic()
        key = str(msg.get('node_id') or msg.get('_from') or '?')
        with self.lock:
            node = self.nodes.setdefault(key, new_vehicle_record(key, self.assignment_cfg))
            first_observed = node.get('last') is None
            assignment = node['assignment']['status']
            connection = node['connection']
            context = 'PATROL' if assignment == 'ASSIGNED' else 'UNKNOWN'
            connection_entry = assignment == 'ASSIGNED' and connection['status'] in (
                    'CONNECTING','CONNECTION FAILED','CONNECTION LOST')
            if first_observed or connection_entry:
                self.trace.event('DETECTED', key, context=context,
                                 identity_match=msg.get('identity_match'),
                                 kind=msg.get('type'), seq=msg.get('seq'))
            #modified in GUI-01
            if assignment == 'ASSIGNED' and connection['status'] in (
                    'NOT CONNECTED',
                    'CONNECTING',
                    'CONNECTION FAILED',
                    'CONNECTION LOST'):
            #end of GUI-01 mod
                old_status = connection['status']
                connection['status'] = 'CONNECTED'
                connection['contact_established'] = True
                connection['first_contact_at'] = connection['first_contact_at'] or now
                connection['last_contact_at'] = now
                connection['failed_at'] = None
                connection['lost_at'] = None
                stage = 'CONNECTION_RECOVERED' if old_status == 'CONNECTION LOST' else 'PATROL_CONNECTION_ESTABLISHED'
                self.trace.event(stage, key, old=old_status, new='CONNECTED',
                                 purpose='PATROL', first_kind=msg.get('type'),
                                 seq=msg.get('seq'), elapsed=(now-(connection['connect_started_at'] or now)))
            elif assignment != 'ASSIGNED' and first_observed:
                self.trace.event('UNAUTHORIZED_CONNECTION_ATTEMPT', key,
                                 reason='NO_PATROL_ASSIGNMENT', context=context,
                                 kind=msg.get('type'), seq=msg.get('seq'))
            if connection['contact_established']:
                connection['last_contact_at'] = now


            kind = msg.get('type','UNKNOWN')
            node['messages'][kind] = msg
            node['times'][kind] = now
            node['sessions'][kind] = self.session
            node['last'] = now
            node['session'] = self.session
            node['revision'] += 1
            node['history'].append((node['revision'], core.format_console_message(msg)))
            # Preserve every observed valid fix before STATE is overwritten.
            # A map failure must not terminate telemetry reception or logging.
            try:
                accepted = self.map_state.accept(msg, now, self.session)
                if kind in ('ATT', 'STATE', 'FS'):
                    self.trace.event('MAP_ACCEPTED' if accepted else 'MAP_EXCLUDED', key,
                                     kind=kind, session=self.session)
            except Exception as error:
                self.trace.event('MAP_STATE_ERROR', key, error=repr(error))
            self.radio['count'] += 1
            self.radio['last_rx'] = datetime.now().strftime('%H:%M:%S')
        self.trace.event('MODEL_STORED',key,kind=kind,seq=msg.get('seq'),session=self.session)
    def assignment_update(self, node_id, assigned, source='STAFFER', assigned_by='STAFFER'):
        now = time.monotonic()
        key = str(node_id)
        with self.lock:
            node = self.nodes.setdefault(key, new_vehicle_record(key, self.assignment_cfg))
            assignment = node['assignment']
            connection = node['connection']
            old_assignment = assignment['status']
            old_schedule = node['operational_schedule']
            old_purpose = node['connection_purpose']
            old_connection = connection['status']
            
            ## Added GUI-01 - 17 NOV 2026
            
            if assigned:
                assignment.update(
                    status='ASSIGNED',
                    source=source,
                    assigned_at=now,
                    assigned_by=assigned_by
                )

                node['operational_schedule'] = 'SCHEDULED'
                node['connection_purpose'] = 'PATROL'

                #
                # GUI-001 Assignment Decoupling
                #
                # Assignment does NOT imply a radio connection attempt.
                # The AMU may be:
                #   - in maintenance
                #   - charging
                #   - staged for later release
                #   - powered off
                #
                # Connectivity will be established when telemetry
                # is actually observed.
                #
                connection.update(
                    status='NOT CONNECTED',
                    contact_established=False,
                    connect_started_at=None,
                    first_contact_at=None,
                    last_contact_at=None,
                    failed_at=None,
                    lost_at=None
                )

                 #END OF GUI-01               
                                 
                                 
                                 
            else:
                assignment.update(status='UNASSIGNED', source=source,
                                  assigned_at=None, assigned_by=assigned_by)
                node['operational_schedule'] = 'UNSCHEDULED'
                node['connection_purpose'] = 'NONE'
                connection.update(status='NOT CONNECTED', contact_established=False,
                                  connect_started_at=None, first_contact_at=None,
                                  last_contact_at=None, failed_at=None, lost_at=None)
            node['revision'] += 1
            self.trace.event('ASSIGNMENT_CHANGED', key, old=old_assignment,
                             new=assignment['status'], source=source, by=assigned_by)
            self.trace.event('SCHEDULE_CHANGED', key, old=old_schedule,
                             new=node['operational_schedule'], source=source)
            self.trace.event('CONNECTION_PURPOSE_CHANGED', key, old=old_purpose,
                             new=node['connection_purpose'], source=source)

            #mod GUI-01 start
            self.trace.event(
                'CONNECTION_CHANGED',
                key,
                old=old_connection,
                new=connection['status'],
                reason='ASSIGNED_WAITING_FOR_CONTACT'
                       if assigned
                       else 'UNASSIGN'
            )
            #mod GUI-01 end

    def mark_connection_lost(self, node_id, reason='MISSED_WINDOWS'):
        now=time.monotonic();key=str(node_id)
        with self.lock:
            node=self.nodes.get(key)
            if not node or node['assignment']['status']!='ASSIGNED':
                return
            connection=node['connection']
            if connection['status']=='CONNECTED':
                connection['status']='CONNECTION LOST'
                connection['lost_at']=now
                node['revision'] += 1
                self.trace.event('CONNECTION_CHANGED',key,old='CONNECTED',
                                 new='CONNECTION LOST',reason=reason)

    def update_connection_timeouts(self, now, acquisition_timeout_s):
        with self.lock:
            for key,node in self.nodes.items():
                connection=node['connection']
                if (node['assignment']['status']=='ASSIGNED' and
                        connection['status']=='CONNECTING' and
                        connection['connect_started_at'] is not None and
                        now-connection['connect_started_at'] >= acquisition_timeout_s):
                    connection['status']='CONNECTION FAILED'
                    connection['failed_at']=now
                    node['revision'] += 1
                    self.trace.event('CONNECTION_FAILED',key,old='CONNECTING',
                                     new='CONNECTION FAILED',reason='ACQUISITION_TIMEOUT',
                                     elapsed=now-connection['connect_started_at'])

    def snapshot(self):
        with self.lock:
            nodes = {k:{**v, 'messages':dict(v['messages']), 'times':dict(v['times']), 'sessions':dict(v['sessions']), 'history':list(v['history']), 'assignment':dict(v['assignment']), 'connection':dict(v['connection']), 'packet_stats':dict(v['packet_stats'])} for k,v in self.nodes.items()}
            return nodes, dict(self.radio)
    def assignment_status(self):
        """Small read-only view for the Map window: {node_id: ASSIGNED|UNASSIGNED}."""
        with self.lock:
            return {k: v['assignment']['status'] for k, v in self.nodes.items()}
    def map_snapshot(self, now=None):
        """Immutable map records; call independently of Show/Stop Data controls."""
        with self.lock:
            return self.map_state.snapshot(now)
    def _sync_map_receiver(self):
        # Caller holds self.lock. No second receiver or background thread.
        try:
            self.map_state.set_receiver(self.radio['status'], self.session)
        except Exception as error:
            self.trace.event('MAP_STATE_ERROR', error=repr(error))
    def begin_session(self):
        with self.lock:
            self.session += 1
            self.radio.update(status='Initializing', error=None, count=0, last_rx=None,
                              session=self.session, initialized=None)
            self._sync_map_receiver()
    def radio_update(self, **values):
        with self.lock:
            self.radio.update(values)
            self._sync_map_receiver()
