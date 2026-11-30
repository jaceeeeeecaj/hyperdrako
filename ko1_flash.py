#!/usr/bin/env python3
"""
ko1_flash.py - unofficial cross-platform (Linux / Windows / macOS) flasher for the CRDRAKO KO-ONE mouse
and its 8K receiver (dongle).

Re-implements what the CRDRAKO PANEL web driver does, reverse-engineered from
the panel's JavaScript (index-*.js) and Config/env-models.json.  Untested against
real hardware by its author: read the notes before using `flash`.

Transport : HID feature reports on the 64-byte vendor interface, report ID 0,
            via ko1_hid.py: /dev/hidraw* on Linux (no dependencies), hidapi on Windows/macOS.
Mouse     : app 373E:006A (wired)  ->  bootloader 373E:B06A, one image (0x0E067000..)
Receiver  : app 373E:006B          ->  bootloader 373E:B06B (--device receiver), two images, one per MCU;
            the MCU is the packet's target byte: 0 = Cpuapp (screen, button; 0x0E03A800..),
            1 = Cpurad (radio, USB; 0x0E0B1000..). Same 0xB0 command set as the mouse.
Image     : Intel HEX, flashed as raw bytes at absolute addresses

Commands:
  list                    show HID interfaces for VID 373E
  info                    read firmware version(s) in normal mode (read-only)
  flash FILE.hex...       enter bootloader if needed, erase, program, verify, exit
                          (receiver: the Cpuapp and the Cpurad hex, in one bootloader session, like the panel)
  verify FILE.hex...      compare device flash against the file(s) (needs bootloader)
  dump -o OUT.hex         read flash back from the bootloader into HEX file(s)
  enter-bl / exit-bl      jump to / leave the bootloader
  udev-rule               print a udev rule so you don't need root (Linux only)
"""
import argparse
import sys
import time
from collections import namedtuple

VID = 0x373E
APP_PID = 0x006A
BL_PID = 0xB06A
IMAGE_BASE = 0x0E067000          # start of the stock image (vector table)
XOR = 0x55                       # panel obfuscates payload bytes 11..63 with this
CLS_BL = 0xB0                    # "bootloader" command class
STATUS_OK = (0xA1, 0x02)         # panel accepts both

# One flashable MCU. `target` is the packet's [2] byte. Delays are the panel's per-MCU minimums (seconds):
# per program packet, per 4 KiB block (the panel's nCacheSize), per verify read.
Mcu = namedtuple("Mcu", "target key name base size program_delay block_delay verify_delay")
MOUSE_MCU = Mcu(0, "mouse", "mouse (Cpurad)", IMAGE_BASE, 150740, 0.001, 0.001, 0.001)
RX_APP = Mcu(0, "app", "receiver Cpuapp (screen, button)", 0x0E03A800, 46148, 0.001, 0.001, 0.001)
RX_RAD = Mcu(1, "rad", "receiver Cpurad (radio, USB)", 0x0E0B1000, 94212, 0.004, 0.005, 0.005)
# env-models.json: Receiver4K8KPID 006B, Receiver4K8KBLPID B06B, Receiver4K8KFWFile_00/_01, ReceiverOneMcuMultiHex 1
Device = namedtuple("Device", "key pid bl_pid mcus exit_target")
DEVICES = {
    "mouse": Device("mouse", APP_PID, BL_PID, (MOUSE_MCU,), 0),
    "receiver": Device("receiver", 0x006B, 0xB06B, (RX_APP, RX_RAD), 1),
}


# ---------------------------------------------------------------- HID transport
# OS-specific code lives in ko1_hid.py (Linux hidraw, or hidapi on Windows/macOS).
import ko1_hid
from ko1_hid import (HidOpenError, find_nodes, open_node, pick_config_node,  # noqa: E402
                     wait_for_node)


# ------------------------------------------------------------------ protocol
def pkt(target, length, cls, cmd, args=b""):
    p = bytearray(64)
    p[2], p[3], p[4], p[5] = target, length, cls, cmd
    p[6:6 + len(args)] = args
    return bytes(p)


FAST = False                                     # flash --fast (set in main)
FAST_DELAY = 0.0003                              # --fast per-packet wait, s (the panel: 1 ms)


class ProtocolError(RuntimeError):
    pass


