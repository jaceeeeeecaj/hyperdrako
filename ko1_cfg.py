#!/usr/bin/env python3
"""
ko1_cfg.py - unofficial cross-platform (Linux / Windows / macOS) configurator for the CRDRAKO KO-ONE mouse.

Talks to the mouse the way the CRDRAKO PANEL web driver does, using packet formats
reverse-engineered from the panel's JavaScript (IsNewProtocol=1 model entry).
Works over the 8K receiver (373E:006B) or a wired connection (373E:006A).
NOT tested against real hardware by its author - start with the read-only commands.

Transport : 64-byte HID feature reports, report ID 0, via ko1_hid.py:
            /dev/hidraw* on Linux (no dependencies), hidapi on Windows/macOS.
Targets   : receiver: mouse = 2 (relayed over 2.4 GHz), receiver itself = 0
            wired   : mouse = 0   (the panel rewrites 2 -> 0 when wired)
Packet    : [2]=target [3]=length [4]=group [5]=cmd (get = cmd|0x80) [6]=profile [7..]=args
Reply     : [0]=0xA1 ok, [4]/[5] echo group/cmd, data from [6]/[7]

Read-only : list, info, show, get
Writes    : set, dpi, dpi-set, dpi-active, profile, lod-sweep   (each is read back and verified)
Research  : watch (SQUAL live view, stock too), poke / peek (LOD research build only)
Resets    : reset-settings (the panel's factory reset), reset-profile N - both ask for YES first
Never sent: bootloader/firmware-update commands (group 0 cmd 0x00 sub 0xB0 enters the bootloader).
"""
import argparse
import json
import os
import struct
import sys
import time

VID = 0x373E
PID_WIRED = 0x006A
PID_RECEIVER = 0x006B
CFG_DESC = b"\x95\x40\xb1\x02"          # 64-byte feature report in the HID descriptor
POLL_CODE = {125: 8, 250: 4, 500: 2, 1000: 1, 2000: 32, 4000: 64, 8000: 128}
CODE_POLL = {v: k for k, v in POLL_CODE.items()}
CODE_POLL[16] = 1000                    # the panel maps a legacy code 16 to 1000 Hz
MAX_STAGES = 5                          # DPIMaxStageNum in the model table
BOOLS = {                               # name: (set cmd, get cmd), all group 1, length 2
    "angle-snap": (4, 0x84),
    "motion-sync": (9, 0x89),
    "ripple": (10, 0x8A),
    "hyper": (11, 0x8B),
    "competition": (19, 0x93),
    "dpi-xy": (13, 0x8D),
}


class CfgError(RuntimeError):
    pass


class CfgRejected(CfgError):
    """The mouse answered 0xA2: it understood the command and refused the value."""


# ------------------------------------------------------------------ HID transport
# OS-specific code lives in ko1_hid.py (Linux hidraw, or hidapi on Windows/macOS).
import ko1_hid  # noqa: E402
from ko1_hid import HidOpenError, open_node, pick_config_node  # noqa: E402


def find_nodes(pid):
    return ko1_hid.find_nodes(VID, pid)


def open_device(via, node=None):
    """Return (device, pid)."""
    order = {"receiver": [PID_RECEIVER], "wired": [PID_WIRED],
             "auto": [PID_RECEIVER, PID_WIRED]}[via]
    found = [(pid, find_nodes(pid)) for pid in order]
    found = [(pid, n) for pid, n in found if n]
    if not found:
        raise CfgError("No KO-ONE found (373E:006B receiver or 373E:006A wired).")
    if via == "auto" and len(found) > 1:                 # both plugged in: the cable (on it the mouse does not answer over the radio)
        found = [f for f in found if f[0] == PID_WIRED]
        print("note: the receiver and the wired mouse are both present; using the cable (--via receiver for the receiver)", file=sys.stderr)
    pid, nodes = found[0]
    return open_node(pick_config_node(nodes, node)), pid


# -------------------------------------------------------------------- protocol
EW_STATS_KEYS = ("edges", "requests", "run", "bursts", "decodes", "motion", "regular", "merged")


def eagerstat_stats(m):
    """eager-wake.stats=on (GET 0x96 length 14, reply 'E'): the counters, or None when the build has no such reader."""
    pages = []
    for page in (0, 1):
        m._xtag = 0
        for _ in range(10):                                # (over the receiver a reply can be the previous request's: try more than the 4 of old)
            n = m.l.xfer(pkt(m.t, 14, 1, 0x96, m.profile, page))
            if n[3] == 16 and n[6] == 0x45 and n[7] == page:
                pages.append(bytes(n[8:20]))
                break
            if n[3] == 1:
                return None
        else:
            return None
    d = eagerstat_decode(pages[0], pages[1])
    m._xtag = 0
    for _ in range(4):                                     # page 2: click-core's counters and state (builds with click-core)
        n = m.l.xfer(pkt(m.t, 14, 1, 0x96, m.profile, 2))
        if n[3] == 16 and n[6] == 0x45 and n[7] == 2:
            d["click"] = clickstat_decode(bytes(n[8:20]))
            break
        if n[3] == 1:
            break
    m._xtag = 0
    for _ in range(4):                                     # page 4: the button service's counters and state (builds with buttons)
        n = m.l.xfer(pkt(m.t, 14, 1, 0x96, m.profile, 4))
        if n[3] == 16 and n[6] == 0x45 and n[7] == 4:
            d["buttons"] = btnstat_decode(bytes(n[8:20]))
            break
        if n[3] == 1:
            break
    if d.get("click"):
        m._xtag = 0
        for _ in range(4):                                 # page 3: the button report's delivery
            n = m.l.xfer(pkt(m.t, 14, 1, 0x96, m.profile, 3))
            if n[3] == 16 and n[6] == 0x45 and n[7] == 3:
                b = bytes(n[8:20])
                d["click"]["delivery"] = {"resent": b[0], "still_full": b[1], "want": b[2], "sent": b[3], "transport": b[4], "link": (b[5], b[6]),
                                          "spy_or": b[7], "macro_or": b[8], "odd_sends": b[9], "button_sends": b[10]}
                break
            if n[3] == 1:
                break
    return d


def queuestat_read(m):
    """queuestat (GET 0x96 length 15, reply 'Q'): {"fill": [9 counters], "refused", "motion", "cap"}, or None when the build has no such reader."""
    raw = b""
    for page in (0, 1):
        m._xtag = 0
        for _ in range(10):                                # (over the receiver a reply can be the previous request's)
            n = m.l.xfer(pkt(m.t, 15, 1, 0x96, m.profile, page))
            if n[3] == 16 and n[6] == 0x51 and n[7] == page:
                raw += bytes(n[8:20])
                break
            if n[3] == 1:
                return None
        else:
            return None
    w = [raw[k] | raw[k + 1] << 8 for k in range(0, 22, 2)]
    return {"fill": w[:9], "refused": w[9], "motion": w[10], "cap": raw[22]}


def queuestat_diff(a, b):
    d = lambda x, y: (y - x) & 0xFFFF
    return {"fill": [d(x, y) for x, y in zip(a["fill"], b["fill"])], "refused": d(a["refused"], b["refused"]), "motion": d(a["motion"], b["motion"]), "cap": b["cap"]}


def queuestat_sum(parts):
    """Differences of readings a few seconds apart, added up (the counters are 16 bits: 8 s at 8 kHz)."""
    return {"fill": [sum(p["fill"][k] for p in parts) for k in range(9)], "refused": sum(p["refused"] for p in parts), "motion": sum(p["motion"] for p in parts), "cap": parts[-1]["cap"]}


def queuestat_text(d, secs, slot_us=125):
    n = sum(d["fill"])
    if not n:
        return ["no reads counted: is the mouse wireless and awake?"]
    mean = sum(k * v for k, v in enumerate(d["fill"])) / n
    out = [f"  {n} reads in {secs:.1f} s ({n / secs:.0f}/s), {d['motion']} with motion; the queue holds {d['cap']}"]
    for k, v in enumerate(d["fill"][:d["cap"] + 1]):
        out.append(f"  {k} waiting  {100 * v / n:6.2f} %  {'#' * round(50 * v / n)}")
    out.append(f"  mean {mean:.2f} waiting = {mean * slot_us:.0f} us at one report per {slot_us} us slot (8 kHz)")
    if d["motion"]:
        out.append(f"  refused (merged into the next read): {d['refused']} of {d['motion']} reads with motion, {100 * d['refused'] / d['motion']:.2f} %")
    return out


def hangstat_read(m):
    """buttons.stats=on (GET 0x96 length 14, page 8, reply 'B'): the hang readout's 12 bytes decoded, or None. Clears its counters."""
    m._xtag = 0
    for _ in range(6):
        n = m.l.xfer(pkt(m.t, 14, 1, 0x96, m.profile, 8))
        if n[3] == 16 and n[6] == 0x42 and n[7] == 8:
            b = bytes(n[8:20])
            return {"spi_ends": b[0], "btn_irqs": b[1], "reads_on": b[2], "pending": b[3], "in_flight": b[4], "obs": b[5],
                    "window": b[6] & 1, "real_lift": b[6] >> 1 & 1, "left": b[7] & 1, "right": b[7] >> 1 & 1, "armed": b[7] >> 2 & 1,
                    "lost": b[7] >> 3 & 1, "contacts": b[8], "sent": b[9], "irq105_en": b[10] & 1, "irq105_pend": b[10] >> 1 & 1,
                    "transport": 1 if b[10] >> 2 & 1 else 0, "pressed": b[11]}
        if n[3] == 1:
            return None
    return None


def hangstat_motion(m):
    """buttons.stats=on, page 9: the motion side (reads, reads with motion, link, the last sample, stock's accumulators), or None. Clears its counters."""
    m._xtag = 0
    for _ in range(6):
        n = m.l.xfer(pkt(m.t, 14, 1, 0x96, m.profile, 9))
        if n[3] == 16 and n[6] == 0x42 and n[7] == 9:
            b = bytes(n[8:20])
            s16 = lambda lo: int.from_bytes(b[lo:lo + 2], "little", signed=True)
            return {"reads": b[0] | b[1] << 8, "motion_reads": b[2] | b[3] << 8, "link_ready": b[4], "link_state": b[5] + 7, "flags": b[6], "flags2": b[7],
                    "acc_x": s16(8), "acc_y": s16(10)}
        if n[3] == 1:
            return None
    return None


def hangstat_frames(m):
    """buttons.stats=on, page 10: the radio side of the button bits (both radio queues, the frames' button byte, the one-shot, a frame
    pending), or None."""
    m._xtag = 0
    for _ in range(6):
        n = m.l.xfer(pkt(m.t, 14, 1, 0x96, m.profile, 10))
        if n[3] == 16 and n[6] == 0x42 and n[7] == 10:
            b = bytes(n[8:20])
            return {"q0": tuple(b[0:4]), "q0_cap": b[4], "q2": tuple(b[5:9]), "frame_bits": b[9], "oneshot": b[10], "pending": b[11]}
        if n[3] == 1:
            return None
    return None


def hangstat_frames_text(f, h):
    q = lambda t: f"full {t[0]} empty {t[1]} head {t[2]} tail {t[3]}"
    out = [f"  radio button queue: {q(f['q0'])} (capacity {f['q0_cap']}); motion queue: {q(f['q2'])}",
           f"  button bits every frame carries {f['frame_bits'] & 0x1f:#04x}, one-shot {f['oneshot']:#04x}, frame pending {f['pending']}"]
    if h and (f["frame_bits"] & 0x1f) != (h["sent"] & 0x1f):
        out.append(f"  -> the frames carry {f['frame_bits'] & 0x1f:#04x} but the radio accepted {h['sent']:#04x}: the button queue's entry was not "
                   "popped into the frames" + (" (the queue says empty: its state is off)" if f["q0"][1] else " (it is still queued)"))
    elif h and (f["frame_bits"] & 0x1f) == (h["pressed"] & 0x1f):
        out.append("  -> the mouse's frames carry the right button bits: if the PC still shows a button held, the dongle keeps the old state "
                   "(ko1 chain once, ko1 link once)")
    return out


def hangstat_motion_text(v, secs):
    st = {7: "searching", 8: "linked"}.get(v["link_state"], str(v["link_state"]))
    out = [f"  motion over {secs:g} s: {v['reads']} reads, {v['motion_reads']} with the motion bit; last sample flags {v['flags']:#04x} {v['flags2']:#04x}"
           f"{' (lift)' if v['flags2'] & 8 else ''}",
           f"  radio link: {'ready' if v['link_ready'] else 'NOT ready'}, state {st}; stock's motion accumulators x {v['acc_x']}, y {v['acc_y']}"]
    if v["reads"] and not v["motion_reads"]:
        out.append("  -> the sensor reports no motion (move the mouse while this runs): the freeze is at the sensor")
    elif v["motion_reads"] and (v["acc_x"] or v["acc_y"]) and v["link_state"] == 8:
        out.append("  -> motion is read but stock's accumulators hold it: the motion sends are not going through (radio queue)")
    elif v["motion_reads"] and v["link_state"] != 8:
        out.append("  -> motion is read, the link is not up for motion: stock drops it while searching")
    elif v["motion_reads"]:
        out.append("  -> motion is read and sent from the mouse: look at the dongle (ko1 chain once, ko1 link once)")
    return out


def hangstat_text(h, secs):
    sat = lambda v: f"{v}{'+' if v == 255 else ''}"
    obs_ok = (h["obs"] & 0xF7) == 0xB7
    out = [f"  over {secs:g} s: SPI ends (reads finishing) {sat(h['spi_ends'])}, button interrupts {sat(h['btn_irqs'])}",
           f"  sensor driver: reads {'ENABLED' if h['reads_on'] else 'DISABLED'}, request pending {h['pending']}, read in flight {h['in_flight']}, "
           f"OBS {h['obs']:#04x} ({'healthy' if obs_ok else 'NOT healthy'})",
           f"  anti-slam: window {'OPEN' if h['window'] else 'closed'}, real lift {'yes' if h['real_lift'] else 'no'}; buttons: left {'down' if h['left'] else 'up'}, "
           f"right {'down' if h['right'] else 'up'}, armed {h['armed']}, channel lost {h['lost']}, contacts {h['contacts']:#x}",
           f"  transport {'wireless' if h['transport'] == 1 else 'wired'}; button IRQ 105 enabled {h['irq105_en']}, pending {h['irq105_pend']}",
           f"  button masks: stock's pressed {h['pressed']:#04x}, last accepted by the radio {h['sent']:#04x}"
           + ("  <- DIFFERENT: a button message was dropped on the way to the receiver (the PC keeps the old state)" if h["transport"] == 1 and h["pressed"] != h["sent"] else "")]
    if h["spi_ends"] == 0:
        out.append("  -> no reads finish: " + ("the driver has its reads disabled (its recovery did not finish)" if not h["reads_on"]
                                                 else "a read is stuck in flight" if h["in_flight"] else "the read timer does not fire"))
    if h["btn_irqs"] == 255:
        out.append("  -> the button interrupt runs constantly (255+ in the window): if you are not clicking, an event nobody clears")
    return out


def btnstat_decode(b):
    """eager-wake.stats page 4 (buttons): counters (u8, saturating), state, the slam window, the contacts now."""
    con = b[11]
    side = lambda nc, no: ("PRESSED (NC open, NO closed)" if nc and not no else "released (NC closed, NO open)" if not nc and no
                           else "mid-travel (both open)" if nc and no else "both closed (?)")
    return {"press": (b[0], b[2]), "release": (b[1], b[3]), "invalid": b[4], "deferred": b[5], "windows": b[6], "qwait": b[7],
            "state": (b[8], b[9]), "hold": b[10] & 1, "real_lift": b[10] >> 1 & 1, "edges": b[10] >> 4 & 7,
            "contacts": (side(con & 1, con >> 1 & 1), side(con >> 2 & 1, con >> 3 & 1))}


def btnstat_text(c):
    out = []
    for i, name in enumerate(("left", "right")):
        diff = (c["press"][i] - c["release"][i]) & 0xFF
        out.append(f"  {name}: {c['press'][i]} presses / {c['release'][i]} releases (u8){'' if diff in (0, 1) else '  <- not one apart'}; "
                   f"state {'down' if c['state'][i] else 'up'}; contacts now {c['contacts'][i]}")
    out.append(f"  anti-slam: {c['windows']} windows opened (real lifts that landed), {c['deferred']} presses deferred by a window; "
               f"now: window {'OPEN' if c['hold'] else 'closed'}, real lift {'YES' if c['real_lift'] else 'no'}"
               + ("  <- a window open with the mouse on the pad would hold every press" if c["hold"] or c["real_lift"] else ""))
    out.append(f"  contacts with an edge channel: {c['edges']} of 4" + ("" if c["edges"] == 4 else "  <- the others only at the read tick (stock took a channel; re-linked within 8 ms)"))
    out.append(f"  bad reads (both contacts closed) {c['invalid']}, reports that waited for the button queue {c['qwait']} (u8, saturating)")
    return out


def clickstat_decode(b):
    st = {0: "released", 1: "pressed", 2: "vetoed (anti-slam pair)"}
    con = b[8]
    side = lambda nc, no: ("PRESSED (NC open, NO closed)" if nc and not no else "released (NC closed, NO open)" if not nc and no
                           else "mid-travel (both open)" if nc and no else "both closed (?)")
    return {"press": (b[0], b[2]), "release": (b[1], b[3]), "held": b[4], "veto": b[5], "state": (st.get(b[6], b[6]), st.get(b[7], b[7])),
            "contacts": (side(con & 1, con >> 1 & 1), side(con >> 2 & 1, con >> 3 & 1)), "fallback": (b[9], b[10]), "edge": b[11] & 15,
            "busy": b[11] >> 4}


def clickstat_text(c):
    out = []
    for i, name in enumerate(("left", "right")):
        diff = (c["press"][i] - c["release"][i]) & 0xFF
        out.append(f"  {name}: reported {c['press'][i]} presses / {c['release'][i]} releases (u8){'' if diff in (0, 1) else '  <- not one apart'}; "
                   f"click-core state {c['state'][i]}; contacts now {c['contacts'][i]}; fallback byte {c['fallback'][i]:#04x}")
    out.append(f"  presses held by the landing window (ticks) {c['held']}, pair vetoes {c['veto']}; core lock {'BUSY (stuck?)' if c['busy'] else 'free'}, edge flag {c['edge']}")
    dl = c.get("delivery")
    if dl:
        out.append(f"  button report delivery: re-sent {dl['resent']} times (u8), {dl['still_full']} of those the radio queue still full; "
                   f"mask wanted {dl['want']:#04x}, last sent {dl['sent']:#04x}; {'wireless' if dl['transport'] == 1 else 'wired'}, link {dl['link']}"
                   + ("" if dl["want"] == dl["sent"] or dl["transport"] != 1 else "  <- not delivered yet"))
        if dl.get("button_sends"):
            out.append(f"  button masks the mouse sent since power-up: OR {dl['spy_or']:#04x} over {dl['button_sends']}{'+' if dl['button_sends'] == 255 else ''} sends "
                       f"(through the send stub), {dl['odd_sends']} with bits beyond left / right; macro mask ever {dl['macro_or']:#04x}"
                       + ("  -> the mouse never sent middle / side / extra: a phantom of those was made after the mouse (radio / receiver)"
                          if not dl["spy_or"] & 0x1C else "  -> the mouse did send middle / side / extra bits"))
    for i, name in enumerate(("left", "right")):
        pressed = c["state"][i] == "pressed"
        if pressed and c["contacts"][i].startswith("released"):
            out.append(f"  -> {name}: click-core still holds a press the contacts released: the click core missed the release")
        elif not pressed and c["press"][i] == c["release"][i]:
            out.append(f"  -> {name}: click-core reported the release (presses = releases): if the host still shows it held, it was lost after us "
                       "(button_main, the radio, the receiver)")
    return out


def eagerstat_decode(p0, p1):
    u = lambda b, i: b[i] | b[i + 1] << 8
    d = {"idle": p0[0], "ch": p0[1], "edges": u(p0, 2), "requests": u(p0, 4), "run": u(p0, 6), "bursts": u(p0, 8), "decodes": u(p0, 10),
         "motion": u(p1, 0), "regular": u(p1, 2), "merged": u(p1, 4), "flight": p1[6], "armed": p1[7], "saved": u(p1, 8), "mark": p1[10], "qwait": p1[11]}
    return d


def eagerstat_text(d, d0=None, secs=None):
    """Lines for `ko1 cfg eagerstat` on a stats build: the state, then the counters (since power-up, or the change since d0 over secs)."""
    ch = d["ch"]
    out = []
    if d0 is None:
        arm = ("no channel yet (not armed since power-up)" if ch == 0 else "no free GPIOTE channel (eager-wake disabled itself)" if ch == 0xFF
               else f"channel {ch - 1}, {'ARMED (waiting for the MOTION edge)' if d['armed'] else 'disarmed (moving, or it fired)'}")
        out.append(f"  {arm}; empty reads in a row: {d['idle']}; in flight {d['flight']}, mark {d['mark']}, saved/request {d['saved']}")
        if d.get("click"):
            out += clickstat_text(d["click"])
        if d.get("buttons"):
            out += btnstat_text(d["buttons"])
        out.append(f"  click reports that waited for room in the button queue (it was full) since power-up: {d['qwait']}"
                   + ("" if d["qwait"] < 255 else "+") + ("  <- button_main fell behind: before this build those were lost presses / releases" if d["qwait"] else ""))
        c = d
        out.append("  since power-up (u16, wrapping):")
    else:
        c = {k: (d[k] - d0[k]) & 0xFFFF for k in EW_STATS_KEYS}
        out.append(f"  over {secs:g} s:")
    out.append(f"    MOTION edges handled {c['edges']} -> requests {c['requests']} -> eager reads run {c['run']} -> bursts started {c['bursts']} "
               f"-> eager decodes {c['decodes']} (with motion {c['motion']}); merged into a regular read {c['merged']}; regular decodes {c['regular']}")
    if d0 is not None:
        stages = [("edges", "requests", "the edge came too close to a read (spacing / guard) or a request was pending"),
                  ("requests", None, ""), ("run", "bursts", "the tick op ran but started no SPI burst (the driver's state machine was busy / not idle)"),
                  ("bursts", "decodes", "a burst started but its decode never reached the direct path (WEWI)"),
                  ("decodes", "motion", "eager decodes carried no motion (read before the sensor had the frame)")]
        if c["edges"] == 0:
            out.append("    -> no MOTION edge handled: was the mouse still long enough (idle-ms) and then moved? (or the edge never arms)")
        elif (c["run"] + c["merged"]) < c["requests"]:
            out.append(f"    -> {c['requests'] - c['run'] - c['merged']} requests neither ran nor merged: the pended read interrupt did not reach the request")
        else:
            if c["bursts"] == 0 and c["decodes"] > 0:      # (retime, or no click-core: bursts are not counted)
                stages = [x for x in stages if "bursts" not in (x[0], x[1])] + [("run", "decodes", "an eager read's decode never reached the direct path")]
            for a_, b_, why in stages:
                if b_ and c[b_] < c[a_]:
                    out.append(f"    -> loss {a_} -> {b_} ({c[a_] - c[b_]}): {why}")
    return out


def pkt(target, length, group, cmd, *payload):
    p = bytearray(64)
    p[2], p[3], p[4], p[5] = target, length, group, cmd
    p[6:6 + len(payload)] = bytes(payload)
    return bytes(p)


class Link:
    """Panel-compatible transaction handling (retrySetGet semantics)."""

    def __init__(self, dev, delay=0.02, verbose=False):
        self.dev, self.delay, self.verbose = dev, delay, verbose
        self.off = None                      # leading junk bytes in replies (0 or 1)

    def _get(self):
        raw = self.dev.get_report()
        if 0xA0 <= raw[0] <= 0xAF:
            self.off = 0
        elif 0xA0 <= raw[1] <= 0xAF:
            self.off = 1
        n = raw[self.off or 0:]
        if self.verbose:
            print("    <-", n[:16].hex(" "))
        return n

    @staticmethod
    def _ok(n, req, strict):
        if n[0] not in (0xA1, 0x02):
            return False
        return (not strict) or (n[4] == req[4] and n[5] == req[5])

    def xfer(self, req, strict=True, rounds=5, poll=30):
        """Send `req`, return the native reply.  strict=True also requires the reply to
        echo group/cmd (guards against stale replies, important over the radio link)."""
        last = None
        for _ in range(rounds):
            if self.verbose:
                print("    ->", req[:16].hex(" "))
            self.dev.set_report(req)
            time.sleep(self.delay)
            n = last = self._get()
            if self._ok(n, req, strict):
                return n
            if n[0] == 0xA2 and n[4] == req[4] and n[5] == req[5]:
                raise CfgRejected("the mouse rejected this value (reply 0xA2, group %d cmd 0x%02X)"
                                  % (req[4], req[5]))
            if n[0] < 0xA1:                   # pending: poll before resending
                for _ in range(poll):
                    time.sleep(self.delay)
                    n = last = self._get()
                    if self._ok(n, req, strict):
                        return n
            time.sleep(self.delay)
        raise CfgError("no valid reply (last: %s). Over the receiver this usually means the "
                       "mouse is asleep or out of range - move it and retry." % last[:12].hex(" "))


