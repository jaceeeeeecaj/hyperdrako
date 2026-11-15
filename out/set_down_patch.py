#!/usr/bin/env python3
"""set_down_patch.py -- profile ABLODSDS: A, B and LOD plus the shorter set-down window as three immediates, always on.

    set_down_patch.py spec     # out/patch_spec_ABLOD.json + three edits -> out/patch_spec_ABLODSDS.json

Sensor scripts B, C and D write 0x90 to page 0x0C reg 0x4D; the 1 kHz script writes 0x02, the shorter window (README_lod.md, paw3950_datasheet_notes.md). Here the `movs r1, #0x90` before each write becomes `movs r1, #0x02`.
Scripts run on a mode change, not per report, so nothing is added to the report path; work/hotpath_ledger.py confirms it. The click build does this at run time through a helper and a setting (WSDS); this has neither.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SITES = {"B": 0x0E083ADC, "C": 0x0E083DDA, "D": 0x0E084100}
BASE = 0x0E067000


def spec():
    s = json.load(open(os.path.join(HERE, "patch_spec_ABLOD.json")))
    s["profile"] = "ABLODSDS"
    for fn, a in SITES.items():
        s["edits"].append({"profile": "ABLODSDS", "fn": fn, "address": f"0x{a:08X}", "offset": a - BASE, "expected_old_bytes": "90", "new_bytes": "02", "encoding": "INSN", "instruction_before": "movs r1, #0x90", "instruction_after": "movs r1, #2",
                           "sensor_effect": "page 0x0C reg 0x4D value 0x90 -> 0x02", "reason": "shorter set-down window, the value the 1 kHz script already uses"})
    s["edits"].sort(key=lambda e: int(e["address"], 16))
    s["edit_count"] = len(s["edits"])
    s["byte_count"] += len(SITES)
    s["expected_write_log_differences"] += len(SITES)
    return s


if __name__ == "__main__":
    json.dump(spec(), open(os.path.join(HERE, "patch_spec_ABLODSDS.json"), "w"), indent=1)
    print("wrote out/patch_spec_ABLODSDS.json")
