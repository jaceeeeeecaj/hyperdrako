#!/usr/bin/env python3
"""ko1 screen -- draw on the dock screen from the host, and read the dock's live status (dongle feature `display`; AGENT_TASK_dongle_display.md stage C).

    ko1 screen status [--loop SECONDS] [--json]     # the mouse status the dock holds (battery, DPI, polling, link quality, lock) + the display engine's state
    ko1 screen face                                  # back to the dongle's own watch face
    ko1 screen clear | fill                          # all off / all on (host mode)
    ko1 screen push FILE.pbm [--keepalive S]         # a 128x64 picture (PBM, P1 or P4; any other size is cropped / padded)
    ko1 screen text "LINE 1" ["LINE 2" ...]          # text in the built-in 3x5 font, scaled to fit
    ko1 screen clock [--seconds]                     # a host-rendered watch face: the time + the dock's battery, until Ctrl-C
    ko1 screen scene FILE.json [--save]              # a scene (ko1_scene): drawn by the dongle itself with live values; --save keeps it across power cycles
    ko1 screen preview FILE.json [--battery N ...]   # the scene as text, from the same VM model (no device)
    ko1 screen save | forget                         # the running scene into the dongle's MRAM / forget the saved one (power-up shows the face)
    ko1 screen vars host0=42 host1=-7 ...            # host variables a scene can show
    ko1 screen clock-set                             # the dongle's clock = this computer's local time (scenes with a clock)
    ko1 screen feed [--every 30] [--once]            # the mouse's settings (ko1 cfg show) -> the scene variables cfg_* (lod, debounce, sleep, click mode...)
    ko1 screen mram-test                             # one 16-byte MRAM write + read back on the dongle (does saving work on this dongle?)

Python:
    import ko1_screen as ks
    d = ks.Display.open()                            # the receiver (373E:006B) with a `display` dongle build
    st = d.status()                                  # dict: battery, dpi, polling_hz, quality, lock_us, channel, engine {...}
    c = ks.Canvas(); c.text("HELLO", 8, 8, scale=3); d.show(c, keepalive=5.0)

How it travels: each message is one 64-byte HID feature report to the receiver itself (target 0, group 6, cmd 0x70 PUT / 0x71 STATUS). The dongle's radio core
copies it into a mailbox in its protocol thread (no interrupt, no IPC message) and the screen core polls it. Only changed bytes are sent: a full picture is about
20 reports, a clock that ticks once a minute is 1..3.

Rate cap: the reports are USB control transfers, handled by the same USB interrupt that serves the mouse at 8 kHz. Display.max_rate (default 10 per second;
--rate) spaces them out; it is the knob gate D3 measures (rxlog / e2e with a stream running) before anything faster. The default is far below what moves
the mouse path in theory, but it is not measured yet.
Keepalive: in host mode the dongle goes back to its own face when no message came for `keepalive` seconds (0 = never), so a stopped host leaves no stale
picture; long-running commands refresh it.
"""
import argparse
import json
import struct
import sys
import time

W, H = 128, 64
HIDDEN_LEFT = 8                     # the dock's window hides columns 0..7 (seen on the dongle); draw from x = 8
FRAMES_PER_S = 20                   # the engine's frame rate (keepalive is counted in frames)


def polling_hz(code):
    """The status byte's polling code, decoded as the dock's own unpack does (0x0E03C324): up to 15 a divider of 1000 Hz, above that (code >> 4) kHz."""
    if code == 0:
        return 0
    return 1000 // code if code <= 15 else (code >> 4) * 1000


class ScreenError(RuntimeError):
    pass


class NoEngine(ScreenError):
    pass