class Link:
    """Panel-compatible request/reply handling over feature reports."""

    def __init__(self, dev, target=0, delay=0.001):
        self.dev, self.target, self.delay = dev, target, delay
        self.poll_gap = 0.002    # --fast: 0.0002 (ask again sooner while the bootloader reports busy)
        self.off = None          # leading junk bytes in replies (0 or 1), auto-detected

    # reply layout: native[0]=status (0xA1 ok), native[4]/[5] echo request [4]/[5]
    def get(self):
        raw = self.dev.get_report()
        if 0xA0 <= raw[0] <= 0xAF:
            self.off = 0
        elif 0xA0 <= raw[1] <= 0xAF:
            self.off = 1
        return raw[self.off or 0:]

    def request(self, p, delay=None, tries=500, poll=30, poll_gap=None):
        """Send p until the device acks with status OK and echoes class 0xB0
        (the panel's program/verify loop).  Safe to resend program/read packets.
        delay 0 (--fast): no fixed wait, the reply is polled at once and again while the bootloader says busy."""
        delay = self.delay if delay is None else delay
        poll_gap = self.poll_gap if poll_gap is None else poll_gap
        if not delay:
            poll = max(poll, 300)
        for _ in range(tries):
            self.dev.set_report(p)
            if delay:
                time.sleep(delay)
            n = self.get()
            if n[0] in STATUS_OK and n[4] == CLS_BL:
                return n
            if n[0] < 0xA1:                      # still busy: poll before resending
                for _ in range(poll):
                    time.sleep(poll_gap)
                    n = self.get()
                    if n[0] in STATUS_OK and n[4] == CLS_BL:
                        return n
            # status > 0xA1 (error) or no ack: loop and resend
        raise ProtocolError("device never acknowledged the packet")

    # --- normal-mode query
    def app_version(self, target=None):
        self.dev.set_report(pkt(self.target if target is None else target, 16, 0, 0x81))
        time.sleep(0.1)
        n = self.get()
        if n[0] in STATUS_OK and n[5] == 0x81:
            return ".".join(str(b) for b in n[6:10])
        return None

    # --- bootloader commands
    def bl_version(self):
        self.dev.set_report(pkt(self.target, 6, CLS_BL, 0x80))
        time.sleep(0.1)
        n = self.get()
        if n[0] in STATUS_OK:
            return f"{n[8]:x}.{n[9]:02x}.{n[10]:02x}.{n[11]:02x}"
        return None

    def _send_and_reset(self, p):
        """These commands reboot the MCU, so the USB transfer often dies with
        EPROTO/EIO/ENODEV.  The panel ignores that error too (try/catch)."""
        try:
            self.dev.set_report(p)
        except OSError as e:
            print(f"  (device reset during command: {getattr(e, 'strerror', None) or e}; expected)")

    def enter_bl(self):
        self._send_and_reset(pkt(self.target, 1, 0, 0, bytes([CLS_BL])))

    def exit_bl(self, target=None):
        self._send_and_reset(pkt(self.target if target is None else target, 1, CLS_BL, 4, bytes([CLS_BL])))

    def erase(self, timeout=10.0):
        p = pkt(self.target, 8, CLS_BL, 1)
        self.dev.set_report(p)
        time.sleep(0.1)
        t0 = time.time()
        while time.time() - t0 < timeout:
            n = self.get()
            if n[0] in STATUS_OK:
                return
            time.sleep(0.02)
        raise ProtocolError("erase did not complete")

    def read32(self, addr):
        p = pkt(self.target, 32, CLS_BL, 0x83, bytes([32]) + addr.to_bytes(4, "big"))
        n = self.request(p, delay=self.delay)
        return bytes(b ^ XOR for b in n[11:43])


