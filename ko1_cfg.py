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


def btnstat_decode(b):
    """eager-wake.stats page 4 (buttons): counters (u8, saturating), state, the slam window, the contacts now."""
    con = b[11]
    side = lambda nc, no: ("PRESSED (NC open, NO closed)" if nc and not no else "released (NC closed, NO open)" if not nc and no
                           else "mid-travel (both open)" if nc and no else "both closed (?)")
    return {"press": (b[0], b[2]), "release": (b[1], b[3]), "invalid": b[4], "deferred": b[5], "windows": b[6], "qwait": b[7],
            "state": (b[8], b[9]), "hold": b[10] & 1, "real_lift": b[10] >> 1 & 1, "edges": b[10] >> 4 & 7,
            "contacts": (side(con & 1, con >> 1 & 1), side(con >> 2 & 1, con >> 3 & 1))}


def clickstat_decode(b):
    st = {0: "released", 1: "pressed", 2: "vetoed (anti-slam pair)"}
    con = b[8]
    side = lambda nc, no: ("PRESSED (NC open, NO closed)" if nc and not no else "released (NC closed, NO open)" if not nc and no
                           else "mid-travel (both open)" if nc and no else "both closed (?)")
    return {"press": (b[0], b[2]), "release": (b[1], b[3]), "held": b[4], "veto": b[5], "state": (st.get(b[6], b[6]), st.get(b[7], b[7])),
            "contacts": (side(con & 1, con >> 1 & 1), side(con >> 2 & 1, con >> 3 & 1)), "fallback": (b[9], b[10]), "edge": b[11] & 15,
            "busy": b[11] >> 4}


def eagerstat_decode(p0, p1):
    u = lambda b, i: b[i] | b[i + 1] << 8
    d = {"idle": p0[0], "ch": p0[1], "edges": u(p0, 2), "requests": u(p0, 4), "run": u(p0, 6), "bursts": u(p0, 8), "decodes": u(p0, 10),
         "motion": u(p1, 0), "regular": u(p1, 2), "merged": u(p1, 4), "flight": p1[6], "armed": p1[7], "saved": u(p1, 8), "mark": p1[10], "qwait": p1[11]}
    return d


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
            raise CfgRejected(f"the mouse rejected LOD code {code:#04x} (reply 0xA2): stock v1.9 only accepts 1, 2 and 0x87; "
                              "a source build (`ko1 install mouse`) takes any code.") from None

    # ---- sensor research (source builds; `sensor_value` alone also works on stock)
    def _research(self, length, *payload, what):
        try:
            self.l.xfer(pkt(self.t, length, 1, 8, self.profile, *payload), strict=False)
        except CfgRejected:
            raise CfgRejected(f"the mouse rejected the {what} packet (reply 0xA2): not a build with sensor register access "
                              "(every source build from 2026-12-02 on).") from None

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


    PLOCK_MODES = {0x52: ("entry", "after"), 0x53: ("entry", "measure", "learn"), 0x54: ("entry", "measure")}   # by the query's marker: switch, diagnostic, frequency-lock builds


    RLOCK_FIELDS = (("locked", 0, 1), ("off", 1, 1), ("lead_set", 2, 2), ("period", 4, 2), ("slot", 6, 2), ("build_at", 8, 2), ("neg_room", 10, 2), ("blank", 12, 1),
                    ("hold_run", 13, 1), ("corr_run", 14, 1), ("ticks_per_ms", 15, 1), ("corrections", 16, 2), ("holdovers", 18, 2), ("faults", 20, 2), ("handovers", 22, 2),
                    ("last_correction", 24, 2), ("poll", 26, 1), ("armed", 27, 1), ("late", 28, 2), ("max_entry", 30, 2))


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
    print("(the left column is the name for `ko1 cfg get|set NAME`; `ko1 cfg options` lists what each takes)")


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
    P = "panel"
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
            out("panel settings (any firmware):")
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
    elif name == "speed-click":
        if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, bool) for x in v)):
            raise bad("expected [true, false] style pair")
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


SET_ALIASES = {"ce": "competition"}       # short names accepted by set/get


