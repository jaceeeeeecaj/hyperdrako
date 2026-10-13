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
XOR = 0x55

PATH_MOUSE = b"\\\\?\\hid#vid_373e&pid_006a&mi_00#7&1#{mouse}"
PATH_KBD = b"\\\\?\\hid#vid_373e&pid_006a&mi_01&col01#7&2#{kbd}"
PATH_VENDOR_DECOY = b"\\\\?\\hid#vid_373e&pid_006a&mi_02#7&3#{vendor-decoy}"
PATH_VENDOR_CFG = b"\\\\?\\hid#vid_373e&pid_006a&mi_03#7&4#{vendor-cfg}"
PATH_BL = b"\\\\?\\hid#vid_373e&pid_b06a&mi_00#7&5#{bl}"


class SimMouse:
    def __init__(self, base, image):
        self.base = base
        self.flash = bytearray(image)           # what is "on the chip"
        self.mode = "app"
        self.reply = None
        self.log = []
        self.fw = (1, 9, 2, 5)
        # config-protocol state (group, set-cmd) -> value / list
        self.stages = [(800, 800), (1600, 1600), (3200, 3200)]
        self.regs = {}                          # (group, getcmd) -> byte

    # -------------------------------------------------------- enumeration
    def enumerate(self, vid, pid):
        def ent(path, iface, page, usage, p):
            return {"path": path, "vendor_id": VID, "product_id": p, "interface_number": iface,
                    "usage_page": page, "usage": usage}
        if self.mode == "app":
            allv = [ent(PATH_MOUSE, 0, 0x01, 0x02, APP_PID), ent(PATH_KBD, 1, 0x01, 0x06, APP_PID),
                    ent(PATH_VENDOR_DECOY, 2, 0xFF01, 0x01, APP_PID),
                    ent(PATH_VENDOR_CFG, 3, 0xFF00, 0x01, APP_PID)]
        else:
            allv = [ent(PATH_BL, 0, 0xFF00, 0x01, BL_PID)]
        return [e for e in allv if (not vid or e["vendor_id"] == vid) and (not pid or e["product_id"] == pid)]

    def takes_features(self, path):
        return path in ((PATH_VENDOR_CFG,) if self.mode == "app" else (PATH_BL,))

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
                n[6:10] = bytes(self.fw)
            else:
                self._cfg(p, n)
        else:
            if cls == 0xB0 and cmd == 0x80:
                n[8:12] = bytes([0x0B, 0x01, 0x02, 0x03])
            elif cls == 0xB0 and cmd == 0x01:
                self.flash = bytearray(b"\xff" * len(self.flash))
            elif cls == 0xB0 and cmd == 0x02:
                cnt, addr = p[6], int.from_bytes(p[7:11], "big")
                o = addr - self.base
                self.flash[o:o + cnt] = bytes(b ^ XOR for b in p[11:11 + cnt])
            elif cls == 0xB0 and cmd == 0x83:
                addr = int.from_bytes(p[7:11], "big")
                o = addr - self.base
                n[11:43] = bytes(b ^ XOR for b in self.flash[o:o + 32])
            elif cls == 0xB0 and cmd == 4:                  # leave bootloader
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
        elif (group, cmd) == (1, 0x96) and p[3] == 2 and getattr(self, "stats", None) is not None:
            if p[7] == 0xFF:
                self.stats[:124] = bytes(124); self.stats[128:176] = bytes(48); self.stats[180:188] = bytes(8); self.stats[190] = 0; n[3] = 1; n[6] = self.stats[124]
            elif p[7] in (0xFC, 0xFB):
                self.stats[176] = 0 if p[7] == 0xFC else 1; n[3] = 1; n[6] = 1 - self.stats[176]
            elif p[7] == 0xFA:
                lead = (self.stats[178] | self.stats[179] << 8) or 80
                n[3] = 3; n[6] = 1 - self.stats[176]; n[7], n[8] = lead & 255, lead >> 8
            elif 0x80 <= p[7] <= 0xBF:
                v = (p[7] - 0x80) * 4; self.stats[178], self.stats[179] = v & 255, v >> 8; n[3] = 1; n[6] = v // 4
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