# ------------------------------------------------------------------- images
def load_hex(path):
    """Intel HEX -> (base_address, bytes). Gaps are zero-filled like the panel."""
    mem, base = {}, 0
    with open(path) as f:
        for ln, line in enumerate(f, 1):
            line = line.strip()
            if not line.startswith(":"):
                continue
            b = bytes.fromhex(line[1:])
            if sum(b) & 0xFF:
                raise SystemExit(f"{path}:{ln}: bad checksum")
            n, a, t, d = b[0], (b[1] << 8) | b[2], b[3], b[4:4 + b[0]]
            if t == 0:
                for i, x in enumerate(d):
                    mem[base + a + i] = x
            elif t == 4:
                base = int.from_bytes(d, "big") << 16
            elif t == 2:
                base = int.from_bytes(d, "big") << 4
            elif t == 1:
                break
    if not mem:
        raise SystemExit("no data records in hex file")
    lo, hi = min(mem), max(mem)
    img = bytearray(hi - lo + 1)
    for a, v in mem.items():
        img[a - lo] = v
    return lo, bytes(img)


def write_hex(path, base, data):
    def rec(addr, t, d):
        b = bytes([len(d), addr >> 8 & 255, addr & 255, t]) + bytes(d)
        return ":" + (b + bytes([-sum(b) & 255])).hex().upper()

    lines, last = [], None
    for off in range(0, len(data), 16):
        a = base + off
        if a >> 16 != last:
            last = a >> 16
            lines.append(rec(0, 4, last.to_bytes(2, "big")))
        lines.append(rec(a & 0xFFFF, 0, data[off:off + 16]))
    lines.append(rec(0, 1, b""))
    with open(path, "w", newline="") as f:
        f.write("\r\n".join(lines) + "\r\n")


def write_hex_like(template, path, lo, data):
    """Write `data` (which starts at address `lo`) using the record layout of an
    existing Intel HEX file: same record boundaries, address records and
    start-address record, so it diffs cleanly against the original."""
    out, base = [], 0
    with open(template, newline="") as f:
        text = f.read()
    eol = "\r\n" if "\r\n" in text else "\n"
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith(":"):
            continue
        lower = line != line.upper()
        b = bytearray.fromhex(line[1:])
        n, a, t = b[0], (b[1] << 8) | b[2], b[3]
        if t == 0:
            off = base + a - lo
            b[4:4 + n] = data[off:off + n]
            b[-1] = -sum(b[:-1]) & 0xFF
        elif t == 4:
            base = int.from_bytes(b[4:6], "big") << 16
        elif t == 2:
            base = int.from_bytes(b[4:6], "big") << 4
        h = b.hex()
        out.append(":" + (h if lower else h.upper()))
    with open(path, "w", newline="") as f:
        f.write(eol.join(out) + eol)


def build_program_packets(base, img, target=0):
    """Same framing as the panel: up to 32 data bytes per packet."""
    out = []
    for off in range(0, len(img), 32):
        chunk = img[off:off + 32]
        n = len(chunk)
        p = bytearray(64)
        p[2], p[3], p[4], p[5], p[6] = target, n + 5, CLS_BL, 2, n
        p[7:11] = (base + off).to_bytes(4, "big")
        p[11:11 + n] = chunk
        for i in range(11, 64):
            p[i] ^= XOR
        out.append((base + off, n, bytes(p)))
    return out


def sanity_check(base, img, force, mcu=MOUSE_MCU):
    import struct
    sp, reset = struct.unpack_from("<II", img, 0)
    problems = []
    if base != mcu.base:
        problems.append(f"image starts at {base:#x}, the stock {mcu.name} image starts at {mcu.base:#x}")
    if len(img) > 2 * mcu.size:
        problems.append(f"image is {len(img)} bytes, more than twice the stock {mcu.name} image ({mcu.size})")
    if not (0x20000000 <= sp < 0x30000000):
        problems.append(f"initial SP {sp:#x} does not look like RAM")
    if not (reset & 1 and base <= reset < base + len(img)):
        problems.append(f"reset vector {reset:#x} is not a Thumb address inside the image")
    if len(img) > 0x100000:
        problems.append(f"image is {len(img)} bytes (> 1 MiB)")
    if problems and not force:
        raise SystemExit("Refusing to flash:\n  " + "\n  ".join(problems)
                         + "\nUse --force only if you are sure.")
    for p in problems:
        print("WARNING (forced):", p)
    print(f"  vector table: SP={sp:#010x} Reset={reset:#010x}")


def progress(label, i, total, t0):
    pct = 100.0 * i / total
    el = time.time() - t0
    eta = el * (total - i) / i if i else 0
    sys.stdout.write(f"\r{label}: {pct:5.1f}%  ({i}/{total})  eta {eta:4.0f}s ")
    sys.stdout.flush()


