#!/usr/bin/env python3
"""r3_pack.py -- compile the background pack for system-map item R3 (phase the dongle's USB submit to the host poll) into out/analysis/usb_submit_phase_background.md.

Everything that can come from the code comes from FWIR (out/ir/*.fwir, the dongle image for the annotated listing); the model extracts come from work/system_facts.py. Reproducible:

    work/fwir_build_all.sh && python3 work/r3_pack.py

The pack is for the agent working on plan/archive/tasks/AGENT_TASK_usb_submit_phase.md: it is the starting evidence, not a result. Claims keep their basis tags (V code, M measured, D datasheet, H inferred, U unknown).
"""
import contextlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import fwir  # noqa: E402
import fwir_analyze  # noqa: E402
import fwir_system  # noqa: E402

DONGLE = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
BLOCK = (0x0E0C44BC, 0x230007A0, 0x3B48)
SYMS = os.path.join(ROOT, "work", "fwir_symbols_dongle_rad.txt")
OUT = os.path.join(ROOT, "out", "analysis", "usb_submit_phase_background.md")
STAGES = ["d_radio", "d_egu_isr", "d_push", "d_consumer", "d_ring", "d_usb_isr", "d_sof_timer", "d_usbd", "host_usb"]
SERVO = (0x0E0C5B88, 0x0E0C5F06)                      # the stock host-SOF servo, flash alias of the RAM-resident block (sync_map.md)
FLOWS = [("rx_put_isr", 3), ("usbhs_isr", 3), ("hid_sof_cb", 3), ("hid_in_complete", 3), ("report_submit", 2)]


def capture(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a)
    return buf.getvalue().rstrip()


def fence(text, lang=""):
    return f"```{lang}\n{text}\n```"