def do_set(m, name, value):
    name = SET_ALIASES.get(name, name)
    if isinstance(value, (list, tuple)):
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
                       + " ".join(BOOLS) + "   (ko1 cfg options)")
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
            print(f"kept {v:#04x} on profile {m.profile} (saved on the mouse)")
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
    g = sub.add_parser("get", help="read one setting (`ko1 cfg options` lists them)")
    g.add_argument("name")
    s = sub.add_parser("set", help="change one setting (polling, lod-mm, competition (ce), ...; `ko1 cfg options` lists them)")
    s.add_argument("name"); s.add_argument("value", nargs="*", help="omit it to see what the setting accepts")
    d = sub.add_parser("dpi", help="set the DPI stage list, e.g. dpi 800 1600 3200 6400x3200")
    d.add_argument("stages", nargs="+")
    ds = sub.add_parser("dpi-set", help="change ONE stage, e.g. dpi-set 30000 [--stage N] [--activate]")
    ds.add_argument("value"); ds.add_argument("--stage", type=int); ds.add_argument("--activate", action="store_true")
    a = sub.add_parser("dpi-active"); a.add_argument("stage", type=int)
    p = sub.add_parser("profile"); p.add_argument("number", type=int, nargs="?")
    rs = sub.add_parser("reset-settings", help="factory reset, like the web panel: every profile and setting, "
                                               "the mouse restarts")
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
    sub.add_parser("fps-list", help="the sensor frame-rate presets (`ko1 install mouse --fps PRESET`)")
    sub.add_parser("fps-status", help="the frame rate the mouse's build has (its build manifest)")
    lp = sub.add_parser("lod-poke", help="write ANY value 0..255 straight to the LOD register 0x18:0x7A "
                                         "(research build; not saved)")
    lp.add_argument("value")
    pe = sub.add_parser("peek", help="read one sensor register: peek REG (page 0) or peek PAGE:REG (any page, source builds), e.g. peek 0x0C:0x4D")
    pe.add_argument("reg")
    wa = sub.add_parser("watch", help="live view of SQUAL (works on stock) or other page-0 registers")
    wa.add_argument("regs", nargs="*", default=["0x07"])
    wa.add_argument("--interval", type=float, default=0.1)
    wa.add_argument("--count", type=int)
    rp = sub.add_parser("rxprobe", help="register peek / poke on the dongle's radio core (dongle feature rxprobe; diagnostic): r ADDR | w ADDR VALUE | wb ADDR VALUE | pair ADDR ADDR | cap2 ADDR ADDR")
    rp.add_argument("op", choices=("r", "w", "wb", "pair", "cap2"))
    rp.add_argument("addr", nargs="?", default="0", help="peripherals 0x5xxxxxxx, system control 0xE000Exxx, DWT 0xE0001xxx")
    rp.add_argument("value", nargs="?", default="0")
    sub.add_parser("rxspaceprobe", help="the dongle space probe (dongle feature rxspaceprobe): call each marker behind the radio core's last page (does the CPU run code there?)")
    rco = sub.add_parser("rxcoalesce", help="the dongle's coalesce counters (dongle feature coalesce): reports that waited, merges, the deepest HID ring")
    rco.add_argument("--seconds", type=float, default=10)
    rru = sub.add_parser("rxruler", help="the dongle's ruler (fine servo on TIMER021, hardware arrival; dongle feature ruler): armed, samples / rejects per second, evaluation age")
    rru.add_argument("--seconds", type=float, default=10)
    rcp = sub.add_parser("rxchainprobe", help="the dongle's chain-sync questions (plan/17 WP2) through rxprobe: what stock uses on TIMER020 / DPPIC020 / RADIO, TIMER021, a free local DPPI channel, the DWT")
    rcp.add_argument("--only", default="", help="comma-separated step names (after a lost reply: the steps that remain)")
    rcp.add_argument("--raw", help="save every step's values as JSON")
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
        elif a.cmd == "fps-list":
            for i, (name, k, slow, fast) in enumerate(FPS_PRESETS):
                print(f"  {name:8s} {fps_range(k, slow, fast)}")
            print("  stock    each mode's own: Hyper 13.3k-20k, CE and Hyper above 6999 DPI fixed 20k, "
                  "Hyper off 6.7k-20k")
            print("Rates are computed from the registers (unit 07:42 x 1.25 us); the sensor's oscillator drifts "
                  "with temperature, so they are approximate.")
        elif a.cmd == "fps-status":
            f = m.source_fps()
            if f is None:
                raise CfgError("the mouse did not report its frame rate: it is not running a source build with a build manifest")
            print(f"frame rate: {f} (fixed when it was built; another with `ko1 install mouse --fps PRESET`, the presets in `ko1 cfg fps-list`)")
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
        elif a.cmd == "rxprobe":
            v = m.rxprobe({"r": 0, "w": 1, "wb": 2, "pair": 3, "cap2": 5}[a.op], int(a.addr, 0), int(a.value, 0))
            print(f"{v:#010x}  ({v})" + (f"  first {v & 0xFFFF}, second {v >> 16}" if a.op == "cap2" else ""))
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
