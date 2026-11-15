"""
fake_hid.py - a stand-in for the `hid` (hidapi) module with a simulated KO-ONE behind it.

It mimics what Windows/macOS hidapi does, including the awkward parts:
  * several HID collections per device, only one of which takes 64-byte feature reports
  * feature reads come back with the report-ID byte (0) in front (65 bytes)
  * the device resets when it enters/leaves the bootloader: that transfer returns -1,
    and the USB PID changes (006A <-> B06A)

The simulated protocol is the one ko1_flash.py / ko1_cfg.py speak (reverse-engineered
from the CRDRAKO panel), so a green run proves the refactored transport + tools still
agree with it.  It does NOT prove anything about real hardware.
"""
import sys
import types

VID, APP_PID, BL_PID = 0x373E, 0x006A, 0xB06A
RX_PID, RX_BL_PID = 0x006B, 0xB06B
XOR = 0x55


def _paths(app_pid, bl_pid):
    a, b = f"pid_{app_pid:04x}".encode(), f"pid_{bl_pid:04x}".encode()
    return (b"\\\\?\\hid#vid_373e&" + a + b"&mi_00#7&1#{mouse}",
            b"\\\\?\\hid#vid_373e&" + a + b"&mi_01&col01#7&2#{kbd}",
            b"\\\\?\\hid#vid_373e&" + a + b"&mi_02#7&3#{vendor-decoy}",
            b"\\\\?\\hid#vid_373e&" + a + b"&mi_03#7&4#{vendor-cfg}",
            b"\\\\?\\hid#vid_373e&" + b + b"&mi_00#7&5#{bl}")


PATH_MOUSE, PATH_KBD, PATH_VENDOR_DECOY, PATH_VENDOR_CFG, PATH_BL = _paths(APP_PID, BL_PID)