class Mouse:
    def __init__(self, link, target, profile=None):
        self.l, self.t = link, target
        self._profile = profile

    # ---- queries (read-only)
    def fw(self, target=None):
        n = self.l.xfer(pkt(self.t if target is None else target, 16, 0, 0x81))
        return ".".join(str(b) for b in n[6:10])

    def battery(self):
        n = self.l.xfer(pkt(self.t, 2, 0, 0x83))
        return n[6], n[7]                      # (charge flag, percent)

    def eid(self):
        return self.l.xfer(pkt(self.t, 1, 0, 0x82))[6]

    # ---- resets (group 0). Traced in v01.09.02.05 at 0x0E06FD9C / 0x0E06FE8C and run in emulation:
    #   cmd 0x00, [6]=0xC0, [7]=1: copy the factory settings image, schedule the save; the save then restarts
    #     the mouse ([7]=0 restarts at once; [6]=0xB0 enters the bootloader - never sent)
    #   cmd 0x0D, [6]=profile 1..3: that profile back to its factory record, saved; the rest untouched
    def factory_reset(self):
        """All settings back to factory (every profile, and the hyperdrako settings to their build defaults).
        The mouse saves and restarts, so the reply may never come."""
        try:
            self.l.xfer(pkt(self.t, 2, 0, 0x00, 0xC0, 0x01), rounds=2)
            return True
        except CfgRejected:
            raise
        except CfgError:
            return False                       # most likely already restarting

    def reset_profile(self, n):
        """One profile back to factory (DPI stages, polling, LOD, buttons, ...). Global settings stay."""
        self.l.xfer(pkt(self.t, 1, 0, 0x0D, n))

    def profile_count(self):
        return self.l.xfer(pkt(self.t, 1, 0, 0x86))[6]

    def active_profile(self):
        return self.l.xfer(pkt(self.t, 1, 0, 0x85))[6]

    @property
    def profile(self):
        if self._profile is None:
            self._profile = self.active_profile()
        return self._profile

    def sensor_model(self):
        return self.l.xfer(pkt(self.t, 1, 1, 0x8F))[6]

    def dpi_max(self):
        """The firmware rejects a max-DPI query (cmd 0x8C answers with an error and the panel
        never sends it).  The panel derives the limit from the sensor model instead:
        1 -> 26000, 2 -> 30000, otherwise the model table's 30000."""
        try:
            model = self.sensor_model()
        except CfgError:
            model = 0
        return {1: 26000, 2: 30000}.get(model, 30000)

    def _g(self, length, group, cmd):
        return self.l.xfer(pkt(self.t, length, group, cmd, self.profile))

    def polling(self):
        v = self._g(2, 1, 0x80)[7]
        return CODE_POLL.get(v)

    def lod_raw(self):
        return self._g(2, 1, 0x88)[7]

    def lod(self):
        v = self.lod_raw()
        return v if v < 128 else (v - 128) / 10

    def flag(self, name):
        return self._g(2, 1, BOOLS[name][1])[7] == 1

    def angle_tune(self):
        v = self._g(2, 1, 0x94)[7]
        return v - 256 if v > 30 else v

    def sleep_seconds(self):
        n = self._g(3, 0, 0x87)
        return (n[7] << 8) | n[8]

    def debounce(self):
        return self._g(2, 0, 0x88)[7]

    def active_stage(self):
        return self._g(2, 1, 0x82)[7]

    def stages(self):
        n = self.l.xfer(pkt(self.t, 10, 1, 0x81, self.profile, 6))
        cnt = n[7]
        out = []
        for i in range(cnt):
            o = 8 + 4 * i
            out.append(((n[o] << 8) | n[o + 1], (n[o + 2] << 8) | n[o + 3]))
        return out

    def current_dpi(self):
        """(active stage number, (x_dpi, y_dpi)) for the active profile."""
        st, act = self.stages(), self.active_stage()
        if not 1 <= act <= len(st):
            raise CfgError(f"active stage {act} is outside the {len(st)} stage(s) reported")
        return act, st[act - 1]

    # ---- writes (every caller re-reads and verifies)
    def _set(self, length, group, cmd, *payload):
        self.l.xfer(pkt(self.t, length, group, cmd, self.profile, *payload), strict=False)
        time.sleep(0.05)

    def set_polling(self, hz):
        self._set(2, 1, 0, POLL_CODE[hz])

    def set_lod(self, mm):
        code = int(mm) if mm >= 1 else (int(round(mm * 10)) | 128)
        self._set(2, 1, 8, code)

    def set_lod_raw(self, code):
        try:
            self._set(2, 1, 8, code & 0xFF)
        except CfgRejected:
            raise CfgRejected(f"the mouse rejected LOD code {code:#04x} (reply 0xA2). The firmware on "
                              "the mouse is not the current LOD/ABLOD build: stock v1.9 (and the first "
                              "LOD build) only accept 1, 2 and 0x87. Flash out/patched_ABLOD.hex "
                              "(or re-run `ko1 patch ABLOD ...`), then `ko1 fw verify` it.") from None

    # ---- sensor research (LOD-patched firmware v2; `sensor_value` alone also works on stock)
    def _research(self, length, *payload, what):
        try:
            self.l.xfer(pkt(self.t, length, 1, 8, self.profile, *payload), strict=False)
        except CfgRejected:
            raise CfgRejected(f"the mouse rejected the {what} packet (reply 0xA2): not a build with sensor register access "
                              "(every source build from 2026-12-02 on, or one with lod; in the patch family the LOD research build: "
                              "patched_ABLOD.hex / patched_LOD.hex, or a spec made with `ko1 lod spec`).") from None

    def poke(self, page, reg, value):
        """Write one sensor register (page:reg <- value). Not stored; a power cycle undoes it."""
        self._research(4, page, reg, value, what="poke")

    def peek_any(self, page, reg, wait=1.0):
        """Read any sensor register (page:reg) through the sensor thread (source builds with lod, 2026-11-28): the read, then its result."""
        self._research(5, page, reg, 0, 0, what="register read")
        t_end = time.monotonic() + wait
        while True:
            time.sleep(0.03)
            n = self.l.xfer(pkt(self.t, 10, 1, 0x96, 1, 0x50))
            if n[6] == 0x50 and n[7] == 1 and n[9] == page and n[10] == reg:
                return n[8]
            if n[6] != 0x50:
                raise CfgError("the mouse does not answer the register read: a source build (--from-source) from 2026-11-28 or later is needed for PAGE:REG")
            if time.monotonic() > t_end:
                raise CfgError("the sensor thread did not read the register (is the sensor up? move the mouse and try again)")

    def select_peek(self, reg):
        """Choose which page-0 sensor register GET 0x96 reports (0x07 = SQUAL, the stock one)."""
        self._research(3, reg, 0, what="peek-select")

    def sensor_value(self):
        """GET group 1 cmd 0x96: returns the value read on the PREVIOUS request and queues a new
        read (stock firmware: always SQUAL, reg 0x07)."""
        return self.l.xfer(pkt(self.t, 1, 1, 0x96, self.profile))[6]

    # ---- telemetry (ABLODSTATS firmware): GET 0x96 with length 2 reads 16-byte pages of counters
    def _stats_req(self, page, tries=3, command=False):
        want = 1 if page >= 0x80 or command else STATS_PAGE      # (commands answer with one byte; the click build's fine lead is a low code)
        for _ in range(tries):                 # over the radio a stale/odd reply can slip through once
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, page))
            if n[3] == want:
                return n
            time.sleep(0.05)
        if n[3] != want:
            raise CfgError("the mouse did not return telemetry: it is not running the ABLODSTATS build "
                           "(flash out/patched_ABLODSTATS.hex, made with `ko1 patch ABLODSTATS ...`).")
        return n

    def stats(self):
        """Counter snapshot as {name: value} (32-bit, wrapping)."""
        need = (len(STATS_FIELDS) * 4 + STATS_PAGE - 1) // STATS_PAGE      # 8 pages
        raw = b"".join(bytes(self._stats_req(p)[6:6 + STATS_PAGE]) for p in range(need))
        d = {k: int.from_bytes(raw[4 * i:4 * i + 4], "little") for i, k in enumerate(STATS_FIELDS)}
        if "enabled" in d:
            d["enabled"] &= 0xFF                # byte 124 only; 125..127 hold debounce settings in DB builds
        if "lock_rescue" in d:
            d["lock_rescue"] = (d["lock_rescue"] >> 16) & 0xFF   # byte 2 of the word; bytes 0-1 are lock state
        return d

    def stats_reset(self):
        """Zero the counters; the on/off switch is kept."""
        self._stats_req(0xFF)

    def lock_switch(self, on):
        """Sensor-read phase lock on/off (on after every power-up). Returns the new state."""
        return bool(self._stats_req(0xFC if on else 0xFB)[6])

    def lock_track(self, on=None):
        """Idle tracking: keep the read phase pinned to the radio slots while the mouse is still. The click build
        (ABLODLOCKDBTRACKCLICK[RX]) saves the setting with the other mouse settings (on in a fresh image); ABLODLOCKDBTRACK keeps
        it live only (off after power-up). on=None asks. Returns the state."""
        sw = self.lock_switches()
        if sw is not None:
            if on is not None and self._stats_req(0xF9 if on else 0xF8)[6] != int(bool(on)):
                raise CfgError("the mouse did not confirm the idle-tracking setting")
            return self.lock_switches()[0]
        try:
            r = self._stats_req(0xF7 if on is None else (0xF9 if on else 0xF8))[6]
        except CfgError:
            r = None
        if r not in (0, 1):
            raise CfgError("the mouse did not answer the idle-tracking command: it is not running ABLODLOCKDBTRACK")
        return bool(r)

    def abs_positions(self, on=None):
        """Absolute positions (ABLODLOCKDBTRACKCLICK[RX], saved with the other settings, on by default in a fresh settings block): the mouse sends running totals of dx and dy
        (header bit 3 set) and the receiver (RXABS) turns them into deltas, so a lost frame costs no counts. **Only turn it on after flashing
        patched_RXABS_RAD.hex to the receiver**: a stock receiver reads the totals as deltas. on=None asks. Returns the state."""
        if self.lock_switches() is None:
            raise CfgError("the mouse did not answer: it is not running ABLODLOCKDBTRACKCLICK")
        if on is not None and self._stats_req(0xEC if on else 0xED, command=True)[6] != int(bool(on)):
            raise CfgError("the mouse did not confirm the absolute-position setting")
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xFA))
        if n[3] != 3 or not n[8] & 0x20:
            raise CfgError("the mouse did not answer the status query")
        return bool(n[8] & 0x40)

    def motion_path(self, direct=None):
        """The motion callback's path (click builds with the path setting, saved with the other settings, `thread` by default): "thread" = stock, the read-timer interrupt
        gives a semaphore and a thread runs the callback; "direct" = the interrupt runs the callback itself (wireless only; wired mode keeps the thread). Measured with the
        LAT build: the read-to-callback time falls from a mean of 65 us with a long tail to 46 us. direct=None asks. Returns "thread" or "direct"."""
        if self.lock_switches() is None:
            raise CfgError("the mouse did not answer: it is not running ABLODLOCKDBTRACKCLICK")
        if direct is not None and self._stats_req(0xE9 if direct else 0xE8, command=True)[6] != int(bool(direct)):
            raise CfgError("the mouse did not confirm the path setting: it is not running a build that has it (flash the current patched_ABLODLOCKDBTRACKCLICK[RX].hex)")
        r = self._stats_req(0xE7, command=True)[6]
        if r not in (0, 1):
            raise CfgError("the mouse did not answer the path query: it is not running a build that has the path setting")
        return "direct" if r else "thread"

    def set_down_smoothing(self, reduced=None):
        """Set-down smoothing (ABLODLOCKDBTRACKCLICK[RX], saved, reduced by default in a fresh settings block): "reduced" makes the 2 kHz and up sensor scripts write 0x02 instead of
        0x90 to sensor page 0x0C reg 0x4D, the shorter set-down window the 1 kHz script already uses. The new value is also written to the running
        sensor (the scripts only run again on a mode or DPI change). reduced=None asks. Returns the state."""
        if self.lock_switches() is None:
            raise CfgError("the mouse did not answer: it is not running ABLODLOCKDBTRACKCLICK")
        if reduced is not None:
            if self._stats_req(0xEB if reduced else 0xEA, command=True)[6] != int(bool(reduced)):
                raise CfgError("the mouse did not confirm the set-down smoothing setting")
            if (self.polling() or 0) >= 2000:                  # (1 kHz and below: the script already writes 0x02, whatever the setting)
                self.poke(0x0C, 0x4D, 0x02 if reduced else 0x90)
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xFA))
        if n[3] != 3 or not n[8] & 0x20:
            raise CfgError("the mouse did not answer the status query")
        return bool(n[8] & 0x80)

    def sync_counters(self, reset=False):
        """The dongle's slot-grid correction frames (`0xAA` in the ACK) as the mouse received them (diagnostic build ABLODLOCKDBTRACKCLICKSYNC[RX]): {total, c40, c50, big, other, last}
        (16-bit, wrapping; `big` is a byte of 100 or more, the stock 200 - d corrections). reset=True zeroes the counters first."""
        def one(k):
            for _ in range(4):                 # over the radio a stale/odd reply can slip through (as with the other requests)
                n = self.l.xfer(pkt(self.t, 4, 1, 0x96, self.profile, k, 0, 0))
                if n[3] == 3 and n[8] == k:
                    return n[6] | n[7] << 8
                time.sleep(0.05)
            raise CfgError("the mouse did not return the sync counters. Either it is not running a build that has them (the diagnostic build ABLODLOCKDBTRACKCLICKSYNC[RX]; the "
                           "main click build does not count), or it has gone to sleep or low-rate idle: move it and retry.")
        if reset:
            one(6)
        return dict(zip(SYNC_FIELDS, (one(k) for k in range(6))))

    def chan_counters(self, reset=False):
        """Per-channel counters of the diagnostic build ABLODLOCKDBTRACKCLICKCHAN[RX]: {ack: [5], miss: [5], table: [5 channel values], freq: low byte of the radio's
        FREQUENCY register}. ack / miss count slots (16-bit, wrapping) against the position 0..4 in the hop table the dongle gave the mouse; a channel value is MHz above 2400.
        reset=True zeroes the counters first."""
        def one(k):
            for _ in range(4):
                n = self.l.xfer(pkt(self.t, 4, 1, 0x96, self.profile, k, 0, 0))
                if n[3] == 3 and n[8] == k:
                    return n[6] | n[7] << 8
                time.sleep(0.05)
            raise CfgError("the mouse did not return the channel counters. Either it is not running a build that has them (the diagnostic build ABLODLOCKDBTRACKCLICKCHAN[RX]; "
                           "the main click build does not count), or it has gone to sleep or low-rate idle: move it and retry.")
        if reset:
            one(13)
        v = [one(k) for k in range(13)]
        return {"ack": v[:5], "miss": v[5:10], "table": [v[10] & 0xFF, v[10] >> 8, v[11] & 0xFF, v[11] >> 8, v[12] & 0xFF], "freq": v[12] >> 8}

    def sens_counters(self, reset=False):
        """The sensor trace counters of the diagnostic build ABLODLOCKDBTRACKCLICKSENS[RX]: the 104 bytes at STATS + 16, read as 52 u16 (one HID request each). reset=True zeroes them first."""
        def one(k):
            for _ in range(4):
                n = self.l.xfer(pkt(self.t, 4, 1, 0x96, self.profile, k, 0, 0))
                if n[3] == 3 and n[8] == k:
                    return n[6] | n[7] << 8
                time.sleep(0.05)
            raise CfgError("the mouse did not return the sensor counters. Either it is not running the diagnostic build ABLODLOCKDBTRACKCLICKSENS[RX] "
                           "(`ko1 install mouse --build sens`), or it has gone to sleep: move it and retry.")
        if reset:
            one(0xFE)
        words = [one(k) for k in range(52)]
        # the 52 reads take seconds: if the mouse lifted or landed meanwhile the totals and the event times do not belong together; the two event counters read again tell
        self.sens_torn = (one(10), one(11)) != (words[10], words[11])
        return struct.pack("<52H", *words)

    def _lat(self, k):
        for _ in range(4):                 # over the radio a stale/odd reply can slip through
            n = self.l.xfer(pkt(self.t, 5, 1, 0x96, self.profile, k, 0, 0, 0))
            if n[3] == 3 and n[8] == k:
                return n[6] | n[7] << 8
            time.sleep(0.05)
        raise CfgError("the mouse did not return the latency log. Either it is not running the diagnostic build ABLODLOCKDBTRACKCLICKLAT[RX], "
                       "or it has gone to sleep or low-rate idle: move it and retry.")

    def lat_hist(self, reset=False):
        """The read-to-queue latency histograms of the diagnostic build ABLODLOCKDBTRACKCLICKLAT[RX]: {A, B, C, T: [12 counts of 10 us, the last >= 110 us]}.
        A = the SPI read and decode in the read-timer interrupt, B = the semaphore to the motion callback (the thread hop), C = the callback's own work, T = all of it.
        reset=True zeroes them first."""
        if reset:
            self._lat(48)
        v = [self._lat(k) for k in range(48)]
        return {name: v[12 * i:12 * i + 12] for i, name in enumerate("ABCT")}

    def lat_path(self, path=None):
        """The motion callback's path (diagnostic build only, RAM only, `thread` after every power-up): "thread" = stock (the semaphore wakes the thread), "direct" =
        the decode step in the read-timer interrupt calls the callback itself (wireless only). path=None asks. Returns the path now."""
        if path is not None:
            self._lat(51 if path == "direct" else 50)
        return "direct" if self._lat(49) == 1 else "thread"

    def click_mode(self, button="both", mode=None):
        """Two-contact click mode of the left and right button (ABLODLOCKDBTRACKCLICK[RX]): "stock" (the firmware's own click, taken
        when the leaf reaches the bottom contact plus its debounce), "fast" (when the leaf leaves the top contact) or "safe" (when the
        leaf has left the top contact and reached the bottom one; released when it is back on top and off the bottom). Saved with the
        other mouse settings. `button` is "left", "right" or "both". mode=None asks. Returns (left mode, right mode) as names."""
        sw = self.lock_switches()
        if sw is None:
            raise CfgError("the mouse did not answer the click-mode command: it is not running ABLODLOCKDBTRACKCLICK")
        if mode is not None:
            want = CLICK_MODES.index(mode)
            base = {"left": 0xE0, "right": 0xE4, "both": 0xF0}[button]
            if self._stats_req(base + want)[6] != want:
                raise CfgError("the mouse did not confirm the click mode")
            sw = self.lock_switches()
        return CLICK_MODES[sw[1]], CLICK_MODES[sw[2]]

    def click_reset(self):
        """Back to the click build's defaults (saved): lead 80 us, idle tracking on, stock clicks, reduced set-down smoothing, direct motion path, absolute positions on."""
        if self.lock_switches() is None:
            raise CfgError("the mouse did not answer: it is not running ABLODLOCKDBTRACKCLICK")
        if self._stats_req(0xEF)[6] != 1:
            raise CfgError("the mouse did not confirm the reset")

    # ---- radio-slot logger (ABLODLOCKDBRADIOLOG, a diagnostic build)
    def _rl_req(self, code, want, tries=3):
        n = None
        for _ in range(tries):
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, code))
            if n[3] == want:
                return n
            time.sleep(0.05)
        raise CfgError("the mouse did not answer the radio-logger command: it is not running ABLODLOCKDBRADIOLOG "
                       "(`ko1 patch ABLODLOCKDBRADIOLOG ...`)")

    def radiolog_start(self):
        """Clear the block and start logging the slot grid (the phase lock stays out of the way while it runs)."""
        if self._rl_req(0xD0, 1)[6] != 1:
            raise CfgError("the radio logger did not start")

    def radiolog_stop(self):
        self._rl_req(0xD1, 1)

    def radiolog_read(self):
        """The logger block (RL_BYTES bytes), read three at a time with the same single-try / two-reads-agree rule as pinlog_read."""
        last = None
        for _ in range(8):
            try:
                self._rl_req(0xD6, 1, tries=1)
                out = bytearray()
                while len(out) < RL_BYTES:
                    out += bytes(self._rl_req(0xD5, 3, tries=1)[6:9])
            except CfgError:
                continue
            out = bytes(out[:RL_BYTES])
            if out == last:
                return out
            last = out
        raise CfgError("the radio log could not be read consistently (the link keeps dropping replies); try again, or use the USB cable")

    # ---- dongle timing log (receiver build RXTIMELOG, out/rx_timelog_patch.py): target 0, group 6, cmds 0x60..0x64, answered by the receiver itself; the mouse is not involved
    def _tl_req(self, cmd, *args):
        try:
            return self.l.xfer(pkt(0, max(1, len(args)), 6, cmd, *args), rounds=3, poll=5)
        except CfgError:
            raise CfgError("the receiver did not answer the timing-log command: it is not running RXTIMELOG (`ko1 patch RXTIMELOG ...`), or the log was read past its end") from None

    # ---- the stock servo at 4 kHz (receiver build RXSERVO, out/rx_servo_patch.py): target 0, group 6, cmds 0x68, 0x69
    def _rs_req(self, cmd, *args):
        try:
            return self.l.xfer(pkt(0, max(1, len(args)), 6, cmd, *args), rounds=3, poll=5)
        except CfgError:
            raise CfgError("the receiver did not answer: it is not running RXSERVO (`ko1 patch RXSERVO ...`)") from None

    def rxservo_set(self, on, shift=0):
        """shift in us, band later (+) or earlier (-), -60..60. Held in the timer: lost at power-off, then the build's default applies (on in RXSERVO, off in RXSERVOOFF).
        (2026-11-28, dongle trace with the arm point, 4 kHz: +30 took 30 us off every report and the missed polls fell 3.4 -> 1.4 %; the old -30..30 cliff
        was the older chain's)"""
        if not -60 <= shift <= 60:
            raise CfgError("shift is limited to -60..60 us")
        self._rs_req(0x68, 1 if on else 0, shift % 250)

    def usbdirect(self, off=None, arrival=None, probe=None, clear_polls=False):
        """plan/30 (dongle --usb-direct): group 6 cmd 0x7C -> the state and counters; off: the arm's offset after the SOF, 20..122 us (until power-off)."""
        try:
            q = pkt(0, 2, 6, 0x7C, 5, 0) if clear_polls else pkt(0, 2, 6, 0x7C, 4, int(probe)) if probe is not None else pkt(0, 2, 6, 0x7C, 2, int(arrival)) if arrival is not None else pkt(0, 2, 6, 0x7C, 1 if off else 0, off or 0)
            n = self.l.xfer(q, rounds=3, poll=5)
        except CfgError:
            raise CfgError("the receiver did not answer: not a source dongle with --usb-direct") from None
        if n[6] != 0x55:
            raise CfgError("the receiver did not answer: not a source dongle with --usb-direct")
        w = lambda k: struct.unpack_from("<I", n, 11 + 4 * k)[0]
        return {"endpoint": n[7], "on": bool(n[8]), "arm_offset_us": n[9], "busy": bool(n[10] & 1), "arm_on_arrival": bool(n[10] & 2), "sofs": w(0), "armed": w(1), "collected": w(2),
                "skipped (still on the bus)": w(3), "merged (queue full)": w(4), "lost (disabled, not sent)": w(5), "zephyr writes refused": w(6), "arms without a SOF": w(7),
                "poll probe": {"polls": w(8), "us after the SOF capture": {"min": round((w(10) & 0xFFFF) / 16, 2), "mean": round(w(9) / w(8) / 16, 2),
                               "max": round((w(10) >> 16) / 16, 2)} if w(8) else None},
                "host polls (empty endpoint, per microframe)": {"microframes": w(11), "without a poll": w(12) & 0xFFFFFF,
                    "polled_%": round(100 * (1 - (w(12) & 0xFFFFFF) / w(11)), 3) if w(11) else None, "longest run without a poll": n[63],
                    "runs of 2 or more": w(12) >> 24}}

    def pll(self, target=None, on=None):
        """plan/31 (mouse and dongle --pll): group 6 cmd 0x7D -> the loop's state; target: the frame's CRCOK in us after the SOF (0 = the default);
        on: the loop on / off for this link (off: stock's servo). The error extremes are since the last read."""
        q = pkt(0, 2, 6, 0x7D, 1, target) if target is not None else pkt(0, 2, 6, 0x7D, 2, int(on)) if on is not None else pkt(0, 2, 6, 0x7D, 0, 0)
        try:
            n = self.l.xfer(q, rounds=3, poll=5)
        except CfgError:
            raise CfgError("the receiver did not answer: not a source dongle with --pll") from None
        if n[6] != 0x50:
            raise CfgError("the receiver did not answer: not a source dongle with --pll")
        w = lambda k: struct.unpack_from("<i", n, 11 + 4 * k)[0]
        us = lambda v: round(v / 16, 2)
        host = w(9) / (w(12) * 2000) * 1e6 if w(12) > 0 else None   # (SOFs ~1 s apart, the microframes between them counted by the controller: the host's clock against the dongle's)
        mouse = w(10) / (w(11) * 2000) * 1e6 if w(11) > 0 else None   # (frame intervals without a step in them: the mouse's slot clock against the dongle's)
        return {"mouse capable": bool(n[7]), "on": bool(n[8]), "target_us": n[9], "locked": bool(n[10] & 1), "grid valid": bool(n[10] & 2),
                "error_us": {"last": us(w(6)), "min": us(w(7)) if w(7) != 0x7FFFFFFF else None, "max": us(w(8)) if w(8) != -0x7FFFFFFF else None},
                "steps": w(3), "frames": w(2), "frames not used (far off)": w(5), "re-locks (after a pause or a jump)": w(4), "sofs": w(0), "sofs not used": w(1),
                "clocks_ppm (since the last read)": {"host SOF vs dongle": round(host, 1) if host is not None else None, "microframes measured": w(12),
                                                     "mouse slot vs dongle": round(mouse, 1) if mouse is not None else None, "slots measured": w(11),
                                                     "mouse vs host": round(mouse - host, 1) if mouse is not None and host is not None else None}}

    def pll_poll(self, auto=None):
        """plan/40: the set point's measures (group 6 cmd 0x7D op 3): the edge (the latest arm in a microframe that still makes the host's next
        poll, from empty probe reports armed while the mouse is idle), R1 (the frame's CRCOK -> its arm), misses in use, the penalty, the
        derived target; the probe bins (op 4). auto: the derived target on / off (op 5)."""
        try:
            n = self.l.xfer(pkt(0, 2, 6, 0x7D, 5, int(auto)) if auto is not None else pkt(0, 2, 6, 0x7D, 3, 0), rounds=3, poll=5)
        except CfgError:
            raise CfgError("the receiver did not answer: not a source dongle with --pll") from None
        if n[6] != 0x51:
            raise CfgError("the receiver did not answer the set point's measures: a receiver build from before plan/40")
        w = lambda k: struct.unpack_from("<i", n, 8 + 4 * k)[0]
        us = lambda v: round(v / 16, 2)
        cnt = [[0] * 64 for _ in range(3)]
        for d in range(3):
            for half in range(2):
                h = self.l.xfer(pkt(0, 2, 6, 0x7D, 4, 2 * d + half), rounds=3, poll=5)
                for j in range(32): cnt[d][32 * half + j] = h[8 + j]
        bins = {f"{2 * b}-{2 * b + 2}": f"{cnt[0][b]}/{cnt[1][b]}/{cnt[2][b]}" for b in range(63) if cnt[0][b] + cnt[1][b] + cnt[2][b]}
        r1n = w(5)
        return {"derived target": "off (--auto off)" if n[7] else "on", "target in use_us": us(w(12)), "derived_us": us(w(11)) if w(11) else None,
                "edge_us (the best arm phase after the SOF)": us(w(0)) if w(0) else None,
                "probes": {"judged": w(1), "dropped": w(2), "scheduled": w(3)},
                "R1_us (CRCOK -> arm)": {"15/16 quantile": us(w(4) / 256), "mean": us(w(6) / r1n) if r1n else None, "min": us(w(7) & 0xFFFF) if r1n else None,
                                         "max": us((w(7) >> 16) & 0xFFFF) if r1n else None, "n": r1n},
                "reports judged": w(8), "missed a poll": w(9), "penalty_us": us(w(10)),
                "slot clock trim (plan/40 A)": {"ppm": struct.unpack_from("b", n, 60)[0] / 4, "updates": n[61], "mouse capability": {1: "0xC5", 2: "0xC6 (slot16)", 3: "0xC7 (slot16 + trim)"}.get(n[62], n[62]), "to send": bool(n[63])},
                "probe bins (arm us after the SOF: taken in 0 / 1 / 2+ microframes)": bins}

    def rxservo_status(self):
        n = self._rs_req(0x69)
        return {"on": bool(n[6] & 1), "shift": n[7] - 250 if n[7] > 125 else n[7], "sof_state": n[8], "rate_code": n[9], "pending": n[10]}

    def rxservo_fine(self, setpoint, adaptive=False, measure=False):
        """The fine servo's set point in d units, 15..50, or 0 for off (receiver build RXFINE). Held in the timer: lost at power-off. `rxservo_set` also turns it off.
        adaptive (v9): the dongle then moves the set point itself, 1 us at a time, toward 125 + poll position - processing p99.9 - 8 us, within 15..50 (4 kHz) / 15..40 (8 kHz); `setpoint` is where it starts."""
        if setpoint and not 15 <= setpoint <= 50:
            raise CfgError("the set point is limited to 15..50 (d units): lower does not hold, and higher is too near the miss cliff, README_rxfine.md")
        try:
            self.l.xfer(pkt(0, 1, 6, 0x6A, setpoint, int(bool(adaptive)), int(bool(measure))), rounds=3, poll=5)
        except CfgError:
            raise CfgError("the receiver refused: it is not running RXFINE (`ko1 install dongle --dongle-features=+fine`), or the servo has a shift (`ko1 cfg rxservo on`, then set this)") from None

    def rxservo_fine_status(self):
        """v8 status (out/rx_fine_patch.py): the estimator's RAM block as the dongle holds it, plus the link-up count, the radio channel and stock's correction byte and pending flag."""
        try:
            n = self.l.xfer(pkt(0, 1, 6, 0x6B), rounds=3, poll=5)
        except CfgError:
            raise CfgError("the receiver did not answer: it is not running RXFINE (`ko1 install dongle --dongle-features=+fine`)") from None
        (magic, phi, shadow, acc, state, run, jump, last_d, last_e, n_rej, n_sof, n_corr, n_jump, n_move, n_bypass, _) = struct.unpack("<IHHiBBBBhHHHHHHH", bytes(n[8:40]))
        return {"setpoint": n[6], "magic_ok": bool(n[7]), "state": {1: "acquiring", 2: "locked", 3: "stretch in flight"}.get(state, f"? {state}"),
                "phi_us": round(phi / 256, 2), "shadow_us": round(shadow / 256, 2), "run": run, "integrator": acc, "last_d": last_d, "last_error_us": round(last_e / 256, 2), "jump_byte": jump,
                "rejected": n_rej, "sof_unusable": n_sof, "corrections": n_corr, "jumps": n_jump, "moves": n_move, "evaluations": n_bypass,       # 16-bit counters, wrapping
                "link_ups": n[40] & 3, "channel": n[41], "last_byte": n[42], "pending": n[43], "switched_off": bool(n[44] & 1), **self._fine_stages()}       # switched_off: `fine off` since power-up, so the on-by-default setup will not come back until a replug

    def _fine_stages(self):
        """v9 (cmd 0x6C): the stage measurement. Processing = the frame's evaluation to the mouse's endpoint armed (p99.9 tracked, histogram); poll = where the host takes it after the SOF (median).
        Empty on an older dongle (it does not answer 0x6C)."""
        try:
            n = self.l.xfer(pkt(0, 1, 6, 0x6C), rounds=3, poll=5)
        except CfgError:
            return {}
        pq, cq, ad, tgt, n_arm, n_coll, n_big, upd, meas, _, *hist = struct.unpack("<IiBBHHHHBB6H", bytes(n[8:40]))
        return {"adaptive": bool(ad), "measure": bool(meas or ad), "target": tgt, "processing_p999_us": round(pq / 65536, 2), "poll_us": round(cq / 65536, 2), "reports": n_arm, "collects": n_coll, "waited_behind": n_big,
                "processing_hist": dict(zip(("<30", "30-40", "40-50", "50-60", "60-80", ">=80"), hist))}

    def rxlog_start(self, mask=None, div=1):
        """Clear the block and log; the log stops by itself when the block is full. Run `rxlog_probe` first: the block's RAM is not proven free."""
        self._tl_req(0x60, TL_MASK if mask is None else mask, div)

    def rxlog_stop(self):
        self._tl_req(0x61)

    def rxlog_status(self):
        n = self._tl_req(0x62)
        return {"records": struct.unpack_from("<I", bytes(n[6:10]))[0], "mask": n[10], "div": n[11], "free_timer": n[12], "running": n[13] == 0, "sof_state": n[14], "rate_code": n[15]}

    def rxlog_probe(self):
        n = self._tl_req(0x64)
        return struct.unpack_from("<II", bytes(n[6:14]))

    def rxlog_read(self, count):
        """Words of the log, in order; 14 per request."""
        out = []
        for i in range(0, count, TL_PER_READ):
            at = min(i, TL_RECORDS - TL_PER_READ)
            n = self._tl_req(0x63, at & 0xFF, at >> 8)
            out += list(struct.unpack_from(f"<{TL_PER_READ}I", bytes(n[8:8 + 4 * TL_PER_READ])))[i - at:]
        return out[:count]

    # ---- button-pin logger (ABLODLOCKDBPINLOG, a diagnostic build)
    def _pl_req(self, code, want, tries=3):
        n = None
        for _ in range(tries):
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, code))
            if n[3] == want:
                return n
            time.sleep(0.05)
        raise CfgError("the mouse did not answer the pin-logger command: it is not running ABLODLOCKDBPINLOG "
                       "(`ko1 patch ABLODLOCKDBPINLOG ...`)")

    def pinlog_start(self):
        """Clear the ring and start logging changes of the 12 button-record pins."""
        if self._pl_req(0xD0, 1)[6] != 1:
            raise CfgError("the pin logger did not start")

    def pinlog_stop(self):
        self._pl_req(0xD1, 1)

    def pinlog_read(self):
        """The control bytes and the ring (PL_BYTES bytes), read three at a time. A request that is repeated after a lost reply
        would move the firmware's read pointer twice and shift every byte after it, so each request is tried once and the whole read
        starts again on a failure; two reads in a row must agree."""
        last = None
        for _ in range(8):
            try:
                self._pl_req(0xD6, 1, tries=1)
                out = bytearray()
                while len(out) < PL_BYTES:
                    out += bytes(self._pl_req(0xD5, 3, tries=1)[6:9])
            except CfgError:
                continue
            out = bytes(out[:PL_BYTES])
            if out == last:
                return out
            last = out
        raise CfgError("the pin log could not be read consistently (the link keeps dropping replies); try again, or use the USB cable")

    def pinlog_dump_cfg(self):
        """Stop logging and read the PIN_CNF word of each of the 12 pins: {pin name: value}."""
        self._pl_req(0xD2, 1)
        raw = self.pinlog_read()
        cfg = {PL_NAMES[i]: int.from_bytes(raw[PL_RING_AT + 4 * i:PL_RING_AT + 4 * i + 4], "little") for i in range(len(PL_NAMES))}
        return cfg

    # ---- pin scan (ABLODLOCKDBPINSCAN, a diagnostic build)
    def _ps_req(self, code, want, tries=3):
        n = None
        for _ in range(tries):
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, code))
            if n[3] == want:
                return n
            time.sleep(0.05)
        raise CfgError("the mouse did not answer the pin-scan command: it is not running ABLODLOCKDBPINSCAN "
                       "(`ko1 install mouse --build pinscan`)")

    def pinscan_start(self, mode=1):
        """Restore what an earlier scan touched, clear the counters and start. mode 0: read only; 1: also connect the input buffer of every
        untouched pin (PIN_CNF at its reset value) while scanning; 2: the same with the pull-up on. Returns the number of pins it connected.
        A repeated start is harmless (it restores first), so the request may be retried."""
        n = self._ps_req({0: 0xD7, 1: 0xD3, 2: 0xD4}[mode], 1)[6]
        blk = self.pinscan_read(PS_CNT, PS_STABLE)          # (while counting, only the control bytes and the connected masks hold still)
        touched = len(pinscan_connected(blk))
        if blk[0] != 1 or blk[1] != mode or touched != n:
            raise CfgError("the pin scan did not start as asked: the mouse is probably not running ABLODLOCKDBPINSCAN "
                           "(`ko1 install mouse --build pinscan`)")
        return n

    def pinscan_stop(self):
        """Stop counting and put every pin the scan connected back to its reset configuration (the counts stay readable)."""
        self._ps_req(0xD1, 1)

    def pinscan_read(self, nbytes=None, stable=None):
        """The first `nbytes` of the scan's block, read three at a time with the same single-try / two-reads-agree rule as pinlog_read. While the
        scan is counting, the tick count, the levels and the counters move between two reads: pass `stable` (the byte indices that must
        agree) to read the parts that hold still."""
        nbytes = nbytes or PS_BYTES
        last = None
        for _ in range(8):
            try:
                self._ps_req(0xD6, 1, tries=1)
                out = bytearray()
                while len(out) < nbytes:
                    out += bytes(self._ps_req(0xD5, 3, tries=1)[6:9])
            except CfgError:
                continue
            out = bytes(out[:nbytes])
            if last is not None and all(out[i] == last[i] for i in (stable if stable is not None else range(nbytes))):
                return out
            last = out
        raise CfgError("the pin scan could not be read consistently (the link keeps dropping replies); try again, or use the USB cable")

    def lock_persistence(self):
        """How long lock settings last on this build: DB builds without stats save them."""
        try:
            self._db_req(0xC8, tries=1)
        except CfgError:
            return "back to on / 80 us after power-up"
        if self.lock_switches() is not None:                 # (the click build has no stats pages: code 0 would set the lead)
            return "saved on the mouse"
        try:
            self._stats_req(0, tries=1)
        except CfgError:
            return "saved on the mouse"
        return "back to on / 80 us after power-up: the stats build keeps the lock live only"

    def lock_status(self):
        """(on, lead_us) from the ABLODLOCK / ABLODSTATS firmware."""
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xFA))
        if n[3] != 3:
            raise CfgError("the mouse did not answer the lock query: it is not running ABLODLOCK or ABLODSTATS")
        return bool(n[6]), n[7] | (n[8] << 8 if not n[8] & 0x20 else 0)       # (byte 8 holds the switches in the click build)

    def plock_counters(self):
        """The lean phase lock's counters (ABLODSDSPLOCK[PATH]): {corrections, faults, parity} (16-bit corrections / parity retries, 8-bit faults, wrapping; zero at power-up).
        corrections: timer clears that moved the read phase; parity: full paths that met the slot end R/2 away and retried at the next one; faults: captures that never landed or counts past the period."""
        a = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xF5))
        b = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xF4))
        if a[3] != 3 or b[3] != 3:
            raise CfgError("the mouse did not answer the lean-lock counter query: it is not running a build with the plock module")
        out = {"corrections": a[7] | a[8] << 8, "faults": a[6], "parity": b[7] | b[8] << 8}
        c = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xF2))
        if c[3] == 3:                                      # builds with the self-calibration: the learned offset and the outlier filter
            s8 = lambda v: v - 256 if v > 127 else v
            out.update({"expected": s8(b[6]), "outlier_pending": s8(c[6]), "outliers_skipped": c[7] | c[8] << 8})
        return out

    PLOCK_MODES = {0x52: ("entry", "after"), 0x53: ("entry", "measure", "learn"), 0x54: ("entry", "measure")}   # by the query's marker: switch, diagnostic, frequency-lock builds

    def plock_ref(self, value=None):
        """The lean lock's mode (builds after 2026-11-05), live, not saved, 'entry' at power-up. Diagnostic builds: 'entry' (measured at interrupt entry,
        offset from the clear capture), 'measure' (check and log, never clear), 'learn' (the first check after a clear sets the offset). The first switch
        build had 'entry' / 'after' instead. value sets it first. Returns the current one."""
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xEF))
        if n[3] != 3 or n[7] not in self.PLOCK_MODES:
            raise CfgError("the mouse did not answer the mode query: it is not running a plock build with the switch (rebuild after 2026-11-05)")
        modes = self.PLOCK_MODES[n[7]]
        if value is not None:
            if value not in modes:
                raise CfgError(f"this build's modes are {', '.join(modes)}")
            self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, (0xF1, 0xF0, 0xEE)[modes.index(value)]))     # (0xEE: learn, diagnostic build only)
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xEF))
        return modes[n[6]] if n[6] < len(modes) else f"unknown ({n[6]})"

    def plock_trim(self):
        """The frequency lock's period trim (builds with marker 'T'): ticks of 1/16 us per read period (signed, fractional), or None on other builds."""
        q = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xEF))
        if q[3] != 3 or q[7] != 0x54:
            return None
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xED))
        return struct.unpack("<h", bytes(n[7:9]))[0] / 256

    def plock_clock(self, value=None):
        """The read timer's 16 MHz source (frequency-lock builds after 2026-11-05): 'xtal' asks the fll16m driver for 30 ppm (bypass from HFXO, which then
        stays on), 'fll' gives it back (open loop, the stock state). Live, not saved. Returns {state: 'xtal' | 'fll' | 'refused (err)', done: bool, result}."""
        if value is not None:
            self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, {"xtal": 0xEB, "fll": 0xEA}[value]))
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xEC))
        if n[3] != 3:
            raise CfgError("the mouse did not answer the clock query: it is not running a plock build with the clock command (rebuild after 2026-11-05)")
        st = n[6] - 256 if n[6] > 127 else n[6]
        return {"state": "xtal" if st == 1 else "fll" if st == 0 else f"refused ({st})", "done": st != 1 or (n[7] & 3) == 0,
                "result": n[8] - 256 if n[8] > 127 else n[8]}

    RLOCK_FIELDS = (("locked", 0, 1), ("off", 1, 1), ("lead_set", 2, 2), ("period", 4, 2), ("slot", 6, 2), ("build_at", 8, 2), ("neg_room", 10, 2), ("blank", 12, 1),
                    ("hold_run", 13, 1), ("corr_run", 14, 1), ("ticks_per_ms", 15, 1), ("corrections", 16, 2), ("holdovers", 18, 2), ("faults", 20, 2), ("handovers", 22, 2),
                    ("last_correction", 24, 2), ("poll", 26, 1), ("armed", 27, 1), ("late", 28, 2), ("max_entry", 30, 2))

    def rlock_status(self):
        """The rlock module's status block (out/rlock_patch.py, STATS + 148..179): state, the timing in effect and the 16-bit counters (wrapping).
        corrections: periods lengthened or shortened by a measured grid move (about the dongle's stretch rate); holdovers: reads with no frame-build
        capture since the read before; faults: hand-backs to the stock timer (8 holdovers in a row, a rate change, 32 corrections in a row);
        handovers: times the read moved onto TIMER021; late: reads whose handler started at or after their frame build (entry delay >= lead: the
        read missed that build); max_entry: the largest entry delay since power-up, us. Builds before 2026-11-13 evening return plock's bytes (0)
        for the last two."""
        raw = b""
        for code in (0xDE, 0xDF):
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, code))
            if n[3] != 16:
                raise CfgError("the mouse did not answer the rlock status query: it is not running a build with the rlock module")
            raw += bytes(n[6:22])
        d = {k: int.from_bytes(raw[o:o + sz], "little") for k, o, sz in self.RLOCK_FIELDS}
        d["last_correction"] -= 65536 if d["last_correction"] > 32767 else 0
        d["lead"] = 2 * d["build_at"] if d["locked"] else d["lead_set"] or None        # (unlocked with no live lead: the build's rlock.lead)
        return d

    def motion_edge(self, code):
        """The motion-edge detector's commands through rlock's GET 0x96 handler (out/modbuild.py MotionEdge, out/rlock_patch.py ME_*): 0xD0..0xD4 the
        80-byte block in 16-byte chunks, 0xD8 start a snapshot, 0xD9 stop. -> the reply bytes. A build without the module answers a chunk with the
        stock 1-byte reply, which is refused here."""
        want = 16 if 0xD0 <= code <= 0xD7 else 1
        for _ in range(4):                                 # (a reply of another 0x96 request, e.g. a panel polling SQUAL, can arrive instead: ask again)
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, code))
            if n[3] == want:
                break
            time.sleep(0.03)
        if n[3] != want:
            raise CfgError(f"the mouse did not answer the motion-edge command {code:#x} (reply length {n[3]}, want {want}; bytes {bytes(n[3:12]).hex(' ')}): "
                           "it is not running a build with the motion-edge module (`--mouse-features=...,rlock,path,eager-wake,motion-edge`; the "
                           "built file's name contains MEDG). If it is, close any other program talking to the mouse (the web panel, the vendor app) and try again")
        return bytes(n[6:6 + want])

    def motion_diag(self):
        """The detector's diagnostics (builds from 2026-11-14 evening: None before): GPIOTE interrupts through eager-wake's wrapper, reads (mode on) that
        saw the MOTION pin low / high (u16, wrapping), and the live registers: eager-wake's channel (0 none yet, 0xFF none free, else ch + 1), its idle
        count, the MOTION level now, the layout marker, INTENSET (this core's group), the channel's CONFIG and EVENTS_IN."""
        try:
            d, r = self.motion_edge(0xD5), self.motion_edge(0xD7)
        except CfgError:
            return None
        if r[3] not in (0x91, 0x92):
            return None
        nv, plo, phi = struct.unpack_from("<HHH", d, 0)
        inten, cfg, evt = struct.unpack_from("<III", r, 4)
        out = {"gpiote_irqs": nv, "pin_low_reads": plo, "pin_high_reads": phi, "ch": r[0], "idle": r[1], "pin": r[2], "ver": r[3],
               "intenset": inten, "config": cfg, "event": evt}
        try:                                               # (builds from 2026-11-15: the NVIC state of IRQ 308 and VTOR)
            v = self.motion_edge(0xD6)
            iser, ispr, pend, ipr = struct.unpack_from("<IIII", v, 0)
            out.update(nvic_enabled=iser >> (308 % 32) & 1, nvic_pending=ispr >> (308 % 32) & 1, intpend=pend, prio=ipr & 0xFF)
        except CfgError:
            pass
        return out

    def motion_block(self):
        return b"".join(self.motion_edge(0xD0 + k) for k in range(5))

    def probe(self, op, addr, val=0):
        """The `probe` module's register peek / poke (out/modbuild.py Probe): op 0 read32, 1 write32 + read back, 2 write8 + read back, 3 two task
        triggers back to back (addr, val), 4 the TIMER021 interrupt count, 5 two captures back to back and both low halves. Peripheral and system
        control addresses only. Raises ko1_probe.ProbeLost when no reply comes (the mouse most likely reset on a refused access)."""
        import ko1_probe as kp
        self._ptag = getattr(self, "_ptag", 0) % 255 + 1
        req = pkt(self.t, 11, 1, 0x96, self.profile, op, *struct.pack("<II", addr & 0xFFFFFFFF, val & 0xFFFFFFFF), self._ptag)
        for _ in range(3):
            try:
                n = self.l.xfer(req)
            except CfgRejected:
                raise
            except CfgError as x:
                raise kp.ProbeLost(str(x)) from None
            if n[3] == 7 and n[6] == 0x50 and n[12] == self._ptag:
                if n[7] == 0xEE:
                    if op == 0 and addr >> 28 == 5 and not getattr(self, "_prefused", False):   # (a read the guard allows: a mixed-up reply; ask once more)
                        self._prefused = True
                        try:
                            return self.probe(op, addr, val)
                        finally:
                            self._prefused = False
                    raise kp.Refused(f"the probe refuses op {op} at {addr:#010x} (peripheral and system control addresses only)")
                return struct.unpack("<I", bytes(n[8:12]))[0]
            if n[3] == 1:
                raise CfgError("the mouse does not answer the probe: it is not running a build with the probe module (`--mouse-features=...,probe`)")
            time.sleep(0.05)                       # a stale reply (another tag): ask again
        raise kp.ProbeLost("no reply carried this request's tag")

    RULER_FIELDS = (("magic", 0, 4), ("rearms", 4, 2), ("age_rejects", 6, 2), ("samples", 8, 2), ("k16", 10, 2), ("age_min", 12, 2), ("age_max", 14, 2), ("age_last", 16, 2),
                    ("gap_max", 18, 2), ("long_gaps", 20, 2), ("gap_last_long", 22, 2))

    def rxruler_status(self):
        """The dongle's ruler (out/rx_ruler_patch.py, group 6 cmd 0x6E): armed (RADIO CRCOK routed to TIMER021), and its RAM block. samples: evaluations
        that used the hardware arrival; age: the evaluation's distance from the frame's CRCOK, us (min / max since power-up, last); k16: the tracked mean
        age (1/16 us) that the arrival is moved by, so d keeps v8's meaning; rearms: route set again (after power-up and link restarts); age_rejects:
        samples refused for an implausible age (a stale capture)."""
        n = self.l.xfer(pkt(0, 1, 6, 0x6E), rounds=3, poll=5)
        if n[6] != 0x52:
            raise CfgError("the dongle does not answer the ruler status: its radio core is not a build with `ruler` (`--dongle-features=+fine,+ruler`)")
        raw = bytes(n[8:36])                       # (older ruler builds: 20 bytes; the gap fields then read 0)
        d = {k: int.from_bytes(raw[o:o + sz], "little") for k, o, sz in self.RULER_FIELDS}
        d["armed"], d["ram_ok"] = bool(n[7]), d["magic"] == 0x524C5552
        return d

    COALESCE_FIELDS = (("magic", 0, 4), ("seen", 4, 4), ("merged", 8, 4), ("behind", 12, 4), ("edge", 16, 2), ("overflow", 18, 2), ("max_depth", 20, 1))

    def rxcoalesce_status(self):
        """The dongle's coalesce counters (out/rx_coalesce_patch.py, group 6 cmd 0x6F): seen = motion reports; behind = ones that arrived while a report
        was already queued or on the bus (stock would make them wait); merged = added into the newest queued report; edge / overflow = not merged
        because of a button edge (or another kind of entry) / a sum that would not fit; max_depth = the deepest HID ring since power-up (1 = only the
        report on the bus). Counters wrap (u32, u16)."""
        n = self.l.xfer(pkt(0, 1, 6, 0x6F), rounds=3, poll=5)
        if n[6] != 0x43:
            raise CfgError("the dongle does not answer the coalesce status: its radio core is not a build with `coalesce` (from 2026-11-14 on) "
                           "(`--dongle-features=...,+coalesce`)")
        raw = bytes(n[8:32])
        d = {k: int.from_bytes(raw[o:o + sz], "little") for k, o, sz in self.COALESCE_FIELDS}
        d["ram_ok"] = d["magic"] == 0x4C414F43
        return d

    def rxspaceprobe_call(self, idx):
        """Call the dongle's space-probe marker number idx (out/rx_space_probe.py, group 6 cmd 0x74) -> (index or 0xEE refused, value, marker count).
        Raises CfgError when the dongle does not answer the command (no rxspaceprobe in its radio core)."""
        n = self.l.xfer(pkt(0, 2, 6, 0x74, idx), rounds=3, poll=5)
        if n[6] != 0x53:
            raise CfgError("the dongle does not answer the space probe: its radio core is not a build with `rxspaceprobe` (`--dongle-features=...,+rxspaceprobe`)")
        return n[7], int.from_bytes(bytes(n[8:12]), "little"), n[12]

    def rxprobe(self, op, addr, val=0):
        """The dongle's register peek / poke (out/rx_probe_patch.py, dongle feature `rxprobe`): group 6 cmd 0x6D to the radio core, the mouse probe's ops
        0, 1, 2, 3, 5. Peripheral, system control and DWT addresses only. Raises ko1_probe.ProbeLost when no reply comes (the dongle most likely reset)."""
        import ko1_probe as kp
        self._rtag = getattr(self, "_rtag", 0) % 255 + 1
        req = pkt(0, 10, 6, 0x6D, op, *struct.pack("<II", addr & 0xFFFFFFFF, val & 0xFFFFFFFF), self._rtag)
        marked = untagged = 0
        for _ in range(3):
            try:
                n = self.l.xfer(req, rounds=3, poll=5)
            except CfgRejected:
                raise
            except CfgError as x:
                raise kp.ProbeLost(str(x)) from None
            if n[6] == 0x50:
                marked += 1
                if n[12] == self._rtag:
                    if n[7] == 0xEE:
                        raise kp.Refused(f"the dongle probe refuses op {op} at {addr:#010x} (peripheral, system control and DWT addresses only)")
                    return struct.unpack("<I", bytes(n[8:12]))[0]
                untagged += n[12] == 0
            time.sleep(0.05)                       # a stale reply (another tag): ask again
        if not marked:
            raise CfgError("the dongle does not answer the probe: its radio core is not a build with `rxprobe` (`--dongle-features=+rxprobe`)")
        if untagged == marked:
            raise CfgError("the dongle's probe answered without the tag: the request reached it shortened (the application core forwards fewer than 16 bytes)")
        raise kp.ProbeLost("no reply carried this request's tag")

    def plock_errors(self):
        """The lean lock's error log (status field): the signed phase error, us, at the last accepted check, and the min / max since the previous call
        (each call starts a new window). A constant value means a bias between where the lock measures and where it clears; a spread means the slot grid
        moves under it. (min, max) = (127, -128) when no check was accepted in the window."""
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xF3))
        if n[3] != 3:
            raise CfgError("the mouse did not answer the error-log query: it is not running a plock build with the log (rebuild after 2026-11-02)")
        s8 = lambda v: v - 256 if v > 127 else v
        return {"last": s8(n[6]), "min": s8(n[7]), "max": s8(n[8])}

    def plock_diag(self, reset=False):
        """The lean lock's diagnostic block (builds after 2026-11-02): two 16-bin histograms (8 us bins, -64..+63 us) of the phase error at the accepted
        checks, measured after the stock radio handler (what the lock acts on, `after`) and at interrupt entry (`entry`); the handler's running time
        (min / max us); how often the slot-end event was still set after the handler (`stale`); accepted checks without an entry capture (`noentry`).
        reset=True clears it (a new window). Returns None when the build has no block."""
        if reset:
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xE8))
            return n[3] == 1 and n[6] == 1
        raw = b""
        for k in range(5):
            n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xE0 + k))
            if n[3] != 16:
                return None
            raw += bytes(n[6:22])
        h = struct.unpack("<36H", raw[:72])
        q = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xEF))
        post = q[3] == 3 and q[7] == 0x53
        if q[3] == 3 and q[7] == 0x54:                     # the frequency-lock build: no post-clear histogram
            return {"entry": list(h[16:32]), "dur_min": None, "dur_max": None, "stale": None, "noentry": h[35], "freq": True}
        if post:                                           # the diagnostic build: block 0..31 is the post-clear deviation in 2 us bins; no handler time
            return {"postclear": list(h[:16]), "entry": list(h[16:32]), "dur_min": None, "dur_max": None, "stale": None, "noentry": h[35]}
        return {"after": list(h[:16]), "entry": list(h[16:32]), "dur_min": None if h[32] == 0xFFFF else h[32], "dur_max": h[33], "stale": h[34], "noentry": h[35]}

    def lock_switches(self):
        """(tracking on, left click mode 0..2, right click mode 0..2) as saved on the mouse, or None when the firmware is not
        ABLODLOCKDBTRACKCLICK[RX]."""
        n = self.l.xfer(pkt(self.t, 2, 1, 0x96, self.profile, 0xFA))
        if n[3] != 3 or not n[8] & 0x20:
            return None
        mode = lambda v: 0 if v == 3 else v                                 # (the firmware treats 3 as stock)
        return not n[8] & 1, mode((n[8] >> 1) & 3), mode((n[8] >> 3) & 3)

    def lock_lead(self, us):
        """Set the lock's lead: how many us before the radio frame build the read is timed (0..252; the click build takes
        every microsecond up to 127, above that steps of 4, other builds always steps of 4). Returns the lead now in effect."""
        if not 0 <= us <= 252:
            raise CfgError("lead must be 0..252 us")
        if us < 128 and self.lock_switches() is not None:
            return self._stats_req(us, command=True)[6]
        return self._stats_req(0x80 + us // 4)[6] * 4

    # ---- click debounce (click builds / ABLODSTATSDB): GET 0x96 with request length 3
    def _db_req(self, action, value=0, tries=3):
        for _ in range(tries):
            n = self.l.xfer(pkt(self.t, 3, 1, 0x96, self.profile, action, value))
            if n[3] in (12, 13, 14, 28):
                raw, eff, stock = list(n[6:10]), list(n[10:14]), list(n[14:18])
                fine = n[3] >= 28                      # fine builds: values in effect in 100 us units at [20..27]
                us = [n[20 + 2 * i] | n[21 + 2 * i] << 8 for i in range(4)] if fine else None
                d = {k: {"raw": raw[i], "ms": eff[i], "stock_ms": stock[i],
                         "us": us[i] * 100 if fine else eff[i] * 1000} for i, k in enumerate(DB_NAMES)}
                d["fine"] = fine
                d["hyperfps"] = bool(n[18]) if n[3] >= 13 else None
                # frame-rate presets: None = this build has only hyper-fps on/off (ABLODSTATSDB, older builds);
                # otherwise "stock" or the preset index
                d["fps_presets"] = n[19] if n[3] >= 14 else None
                d["fps"] = (None if n[3] < 14 else "stock" if n[18] == 0 or n[18] > n[19] else n[18] - 1)
                return d
            time.sleep(0.05)
        raise CfgError("the mouse did not answer the debounce query: it is not running a debounce build "
                       "(flash a click build (ABLODLOCKDBTRACKCLICK[RX]) or ABLODSTATSDB).")

    def source_fps(self):
        """A source build (ko1 install --from-source): its frame rate is fixed at build time (the fps-fixed option, `--fps`); from the build
        manifest. None when this is not a source build (or it has no manifest)."""
        try:
            import ko1_manifest as km
            m = km.read_pages(km.mouse_fetch(self.l, self.t), km._mp().M_PAGE)
        except Exception:                                  # noqa: BLE001  (no manifest reader: an older or patched build)
            return None
        if not m or not (m.get("options") or {}).get("source_selection") and "source" not in str(m.get("profile", "")):
            return None
        mods = (m.get("options") or {}).get("modules") or {}
        return mods.get("fps-fixed", "the scripts' own (no fps-fixed)")

    def click_debounce(self, tries=3):
        """hyperdrako DB builds: {name: {raw, ms, stock_ms}} for pre, post, plock, relock (values in effect),
        plus "hyperfps". Not to be confused with debounce(), the panel's own setting."""
        return self._db_req(0xC8, tries=tries)

    def debounce_set(self, name, code, fine=None):
        """Set one value. code: 0 = build default, 255 = stock, else a db_code() byte. Codes for 0.1 ms steps
        need a fine build (the click builds): refused on others, which would read them as whole ms."""
        if FINE_BASE <= code < 255:
            if fine is None:
                fine = self.click_debounce()["fine"]
            if not fine:
                raise CfgError("this build takes whole ms only (ABLODSTATSDB or an older DB build); "
                               "flash a click build (ABLODLOCKDBTRACKCLICK) for 0.1 ms steps")
        return self._db_req(0xC0 + DB_NAMES.index(name), code)

    def hyperfps_set(self, on):
        """Hyper-fps on/off (off after every power-up). Returns the new state."""
        st = self._db_req(0xC4, 1 if on else 0)["hyperfps"]
        if st is None:
            raise CfgError("this firmware has the debounce command but not hyper-fps: rebuild the DB build")
        return st

    def fps_set(self, idx):
        """Frame-rate preset (index) or None = stock, saved on the mouse. Returns the click_debounce() dict."""
        d = self.click_debounce()
        if d["hyperfps"] is None:
            raise CfgError("this firmware has the debounce command but no frame-rate control: rebuild the DB build")
        if d["fps_presets"] is None:
            if idx not in (None, 0):
                raise CfgError("this build (ABLODSTATSDB or an older DB build) only has hyper-fps on/off: "
                               "use 'stock' or '20k', or flash a click build (ABLODLOCKDBTRACKCLICK) for the other presets")
            return self._db_req(0xC4, 0 if idx is None else 1)
        if idx is not None and idx >= d["fps_presets"]:
            raise CfgError(f"preset {FPS_PRESETS[idx][0]} is not in this build (it has {d['fps_presets']} presets)")
        return self._db_req(0xC4, 0 if idx is None else idx + 1)

    def active_script(self):
        """Best guess at the sensor script running now: (name, note)."""
        if self.flag("competition"):
            return "D", ""
        poll = self.polling() or 0
        if poll > 1000:
            return ("C" if max(self.current_dpi()[1]) > 6999 else "B"), ""
        if self.flag("hyper"):
            return "B", " (at 1000 Hz and below this depends on the last mode change; a polling change picks Hyper off)"
        return "copy2", ""

    def fps_apply(self, idx):
        """Write the five frame-rate registers now for preset idx (None = the active script's own values).
        The firmware writes the same values itself at the next mode, DPI or polling change and at power-up."""
        script, note = self.active_script()
        vals = fps_values(idx) if idx is not None else dict(zip(FPS_FIELDS, FPS_STOCK[script]))
        for (page, reg) in ((7, 0x42), (6, 0x53), (6, 0x62), (6, 0x6D), (6, 0x6E)):
            self.poke(page, reg, vals[(page, reg)])
        return f"applied now to the active mode ({SCRIPT_TEXT[script]}){note}"

    def hyperfps_apply(self, on):
        """Write the three page-6 frame-rate registers now, if the active sensor script is one hyper-fps
        changes (B or copy2). Returns a note for the user."""
        if self.flag("competition"):
            return "CE is on: its own script already runs the sensor at 20k; nothing to apply now"
        dpi = max(self.current_dpi()[1])
        poll = self.polling() or 0
        if self.flag("hyper") and poll > 1000 and dpi > 6999:
            return ("Hyper above 6999 DPI uses script C, already 20k; hyper-fps applies when the DPI "
                    "goes back to 6999 or below")
        for reg, (stock, fast) in HF_VALUES.items():
            self.poke(6, reg, fast if on else stock)
        return "applied now (06:53/6D/6E written)"

    def stats_switch(self, on):
        """Counting on/off (off after every power-up). Returns the new state."""
        return bool(self._stats_req(0xFE if on else 0xFD)[6])

    def peek(self, reg, gap=0.03):
        self.select_peek(reg)
        self.sensor_value(); time.sleep(gap)
        self.sensor_value(); time.sleep(gap)     # first fresh read with the new selector
        return self.sensor_value()

    def set_flag(self, name, on):
        self._set(2, 1, BOOLS[name][0], 1 if on else 0)

    def set_angle_tune(self, v):
        self._set(2, 1, 20, v & 0xFF)

    def speed_click(self):
        """Speed Click flags (slot 1, slot 2) of the profile: group 0 cmd 0x9A, profile +0x12 / +0x13.
        Each switches one button slot (most likely left / right) to the firmware's alternate button timers."""
        n = self._g(1, 0, 0x9A)
        return bool(n[7]), bool(n[8])

    def set_speed_click(self, a, b):
        self._set(3, 0, 0x1A, 1 if a else 0, 1 if b else 0)

    def set_sleep(self, seconds):
        self._set(3, 0, 7, (seconds >> 8) & 0xFF, seconds & 0xFF)

    def set_active_stage(self, idx):
        self._set(2, 1, 2, idx)

    def set_stages(self, stages):
        p = bytearray(64)
        p[2], p[3], p[4], p[5], p[6], p[7] = self.t, 26, 1, 1, self.profile, len(stages)
        for i, (x, y) in enumerate(stages):
            o = 8 + 4 * i
            p[o], p[o + 1], p[o + 2], p[o + 3] = x >> 8, x & 255, y >> 8, y & 255
        self.l.xfer(bytes(p), strict=False)
        time.sleep(0.05)

    def set_profile(self, idx):
        self.l.xfer(pkt(self.t, 1, 0, 5, idx), strict=False)
        time.sleep(0.05)
        self._profile = idx


# -------------------------------------------------------------------- CLI logic
def parse_bool(s):
    s = s.lower()
    if s in ("1", "on", "true", "yes", "enable", "enabled"):
        return True
    if s in ("0", "off", "false", "no", "disable", "disabled"):
        return False
    raise CfgError(f"expected on/off, got {s!r}")


def parse_stage(tok):
    t = tok.lower().replace(",", "x")
    x, _, y = t.partition("x")
    return int(x), int(y or x)


def fmt_stage(s):
    return f"{s[0]}" if s[0] == s[1] else f"{s[0]}x{s[1]}"


def settle(read, want, tries=4, gap=0.15):
    """Read back, retrying briefly: the firmware applies settings asynchronously and a
    read straight after a write over the radio link can return a stale value."""
    v = read()
    for _ in range(tries - 1):
        if v == want:
            break
        time.sleep(gap)
        v = read()
    return v


def row(label, fn):
    """Print one line; a failing query shows n/a instead of aborting the whole listing."""
    try:
        v = fn()
    except CfgError as e:
        v = "n/a (" + str(e).split(" (last")[0] + ")"
    print(f"  {label:<18s} : {v}")


def fmt_dpi_now(m):
    act, s = m.current_dpi()
    return f"{fmt_stage(s)} DPI (stage {act})"


def fmt_stages(m):
    st, act = m.stages(), m.active_stage()
    return "  ".join(("[%s]" if i + 1 == act else "%s") % fmt_stage(s) for i, s in enumerate(st))


def fmt_sleep(m):
    sl = m.sleep_seconds()
    return "disabled" if sl in (0, 0xFFFF, 0xFF00) else f"{sl // 60} min ({sl} s)"


# --- LOD millimetre ESTIMATE (data-mined, see README_lod.md "Estimating millimetres") ----------
# Only two enabled points exist in any firmware we have: 0x85 = "1 mm", 0x8F = "2 mm" (KO-ONE
# v1.06/v1.07/v1.09). With bit 7 = enable and bits 0..6 = threshold t this gives
#     mm ~= 0.5 + 0.1 * t           (two-point linear fit, not a datasheet value)
# 0x00 (and, inferred, any value with bit 7 clear) = fine layer off = sensor default ~0.7 mm.
LOD_MM_MIN, LOD_MM_MAX = 0.5, 0.5 + 0.1 * 127


MODE_SCRIPT_REGS = {  # generated from emulation of patched_ABLOD.hex; pages != 0, regs that differ
    'copy2': {(0x05, 0x43): 0xE4, (0x05, 0x49): 0x10, (0x05, 0x51): 0x40, (0x05, 0x55): 0xFC, (0x05, 0x5B): 0xFC, (0x05, 0x5F): 0x90, (0x05, 0x61): 0x3B, (0x05, 0x6D): 0xB8, (0x05, 0x6E): 0xDF, (0x05, 0x7B): 0x10, (0x06, 0x53): 0x03, (0x06, 0x62): 0x01, (0x06, 0x6D): 0x8F, (0x06, 0x6E): 0x70, (0x06, 0x6F): 0x04, (0x06, 0x7A): 0x02, (0x07, 0x42): 0x28, (0x09, 0x40): 0x01, (0x09, 0x43): 0x13, (0x09, 0x44): 0x88, (0x09, 0x47): 0x00, (0x09, 0x4F): 0x0C, (0x09, 0x51): 0x04, (0x09, 0x55): 0x3F, (0x09, 0x56): 0x3F, (0x09, 0x59): 0x0F, (0x09, 0x5A): 0x0F, (0x09, 0x73): 0x0C, (0x0A, 0x4A): 0x11, (0x0C, 0x4A): 0x1C, (0x0C, 0x4B): 0x14, (0x0C, 0x4C): 0x4F, (0x0C, 0x4D): 0x02, (0x0C, 0x50): 0x00, (0x0C, 0x51): 0x01, (0x0C, 0x53): 0x16, (0x0C, 0x55): 0x10, (0x0C, 0x62): 0x18, (0x18, 0x48): 0x65, (0x18, 0x4C): 0x2C, (0x18, 0x4D): 0x38, (0x18, 0x4E): 0x32, (0x18, 0x50): 0x34, (0x18, 0x51): 0x54, (0x18, 0x52): 0x38, (0x18, 0x53): 0x5F, (0x18, 0x55): 0x7F, (0x18, 0x5B): 0x1E, (0x18, 0x5D): 0x06, (0x18, 0x5E): 0x02, (0x18, 0x61): 0x1C, (0x18, 0x62): 0x60, (0x18, 0x63): 0xFF, (0x18, 0x64): 0x00, (0x18, 0x6D): 0xF5, (0x18, 0x6E): 0x06, (0x18, 0x6F): 0x06, (0x18, 0x71): 0xF2, (0x18, 0x72): 0xF6, (0x18, 0x77): 0x32, (0x18, 0x79): 0xCC, (0x19, 0x47): 0x12, (0x19, 0x4B): 0x01, (0x19, 0x4C): 0x01},
    'B': {(0x05, 0x43): 0x64, (0x05, 0x49): 0x20, (0x05, 0x51): 0x40, (0x05, 0x55): 0xFB, (0x05, 0x5B): 0xFB, (0x05, 0x5F): 0x90, (0x05, 0x61): 0x31, (0x05, 0x6D): 0xB8, (0x05, 0x6E): 0xCF, (0x05, 0x7B): 0x50, (0x06, 0x53): 0x03, (0x06, 0x62): 0x02, (0x06, 0x6D): 0x8F, (0x06, 0x6E): 0x70, (0x06, 0x6F): 0x07, (0x06, 0x7A): 0x03, (0x07, 0x42): 0x14, (0x09, 0x40): 0x01, (0x09, 0x43): 0x23, (0x09, 0x44): 0x88, (0x09, 0x47): 0x00, (0x09, 0x4F): 0x0C, (0x09, 0x51): 0x04, (0x09, 0x55): 0x3F, (0x09, 0x56): 0x3F, (0x09, 0x59): 0x0F, (0x09, 0x5A): 0x0F, (0x09, 0x73): 0x0C, (0x0A, 0x4A): 0x14, (0x0C, 0x4A): 0x20, (0x0C, 0x4B): 0x1F, (0x0C, 0x4C): 0x5C, (0x0C, 0x4D): 0x90, (0x0C, 0x50): 0x14, (0x0C, 0x51): 0x15, (0x0C, 0x53): 0x1E, (0x0C, 0x55): 0x02, (0x0C, 0x62): 0x02, (0x18, 0x48): 0x55, (0x18, 0x4C): 0x20, (0x18, 0x4D): 0x30, (0x18, 0x4E): 0x28, (0x18, 0x50): 0x18, (0x18, 0x51): 0x40, (0x18, 0x52): 0x20, (0x18, 0x53): 0x38, (0x18, 0x55): 0x68, (0x18, 0x5B): 0x24, (0x18, 0x5D): 0x02, (0x18, 0x5E): 0x01, (0x18, 0x61): 0x0A, (0x18, 0x62): 0x1A, (0x18, 0x63): 0x48, (0x18, 0x64): 0x40, (0x18, 0x6D): 0x85, (0x18, 0x6E): 0x0C, (0x18, 0x6F): 0x0A, (0x18, 0x71): 0x88, (0x18, 0x72): 0x88, (0x18, 0x77): 0x22, (0x18, 0x79): 0xCB, (0x19, 0x47): 0x24, (0x19, 0x4B): 0x02, (0x19, 0x4C): 0x02},
    'C': {(0x05, 0x43): 0x64, (0x05, 0x49): 0x20, (0x05, 0x51): 0x10, (0x05, 0x55): 0xFB, (0x05, 0x5B): 0xFB, (0x05, 0x5F): 0x80, (0x05, 0x61): 0x31, (0x05, 0x6D): 0xA7, (0x05, 0x6E): 0xCD, (0x05, 0x7B): 0x50, (0x06, 0x53): 0x02, (0x06, 0x62): 0x02, (0x06, 0x6D): 0x98, (0x06, 0x6E): 0x80, (0x06, 0x6F): 0x07, (0x06, 0x7A): 0x03, (0x07, 0x42): 0x14, (0x09, 0x40): 0x03, (0x09, 0x43): 0x23, (0x09, 0x44): 0x98, (0x09, 0x47): 0x18, (0x09, 0x4F): 0x00, (0x09, 0x51): 0x11, (0x09, 0x55): 0x54, (0x09, 0x56): 0x54, (0x09, 0x59): 0x20, (0x09, 0x5A): 0x20, (0x09, 0x73): 0x0E, (0x0A, 0x4A): 0x14, (0x0C, 0x4A): 0x20, (0x0C, 0x4B): 0x1F, (0x0C, 0x4C): 0x5C, (0x0C, 0x4D): 0x90, (0x0C, 0x50): 0x14, (0x0C, 0x51): 0x15, (0x0C, 0x53): 0x1E, (0x0C, 0x55): 0x02, (0x0C, 0x62): 0x02, (0x18, 0x48): 0x55, (0x18, 0x4C): 0x20, (0x18, 0x4D): 0x30, (0x18, 0x4E): 0x28, (0x18, 0x50): 0x18, (0x18, 0x51): 0x40, (0x18, 0x52): 0x20, (0x18, 0x53): 0x38, (0x18, 0x55): 0x68, (0x18, 0x5B): 0x24, (0x18, 0x5D): 0x02, (0x18, 0x5E): 0x01, (0x18, 0x61): 0x0A, (0x18, 0x62): 0x1A, (0x18, 0x63): 0x48, (0x18, 0x64): 0x40, (0x18, 0x6D): 0x85, (0x18, 0x6E): 0x0C, (0x18, 0x6F): 0x0A, (0x18, 0x71): 0x88, (0x18, 0x72): 0x88, (0x18, 0x77): 0x22, (0x18, 0x79): 0xCB, (0x19, 0x47): 0x24, (0x19, 0x4B): 0x02, (0x19, 0x4C): 0x02},
    'D': {(0x05, 0x43): 0x64, (0x05, 0x49): 0x20, (0x05, 0x51): 0x10, (0x05, 0x55): 0xFB, (0x05, 0x5B): 0xFB, (0x05, 0x5F): 0x80, (0x05, 0x61): 0x31, (0x05, 0x6D): 0xA7, (0x05, 0x6E): 0xCD, (0x05, 0x7B): 0x50, (0x06, 0x53): 0x02, (0x06, 0x62): 0x02, (0x06, 0x6D): 0x98, (0x06, 0x6E): 0x80, (0x06, 0x6F): 0x07, (0x06, 0x7A): 0x03, (0x07, 0x42): 0x14, (0x09, 0x40): 0x03, (0x09, 0x43): 0x23, (0x09, 0x44): 0x98, (0x09, 0x47): 0x18, (0x09, 0x4F): 0x00, (0x09, 0x51): 0x11, (0x09, 0x55): 0x54, (0x09, 0x56): 0x54, (0x09, 0x59): 0x20, (0x09, 0x5A): 0x20, (0x09, 0x73): 0x0E, (0x0A, 0x4A): 0x14, (0x0C, 0x4A): 0x20, (0x0C, 0x4B): 0x1F, (0x0C, 0x4C): 0x5C, (0x0C, 0x4D): 0x90, (0x0C, 0x50): 0x14, (0x0C, 0x51): 0x15, (0x0C, 0x53): 0x1E, (0x0C, 0x55): 0x02, (0x0C, 0x62): 0x02, (0x18, 0x48): 0x55, (0x18, 0x4C): 0x20, (0x18, 0x4D): 0x30, (0x18, 0x4E): 0x28, (0x18, 0x50): 0x18, (0x18, 0x51): 0x40, (0x18, 0x52): 0x20, (0x18, 0x53): 0x38, (0x18, 0x55): 0x68, (0x18, 0x5B): 0x24, (0x18, 0x5D): 0x02, (0x18, 0x5E): 0x01, (0x18, 0x61): 0x0A, (0x18, 0x62): 0x1A, (0x18, 0x63): 0x48, (0x18, 0x64): 0x40, (0x18, 0x6D): 0x85, (0x18, 0x6E): 0x0C, (0x18, 0x6F): 0x0A, (0x18, 0x71): 0x88, (0x18, 0x72): 0x88, (0x18, 0x77): 0x22, (0x18, 0x79): 0xCB, (0x19, 0x47): 0x24, (0x19, 0x4B): 0x02, (0x19, 0x4C): 0x02},
}


def script_pokes(name, pages=None):
    """(page, reg, value) list that moves the sensor's mode-dependent registers to the values the
    named perf script leaves (copy2 = 1 kHz/Hyper off, B/C = 2 kHz+, D = CE)."""
    if name not in MODE_SCRIPT_REGS:
        raise CfgError("script must be one of: " + ", ".join(MODE_SCRIPT_REGS))
    out = [(p, r, v) for (p, r), v in MODE_SCRIPT_REGS[name].items() if pages is None or p in pages]
    if not out:
        raise CfgError("no registers on those pages")
    return out


STATS_PAGE = 16
SYNC_FIELDS = ("total", "c40", "c50", "big", "other", "last")
DB_NAMES = ("pre", "post", "plock", "relock")
HF_VALUES = {0x53: (0x03, 0x02), 0x6D: (0x8F, 0x98), 0x6E: (0x70, 0x80)}   # page 6: (Hyper stock, 20k)
# Sensor frame-rate presets (click builds). Mirrors out/debounce_patch.FPS_PRESETS (a test checks it):
# name, 07:42 unit (x 1.25 us), longest frame, shortest frame (in units). The index is saved on the mouse.
FPS_FIELDS = ((6, 0x53), (6, 0x62), (6, 0x6D), (6, 0x6E), (7, 0x42))
FPS_PRESETS = (
    ("20k", 20, 2, 2), ("19k", 21, 2, 2), ("18k", 22, 2, 2), ("17k", 24, 2, 2), ("16k", 25, 2, 2),
    ("15k", 27, 2, 2), ("14k", 29, 2, 2), ("13k", 31, 2, 2), ("12k", 33, 2, 2), ("11k", 36, 2, 2),
    ("10k", 20, 4, 4), ("9k", 22, 4, 4), ("8k", 20, 5, 5), ("7k", 38, 3, 3), ("6k", 33, 4, 4),
    ("5k", 20, 8, 8), ("4k", 20, 10, 10),
    ("13-20k", 20, 3, 2), ("10-20k", 20, 4, 2), ("8-20k", 20, 5, 2), ("6.7-20k", 20, 6, 2), ("5-20k", 20, 8, 2),
    ("8-16k", 25, 4, 2), ("8-13k", 20, 5, 3), ("8-12k", 33, 3, 2),
    ("9.2k", 29, 3, 3), ("6.9k", 29, 4, 4), ("5.5k", 29, 5, 5), ("4.6k", 29, 6, 6),
    ("9.2-13.8k", 29, 3, 2), ("6.9-13.8k", 29, 4, 2), ("5.5-13.8k", 29, 5, 2),
    ("4-8k", 20, 10, 5), ("13.3k", 20, 3, 3),
    ("13.3k-b", 60, 1, 1))   # "-b": both multipliers 1, the frame is 07:42 x 1.25 us (13.3k-b = the 75 us frame of 13.3k). A second one (20k-b) did not fit the PINLOG diagnostic build's cave
FPS_STOCK = {"B": (0x03, 0x02, 0x8F, 0x70, 0x14), "C": (0x02, 0x02, 0x98, 0x80, 0x14),
             "D": (0x02, 0x02, 0x98, 0x80, 0x14), "copy2": (0x03, 0x01, 0x8F, 0x70, 0x28)}
SCRIPT_TEXT = {"B": "Hyper", "C": "Hyper above 6999 DPI", "D": "CE", "copy2": "Hyper off"}


def fps_values(i):
    """{(page, reg): value} for preset index i (same rule as the firmware table)."""
    _, k, slow, fast = FPS_PRESETS[i]
    pair = (0x98, 0x80) if slow * k == 40 else (0x8F, 0x70)
    return dict(zip(FPS_FIELDS, (slow, fast, pair[0], pair[1], k)))


def fps_range(unit, slow, fast):
    """Text for a frame-time setting: 'fixed 16.0k fps' or '13.3k-20.0k fps (variable)'."""
    lo, hi = 1e3 / (slow * unit * 1.25), 1e3 / (fast * unit * 1.25)
    if slow == fast:
        return f"fixed {hi:.1f}k fps (frame {fast * unit * 1.25:g} us)"
    return f"{lo:.1f}k-{hi:.1f}k fps, variable (frames {fast * unit * 1.25:g}-{slow * unit * 1.25:g} us)"


def fps_text(i):
    _, k, slow, fast = FPS_PRESETS[i]
    return fps_range(k, slow, fast)


def fps_index(name):
    names = [p[0] for p in FPS_PRESETS]
    v = str(name).strip().lower().replace("fps", "")
    v = {"13.8k": "14k", "13.3-20k": "13-20k"}.get(v, v)   # real rates of the 14k / 13-20k presets
    if v in names:
        return names.index(v)
    raise CfgError(f"unknown frame-rate preset {name!r}: use 'stock' or one of {', '.join(names)} (fps-list)")
DB_TEXT = {"pre": "press debounce (before the click)", "post": "release debounce (after the click)",
           "plock": "lockout after a press", "relock": "lockout after a release"}


FINE_BASE, FINE_PER_MS, FINE_MS = 102, 9, 17   # mirrors out/debounce_patch (fine debounce codes)
FINE_MIN_US = 1000    # sub-ms button timers made the mouse hitch / drop its link; the firmware also floors at 1 ms


def db_code(v):
    """Setting byte for 'stock', 'default' or a time: ms ('2', '2.3', '2.3ms') or us ('2300us').
    Whole ms 0..100 are codes 1..101; 0.1 ms steps below 17 ms are codes 102..254 (fine builds only)."""
    v = str(v).strip().lower()
    if v == "stock":
        return 255
    if v in ("default", "def"):
        return 0
    try:
        if v.endswith("us") or v.endswith("µs"):
            us = float(v[:-2])
        else:
            us = float(v[:-2] if v.endswith("ms") else v) * 1000
    except ValueError:
        raise CfgError(f"debounce value {v!r}: use ms (0..100, e.g. 2 or 2.3), us (e.g. 2300us), "
                       "'stock' or 'default'") from None
    t = int(round(us / 100.0))                 # 0.1 ms steps
    if not 0 <= t <= 1000:
        raise CfgError("debounce values are 0..100 ms")
    if 0 < us and t < 10:
        t = 10                                 # the 1 ms floor
    if t % 10 == 0 or t >= FINE_MS * 10:
        return int(round(t / 10.0)) + 1
    return FINE_BASE + (t // 10) * FINE_PER_MS + (t % 10 - 1)


def code_us(b):
    """Saved byte -> us (None for default / stock)."""
    if b in (0, 255):
        return None
    if b < FINE_BASE:
        return (b - 1) * 1000
    q, r = divmod(b - FINE_BASE, FINE_PER_MS)
    return max(q * 1000 + (r + 1) * 100, FINE_MIN_US)


def db_floor_note(values):
    """A line for non-zero values below 1 ms (raised to 1 ms), else None."""
    low = []
    for v in values:
        t = str(v).strip().lower()
        try:
            us = float(t[:-2]) if t.endswith(("us", "µs")) else float(t[:-2] if t.endswith("ms") else t) * 1000
        except ValueError:
            continue
        if 0 < us < 950:
            low.append(t)
    return (f"note: {', '.join(low)} raised to 1 ms, the shortest non-zero debounce (shorter timers made the mouse "
            "hitch or drop its link); use 0 for no debounce") if low else None


def fmt_ms(us):
    """'2 ms', '2.3 ms'."""
    return f"{us / 1000:g} ms"


def db_lines(d):
    out = [f"{'':7s} {'now':>6s}  {'source':8s} {'stock':>6s}  meaning"]
    for k in DB_NAMES:
        x = d[k]
        src = "stock" if x["raw"] == 255 else "default" if x["raw"] == 0 else "set"
        out.append(f"{k:7s} {fmt_ms(x['us']):>6s}  {src:8s} {str(x['stock_ms']) + ' ms':>6s}  {DB_TEXT[k]}")
    return out
LOCK_LEAD_DEFAULT = 80               # mirrors out/stats_patch.LEAD_DEFAULT
STATS_FIELDS = ["ticks", "not_ready", "health_skip", "health_trip", "last_bad_status",
                "reads_started", "read_start_fail", "spi_ok", "spi_bad", "reinit",
                "samples", "samples_motion", "tx_queued", "tx_full",
                "script_B", "script_C", "script_D", "script_copy2",
                "slot_ends", "acked", "no_ack", "hops", "link_lost", "link_up",
                "tx_attempts", "idle_slots", "link_quality", "max_miss_run",
                "miss_run", "last_conn", "last_post", "enabled",
                # sensor-read -> radio-frame wait (report-timer phase when a frame is built), 128 us bins
                "ph_count", "ph_sum_us", "ph_max_us", "ph_period_us",
                "ph_bin0", "ph_bin1", "ph_bin2", "ph_bin3", "ph_bin4", "ph_bin5", "ph_bin6", "ph_bin7",
                # phase lock: byte 0 on/off, bytes 2-3 lead (us); then retimes done / skipped
                "lock_cfg", "lock_adj", "lock_skip",
                # byte 2: read timer found past its compare and restarted (8-bit); bytes 0-1 internal, byte 3 not ours
                "lock_rescue"]
                # mirrors out/stats_patch.FIELDS + its phase block
STATS_VALUES = {"last_bad_status", "link_quality", "max_miss_run", "miss_run", "last_conn", "last_post", "enabled",
                "ph_max_us", "ph_period_us", "lock_cfg"}
STATS_INTERNAL = {"miss_run", "last_conn", "last_post"}


def stats_delta(a, b):
    """b - a per counter (32-bit wrap); last_bad_status is a value, not a counter."""
    return {k: (b[k] if k in STATS_VALUES else (b[k] - a[k]) & (0xFF if k == "lock_rescue" else 0xFFFFFFFF))
            for k in b}


def stats_line(d, dt):
    """One line; every count is per second (the interval also contains the time the read itself takes)."""
    dt = dt or 1.0
    r = lambda k: f"{d[k] / dt:5.0f}"
    pct = lambda x, n: f"{100.0 * x / n:5.2f}%" if n else "  -  "
    sent = d["acked"] + d["no_ack"]                      # real transmissions: each ends acked or not
    return (f"[{dt:4.2f}s] ticks {r('ticks')}/s reads {r('reads_started')} | skipped {d['health_skip']} "
            f"({pct(d['health_skip'], d['ticks'])}) trips {d['health_trip']} reinit {d['reinit']} "
            f"not-ready {d['not_ready']} read-fail {d['read_start_fail']} spi-bad {d['spi_bad']} | "
            f"samples {r('samples')}/s moving {pct(d['samples_motion'], d['samples'])} | "
            f"queued {r('tx_queued')}/s full {d['tx_full']} | "
            f"scripts B{d['script_B']} C{d['script_C']} D{d['script_D']} 2:{d['script_copy2']} | "
            f"slots {r('slot_ends')}/s sent {sent / dt:5.0f}/s no-ack {d['no_ack']} ({pct(d['no_ack'], sent)}) "
            f"idle {r('idle_slots')}/s hops {r('hops')}/s worst run {d['max_miss_run']} | "
            f"link lost {d['link_lost']} up {d['link_up']} q {d['link_quality']} | "
            f"read->frame avg {(d['ph_sum_us'] / d['ph_count']) if d['ph_count'] else 0:4.0f} us "
            f"max {d['ph_max_us']} us"
            + (f" | lock on lead {(d['lock_cfg'] >> 16) or LOCK_LEAD_DEFAULT} us retimed {d['lock_adj']} skipped {d['lock_skip']}"
               + (f" RESCUED {d['lock_rescue']}" if d.get("lock_rescue") else "")
               if not d.get("lock_cfg", 0) & 0xFF else " | lock off")
            + (f" | last bad status {d['last_bad_status']:#06x}" if d["health_skip"] else ""))


def do_stats(m, seconds, interval, log=None, once=False, out=print, clock=time.monotonic, sleep=time.sleep):
    prev = m.stats(); t_prev = clock()
    if once:
        for k, v in prev.items():
            if k in STATS_INTERNAL:
                continue
            if k == "lock_cfg":
                out(f"{'lock':16s} {'off' if v & 0xFF else 'on'}, lead {(v >> 16) or LOCK_LEAD_DEFAULT} us")
                continue
            out(f"{k:16s} {v:#x}" if k == "last_bad_status" else
                f"{k:16s} {'on' if v else 'off'}" if k == "enabled" else f"{k:16s} {v}")
        return prev
    if not prev.get("enabled", 1):
        out("note: counting is OFF on the mouse (the default after power-up). Run `stats-on` first.")
    f = None
    if log:
        import csv
        f = open(log, "w", newline="")
        w = csv.writer(f)
        w.writerow(["time", "dt"] + STATS_FIELDS)
    first = dict(prev); t0 = t_prev
    out("live counters (Ctrl+C stops); deltas per interval:")
    try:
        end = t0 + seconds if seconds else None
        while end is None or clock() < end:
            sleep(interval)
            cur = m.stats(); t = clock()
            d = stats_delta(prev, cur)
            out("  " + stats_line(d, t - t_prev))
            if f:
                w.writerow([time.strftime("%H:%M:%S"), f"{t - t_prev:.3f}"] + [d[k] for k in STATS_FIELDS]); f.flush()
            prev, t_prev = cur, t
    except KeyboardInterrupt:
        pass
    finally:
        if f:
            f.close()
    tot = stats_delta(first, prev)
    out("total: " + stats_line(tot, max(t_prev - t0, 1e-9)))
    return tot


def lod_code_to_mm(code):
    """Estimated mm for a saved LOD code (assumes the stock 1/2 mm presets)."""
    if code == 1:
        return 1.0
    if code == 2:
        return 2.0
    if code == 0x87 or not code & 0x80:
        return 0.7
    return round(0.5 + 0.1 * (code & 0x7F), 1)


def lod_mm_to_code(mm):
    """Raw LOD code for a target mm (estimate). 0.7 -> the 0.7 mm preset (sensor default)."""
    if abs(mm - 0.7) < 1e-9:
        return 0x87
    if not LOD_MM_MIN - 1e-9 <= mm <= LOD_MM_MAX + 1e-9:
        raise CfgError(f"lod-mm must be 0.5 .. {LOD_MM_MAX:.1f} (estimate range of the LOD register)")
    t = int(round((mm - 0.5) * 10))
    code = 0x80 | t
    if code == 0x87:
        raise CfgError("1.2 mm maps to 0x87, which is the panel's 0.7 mm preset code and can't be saved as a raw "
                       "value. Use 1.1 or 1.3, or `lod-poke 0x87` (not saved).")
    return code


def fmt_lod(v):
    if v in (1, 2):
        return f"{v} mm preset"
    if v == 0x87:
        return "0.7 mm preset"
    est = "sensor default, fine layer off" if not v & 0x80 else "estimate"
    return (f"raw {v:#04x} (~{lod_code_to_mm(v):.1f} mm, {est}; LOD research build only, stock firmware "
            "treats it as 1 mm or ignores it)")


def click_speed_note(m):
    """A warning line when the fast or safe click mode is on while a Speed Click slot is off (clicks have not worked on a mouse in that
    combination: plan/01-click-path.md), else None. Never raises: a firmware without the click modes simply has nothing to warn about."""
    try:
        l_, r_ = m.click_mode()
        sc = m.speed_click()
    except CfgError:
        return None
    if (l_ != "stock" or r_ != "stock") and not all(sc):
        return ("WARNING: click mode " + (f"left {l_}, right {r_}") + " with Speed Click off: clicks do not work in this combination. "
                "Run `ko1 cfg set speed-click on` or `ko1 cfg set click-mode stock` (setting either one fixes the other from now on).")
    return None


def couple_after_speed_click(m, out=print):
    """Speed Click off with a fast or safe click mode does not work (plan/01-click-path.md): put the click modes back to stock."""
    try:
        l_, r_ = m.click_mode()
    except CfgError:
        return                                   # no click modes in this firmware
    if (l_ != "stock" or r_ != "stock") and not all(m.speed_click()):
        m.click_mode("both", "stock")
        out(f"click-mode: left {l_}, right {r_} -> stock  (fast and safe do not work with Speed Click off)")


def couple_after_click_mode(m, out=print):
    """A fast or safe click mode needs Speed Click on: turn it on if it is not."""
    try:
        l_, r_ = m.click_mode()
        sc = m.speed_click()
    except CfgError:
        return
    if (l_ != "stock" or r_ != "stock") and not all(sc):
        m.set_speed_click(True, True)
        out("speed-click: " + " ".join("on" if x else "off" for x in sc) + " -> on  (fast and safe need Speed Click)")


def show(m):
    """Every row is labelled with the exact name `get`/`set` take (`ko1 cfg options` lists the values)."""
    # The first query is allowed to raise: if it gets no reply at all the link is down
    # (mouse asleep / out of range) and there is no point retrying every row.
    print(f"profile {m.profile} of {m.profile_count()}")
    row("dpi-now", lambda: fmt_dpi_now(m))
    row("polling", lambda: f"{m.polling()} Hz")
    row("dpi", lambda: fmt_stages(m) + "   ([ ] = active)")
    row("lod", lambda: fmt_lod(m.lod_raw()))
    for name in BOOLS:
        row(name, lambda name=name: "on" if m.flag(name) else "off")
    row("angle-tune", m.angle_tune)
    row("sleep", lambda: fmt_sleep(m))
    row("speed-click", lambda: (lambda t: ("on" if t[0] else "off") if t[0] == t[1] else
                                f"slot 1 {'on' if t[0] else 'off'}, slot 2 {'on' if t[1] else 'off'}")(m.speed_click()))
    row("panel-debounce", lambda: f"{m.debounce()} ms (panel setting)")
    show_hyperdrako(m)
    note = click_speed_note(m)
    if note:
        print(note)
    print("(the left column is the name for `ko1 cfg get|set NAME`; `ko1 cfg options` lists what each takes)")


def show_hyperdrako(m):
    """The hyperdrako rows, only for the features the flashed build has (one quick query each)."""
    try:
        d = m.click_debounce(tries=1)
    except CfgError:
        d = None
    try:
        lock = m.lock_status()
    except CfgError:
        lock = None
    if d is None and lock is None:
        return
    print("hyperdrako")
    if d is not None:
        tag = lambda k: {255: " (stock)", 0: " (default)"}.get(d[k]["raw"], "")
        row("debounce", lambda: ", ".join(f"{k} {fmt_ms(d[k]['us'])}{tag(k)}" for k in DB_NAMES))
        if d.get("fps") is not None:
            f = d["fps"]
            row("fps", lambda: "stock (each mode's own)" if f == "stock" else f"{FPS_PRESETS[f][0]}: {fps_text(f)}")
        elif d.get("hyperfps") is not None:
            row("fps", lambda: "20k (hyper-fps on)" if d["hyperfps"] else "stock (hyper-fps off)")
    if lock is not None:
        row("lock", lambda: "on" if lock[0] else "off")
        row("lock-lead", lambda: f"{lock[1]} us")
        try:
            row("lock-track", lambda: "on" if m.lock_track() else "off")
        except CfgError:
            pass
        try:
            l_, r_ = m.click_mode()
            row("click-mode", lambda: f"left {l_}, right {r_}")
            row("abs", lambda: "on" if m.abs_positions() else "off")
            row("set-down-smoothing", lambda: "reduced" if m.set_down_smoothing() else "stock")
            row("path", m.motion_path)
        except CfgError:
            pass


# ---------------------------------------------------------------- the settings registry
# One entry per setting: the single source for `options`, `schema`, and the dump/apply/preset commands.
# Fields: name, aliases, parts (names that set a piece of it), group, label, help, type
#   (bool | enum | int | stages | multi | pair), the type's own fields (values, min, max, unit, fields),
#   get (readable with `get`), set ("set" = `set NAME VALUE`, else the command that changes it, None = read only),
#   saved (persists on the mouse), requires (what the firmware must have), default (None = unknown), preset
#   (part of dump/apply), risk (a note for settings not yet tried on a mouse).
SCHEMA_VERSION = 1


def _e(name, group, label, type_, help="", get=True, set="set", saved=True, requires=(), default=None,
       aliases=(), parts=(), preset=True, risk=None, **kw):
    d = dict(name=name, aliases=list(aliases), parts=list(parts), group=group, label=label, help=help, type=type_,
             get=get, set=set, saved=saved, requires=list(requires), default=default, preset=preset, risk=risk)
    d.update(kw)
    return d


def registry():
    """The settings, in the order `show` prints them and `apply` writes them (a function: the fps list is read late)."""
    P, H = "panel", "hyperdrako"
    onoff = dict(values=["on", "off"])
    R = [
        _e("polling", P, "Polling rate", "enum", "report rate", values=[str(h) for h in sorted(POLL_CODE)], unit="Hz"),
        _e("dpi", P, "DPI stages", "stages", "the stage list; XxY for separate axes",
           set="ko1 cfg dpi 800 1600 6400x3200", min=1, max=MAX_STAGES),
        _e("dpi-active", P, "Active DPI stage", "int", "which stage is in use", set="ko1 cfg dpi-active N", min=1, max=MAX_STAGES),
        _e("dpi-now", P, "DPI in use", "text", "the DPI in use right now", set=None, saved=False, preset=False),
        _e("lod", P, "Lift-off distance", "enum", "the three firmware presets", values=["0.7", "1", "2"], unit="mm", preset=False),
        _e("lod-mm", P, "Lift-off distance (estimate)", "number", "an estimate in mm", requires=["lod_research"], preset=False, unit="mm"),
        _e("lod-raw", P, "Lift-off code", "int", "the saved byte, as the sensor register 0x18:0x7A gets it; below 0x80 needs the research build",
           min=0, max=255),
        _e("angle-snap", P, "Angle snapping", "bool"),
        _e("motion-sync", P, "Motion sync", "bool"),
        _e("ripple", P, "Ripple control", "bool"),
        _e("hyper", P, "Hyper mode", "bool", "the sensor's Hyper mode"),
        _e("competition", P, "Competition mode", "bool", aliases=["ce"]),
        _e("dpi-xy", P, "Separate X/Y DPI", "bool"),
        _e("angle-tune", P, "Angle tuning", "int", min=-30, max=30),
        _e("sleep", P, "Sleep timeout", "int", "idle time before the mouse sleeps", min=1, max=30, unit="min"),
        _e("speed-click", P, "Speed Click", "pair", "per button slot; on by default in the click builds. Setting it off also sets click-mode stock (fast and safe do not work without it)",
           default=[True, True], fields=["slot 1", "slot 2"]),
        _e("panel-debounce", P, "Panel debounce", "int", "the web panel's own debounce", set=None, preset=False, unit="ms"),
        _e("profile", P, "Active profile", "int", "which profile is active", set="ko1 cfg profile N", saved=True,
           min=1, max=3, preset=False),
        _e("battery", P, "Battery", "int", "percent", set=None, saved=False, preset=False, unit="%"),
        _e("debounce", H, "Click debounce", "multi", "pre, post, plock, relock; each ms 0..100, 'stock' or 'default'",
           parts=["debounce-pre", "debounce-post", "debounce-plock", "debounce-relock"],
           requires=["debounce"], default="default", fields=list(DB_NAMES), unit="ms"),
        _e("fps", H, "Sensor frame rate", "enum", "`ko1 cfg fps-list` explains the presets", requires=["debounce"],
           default="stock", values=["stock"] + [p[0] for p in FPS_PRESETS]),
        _e("lock", H, "Phase lock", "bool", "the sensor read timed just before each radio frame", requires=["lock"], default=True,
           saved=True),
        _e("lock-lead", H, "Phase lock lead", "int", "how early the read starts; every us up to 127 on the click build",
           requires=["lock"], default=LOCK_LEAD_DEFAULT, min=0, max=252, unit="us"),
        _e("lock-track", H, "Idle tracking", "bool", "idle tracking of the read phase", requires=["lock", "click"], default=True),
        _e("click-mode", H, "Click mode", "pair", "per button; fast or safe also turns Speed Click on (they need it)", requires=["click"], default=["stock", "stock"],
           parts=["click-left", "click-right"], fields=["left", "right"], values=list(CLICK_MODES)),
        _e("abs", H, "Absolute positions", "bool", "running totals instead of deltas; the dongle needs the matching radio core",
           requires=["click"], default=False),
        _e("set-down-smoothing", H, "Set-down smoothing", "enum", "reduced = the shorter set-down window", requires=["click"],
           default="stock", values=["stock", "reduced"], aliases=["set-down"]),
        _e("path", H, "Motion path", "enum", "direct = the read-timer interrupt runs the motion callback itself (wireless only)",
           requires=["click"], default="thread", values=["thread", "direct"]),
        _e("stats", H, "Telemetry counting", "bool", "stats builds only; off after power-up", get=False, saved=False,
           requires=["stats"], preset=False),
    ]
    return R


def schema():
    """The registry as a JSON-ready dict: schema_version, a content hash, and the settings."""
    import hashlib, json
    R = registry()
    h = hashlib.sha256(json.dumps(R, sort_keys=True).encode()).hexdigest()[:16]
    return {"schema_version": SCHEMA_VERSION, "hash": h, "settings": R}


def find_setting(name):
    name = SET_ALIASES.get(name, name)
    for r in registry():
        if name == r["name"] or name in r["aliases"] or name in r["parts"]:
            return r
    return None


def value_text(r):
    """Accepted values as one line for `options`."""
    t = r["type"]
    unit = f" ({r['unit']})" if r.get("unit") else ""
    if t == "bool":
        return "on off"
    if t == "enum":
        return " ".join(r["values"]) + (unit if r.get("unit") else "")
    if t == "int":
        return f"{r['min']}..{r['max']}{unit}" if "min" in r else ""
    if t == "stages":
        return f"{r['min']} to {r['max']} stages, XxY for separate axes"
    if t == "pair":
        vals = " ".join(r["values"]) if r.get("values") else "on off"
        return vals + (f" (for {' and '.join(r['fields'])}, or one value for both)" if r.get("values") else ", or two values: 'on off'")
    if t == "multi":
        return "PRE POST PLOCK RELOCK (ms 0..100, or stock / default for each) | stock | default"
    return ""


def do_options(name=None, out=print):
    """`options` lists every setting; `options NAME` (or `set NAME` with no value) shows one."""
    import shutil, textwrap
    if name:
        r = find_setting(name)
        if r is None:
            raise CfgError(f"no setting {name!r}; `ko1 cfg options` lists them")
        out(name)
        part = name in r["parts"]
        out(f"  values : {('ms 0..100, stock or default' if r['type'] == 'multi' else 'stock fast safe') if part else value_text(r) or '(none, read only)'}")
        out(f"  read   : {'ko1 cfg get ' + name if r['get'] else '-'}")
        out(f"  change : {('ko1 cfg set ' + name + ' VALUE') if r['set'] == 'set' else r['set'] or '-'}")
        out(f"  saved  : {'on the mouse' if r['saved'] else 'no (live only / read only)'}")
        if r["default"] is not None:
            out(f"  default: {r['default']}")
        if r["requires"]:
            out(f"  needs  : {', '.join(r['requires'])}")
        notes = [r["help"]] + ([f"also {' '.join(r['parts'])}"] if r["parts"] else []) + \
                ([f"alias {' '.join(r['aliases'])}"] if r["aliases"] else [])
        out(f"  note   : {'; '.join(n for n in notes if n)}")
        return
    rows = registry()
    w = max(len(r["name"]) for r in rows)
    width = max(shutil.get_terminal_size((100, 24)).columns, 60)
    group = None
    for r in rows:
        if r["group"] != group:
            group = r["group"]
            out("panel settings (any firmware):" if group == "panel" else "hyperdrako settings (patched mouse firmware):")
        flag = "w" if not r["get"] else "rw" if r["set"] == "set" else "r"
        tail = value_text(r) or r["help"]
        if r["set"] not in ("set", None):
            tail += f"   [change with: {r['set']}]"
        lines = textwrap.wrap(tail, max(width - w - 8, 30)) or [""]
        out(f"  {r['name']:<{w}s}  {flag:<2s}  {lines[0]}")
        for extra in lines[1:]:
            out(f"  {'':<{w}s}      {extra}")
    out("rw = get and set; r = get only (its own command changes it, if any); w = set only. "
        "`ko1 cfg options NAME` for details; `ko1 cfg schema --json` for front ends.")


# ---------------------------------------------------------------- dump / apply / presets
PRESET_FORMAT = 1


def _db_text(x):
    raw = x["raw"]
    return "stock" if raw == 255 else "default" if raw == 0 else f"{code_us(raw) / 1000:g}"


def read_typed(m, name):
    """The setting as a JSON-ready value, in the form apply_typed() takes back."""
    if name == "polling":
        return m.polling()
    if name == "dpi":
        return [fmt_stage(s) for s in m.stages()]
    if name == "dpi-active":
        return m.active_stage()
    if name == "lod-raw":
        return m.lod_raw()
    if name in BOOLS:
        return bool(m.flag(name))
    if name == "angle-tune":
        return m.angle_tune()
    if name == "sleep":
        s = m.sleep_seconds()
        return s // 60 if s not in (0, 0xFFFF, 0xFF00) else None
    if name == "speed-click":
        return [bool(x) for x in m.speed_click()]
    if name == "debounce":
        d = m.click_debounce()
        return {k: _db_text(d[k]) for k in DB_NAMES}
    if name == "fps":
        return fps_short(m.click_debounce())
    if name == "lock":
        return bool(m.lock_status()[0])
    if name == "lock-lead":
        return m.lock_status()[1]
    if name == "lock-track":
        return bool(m.lock_track())
    if name == "click-mode":
        l_, r_ = m.click_mode()
        return {"left": l_, "right": r_}
    if name == "abs":
        return bool(m.abs_positions())
    if name == "set-down-smoothing":
        return "reduced" if m.set_down_smoothing() else "stock"
    if name == "path":
        return m.motion_path()
    raise CfgError(f"{name} is not part of a preset")


def dump_settings(m, features=None):
    """{name: value} of every preset setting this firmware has. A query that gets no answer is left out.
    features: the firmware features known to be present ("debounce", "lock", "click"); settings that need
    another one are not asked for at all (a failed query on the radio link costs seconds). None asks for everything."""
    out = {}
    for r in registry():
        if not r["preset"]:
            continue
        if features is not None and any(q not in features for q in r["requires"]):
            continue
        try:
            v = read_typed(m, r["name"])
        except CfgError:
            continue
        if v is not None:
            out[r["name"]] = v
    return out


def validate_typed(name, v):
    """Check a preset value against the registry before anything is written; returns it normalised."""
    r = find_setting(name)
    if r is None or not r["preset"]:
        raise CfgError(f"{name!r} is not a preset setting")
    t, bad = r["type"], lambda why: CfgError(f"{name}: {why}")
    if t == "bool":
        if not isinstance(v, bool):
            raise bad("expected true or false")
    elif t == "int":
        if isinstance(v, bool) or not isinstance(v, int) or not r["min"] <= v <= r["max"]:
            raise bad(f"expected a whole number {r['min']}..{r['max']}")
    elif t == "enum":
        v = str(v).lower()
        if v not in r["values"]:
            raise bad(f"expected one of {' '.join(r['values'])}")
        if name == "polling":
            v = int(v)
    elif t == "stages":
        if not isinstance(v, list) or not r["min"] <= len(v) <= r["max"]:
            raise bad(f"expected a list of {r['min']}..{r['max']} stages")
        try:
            v = [fmt_stage(parse_stage(str(x))) for x in v]
        except ValueError:
            raise bad("stages look like 800 or 6400x3200") from None
    elif t == "multi":
        if not isinstance(v, dict) or set(v) != set(DB_NAMES):
            raise bad(f"expected an object with {', '.join(DB_NAMES)}")
        v = {k: str(v[k]) for k in DB_NAMES}
        for x in v.values():
            db_code(x)
    elif name == "speed-click":
        if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, bool) for x in v)):
            raise bad("expected [true, false] style pair")
    elif name == "click-mode":
        if not (isinstance(v, dict) and set(v) == {"left", "right"} and all(x in CLICK_MODES for x in v.values())):
            raise bad(f"expected {{left, right}} each one of {' '.join(CLICK_MODES)}")
    return v


