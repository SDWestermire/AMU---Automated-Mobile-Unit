#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# File: apply_slot_map_migration.py
# Version: 1.0.0 DEV
# Date: 17 November 2026
# Creator: Steven Westermire
# Assisted-by: Claude (Anthropic)
# Purpose: Apply the Slot Map v2 code hunks (SLOT_MAP_V2_INTEGRATION.md section 3)
#   to a Base Station or AMU code folder. Safe to run more than once.
#
#   python3 apply_slot_map_migration.py --dir <code folder> [--check]
#
# Rules: every hunk is an exact-text replacement that must match exactly once.
# A file is written only if ALL of its hunks apply, and the original is kept as
# <name>.bak_pre_slotmap. A hunk whose result text is already present is reported
# as ALREADY APPLIED. Files that are not in the folder are skipped, so the same
# script serves the Base folder and the AMU folders.

import argparse
import os
import shutil
import sys

PATCHES = {
    "amu_config.py": [
        ("import slot_map after yaml",
         "import math\nimport yaml\n",
         "import math\nimport yaml\n\nimport slot_map\n"),
        ("load_config applies the slot map",
         '        raise ValueError("AMU configuration must be a mapping")\n    return cfg\n',
         '        raise ValueError("AMU configuration must be a mapping")\n'
         '    # Slot Map v2: window geometry comes from slot_map.yaml, not from this file.\n'
         '    slot_map.apply_slot_map(cfg, role="amu", strict=True)\n'
         '    return cfg\n'),
    ],
    "base_station.py": [
        ("import slot_map",
         "import os\nimport tkinter as tk\n",
         "import os\nimport slot_map\nimport tkinter as tk\n"),
        ("main applies the slot map",
         "    cfg=core.load_config(args.config)\n",
         "    cfg=core.load_config(args.config)\n"
         "    slot_map.apply_slot_map(cfg,role='base',strict=True)\n"),
    ],
    "base_ftm_hooks.py": [
        ("beacon parameters come from the slot map",
         '        rt = cfg.get("radio_timing") or {}\n'
         '        ft.setdefault("frame_s", rt.get("superframe_s", 14.0))\n'
         '        ft.setdefault("slot_map_version", rt.get("slot_map_version", 1))\n',
         '        import slot_map\n'
         '        ft = slot_map.beacon_params(cfg)   # frame_s, beacon_offset_s, sm from slot_map.yaml\n'),
    ],
    "fleet_time_manager.py": [
        ("store the authenticated map version of the last beacon",
         'fn=p["fn"], ep=p["ep"], ft=p["ft"])',
         'fn=p["fn"], ep=p["ep"], ft=p["ft"], sm=p.get("sm"))'),
    ],
    "ftm_shadow.py": [
        ("local slot map version",
         '        self.superframe_s = float(timing.get("superframe_s", 14.0))\n',
         '        self.superframe_s = float(timing.get("superframe_s", 14.0))\n'
         '        self.slot_map_version = int(timing.get("slot_map_version", 0))\n'),
        ("sm_mismatch counter",
         '"tx_unsynced": 0, "tx_wall_in_window": 0, "tx_fleet_in_window": 0}',
         '"tx_unsynced": 0, "tx_wall_in_window": 0, "tx_fleet_in_window": 0,\n'
         '                         "sm_mismatch": 0}'),
        ("detect a Base on a different slot map",
         '                b = self.ftm.last_bcn\n',
         '                b = self.ftm.last_bcn\n'
         '                if (result == ACCEPTED and b.get("sm") is not None\n'
         '                        and self.slot_map_version\n'
         '                        and int(b["sm"]) != self.slot_map_version):\n'
         '                    self.counters["sm_mismatch"] += 1\n'
         '                    n = self.counters["sm_mismatch"]\n'
         '                    if n in (1, 10) or n % 100 == 0:\n'
         '                        self.out("[FTM SHADOW SLOT MAP MISMATCH] beacon sm=%s local=%s"\n'
         '                                 % (b["sm"], self.slot_map_version))\n'),
        ("sm in the BCN log record",
         '"ft": b.get("ft"), "len": b.get("length"),',
         '"ft": b.get("ft"), "sm": b.get("sm"), "len": b.get("length"),'),
    ],
}


def plan_file(path, hunks):
    """Return (new_text or None, [(label, status)]). status: APPLY, ALREADY, or an error."""
    with open(path, "r", encoding="utf-8", newline="") as stream:
        text = stream.read()
    report, ok = [], True
    crlf = "\r\n" in text            # Windows editors: keep the file's line endings
    for label, old, new in hunks:
        if crlf:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        if new in text:
            report.append((label, "ALREADY APPLIED"))
            continue
        count = text.count(old)
        if count == 1:
            text = text.replace(old, new)
            report.append((label, "APPLY"))
        else:
            ok = False
            report.append((label, "ERROR anchor found %d times (need exactly 1)" % count))
    return (text if ok else None), report


def run(directory, check=False, out=print):
    failures = changed = 0
    for name, hunks in PATCHES.items():
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            out("  skip     %s (not in this folder)" % name)
            continue
        new_text, report = plan_file(path, hunks)
        errors = [r for r in report if r[1].startswith("ERROR")]
        pending = [r for r in report if r[1] == "APPLY"]
        for label, status in report:
            out("  %-8s %s: %s" % ("FAIL" if status.startswith("ERROR") else
                                    ("todo" if status == "APPLY" and check else
                                     ("patched" if status == "APPLY" else "ok")), name, label
                                    + ("" if status in ("APPLY", "ALREADY APPLIED") else " -> " + status)))
        if errors:
            failures += 1
            out("  NOT WRITTEN %s: file differs from the expected version" % name)
            continue
        if pending and not check:
            backup = path + ".bak_pre_slotmap"
            if not os.path.exists(backup):
                shutil.copy2(path, backup)
            with open(path, "w", encoding="utf-8", newline="") as stream:
                stream.write(new_text)
            changed += 1
    out("done: %d file(s) changed, %d file(s) failed%s"
        % (changed, failures, " (check only)" if check else ""))
    return 1 if failures else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Apply Slot Map v2 code hunks")
    parser.add_argument("--dir", default=".", help="Base or AMU code folder")
    parser.add_argument("--check", action="store_true", help="report only, write nothing")
    args = parser.parse_args(argv)
    print("Slot Map v2 migration in %s" % os.path.abspath(args.dir))
    return run(args.dir, args.check)


if __name__ == "__main__":
    sys.exit(main())
