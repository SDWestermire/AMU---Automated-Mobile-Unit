"""base_ftm_hooks.py - layout-independent FTM shadow hooks for ANY base station build.

Three call sites (monolithic or modular):

    import base_ftm_hooks as ftmh
    # 1. right after the radio/serial port is opened (module that owns `ser`):
    ftm = ftmh.start(cfg, ser, stop_event, rx_qos=optional_receive_qos)
    # 2. in the RX line handler, for every raw line (optional, gives +ERR slot-owner attribution):
    ftmh.note_line(ftm, line)          # returns dict of extra fields for the trace event
    # 3. before closing the serial port:
    ftmh.stop(ftm)

Beacon is write-only (single reader preserved). Everything is guarded: a failure here
never stops the base station. Returns None when disabled/unavailable.
"""
import threading
import time

try:
    from beacon_tx import BeaconScheduler, make_serial_sender
    from slot_attribution import SlotAttribution
    _OK = True
except Exception as _e:          # pragma: no cover
    _OK = False
    _IMPORT_ERR = _e


class _Handle:
    def __init__(self):
        self.beacon = None
        self.thread = None
        self.stop_event = None
        self.attribution = None
        self.err12_by_owner = {}
        self.tx_ok_lines = 0


def start(cfg, ser, stop_event, rx_qos=None, log=print):
    if not _OK:
        log("[FTM BASE] modules unavailable: %s" % _IMPORT_ERR)
        return None
    h = _Handle()
    try:
        h.attribution = SlotAttribution(cfg.get("radio_timing") or {})
        if rx_qos is not None:
            rx_qos.attribution = h.attribution
        ft = dict(cfg.get("fleet_time") or {})
        if not ft.get("beacon_enabled", False):
            return h
        rt = cfg.get("radio_timing") or {}
        ft.setdefault("frame_s", rt.get("superframe_s", 14.0))
        ft.setdefault("slot_map_version", rt.get("slot_map_version", 1))
        h.beacon = BeaconScheduler(
            ft, make_serial_sender(ser, int(ft.get("beacon_to_addr", 0))),
            log_dir=cfg.get("log_directory", "./logs"),
            node_id="BASE_%s" % cfg.get("base_address", 1001))
        h.stop_event = stop_event
        h.thread = threading.Thread(target=h.beacon.run_forever,
                                    args=(stop_event,), daemon=True,
                                    name="ftm-beacon")
        h.thread.start()
        log("[FTM BASE] beacon thread started (shadow)")
    except Exception as e:
        log("[FTM BASE] start error: %s" % e)
    return h


def note_line(h, line):
    """Call for each raw radio line. Returns extra trace fields ({} if none)."""
    if h is None:
        return {}
    try:
        text = line.strip() if isinstance(line, str) else str(line)
        if text == "+OK":
            h.tx_ok_lines += 1
            return {}
        if text.startswith("+ERR=") and h.attribution is not None:
            extra = h.attribution.describe(time.time())
            if text.split("=", 1)[1].strip() == "12":
                k = extra.get("node", "?")
                h.err12_by_owner[k] = h.err12_by_owner.get(k, 0) + 1
            return extra
    except Exception:
        pass
    return {}


def stop(h):
    if h is None or h.thread is None:
        return
    try:
        if h.stop_event is not None:
            h.stop_event.set()
        h.thread.join(timeout=1.5)
        if h.beacon is not None:
            h.beacon.close()
    except Exception:
        pass