def apply_typed(m, name, v):
    """Write one validated preset value with the same code path as `set`."""
    s = lambda x: [x if isinstance(x, str) else str(x)]
    onoff = lambda b: "on" if b else "off"
    if name == "dpi":
        do_dpi(m, v)
    elif name == "dpi-active":
        if not 1 <= v <= len(m.stages()):
            raise CfgError(f"dpi-active {v}: this profile has {len(m.stages())} stage(s)")
        m.set_active_stage(v)
    elif name == "speed-click":
        do_set(m, name, [onoff(v[0]), onoff(v[1])])
    elif name == "debounce":
        do_set(m, name, [v[k] for k in DB_NAMES])
    elif name == "click-mode":
        do_set(m, "click-left", [v["left"]])
        do_set(m, "click-right", [v["right"]])
    elif isinstance(v, bool):
        do_set(m, name, [onoff(v)])
    else:
        do_set(m, name, s(v))


def text_of(v):
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, dict):
        return ", ".join(f"{k} {x}" for k, x in v.items())
    if isinstance(v, list):
        return " ".join(("on" if x else "off") if isinstance(x, bool) else str(x) for x in v)
    return str(v)


def preset_dir():
    import os
    if os.environ.get("KO1_PRESETS"):
        return os.environ["KO1_PRESETS"]
    base = os.environ.get("APPDATA") if os.name == "nt" else os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base or ".", "ko1", "presets")