def program(link, pkts, delay, block_delay=None):
    """Every 128th packet (one 4 KiB block in the panel's nCacheSize bookkeeping) waits block_delay."""
    t0 = time.time()
    block_delay = delay if block_delay is None else max(block_delay, delay)
    for i, (_, _, p) in enumerate(pkts, 1):
        link.request(p, delay=block_delay if i % 128 == 0 else delay)
        if i % 64 == 0 or i == len(pkts):
            progress("program", i, len(pkts), t0)
    print()


def verify(link, base, img, delay):
    t0 = time.time()
    total = (len(img) + 31) // 32
    for i, off in enumerate(range(0, len(img), 32), 1):
        want = img[off:off + 32]
        got = link.read32(base + off)[:len(want)]
        if got != want:
            print()
            raise ProtocolError(f"verify mismatch at {base + off:#010x}")
        if i % 64 == 0 or i == total:
            progress("verify ", i, total, t0)
    print()


# ------------------------------------------------------------------ commands
def open_link(args, pid):
    nodes = find_nodes(VID, pid)
    if not nodes:
        return None
    return Link(open_node(pick_config_node(nodes, args.node)), args.target)


def device(args):
    return DEVICES[args.device]


def mcu_target(args, mcu):
    """The mouse honours an explicit --target (as before); receiver MCUs always use their own index."""
    if args.device == "mouse" and args.target_given:
        return args.target
    return mcu.target


def exit_target(args):
    if args.device == "mouse":
        return args.target
    return device(args).exit_target      # the panel leaves the receiver bootloader with target 1


def app_versions(args, link):
    """[(label, version)] read in normal mode: one per MCU."""
    if args.device == "mouse":
        return [("firmware", link.app_version())]
    return [(f"firmware {m.key} ({m.name})", link.app_version(m.target)) for m in device(args).mcus]


def ensure_bootloader(args):
    link = open_link(args, args.bl_pid)
    if link:
        return link
    app = open_link(args, args.pid)
    if not app:
        raise SystemExit(f"No device found ({VID:04X}:{args.pid:04X} or {VID:04X}:{args.bl_pid:04X}).")
    for label, v in app_versions(args, app):
        print(f"App-mode {label} version: {v}")
    what = ("The mouse stops working" if args.device == "mouse"
            else "The receiver (and the wireless mouse) stops working")
    if not args.yes and input(f"Enter bootloader now? {what} until the flash ends [y/N] ").lower() != "y":
        raise SystemExit("aborted")
    app.enter_bl()
    app.dev.close()
    print("Waiting for bootloader...")
    time.sleep(0.5)
    nodes = wait_for_node(VID, args.bl_pid, 20, "bootloader")
    return Link(open_node(pick_config_node(nodes, args.node)), args.target)


def wait_bl_ready(link, target=None):
    if target is not None:
        link.target = target
    for _ in range(50):
        v = link.bl_version()
        if v and "B" in v.upper():
            print(f"Bootloader version{'' if target is None else f' (target {target})'}: {v}")
            time.sleep(0.2 if FAST else 1.0)
            return v
        time.sleep(0.5)
    raise SystemExit("Device did not report bootloader mode.")


def assign_images(args, paths, require_all):
    """Map each hex file to the MCU whose stock image starts at the same address -> [(mcu, path, base, img)]."""
    dev = device(args)
    plan = []
    for path in paths:
        base, img = load_hex(path)
        mcu = next((m for m in dev.mcus if m.base == base), None)
        if mcu is None and len(dev.mcus) == 1:
            mcu = dev.mcus[0]                    # mouse: sanity_check() reports the unexpected base
        if mcu is None:
            raise SystemExit(f"{path}: image starts at {base:#x}, which is not where either receiver image starts ("
                             + ", ".join(f"{m.key} {m.base:#x}" for m in dev.mcus)
                             + "). The MCU is chosen by image base; refusing.")
        if any(m is mcu for m, *_ in plan):
            raise SystemExit(f"two images given for the {mcu.name}")
        plan.append((mcu, path, base, img))
    if len(dev.mcus) == 1 and len(plan) != 1:
        raise SystemExit("the mouse takes exactly one hex file")
    plan.sort(key=lambda x: x[0].target)
    if require_all and len(plan) < len(dev.mcus) and not args.single:
        raise SystemExit("The panel always writes both receiver images in one bootloader session. Give the Cpuapp "
                         "and the Cpurad hex (the stock one for the core you are not changing), or add --single "
                         "to write only this one (a path the panel never takes).")
    return plan


