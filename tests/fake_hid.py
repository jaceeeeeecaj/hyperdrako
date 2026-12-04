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