class SimMouse:
    pl = bytearray(168)                     # the button-pin logger block (control bytes + ring), see out/stats_patch.py PL_*
    rl = bytearray(168)                     # the radio-slot logger block, see out/stats_patch.py RL_*
    pincnf = [0] * 12
    hd_lead = hd_flags = 0              # the click build's own settings block: lead in us, flags (bit 0 tracking off, bits 1-2 left mode, 3-4 right mode)
    """The wired mouse by default. With `regions` ({target: (base, image)}) and the receiver PIDs it is the
    8K receiver: one flash region per MCU, selected by the packet's target byte, as the panel drives it."""

    def __init__(self, base, image, app_pid=APP_PID, bl_pid=BL_PID, regions=None):
        self.base = base
        self.flash = bytearray(image)           # what is "on the chip" (mouse: the one region)
        self.app_pid, self.bl_pid = app_pid, bl_pid
        self.paths = _paths(app_pid, bl_pid)
        self.regions = ({t: (b, bytearray(img)) for t, (b, img) in regions.items()} if regions
                        else {None: (base, self.flash)})
        self.mode = "app"
        self.reply = None
        self.log = []
        self.fw = (1, 9, 2, 5)
        self.erased, self.exits = [], []        # targets, in order
        # config-protocol state (group, set-cmd) -> value / list
        self.stages = [(800, 800), (1600, 1600), (3200, 3200)]
        self.regs = {}                          # (group, getcmd) -> byte

    def region(self, target):
        if None in self.regions:
            return self.regions[None]
        assert target in self.regions, f"bootloader packet for unknown MCU target {target}"
        return self.regions[target]

    # -------------------------------------------------------- enumeration
    def enumerate(self, vid, pid):
        def ent(path, iface, page, usage, p):
            return {"path": path, "vendor_id": VID, "product_id": p, "interface_number": iface,
                    "usage_page": page, "usage": usage}
        mouse, kbd, decoy, cfg, bl = self.paths
        if self.mode == "app":
            allv = [ent(mouse, 0, 0x01, 0x02, self.app_pid), ent(kbd, 1, 0x01, 0x06, self.app_pid),
                    ent(decoy, 2, 0xFF01, 0x01, self.app_pid),
                    ent(cfg, 3, 0xFF00, 0x01, self.app_pid)]
        else:
            allv = [ent(bl, 0, 0xFF00, 0x01, self.bl_pid)]
        return [e for e in allv if (not vid or e["vendor_id"] == vid) and (not pid or e["product_id"] == pid)]

    def takes_features(self, path):
        return path in ((self.paths[3],) if self.mode == "app" else (self.paths[4],))

    # ------------------------------------------------------------ protocol
    def handle(self, data):
        p = bytes(data[1:])                     # drop report ID
        target, cls, cmd = p[2], p[4], p[5]
        n = bytearray(64)
        n[0], n[4], n[5] = 0xA1, cls, cmd
        resets = False
        if self.mode == "app":
            if cls == 0 and cmd == 0 and p[6] == 0xB0:      # enter bootloader
                self.mode, resets = "bl", True
            elif cls == 0 and cmd == 0x81:
                n[6:10] = bytes(self.fw) if None in self.regions else bytes(self.fw[:3]) + bytes([5 + target])
            else:
                self._cfg(p, n)
        else:
            if cls == 0xB0 and cmd == 0x80:
                n[8:12] = bytes([0x0B, 0x01, 0x02, 0x03 + (target or 0)])
            elif cls == 0xB0 and cmd == 0x01:
                base, fl = self.region(target)
                fl[:] = b"\xff" * len(fl)
                self.erased.append(target)
            elif cls == 0xB0 and cmd == 0x02:
                base, fl = self.region(target)
                cnt, addr = p[6], int.from_bytes(p[7:11], "big")
                o = addr - base
                assert 0 <= o and o + cnt <= len(fl), f"program {addr:#x}+{cnt} outside MCU target {target}"
                fl[o:o + cnt] = bytes(b ^ XOR for b in p[11:11 + cnt])
            elif cls == 0xB0 and cmd == 0x83:
                base, fl = self.region(target)
                addr = int.from_bytes(p[7:11], "big")
                o = addr - base
                chunk = bytes(fl[max(o, 0):max(o, 0) + 32]) if 0 <= o < len(fl) else b""
                n[11:43] = bytes(b ^ XOR for b in chunk.ljust(32, b"\xff"))
            elif cls == 0xB0 and cmd == 4:                  # leave bootloader
                self.exits.append(target)
                self.mode, resets = "app", True
        self.reply = None if resets else bytes(n)
        return -1 if resets else 65

    def _cfg(self, p, n):
        group, cmd = p[4], p[5]
        n[6] = p[6]
        if (group, cmd) == (0, 0x83):
            n[6], n[7] = 0, 87
        elif (group, cmd) == (0, 0x82):
            n[6] = 1
        elif (group, cmd) == (0, 0x86):
            n[6] = 4
        elif (group, cmd) == (1, 0x81):
            n[7] = len(self.stages)
            for i, (x, y) in enumerate(self.stages):
                o = 8 + 4 * i
                n[o:o + 4] = bytes([x >> 8, x & 255, y >> 8, y & 255])
        elif (group, cmd) == (1, 1):
            cnt = p[7]
            self.stages = [((p[8 + 4 * i] << 8) | p[9 + 4 * i], (p[10 + 4 * i] << 8) | p[11 + 4 * i])
                           for i in range(cnt)]
        elif (group, cmd) == (1, 8) and getattr(self, "stock_lod_gate", False) \
                and ((p[7] & 0x7F) not in (1, 2, 7) or p[3] != 2):
            n[0] = 0xA2                          # stock v1.9 protocol gate
        elif (group, cmd) == (1, 8) and p[3] == 4:          # research build: poke
            self.pokes = getattr(self, "pokes", []) + [(p[7], p[8], p[9])]
        elif (group, cmd) == (1, 8) and p[3] == 3:          # research build: peek select
            self.peek_sel = p[7]
        elif (group, cmd) in ((0, 0x00), (0, 0x0D)):           # resets: recorded, never applied
            self.resets = getattr(self, "resets", []) + [bytes(p[3:8])]
        elif (group, cmd) == (1, 0x96) and p[3] == 3 and getattr(self, "db", None) is not None \
                and (0xC0 <= p[7] <= 0xC4 or p[7] == 0xC8):
            nf = getattr(self, "fps_presets", None)      # None: on/off-only firmware (13-byte reply)
            if p[7] == 0xC4:
                self.db_hf = p[8] if nf else p[8] & 1
            elif p[7] != 0xC8:
                self.db[p[7] - 0xC0] = p[8]
            stock = self.db_stock                       # firmware's own: press defer, release defer, locks
            dflt = (0, self.db_panel, stock[2], stock[3])
            fine = nf and getattr(self, "db_fine", True)   # frame-rate builds also have 0.1 ms debounce

            def us(b, i):
                if b == 255 or b == 0:
                    return (stock[i] if b == 255 else dflt[i]) * 1000
                if b < 102 or not fine:
                    return min(b - 1, 100) * 1000
                q, r = divmod(b - 102, 9)
                return max(q * 1000 + (r + 1) * 100, 1000)
            eff = [us(b, i) for i, b in enumerate(self.db)]
            n[3] = 13; n[6:10] = bytes(self.db); n[10:14] = bytes(x // 1000 for x in eff); n[14:18] = bytes(stock)
            n[18] = getattr(self, "db_hf", 0)
            if nf:
                n[3] = 14; n[19] = nf
            if fine:
                n[3] = 28
                for i, x in enumerate(eff):
                    n[20 + 2 * i], n[21 + 2 * i] = (x // 100) & 0xFF, (x // 100) >> 8
        elif (group, cmd) == (1, 0x96) and p[3] == 5 and getattr(self, "click", False):          # the click build's latency log (48 u16 bins, a path byte)
            lt = getattr(self, "lat", None)
            if lt is None:
                lt = self.lat = [0] * 48
            if not hasattr(self, "lat_path"):
                self.lat_path = 0
            k = p[7]
            if k == 48:
                self.lat[:] = [0] * 48; v = 0
            elif k == 50 or k == 51:
                self.lat_path = k - 50; v = 0
            elif k == 49:
                v = self.lat_path
            else:
                v = lt[k] if k < 48 else 0
            n[3] = 3; n[6], n[7], n[8] = v & 255, v >> 8, k
        elif (group, cmd) == (1, 0x96) and p[3] == 4 and getattr(self, "click", False):          # the click build's sync-correction counters (u16 x 6)
            sy = getattr(self, "sync", None)
            if sy is None:
                sy = self.sync = [0] * 6
            k = p[7]
            if k == 6:
                self.sync[:] = [0] * 6; v = 0
            else:
                v = sy[k] if k < 6 else 0
            n[3] = 3; n[6], n[7], n[8] = v & 255, v >> 8, k
        elif (group, cmd) == (1, 0x96) and p[3] == 11 and getattr(self, "probe_model", None) is not None:      # the probe module: probe_model(op, addr, val) -> (reply op, result)
            import struct as _st
            addr, val = _st.unpack("<II", bytes(p[8:16]))
            rop, res = self.probe_model(p[7], addr, val)
            n[3] = 7; n[6] = 0x50; n[7] = rop; n[8:12] = _st.pack("<I", res & 0xFFFFFFFF); n[12] = p[16]
        elif (group, cmd) == (1, 0x96) and p[3] == 2 and getattr(self, "stats", None) is not None:
            if p[7] == 0xFF:
                self.stats[:124] = bytes(124); self.stats[128:176] = bytes(48); self.stats[180:188] = bytes(8); self.stats[190] = 0; n[3] = 1; n[6] = self.stats[124]
            elif p[7] in (0xFC, 0xFB):
                self.stats[176] = 0 if p[7] == 0xFC else 1; n[3] = 1; n[6] = 1 - self.stats[176]
            elif p[7] == 0xFA and getattr(self, "click", False):
                n[3] = 3; n[6] = 1; n[7] = self.hd_lead or 80; n[8] = self.hd_flags | 0x20
            elif p[7] == 0xFA:
                lead = (self.stats[178] | self.stats[179] << 8) or 80
                n[3] = 3; n[6] = 1 - self.stats[176]; n[7], n[8] = lead & 255, lead >> 8
            elif getattr(self, "click", False) and p[7] < 0x80:
                self.hd_lead = p[7]; n[3] = 1; n[6] = self.hd_lead
            elif getattr(self, "click", False) and 0x80 <= p[7] <= 0xBF:
                self.hd_lead = (p[7] - 0x80) * 4; n[3] = 1; n[6] = p[7] - 0x80
            elif 0x80 <= p[7] <= 0xBF:
                v = (p[7] - 0x80) * 4; self.stats[178], self.stats[179] = v & 255, v >> 8; n[3] = 1; n[6] = v // 4
            elif p[7] in (0xF9, 0xF8, 0xF7) and getattr(self, "track", False):
                if p[7] != 0xF7:
                    self.stats[177] = 1 if p[7] == 0xF9 else 0
                n[3] = 1; n[6] = self.stats[177]
            elif p[7] in (0xD0, 0xD1, 0xD5, 0xD6) and getattr(self, "radiolog", False):          # the radio-slot logger
                rl = self.rl
                if p[7] == 0xD0:
                    rl[:] = bytes(len(rl)); rl[0] = 1; n[3] = 1; n[6] = 1
                elif p[7] == 0xD1:
                    rl[0] = 0; n[3] = 1; n[6] = 0
                elif p[7] == 0xD6:
                    rl[2] = 0; n[3] = 1; n[6] = 0
                else:
                    q = rl[2]; n[3] = 3; n[6:9] = rl[q:q + 3]; rl[2] = q + 3
            elif p[7] in (0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7) and getattr(self, "pinscan", False):    # the pin scan (block as out/stats_patch.py PS_*)
                ps = self.ps
                if p[7] in (0xD1, 0xD2, 0xD3, 0xD4, 0xD7):                   # every one restores first: touched masks cleared, disarmed
                    ps[0] = 0; ps[24:40] = bytes(16)
                if p[7] in (0xD1, 0xD2):
                    n[3] = 1; n[6] = 1
                elif p[7] in (0xD3, 0xD4, 0xD7):
                    mode = {0xD7: 0, 0xD3: 1, 0xD4: 2}[p[7]]
                    ps[1] = mode; ps[4:8] = bytes(4); ps[40:104] = bytes(64)
                    cnt = 0
                    for k, np_ in enumerate((12, 12, 12, 14)):
                        m = sum(1 << q for q in range(np_) if mode and self.ps_cnf[k][q] == 2)
                        ps[24 + 4 * k:28 + 4 * k] = m.to_bytes(4, "little"); cnt += bin(m).count("1")
                    ps[0] = 1; n[3] = 1; n[6] = cnt
                elif p[7] == 0xD6:
                    ps[2] = 0; n[3] = 1; n[6] = 0
                    if ps[0]:                                                 # counting: the tick count moves between two reads
                        ps[4] = (ps[4] + 1) & 0xFF
                else:
                    q = ps[2]; n[3] = 3; n[6:9] = ps[q:q + 3]; ps[2] = q + 3
            elif p[7] in (0xD0, 0xD1, 0xD2, 0xD5, 0xD6) and getattr(self, "pinlog", False):          # the button-pin logger
                pl = self.pl
                if p[7] == 0xD0:
                    pl[:] = bytes(len(pl)); pl[0] = 1; n[3] = 1; n[6] = 1
                elif p[7] == 0xD1:
                    pl[0] = 0; n[3] = 1; n[6] = 0
                elif p[7] == 0xD6:
                    pl[2] = 0; n[3] = 1; n[6] = 0
                elif p[7] == 0xD5:
                    q = pl[2]; n[3] = 3; n[6:9] = pl[q:q + 3]; pl[2] = q + 3
                else:
                    pl[0] = 0
                    for i, v in enumerate(self.pincnf):
                        pl[12 + 4 * i:16 + 4 * i] = v.to_bytes(4, "little")
                    n[3] = 1; n[6] = 1
            elif getattr(self, "click", False) and p[7] in (0xE7, 0xE8, 0xE9):                    # the motion path: ask / thread / direct (flags bit 5)
                if p[7] == 0xE7:
                    n[3] = 1; n[6] = (self.hd_flags >> 5) & 1
                else:
                    self.hd_flags = (self.hd_flags & ~0x20) | (0x20 if p[7] == 0xE9 else 0)
                    n[3] = 1; n[6] = 1 if p[7] == 0xE9 else 0
            elif getattr(self, "click", False) and p[7] in (0xEA, 0xEB):                    # reduced set-down smoothing off / on (flags bit 7)
                self.hd_flags = (self.hd_flags & ~0x80) | (0x80 if p[7] == 0xEB else 0)
                n[3] = 1; n[6] = 1 if p[7] == 0xEB else 0
            elif getattr(self, "click", False) and p[7] in (0xEC, 0xED):                    # absolute positions on / off (flags bit 6)
                self.hd_flags = (self.hd_flags & ~0x40) | (0x40 if p[7] == 0xEC else 0)
                n[3] = 1; n[6] = 1 if p[7] == 0xEC else 0
            elif getattr(self, "click", False) and (p[7] in (0xF9, 0xF8, 0xEF) or p[7] in (0xE0, 0xE1, 0xE2, 0xE4, 0xE5, 0xE6, 0xF0, 0xF1, 0xF2)):     # the click build
                if p[7] == 0xEF:
                    self.hd_lead = 0; self.hd_flags = 0xE0; n[3] = 1; n[6] = 1
                elif p[7] in (0xF9, 0xF8):
                    self.hd_flags = (self.hd_flags & ~0x01) | (0 if p[7] == 0xF9 else 0x01)
                    n[3] = 1; n[6] = 1 if p[7] == 0xF9 else 0
                else:
                    base, m = p[7] & 0xFC, p[7] & 3
                    mask, val = {0xE0: (0x06, m << 1), 0xE4: (0x18, m << 3), 0xF0: (0x1E, m * 0x0A)}[base]
                    self.hd_flags = (self.hd_flags & ~mask) | val
                    n[3] = 1; n[6] = m
            elif p[7] in (0xFE, 0xFD):
                self.stats[124] = 1 if p[7] == 0xFE else 0; n[3] = 1; n[6] = self.stats[124]
            else:
                n[3] = 16; n[6:22] = self.stats[16 * p[7]:16 * p[7] + 16]
        elif (group, cmd) == (1, 0x96):
            n[3] = 1
            sel = getattr(self, "peek_sel", 7)
            n[6] = getattr(self, "last_read", 0)
            self.last_read = getattr(self, "sensor", {}).get(sel, sel ^ 0x5A)
        elif cmd < 0x80:
            self.regs[(group, cmd | 0x80)] = p[7]
            if (group, cmd) == (0, 7):
                self.regs[(0, 0x87)] = p[8]      # sleep: high byte at [7], low at [8]
            if (group, cmd) == (0, 0x1A):
                self.speed_click = (p[7], p[8])   # Speed Click: two flags
        else:
            n[7] = self.regs.get((group, cmd), 1)
            if (group, cmd) == (0, 0x87):
                n[7], n[8] = 0, 120
            if (group, cmd) == (0, 0x9A):
                n[7], n[8] = getattr(self, "speed_click", (0, 0))


class _Device:
    sim = None

    def __init__(self):
        self.path = None

    def open_path(self, path):
        if path not in {e["path"] for m in (0, 1) for e in self._all()}:
            raise OSError("open failed")
        self.path = path

    @classmethod
    def _all(cls):
        saved = cls.sim.mode
        out = []
        for mode in ("app", "bl"):
            cls.sim.mode = mode
            out += cls.sim.enumerate(0, 0)
        cls.sim.mode = saved
        return out

    def error(self):
        return "simulated transfer error"

    def send_feature_report(self, data):
        if not self.sim.takes_features(self.path):
            return -1
        assert len(data) == 65 and data[0] == 0, "feature reports must be 65 bytes with ID 0"
        return self.sim.handle(data)

    def get_feature_report(self, report_id, max_length):
        if not self.sim.takes_features(self.path):
            raise OSError("get_feature_report failed")
        assert report_id == 0 and max_length == 65
        r = self.sim.reply or bytes(64)
        return list(bytes([0]) + r)             # Windows-style: report ID byte in front

    def close(self):
        self.path = None


def install(sim):
    """Make `import hid` return a fake backed by `sim`."""
    _Device.sim = sim
    mod = types.ModuleType("hid")
    mod.enumerate = lambda vid=0, pid=0: sim.enumerate(vid, pid)
    mod.device = _Device
    sys.modules["hid"] = mod
    return mod