def cmd_list(a):
    print(f"backend: {ko1_hid.backend().name}")
    for pid in (a.pid, a.bl_pid):
        for n in find_nodes(VID, pid):
            print(n.describe())


def cmd_info(a):
    link = open_link(a, a.pid)
    if not link:
        raise SystemExit("App-mode device not found (is it in bootloader mode? try bl-info via enter-bl).")
    for label, v in app_versions(a, link):
        print(f"{label}:", v or "no valid reply")


def cmd_flash(a):
    plan = assign_images(a, a.hexfiles, require_all=True)
    staged = []
    for mcu, path, base, img in plan:
        t = mcu_target(a, mcu)
        print(f"{path}: {len(img)} bytes at {base:#010x}-{base + len(img) - 1:#010x} -> {mcu.name}, target {t}")
        sanity_check(base, img, a.force, mcu)
        pkts = build_program_packets(base, img, t)
        print(f"  {len(pkts)} program packets")
        staged.append((mcu, t, base, img, pkts))
    if a.dry_run:
        for mcu, t, base, img, pkts in staged:
            print(f"  first packet ({mcu.key}):", pkts[0][2].hex(" "))
        print("dry run: nothing sent")
        return
    link = ensure_bootloader(a)
    try:
        for mcu, t, *_ in staged:
            wait_bl_ready(link, t)
        if not a.yes and input("ERASE and reflash? Do not unplug until it finishes. Type YES: ") != "YES":
            raise SystemExit("aborted")
        t_start = time.time()
        if a.fast:
            link.poll_gap = 0.0002
        for mcu, t, base, img, pkts in staged:
            link.target = t
            print(f"[{mcu.key}] erasing...")
            link.erase()
            if a.fast:                                   # 0.3 ms instead of the panel's 1 ms per packet (not 0: a reply read too soon could be the last
                program(link, pkts, FAST_DELAY, FAST_DELAY)    # packet's ack); each packet still acked before the next, then all of it verified
                if not a.no_verify: verify(link, base, img, FAST_DELAY)
                else: tail = max(0, len(img) - 4096) & ~31; verify(link, base + tail, img[tail:], FAST_DELAY)   # (the last 4 KB even so: 2026-11-30 an
                #  unverified flash lost its final block, the bootloader exited before committing it; reading it back waits for and checks it)
            else:
                program(link, pkts, max(a.delay, mcu.program_delay), mcu.block_delay)
                if not a.no_verify: verify(link, base, img, max(a.delay, mcu.verify_delay))
                else: tail = max(0, len(img) - 4096) & ~31; verify(link, base + tail, img[tail:], max(a.delay, mcu.verify_delay))   # (the last 4 KB even so: 2026-11-30 an
                #  unverified flash lost its final block, the bootloader exited before committing it; reading it back waits for and checks it)
            print(f"[{mcu.key}] " + ("programmed; only the last 4 KB verified (--no-verify)" if a.no_verify else "verify OK"))
        print(f"erase + program + verify: {time.time() - t_start:.1f} s" + ("" if a.fast else "  (--fast: 0.3 ms per packet instead of 1 ms)"))
        print("verify OK; exiting bootloader")
        link.exit_bl(exit_target(a))
    except BaseException:
        print(f"\n!! Flash did not complete. The {a.device} is (probably) still in the bootloader.\n"
              "!! Do NOT unplug it; fix the cause and re-run `flash` - it detects bootloader mode.",
              file=sys.stderr)
        raise
    link.dev.close()
    time.sleep(1.0)
    nodes = wait_for_node(VID, a.pid, 30, "app firmware")
    app = Link(open_node(pick_config_node(nodes, a.node)), a.target)
    time.sleep(0.5)
    if a.device == "mouse":
        print("running firmware version:", app.app_version() or "?")
    else:
        for label, v in app_versions(a, app):
            print(f"running {label}: {v or '?'}")
    print("Done. The vendor recommends 'Reset Settings' in the panel after a major update.")