def preset_path(arg, must_exist=True):
    """A preset name (looked up in the presets folder) or a path to a .json file."""
    import os, re
    if os.sep in arg or "/" in arg or arg.lower().endswith(".json"):
        path = arg
    else:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", arg):
            raise CfgError("a preset name is letters, digits, . _ - only (or give a path to a .json file)")
        path = os.path.join(preset_dir(), arg + ".json")
    if must_exist and not os.path.exists(path):
        raise CfgError(f"no preset {arg!r} (looked for {path}); `ko1 cfg preset list` shows the saved ones")
    return path


def make_preset(m, name=None):
    cfg = schema()
    d = {"ko1_preset": PRESET_FORMAT, "schema_version": cfg["schema_version"], "schema": cfg["hash"]}
    if name:
        d["name"] = name
    d["settings"] = dump_settings(m)
    return d


def load_preset_file(path):
    import json
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise CfgError(f"cannot read preset {path}: {e}") from None
    if not isinstance(d, dict) or d.get("ko1_preset") != PRESET_FORMAT or not isinstance(d.get("settings"), dict):
        raise CfgError(f"{path} is not a ko1 preset (format {PRESET_FORMAT})")
    return d


def do_apply(m, preset, dry_run=False, only=(), skip=(), out=print):
    """Write a preset's settings to the selected profile. Settings already equal are not written (no needless
    flash writes); settings this firmware does not have are skipped; nothing is written if any value is invalid.
    Returns the number of failures."""
    import contextlib, io
    todo, notes = {}, []
    for name, v in preset["settings"].items():
        r = find_setting(name)
        if r is None or not r["preset"]:
            notes.append((name, "skipped: unknown setting (a newer preset?)"))
            continue
        if (only and r["name"] not in only) or r["name"] in skip:
            continue
        todo[r["name"]] = validate_typed(name, v)      # raises before any write
    sc, cm = todo.get("speed-click"), todo.get("click-mode")
    if sc is not None and not all(sc) and cm is not None and (cm["left"] != "stock" or cm["right"] != "stock"):
        raise CfgError("this preset has Speed Click off and a fast or safe click mode, which does not work: "
                       "set speed-click on or click-mode stock in it")
    now = dump_settings(m)
    fail = 0
    for r in registry():
        n = r["name"]
        if n not in todo:
            continue
        if n not in now:
            notes.append((n, "skipped: this firmware does not have it"))
        elif now[n] == todo[n]:
            notes.append((n, f"unchanged ({text_of(now[n])})"))
        elif dry_run:
            notes.append((n, f"would change {text_of(now[n])} -> {text_of(todo[n])}"))
        else:
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    apply_typed(m, n, todo[n])
                notes.append((n, f"{text_of(now[n])} -> {text_of(todo[n])}  OK"))
            except (CfgError, SystemExit) as e:
                fail += 1
                notes.append((n, f"FAILED: {e if isinstance(e, CfgError) else buf.getvalue().strip().splitlines()[-1:]}"))
    w = max((len(n) for n, _ in notes), default=0)
    for n, t in notes:
        out(f"  {n:<{w}s} : {t}")
    if dry_run:
        out("(dry run: nothing was written)")
    return fail


def do_preset(m, action, name, out=print):
    import json, os
    if action == "list":
        d = preset_dir()
        names = sorted(f[:-5] for f in os.listdir(d) if f.endswith(".json")) if os.path.isdir(d) else []
        out(f"presets in {d}:" if names else f"no presets yet in {d}; `ko1 cfg preset save NAME` makes one")
        for n in names:
            out(f"  {n}")
        return
    if not name:
        raise CfgError(f"preset {action} needs a name")
    if action == "save":
        path = preset_path(name, must_exist=False)
        d = make_preset(m, name if os.sep not in name and not name.endswith(".json") else None)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)
            f.write("\n")
        out(f"saved profile {m.profile} ({len(d['settings'])} settings) to {path}")
    elif action == "show":
        out(json.dumps(load_preset_file(preset_path(name)), indent=2))
    elif action == "delete":
        path = preset_path(name)
        os.remove(path)
        out(f"deleted {path}")


CLICK_MODES = ("stock", "fast", "safe")


# ---- button-pin logger layout (out/stats_patch.py: PL_*)
PL_PINS = (0x05, 0x01, 0x08, 0x49, 0x4B, 0x4A, 0x43, 0x45, 0x29, 0x27, 0x23, 0x22)       # port * 32 + pin
PL_NAMES = tuple(f"P{p >> 5}.{p & 31:02d}" for p in PL_PINS)
PL_SHIFT = (0, 9, 19)
PL_BIT = {PL_NAMES[i]: PL_SHIFT[p >> 5] + (p & 31) for i, p in enumerate(PL_PINS)}
PL_BIT["L rep"], PL_BIT["R rep"] = 2, 3                 # the firmware's own "button reported as pressed" bits (left, right)
PL_COLS = PL_NAMES + ("L rep", "R rep")
PL_RING_AT, PL_ENTRIES, PL_BYTES = 12, 19, 165
# pin scan (ABLODLOCKDBPINSCAN; layout as out/stats_patch.py PS_*): 0 armed, 1 mode, 4..7 ticks, 8..23 last levels, 24..39 connected pins, 40.. counters
PS_PORTS, PS_NPINS = (0, 1, 2, 6), (12, 12, 12, 14)
PS_TS, PS_LAST, PS_TOUCH, PS_CNT, PS_BYTES = 4, 8, 24, 40, 104
PS_MODES = {"readonly": 0, "connect": 1, "pullup": 2}
PS_RUNS = "pinscan_runs.json"
PS_MOTION_MIN = 50                 # MOTION changes nearly every tick while moving (thousands in a few seconds); fewer changes than this is something else
PS_STABLE = (0, 1, 2, 3) + tuple(range(PS_TOUCH, PS_CNT))      # bytes that hold still while the scan counts


def pinscan_connected(raw):
    """Names of the pins the running scan connected (the masks are cleared when it stops: read them before)."""
    return [f"P{port}.{p:02d}" for k, (port, np_) in enumerate(zip(PS_PORTS, PS_NPINS))
            for p in range(np_) if int.from_bytes(raw[PS_TOUCH + 4 * k:PS_TOUCH + 4 * k + 4], "little") >> p & 1]


def pinscan_decode(raw):
    """{"ticks", "mode", "counts": {pin: changes}, "levels": {pin: 0/1}, "connected": [pins]} for every pin of the scanned ports."""
    ticks = int.from_bytes(raw[PS_TS:PS_TS + 4], "little")
    counts, levels = {}, {}
    for k, (port, np_) in enumerate(zip(PS_PORTS, PS_NPINS)):
        last = int.from_bytes(raw[PS_LAST + 4 * k:PS_LAST + 4 * k + 4], "little")
        for p in range(np_):
            name = f"P{port}.{p:02d}"
            counts[name] = raw[PS_CNT + 16 * k + p]
            levels[name] = last >> p & 1
    return {"ticks": ticks, "mode": raw[1], "counts": counts, "levels": levels, "connected": pinscan_connected(raw)}


def pinscan_text(run, slot_us):
    secs = run["ticks"] * slot_us / 1e6
    mode = {v: k for k, v in PS_MODES.items()}.get(run["mode"], "?")
    lines = [f"run '{run.get('label', '')}': {run['ticks']} ticks ({secs:.1f} s), mode {mode}, {len(run['connected'])} pins connected by the scan for the run"]
    if run["connected"]:
        lines.append("connected for the run: " + " ".join(run["connected"]))
    moved = [(n, c) for n, c in run["counts"].items() if c]
    if not run["ticks"]:
        lines.append("no ticks counted: the hook never ran (is the mouse awake and reading the sensor?)")
    if not moved:
        lines.append("no pin changed level")
    else:
        lines.append(f"{'pin':>6s} {'changes':>8s}  level  connected")
        for n, c in moved:
            lines.append(f"{n:>6s} {c if c < 255 else '255+':>8}  {run['levels'][n]:>5d}  {'yes' if n in run['connected'] else ''}")
    return lines