# ------------------------------------------------------------------------------------------------ canvas
FONT = {   # 3x5, one byte per column, bit 0 = top (the dongle engine's digits plus letters)
    "0": (0x1f, 0x11, 0x1f), "1": (0x12, 0x1f, 0x10), "2": (0x1d, 0x15, 0x17), "3": (0x11, 0x15, 0x1f), "4": (0x07, 0x04, 0x1f),
    "5": (0x17, 0x15, 0x1d), "6": (0x1f, 0x15, 0x1d), "7": (0x01, 0x01, 0x1f), "8": (0x1f, 0x15, 0x1f), "9": (0x17, 0x15, 0x1f),
    "A": (0x1e, 0x05, 0x1e), "B": (0x1f, 0x15, 0x0a), "C": (0x0e, 0x11, 0x11), "D": (0x1f, 0x11, 0x0e), "E": (0x1f, 0x15, 0x11),
    "F": (0x1f, 0x05, 0x01), "G": (0x0e, 0x11, 0x1d), "H": (0x1f, 0x04, 0x1f), "I": (0x11, 0x1f, 0x11), "J": (0x08, 0x10, 0x0f),
    "K": (0x1f, 0x04, 0x1b), "L": (0x1f, 0x10, 0x10), "M": (0x1f, 0x02, 0x1f), "N": (0x1f, 0x0e, 0x1f), "O": (0x0e, 0x11, 0x0e),
    "P": (0x1f, 0x05, 0x02), "Q": (0x0e, 0x19, 0x1e), "R": (0x1f, 0x05, 0x1a), "S": (0x12, 0x15, 0x09), "T": (0x01, 0x1f, 0x01),
    "U": (0x0f, 0x10, 0x0f), "V": (0x07, 0x18, 0x07), "W": (0x1f, 0x08, 0x1f), "X": (0x1b, 0x04, 0x1b), "Y": (0x03, 0x1c, 0x03),
    "Z": (0x19, 0x15, 0x13), " ": (0, 0, 0), ":": (0, 0x0a, 0), ".": (0, 0x10, 0), "-": (0x04, 0x04, 0x04), "%": (0x19, 0x04, 0x13),
    "/": (0x18, 0x04, 0x03), "+": (0x04, 0x0e, 0x04), "!": (0, 0x17, 0), "?": (0x01, 0x15, 0x02), "_": (0x10, 0x10, 0x10),
}