def cmd_verify(a):
    plan = assign_images(a, a.hexfiles, require_all=False)
    link = ensure_bootloader(a)
    for mcu, path, base, img in plan:
        wait_bl_ready(link, mcu_target(a, mcu))
        verify(link, base, img, max(a.delay, mcu.verify_delay))
        print("device flash matches", path)
    leave_bootloader(link, a)


def leave_bootloader(link, a):
    if a.stay:
        print("staying in bootloader (--stay); run `exit-bl` when done")
        return
    link.exit_bl(exit_target(a))
    link.dev.close()
    print(f"left bootloader; waiting for the {a.device} to come back...")
    time.sleep(1.0)
    nodes = wait_for_node(VID, a.pid, 30, "app firmware")
    app = Link(open_node(pick_config_node(nodes, a.node)), a.target)
    time.sleep(0.5)
    if a.device == "mouse":
        print("running firmware version:", app.app_version() or "?")
    else:
        for label, v in app_versions(a, app):
            print(f"running {label}: {v or '?'}")


def dump_jobs(a):
    """[(mcu, start, length, template_or_None, output_path)]"""
    dev = device(a)
    likes = {}
    for path in a.like or []:
        start, tmpl = load_hex(path)
        mcu = next((m for m in dev.mcus if m.base == start), dev.mcus[0] if len(dev.mcus) == 1 else None)
        if mcu is None:
            raise SystemExit(f"--like {path}: starts at {start:#x}, not at either receiver image base")
        likes[mcu.key] = (path, start, len(tmpl))
    if len(dev.mcus) == 1:
        mcus = list(dev.mcus)
    else:
        mcus = [m for m in dev.mcus if a.mcu in (m.key, "both")]
    jobs = []
    for m in mcus:
        out = a.output
        if len(mcus) > 1:
            stem = out[:-4] if out.lower().endswith(".hex") else out
            out = f"{stem}_{m.key}.hex"
        if m.key in likes:
            path, start, length = likes[m.key]
            jobs.append((m, start, length, path, out))
        else:
            start = int(a.start, 0) if a.start else m.base
            length = int(a.length, 0) if a.length else m.size
            jobs.append((m, start, length, None, out))
    return jobs


def cmd_dump(a):
    jobs = dump_jobs(a)
    link = ensure_bootloader(a)
    for mcu, start, length, tmpl, out_path in jobs:
        wait_bl_ready(link, mcu_target(a, mcu))
        out, t0 = bytearray(), time.time()
        total = (length + 31) // 32
        for i in range(total):
            out += link.read32(start + 32 * i)
            if (i + 1) % 64 == 0 or i + 1 == total:
                progress(f"dump {mcu.key}", i + 1, total, t0)
        print()
        data = bytes(out[:length])
        if getattr(a, "whole", False):                     # a patched image runs on behind the stock length (the modules' code): on until a whole erased page
            extra, why = bytearray(), None
            at = start + 32 * total
            while why is None:
                try:
                    blob = b"".join(link.read32(at + len(extra) + 32 * k) for k in range(128))
                except (Exception, SystemExit) as e:  # noqa: BLE001
                    why = f"reading at {at + len(extra):#010x} failed: {e}"
                    break
                if blob == b"\xff" * len(blob):
                    break
                extra += blob
                if len(extra) >= 0x40000:
                    why = "no erased page within 256 KB"
            if why:
                extra = bytearray()
                print(f"  WARNING: {mcu.key}: {why}. This backup stops at the stock length: if a patched image was on the device, its added code is not in it.")
            data = bytes(out[:length]) if why else (bytes(out) + bytes(extra)).rstrip(b"\xff")
            if len(data) <= length:
                data = bytes(out[:length])
            else:
                data += b"\xff" * (-len(data) % 16)
                print(f"  the image runs {len(data) - length} bytes past the stock length: backed up too")
                tmpl, length = None, len(data)
        if tmpl:
            write_hex_like(tmpl, out_path, start, data)
        else:
            write_hex(out_path, start, data)
        print(f"wrote {out_path} ({length} bytes from {start:#010x}, {mcu.name})")
    leave_bootloader(link, a)


def cmd_enter(a):
    ensure_bootloader(a)
    print("in bootloader")