def main():
    model = fwir_system.build(ROOT)
    by = {n["id"]: n for n in model["nodes"]}
    ir = fwir.IR(os.path.join(ROOT, "out", "ir", "dongle_rad_stock.fwir"))
    ir_p = fwir.IR(os.path.join(ROOT, "out", "ir", "dongle_rad_rxabssof.fwir"))
    m = fwir_analyze.Model(ir)
    mp = fwir_analyze.Model(ir_p)
    L = ["# R3 background pack: phasing the dongle's USB submit to the host poll",
         "", "Compiled by `work/r3_pack.py` from the system model, the FWIR images and the repository notes. Regenerate with `work/fwir_build_all.sh && python3 work/r3_pack.py`. "
         "For the agent working on `plan/archive/tasks/AGENT_TASK_usb_submit_phase.md`: this is starting evidence, not a result. Basis tags: V code, M measured, D datasheet, H inferred, U unknown.", ""]

    L += ["## 1. What R3 is and why it is first in line",
          "", fwir_system.show(model, "R3"), "",
          "The latency budget it sits in (model, reference configuration; the air time is unmeasured and left out):", "", fence("\n".join(fwir_system.budget_text(model)))]

    L += ["", "## 2. The clocks and the loops that touch this stage", "", fence("\n".join(fwir_system.clocks_text(model))), "",
          fence(fwir_system.show(model, "L3") + "\n\n" + fwir_system.show(model, "L4"))]

    L += ["", "## 3. The stages on the dongle side, with code facts (stock and patched)", ""]
    e = fwir_system.edges_index(model)
    for sid in STAGES:
        L += [fence("\n".join(fwir_system.render_node(model, by[sid], e))), ""]

    L += ["## 4. Who can run on top of whom (hardware levels decoded from `irq_connect`, identical code to the mouse's)", "",
          fence(capture(fwir_analyze.main, ["irqs", "--ir", os.path.join(ROOT, "out", "ir", "dongle_rad_stock.fwir")])), "",
          "Interrupts that can preempt the receive interrupt (IRQ 37, level 6), static upper bounds in instructions, not time:", "",
          fence("\n".join(f"{g['key']:<8} {m.level(g):<14} app {g['app']} + svc {g['svc']}  loops {g['loops']}  [{', '.join(g['parts'])}]" for g in m.interference("irq37"))), "",
          "Threads (Zephyr priority; negative = cooperative: never preempted by another thread, only by interrupts):", "",
          fence("\n".join(f"{r['key']:<18} prio {r['prio'] if r['prio'] is not None else '?':>3}  app {r['app']:>5} svc {r['svc']:>6}  loops {r['loops']}" for r in
                          fwir_analyze.brief_data(m)["roots"] if r["kind"] == "thread")), ""]

    L += ["## 5. Static call trees of the stages that matter (FWIR `flow`; `call`/`tail` with resolved arguments; braces = the function's own reads / writes)", ""]
    for name, depth in FLOWS:
        L += [f"### {name}", "", fence(capture(fwir.cmd_flow, ir, ir.byname[name], depth)), ""]

    lf = fwir.Lifter(fwir.Image(DONGLE, BLOCK), fwir.Symbols(SYMS)).build()
    canon = lambda a: lf.canon(a)
    lo, hi = canon(SERVO[0]), canon(SERVO[1])
    L += ["## 6. The stock host-SOF servo: the code to decode (deliverable A)",
          "", f"`sync_map.md` places the servo at flash `{SERVO[0]:#x}..{SERVO[1]:#x}` (alias of the RAM-resident block, run address `{lo:#x}..{hi:#x}`; RAM = flash + `0x14F3C2E4`). "
          "Below: every function that overlaps that range, as an annotated listing (each line shows the effect FWIR resolved: constants, named variables, peripheral registers). "
          "The task is to turn this into a reference model and prove it against the code in emulation.", ""]
    seen = set()
    margin = 0x40
    for a, f in sorted(lf.funcs.items()):
        if a in seen or not any(lo <= b["a"] < hi or lo < b["e"] <= hi for b in f["b"]):
            continue
        seen.add(a)
        lines = []
        for b in f["b"]:
            if b["e"] <= lo - margin or b["a"] >= hi + margin:
                continue
            lines.append(f"{b['a']:08x}:  ; {b['t']}" + (f" -> {' '.join(f'{t:08x}' for t in b['s'])}" if b["s"] else ""))
            x = b["a"]
            while x < b["e"]:
                i = lf.insn(x)
                fx = lf.insn_fx.get(x, [])
                if lo - margin <= x < hi + margin:
                    lines.append(f"  {x:08x}  {i.mnemonic:8s} {i.op_str:34s}" + (f" ; {' ; '.join(fx)}" if fx else ""))
                x += i.size
        L += [f"### {lf.fname(a)} `{a:#x}` ({f['sz']:#x} bytes, whole function; listing limited to the servo range plus {margin:#x} either side)", "", fence("\n".join(lines)), ""]
    if not seen:
        L += ["(no function overlaps the range: widen it; the lifter starts functions from pointers and calls, a routine only reached through a table may be missing)", ""]

    L += ["## 7. Peripheral registers touched on the USB and SOF path (starting list for deliverable B)", ""]
    touched = {}
    for root in ("usbhs_isr", "hid_sof_cb", "hid_in_complete", "report_submit", "usbd_event_carrier"):
        for fa in m.reachable(ir.byname[root]):
            for b in ir.f[fa]["b"]:
                for o in b[4]:
                    if o[:2] in ("r ", "w ") and (fwir_analyze.MMIO_RE.match(o[2:].split("=")[0]) or o[2:].startswith("[") is False and o[2:4] == "P5"):
                        touched.setdefault(o[2:].split("=")[0], set()).add(f"{ir.name(fa)} ({o[0]})")
    rows = [f"{k:<30} {', '.join(sorted(v)[:4])}" for k, v in sorted(touched.items())][:60]
    L += [fence("\n".join(rows) or "(none resolved statically: the USB core is reached through a device pointer; use `fwir.py touch` on the offsets, e.g. `+0x808`)"), "",
          "USBHS is reached through a device/context pointer, so most accesses show as `[ptr]+0xNNN`. Offsets already known (`dongle_flow.md`): `+0x808` device status, frame number in bits 8..21 (`V`, `0x0E0B80CE`).",
          "`fwir.py touch 0x808 --ir out/ir/dongle_rad_stock.fwir` lists the readers; check the USBHS register map for a SOF / frame event that can be published to DPPI (`U`).", ""]

    L += ["## 8. What our dongle patch (RXABSSOF) already changes on this path", "",
          fence(capture(fwir_analyze.main, ["diff", "--ir", os.path.join(ROOT, "out", "ir", "dongle_rad_stock.fwir"), os.path.join(ROOT, "out", "ir", "dongle_rad_rxabssof.fwir")])), ""]

    L += ["## 9. Open questions, in the order they unlock work",
          "", "1. What steady-state arrival phase (frame arrival after a SOF) does the stock servo hold, and why that band? (deliverable A) `U`",
          "2. Which signal tells the dongle when the host collected a report, and with what latency/jitter? The IN-complete callback runs in `usbd` after a queue hop (`V`); a hardware SOF/poll capture is `U`. (B)",
          "3. How long is the real SOF path in `usbhs_isr`, and how often does it collide with a receive (USB level 4 runs on top of receive level 6)? The static bound covers all event types and says little. `U`",
          "4. How does the host reach the dongle at runtime (counters, log dump)? No channel found yet; `Protocol cmd process Thread` (`0x0E0B2D94`, prio 10) is the candidate. `U` (D)",
          "5. Does a held report ever miss the poll it was timed for, and what does the second interface (several HID interfaces) do to the schedule? `U`", "",
          "## 10. Glossary",
          "", "* **SOF** (Start of Frame): the packet the host sends at the start of every USB frame; at high speed once per 125 us microframe (8000 per second). A device that watches it knows the host's microframe boundaries.",
          "* **Poll**: the host asks the IN endpoint for data once per microframe (`bInterval 1`); a report that is ready after the poll waits for the next.",
          "* **Hardware level**: NVIC priority 0 (most urgent) .. 7; equal levels cannot preempt each other; the kernel's irq_lock (BASEPRI 0x60) masks levels >= 3.",
          "* **Cooperative thread**: negative Zephyr priority; once running it keeps the CPU until it blocks; only interrupts preempt it.", "",
          "## 11. Reproduce", "", fence("work/fwir_build_all.sh\npython3 work/r3_pack.py\npython3 work/fwir_system.py show R3\npython3 work/fwir.py flow usbhs_isr --depth 3 --ir out/ir/dongle_rad_stock.fwir\n"
                                  "python3 work/fwir.py asm hid_sof_cb --image official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex --ram-block 0x0E0C44BC:0x230007A0:0x3B48 --symbols work/fwir_symbols_dongle_rad.txt")]
    with open(OUT, "w") as f:
        f.write("\n".join(L) + "\n")
    print(f"wrote {OUT}: {len(L)} blocks, {sum(len(x) for x in L) // 1024} KB")


if __name__ == "__main__":
    main()