def pinscan_diff_text(runs):
    """One column per saved run; the pins that changed in any run. A pin that changed in every run labelled moving* and in no run labelled
    idle* is marked as the MOTION candidate."""
    if not runs:
        return ["no saved runs: `ko1 cfg pinscan show --label moving` (or idle) after each run"]
    pins = [n for n in runs[0]["counts"] if any(r["counts"].get(n) for r in runs)]
    mov = [i for i, r in enumerate(runs) if r.get("label", "").lower().startswith("mov")]
    idl = [i for i, r in enumerate(runs) if r.get("label", "").lower().startswith("idle")]
    head = f"{'pin':>6s} " + " ".join(f"{(str(i + 1) + ':' + r.get('label', ''))[:9]:>9s}" for i, r in enumerate(runs)) + "  verdict"
    lines = [head]
    for n in pins:
        cs = [r["counts"].get(n, 0) for r in runs]
        if mov and idl and all(cs[i] >= PS_MOTION_MIN for i in mov) and not any(cs[i] for i in idl):
            v = "MOTION candidate: changes when moving, never when idle"
        elif mov and idl and all(cs[i] for i in mov) and not any(cs[i] for i in idl):
            v = f"moving only, but too rare for MOTION (under {PS_MOTION_MIN} per run: a contact or the wheel)"
        elif all(cs):
            v = "changes in every run (not motion: LED, PWM, a floating input)"
        elif mov and idl and any(cs[i] for i in idl):
            v = "changes when idle too"
        else:
            v = ""
        lines.append(f"{n:>6s} " + " ".join(f"{(c if c < 255 else '255+'):>9}" for c in cs) + f"  {v}")
    if not pins:
        lines.append("no pin changed in any run")
    if not (mov and idl):
        lines.append("label runs 'moving' and 'idle' (show --label ...) to get a verdict")
    return lines


RL_BYTES, RL_SUM, RL_H0, RL_RING, RL_EVT = 168, 20, 32, 136, 3
RL_CLASSES = ("ack", "miss", "idle")


def radiolog_decode(raw):
    """(slots counted, {class: [17 counts for e2 = -8..+8]}, [(slot low 16 bits, e2, class)] oldest first, {class: sum of e1})
    from radiolog_read()."""
    slots = int.from_bytes(raw[4:8], "little")
    sums = {name: int.from_bytes(raw[RL_SUM + 4 * cls:RL_SUM + 4 * cls + 4], "little", signed=True)
            for cls, name in ((0, "idle"), (1, "ack"), (2, "miss"))}
    hist = {}
    for cls, name in ((1, "ack"), (2, "miss"), (0, "idle")):
        o = RL_H0 + 34 * cls
        hist[name] = [int.from_bytes(raw[o + 2 * i:o + 2 * i + 2], "little") for i in range(17)]
    head = raw[1] & 7
    ev = []
    for k in range(8):
        v = int.from_bytes(raw[RL_RING + 4 * ((head + k) & 7):RL_RING + 4 * ((head + k) & 7) + 4], "little")
        if v:
            e2 = (v >> 16) & 0xFF
            ev.append((v & 0xFFFF, e2 - 256 if e2 > 127 else e2, ("idle", "ack", "miss")[min((v >> 24) & 3, 2)]))
    return slots, hist, ev, sums


def radiolog_text(raw, rate=1000):
    slots, hist, ev, sums = radiolog_decode(raw)
    if not slots:
        return ["no slot ends logged: start the log, then move the mouse (the radio must be linked)"]
    lines = [f"{slots} slot ends counted. e2 = change of the step between consecutive slot ends and the mouse's own read timer (us),",
             "timed at the start of the slot-end interrupt. A slot grid that runs free against that timer keeps e2 at 0 or +-1",
             "(clock drift plus interrupt jitter); a correction toward the dongle shows up as occasional larger values.",
             "Counts by e2 (clipped at +-8), per outcome of the slot:", "",
             "       " + " ".join(f"{v:>6d}" if v else f"{'0':>6s}" for v in range(-8, 9)).replace("     0", "     0")]
    lines[-1] = f"{'e2':>6s} " + " ".join(f"{v:>+6d}" for v in range(-8, 9)) + "     total   |e2|<=1"
    for name in RL_CLASSES:
        h = hist[name]
        tot = sum(h)
        near = sum(h[7:10])
        lines.append(f"{name:>6s} " + " ".join(f"{c:>6d}" for c in h) + f"  {tot:>8d}   {100.0 * near / tot:5.1f}%" if tot else f"{name:>6s} (none)")
    half = 500000.0 / rate                                        # the grid advances half a read period per slot
    lines += ["", f"net drift of the slot grid against the read timer (sum of the step minus {half:.0f} us, per slot; {rate} Hz assumed):"]
    for name in RL_CLASSES:
        n = sum(hist[name])
        if n:
            lines.append(f"  {name:>5s}: {sums[name] / n:+.3f} us per slot  ({sums[name] / n / half * 1e6:+.0f} ppm), over {n} slots")
    if ev:
        lines += ["", f"last {len(ev)} larger changes (|e2| > {RL_EVT}), oldest first:"]
        lines += [f"  slot {sl:>5d} (low 16 bits)  e2 {e2:+d} us  after a slot with outcome {cls}" for sl, e2, cls in ev]
    else:
        lines += ["", f"no change larger than {RL_EVT} us was logged."]
    return lines


def pinlog_decode(raw, slot_us=1000.0):
    """(entries, current tick count): entries = [(count, state)] in time order from the dump of pinlog_read()."""
    ts_now = int.from_bytes(raw[8:12], "little")
    ents = []
    for i in range(PL_ENTRIES):
        o = PL_RING_AT + 8 * i
        if o + 8 > len(raw):
            break
        state, ts = int.from_bytes(raw[o:o + 4], "little"), int.from_bytes(raw[o + 4:o + 8], "little")
        if ts:
            ents.append((ts, state))
    ents.sort()
    return ents, ts_now


def pinlog_text(raw, slot_us=1000.0):
    ents, ts_now = pinlog_decode(raw, slot_us)
    if not ents:
        return [f"no changes logged ({ts_now} sensor ticks counted since `start`"
                + ("; the logger never ran: is the mouse in the state that runs the report timer?)" if not ts_now else ")")]
    lines = [f"{len(ents)} state changes in {ts_now} ticks (one tick = {slot_us:.0f} us); pins as 1 = high, 0 = low"]
    lines.append(f"{'t (us)':>9s}  " + " ".join(f"{n:>5s}" for n in PL_COLS) + "   changed")
    prev = None
    t0 = ents[0][0]
    for ts, st in ents:
        lv = {n: (st >> PL_BIT[n]) & 1 for n in PL_COLS}
        ch = [] if prev is None else [f"{n} {prev[n]}->{lv[n]}" for n in PL_COLS if lv[n] != prev[n]]
        lines.append(f"{(ts - t0) * slot_us:9.0f}  " + " ".join(f"{lv[n]:>5d}" for n in PL_COLS) + "   " + (", ".join(ch) if prev else "(first state)"))
        prev = lv
    return lines


def pincfg_text(cfg):
    """PIN_CNF fields (nRF layout, H): DIR bit 0 (1 = output), INPUT bit 1 (0 = buffer connected), PULL bits 2-3 (1 down, 3 up),
    SENSE bits 16-17 (2 high, 3 low)."""
    lines = [f"{'pin':>6s}  {'PIN_CNF':>10s}  dir   input buffer  pull   sense"]
    for n, v in cfg.items():
        if n.startswith("_"):
            continue
        lines.append(f"{n:>6s}  {v:#010x}  {'out' if v & 1 else 'in ':3s}   {'disconnected' if v & 2 else 'connected   '}  "
                     f"{('none', 'down', '?', 'up')[(v >> 2) & 3]:5s}  {('off', '?', 'high', 'low')[(v >> 16) & 3]}")
    return lines


# ---- slam test (ABLODLOCKDBPINLOG): guided captures of slams, clicks in the air and clicks on the pad, one event per capture, and the comparison that decides
# how anti-slam can tell a slam from a raised click (out/analysis/anti_slam.md, section 6). Levels (README_pinlog.md, measured): NC low at rest, high when the leaf
# leaves it; NO high at rest, low when the leaf reaches it.
SLAM_BUTTONS = {"L": ("P0.08", "P0.05"), "R": ("P2.10", "P2.09")}       # (NC, NO)
SLAM_BOTH_MS = 2.0                                                        # presses on both buttons this close together count as one event on both
SLAM_GROUPS = {
    "slam": ("Slam, no finger on the buttons",
             "Fingers OFF both buttons. Lift the mouse 5-10 cm and drop it flat onto the pad (every other one: a fast flick that ends in a hard set-down, "
             "the way it happens in game). Then let go of the mouse."),
    "air": ("Click in the air",
            "Hold the mouse a few cm above the pad and keep it still. Click LEFT once (mix normal clicks and your quickest taps). Keep it in the air until "
            "you have pressed Enter."),
    "pad": ("Click on the pad",
            "Mouse on the pad. Click LEFT once (mix normal clicks and your quickest taps)."),
}


def slam_capture(raw, slot_us):
    """One capture -> {button: [press]}, plus the capture's facts. A press is one opening of NC: start / end tick (end None: still open when the capture
    ended), whether NO closed during it (a full throw), the NC-to-NO travel and the time NO stayed closed. Starts from the rest levels (the capture is
    started with no button held)."""
    ents, ts_now = pinlog_decode(raw, slot_us)
    out = {"changes": max(len(ents) - 1, 0), "ring_full": len(ents) >= PL_ENTRIES, "ticks": ts_now, "odd": [], "rep": {"L": False, "R": False}}
    for b, (nc, no) in SLAM_BUTTONS.items():
        lnc, lno, cur, presses = 0, 1, None, []
        for ts, st in ents:
            vnc, vno = (st >> PL_BIT[nc]) & 1, (st >> PL_BIT[no]) & 1
            if vnc and not lnc:
                cur = {"start": ts, "end": None, "full": False, "travel": None, "no_ticks": 0, "_no": None}
            if not vno and lno:
                if cur is None:
                    out["odd"].append(f"{b}: NO closed with NC at rest")
                else:
                    cur["full"] = True
                    cur["_no"] = ts
                    if cur["travel"] is None:
                        cur["travel"] = ts - cur["start"]
            if vno and not lno and cur is not None and cur["_no"] is not None:
                cur["no_ticks"] += ts - cur["_no"]
                cur["_no"] = None
            if not vnc and lnc and cur is not None:
                cur["end"] = ts
                presses.append(cur)
                cur = None
            if (st >> PL_BIT[b + " rep"]) & 1:
                out["rep"][b] = True
            lnc, lno = vnc, vno
        if cur is not None:
            presses.append(cur)
        for p in presses:
            if p["_no"] is not None:
                p["no_ticks"] += (p["end"] if p["end"] is not None else ts_now) - p["_no"]
            del p["_no"]
            p["ms"] = ((p["end"] if p["end"] is not None else ts_now) - p["start"]) * slot_us / 1000
            p["held"] = p["end"] is None
            p["travel_ms"] = None if p["travel"] is None else p["travel"] * slot_us / 1000
            p["no_ms"] = p["no_ticks"] * slot_us / 1000
        out[b] = presses
    firsts = [out[b][0]["start"] for b in SLAM_BUTTONS if out[b]]
    out["both_ms"] = abs(firsts[0] - firsts[1]) * slot_us / 1000 if len(firsts) == 2 else None
    return out


def slam_line(c):
    """One capture as a line."""
    if not c["L"] and not c["R"]:
        return f"no press ({c['changes']} pin changes)"
    parts = []
    for b in SLAM_BUTTONS:
        for p in c[b]:
            parts.append(f"{b} {'full' if p['full'] else 'NC only'} {p['ms']:.2f} ms" + (" (still held at the end)" if p["held"] else "")
                         + (f", travel {p['travel_ms']:.2f} ms, NO closed {p['no_ms']:.2f} ms" if p["full"] else ""))
    s = "; ".join(parts)
    if c["both_ms"] is not None:
        s += f"; both buttons, {c['both_ms']:.2f} ms apart"
    if c["rep"]["L"] or c["rep"]["R"]:
        s += "; stock reported a click"
    if c["ring_full"]:
        s += "; ring full: later changes lost"
    return s + ("; " + ", ".join(c["odd"]) if c["odd"] else "")


def _stats(v):
    v = sorted(v)
    return f"min {v[0]:.2f}, median {v[len(v) // 2]:.2f}, max {v[-1]:.2f} ms (n {len(v)})" if v else "none"


def slam_summary(caps):
    """caps: [(group, capture)] -> lines: per group what the presses looked like, then the three questions of out/analysis/anti_slam.md section 6."""
    by = {g: [c for g_, c in caps if g_ == g] for g in SLAM_GROUPS}
    L = []
    for g, cs in by.items():
        if not cs:
            continue
        pr = [p for c in cs for b in SLAM_BUTTONS for p in c[b]]
        hit = [c for c in cs if c["L"] or c["R"]]
        L += [f"{SLAM_GROUPS[g][0]} ({len(cs)} captures)",
              f"  with a press: {len(hit)}   full throw (NO closed): {sum(any(p['full'] for b in SLAM_BUTTONS for p in c[b]) for c in cs)}   "
              f"NC only: {sum(bool(c['L'] or c['R']) and not any(p['full'] for b in SLAM_BUTTONS for p in c[b]) for c in cs)}   "
              f"both buttons within {SLAM_BOTH_MS:g} ms: {sum(c['both_ms'] is not None and c['both_ms'] <= SLAM_BOTH_MS for c in cs)}   "
              f"stock reported a click: {sum(c['rep']['L'] or c['rep']['R'] for c in cs)}",
              f"  NC open (press length): {_stats([p['ms'] for p in pr if not p['held']])}",
              f"  NO closed: {_stats([p['no_ms'] for p in pr if p['full']])}",
              f"  travel NC -> NO: {_stats([p['travel_ms'] for p in pr if p['full']])}"]
        if any(c["ring_full"] for c in cs):
            L.append(f"  {sum(c['ring_full'] for c in cs)} capture(s) filled the ring: their later changes are lost")
    slam = by["slam"]
    clicks = [c for g in ("air", "pad") for c in by[g]]
    if not slam or not clicks:
        return L + ["", "the comparison needs slams and clicks (air or pad)"]
    sp_ = [p for c in slam for b in SLAM_BUTTONS for p in c[b]]
    full = [p for p in sp_ if p["full"]]
    L += ["", "What it says:"]
    if not sp_:
        L.append(f"  no slam closed a contact in {len(slam)} drops: on this mouse and surface the phantom clicks need something else (the flick itself, a higher drop)")
        return L
    L.append(f"  1. full throws: {len(full)} of {len(sp_)} slam presses closed NO. "
             + ("Safe mode already rejects every slam seen here." if not full else
                "Safe mode alone is not enough; fast mode reports all of them."))
    cp = [max((p for b in SLAM_BUTTONS for p in c[b]), key=lambda p: p["ms"]) for c in clicks if c["L"] or c["R"]]
    sl = [p["ms"] for p in (full or sp_) if not p["held"]]
    if cp and sl:
        lo = min(p["ms"] for p in cp)
        hi = max(sl)
        if hi < lo:
            L.append(f"  2. length separates them: the longest slam press is {hi:.2f} ms, the shortest real click {lo:.2f} ms. A press in the air could be reported "
                     f"once it has lasted N = {(hi + lo) / 2:.1f} ms (midway) instead of waiting for the landing.")
        else:
            L.append(f"  2. length does not separate them: slam presses up to {hi:.2f} ms, real clicks from {lo:.2f} ms "
                     f"({sum(p['ms'] <= hi for p in cp)} of {len(cp)} clicks are no longer than the longest slam). Holding until the landing stays the safe rule.")
    both_s = sum(c["both_ms"] is not None and c["both_ms"] <= SLAM_BOTH_MS for c in slam if c["L"] or c["R"])
    both_c = sum(c["both_ms"] is not None and c["both_ms"] <= SLAM_BOTH_MS for c in clicks)
    n_s = sum(bool(c["L"] or c["R"]) for c in slam)
    L.append(f"  3. both buttons at once: {both_s} of {n_s} slams, {both_c} of {len(clicks)} clicks. "
             + ("A usable sign of a slam." if n_s and both_s * 2 >= n_s and not both_c else "Not a reliable sign on its own."))
    return L


def slamtest(m, groups, count, rate, ask=input, say=print, save=None):
    """The guided session: for each group, `count` captures of one event each. ask(prompt) -> answer ('' go on, r redo, s skip, q stop)."""
    import json
    slot_us = 1000000.0 / rate
    caps, raw_all = [], []
    say(f"slam test: {count} capture(s) each of {', '.join(groups)}; polling {rate} Hz (one tick = {slot_us:.0f} us)")
    if rate < 8000:
        say("  for the finest timing set 8 kHz first: ko1 cfg set polling 8000")
    try:
        for g in groups:
            title, how = SLAM_GROUPS[g]
            say(f"\n== {title}\n   {how}")
            k = 0
            while k < count:
                a = ask(f"[{title} {k + 1}/{count}] Enter to start (s skip, q stop): ").strip().lower()
                if a == "q":
                    raise KeyboardInterrupt
                if a == "s":
                    k += 1
                    continue
                m.pinlog_start()
                a = ask("   logging: do it now, then press Enter (r redo): ").strip().lower()
                m.pinlog_stop()
                raw = m.pinlog_read()
                if a == "r":
                    continue
                c = slam_capture(raw, slot_us)
                say("   " + slam_line(c))
                caps.append((g, c))
                raw_all.append({"group": g, "raw": raw.hex()})
                k += 1
    except (KeyboardInterrupt, EOFError):
        say("\nstopped early")
    if save:
        if os.path.exists(save):
            save = time.strftime(os.path.splitext(save)[0] + "-%Y%m%d-%H%M%S.json")       # never overwrite an earlier session
        json.dump({"rate": rate, "captures": raw_all}, open(save, "w"), indent=1)
        say(f"raw captures saved to {save} (`ko1 cfg slamtest --from {save}` prints the summary again)")
    say("")
    for line in slam_summary(caps):
        say(line)
    return caps


def slamtest_from(paths, say=print):
    """Saved sessions (one path or several) -> the summary of all their captures together."""
    import json
    caps = []
    for path in ([paths] if isinstance(paths, str) else paths):
        d = json.load(open(path))
        caps += [(c["group"], slam_capture(bytes.fromhex(c["raw"]), 1000000.0 / d["rate"])) for c in d["captures"]]
    for line in slam_summary(caps):
        say(line)
    return caps


HD_SET = ("fps", "lock", "lock-lead", "lock-track", "abs", "set-down-smoothing", "path", "click-mode", "click-left", "click-right", "debounce", "debounce-pre", "debounce-post", "debounce-plock",
          "debounce-relock", "stats")


def fps_short(d):
    f = d["fps"]
    if f is None:                                      # on/off-only build
        return "20k" if d["hyperfps"] else "stock"
    return "stock" if f == "stock" else FPS_PRESETS[f][0]


def do_set_hd(m, name, values, apply=True):
    """The hyperdrako settings, inline with the panel ones: set fps|lock|lock-lead|debounce...|stats."""
    one = lambda: values[0] if len(values) == 1 else (_ for _ in ()).throw(
        CfgError(f"set {name} takes one value"))
    if name == "fps":
        want = one().strip().lower()
        idx = None if want == "stock" else fps_index(want)
        old = fps_short(m.click_debounce())
        d = m.fps_set(idx)
        new = fps_short(d)
        print(f"fps: {old} -> {new}  OK  ({'stock: each mode its own' if new == 'stock' else fps_text(fps_index(new))}; "
              "saved on the mouse)")
        if apply:
            print(m.hyperfps_apply(d["hyperfps"]) if d["fps"] is None else
                  m.fps_apply(None if d["fps"] == "stock" else d["fps"]))
    elif name == "lock":
        on = parse_bool(one())
        old = m.lock_status()[0]
        new = m.lock_switch(on)
        print(f"lock: {'on' if old else 'off'} -> {'on' if new else 'off'}  "
              f"{'OK' if new == on else 'MISMATCH'}  ({m.lock_persistence()})")
    elif name == "lock-track":
        on = parse_bool(one())
        new = m.lock_track(on)
        print(f"lock-track: {'on' if new else 'off'}  {'OK' if new == on else 'MISMATCH'}  ({'saved on the mouse' if m.lock_switches() is not None else 'live only: off after power-up'})")
    elif name == "abs":
        on = parse_bool(one())
        new = m.abs_positions(on)
        print(f"abs: {'on' if new else 'off'}  {'OK' if new == on else 'MISMATCH'}  (saved on the mouse)"
              + ("\n  the receiver must be running patched_RXABS_RAD.hex: a stock receiver reads the totals as movement" if new else ""))
    elif name == "path":
        v = one().lower()
        if v not in ("thread", "direct"):
            raise CfgError("path is thread or direct")
        new = m.motion_path(v == "direct")
        print(f"path: {new}  {'OK' if new == v else 'MISMATCH'}  (saved on the mouse; "
              + ("the read-timer interrupt runs the motion callback itself, wireless only)" if new == "direct" else "stock: a thread runs the motion callback)"))
    elif name == "set-down-smoothing":
        v = one().lower()
        if v not in ("stock", "reduced"):
            raise CfgError("set-down-smoothing is stock or reduced")
        new = m.set_down_smoothing(v == "reduced")
        print(f"set-down-smoothing: {'reduced' if new else 'stock'}  {'OK' if new == (v == 'reduced') else 'MISMATCH'}  (saved on the mouse; "
              + ("2 kHz and up: sensor page 0x0C reg 0x4D = 0x02, as the 1 kHz script writes it)" if new else "2 kHz and up: the firmware's 0x90)"))
    elif name in ("click-mode", "click-left", "click-right"):
        v = one().lower()
        if v not in CLICK_MODES:
            raise CfgError(f"{name} is stock, fast or safe")
        btn = {"click-mode": "both", "click-left": "left", "click-right": "right"}[name]
        l_, r_ = m.click_mode(btn, v)
        ok = (l_ == v or btn == "right") and (r_ == v or btn == "left")
        print(f"{name}: left {l_}, right {r_}  {'OK' if ok else 'MISMATCH'}  (saved on the mouse)")
        couple_after_click_mode(m)
    elif name == "lock-lead":
        try:
            us = int(one())
        except ValueError:
            raise CfgError("lock-lead is a number of microseconds, 0..252 (every us up to 127 on the click build, "
                           "else steps of 4)") from None
        old = m.lock_status()[1]
        new = m.lock_lead(us)
        fine = us < 128 and m.lock_switches() is not None
        print(f"lock-lead: {old} us -> {new} us  {'OK' if new == (us if fine else us - us % 4) else 'MISMATCH'}  "
              f"({m.lock_persistence()})")
    elif name == "debounce" or name.startswith("debounce-"):
        note = db_floor_note(values)
        if note:
            print(note)
    if name == "debounce":
        if len(values) == 1 and values[0].lower() in ("stock", "default"):
            todo = [(k, db_code(values[0])) for k in DB_NAMES]
        elif len(values) == 4:
            todo = [(k, db_code(v)) for k, v in zip(DB_NAMES, values)]
        else:
            raise CfgError("set debounce PRE POST PLOCK RELOCK (ms 0..100, 'stock' or 'default' each), "
                           "or set debounce stock|default")
        d = None
        for k, c in todo:
            d = m.debounce_set(k, c)
        for line in db_lines(d):
            print(line)
        print("(saved on the mouse: kept after power-off; factory reset in the panel clears it)")
    elif name.startswith("debounce-"):
        k = name[len("debounce-"):]
        d = m.debounce_set(k, db_code(one()))
        for line in db_lines(d):
            print(line)
    elif name == "stats":
        on = parse_bool(one())
        print(f"stats: counting {'on' if m.stats_switch(on) else 'off'} (resets to off at power-up)")


def hd_get(m, name):
    """Values for `get` of the hyperdrako settings (None if the name is not one)."""
    if name == "fps":
        d = m.click_debounce()
        f = fps_short(d)
        return f if f == "stock" else f"{f}: {fps_text(fps_index(f))}"
    if name == "lock":
        on, lead = m.lock_status()
        return f"{'on' if on else 'off'}, lead {lead} us"
    if name == "lock-lead":
        return f"{m.lock_status()[1]} us"
    if name == "lock-track":
        return "on" if m.lock_track() else "off"
    if name == "abs":
        return "on" if m.abs_positions() else "off"
    if name == "set-down-smoothing":
        return "reduced" if m.set_down_smoothing() else "stock"
    if name == "path":
        return m.motion_path()
    if name in ("click-mode", "click-left", "click-right"):
        l_, r_ = m.click_mode()
        return {"click-left": l_, "click-right": r_}.get(name, f"left {l_}, right {r_}")
    if name == "debounce":
        return "\n".join(db_lines(m.click_debounce()))
    if name.startswith("debounce-") and name[len("debounce-"):] in DB_NAMES:
        x = m.click_debounce()[name[len("debounce-"):]]
        src = "stock" if x["raw"] == 255 else "default" if x["raw"] == 0 else "set"
        return f"{fmt_ms(x['us'])} ({src}; stock {x['stock_ms']} ms)"
    return None


SET_ALIASES = {"ce": "competition", "set-down": "set-down-smoothing"}       # short names accepted by set/get


def do_set(m, name, value):
    name = SET_ALIASES.get(name, name)
    if isinstance(value, (list, tuple)):
        if name in HD_SET:
            return do_set_hd(m, name, list(value))
        if name == "speed-click":
            value = [" ".join(value)]
        if len(value) != 1:
            raise CfgError(f"set {name} takes one value")
        value = value[0]
    if name == "polling":
        hz = int(value)
        if hz not in POLL_CODE:
            raise CfgError(f"polling must be one of {sorted(POLL_CODE)}")
        want = hz; old = m.polling(); m.set_polling(hz); new = settle(m.polling, want)
    elif name == "lod":
        v = float(value.lower().replace("mm", "").strip())
        if v not in (0.7, 1.0, 2.0):
            raise CfgError("lod must be 0.7, 1 or 2 (mm). These are the only three values the "
                           "v1.9 firmware implements; any other code is treated as 1 mm or ignored.")
        want = v if v < 1 else int(v); old = m.lod(); m.set_lod(v); new = settle(m.lod, want)
    elif name == "lod-raw":
        v = parse_lod_raw(value)
        want = v; old = m.lod_raw(); m.set_lod_raw(v); new = settle(m.lod_raw, want)
        print(f"lod-raw: saved; sensor 0x18:0x7A <- {lod_raw_effect(v)}  (values below 0x80 need the "
              "v3 LOD research build)")
        want, old, new = f"{want:#04x}", f"{old:#04x}", f"{new:#04x}"
    elif name == "lod-mm":
        try:
            mm = float(value.lower().replace("mm", "").strip())
        except ValueError:
            raise CfgError(f"lod-mm expects a number of millimetres such as 1.5, got {value!r}") from None
        v = lod_mm_to_code(mm)
        want = v; old = m.lod_raw(); m.set_lod_raw(v); new = settle(m.lod_raw, want)
        print(f"lod-mm {mm:g}: saved raw {v:#04x} (estimate ~{lod_code_to_mm(v):.1f} mm from the two-point fit "
              "mm = 0.5 + 0.1*t; not measured)")
        if mm > 3.0:
            print("note: above ~3 mm the estimate is meaningless; the sensor's optics cut off first.")
        want, old, new = f"{want:#04x}", f"{old:#04x}", f"{new:#04x}"
    elif name in BOOLS:
        on = parse_bool(value)
        want = on; old = m.flag(name); m.set_flag(name, on); new = settle(lambda: m.flag(name), want)
    elif name == "speed-click":
        parts = str(value).replace(",", " ").split()
        if len(parts) == 1:
            want = (parse_bool(parts[0]),) * 2
        elif len(parts) == 2:
            want = (parse_bool(parts[0]), parse_bool(parts[1]))
        else:
            raise CfgError("speed-click takes on|off (both buttons) or two values, e.g. 'on off'")
        old = m.speed_click(); m.set_speed_click(*want); new = settle(m.speed_click, want)
        f2 = lambda t: " ".join("on" if x else "off" for x in t) if t[0] != t[1] else ("on" if t[0] else "off")
        status = "OK" if new == want else f"MISMATCH (asked {f2(want)})"
        print(f"speed-click: {f2(old)} -> {f2(new)}  {status}")
        if new != want:
            sys.exit(2)
        if not all(new):
            couple_after_speed_click(m)
        return
    elif name == "angle-tune":
        v = int(value)
        if not -30 <= v <= 30:
            raise CfgError("angle-tune must be -30..30")
        want = v; old = m.angle_tune(); m.set_angle_tune(v); new = settle(m.angle_tune, want)
    elif name == "sleep":
        minutes = int(value)
        if not 1 <= minutes <= 30:
            raise CfgError("sleep is 1..30 minutes (the panel's range)")
        want = minutes * 60; old = m.sleep_seconds(); m.set_sleep(want); new = settle(m.sleep_seconds, want)
    else:
        raise CfgError(f"unknown setting {name!r}; choose from polling lod lod-raw lod-mm angle-tune sleep "
                       + " ".join(BOOLS) + " | hyperdrako: " + " ".join(HD_SET) + "   (ko1 cfg options)")
    fmt = lambda v: ("on" if v else "off") if isinstance(v, bool) else v
    status = "OK" if new == want else f"MISMATCH (asked {fmt(want)})"
    print(f"{name}: {fmt(old)} -> {fmt(new)}  {status}")
    if new != want:
        sys.exit(2)


def parse_lod_raw(value):
    """Raw LOD code saved in the profile. With the LOD research build (v3) every value 0..255 is
    written to sensor reg 0x18:0x7A as-is, except the panel presets 1 (1 mm), 2 (2 mm) and
    0x87 (0.7 mm). Older builds only honour 0x80..0xFF."""
    try:
        v = int(value, 0)
    except ValueError:
        raise CfgError(f"lod-raw expects a byte such as 0x9F, got {value!r}") from None
    if not 0 <= v <= 0xFF:
        raise CfgError("lod-raw must be 0..255 (0x00..0xFF)")
    return v


def lod_raw_effect(v):
    return {1: "1 mm preset (0x85 unless rebuilt with --lod1)",
            2: "2 mm preset (0x8F unless rebuilt with --lod2)",
            0x87: "0x00 (0.7 mm preset)"}.get(v, f"{v:#04x}")


def do_lod_sweep(m, start, stop, step, ask=input):
    """Walk raw LOD values so the user can find the lift-off height they want.
    Restores the original setting unless the user keeps one."""
    orig = m.lod_raw()
    vals = [v for v in range(start, stop + (1 if step > 0 else -1), step) if v != 0x87]
    print(f"current LOD code {orig:#04x}. For each value: lift the mouse slowly with a shim stack / "
          "card under the front and rear feet while moving it, and note where tracking stops.")
    print("keys: Enter = next value, k = keep this value, b = back, q = quit and restore")
    i = 0
    while 0 <= i < len(vals):
        v = vals[i]
        m.set_lod_raw(v)
        got = settle(m.lod_raw, v)
        if got != v:
            raise CfgError(f"mouse reports {got:#04x} after writing {v:#04x}")
        ans = ask(f"  [{i + 1}/{len(vals)}] LOD code {v:#04x} (threshold {v & 0x7F:3d}) > ").strip().lower()
        if ans == "k":
            print(f"kept {v:#04x} on profile {m.profile}. Bake it into the panel's 2 mm button with: "
                  f"ko1 lod spec --base AB --lod2 {v:#04x}")
            return v
        if ans == "q":
            break
        i = i - 1 if ans == "b" and i > 0 else i + 1
    m.set_lod_raw(orig)
    print(f"restored {orig:#04x}")
    return orig


def parse_byte(s, what):
    try:
        v = int(s, 0)
    except ValueError:
        raise CfgError(f"{what} must be a number like 0x4E, got {s!r}") from None
    if not 0 <= v <= 0xFF:
        raise CfgError(f"{what} must be 0..0xFF")
    return v


class _Keys:
    """Non-blocking single-key reader (Windows console or POSIX tty); silently off otherwise."""

    def __init__(self):
        self.mode, self.old = None, None
        try:
            import msvcrt                     # noqa: F401
            self.mode = "win"
        except ImportError:
            try:
                import termios, tty           # noqa: E401
                if sys.stdin.isatty():
                    self.old = termios.tcgetattr(sys.stdin)
                    tty.setcbreak(sys.stdin.fileno())
                    self.mode = "posix"
            except Exception:                 # noqa: BLE001
                self.mode = None

    def get(self):
        if self.mode == "win":
            import msvcrt
            if msvcrt.kbhit():
                return msvcrt.getwch()
        elif self.mode == "posix":
            import select
            if select.select([sys.stdin], [], [], 0)[0]:
                return sys.stdin.read(1)
        return None

    def close(self):
        if self.mode == "posix" and self.old is not None:
            import termios
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self.old)