def cmd_exit(a):
    link = open_link(a, a.bl_pid)
    if not link:
        raise SystemExit("bootloader device not found")
    link.exit_bl(exit_target(a))
    print("sent exit-bootloader")


def cmd_udev(a):
    print(ko1_hid.udev_rule_text())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device", choices=sorted(DEVICES), default="mouse",
                    help="mouse (373E:006A/B06A, default) or receiver (373E:006B/B06B, two images)")
    ap.add_argument("--pid", type=lambda x: int(x, 0), default=None, help="app PID (default: per --device)")
    ap.add_argument("--bl-pid", type=lambda x: int(x, 0), default=None, help="bootloader PID (default: per --device)")
    ap.add_argument("--target", type=int, default=None,
                    help="target ID byte (wired mouse = 0; the receiver's MCUs use 0 and 1 automatically)")
    ap.add_argument("--node", help="force a device path (/dev/hidrawN on Linux; see `list`)")
    ap.add_argument("--backend", choices=["auto", "hidraw", "hidapi"], default=None,
                    help="HID backend (default: hidraw on Linux, hidapi elsewhere)")
    ap.add_argument("--delay", type=float, default=0.001,
                    help="minimum per-packet delay in seconds (each MCU's panel delay is used if larger)")
    ap.add_argument("--yes", action="store_true", help="skip confirmation prompts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    sub.add_parser("info").set_defaults(fn=cmd_info)
    f = sub.add_parser("flash")
    f.add_argument("hexfiles", nargs="+", metavar="FILE.hex",
                   help="mouse: one hex; receiver: the Cpuapp and the Cpurad hex (matched by image base)")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--force", action="store_true", help="skip image sanity checks")
    f.add_argument("--single", action="store_true", help="receiver: allow writing only one of the two images")
    f.add_argument("--fast", action="store_true", help="0.3 ms per packet instead of 1 ms, shorter bootloader waits (every packet is still acknowledged, then all of it verified); "
                                                       "experimental: if a flash fails, run it again without --fast")
    f.add_argument("--no-verify", action="store_true", help="read back only the last 4 KB after programming (an unverified flash once lost its final block): faster; "
                                                            "a bad write then shows only as a bad boot (mouse: recover with wheel + both side buttons at power-up)")
    f.set_defaults(fn=cmd_flash)
    v = sub.add_parser("verify")
    v.add_argument("hexfiles", nargs="+", metavar="FILE.hex")
    v.add_argument("--stay", action="store_true", help="remain in the bootloader afterwards")
    v.set_defaults(fn=cmd_verify)
    d = sub.add_parser("dump")
    d.add_argument("-o", "--output", required=True,
                   help="output hex; receiver with --mcu both: a stem, writes <stem>_app.hex and <stem>_rad.hex")
    d.add_argument("--mcu", choices=["app", "rad", "both"], default="both", help="receiver: which image (default both)")
    d.add_argument("--whole", action="store_true",
                   help="go on behind the length until a whole erased page: the complete patched image (ko1 install's backups use it)")
    d.add_argument("--start", default=None, help="start address (default: the stock image base)")
    d.add_argument("--length", default=None, help="bytes (default: size of the stock v1.9 image)")
    d.add_argument("--like", metavar="FILE.hex", action="append",
                   help="use this hex's address range and record layout (output diffs cleanly against it); "
                        "receiver: give it once per image")
    d.add_argument("--stay", action="store_true", help="remain in the bootloader afterwards")
    d.set_defaults(fn=cmd_dump)
    sub.add_parser("enter-bl").set_defaults(fn=cmd_enter)
    sub.add_parser("exit-bl").set_defaults(fn=cmd_exit)
    sub.add_parser("udev-rule").set_defaults(fn=cmd_udev)
    a = ap.parse_args(argv)
    global FAST
    FAST = bool(getattr(a, "fast", False))
    dev = DEVICES[a.device]
    a.pid = dev.pid if a.pid is None else a.pid
    a.bl_pid = dev.bl_pid if a.bl_pid is None else a.bl_pid
    a.target_given = a.target is not None
    a.target = 0 if a.target is None else a.target
    try:
        if a.backend:
            ko1_hid.set_backend(a.backend)
        a.fn(a)
    except (HidOpenError, ProtocolError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