class Canvas:
    """A 128x64 1-bit picture in the dock's layout: byte = page * 128 + x, bit = y & 7."""

    def __init__(self, data=None):
        self.buf = bytearray(data if data is not None else bytes(W * H // 8))

    def pixel(self, x, y, on=True):
        if 0 <= x < W and 0 <= y < H:
            if on:
                self.buf[(y >> 3) * W + x] |= 1 << (y & 7)
            else:
                self.buf[(y >> 3) * W + x] &= ~(1 << (y & 7)) & 0xFF

    def get(self, x, y):
        return (self.buf[(y >> 3) * W + x] >> (y & 7)) & 1

    def rect(self, x, y, w, h, on=True, fill=True):
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                if fill or yy in (y, y + h - 1) or xx in (x, x + w - 1):
                    self.pixel(xx, yy, on)

    def glyph(self, ch, x, y, scale=1, on=True):
        for c, col in enumerate(FONT.get(ch.upper(), FONT["?"])):
            for r in range(5):
                if col >> r & 1:
                    self.rect(x + c * scale, y + r * scale, scale, scale, on)

    def text(self, s, x, y, scale=1, on=True):
        """Draws `s` (3x5 font, 1 column gap); returns the x after it."""
        for ch in s:
            self.glyph(ch, x, y, scale, on)
            x += 4 * scale
        return x

    @staticmethod
    def text_width(s, scale=1):
        return max(0, 4 * scale * len(s) - scale)

    def bytes(self):
        return bytes(self.buf)

    @classmethod
    def from_pbm(cls, path):
        data = open(path, "rb").read()
        magic = data[:2]
        if magic not in (b"P1", b"P4"):
            raise ScreenError(f"{path}: not a PBM (P1 / P4) file")
        toks, i = [], 2
        while len(toks) < 2:
            while data[i:i + 1].isspace():
                i += 1
            if data[i:i + 1] == b"#":
                i = data.index(b"\n", i)
                continue
            j = i
            while not data[j:j + 1].isspace():
                j += 1
            toks.append(int(data[i:j]))
            i = j
        w, h = toks
        i += 1
        c = cls()
        if magic == b"P4":
            row = (w + 7) // 8
            for y in range(min(h, H)):
                for x in range(min(w, W)):
                    if data[i + y * row + x // 8] >> (7 - x % 8) & 1:
                        c.pixel(x, y)
        else:
            bits = [ch for ch in data[i:].decode() if ch in "01"]
            for y in range(min(h, H)):
                for x in range(min(w, W)):
                    if bits[y * w + x] == "1":
                        c.pixel(x, y)
        return c

    def ascii(self):
        return "\n".join("".join("#" if self.get(x, y) else "." for x in range(W)) for y in range(H))


# ------------------------------------------------------------------------------------------------ protocol
def request(cmd, msg, tag):
    if len(msg) > 57:
        raise ValueError("a message is at most 57 bytes")
    r = bytearray(64)
    r[2], r[3], r[4], r[5] = 0, 60, 6, cmd          # target 0 (the receiver itself), group 6
    r[6:6 + len(msg)] = msg
    r[63] = tag
    return bytes(r)


def parse_reply(n, tag):
    """The relay's reply (out/display/relay.c) -> dict, or None if it is not one (another build, or a stale reply)."""
    if len(n) < 53 or n[6] != 0x51 or n[8] != tag:
        return None
    st, tel = bytes(n[18:29]), bytes(n[29:53])
    d = {"result": n[7], "head": struct.unpack_from("<I", n, 9)[0], "tail": struct.unpack_from("<I", n, 13)[0], "slots": n[17]}
    # mouse status bytes 1..11 (out/analysis/status_packet.md; index k here = block byte k + 1)
    d["battery"] = st[1] & 0x7F
    d["charging_flag"] = bool(st[1] & 0x80)
    d["dpi"] = st[2] << 8 | st[3]
    d["polling_hz"] = polling_hz(st[4])
    d["quality"] = st[5]
    d["profile"], d["dpi_stages"], d["dpi_stage"] = (st[0] >> 6) + 1, (st[0] >> 3) & 7, st[0] & 7
    d["ce"], d["motion_sync"], d["speed_click"], d["status_nibble"] = st[6] & 1, st[6] >> 1 & 1, st[6] >> 2 & 3, st[6] >> 4
    ext = st[7] == 0xC5
    d["lock_us"] = st[8] if ext else None
    d["channel"] = st[9] if ext else None
    d["has_status"] = any(st)
    d["engine"] = parse_telemetry(tel)
    return d


SCENE_ERRORS = {0: "ok", 1: "bad length", 2: "bad op", 3: "op runs past the code", 4: "bad asset", 5: "bad jump", 6: "bad variable", 7: "CRC mismatch",
                8: "a save is in progress"}


def parse_telemetry(tel):
    """The engine's 24 telemetry bytes (out/display/host.c) -> dict, or None when no engine has published yet."""
    ver = struct.unpack_from("<I", tel, 0)[0]
    if ver == 0:
        return None
    if ver == 1:                                    # the first `display` build (no scenes)
        return {"version": 1, "mode": "host" if tel[4] else "face", "idle_frames": struct.unpack_from("<H", tel, 6)[0],
                "messages": struct.unpack_from("<I", tel, 8)[0], "unknown": struct.unpack_from("<I", tel, 12)[0], "frames": struct.unpack_from("<I", tel, 16)[0]}
    store = tel[18]
    return {"version": ver, "mode": {0: "face", 1: "host", 2: "scene"}.get(tel[4], f"?{tel[4]}"), "scene_error": tel[5],
            "idle_frames": struct.unpack_from("<H", tel, 6)[0], "messages": struct.unpack_from("<H", tel, 8)[0],
            "unknown": struct.unpack_from("<H", tel, 10)[0], "frames": struct.unpack_from("<I", tel, 12)[0], "scene_len": struct.unpack_from("<H", tel, 16)[0],
            "store_slot": "-AB?"[store & 3], "saving": bool(store & 4), "saved_ok": bool(store & 8), "save_failed": bool(store & 16),
            "mram_test": {0: "not run", 1: "ok", 2: "read back wrong"}.get(tel[19], "?"), "scene_crc": struct.unpack_from("<I", tel, 20)[0]}


class Display:
    """The dock screen over the receiver. `link` is a ko1_cfg.Link (anything with xfer(request) -> 64-byte reply)."""

    def __init__(self, link, max_rate=10.0, clock=time.monotonic, sleep=time.sleep):
        self.l, self.max_rate, self.clock, self.sleep = link, max_rate, clock, sleep
        self.tag, self.last_send, self.shown = 0, -1e9, None
        self.sent = 0

    @classmethod
    def open(cls, node=None, **kw):
        import ko1_cfg
        dev, pid = ko1_cfg.open_device("receiver", node)
        return cls(ko1_cfg.Link(dev), **kw)

    def _pace(self):
        gap = 1.0 / self.max_rate if self.max_rate else 0.0
        wait = self.last_send + gap - self.clock()
        if wait > 0:
            self.sleep(wait)
        self.last_send = self.clock()

    def _req(self, cmd, msg=b""):
        for _ in range(3):
            self.tag = self.tag % 255 + 1
            self._pace()
            self.sent += 1
            n = self.l.xfer(request(cmd, msg, self.tag))
            d = parse_reply(n, self.tag)
            if d is not None:
                if d["result"] == 3:
                    raise ScreenError("the dongle got a shortened request (its tag, the last byte, was missing)")
                return d
        raise ScreenError("the dongle does not answer display requests: its radio core is not a build with `display` "
                          "(`ko1 install dongle --dongle-features=+display`)")

    def status(self):
        return self._req(0x71)

    def put(self, msg, timeout=2.0, engine_wait=0.3):
        """One message into the mailbox; waits while it is full (the screen core takes up to 7 per poll, every ~5 ms). 'No engine' is waited out for
        `engine_wait` first: the relay sets up the mailbox on the first request after power-up, and the engine answers on its next poll (~5 ms)."""
        t0 = self.clock()
        while True:
            d = self._req(0x70, msg)
            if d["result"] == 0:
                return d
            if d["result"] == 2 and self.clock() - t0 > engine_wait:
                raise NoEngine("the dongle's screen core has no display engine (or has not started it): "
                               "flash a `display` build of both dongle images (`--dongle-features=+display`)")
            if d["result"] == 1 and self.clock() - t0 > timeout:
                raise ScreenError("the dongle's mailbox stayed full: the screen core is not taking messages")
            self.sleep(0.01)

    # ---- messages (out/display/host.c)
    def write(self, offset, data):
        for i in range(0, len(data), 53):
            chunk = bytes(data[i:i + 53])
            o = offset + i
            self.put(bytes([0x01, o & 0xFF, o >> 8, len(chunk)]) + chunk)

    def mode(self, host, keepalive=0.0):
        frames = min(0xFFFF, int(round(keepalive * FRAMES_PER_S)))
        self.put(bytes([0x02, 1 if host else 0, frames & 0xFF, frames >> 8]))

    def fill(self, byte):
        self.put(bytes([0x03, byte & 0xFF]))
        self.shown = bytes([byte & 0xFF]) * 1024

    def face(self):
        self.mode(False)
        self.shown = None

    # ---- scenes (ko1_scene; out/display/host.c)
    def upload_scene(self, scene, run=True, on_progress=None):
        """Scene bytes (ko1_scene.compile_scene) into the staging buffer, then commit (CRC-checked and validated on the dongle; the running scene is
        replaced only if both pass). Returns the commit's telemetry; raises ScreenError with the engine's reason when it refuses."""
        e = self.wait_engine(timeout=0.5)
        if e and e.get("version", 0) < 2:
            raise ScreenError(f"the dongle's screen engine is version {e.get('version')}: it has no scenes. Reinstall the dongle with `display` "
                              "(./ko1 install dongle --dongle-features=+display ...) to get the scene engine")
        import ko1_scene
        if e and e.get("version") == 2 and len(scene) > ko1_scene.SCENE_MAX_V2:
            raise ScreenError(f"the scene is {len(scene)} bytes; the dongle's screen engine (version 2) holds {ko1_scene.SCENE_MAX_V2}. Reinstall the dongle "
                              f"with `display` from this hyperdrako for scenes up to {ko1_scene.SCENE_MAX}")
        for off in range(0, len(scene), 53):
            chunk = scene[off:off + 53]
            self.put(bytes([0x04, off & 0xFF, off >> 8, len(chunk)]) + chunk)
            if on_progress:
                on_progress(min(1.0, (off + len(chunk)) / len(scene)))
        self.put(bytes([0x05]) + struct.pack("<HI", len(scene), ko1_scene.crc32(scene)))
        if not run:
            return None
        e = self.wait_engine()
        if e.get("scene_error"):
            raise ScreenError(f"the dongle refused the scene: {SCENE_ERRORS.get(e['scene_error'], e['scene_error'])}")
        if e.get("scene_crc") != ko1_scene.crc32(scene):
            raise ScreenError("the dongle did not take the scene (its CRC differs)")
        return e

    def wait_engine(self, cond=lambda e: True, timeout=1.0):
        """The engine's telemetry once it has handled every message sent so far (head == tail) and `cond` holds."""
        t0 = self.clock()
        while True:
            d = self.status()
            e = d["engine"]
            if d["head"] == d["tail"] and e and e.get("version", 0) >= 2 and cond(e):
                return e
            if self.clock() - t0 > timeout:
                return e or {}
            self.sleep(0.01)

    def scene_mode(self):
        self.put(bytes([0x02, 2, 0, 0]))

    def vars(self, values):
        """{index or name: int} -> the dongle's host variables (host0..host31 = 16..47) and cfg variables (cfg_* = 64..111), 10 per message."""
        import ko1_scene
        items = [(ko1_scene._var(k), int(v)) for k, v in values.items()]
        if any(not (16 <= i < 48 or 64 <= i < ko1_scene.NVARS) for i, _ in items):
            raise ScreenError("only host0..host31 (16..47) and the cfg_* variables (64..111) can be set from the host")
        for i in range(0, len(items), 10):
            part = items[i:i + 10]
            self.put(bytes([0x06, len(part)]) + b"".join(struct.pack("<Bi", k, v) for k, v in part))

    def set_clock(self, seconds=None):
        """The dongle's clock: local time in seconds (default: now, in this computer's time zone)."""
        if seconds is None:
            t = time.time()
            seconds = int(t + time.localtime(t).tm_gmtoff)
        self.put(bytes([0x07]) + struct.pack("<I", seconds & 0xFFFFFFFF))

    def save(self, timeout=10.0):
        """The running scene into the dongle's MRAM (the other slot; header last). Waits for the verified result."""
        self.put(bytes([0x08]))
        e = self.wait_engine(lambda e: not e["saving"] and (e["saved_ok"] or e["save_failed"]), timeout)
        if not e or not e.get("saved_ok"):
            raise ScreenError(f"the save did not verify ({e})")
        return e

    def forget(self):
        self.put(bytes([0x0A]))

    def mram_test(self):
        self.put(bytes([0x09]))
        return self.wait_engine(lambda e: e["mram_test"] != "not run")["mram_test"]

    def show(self, canvas, keepalive=0.0, force=False):
        """Send what changed since the last show (all of it the first time), then switch to host mode with `keepalive`. Returns the reports sent."""
        new = canvas.bytes() if isinstance(canvas, Canvas) else bytes(canvas)
        if len(new) != 1024:
            raise ValueError("a picture is 1024 bytes")
        before = self.sent
        for off, run in diff_runs(None if force else self.shown, new):
            self.write(off, run)
        self.shown = new
        self.mode(True, keepalive)
        return self.sent - before


def diff_runs(old, new, gap=6):
    """Byte runs of `new` that differ from `old` (all of `new` when old is None), merging runs closer than `gap` (a message header costs 4 bytes)."""
    if old is None:
        return [(0, new)]
    runs, i = [], 0
    while i < len(new):
        if old[i] == new[i]:
            i += 1
            continue
        j = i
        last = i
        while j < len(new) and j - last <= gap:
            if old[j] != new[j]:
                last = j
            j += 1
        runs.append((i, new[i:last + 1]))
        i = last + 1
    return runs


# ------------------------------------------------------------------------------------------------ the mouse's settings as scene variables
DB_SPECIAL = {"stock": -1, "default": -2}
CLICK_MODES = {"stock": 0, "fast": 1, "safe": 2}


def cfg_values(values, extra=None):
    """The mouse's settings in `ko1 cfg dump` form ({name: typed value}, ko1_cfg.dump_settings / the panel's state) -> {cfg variable index: int}.
    extra: battery, charging, panel-debounce, profile (not part of a dump). The panel's screen.js does the same conversion (its tests compare them).
    Integers as `ko1 cfg` shows them; bools 0 / 1; enums their index (fps: 0 stock, then ko1_cfg's preset order; click: 0 stock, 1 fast, 2 safe;
    set-down-smoothing: 0 stock, 1 reduced; path: 0 thread, 1 direct); debounce in us (-1 stock, -2 the build's default); lod = tenths of a mm."""
    import ko1_scene
    v, out = dict(values or {}), {}
    v.update(extra or {})
    put = lambda name, val: out.__setitem__(ko1_scene.VARS[f"cfg_{name}"], int(val))
    for key, name in (("polling", "polling"), ("dpi-active", "dpi_active"), ("lod-raw", "lod_raw"), ("angle-tune", "angle_tune"), ("sleep", "sleep"),
                      ("panel-debounce", "panel_debounce"), ("profile", "profile"), ("battery", "battery"), ("lock-lead", "lock_lead")):
        if isinstance(v.get(key), (int, float, str)) and str(v[key]).lstrip("-").isdigit():
            put(name, int(v[key]))
    for key in ("angle-snap", "motion-sync", "ripple", "hyper", "competition", "dpi-xy", "lock", "lock-track", "abs", "charging"):
        if isinstance(v.get(key), bool) or v.get(key) in (0, 1):
            put(key.replace("-", "_"), bool(v[key]))
    for i, st in enumerate((v.get("dpi") or [])[:5]):
        try:
            put(f"dpi{i + 1}", int(str(st).lower().split("x")[0]))
        except ValueError:
            pass
    if "lod-raw" in v:
        import ko1_cfg
        try:
            put("lod", round(ko1_cfg.lod_code_to_mm(int(v["lod-raw"])) * 10))
        except (TypeError, ValueError):
            pass
    sc = v.get("speed-click")
    if isinstance(sc, (list, tuple)) and len(sc) == 2:
        put("speed_click", bool(sc[0]) | bool(sc[1]) << 1)
    for k, t in (v.get("debounce") or {}).items():
        if k in ("pre", "post", "plock", "relock"):
            put(f"debounce_{k}", DB_SPECIAL[t] if t in DB_SPECIAL else round(float(t) * 1000))
    if "fps" in v:
        import ko1_cfg
        names = ["stock"] + [p[0] for p in ko1_cfg.FPS_PRESETS]
        if v["fps"] in names:
            put("fps", names.index(v["fps"]))
    cm = v.get("click-mode") or {}
    for side in ("left", "right"):
        if cm.get(side) in CLICK_MODES:
            put(f"click_{side}", CLICK_MODES[cm[side]])
    if v.get("set-down-smoothing") in ("stock", "reduced"):
        put("set_down_smoothing", v["set-down-smoothing"] == "reduced")
    if v.get("path") in ("thread", "direct"):
        put("path", v["path"] == "direct")
    return out


def read_cfg(link):
    """The mouse's settings through the receiver, as `ko1 cfg show` reads them (one query per setting, over the radio link; settings the firmware
    lacks are skipped), plus battery / charging / panel debounce / profile. -> cfg_values()."""
    import ko1_cfg
    m = ko1_cfg.Mouse(link, 2)
    vals = ko1_cfg.dump_settings(m)
    extra = {}
    for key, fn in (("battery", lambda: m.battery()[1]), ("charging", lambda: bool(m.battery()[0])), ("panel-debounce", m.debounce), ("profile", m.profile)):
        try:
            extra[key] = fn()
        except ko1_cfg.CfgError:
            pass
    return cfg_values(vals, extra)


def feed(d, link, every=30.0, once=False, out=print, sleep=time.sleep):
    """Keep the dongle's cfg variables equal to the mouse's settings: read them every `every` seconds, send only what changed (one report per 10)."""
    last = {}
    while True:
        try:
            now = read_cfg(link)
        except Exception as x:                      # the mouse asleep / out of range: try again next round
            if type(x).__name__ != "CfgError":
                raise
            out(f"mouse not answering ({x}); retrying in {every:g} s")
            now = None
        if now is not None:
            changed = {k: v for k, v in now.items() if last.get(k) != v}
            if changed:
                d.vars(changed)
                last.update(changed)
            out(f"{len(now)} settings, {len(changed)} changed and sent")
        if once:
            return last
        sleep(every)


# ------------------------------------------------------------------------------------------------ host-rendered faces
def clock_face(now, st, seconds=False):
    """The user's example as a host-rendered face: the time large, the dock's battery with a bar, the DPI."""
    c = Canvas()
    t = time.strftime("%H:%M:%S" if seconds else "%H:%M", now)
    scale = 4 if seconds else 6
    w = Canvas.text_width(t, scale)
    c.text(t, HIDDEN_LEFT + (W - HIDDEN_LEFT - w) // 2, 6, scale)
    if st and st.get("has_status"):
        b = st["battery"]
        c.rect(HIDDEN_LEFT, 50, 64, 10, fill=False)
        c.rect(HIDDEN_LEFT + 2, 52, b * 60 // 100, 6)
        c.text(f"{b}%", HIDDEN_LEFT + 68, 52, 2)
    return c


# ------------------------------------------------------------------------------------------------ CLI
def fmt_engine(e):
    if not e:
        return "engine: not running on the screen core"
    s = f"engine v{e['version']}, {e['mode']}, {e['messages']} messages, {e['frames']} frames"
    if e["version"] >= 2:
        s += f", scene {e['scene_len']} B" if e["scene_len"] else ", no scene"
        if e["scene_error"]:
            s += f" (last upload refused: {SCENE_ERRORS.get(e['scene_error'], e['scene_error'])})"
        s += f", saved {e['store_slot']}" if e["store_slot"] != "-" else ", nothing saved"
        s += " (saving...)" if e["saving"] else " (save FAILED)" if e["save_failed"] else ""
        if e["mram_test"] != "not run":
            s += f", MRAM test {e['mram_test']}"
    return s


def fmt_status(d):
    e = d["engine"]
    eng = fmt_engine(e)
    if not d["has_status"]:
        return f"no mouse status yet | {eng}"
    lock = "" if d["lock_us"] is None else ("  lock OFF" if d["lock_us"] == 0 else f"  lock {d['lock_us']} us")
    ch = "" if d["channel"] is None else f"  ch {d['channel']}"
    return (f"battery {d['battery']}%  DPI {d['dpi']} (stage {d['dpi_stage'] + 1}/{d['dpi_stages']})  {d['polling_hz']} Hz  quality {d['quality']}{lock}{ch}"
            f"  profile {d['profile']} | {eng}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1 screen", description=__doc__.split("\n")[0])
    ap.add_argument("--rate", type=float, default=10.0, help="at most this many reports per second (default 10; see the module doc)")
    ap.add_argument("--node", help="hidraw node / HID path of the receiver's config interface")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--loop", type=float, metavar="SECONDS", help="repeat every SECONDS until Ctrl-C")
    s.add_argument("--json", action="store_true")
    sub.add_parser("face")
    sub.add_parser("clear")
    sub.add_parser("fill")
    p = sub.add_parser("push")
    p.add_argument("file")
    p.add_argument("--keepalive", type=float, default=0.0, help="seconds until the dongle goes back to its face (0 = stays)")
    t = sub.add_parser("text")
    t.add_argument("lines", nargs="+")
    t.add_argument("--keepalive", type=float, default=0.0)
    c = sub.add_parser("clock")
    c.add_argument("--seconds", action="store_true")
    sp = sub.add_parser("scene")
    sp.add_argument("file")
    sp.add_argument("--save", action="store_true", help="also save it into the dongle's MRAM (runs from power-up)")
    pv = sub.add_parser("preview")
    pv.add_argument("file")
    pv.add_argument("--battery", type=int, default=73)
    pv.add_argument("--dpi", type=int, default=1600)
    pv.add_argument("--time", default="12:34:56")
    pv.add_argument("--frame", type=int, default=0)
    pv.add_argument("--var", action="append", default=[], metavar="hostN=V")
    sub.add_parser("save")
    sub.add_parser("forget")
    vr = sub.add_parser("vars")
    vr.add_argument("assignments", nargs="+", metavar="hostN=V")
    sub.add_parser("clock-set")
    fd = sub.add_parser("feed")
    fd.add_argument("--every", type=float, default=30.0, help="seconds between reads of the mouse's settings (default 30; each read is ~20 queries over the radio)")
    fd.add_argument("--once", action="store_true")
    sub.add_parser("mram-test")
    a = ap.parse_args(argv)
    if a.cmd == "preview":                          # no device
        import ko1_scene
        try:
            s = ko1_scene.compile_scene(a.file)
        except (ko1_scene.SceneError, OSError, ValueError) as x:
            print(f"ko1 screen: {x}", file=sys.stderr)
            return 1
        m = ko1_scene.Model()
        h, mi, se = (int(t) for t in a.time.split(":"))
        m.vars[:16] = [a.battery, a.dpi, 4000, 90, 80, 12, 2, 1, h, mi, se, a.frame, 0, 1, 1, 1]
        for kv in a.var:
            k, v = kv.split("=")
            m.vars[ko1_scene._var(k)] = int(v)
        try:
            m.run(s, a.frame)
        except NotImplementedError:
            print("(the scene draws the built-in face, which the preview leaves out)", file=sys.stderr)
        print(Canvas(m.fb).ascii())
        print(f"{len(s)} bytes ({-(-len(s) // 53) + 1} reports to upload)")
        return 0
    try:
        d = Display.open(a.node, max_rate=a.rate)
        if a.cmd == "status":
            st = d.status()
            if st["engine"] is None:                # the first request after power-up sets up the mailbox; the engine answers on its next poll
                time.sleep(0.05)
                st = d.status()
            try:
                while True:
                    print(json.dumps(st) if a.json else fmt_status(st), flush=True)
                    if not a.loop:
                        return 0
                    time.sleep(a.loop)
                    st = d.status()
            except KeyboardInterrupt:
                return 0
        if a.cmd == "face":
            d.face()
        elif a.cmd in ("clear", "fill"):
            d.fill(0xFF if a.cmd == "fill" else 0)
            d.mode(True)
        elif a.cmd == "push":
            n = d.show(Canvas.from_pbm(a.file), a.keepalive)
            print(f"sent in {n} reports")
        elif a.cmd == "text":
            cv = Canvas()
            longest = max(len(x) for x in a.lines)
            scale = max(1, min((W - HIDDEN_LEFT) // max(1, 4 * longest), (H // len(a.lines)) // 6))
            for i, line in enumerate(a.lines):
                cv.text(line, HIDDEN_LEFT, 2 + i * 6 * scale, scale)
            n = d.show(cv, a.keepalive)
            print(f"sent in {n} reports")
        elif a.cmd == "scene":
            import ko1_scene
            s = ko1_scene.compile_scene(a.file)
            d.set_clock()
            e = d.upload_scene(s)
            print(f"scene running ({len(s)} bytes, {fmt_engine(e)})")
            if a.save:
                e = d.save()
                print(f"saved in slot {e['store_slot']}, verified: it runs from power-up now")
        elif a.cmd == "save":
            e = d.save()
            print(f"saved in slot {e['store_slot']}, verified")
        elif a.cmd == "forget":
            d.forget()
            print("forgotten: the dongle shows its face after the next power-up (the running scene stays until then)")
        elif a.cmd == "vars":
            vals = {}
            for kv in a.assignments:
                k, v = kv.split("=")
                vals[k] = int(v)
            d.vars(vals)
        elif a.cmd == "feed":
            print("the mouse's settings -> the dock's cfg_* variables (Ctrl-C to stop; the values stay until the dongle restarts)")
            try:
                feed(d, d.l, a.every, a.once)
            except KeyboardInterrupt:
                pass
        elif a.cmd == "clock-set":
            d.set_clock()
        elif a.cmd == "mram-test":
            print(f"MRAM test: {d.mram_test()}")
        elif a.cmd == "clock":
            print("host-rendered clock on the dock (Ctrl-C: back to the dongle's face)")
            try:
                while True:
                    st = d.status()
                    d.show(clock_face(time.localtime(), st, a.seconds), keepalive=10.0)
                    time.sleep(1.0 if a.seconds else 5.0)
            except KeyboardInterrupt:
                d.face()
        return 0
    except ScreenError as x:
        print(f"ko1 screen: {x}", file=sys.stderr)
        return 1
    except Exception as x:                          # device errors from ko1_cfg (CfgError) and the HID layer
        if type(x).__name__ in ("CfgError", "HidOpenError", "OSError", "PermissionError", "SceneError", "FileNotFoundError", "JSONDecodeError"):
            print(f"ko1 screen: {x}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    sys.exit(main())