def do_watch(m, regs, interval, count=None, out=print, keys=None):
    """Live view of page-0 sensor registers (default SQUAL). Lift the mouse slowly and watch
    where the value collapses versus where the cursor stops.  Press a key (e.g. 1..9) to tag
    the following lines with the step you are doing."""
    names = {0x02: "Motion", 0x15: "Observ", 0x07: "SQUAL", 0x08: "RawSum", 0x09: "RawMax", 0x0A: "RawMin", 0x0B: "ShutLo", 0x0C: "ShutHi"}
    single = regs == [0x07]
    keys = keys if keys is not None else _Keys()
    tag = "-"
    if not single:
        m.select_peek(regs[0])
    out("watching " + ", ".join(f"{names.get(r, 'reg')} 0x{r:02X}" for r in regs)
        + "  (press 1-9 to tag the step you are doing, Ctrl-C to stop)")
    n = 0
    t0 = time.time()
    try:
        while count is None or n < count:
            k = keys.get()
            if k and k.strip():
                tag = k.strip()
                out(f"---- step {tag} ----")
            vals = []
            for r in regs:
                if not single:
                    m.select_peek(r)
                    m.sensor_value(); time.sleep(interval / 2)
                m.sensor_value(); time.sleep(interval / 2)
                vals.append(m.sensor_value())
            d = dict(zip(regs, vals))
            line = f"{time.time() - t0:6.1f}s [{tag}] " + "  ".join(
                f"{names.get(r, hex(r))}={v:3d}" for r, v in zip(regs, vals))
            if 0x02 in d:     # PixArt Motion reg: bit7 = motion seen, bit3 = lift flag (firmware decodes it)
                line += "  " + ("MOT " if d[0x02] & 0x80 else "--- ") + ("LIFT" if d[0x02] & 0x08 else "----")
            if 0x02 in d and not d[0x02] & 0x20:
                line += "  MOTION-BIT5-CLEAR(reinit trigger)"
            if 0x15 in d:     # firmware health check wants (obs & 0xF7) == 0xB7, else it re-inits the sensor
                line += "  obs-OK" if (d[0x15] & 0xF7) == 0xB7 else f"  OBS-BAD 0x{d[0x15]:02X} (reinit trigger)"
            if 0x0B in d and 0x0C in d:
                line += f"  Shutter={(d[0x0C] << 8) | d[0x0B]:5d}"
            out(line + "  |" + "#" * (vals[0] * 40 // 255))
            n += 1
    except KeyboardInterrupt:
        pass
    finally:
        keys.close()
        if not single:
            try:
                m.select_peek(0x07)
            except CfgError:
                pass


def _cursor_source():
    """Return a function giving the OS cursor position, or None if unsupported (Windows only)."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
    except (ImportError, AttributeError):
        return None
    pt = wintypes.POINT()

    def pos():
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y
    return pos


LAT_NAMES = {"A": "SPI read + decode (in the interrupt)", "B": "semaphore -> callback (the thread hop)", "C": "the callback's own work", "T": "read tick -> callback done"}


def lat_summary(h):
    """(count, mean us, p50, p90, p99, max bin) of a 12-bin histogram of 10 us bins; percentiles are bin lower edges, the last bin means >= 110 us."""
    n = sum(h)
    if not n:
        return 0, None, None, None, None, None
    mean = sum(c * (10 * i + 5) for i, c in enumerate(h)) / n
    def pct(q):
        acc = 0
        for i, c in enumerate(h):
            acc += c
            if acc >= q * n:
                return 10 * i
    return n, mean, pct(0.5), pct(0.9), pct(0.99), max(i for i, c in enumerate(h) if c) * 10


def do_latstat(m, seconds, reset=False, path=None, out=print, sleep=time.sleep):
    """Zero the histograms (with --reset or when a path is given), collect for `seconds`, read them and print count, mean and percentiles of the four stages. Move the mouse
    the way you play during the window. Use polling rates of 4 kHz and below: at 8 kHz the period is shorter than the longest delays and the stage timestamps overlap."""
    if path is not None:
        out(f"path: {m.lat_path(path)}")
    cur = m.lat_path()
    if reset or path is not None:
        m.lat_hist(reset=True)
    sleep(seconds)
    h = m.lat_hist()
    out(f"path {cur}, window {seconds:g} s (10 us bins; percentiles are bin edges; the last bin is >= 110 us)")
    for name in "ABCT":
        n, mean, p50, p90, p99, mx = lat_summary(h[name])
        if not n:
            out(f"  {name}  {LAT_NAMES[name]:44s} no samples")
            continue
        out(f"  {name}  {LAT_NAMES[name]:44s} n {n:6d}  mean {mean:5.1f} us  p50 {p50:3d}  p90 {p90:3d}  p99 {p99:3d}  max bin {mx}")
    out("  T bins: " + " ".join(f"{c}" for c in h["T"]))
    return h


def do_syncstat(m, seconds, reset=False, out=print, sleep=time.sleep):
    """Read the sync-correction counters twice, `seconds` apart, and report the count and rate in the window. Keep the mouse moving the way you normally play
    for part of it: the dongle only corrects when the frame arrival drifts out of its band."""
    a = m.sync_counters(reset)
    sleep(seconds)
    b = m.sync_counters()
    d = {k: (b[k] - a[k]) & 0xFFFF for k in SYNC_FIELDS if k != "last"}
    rate = d["total"] / seconds if seconds > 0 else 0.0
    out(f"window {seconds:g} s: {d['total']} correction frames ({rate:.2f} per second)")
    out(f"  by value : 40 us {d['c40']}, 50 us {d['c50']}, 100..125 us {d['big']}, other {d['other']}")
    out(f"  last value {b['last']}   counters since reset: total {b['total']}")
    if d["total"] == 0:
        out("  no corrections in the window: the dongle's arrival phase stayed inside its band (or the link/SOF capture was not active)")
    return d


def rxspaceprobe_lines(m):
    """`ko1 cfg rxspaceprobe`: call each marker from the lowest address up; stop at the first wrong answer or no answer (a fault resets the dongle)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"))
    import rx_space_probe as rs
    L = []
    ok = 0
    for k, a in enumerate(rs.MARKS):
        try:
            idx, v, cnt = m.rxspaceprobe_call(k)
        except CfgError as x:
            if k == 0:
                raise
            L.append(f"  {a:#010x}: NO ANSWER ({x}): the call most likely faulted and reset the dongle: flash from here on is not proven usable")
            break
        if cnt != len(rs.MARKS):
            L.append(f"  the dongle reports {cnt} markers, this host expects {len(rs.MARKS)}: a different rxspaceprobe build; stopping")
            break
        if idx != k or v != rs.value(a):
            L.append(f"  {a:#010x}: WRONG ({'refused' if idx == 0xEE else f'index {idx}'}, value {v:#010x}, want {rs.value(a):#010x}): stopping")
            break
        L.append(f"  {a:#010x}: ran, returned {v:#010x}")
        ok += 1
    top = rs.MARKS[ok - 1] + rs.BLOCK if ok else None
    head = (f"space probe: {ok} of {len(rs.MARKS)} markers written and executable" +
            (f"; dongle radio-core flash usable to at least {top:#x} ({top - rs.PAGE_END} bytes past the old limit {rs.PAGE_END:#x})" if ok else ""))
    return [head] + L


def rxcoalesce_text(a, seconds, b):
    """Lines for `ko1 cfg rxcoalesce`: rates over the window (a -> b) and the deepest ring since power-up."""
    d32 = lambda k: (b[k] - a[k]) & 0xFFFFFFFF
    d16 = lambda k: (b[k] - a[k]) & 0xFFFF
    seen = d32("seen")
    L = [f"coalesce: {seen / seconds:.0f} motion reports/s over {seconds:g} s" + ("" if b["ram_ok"] else " (status block not set up yet: no motion since power-up)")]
    if seen:
        L.append(f"  arrived with a report already waiting or on the bus: {d32('behind')} ({d32('behind') / seen * 100:.2f} %); merged {d32('merged')} "
                 f"({d32('merged') / seen * 100:.2f} %); not merged: button edge {d16('edge')}, sum too big {d16('overflow')}")
    L.append(f"  deepest HID ring since power-up: {b['max_depth']} " + ("(only the report on the bus: the host collected every report in time)" if b["max_depth"] <= 1 else
                                                                           "(a backlog formed at least once; with coalesce it stays at 2 for plain motion)"))
    if seen and not d32("merged"):
        L.append("  no merge in this window: with the host on time coalesce does nothing (every byte stock)")
    return L


def rxruler_text(a, seconds, b):
    """Lines for `ko1 cfg rxruler`: the state now (b) and the counters' rates over the window (a -> b)."""
    per = lambda k: ((b[k] - a[k]) & 0xFFFF) / seconds if seconds else 0.0
    L = [f"ruler: {'armed (RADIO CRCOK -> TIMER021)' if b['armed'] else 'NOT armed (no evaluation since power-up, or v8 off)'}" + ("" if b["ram_ok"] else "; RAM block not set up yet")]
    L.append(f"  over {seconds:g} s: samples {per('samples'):.1f}/s on the hardware arrival, age rejects {per('age_rejects'):.1f}/s, re-arms {(b['rearms'] - a['rearms']) & 0xFFFF} (total {b['rearms']})")
    if b["ram_ok"] and b["samples"]:
        L.append(f"  evaluation age (CRCOK -> evaluation): last {b['age_last']} us, since power-up {b['age_min']}..{b['age_max']} us, tracked mean {b['k16'] / 16:.1f} us "
                 "(d is the arrival moved by this mean: the interrupt's spread is no longer in it)")
    if b["ram_ok"] and b.get("gap_max"):
        L.append(f"  arrivals: longest gap since power-up {b['gap_max']} us; gaps >= 5 ms: {(b['long_gaps'] - a['long_gaps']) & 0xFFFF} in the window (total {b['long_gaps']}, last "
                 f"{b['gap_last_long']} us). A long gap here is on the radio side (mouse or air); a host-side gap without one is the dongle -> USB side")
    if per("age_rejects") > 0.1 * max(per("samples"), 1):
        L.append("  many age rejects: the capture is often not this frame's CRCOK (a stale one): report it, the servo is starved of samples")
    return L


def rlockstat_text(a, seconds, b):
    """Lines for `ko1 cfg rlockstat`: the state now (b) and the counters' rates over the window (a -> b)."""
    per = lambda k: ((b[k] - a[k]) & 0xFFFF) / seconds if seconds else 0.0
    L = [f"rlock: {'LOCKED on TIMER021' if b['locked'] else 'switched off (stock timer)' if b['off'] else 'not locked (stock timer; waiting for the grid, a 1..8 kHz rate and wireless)'}"]
    if b["locked"]:
        L.append(f"  report period {b['period']} us, slot {b['slot']} us, read {b['lead']} us before the frame build (lead setting {b['lead_set'] or 'the build default'}; "
                 f"limit slot - 32 = {b['slot'] - 32})")
    L.append(f"  over {seconds:g} s: corrections {per('corrections'):.1f}/s (the dongle's stretches; last {b['last_correction']:+d} us), holdovers {per('holdovers'):.1f}/s, "
             f"faults {(b['faults'] - a['faults']) & 0xFFFF}, hand-overs {(b['handovers'] - a['handovers']) & 0xFFFF} (total {b['handovers']})")
    L.append(f"  reads started after their frame build: {per('late'):.1f}/s (they miss it); largest entry delay since power-up {b['max_entry']} us")
    if b["locked"] and b["period"] == b["slot"] and per("holdovers") > 0:
        L.append(f"  at one read per slot a late read also costs the next read a holdover: holdovers {per('holdovers'):.1f}/s against late {per('late'):.1f}/s "
                 "(holdovers well above late = frame builds really missing)")
    if (b["faults"] - a["faults"]) & 0xFFFF:
        L.append("  a fault hands the read back to the stock timer until the grid is alive again: expected at a link loss, a rate change, sleep; not in steady motion")
    return L


def save_json(path, obj):
    """(module level: main() imports json locally further down, which makes the name local to all of it)"""
    with open(path, "w") as f:
        json.dump(obj, f, indent=1)


def motion_diag_text(a, b):
    """What the diagnostics say (a at the start of the run, b at the end), for a run that filled no snapshot."""
    if b is None:
        return ["  this build has no detector diagnostics (or the old GPIOTE value): flash the build from 2026-11-14 evening (motion-edge, eager-wake fixed)"]
    d = lambda k: (b[k] - a[k]) & 0xFFFF if a else b[k]
    ch, cfg = b["ch"], b["config"]
    L = [f"  build marker {b['ver']:#04x} ({'start enables IRQ 308' if b['ver'] >= 0x92 else 'start does NOT enable IRQ 308: an older build'})"]
    L += [f"  diagnostics: GPIOTE interrupts through the wrapper {d('gpiote_irqs')} during the run; reads with MOTION low {d('pin_low_reads')}, high {d('pin_high_reads')}"]
    if ch == 0:
        L.append("  eager-wake's channel: not allocated yet (no read has armed it)")
    elif ch == 0xFF:
        L.append("  eager-wake's channel: the nrfx allocator had no free GPIOTE channel, so nothing is armed (the cause)")
    else:
        c = ch - 1
        pin, port, pol, mode = cfg >> 4 & 0x1F, cfg >> 9 & 0xF, cfg >> 16 & 3, cfg & 3
        L.append(f"  channel {c} (read while armed): CONFIG {cfg:#010x} = mode {mode} ({'event' if mode == 1 else 'NOT event'}), P{port}.{pin:02d}, polarity "
                 f"{['none', 'rising', 'falling', 'toggle'][pol]}; INTENSET {b['intenset']:#010x} (our bit {'set' if b['intenset'] >> c & 1 else 'clear'}), "
                 f"EVENTS_IN {b['event']}; MOTION now {'high' if b['pin'] else 'low'}")
        if (port, pin) != (0, 9) or mode != 1:
            L.append("  the channel is not set to P0.09 in event mode: the CONFIG write did not take (or another owner rewrote it)")
        elif b["event"] and not b["intenset"] >> c & 1:
            L.append("  the edge event is set but our interrupt is disarmed: the edge comes, the interrupt did not reach the wrapper (or came while disarmed)")
        elif b["event"] and b["intenset"] >> c & 1:
            L.append("  event set and interrupt armed, yet the wrapper saw nothing: the GPIOTE interrupt is not delivered to this core on this group (INTEN group 5)")
    if d("pin_low_reads") and not d("pin_high_reads"):
        L.append("  MOTION was low at every read: the pin never rises while moving at this frame rate, so there is no falling edge to catch (a level, not an edge)")
    elif d("pin_high_reads") and not d("pin_low_reads"):
        L.append("  MOTION was high at every read: the sensor's MOTION output is not seen on P0.09 in this mode")
    if "intpend" in b:
        c = b["ch"] - 1 if 1 <= b["ch"] <= 8 else None
        L.append(f"  NVIC, IRQ 308: {'enabled' if b['nvic_enabled'] else 'NOT enabled'}, {'PENDING' if b['nvic_pending'] else 'not pending'}, priority byte "
                 f"{b['prio']:#04x}; GPIOTE INTPEND {b['intpend']:#010x}" + (f" (our channel {'pending' if b['intpend'] >> c & 1 else 'not pending'})" if c is not None else ""))
        if c is not None and b["intpend"] >> c & 1 and not b["nvic_pending"] and b["nvic_enabled"]:
            L.append("  GPIOTE says our interrupt is pending but IRQ 308 is not: this group's line is not wired to IRQ 308 on this core")
        if not b["nvic_enabled"] and b["ver"] >= 0x92:
            L.append("  this build's start wrote IRQ 308's priority and enable bit, and both read back 0: the NVIC ignores them, so IRQ 308 is not a "
                     "connected line on this core (GPIOTE130's interrupt cannot reach it)")
        elif not b["nvic_enabled"]:
            L.append("  IRQ 308 is not enabled in the NVIC on this core: GPIOTE130's interrupt never reaches it (the buttons are not interrupt-driven here)")
        elif b["nvic_pending"]:
            L.append("  IRQ 308 is pending but not taken: masked by priority (BASEPRI / a higher handler that never ends) or the core is not taking it")
    if not d("gpiote_irqs"):
        L.append("  no GPIOTE interrupt at all reached the wrapper (click a button during the run: a click must count here)")
    return L


def motion_head_text(h0, h, seconds):
    """Why a run filled no snapshot, from the detector's own counters (the block's first 16 bytes at the start and at the end)."""
    d = lambda b: {"dm": b[0], "n": b[1], "gap": b[2], "nlk": b[3], "ridx": struct.unpack_from("<I", b, 4)[0]}
    a, b = d(h0), d(h)
    reads = (b["ridx"] - a["ridx"]) & 0xFFFFFFFF
    L = [f"  detector at the end: mode {b['dm']}, {b['n']} entries in the current snapshot, {reads} reads counted while on "
         f"({reads / seconds:.0f}/s), reads since the last edge {b['gap']}{'+' if b['gap'] == 255 else ''}, edges while rlock was not locked {b['nlk']}"]
    if reads == 0:
        L.append("  no read was counted: the per-read part never ran with the mode on (the direct path did not run: wired, or not moving?)")
    elif b["n"] == 0 and b["nlk"] == 0:
        L.append("  reads were counted and the edge re-armed every read, but no MOTION edge interrupt arrived at all: the GPIOTE channel for P0.09 "
                 "never fired (eager-wake's channel not allocated or not delivering), or the MOTION pin never rose between reads")
    elif b["n"] == 0:
        L.append("  edges arrived only while rlock was not locked")
    else:
        L.append(f"  edges arrived but too few to fill a snapshot of 34 in {seconds:g} s: about one edge per {reads / max(b['n'], 1):.0f} reads")
    return L


def do_motionphase(m, seconds, fps, out=print, sleep=time.sleep, clock=time.monotonic, strobe=True):
    """`ko1 cfg motionphase`: snapshots of the MOTION edge against the read for `seconds` (the mouse must be moving), then the analysis
    (work/motion_phase.py). -> the run (R, T, fps, the snapshots as hex, rlock's status before and after), for --raw."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "work"))
    import motion_phase as mp
    a = m.rlock_status()
    if not a["locked"]:
        raise CfgError("rlock is not locked (rlockstat): the edge times are only meaningful on TIMER021; move the mouse on a live link and try again")
    m.motion_block()                                       # (refuses a build without the module before anything is started)
    out("measuring: move the mouse steadily" + ("" if strobe else "; do not click while it runs (the edge mode switches the GPIOTE interrupt on for the run)"))
    if strobe:
        dg = m.motion_diag() if hasattr(m, "motion_diag") else None
        if dg is not None and dg["ver"] < 0x93:
            raise CfgError("this build has no strobe mode (build marker below 0x93): flash the current motion-edge build, or use --edges")
    START, FULL = (0xDA, 4) if strobe else (0xD8, 2)
    snaps, polls = [], 0
    h0 = m.motion_edge(0xD0)
    dg0 = m.motion_diag() if hasattr(m, "motion_diag") else None
    m.motion_edge(START)
    head = h0
    t_end = clock() + seconds
    try:
        while clock() < t_end:
            head = m.motion_edge(0xD0)
            polls += 1
            if head[0] == FULL:
                b = head + b"".join(m.motion_edge(0xD1 + k) for k in range(4))
                snaps.append(b.hex())
                m.motion_edge(START)
            elif head[0] == 0:
                raise CfgError("the detector stopped by itself (the mouse reset or another host stopped it)")
            else:
                sleep(0.002)
        dg1 = m.motion_diag() if hasattr(m, "motion_diag") else None     # (while still armed: stop clears our interrupt bit)
    finally:
        m.motion_edge(0xD9)
    last = head + b"".join(m.motion_edge(0xD1 + k) for k in range(4))
    b_ = m.rlock_status()
    run = {"R": a["period"], "T": a["build_at"], "fps": fps, "seconds": seconds, "polls": polls, "snapshots": snaps, "mode": "strobe" if strobe else "edges",
           "head_start": h0.hex(), "last_block": last.hex(), "diag_start": dg0, "diag_end": dg1, "rlock_before": a, "rlock_after": b_}
    if (b_["period"], b_["build_at"]) != (a["period"], a["build_at"]) or not b_["locked"]:
        out("warning: rlock's period or lead changed during the run (or it lost the lock): the edge times mix two timings")
    fv = mp.parse_fps(fps)
    if strobe:
        for line in mp.strobe_text(mp.analyse_strobe([mp.decode_strobe(bytes.fromhex(h)) for h in snaps], run["R"], fv), fv):
            out(line)
        return run
    for line in mp.text(mp.analyse([mp.decode(bytes.fromhex(h)) for h in snaps], run["R"], run["T"], fv), fv):
        out(line)
    if len(snaps) < 3:
        for line in motion_head_text(h0, last[:16], seconds) + (motion_diag_text(dg0, dg1) if hasattr(m, "motion_diag") else []):
            out(line)
    return run


def do_plockstat(m, seconds, out=print, sleep=time.sleep):
    """The lean lock's counters twice, `seconds` apart. At 80 ppm a correction every ~50 ms is the drift; many more mean the phase is being thrown off (hops, a period the lock did not set)."""
    a = m.plock_counters()
    on, lead = m.lock_status()
    try:
        m.plock_errors()                                   # starts the error window
        log = True
    except CfgError:
        log = False
    diag = log and m.plock_diag(reset=True)
    sleep(seconds)
    b = m.plock_counters()
    err = m.plock_errors() if log else None
    dg = m.plock_diag() if diag else None
    d = {k: (b[k] - a[k]) & (0xFF if k == "faults" else 0xFFFF) for k in ("corrections", "faults", "parity")}
    try:
        ref = m.plock_ref()
    except CfgError:
        ref = None
    out(f"lock {'on' if on else 'off'}, lead {lead} us{f', measured {ref}' if ref else ''}; window {seconds:g} s: {d['corrections']} corrections ({d['corrections'] / seconds:.1f}/s), "
        f"{d['parity']} parity retries, {d['faults']} capture faults")
    if "expected" in b:
        d["outliers_skipped"] = (b["outliers_skipped"] - a["outliers_skipped"]) & 0xFFFF
        out(f"  learned offset {b['expected']:+d} us (where the lock's own clear lands); {d['outliers_skipped']} outliers skipped "
            f"({d['outliers_skipped'] / seconds:.1f}/s)")
    if err is not None:
        if err["min"] > err["max"]:
            out("  phase error: no check was accepted in the window")
        else:
            out(f"  phase error at the accepted checks: min {err['min']:+d} us, max {err['max']:+d} us, last {err['last']:+d} us "
                f"({'constant: a bias between measuring and clearing' if err['max'] - err['min'] <= 3 else 'spread: the grid or the read moves'})")
        d["error"] = err
    if dg is not None:
        def bars(h):
            tot = sum(h) or 1
            return "  ".join(f"{-64 + 8 * i:+d}..{-57 + 8 * i:+d}:{v}" for i, v in enumerate(h) if v) + f"   ({100 * max(h) / tot:.0f} % in the fullest bin)"
        if dg.get("freq"):
            out(f"  error measured at interrupt entry (what the lock uses): {bars(dg['entry'])}")
            out(f"  checks without an entry capture: {dg['noentry']}")
        elif "postclear" in dg:
            h = dg["postclear"]
            tot = sum(h)
            out(f"  first check after a clear, deviation from the learned offset: "
                + ("  ".join(f"{-16 + 2 * i:+d}..{-15 + 2 * i:+d}:{v}" for i, v in enumerate(h) if v) + f"   ({100 * max(h) / tot:.0f} % in the fullest bin)" if tot else "none (no clears)"))
            out(f"  error measured at interrupt entry (what the lock uses): {bars(dg['entry'])}")
            out(f"  checks without an entry capture: {dg['noentry']}")
            out("  (post-clear tight away from 0: the clear lands that far from where its capture says; in measure mode the entry histogram is the free-running phase)")
        else:
            use_a, use_e = (" (what the lock uses)", "") if ref != "entry" else ("", " (what the lock uses)")
            out(f"  error measured after the handler{use_a}: {bars(dg['after'])}")
            out(f"  error measured at interrupt entry{use_e}: {bars(dg['entry'])}")
            out(f"  handler time {dg['dur_min']}..{dg['dur_max']} us; slot-end event still set after the handler: {dg['stale']}; checks without an entry capture: {dg['noentry']}")
            out("  (entry tight and after spread: the handler's time moves the measurement; both spread: the checks are not all at slot ends)")
        d["diag"] = dg
    try:
        trim = m.plock_trim()
    except CfgError:
        trim = None
    if trim is not None:
        try:
            ck = m.plock_clock()
            out(f"  read clock: {ck['state']}" + ("" if ck["state"] != "xtal" else " (switched)" if ck["done"] and ck["result"] >= 0 else
                f" (pending)" if not ck["done"] else f" (driver error {ck['result']})"))
        except CfgError:
            pass
        out(f"  frequency trim {trim:+.2f} ticks per read ({trim / 16:+.3f} us; {trim / 16 / 250 * 1e6:+.0f} ppm if the rate is 4 kHz){'  (frozen: measure mode)' if ref == 'measure' else ''}")
        d["trim"] = trim
    if on and d["corrections"] == 0 and ref != "measure":
        out("  no corrections: the link was down, the rate has no lock (8 kHz, below 1 kHz), or the phase stayed inside the 4 us deadband all along")
    return d


def fine_watch(m, seconds, sleep=time.sleep, clock=time.monotonic, trace=None):
    """Sample v8's status for `seconds` while the mouse moves: where the estimate and d sit, how much is rejected, and every correction, computed stretch, estimate move, relink and hop.
    The dongle's counters are 16 bits; at 50 samples a second they cannot wrap unseen."""
    t0, a = clock(), m.rxservo_fine_status()
    if isinstance(trace, FineTrace):
        trace.wall0 = time.time() - (clock() - t0)
        trace.mono0 = t0 if clock is time.monotonic else None   # (CLOCK_MONOTONIC at t = 0: `ko1 e2e raw` timestamps its reports on that clock, EVIOCSCLOCKID)
    ds, ph, last = [], [], a
    tot = dict.fromkeys(("corrections", "jumps", "moves", "rejected", "sof_unusable", "evaluations", "reports", "collects", "waited_behind"), 0)
    sps = []
    locked = links = hops = magic_bad = 0
    while clock() - t0 < seconds:
        sleep(0.02)
        s = m.rxservo_fine_status()
        ds.append(s["last_d"])
        ph.append(s["phi_us"])
        for k in tot:
            tot[k] += (s.get(k, 0) - last.get(k, 0)) & 0xFFFF
        sps.append(s["setpoint"])
        locked += s["state"] == "locked"
        magic_bad += not s["magic_ok"]
        hops += s["channel"] != last["channel"]                            # the dongle radio's FREQUENCY changed: a hop (two that return to the same channel within 20 ms are missed)
        links += (s["link_ups"] - last["link_ups"]) & 3
        last = s
        if trace is not None:
            trace.append((round(clock() - t0, 3), s["last_d"], s["phi_us"], s["last_error_us"], s["state"], s["integrator"], s["corrections"], s["jumps"], s["moves"], s["rejected"], s["sof_unusable"],
                          s["last_byte"], s["link_ups"], s["channel"], int(s["magic_ok"]), s["setpoint"], s.get("processing_p999_us"), s.get("poll_us")))
    t = clock() - t0
    ds.sort()
    ph.sort()
    q = lambda v, x: v[min(len(v) - 1, int(x * len(v)))]
    ev = max(tot["evaluations"], 1)
    return {"setpoint": a["setpoint"], "samples": len(ds), "d_min": ds[0], "d_median": ds[len(ds) // 2], "d_max": ds[-1], "phi_p1": q(ph, 0.01), "phi_median": q(ph, 0.5), "phi_p99": q(ph, 0.99),
            "locked_pct": round(100.0 * locked / len(ds), 1), "corrections_per_s": round(tot["corrections"] / t, 2), "jumps": tot["jumps"], "moves": tot["moves"],
            "rejected_pct": round(100.0 * tot["rejected"] / ev, 2), "sof_unusable_pct": round(100.0 * tot["sof_unusable"] / ev, 2), "evaluations_per_s": round(tot["evaluations"] / t),
            "link_ups_seen": links, "channel_changes": hops, "magic_bad_samples": magic_bad,
            **({"setpoint_min": min(sps), "setpoint_max": max(sps), "adaptive": last.get("adaptive"), "target": last.get("target"), "processing_p999_us": last.get("processing_p999_us"),
                "poll_us": last.get("poll_us"), "reports_per_s": round(tot["reports"] / t), "collects_per_s": round(tot["collects"] / t), "waited_behind_pct": round(100.0 * tot["waited_behind"] / max(tot["reports"] + tot["waited_behind"], 1), 2)}
               if "target" in last else {})}


class FineTrace(list):
    wall0 = mono0 = None


def fine_save(path, trace):
    with open(path, "w") as f:
        json.dump({"wall0": getattr(trace, "wall0", None), "mono0": getattr(trace, "mono0", None), "columns": ["t", "last_d", "phi_us", "last_error_us", "state", "integrator", "corrections", "jumps", "moves", "rejected", "sof_unusable", "last_byte", "link_ups", "channel", "magic_ok", "setpoint", "processing_p999_us", "poll_us"], "samples": trace}, f)
    return f"saved {path}: {len(trace)} samples"


TL_NAMES = ("SOF", "RX", "DISP", "SUBMIT", "ARM", "COLLECT", "DONE")   # mirrors out/rx_timelog_patch.py
TL_RECORDS, TL_PER_READ, TL_MASK, TL_MASK_GROUP = 4080, 14, 0x7E, 0x80


def tl_diff(a, b, wrap):
    """b - a on the timer the record's low 16 bits come from."""
    return (b - a) % wrap


def rxlog_decode(words, status):
    """The log words -> {"chains": [dict of event -> timer, plus phases], "wrap": ...}. A chain starts at RX and collects the events up to the next RX; one SOF-state timer wraps at 250."""
    wrap = 250 if status["sof_state"] == 3 and not status["free_timer"] else 65536
    fix = (lambda p: p - 6 if p >= 131 else p) if wrap == 250 else (lambda p: p)
    chains, cur = [], None
    for w in words:
        t, ev, ph = w & 0xFFFF, (w >> 16) & 0xFF, w >> 24
        if ev >= len(TL_NAMES):
            continue
        name = TL_NAMES[ev]
        if name == "RX":
            cur = {"RX": t, "phase": fix(ph)}
            chains.append(cur)
        elif cur is not None and name not in cur and name != "SOF":
            cur[name] = t
            if name == "COLLECT":
                cur["collect_phase"] = fix(ph)
    return {"chains": chains, "wrap": wrap}


def pct(v, q):
    return v[min(len(v) - 1, int(q * len(v)))]


def rxlog_summary(words, status):
    """Measured numbers from one log: {name: (n, mean, p50, p99, max)} for each interval, the histograms of the arrival and the collect phase."""
    d = rxlog_decode(words, status)
    w = d["wrap"]
    res = {"chains": len(d["chains"]), "wrap": w, "intervals": {}, "arrival_hist": [0] * 13, "collect_hist": [0] * 13}
    dead = {n for n in TL_NAMES if not any(c.get(n) for c in d["chains"])}     # first RXTIMELOG build: CC6 and CC7 do not exist on TIMER131, those events read 0
    for name, a, b in (("radio ISR -> dispatcher", "RX", "DISP"), ("dispatcher -> submit", "DISP", "SUBMIT"), ("submit -> endpoint armed", "SUBMIT", "ARM"),
                       ("armed -> host collected", "ARM", "COLLECT"), ("radio ISR -> host collected", "RX", "COLLECT"), ("collected -> usbd callback", "COLLECT", "DONE")):
        v = sorted(tl_diff(c[a], c[b], w) for c in d["chains"] if a in c and b in c)
        if v and a not in dead and b not in dead:
            res["intervals"][name] = (len(v), sum(v) / len(v), pct(v, 0.5), pct(v, 0.99), v[-1])
    for c in d["chains"]:
        res["arrival_hist"][min(12, c["phase"] // 10)] += 1
        if "collect_phase" in c:
            res["collect_hist"][min(12, c["collect_phase"] // 10)] += 1
    return res


def rxlog_text(words, status):
    r = rxlog_summary(words, status)
    code = status["rate_code"]
    out = [f"{len(words)} records, {r['chains']} frames; polling code {code:#x}, SOF state {status['sof_state']} ({'stock servo running, timer wraps at 250' if r['wrap'] == 250 else 'servo not running, timer free'})"]
    if status["mask"] & TL_MASK_GROUP:
        out.append(f"decimated: every {status['div']}th frame")
    out.append("interval                         n     mean    p50    p99    max (us)")
    for name, (n, mean, p50, p99, mx) in r["intervals"].items():
        out.append(f"{name:28s} {n:6d} {mean:8.1f} {p50:6d} {p99:6d} {mx:6d}")
    for title, h in (("frame arrival, us after the SOF interrupt", r["arrival_hist"]), ("host collected, us after the SOF interrupt (the poll phase)", r["collect_hist"])):
        peak = max(h) or 1
        out.append(title)
        for i, c in enumerate(h):
            out.append(f"  {i * 10:3d}.. {c:6d} {'#' * (c * 40 // peak)}")
    return out


SENS_BINS = (8, 32, 128, 512, 2048, 8192)               # frames; mirrors out/stats_patch.SN_BINS
SENS_EVENTS = {1: "lift-off", 2: "landed", 3: "spike", 4: "sensor self-check failed"}


def sens_report(raw, polling, out=print):
    """Print the sensor trace counters (`raw`: the 104 bytes at STATS + 16) in words. Frames are sensor reads: one per polling tick."""
    u32 = lambda off: struct.unpack_from("<I", raw, off - 16)[0]
    u16 = lambda off: struct.unpack_from("<H", raw, off - 16)[0]
    frames, mot, lift, leak, leaksum = (u32(o) for o in (16, 20, 24, 28, 32))
    liftoff, land, sp32, sp128, sp512, bad = (u16(o) for o in (36, 38, 40, 42, 44, 48))
    first, ldur = [u16(52 + 2 * i) for i in range(7)], [u16(66 + 2 * i) for i in range(7)]
    head, ring = raw[85 - 16], [struct.unpack_from("<I", raw, 88 - 16 + 4 * i)[0] for i in range(8)]
    ms = lambda frames_: frames_ * 1000.0 / polling
    pct = lambda a, b: f"{100.0 * a / b:5.1f} %" if b else "    -"
    out(f"sensor trace: {frames} frames = {frames / polling:.1f} s at {polling} Hz")
    out(f"  frames with motion        {mot:9d}  {pct(mot, frames)}")
    out(f"  frames lifted (Lift_Stat) {lift:9d}  {pct(lift, frames)}   lift-offs {liftoff}, landings {land}")
    out(f"  motion while lifted       {leak:9d} frames  {pct(leak, lift)} of the lifted frames; {leaksum} counts leaked through"
        + (f" ({leaksum / leak:.1f} per frame)" if leak else ""))
    out(f"  spikes (largest delta in one frame): >= 32 counts {sp32}, >= 128 {sp128}, >= 512 {sp512}")
    out(f"  sensor self-check failures {bad}  (the firmware re-initialises the sensor after 4 in a row)")
    names = [f"< {ms(b):g} ms" for b in SENS_BINS] + [f">= {ms(SENS_BINS[-1]):g} ms"]
    for title, hist in (("lift durations", ldur), ("landing to first motion", first)):
        out(f"  {title}: " + ", ".join(f"{n_} {c}" for n_, c in zip(names, hist) if c) if any(hist) else f"  {title}: none yet")
    entries = [ring[(head + i) & 7] for i in range(8)]
    shown = [e_ for e_ in entries if e_ >> 16 & 0xFF]
    if shown:
        out("  last events (oldest first; the time is since the event, modulo 16 s of frames):")
        for e_ in shown:
            kind, info = e_ >> 16 & 0xFF, e_ >> 24
            ago = ((frames - (e_ & 0xFFFF)) & 0xFFFF)
            extra = f" (largest delta {info * 4}..{info * 4 + 3} counts)" if kind == 3 else f" (observation byte {info:#04x})" if kind == 4 else ""
            out(f"    {ms(ago) / 1000.0:7.3f} s ago  {SENS_EVENTS.get(kind, kind)}{extra}")


def do_sensor(m, reset=False, out=print):
    """`sensor --reset` zeroes the trace; `sensor` prints it (counts since the last reset)."""
    if reset:
        m.sens_counters(True)
        out("sensor trace reset: lift the mouse on the surface you want to test, then run `ko1 cfg sensor` again")
        return
    raw = m.sens_counters()
    if getattr(m, "sens_torn", False):
        out("WARNING: the mouse was lifted or landed while the counters were being read (it takes a few seconds), so the totals mix two moments and the event times are unreliable.\n"
            "         Put the mouse down and keep it still, then run `ko1 cfg sensor` again (the counts are kept).")
    sens_report(raw, m.polling(), out)


def do_lod_trace(m, values, seconds=10.0, rounds=2, ask=None, out=print, sleep=time.sleep, countdown=3.0):
    """Needs the SENS build. For each raw LOD value: set it, reset the sensor trace, give you `countdown` seconds to get ready, then you slide on the surface for `seconds` WITHOUT lifting
    (a terminal bell marks the start and the stop; nothing to press), then the trace is read with the mouse at rest. Every lift-off counted is a false one (the sensor's lift flag raised
    while the mouse is on the pad). Prints false lifts per second and per 1000 moving frames, and restores the original LOD at the end. `rounds` > 1 repeats the values in reverse order
    every other round so tiredness and warm-up do not favour one value. `ask` (a function taking the prompt) waits for you instead of the countdown."""
    orig = m.lod_raw()
    order = []
    for r in range(rounds):
        order += list(values) if r % 2 == 0 else list(values)[::-1]
    rows = []
    try:
        for v in order:
            m.set_lod_raw(v)
            if settle(m.lod_raw, v) != v:
                raise CfgError(f"the mouse did not take lod-raw {v:#04x}")
            m.sens_counters(True)
            if ask:
                ask(f"lod-raw {v:#04x}: press Enter, then slide on the surface for {seconds:g} s without lifting... ")
            else:
                out(f"lod-raw {v:#04x}: get ready on the surface...")
                sleep(countdown)
            out(f"  SLIDE for {seconds:g} s, do not lift\a")
            sleep(seconds)
            out("  STOP: leave the mouse on the pad and keep it still\a")
            sleep(1.0)
            raw = m.sens_counters()
            frames, mot, lift = struct.unpack_from("<III", raw, 0)[0], struct.unpack_from("<I", raw, 4)[0], struct.unpack_from("<I", raw, 8)[0]
            liftoff = struct.unpack_from("<H", raw, 36 - 16)[0]
            rows.append((v, liftoff, liftoff / seconds, 1000.0 * liftoff / mot if mot else 0.0, lift, mot))
            out(f"  lod-raw {v:#04x}: {liftoff} false lift-offs in {seconds:g} s ({liftoff / seconds:.2f} per s, {rows[-1][3]:.2f} per 1000 moving frames), lifted frames {lift}"
                + ("   [the mouse moved while it was read: repeat]" if getattr(m, "sens_torn", False) else ""))
    finally:
        m.set_lod_raw(orig)
        out(f"lod-raw restored to {orig:#04x}")
    out("\nsummary (false lift-offs: the lift flag raised while sliding, never lifting):")
    for v in sorted({r[0] for r in rows}):
        sel = [r for r in rows if r[0] == v]
        out(f"  lod-raw {v:#04x}: {sum(r[1] for r in sel)} in {len(sel) * seconds:g} s  = {sum(r[1] for r in sel) / (len(sel) * seconds):.2f} per s"
            f"  ({sum(r[4] for r in sel)} lifted frames)")
    return rows


def do_channels(m, seconds, reset=False, out=print, sleep=time.sleep):
    """Read the per-channel counters twice, `seconds` apart, and report acked and missed slots of each hop-table entry in the window (move the mouse the way you play).
    Only slots in which a frame was exchanged are counted; an idle slot is neither."""
    a = m.chan_counters(reset)
    sleep(seconds)
    b = m.chan_counters()
    out(f"window {seconds:g} s; hop table {b['table']} (MHz above 2400), radio FREQUENCY now {b['freq']}")
    tot_a = tot_m = 0
    for i in range(5):
        ack, miss = (b["ack"][i] - a["ack"][i]) & 0xFFFF, (b["miss"][i] - a["miss"][i]) & 0xFFFF
        tot_a += ack
        tot_m += miss
        name = f"{2400 + b['table'][i]} MHz (entry {i})"
        n_ = ack + miss
        out(f"  {name:22s} slots {n_:7d}  acked {ack:7d}  missed {miss:6d}  ({100.0 * miss / n_:5.2f} % missed)" if n_ else f"  {name:22s} no slots")
    n_ = tot_a + tot_m
    out(f"  {'all':22s} slots {n_:7d}  acked {tot_a:7d}  missed {tot_m:6d}  ({100.0 * tot_m / n_:5.2f} % missed)" if n_ else
        "  no slots with a frame in the window (the radio was idle: move the mouse; the diagnostic needs the phase lock on, its default)")
    return {"acked": tot_a, "missed": tot_m}


def do_channel_watch(m, seconds, every, out=print, sleep=time.sleep, clock=time.monotonic):
    """One line per `every` seconds for `seconds` seconds: slots, missed slots and % missed in that interval, and the missed slots per hop-table entry, so bursts of misses show as bursts
    (the totals of `channels` cannot). Reading the 13 counters takes about half a second, so an interval is `every` plus that."""
    prev = m.chan_counters(True)
    t0 = t_prev = clock()
    first = True
    while clock() - t0 < seconds:
        sleep(every)
        cur = m.chan_counters()
        now = clock()
        if first:
            out(f"hop table {cur['table']} (MHz above 2400); per interval: slots, missed (% missed), missed per entry 0..4")
            first = False
        ack = [(cur["ack"][i] - prev["ack"][i]) & 0xFFFF for i in range(5)]
        miss = [(cur["miss"][i] - prev["miss"][i]) & 0xFFFF for i in range(5)]
        n_, mm = sum(ack) + sum(miss), sum(miss)
        flag = "  <== burst" if n_ and mm / n_ > 0.05 else ""
        out(f"  t={now - t0:5.1f}s  {n_:6d} slots  {mm:4d} missed ({100.0 * mm / n_ if n_ else 0.0:5.2f} %)   per entry {miss}{flag}")
        prev, t_prev = cur, now


def setdown_events(samples, moves):
    """samples: [(t, lift_bool)] sensor polls; moves: sorted [t] cursor-change times.
    Returns [(t_land, delay_s or None, landed_for_s)] for every lifted->landed transition."""
    import bisect
    out = []
    prev = None
    for k, (t, lift) in enumerate(samples):
        if prev is True and lift is False:
            # next lift after this landing bounds the search window
            nxt = next((tt for tt, l in samples[k + 1:] if l), float("inf"))
            j = bisect.bisect_right(moves, t)
            end = nxt if nxt != float("inf") else samples[-1][0]
            out.append((t, moves[j] - t if j < len(moves) and moves[j] < nxt else None, end - t))
        prev = lift
    return out


def do_setdown(m, seconds, out=print, cursor=None, clock=time.perf_counter):
    """Measure 'set-down delay': time from the sensor clearing its LIFT flag to the first
    cursor movement.  Keep sliding the mouse sideways while you lift and land it."""
    import threading
    cursor = cursor or _cursor_source()
    if cursor is None:
        raise CfgError("setdown needs Windows (it watches the cursor with GetCursorPos)")
    m.select_peek(0x02)
    m.sensor_value(); m.sensor_value()
    moves, stop = [], threading.Event()

    def watch_cursor():
        last = cursor()
        while not stop.is_set():
            p = cursor()
            if p != last:
                moves.append(clock()); last = p
            time.sleep(0.0005)
    th = threading.Thread(target=watch_cursor, daemon=True)
    th.start()
    samples = []
    t_end = clock() + seconds
    out(f"recording {seconds:.0f} s: keep sliding the mouse sideways while you lift and land it")
    try:
        while clock() < t_end:
            v = m.sensor_value()
            samples.append((clock(), bool(v & 0x08)))
    except KeyboardInterrupt:
        pass
    finally:
        stop.set(); th.join(1)
        try:
            m.select_peek(0x07)
        except CfgError:
            pass
    if len(samples) > 1:
        rate = (len(samples) - 1) / (samples[-1][0] - samples[0][0])
        out(f"sensor polled at {rate:.0f} Hz (timing resolution ~{1000 / rate:.1f} ms)")
    ev = setdown_events(samples, sorted(moves))
    delays = sorted(d for _, d, _ in ev if d is not None)
    res = 1.0 / rate if len(samples) > 1 else 0
    missed = [(i, on) for i, (_, d, on) in enumerate(ev, 1) if d is None and on >= 0.1]
    for i, (t, d, on) in enumerate(ev, 1):
        what = (f"first movement after {d * 1000:6.1f} ms" if d is not None
                else ("NO MOVEMENT while landed" if on >= 0.1 else "no movement (very short touch)"))
        out(f"  landing {i:2d}: on pad {on * 1000:6.0f} ms, {what}")
    if delays:
        slow = [d for d in delays if d > 2 * res]
        out(f"landings {len(ev)}, with movement {len(delays)}: median {delays[len(delays) // 2] * 1000:.1f} ms,"
            f" max {delays[-1] * 1000:.1f} ms; slower than 2x resolution: {len(slow)}")
    out(f"landed >= 100 ms with NO movement at all: {len(missed)}"
        + (" (landings " + ", ".join(str(i) for i, _ in missed) + ")" if missed else ""))
    out(f"note: 'landed' is seen up to {res * 1000:.0f} ms late (sensor poll rate), so delays under that "
        "are within measurement error")
    return delays


def gap_stats(times, t0, t1, min_gap=0.03):
    """times: sorted cursor-change timestamps within [t0, t1]. Returns dict of gap statistics:
    every pause in cursor movement of at least min_gap seconds."""
    pts = [t0] + [t for t in times if t0 <= t <= t1] + [t1]
    gaps = sorted(b - a for a, b in zip(pts, pts[1:]) if b - a >= min_gap)
    total = t1 - t0
    return {"gaps": gaps, "count": len(gaps), "lost": sum(gaps), "total": total,
            "median": gaps[len(gaps) // 2] if gaps else 0.0}


def do_gaps(seconds, out=print, cursor=None, clock=time.perf_counter):
    """Mouse-independent test (works for ANY mouse): watch the cursor while you keep sliding and
    rapidly lifting/landing, and report how often and how long the cursor stalls."""
    cursor = cursor or _cursor_source()
    if cursor is None:
        raise CfgError("gaps needs Windows (it watches the cursor with GetCursorPos)")
    out(f"recording {seconds:.0f} s: slide left-right in the middle of the screen and keep doing quick "
        "lift-and-lands (stay away from the screen edges)")
    times, last = [], cursor()
    t0 = clock()
    t1 = t0 + seconds
    try:
        while True:
            t = clock()
            if t >= t1:
                break
            p = cursor()
            if p != last:
                times.append(t); last = p
            time.sleep(0.0005)
    except KeyboardInterrupt:
        t1 = clock()
    st = gap_stats(times, t0, t1)
    g = st["gaps"]
    out(f"cursor stalls >= 30 ms: {st['count']}, median {st['median'] * 1000:.0f} ms, "
        f"longest {g[-1] * 1000 if g else 0:.0f} ms")
    out(f"time with the cursor stalled: {st['lost'] * 1000:.0f} ms of {st['total'] * 1000:.0f} ms "
        f"({100 * st['lost'] / st['total']:.1f}%)")
    return st


def check_dpi(stages, mx):
    for x, y in stages:
        for v in (x, y):
            if v % 50 or not 50 <= v <= mx:
                raise CfgError(f"{v}: DPI must be a multiple of 50 between 50 and {mx}")


def do_dpi_set(m, value, stage, activate):
    """Change ONE stage (default: the active one) and leave the others untouched."""
    new_stage = parse_stage(value)
    check_dpi([new_stage], m.dpi_max())
    st, act = m.stages(), m.active_stage()
    idx = stage or act
    if not 1 <= idx <= len(st):
        raise CfgError(f"stage must be 1..{len(st)} (this profile has {len(st)} stage(s))")
    want = list(st)
    want[idx - 1] = new_stage
    m.set_stages(want)
    got = settle(m.stages, want)
    print(f"stage {idx}: {fmt_stage(st[idx - 1])} -> {fmt_stage(got[idx - 1])}  "
          + ("OK" if got == want else "MISMATCH"))
    if got != want:
        sys.exit(2)
    if activate and idx != act:
        m.set_active_stage(idx)
        a = settle(m.active_stage, idx)
        print(f"active stage -> {a}", "OK" if a == idx else "MISMATCH")
        if a != idx:
            sys.exit(2)
    elif idx != act:
        print(f"note: stage {idx} is not the active stage ({act}); add --activate or use the DPI button")


def do_dpi(m, tokens):
    stages = [parse_stage(t) for t in tokens]
    mx = m.dpi_max()
    if not 1 <= len(stages) <= MAX_STAGES:
        raise CfgError(f"give 1..{MAX_STAGES} stages")
    check_dpi(stages, mx)
    old, act = m.stages(), m.active_stage()
    m.set_stages(stages)
    new = settle(m.stages, stages)
    print("dpi stages:", " ".join(fmt_stage(s) for s in old), "->", " ".join(fmt_stage(s) for s in new))
    if new != stages:
        print("MISMATCH, asked:", " ".join(fmt_stage(s) for s in stages))
        sys.exit(2)
    if act > len(stages):
        m.set_active_stage(1)
        print("active stage was beyond the new list; set to 1")


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--via", choices=["auto", "receiver", "wired"], default="auto")
    ap.add_argument("--node", help="force a device path (/dev/hidrawN on Linux; see `list`)")
    ap.add_argument("--backend", choices=["auto", "hidraw", "hidapi"], default=None,
                    help="HID backend (default: hidraw on Linux, hidapi elsewhere)")
    ap.add_argument("--target", type=int, help="override the target byte (mouse: receiver 2, wired 0)")
    ap.add_argument("--profile", type=int, help="profile number (default: the active profile)")
    ap.add_argument("--delay", type=float, default=0.02, help="seconds between send and read")
    ap.add_argument("-v", "--verbose", action="store_true", help="print raw packets")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("info")
    sub.add_parser("show", help="every setting with its current value; the left column is the name for get/set")
    o = sub.add_parser("options", help="list every setting name with the values it accepts (no mouse needed); "
                                       "options NAME for one. `set NAME` with no value does the same")
    o.add_argument("name", nargs="?")
    sc = sub.add_parser("schema", help="the settings registry (names, types, ranges, defaults, what each needs) for front ends; "
                                       "--json for the machine-readable form. No mouse needed")
    sc.add_argument("--json", action="store_true")
    du = sub.add_parser("dump", help="the whole profile's settings as one JSON document (to a file, or to the screen)")
    du.add_argument("file", nargs="?")
    ap_ = sub.add_parser("apply", help="write a preset (a saved name or a .json file) to the selected profile; "
                                       "unchanged settings are not written")
    ap_.add_argument("preset_arg", metavar="PRESET"); ap_.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
    ap_.add_argument("--only", help="comma-separated setting names: apply just these")
    ap_.add_argument("--skip", help="comma-separated setting names: leave these alone")
    pr = sub.add_parser("preset", help="named presets of a profile, saved as JSON in the presets folder "
                                       "(KO1_PRESETS, else ~/.config/ko1/presets): save NAME | load NAME | list | show NAME | delete NAME")
    pr.add_argument("action", choices=("save", "load", "list", "show", "delete"))
    pr.add_argument("name", nargs="?")
    pr.add_argument("--dry-run", action="store_true", help="load: show what would change, write nothing")
    pr.add_argument("--only"); pr.add_argument("--skip")
    g = sub.add_parser("get", help="read one setting (panel ones, plus fps, lock, lock-lead, debounce, "
                                   "debounce-pre/-post/-plock/-relock, panel-debounce)")
    g.add_argument("name")
    s = sub.add_parser("set", help="change one setting: panel ones (polling, lod-mm, competition, ...) and "
                                   "hyperdrako ones: (ce = competition) fps PRESET|stock, lock on|off, lock-lead US, "
                                   "debounce PRE POST PLOCK RELOCK | stock | default, debounce-post MS, stats on|off, set-down-smoothing stock|reduced, path thread|direct")
    s.add_argument("name"); s.add_argument("value", nargs="*", help="omit it to see what the setting accepts")
    d = sub.add_parser("dpi", help="set the DPI stage list, e.g. dpi 800 1600 3200 6400x3200")
    d.add_argument("stages", nargs="+")
    ds = sub.add_parser("dpi-set", help="change ONE stage, e.g. dpi-set 30000 [--stage N] [--activate]")
    ds.add_argument("value"); ds.add_argument("--stage", type=int); ds.add_argument("--activate", action="store_true")
    a = sub.add_parser("dpi-active"); a.add_argument("stage", type=int)
    p = sub.add_parser("profile"); p.add_argument("number", type=int, nargs="?")
    rs = sub.add_parser("reset-settings", help="factory reset, like the web panel: every profile and setting, "
                                               "including hyperdrako's (back to build defaults); the mouse restarts")
    rs.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    rp = sub.add_parser("reset-profile", help="one profile back to factory (DPI, polling, LOD, buttons, ...)")
    rp.add_argument("number", type=int); rp.add_argument("--yes", action="store_true", help="do not ask")
    pk = sub.add_parser("poke", help="write one sensor register: poke PAGE REG VALUE (research build; "
                                      "not saved, unplug/replug to undo)")
    pk.add_argument("page"); pk.add_argument("reg"); pk.add_argument("value")
    ps = sub.add_parser("poke-script", help="poke the mode-dependent registers of one perf script "
                                             "(copy2, B, C, D) into the running sensor; not saved")
    ps.add_argument("script"); ps.add_argument("--pages", help="comma list of pages, e.g. 0C,18")
    ps.add_argument("--dry-run", action="store_true")
    st = sub.add_parser("stats", help="live firmware telemetry: sensor reads, health-check skips, re-inits, "
                                      "radio queue, sensor scripts (ABLODSTATS build)")
    st.add_argument("--interval", type=float, default=1.0)
    st.add_argument("--seconds", type=float, default=0, help="0 = until Ctrl+C")
    st.add_argument("--log", help="write one CSV row of deltas per interval")
    st.add_argument("--once", action="store_true", help="print the raw counters once and exit")
    sub.add_parser("stats-reset", help="zero all telemetry counters (ABLODSTATS build; keeps on/off)")
    lk2 = sub.add_parser("lock-on", help="time sensor reads just before each radio frame (ABLODLOCK/ABLODSTATS; "
                                          "on after power-up)")
    lk2.add_argument("--lead", type=int, help="microseconds between read and frame build (default 80)")
    pl = sub.add_parser("pll", help="mouse and dongle --pll (plan/31): the slot phase-locked to the SOF; --target US moves the frames, --on / --off")
    pl.add_argument("--target", type=int, default=None, metavar="US")
    pl.add_argument("--on", dest="pll_on", action="store_const", const=True, default=None)
    pl.add_argument("--off", dest="pll_on", action="store_const", const=False)
    pl.add_argument("--poll", action="store_true", help="plan/40: the set point's measures (the host's poll edge, R1, misses, the derived target, the sweep)")
    pl.add_argument("--auto", choices=("on", "off"), default=None, help="plan/40: the target derived from the host's poll (on, the default) or the build's constant (off)")
    ud = sub.add_parser("usbdirect", help="dongle --usb-direct (plan/30): whether the dongle arms the mouse's endpoint itself, its counters; --offset US sets the arm's place after the SOF")
    ud.add_argument("--offset", type=int, default=None, metavar="US")
    ud.add_argument("--arrival", choices=("on", "off"), default=None, help="arm on the frame's arrival (default on) or only at SOF + offset")
    ud.add_argument("--probe", choices=("on", "off"), default=None, help="the poll probe (diagnostic): where the host takes the report in the microframe")
    ud.add_argument("--clear-polls", action="store_true", help="clear the per-microframe poll count")
    sub.add_parser("lock-status", help="show phase lock on/off and lead (ABLODLOCK/ABLODSTATS)")
    sub.add_parser("lock-off", help="sensor reads back on their own timer (stock timing)")
    lt = sub.add_parser("lock-track", help="idle tracking of the read phase (ABLODLOCKDBTRACKCLICK: saved on the mouse, on by default; ABLODLOCKDBTRACK: live only)")
    lt.add_argument("state", nargs="?", choices=("on", "off"), help="omit to show")
    ab = sub.add_parser("abs", help="absolute positions (ABLODLOCKDBTRACKCLICK, saved, on by default in a fresh settings block): running totals instead of deltas; needs the receiver "
                                    "patched with RXABS first")
    ab.add_argument("state", nargs="?", choices=("on", "off"), help="omit to show")
    sub.add_parser("click-reset", help="click build: lead 80 us, idle tracking on, stock clicks (saved)")
    cm = sub.add_parser("click-mode", help="click mode of the two-contact switches (ABLODLOCKDBTRACKCLICK, saved on the mouse): stock, "
                                          "fast (on leaving the top contact) or safe (top left and bottom reached); per button")
    cm.add_argument("args", nargs="*", metavar="[left|right|both] [stock|fast|safe]", help="omit to show; a mode alone sets both buttons")
    rlg = sub.add_parser("radiolog", help="radio-slot logger (ABLODLOCKDBRADIOLOG, diagnostic): start, stop, show")
    rlg.add_argument("action", choices=("start", "stop", "show"), help="start: clear and log; show: stop and print the result")
    rlg.add_argument("--rate", type=int, default=1000, help="polling rate in Hz, for the drift in ppm (default 1000)")
    rs = sub.add_parser("rxservo", help="the host-SOF servo at 4 kHz (receiver builds RXSERVO, RXSERVOOFF): on, off, status; not saved, a replug goes back to the build's default; README_rxservo.md")
    rs.add_argument("action", choices=("on", "off", "status", "fine"))
    rs.add_argument("state", nargs="?", choices=("on", "off", "status", "watch"), help="after `fine`: the fine servo (receiver builds RXFINE, RXFINEOFF), default off; on, off, status, or watch: sample the hold for --seconds. README_rxfine.md")
    rs.add_argument("--shift", type=int, default=0, metavar="US", help="on: band later (+) or earlier (-), -60..60 us, default 0 (4 kHz, 2026-11-28: +30 = 30 us off every report)")
    rs.add_argument("--seconds", type=float, default=10.0, help="fine watch: how long to sample, default 10")
    rs.add_argument("--raw", metavar="FILE", help="fine watch: also save every sample as JSON (time, d, estimate, error, state, integrator, counters, last byte, link-ups, channel, magic)")
    rs.add_argument("--setpoint", type=int, default=30, metavar="D", help="fine on: arrival to hold, in d units (arrival - SOF, us), 15..50, default 30. It changes behaviour on the air and is off after every power-up")
    rs.add_argument("--measure", action="store_true", help="fine on (v9): measure processing and poll position without moving the set point (the hooks run only with --measure or --adaptive)")
    rs.add_argument("--adaptive", action="store_true", help="fine on (v9): the dongle moves the set point itself toward the measured edge (processing p99.9 and poll position, 8 us margin), within 15..50 / 15..40 at 8 kHz; --setpoint is the start")
    tl = sub.add_parser("rxlog", help="dongle timing log (receiver build RXTIMELOG, measurement only): probe, start, stop, status, show; README_rxlog.md")
    tl.add_argument("action", choices=("probe", "start", "stop", "status", "show"), help="probe: read-only check of the log's RAM (run it twice, a minute apart, before the first start); "
                    "start: clear and log until the block is full; show: stop and print the result")
    tl.add_argument("--slow", type=int, metavar="N", help="start: log every Nth frame's chain, so the log spans seconds and shows a phase sweep")
    tl.add_argument("--with-sof", action="store_true", help="start: record every SOF too (the window gets shorter)")
    tl.add_argument("--raw", metavar="FILE", help="show: also save the words as JSON")
    pl = sub.add_parser("pinlog", help="button-pin logger (ABLODLOCKDBPINLOG, diagnostic): start, stop, show, cfg")
    pl.add_argument("action", choices=("start", "stop", "show", "cfg"),
                    help="start: clear and log pin changes; show: stop and print them; cfg: print each pin's PIN_CNF")
    pl.add_argument("--rate", type=int, default=1000, help="polling rate in Hz, to turn ticks into microseconds (default 1000)")
    ps = sub.add_parser("pinscan", help="pin scan (ABLODLOCKDBPINSCAN, diagnostic): change counts on every pin of P0/P1/P2/P6, to find the sensor's MOTION pin")
    ps.add_argument("action", choices=("start", "stop", "show", "diff", "clear"),
                    help="start: clear and count; show: stop, print and save the run under --label; diff: compare the saved runs; clear: forget them")
    ps.add_argument("--mode", choices=tuple(PS_MODES), default="connect",
                    help="start: readonly (only pins the firmware already reads), connect (default: also connect the input buffer of untouched pins "
                         "for the run; put back on stop / show), pullup (connect with the pull-up on, for an open-drain MOTION output)")
    ps.add_argument("--label", default="", help="show: name of the run, e.g. moving or idle (diff looks for these)")
    ps.add_argument("--rate", type=int, default=1000, help="polling rate in Hz, to turn ticks into seconds (default 1000)")
    ps.add_argument("--file", default=PS_RUNS, help=f"where show saves the runs and diff reads them (default {PS_RUNS})")
    stp = sub.add_parser("slamtest", help="guided slam test on the pin logger (ABLODLOCKDBPINLOG): slams, clicks in the air, clicks on the pad, one event per capture, "
                                          "then whether press length or both-buttons-at-once tells a slam from a real click (out/analysis/anti_slam.md)")
    stp.add_argument("--count", type=int, default=10, help="captures per group (default 10)")
    stp.add_argument("--groups", default="slam,air,pad", help="which groups, in order (default slam,air,pad)")
    stp.add_argument("--save", metavar="FILE", help="save the raw captures here (default slamtest-DATE-TIME.json: a new file every run)")
    stp.add_argument("--from", dest="from_file", metavar="FILE", nargs="+", help="no mouse: print the summary of saved sessions (several files are combined)")
    ll = sub.add_parser("lock-lead", help="set the lock lead in microseconds (0..252; every us up to 127 on the click build, else steps of 4)")
    ll.add_argument("us", type=int)
    sub.add_parser("debounce-status", help="click debounce values in effect (debounce builds: the click builds, "
                                           "ABLODSTATSDB)")
    dbs = sub.add_parser("debounce-set", help="set click debounce (saved on the mouse): --pre/--post/--plock/--relock "
                                              "MS (0..100) | stock | default")
    for k in DB_NAMES:
        dbs.add_argument("--" + k, help=DB_TEXT[k] + ": ms (0..100), 'stock' or 'default'")
    sub.add_parser("debounce-stock", help="all four debounce values back to the firmware's own (stock behaviour)")
    sub.add_parser("debounce-default", help="all four debounce values back to the build defaults "
                                            "(eager press, post = the panel's debounce)")
    sub.add_parser("fps-list", help="the sensor frame-rate presets (click builds)")
    sub.add_parser("fps-status", help="the frame-rate setting saved on the mouse")
    fs = sub.add_parser("fps-set", help="sensor frame rate, saved on the mouse: 'stock' or a preset from fps-list "
                                        "(e.g. 16k, 10k, 10-20k); also writes the registers now")
    fs.add_argument("preset")
    fs.add_argument("--no-apply", action="store_true", help="only save; takes effect at the next mode, DPI or "
                                                            "polling change, or power-up")
    sub.add_parser("hyperfps-status", help="same as fps-status (hyper-fps on = the 20k preset)")
    for x in ("on", "off"):
        hp = sub.add_parser("hyperfps-" + x, help=f"hyper-fps {x}: fps-set {'20k' if x == 'on' else 'stock'} "
                                                    "(saved on the mouse; also writes the registers now)")
        hp.add_argument("--no-apply", action="store_true", help="only set the switch; takes effect at the next "
                                                                "mode change, sensor re-init or replug")
    sub.add_parser("stats-on", help="start counting (ABLODSTATS build; counting is off after power-up)")
    sub.add_parser("stats-off", help="stop counting; hooks then only pass through (ABLODSTATS build)")
    lp = sub.add_parser("lod-poke", help="write ANY value 0..255 straight to the LOD register 0x18:0x7A "
                                         "(research build; not saved)")
    lp.add_argument("value")
    pe = sub.add_parser("peek", help="read one sensor register: peek REG (page 0) or peek PAGE:REG (any page, source builds), e.g. peek 0x0C:0x4D")
    pe.add_argument("reg")
    wa = sub.add_parser("watch", help="live view of SQUAL (works on stock) or other page-0 registers")
    wa.add_argument("regs", nargs="*", default=["0x07"])
    wa.add_argument("--interval", type=float, default=0.1)
    wa.add_argument("--count", type=int)
    sy = sub.add_parser("syncstat", help="how often the dongle corrects the mouse's radio slot grid (the stock `0xAA` ACK frames), over a time window "
                                         "(diagnostic build ABLODLOCKDBTRACKCLICKSYNC[RX])")
    sy.add_argument("--seconds", type=float, default=10, help="window length (default 10)")
    sy.add_argument("--reset", action="store_true", help="zero the counters first")
    pl = sub.add_parser("plockstat", help="the lean phase lock's corrections, parity retries and capture faults over a time window (builds with the plock module)")
    pl.add_argument("--seconds", type=float, default=10, help="window length (default 10)")
    pr = sub.add_parser("plockref", help="the lean lock's mode, live, not saved (entry at power-up): entry, measure (never clear), learn (offset from the first check after a clear); first switch build: entry, after")
    pr.add_argument("ref", nargs="?", choices=("entry", "measure", "learn", "after", "status"), default="status")
    pc = sub.add_parser("plockclk", help="the read timer's 16 MHz source: xtal (fll16m bypass from the crystal, 30 ppm; keeps HFXO on) or fll (open loop, stock); live until the next power-down (newer builds request xtal by themselves at start-up)")
    pc.add_argument("clk", nargs="?", choices=("xtal", "fll", "status"), default="status")
    rs = sub.add_parser("rlockstat", help="the rlock module (read on the radio-domain timer): state, lead, and corrections / holdovers / faults / hand-overs over a time window")
    rs.add_argument("--seconds", type=float, default=10, help="window length (default 10)")
    mph = sub.add_parser("motionphase", help="the motion-edge detector (diagnostic build): the sensor's frame phase against the read; move the mouse steadily during the run")
    mph.add_argument("--seconds", type=float, default=10, help="run length (default 10)")
    mph.add_argument("--fps", required=True, help="the sensor's frame rate in this build: the fps-fixed preset (16k, 8k, 13.3k, 13.3k-b, ...) or frames per second")
    mph.add_argument("--raw", help="save the run (snapshots and rlock status) as JSON for work/motion_phase.py")
    mph.add_argument("--edges", action="store_true", help="the edge-interrupt mode (needs IRQ 308, which this core does not take: kept for other hardware); default: strobe")
    ewp = sub.add_parser("eagerstat", help="eager-wake on the mouse (build with eager-wake.stats=on, or eager-wake + crashlog): armed or not, MOTION edges "
                                           "handled, eager reads requested / run / bursts / decodes (stats build); --seconds N: what changed over N seconds "
                                           "(hold still, then move, a few times)")
    ewp.add_argument("--seconds", type=float, default=0)
    qsp = sub.add_parser("queuestat", help="the radio motion queue's fill level at every read (mouse build with `queuestat`): move the mouse steadily while it runs")
    qsp.add_argument("--seconds", type=float, default=10.0)
    hsp = sub.add_parser("hangstat", help="the hang readout (mouse build with buttons.stats=on): reads finishing and button interrupts since the "
                                          "last readout, the sensor driver's state, the anti-slam window; run it while the mouse is stuck (over the cable)")
    hsp.add_argument("--seconds", type=float, default=1.0, help="the window the counters cover (default 1 s)")
    crp = sub.add_parser("crash", help="the last crash record (mouse build with `crashlog`): reason, faulting PC / LR, fault registers, crash count; --clear erases it")
    crp.add_argument("--clear", action="store_true")
    crp.add_argument("--test", action="store_true", help="trigger a deliberate fault (undefined instruction): the mouse must reset by itself and leave a record")
    clp = sub.add_parser("clicklog", help="fast-click tuner (mouse build with `clicklog`, on the cable): record = a guided recording of both switches' contacts; "
                                          "tune FILE = replay it for every fast-us and recommend the lowest one with no ghost clicks (no device needed)")
    clp.add_argument("action", choices=("record", "tune", "compare"))
    clp.add_argument("--seconds", type=int, default=30, help="compare: how long to record")
    clp.add_argument("file", nargs="?", default="clicks.json", help="the recording (record: written, default clicks.json; tune: read)")
    clp.add_argument("--rate", type=int, help="tune: the polling rate to replay at (default: the one the recording was made at)")
    clp.add_argument("--guard", choices=("on", "off"), default="on", help="tune: replay with click-core.fastguard on (default) or off")
    pb = sub.add_parser("probe", help="register peek / poke through the probe module (diagnostic): r ADDR | w ADDR VALUE | wb ADDR VALUE (one byte) | pair ADDR ADDR | cap2 ADDR ADDR | irqs")
    pb.add_argument("op", choices=("r", "w", "wb", "pair", "irqs", "cap2", "call"))
    pb.add_argument("addr", nargs="?", default="0", help="register address (peripherals 0x5xxxxxxx and the system control space 0xE000Exxx only)")
    pb.add_argument("value", nargs="?", default="0")
    cp = sub.add_parser("chainprobe", help="the chain-sync ground truth (plan/16 section 8) through the probe module: is TIMER021 usable, does it share the grid's clock, IRQ 41, local DPPI, the bridges, DPPIC133")
    cp.add_argument("--only", default="", help="comma-separated step names (after a lost reply: the steps that remain)")
    cp.add_argument("--raw", help="save every step's values as JSON")
    ep = sub.add_parser("edgeprobe", help="tier A (plan/17 WP6 step 5): can the MOTION edge reach TIMER021 in hardware (GPIOTE130 -> DPPIC130 -> IPCT -> DPPIC020)? Probe build; move the mouse while it runs")
    ep.add_argument("--only", default="", help="comma-separated step names (after a lost reply: the steps that remain)")
    ep.add_argument("--raw", help="save every step's values as JSON")
    rp = sub.add_parser("rxprobe", help="register peek / poke on the dongle's radio core (dongle feature rxprobe; diagnostic): r ADDR | w ADDR VALUE | wb ADDR VALUE | pair ADDR ADDR | cap2 ADDR ADDR")
    rp.add_argument("op", choices=("r", "w", "wb", "pair", "cap2"))
    rp.add_argument("addr", nargs="?", default="0", help="peripherals 0x5xxxxxxx, system control 0xE000Exxx, DWT 0xE0001xxx")
    rp.add_argument("value", nargs="?", default="0")
    sub.add_parser("rxspaceprobe", help="the dongle space probe (dongle feature rxspaceprobe): call each marker behind the radio core's last page (does the CPU run code there?)")
    rco = sub.add_parser("rxcoalesce", help="the dongle's coalesce counters (dongle feature coalesce): reports that waited, merges, the deepest HID ring")
    rco.add_argument("--seconds", type=float, default=10)
    rru = sub.add_parser("rxruler", help="the dongle's ruler (fine servo on TIMER021, hardware arrival; dongle feature ruler): armed, samples / rejects per second, evaluation age")
    rru.add_argument("--seconds", type=float, default=10)
    sub.add_parser("spaceprobe", help="the spaceprobe build: call each marker function behind the image's last page (does the CPU run code there?)")
    rcp = sub.add_parser("rxchainprobe", help="the dongle's chain-sync questions (plan/17 WP2) through rxprobe: what stock uses on TIMER020 / DPPIC020 / RADIO, TIMER021, a free local DPPI channel, the DWT")
    rcp.add_argument("--only", default="", help="comma-separated step names (after a lost reply: the steps that remain)")
    rcp.add_argument("--raw", help="save every step's values as JSON")
    pt = sub.add_parser("plocktrace", help="the lean lock's error log every --every s (last, min, max of the accepted checks): with `plockref measure`, the free-running phase")
    pt.add_argument("--seconds", type=float, default=10)
    pt.add_argument("--every", type=float, default=0.1)
    ch = sub.add_parser("channels", help="acked and missed slots per hop-table channel over a time window (diagnostic build ABLODLOCKDBTRACKCLICKCHAN[RX]); --every S for a line per interval")
    ch.add_argument("--seconds", type=float, default=10, help="window length (default 10)")
    ch.add_argument("--reset", action="store_true", help="zero the counters first")
    ch.add_argument("--every", type=float, default=0, help="print one line per this many seconds instead of one total (shows whether misses come in bursts)")
    se = sub.add_parser("sensor", help="sensor trace of the diagnostic build ABLODLOCKDBTRACKCLICKSENS[RX]: motion while lifted, lift-offs, spikes, landing delay; --reset first, then lift and slide on the surface, then run it again")
    se.add_argument("--reset", action="store_true", help="zero the counters (start a trace)")
    lt = sub.add_parser("lod-trace", help="false lift-offs per lod-raw value: for each value (SENS build) you slide on a surface without lifting, it counts the lift flags the sensor raised anyway")
    lt.add_argument("--values", default="0x85,0x8f,0x99,0xa3,0xad", help="comma-separated raw LOD codes (default 0x85,0x8f,0x99,0xa3,0xad)")
    lt.add_argument("--seconds", type=float, default=10, help="seconds of sliding per step (default 10; the counts are small, about 0.5 false lifts per second at the better values, so below 5 s the numbers get noisy)")
    lt.add_argument("--rounds", type=int, default=2, help="passes over the values, every other pass reversed (default 2)")
    lt.add_argument("--enter", action="store_true", help="wait for Enter before each step instead of the 3 s countdown")
    ls = sub.add_parser("latstat", help="where the mouse's software delay goes: read tick -> SPI read -> thread hop -> motion callback (diagnostic build "
                                         "ABLODLOCKDBTRACKCLICKLAT[RX])")
    ls.add_argument("--seconds", type=float, default=10, help="window length (default 10)")
    ls.add_argument("--reset", action="store_true", help="zero the histograms first")
    ls.add_argument("--path", choices=("thread", "direct"), help="set the callback path first (and zero the histograms); RAM only, thread after power-up")
    lp = sub.add_parser("latpath", help="show or set the motion callback path of the diagnostic build: thread (stock) or direct (called from the read-timer interrupt)")
    lp.add_argument("path", nargs="?", choices=("thread", "direct"))
    sd = sub.add_parser("setdown", help="measure the delay between landing and first cursor movement "
                                         "(Windows; research build)")
    sd.add_argument("--seconds", type=float, default=20)
    lk = sub.add_parser("link", help="live report-timing monitor: missed / late / bunched reports while "
                                      "moving (Windows; reads the polling rate unless --rate is given)")
    lk.add_argument("--seconds", type=float, default=30)
    lk.add_argument("--rate", type=int, help="expected report rate in Hz (skips reading it from the mouse)")
    lk.add_argument("--all", action="store_true", help="count every mouse, not only VID 373E")
    gp = sub.add_parser("gaps", help="cursor stall statistics for ANY mouse during lift-and-land "
                                      "(Windows; compare mice with the same gesture)")
    gp.add_argument("--seconds", type=float, default=10)
    sw = sub.add_parser("lod-sweep", help="step through raw LOD codes (LOD-patched firmware), "
                                          "e.g. lod-sweep 0x8F 0xBF --step 4")
    sw.add_argument("start", nargs="?", default="0x85"); sw.add_argument("stop", nargs="?", default="0xBF")
    sw.add_argument("--step", default="2")
    return ap


def _has_db(m):
    """The debounce command (patched click / DB builds) answers; a source build does not."""
    try:
        m.click_debounce(tries=1)
        return True
    except CfgError:
        return False


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        if a.backend:
            ko1_hid.set_backend(a.backend)
        if a.cmd == "list":
            print(f"backend: {ko1_hid.backend().name}")
            for pid in (PID_RECEIVER, PID_WIRED):
                for n in find_nodes(pid):
                    print(n.describe())
            return
        if a.cmd == "gaps":
            do_gaps(a.seconds)
            return
        if a.cmd == "clicklog" and a.action == "tune":
            import json
            import ko1_clicklog as kcl
            lines, _ = kcl.tune_text(json.load(open(a.file)), a.rate, a.guard == "on")
            print("\n".join(lines))
            return
        if a.cmd == "options" or (a.cmd == "set" and not a.value):
            do_options(a.name)
            return
        if a.cmd == "schema":
            import json
            if a.json:
                print(json.dumps(schema(), indent=2))
            else:
                sc_ = schema()
                print(f"schema version {sc_['schema_version']}, hash {sc_['hash']}, {len(sc_['settings'])} settings")
                do_options()
            return
        if a.cmd == "preset" and a.action in ("list", "show", "delete"):
            do_preset(None, a.action, a.name)
            return
        if a.cmd == "link" and a.rate:
            import ko1_link
            try:
                ko1_link.do_link(a.seconds, a.rate, all_mice=a.all)
            except RuntimeError as e:
                raise CfgError(str(e))
            return
        if a.cmd == "slamtest" and a.from_file:
            slamtest_from(a.from_file)
            return
        dev, pid = open_device(a.via, a.node)
        wired = pid == PID_WIRED
        target = a.target if a.target is not None else (0 if wired else 2)
        m = Mouse(Link(dev, a.delay, a.verbose), target, a.profile)
        if a.cmd == "link":
            import ko1_link
            rate = m.polling()
            dev.close() if hasattr(dev, "close") else None
            try:
                ko1_link.do_link(a.seconds, rate, all_mice=a.all)
            except RuntimeError as e:
                raise CfgError(str(e))
            return
        if a.cmd == "info":
            print(f"connection : {'wired' if wired else '8K receiver'} ({VID:04X}:{pid:04X}), target {target}")
            if not wired:
                row("receiver fw", lambda: m.fw(0))
            row("mouse fw", m.fw)
            row("battery", lambda: "%d%%%s" % (m.battery()[1], " (charging)" if m.battery()[0] else ""))
            row("profile", lambda: f"{m.active_profile()} of {m.profile_count()}")
            row("sensor model", m.sensor_model)
            row("dpi max", m.dpi_max)
            row("eid", m.eid)
        elif a.cmd == "show":
            show(m)
        elif a.cmd == "get":
            n = SET_ALIASES.get(a.name, a.name)
            hv = hd_get(m, n) if n in ("fps", "abs", "set-down-smoothing", "path") or n.startswith(("lock", "debounce", "click")) else None
            if hv is not None:
                print(hv)
                return 0
            vals = {"polling": m.polling, "lod": m.lod, "angle-tune": m.angle_tune,
                    "sleep": m.sleep_seconds, "panel-debounce": m.debounce, "dpi-active": m.active_stage,
                    "dpi": lambda: " ".join(fmt_stage(s) for s in m.stages()),
                    "dpi-now": lambda: fmt_dpi_now(m),
                    "lod-raw": lambda: f"{m.lod_raw():#04x}",
                    "lod-mm": lambda: (lambda v: f"~{lod_code_to_mm(v):.1f} mm (raw {v:#04x}; estimate)")(m.lod_raw()),
                    "profile": m.active_profile, "battery": lambda: m.battery()[1],
                    "speed-click": lambda: " ".join("on" if x else "off" for x in m.speed_click())}
            vals.update({k: (lambda k=k: "on" if m.flag(k) else "off") for k in BOOLS})
            if n not in vals:
                raise CfgError("unknown name; choose from " + " ".join(sorted(vals)) + " (ko1 cfg options lists them all)")
            print(vals[n]())
        elif a.cmd == "set":
            do_set(m, a.name, a.value)
        elif a.cmd == "dump":
            import json
            text = json.dumps(make_preset(m), indent=2) + "\n"
            if a.file:
                with open(a.file, "w", encoding="utf-8") as f:
                    f.write(text)
                print(f"wrote profile {m.profile} to {a.file}")
            else:
                print(text, end="")
        elif a.cmd in ("apply", "preset") and (a.cmd == "apply" or a.action in ("load", "save")):
            if a.cmd == "preset" and a.action == "save":
                do_preset(m, "save", a.name)
            else:
                which = a.preset_arg if a.cmd == "apply" else a.name
                if not which:
                    raise CfgError("preset load needs a name")
                split = lambda x: tuple(SET_ALIASES.get(n.strip(), n.strip()) for n in x.split(",")) if x else ()
                print(f"applying {which} to profile {m.profile}:")
                if do_apply(m, load_preset_file(preset_path(which)), a.dry_run, split(a.only), split(a.skip)):
                    sys.exit(2)
        elif a.cmd == "dpi":
            do_dpi(m, a.stages)
        elif a.cmd == "dpi-set":
            do_dpi_set(m, a.value, a.stage, a.activate)
        elif a.cmd == "dpi-active":
            n = len(m.stages())
            if not 1 <= a.stage <= n:
                raise CfgError(f"stage must be 1..{n}")
            m.set_active_stage(a.stage)
            got = settle(m.active_stage, a.stage)
            print(f"active dpi stage -> {got}", "OK" if got == a.stage else "MISMATCH")
        elif a.cmd == "poke":
            pg, rg, v = parse_byte(a.page, "page"), parse_byte(a.reg, "reg"), parse_byte(a.value, "value")
            if (pg, rg) == (0, 0):
                raise CfgError("page 0 reg 0 cannot be poked (it is the read-only product ID)")
            m.poke(pg, rg, v)
            print(f"poked 0x{pg:02X}:0x{rg:02X} <- 0x{v:02X}  (not saved; unplug/replug or a sensor "
                  "re-init restores the firmware's value)")
        elif a.cmd == "poke-script":
            pages = None if not a.pages else {int(x, 16) for x in a.pages.split(",")}
            todo = script_pokes(a.script, pages)
            for pg, rg, v in todo:
                if not a.dry_run:
                    m.poke(pg, rg, v)
                print(f"0x{pg:02X}:0x{rg:02X} <- 0x{v:02X}")
            print(f"{len(todo)} registers {'listed' if a.dry_run else 'poked'} from script {a.script} "
                  "(not saved; changing polling/CE/Hyper/DPI or a replug re-runs the firmware's script)")
        elif a.cmd == "stats":
            do_stats(m, a.seconds, a.interval, a.log, a.once)
        elif a.cmd == "stats-reset":
            m.stats_reset()
            print("telemetry counters reset")
        elif a.cmd == "lock-on":
            if a.lead is not None:
                print(f"lead {m.lock_lead(a.lead)} us")
            print(f"phase lock {'on' if m.lock_switch(True) else 'off'}")
        elif a.cmd == "lock-off":
            print(f"phase lock {'on' if m.lock_switch(False) else 'off'} ({m.lock_persistence()})")
        elif a.cmd == "lock-status":
            on, lead = m.lock_status()
            print(f"phase lock {'on' if on else 'off'}, lead {lead} us")
        elif a.cmd == "lock-lead":
            print(f"lead {m.lock_lead(a.us)} us ({m.lock_persistence()})")
        elif a.cmd == "click-reset":
            m.click_reset()
            print("click build settings reset: lead 80 us, idle tracking on, stock clicks")
        elif a.cmd == "click-mode":
            words = [w.lower() for w in a.args]
            btn = words.pop(0) if words and words[0] in ("left", "right", "both") else "both"
            if len(words) > 1 or (words and words[0] not in CLICK_MODES):
                raise CfgError("usage: click-mode [left|right|both] [stock|fast|safe]")
            l_, r_ = m.click_mode(btn, words[0] if words else None)
            print(f"click mode: left {l_}, right {r_}")
        elif a.cmd == "radiolog":
            if a.action == "start":
                m.radiolog_start()
                print("logging the slot grid: use the mouse normally for a minute or two, then run `ko1 cfg radiolog show`")
            elif a.action == "stop":
                m.radiolog_stop()
                print("stopped")
            else:
                m.radiolog_stop()
                for line in radiolog_text(m.radiolog_read(), a.rate):
                    print(line)
        elif a.cmd == "pll":
            if a.target is not None and not (a.target == 0 or 60 <= a.target <= 122):
                raise CfgError("--target: 60..122 us, or 0 for the build's default")
            if a.target is not None:
                m.pll(target=a.target)
            if a.pll_on is not None:
                m.pll(on=a.pll_on)
            if a.auto is not None:
                m.pll_poll(auto=a.auto == "on")
            print(m.pll_poll() if a.poll else m.pll())
        elif a.cmd == "usbdirect":
            if a.offset is not None and not 20 <= a.offset <= 122:
                raise CfgError("--offset: 20..122 us")
            if a.arrival is not None:
                m.usbdirect(arrival=a.arrival == "on")
            if a.probe is not None:
                m.usbdirect(probe=a.probe == "on")
            if a.clear_polls:
                m.usbdirect(clear_polls=True)
            print(m.usbdirect(a.offset))
        elif a.cmd == "rxservo" and a.action == "fine":
            if a.state in ("on", "off"):
                m.rxservo_fine(a.setpoint if a.state == "on" else 0, a.adaptive and a.state == "on", a.measure and a.state == "on")
            if a.state == "watch":
                trace = FineTrace() if a.raw else None
                print(fine_watch(m, a.seconds, trace=trace))
                if a.raw:
                    print(fine_save(a.raw, trace))
            print(m.rxservo_fine_status())
            st = m.rxservo_status()
            print(st)
            if st["rate_code"] not in (0x40, 0x80):
                print("note: the fine servo only acts at 4 and 8 kHz (4 kHz only before v4); this link is at another rate")
        elif a.cmd == "rxservo":
            if a.action != "status":
                m.rxservo_set(a.action == "on", a.shift if a.action == "on" else 0)
            st = m.rxservo_status()
            print(st)
            if st["rate_code"] != 0x40:
                print("note: the setting only acts at 4 kHz; this link is at another rate")
        elif a.cmd == "rxlog":
            if a.action == "probe":
                total, orr = m.rxlog_probe()
                print(f"block sum {total:#010x}  or {orr:#010x}  (read only). Run it again a minute later with the mouse moving: the same sum means nothing else writes there.")
            elif a.action == "start":
                mask = TL_MASK | (1 if a.with_sof else 0) | (TL_MASK_GROUP if a.slow else 0)
                m.rxlog_start(mask, a.slow or 1)
                print("logging: move the mouse fast and steadily until `ko1 cfg rxlog status` says the block is full, then run `ko1 cfg rxlog show`")
            elif a.action == "stop":
                m.rxlog_stop()
                print("stopped")
            elif a.action == "status":
                print(m.rxlog_status())
            else:
                st = m.rxlog_status()
                m.rxlog_stop()
                words = m.rxlog_read(st["records"])
                if a.raw:
                    import json
                    json.dump({"status": st, "words": words}, open(a.raw, "w"))
                for line in rxlog_text(words, st):
                    print(line)
        elif a.cmd == "pinlog":
            if a.action == "start":
                m.pinlog_start()
                print("logging: click and hold the buttons, then run `ko1 cfg pinlog show`")
            elif a.action == "stop":
                m.pinlog_stop()
                print("stopped")
            elif a.action == "show":
                m.pinlog_stop()
                for line in pinlog_text(m.pinlog_read(), 1000000.0 / a.rate):
                    print(line)
            else:
                for line in pincfg_text(m.pinlog_dump_cfg()):
                    print(line)
        elif a.cmd == "pinscan":
            import json
            if a.action == "start":
                n = m.pinscan_start(PS_MODES[a.mode])
                print(f"counting ({a.mode}: {n} untouched pins connected for the run); move or keep still, no clicks, then "
                      "`ko1 cfg pinscan show --label moving|idle --rate <your polling rate>`")
            elif a.action == "stop":
                m.pinscan_stop()
                print("stopped; pins restored")
            elif a.action == "show":
                conn = pinscan_connected(m.pinscan_read(PS_CNT, PS_STABLE))      # (before the stop, which clears them)
                m.pinscan_stop()
                run = pinscan_decode(m.pinscan_read())
                run.update(label=a.label, rate=a.rate, connected=conn)
                for line in pinscan_text(run, 1000000.0 / a.rate):
                    print(line)
                try:
                    runs = json.load(open(a.file))["runs"]
                except (OSError, ValueError, KeyError):
                    runs = []
                runs.append(run)
                json.dump({"runs": runs}, open(a.file, "w"), indent=1)
                print(f"saved as run {len(runs)} in {a.file}; `ko1 cfg pinscan diff` compares the runs")
            elif a.action == "diff":
                try:
                    runs = json.load(open(a.file))["runs"]
                except (OSError, ValueError, KeyError):
                    runs = []
                for line in pinscan_diff_text(runs):
                    print(line)
            else:
                import os as _os
                if _os.path.exists(a.file):
                    _os.remove(a.file)
                print(f"saved runs cleared ({a.file})")
        elif a.cmd == "slamtest":
            groups = [g.strip() for g in a.groups.split(",") if g.strip()]
            bad = [g for g in groups if g not in SLAM_GROUPS]
            if bad or not groups or a.count < 1:
                raise CfgError(f"--groups takes {', '.join(SLAM_GROUPS)}; --count at least 1")
            rate = m.polling()
            if not rate:
                raise CfgError("could not read the polling rate")
            slamtest(m, groups, a.count, rate, save=a.save or time.strftime("slamtest-%Y%m%d-%H%M%S.json"))
        elif a.cmd == "abs":
            print(f"absolute positions {'on' if m.abs_positions(None if a.state is None else a.state == 'on') else 'off'}")
        elif a.cmd == "lock-track":
            print(f"idle tracking {'on' if m.lock_track(None if a.state is None else a.state == 'on') else 'off'}")
        elif a.cmd == "debounce-status":
            for line in db_lines(m.click_debounce()):
                print(line)
        elif a.cmd in ("debounce-set", "debounce-stock", "debounce-default"):
            if a.cmd == "debounce-set":
                todo = [(k, db_code(getattr(a, k))) for k in DB_NAMES if getattr(a, k) is not None]
                if not todo:
                    raise CfgError("give at least one of --pre --post --plock --relock")
            else:
                todo = [(k, 255 if a.cmd == "debounce-stock" else 0) for k in DB_NAMES]
            d = None
            for k, c in todo:
                d = m.debounce_set(k, c)
            for line in db_lines(d):
                print(line)
            print("(saved on the mouse: kept after power-off; factory reset in the panel clears it)")
        elif a.cmd == "fps-list":
            for i, (name, k, slow, fast) in enumerate(FPS_PRESETS):
                print(f"  {name:8s} {fps_range(k, slow, fast)}")
            print("  stock    each mode's own: Hyper 13.3k-20k, CE and Hyper above 6999 DPI fixed 20k, "
                  "Hyper off 6.7k-20k")
            print("Rates are computed from the registers (unit 07:42 x 1.25 us); the sensor's oscillator drifts "
                  "with temperature, so they are approximate.")
        elif a.cmd in ("fps-status", "hyperfps-status", "fps-set", "hyperfps-on", "hyperfps-off") and not _has_db(m):
            f = m.source_fps()
            if f is None:
                raise CfgError("the mouse did not answer the debounce query: it is not running a debounce build "
                               "(flash a click build (ABLODLOCKDBTRACKCLICK[RX]) or ABLODSTATSDB).")
            print(f"frame rate: {f} (a source build: fixed when it was built; another with `ko1 install mouse --from-source --fps PRESET`, "
                  "the presets in `ko1 cfg fps-list`)")
            if a.cmd != "fps-status" and a.cmd != "hyperfps-status":
                return 1
        elif a.cmd in ("fps-status", "hyperfps-status"):
            d = m.click_debounce()
            if d["hyperfps"] is None:
                print("frame rate: not in this build")
            elif d["fps"] is None:
                print("hyper-fps: " + ("on (20k)" if d["hyperfps"] else "off (stock)") +
                      "  (this build has only hyper-fps on/off)")
            else:
                f = d["fps"]
                print("frame rate: " + ("stock (each mode's own)" if f == "stock"
                                        else f"{FPS_PRESETS[f][0]}: {fps_text(f)}"))
        elif a.cmd in ("fps-set", "hyperfps-on", "hyperfps-off"):
            want = a.preset if a.cmd == "fps-set" else "20k" if a.cmd == "hyperfps-on" else "stock"
            idx = None if want.strip().lower() == "stock" else fps_index(want)
            d = m.fps_set(idx)
            if d["fps"] is None:                       # on/off-only build
                print(f"hyper-fps {'on (20k)' if d['hyperfps'] else 'off (stock)'} (saved on the mouse)")
                if not a.no_apply:
                    print(m.hyperfps_apply(d["hyperfps"]))
            else:
                f = d["fps"]
                print("frame rate: " + ("stock (each mode's own)" if f == "stock"
                                        else f"{FPS_PRESETS[f][0]}: {fps_text(f)}") +
                      " (saved on the mouse: kept after power-off)")
                if not a.no_apply:
                    print(m.fps_apply(None if f == "stock" else f))
        elif a.cmd in ("stats-on", "stats-off"):
            st = m.stats_switch(a.cmd == "stats-on")
            print(f"telemetry counting {'on' if st else 'off'} (resets to off at power-up)")
        elif a.cmd == "lod-poke":
            v = parse_byte(a.value, "value")
            m.poke(0x18, 0x7A, v)
            print(f"LOD register 0x18:0x7A <- 0x{v:02X} ({v})  (not saved: a replug, a sensor re-init or "
                  "changing LOD in the panel/`set lod` puts the saved LOD back)")
        elif a.cmd == "peek" and ":" in a.reg:
            pg, rg = (parse_byte(x, "page:reg") for x in a.reg.split(":", 1))
            v = m.peek_any(pg, rg)
            print(f"0x{pg:02X}:0x{rg:02X} = 0x{v:02X} ({v})")
        elif a.cmd == "peek":
            r = parse_byte(a.reg, "reg")
            if r > 0x7F:
                raise CfgError("peek reads page-0 registers 0x00..0x7F")
            v = m.peek(r)
            m.select_peek(0x07)
            print(f"0x00:0x{r:02X} = 0x{v:02X} ({v})")
        elif a.cmd == "watch":
            regs = [parse_byte(r, "reg") for r in a.regs]
            if any(r > 0x7F for r in regs):
                raise CfgError("watch reads page-0 registers 0x00..0x7F")
            do_watch(m, regs, a.interval, a.count)
        elif a.cmd == "latstat":
            do_latstat(m, a.seconds, a.reset, a.path)
        elif a.cmd == "latpath":
            print(f"path: {m.lat_path(a.path)}")
        elif a.cmd == "syncstat":
            do_syncstat(m, a.seconds, a.reset)
        elif a.cmd == "plockstat":
            do_plockstat(m, a.seconds)
        elif a.cmd == "plockclk":
            ck = m.plock_clock(None if a.clk == "status" else a.clk)
            if a.clk == "xtal":
                for _ in range(50):
                    if ck["done"]:
                        break
                    time.sleep(0.02)
                    ck = m.plock_clock()
            print(f"read clock: {ck['state']}" + ("" if ck["state"] != "xtal" else "  (switched)" if ck["done"] and ck["result"] >= 0 else
                  "  (still pending after 1 s)" if not ck["done"] else f"  (driver error {ck['result']})") + "  (back to xtal at the next power-up on builds with the automatic request)")
        elif a.cmd == "rlockstat":
            for line in rlockstat_text(m.rlock_status(), a.seconds, (time.sleep(a.seconds), m.rlock_status())[1]):
                print(line)
        elif a.cmd == "motionphase":
            run = do_motionphase(m, a.seconds, a.fps, strobe=not a.edges)
            if a.raw:
                save_json(a.raw, run)
                print(f"saved {a.raw}")
        elif a.cmd == "queuestat":
            prev = queuestat_read(m)
            if prev is None:
                raise CfgError("no reply from the queue counters: the mouse build needs the module queuestat")
            print(f"  (move the mouse steadily for the next {a.seconds:g} s)")
            t0, last, parts = time.time(), time.time(), []
            while last - t0 < a.seconds:
                time.sleep(min(2.0, max(0.05, a.seconds - (last - t0))))
                cur = queuestat_read(m)
                if cur is None:
                    raise CfgError("the queue counters stopped answering")
                last = time.time()
                parts.append(queuestat_diff(prev, cur))
                prev = cur
            for line in queuestat_text(queuestat_sum(parts), last - t0):
                print(line)
        elif a.cmd == "hangstat":
            if hangstat_read(m) is None:
                raise CfgError("no reply from the hang readout: the mouse build needs buttons.stats=on")
            hangstat_motion(m)
            print(f"  (move the mouse during the next {a.seconds:g} s)")
            time.sleep(max(0.05, a.seconds))
            for line in hangstat_text(hangstat_read(m), a.seconds):
                print(line)
            h8 = hangstat_read(m)
            v = hangstat_motion(m)
            if v is not None:
                for line in hangstat_motion_text(v, a.seconds):
                    print(line)
            fr = hangstat_frames(m)
            if fr is not None:
                for line in hangstat_frames_text(fr, h8):
                    print(line)
        elif a.cmd == "eagerstat" and eagerstat_stats(m) is not None:
            d0 = eagerstat_stats(m)
            for line in eagerstat_text(d0):
                print(line)
            if a.seconds > 0:
                print(f"watching {a.seconds:g} s: hold the mouse still a moment, then move it; repeat a few times")
                time.sleep(a.seconds)
                for line in eagerstat_text(eagerstat_stats(m), d0, a.seconds):
                    print(line)
        elif a.cmd == "eagerstat":
            print("  (no reply from the stats reader: a build without eager-wake.stats=on, or the receiver did not answer this time; showing crashlog's pages)")
            def ew_page():
                m._xtag = 0
                for _ in range(4):
                    n = m.l.xfer(pkt(m.t, 12, 1, 0x96, m.profile, 6))
                    if n[3] == 16 and n[6] == 0x58 and n[7] == 6:
                        b_ = bytes(n[8:20])
                        return {"idle": b_[0], "ch": b_[1], "edges": b_[2] | b_[3] << 8, "reads": b_[4] | b_[5] << 8,
                                "inten": int.from_bytes(b_[6:10], "little")}
                    if n[3] == 1:
                        raise CfgError("the mouse does not answer page 6: flash a build with eager-wake and crashlog")
                raise CfgError("no valid reply for eager-wake's state")
            def show_ew(d):
                ch = d["ch"]
                arm = ("no channel yet (not armed since power-up)" if ch == 0 else "no free GPIOTE channel (eager-wake disabled itself)" if ch == 0xFF
                       else f"channel {ch - 1}, {'ARMED (waiting for the MOTION edge)' if d['inten'] >> (ch - 1) & 1 else 'disarmed (the mouse is moving, or it fired)'}")
                print(f"  {arm}; empty reads in a row: {d['idle']}")
                print(f"  since power-up: MOTION edges handled {d['edges']}, eager reads started {d['reads']}")
            def page7():
                m._xtag = 0
                for _ in range(4):
                    n = m.l.xfer(pkt(m.t, 12, 1, 0x96, m.profile, 7))
                    if n[3] == 16 and n[6] == 0x58 and n[7] == 7:
                        b_ = bytes(n[8:20])
                        return b_
                return None
            d0 = ew_page()
            show_ew(d0)
            b7 = page7()
            if b7:
                cc0, cnt, saved = b7[0] | b7[1] << 8, b7[2] | b7[3] << 8, b7[4] | b7[5] << 8
                obs, pend, en, spi, infl, rech = b7[6:12]
                print(f"  read timer: compare (period) {cc0} us, count now {cnt} us" + ("  <- the count is PAST the compare: the timer will not fire" if cnt >= cc0 else "")
                      + f"; re-time pending restore: {saved or 'none'}")
                print(f"  sensor driver: OBS {obs:#04x} ({'healthy' if obs & 0xF7 == 0xB7 else 'NOT healthy'}), request pending {pend}, enabled {en}, "
                      f"SPI busy {spi}, in flight {infl}, re-check counter {rech}")
            if a.seconds > 0:
                print(f"watching {a.seconds:g} s: hold the mouse still a moment, then move it; repeat a few times")
                time.sleep(a.seconds)
                d1 = ew_page()
                show_ew(d1)
                de, dr = (d1["edges"] - d0["edges"]) & 0xFFFF, (d1["reads"] - d0["reads"]) & 0xFFFF
                print(f"  over {a.seconds:g} s: {de} MOTION edges handled, {dr} eager reads started "
                      + ("-> eager-wake fires on IRQ 105 (one per still-then-move)" if de else "-> nothing fired: did the mouse stay still and then move?"))
        elif a.cmd == "crash":
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"))
            import crash_log_patch as crl
            def page(k):
                m._xtag = 0
                for _ in range(4):
                    n = m.l.xfer(pkt(m.t, 12, 1, 0x96, m.profile, k))
                    if n[3] == 16 and n[6] == 0x58 and n[7] == k:
                        return bytes(n[8:20])
                    if n[3] == 1:
                        raise CfgError("the mouse does not answer the crash record: flash a build with `crashlog`")
                raise CfgError("no valid reply for the crash record")
            if a.test:
                try:
                    m.l.xfer(pkt(m.t, 12, 1, 0x96, m.profile, 0xFE))
                except Exception:  # noqa: BLE001  (the mouse resets mid-request)
                    pass
                print("test fault sent: the mouse should reset by itself within a second or two; then run `ko1 cfg crash`")
            elif a.clear:
                page(0xFF)
                print("crash record cleared")
            else:
                d = crl.decode(b"".join(page(k) for k in range(6)))
                if d is None:
                    print("no crash recorded since the record was last cleared")
                else:
                    where = lambda x: "patch code (extension)" if 0x0E08C000 <= x < 0x0E09F000 else "patch code (tail)" if 0x0E08BCE0 <= x < 0x0E08C000 \
                        else "RAM code (stock block or a hook)" if 0x23000000 <= x < 0x23040000 else "stock flash" if 0x0E067000 <= x < 0x0E08BCE0 else "?"
                    print(f"crashes recorded: {d['count']}")
                    print(f"last: {d['reason_text']} (reason {d['reason']}), in {'interrupt ' + str(d['ipsr'] - 16) if d['ipsr'] >= 16 else 'thread mode'}")
                    print(f"  PC   {d['pc']:#010x}  ({where(d['pc'])})")
                    print(f"  LR   {d['lr']:#010x}  ({where(d['lr'])})")
                    if d["reason"] not in (crl.HANG, crl.DUMP):
                        print(f"  r0 {d['r0']:#010x}  r1 {d['r1']:#010x}  r2 {d['r2']:#010x}  r3 {d['r3']:#010x}  r12 {d['r12']:#010x}")
                    if d.get("driver"):
                        v = d["driver"]
                        print(f"  sensor driver: OBS {v['obs']:#04x} ({'healthy' if v['obs'] & 0xF7 == 0xB7 else 'NOT healthy: the tick op takes the re-check path'}), "
                              f"obs_b {v['obs_b']}, request pending {v['pending']}, enabled {v['enabled']}, SPI in flight {v['spi_busy']}, burst failures {v['fails']}, "
                              f"in-flight word {v['inflight']}, re-check counter {v['recheck']}")
                    if d["reason"] == crl.DUMP:
                        st_txt = lambda v: ",".join(n for b, n in ((0x02, "WAITING"), (0x04, "not started"), (0x08, "dead"), (0x10, "suspended"), (0x20, "aborting"),
                                                                    (0x80, "ready/queued")) if v & b) or "running/ready"
                        print("  threads (state, priority, what it waits on):")
                        for name, stv, pr, pend in d["threads"]:
                            prs = pr - 256 if pr > 127 else pr
                            print(f"    {name:14s} {st_txt(stv):24s} prio {prs:4d}   " + (f"waits on {pend:#010x}" if stv & 0x02 else ""))
                        print(f"  interrupted context: {'IRQ ' + str(d['ipsr'] - 16) if d['ipsr'] >= 16 else 'thread mode'}   current thread {d['thread']:#010x}   "
                              f"active interrupts: {', '.join(str(q) for q in d['active_irqs']) or 'none'}")
                        print(f"  PC {d['pc']:#010x}  LR {d['lr']:#010x}")
                    if d["reason"] == crl.HANG:
                        if d.get("bins"):
                            tot = sum(c for _, c in d["bins"]) or 1
                            print("  where the CPU was during the hang (samples): " + ", ".join(
                                f"{'a thread (not idle)' if k == 0 else 'IRQ ' + str(k - 16) + ' (' + crl.IRQ_NAMES.get(k - 16, '?') + ')' if k >= 16 else 'exception ' + str(k)}"
                                f" {c} ({100 * c // tot} %)" for k, c in d["bins"]))
                        name = lambda q: f"IRQ {q} ({crl.IRQ_NAMES.get(q, '?')})"
                        print(f"  active interrupts at the hang: {', '.join(name(q) for q in d['active_irqs']) or 'none (a thread was spinning)'}")
                        print(f"  interrupted context: {name(d['ipsr'] - 16) if d['ipsr'] >= 16 else 'thread mode'}   thread {d['thread']:#010x}")

                    else:
                        print(f"  at r0: {d['at_r0'][0]:#010x} {d['at_r0'][1]:#010x}   thread {d['thread']:#010x}   BFAR {d['bfar']:#010x}")
        elif a.cmd == "clicklog" and a.action == "compare":
            import json
            import ko1_clicklog as kcl
            try:
                lines, data = kcl.compare(m, a.seconds, wired=(pid == 0x006A))
            except RuntimeError as x:
                raise CfgError(str(x)) from None
            print("\n".join(lines))
            with open(a.file if a.file != "clicks.json" else "compare.json", "w") as f:
                json.dump(data, f)
        elif a.cmd == "clicklog":
            import ko1_clicklog as kcl
            try:
                kcl.record(m, a.file)
            except RuntimeError as x:
                raise CfgError(str(x)) from None
        elif a.cmd == "probe":
            v = m.probe({"r": 0, "w": 1, "wb": 2, "pair": 3, "irqs": 4, "cap2": 5, "call": 6}[a.op], int(a.addr, 0), int(a.value, 0))
            print(f"{v:#010x}  ({v})" + (f"  first {v & 0xFFFF}, second {v >> 16}" if a.op == "cap2" else ""))
        elif a.cmd == "rxprobe":
            v = m.rxprobe({"r": 0, "w": 1, "wb": 2, "pair": 3, "cap2": 5}[a.op], int(a.addr, 0), int(a.value, 0))
            print(f"{v:#010x}  ({v})" + (f"  first {v & 0xFFFF}, second {v >> 16}" if a.op == "cap2" else ""))
        elif a.cmd == "spaceprobe":
            import ko1_probe as kp
            for line in kp.space_text(kp.run_space(m.probe)):
                print(line)
        elif a.cmd == "rxspaceprobe":
            for line in rxspaceprobe_lines(m):
                print(line)
        elif a.cmd == "rxcoalesce":
            for line in rxcoalesce_text(m.rxcoalesce_status(), a.seconds, (time.sleep(a.seconds), m.rxcoalesce_status())[1]):
                print(line)
        elif a.cmd == "rxruler":
            for line in rxruler_text(m.rxruler_status(), a.seconds, (time.sleep(a.seconds), m.rxruler_status())[1]):
                print(line)
        elif a.cmd == "rxchainprobe":
            import json
            import ko1_probe as kp
            res = kp.run_dongle(m.rxprobe, only=[x for x in a.only.split(",") if x] or None)
            if a.raw:
                with open(a.raw, "w") as f:
                    json.dump(res, f, indent=1)
                print("saved", a.raw)
        elif a.cmd == "edgeprobe":
            import json
            import ko1_probe as kp
            print("edge probe: keep the mouse moving steadily for the whole run (about 10 s). The ipct-map step triggers each global IPCT channel once; "
                  "if one is linked to another core, that core sees one event (the mouse may reset: that is then the answer)")
            res = kp.run_edge(m.probe, only=[x for x in a.only.split(",") if x] or None)
            if a.raw:
                with open(a.raw, "w") as f:
                    json.dump(res, f, indent=1)
                print("saved", a.raw)
        elif a.cmd == "chainprobe":
            import json
            import ko1_probe as kp
            res = kp.run(m.probe, only=[x for x in a.only.split(",") if x] or None)
            if a.raw:
                with open(a.raw, "w") as f:
                    json.dump(res, f, indent=1)
                print("saved", a.raw)
        elif a.cmd == "plocktrace":
            print(f"mode {m.plock_ref()}; t s, last / min / max us of the accepted checks in each interval")
            m.plock_errors()
            t0 = time.monotonic()
            while time.monotonic() - t0 < a.seconds:
                time.sleep(a.every)
                e = m.plock_errors()
                print(f"{time.monotonic() - t0:6.2f}  " + (f"{e['last']:+4d} {e['min']:+4d} {e['max']:+4d}" if e["min"] <= e["max"] else "  (no check)"))
        elif a.cmd == "plockref":
            print(f"plock reference: {m.plock_ref(None if a.ref == 'status' else a.ref)}  (back to entry after power-up)")
        elif a.cmd == "lod-trace":
            vals = [int(x, 0) for x in a.values.split(",") if x.strip()]
            if not vals or any(not 0 <= v <= 255 or v == 0x87 for v in vals):
                raise CfgError("--values: raw LOD codes 0..255 (0x87 is the 0.7 mm preset and writes something else)")
            do_lod_trace(m, vals, a.seconds, a.rounds, ask=input if a.enter else None)
        elif a.cmd == "sensor":
            do_sensor(m, a.reset)
        elif a.cmd == "channels":
            if a.every:
                do_channel_watch(m, a.seconds, a.every)
            else:
                do_channels(m, a.seconds, a.reset)
        elif a.cmd == "setdown":
            do_setdown(m, a.seconds)
        elif a.cmd == "lod-sweep":
            st, sp_, step = parse_lod_raw(a.start), parse_lod_raw(a.stop), int(a.step, 0)
            if step == 0:
                raise CfgError("--step must not be 0")
            do_lod_sweep(m, st, sp_, step if st <= sp_ else -abs(step))
        elif a.cmd == "reset-settings":
            if not a.yes and input("Factory reset: every profile and setting (including debounce, frame rate and "
                                   "lock) goes back to default, and the mouse restarts. Type YES: ") != "YES":
                print("cancelled")
                sys.exit(1)
            ok = m.factory_reset()
            print("factory reset sent: the mouse saves and restarts" + ("" if ok else
                  " (no reply - expected if it restarted already; run `show` in a few seconds to check)"))
        elif a.cmd == "reset-profile":
            cnt = m.profile_count()
            if not 1 <= a.number <= cnt:
                raise CfgError(f"profile must be 1..{cnt}")
            if not a.yes and input(f"Reset profile {a.number} to factory (DPI, polling, LOD, buttons ...)? "
                                   "Type YES: ") != "YES":
                print("cancelled")
                sys.exit(1)
            m.reset_profile(a.number)
            print(f"profile {a.number} reset to factory and saved")
        elif a.cmd == "profile":
            if a.number is None:
                print(m.active_profile())
            else:
                cnt = m.profile_count()
                if not 1 <= a.number <= cnt:
                    raise CfgError(f"profile must be 1..{cnt}")
                m.set_profile(a.number)
                got = settle(m.active_profile, a.number)
                print(f"active profile -> {got}", "OK" if got == a.number else "MISMATCH")
    except (CfgError, HidOpenError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
