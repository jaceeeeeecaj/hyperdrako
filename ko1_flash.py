#!/usr/bin/env python3
"""
ko1_flash.py - unofficial cross-platform (Linux / Windows / macOS) flasher for the CRDRAKO KO-ONE mouse.

Re-implements what the CRDRAKO PANEL web driver does, reverse-engineered from
the panel's JavaScript (index-*.js) and Config/env-models.json.  Untested against
real hardware by its author: read the notes before using `flash`.

Transport : HID feature reports on the 64-byte vendor interface, report ID 0,
            via ko1_hid.py: /dev/hidraw* on Linux (no dependencies), hidapi on Windows/macOS.
Mouse     : app 373E:006A (wired)  ->  bootloader 373E:B06A
Image     : Intel HEX, flashed as raw bytes at absolute addresses (0x0E067000..)

Commands:
  list                    show HID interfaces for VID 373E
  info                    read firmware version in normal mode (read-only)
  flash FILE.hex          enter bootloader if needed, erase, program, verify, exit
  verify FILE.hex         compare device flash against FILE.hex (needs bootloader)
  dump -o OUT.hex         read flash back from the bootloader into a HEX file
  enter-bl / exit-bl      jump to / leave the bootloader
  udev-rule               print a udev rule so you don't need root (Linux only)
"""
import argparse
import sys
import time

VID = 0x373E
APP_PID = 0x006A
BL_PID = 0xB06A
IMAGE_BASE = 0x0E067000          # start of the stock image (vector table)
XOR = 0x55                       # panel obfuscates payload bytes 11..63 with this
CLS_BL = 0xB0                    # "bootloader" command class
STATUS_OK = (0xA1, 0x02)         # panel accepts both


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


class ProtocolError(RuntimeError):
    pass


class Link:
    """Panel-compatible request/reply handling over feature reports."""

    def __init__(self, dev, target=0, delay=0.001):
        self.dev, self.target, self.delay = dev, target, delay
        self.off = None          # leading junk bytes in replies (0 or 1), auto-detected

    # reply layout: native[0]=status (0xA1 ok), native[4]/[5] echo request [4]/[5]
    def get(self):
        raw = self.dev.get_report()
        if 0xA0 <= raw[0] <= 0xAF:
            self.off = 0
        elif 0xA0 <= raw[1] <= 0xAF:
            self.off = 1
        return raw[self.off or 0:]

    def request(self, p, delay=None, tries=500, poll=30, poll_gap=0.002):
        """Send p until the device acks with status OK and echoes class 0xB0
        (the panel's program/verify loop).  Safe to resend program/read packets."""
        delay = self.delay if delay is None else delay
        for _ in range(tries):
            self.dev.set_report(p)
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
    def app_version(self):
        self.dev.set_report(pkt(self.target, 16, 0, 0x81))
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

    def exit_bl(self):
        self._send_and_reset(pkt(self.target, 1, CLS_BL, 4, bytes([CLS_BL])))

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


def sanity_check(base, img, force):
    import struct
    sp, reset = struct.unpack_from("<II", img, 0)
    problems = []
    if base != IMAGE_BASE:
        problems.append(f"image starts at {base:#x}, stock image starts at {IMAGE_BASE:#x}")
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


def program(link, pkts, delay):
    t0 = time.time()
    for i, (_, _, p) in enumerate(pkts, 1):
        link.request(p, delay=delay)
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


def ensure_bootloader(args):
    link = open_link(args, args.bl_pid)
    if link:
        return link
    app = open_link(args, args.pid)
    if not app:
        raise SystemExit(f"No device found ({VID:04X}:{args.pid:04X} or {VID:04X}:{args.bl_pid:04X}).")
    print(f"App-mode firmware version: {app.app_version()}")
    if not args.yes and input("Enter bootloader now? The mouse stops working until the flash ends [y/N] ").lower() != "y":
        raise SystemExit("aborted")
    app.enter_bl()
    app.dev.close()
    print("Waiting for bootloader...")
    time.sleep(0.5)
    nodes = wait_for_node(VID, args.bl_pid, 20, "bootloader")
    return Link(open_node(pick_config_node(nodes, args.node)), args.target)


def wait_bl_ready(link):
    for _ in range(50):
        v = link.bl_version()
        if v and "B" in v.upper():
            print(f"Bootloader version: {v}")
            time.sleep(1.0)
            return v
        time.sleep(0.5)
    raise SystemExit("Device did not report bootloader mode.")


def cmd_list(a):
    print(f"backend: {ko1_hid.backend().name}")
    for pid in (a.pid, a.bl_pid):
        for n in find_nodes(VID, pid):
            print(n.describe())


def cmd_info(a):
    link = open_link(a, a.pid)
    if not link:
        raise SystemExit("App-mode device not found (is it in bootloader mode? try bl-info via enter-bl).")
    print("firmware:", link.app_version() or "no valid reply")


def cmd_flash(a):
    base, img = load_hex(a.hexfile)
    print(f"{a.hexfile}: {len(img)} bytes at {base:#010x}-{base + len(img) - 1:#010x}")
    sanity_check(base, img, a.force)
    pkts = build_program_packets(base, img, a.target)
    print(f"  {len(pkts)} program packets")
    if a.dry_run:
        print("  first packet:", pkts[0][2].hex(" "))
        print("dry run: nothing sent")
        return
    link = ensure_bootloader(a)
    try:
        wait_bl_ready(link)
        if not a.yes and input("ERASE and reflash? Do not unplug until it finishes. Type YES: ") != "YES":
            raise SystemExit("aborted")
        print("erasing...")
        link.erase()
        program(link, pkts, a.delay)
        verify(link, base, img, a.delay)
        print("verify OK; exiting bootloader")
        link.exit_bl()
    except BaseException:
        print("\n!! Flash did not complete. The device is (probably) still in the bootloader.\n"
              "!! Do NOT unplug it; fix the cause and re-run `flash` - it detects bootloader mode.",
              file=sys.stderr)
        raise
    link.dev.close()
    time.sleep(1.0)
    nodes = wait_for_node(VID, a.pid, 30, "app firmware")
    app = Link(open_node(pick_config_node(nodes, a.node)), a.target)
    time.sleep(0.5)
    print("running firmware version:", app.app_version() or "?")
    print("Done. The vendor recommends 'Reset Settings' in the panel after a major update.")


def cmd_verify(a):
    base, img = load_hex(a.hexfile)
    link = ensure_bootloader(a)
    wait_bl_ready(link)
    verify(link, base, img, a.delay)
    print("device flash matches", a.hexfile)
    leave_bootloader(link, a)


def leave_bootloader(link, a):
    if a.stay:
        print("staying in bootloader (--stay); run `exit-bl` when done")
        return
    link.exit_bl()
    link.dev.close()
    print("left bootloader; waiting for the mouse to come back...")
    time.sleep(1.0)
    nodes = wait_for_node(VID, a.pid, 30, "app firmware")
    app = Link(open_node(pick_config_node(nodes, a.node)), a.target)
    time.sleep(0.5)
    print("running firmware version:", app.app_version() or "?")


def cmd_dump(a):
    if a.like:
        start, tmpl = load_hex(a.like)
        length = len(tmpl)
    else:
        start, length = int(a.start, 0), int(a.length, 0)
    link = ensure_bootloader(a)
    wait_bl_ready(link)
    out, t0 = bytearray(), time.time()
    total = (length + 31) // 32
    for i in range(total):
        out += link.read32(start + 32 * i)
        if (i + 1) % 64 == 0 or i + 1 == total:
            progress("dump", i + 1, total, t0)
    print()
    data = bytes(out[:length])
    if a.like:
        write_hex_like(a.like, a.output, start, data)
    else:
        write_hex(a.output, start, data)
    print(f"wrote {a.output} ({length} bytes from {start:#010x})")
    leave_bootloader(link, a)


def cmd_enter(a):
    ensure_bootloader(a)
    print("in bootloader")


def cmd_exit(a):
    link = open_link(a, a.bl_pid)
    if not link:
        raise SystemExit("bootloader device not found")
    link.exit_bl()
    print("sent exit-bootloader")


def cmd_udev(a):
    print(ko1_hid.udev_rule_text())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pid", type=lambda x: int(x, 0), default=APP_PID, help="app PID (default 0x006A)")
    ap.add_argument("--bl-pid", type=lambda x: int(x, 0), default=BL_PID, help="bootloader PID (default 0xB06A)")
    ap.add_argument("--target", type=int, default=0, help="target ID byte (wired mouse = 0)")
    ap.add_argument("--node", help="force a device path (/dev/hidrawN on Linux; see `list`)")
    ap.add_argument("--backend", choices=["auto", "hidraw", "hidapi"], default=None,
                    help="HID backend (default: hidraw on Linux, hidapi elsewhere)")
    ap.add_argument("--delay", type=float, default=0.001, help="per-packet delay in seconds")
    ap.add_argument("--yes", action="store_true", help="skip confirmation prompts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    sub.add_parser("info").set_defaults(fn=cmd_info)
    f = sub.add_parser("flash")
    f.add_argument("hexfile")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--force", action="store_true", help="skip image sanity checks")
    f.set_defaults(fn=cmd_flash)
    v = sub.add_parser("verify")
    v.add_argument("hexfile")
    v.add_argument("--stay", action="store_true", help="remain in the bootloader afterwards")
    v.set_defaults(fn=cmd_verify)
    d = sub.add_parser("dump")
    d.add_argument("-o", "--output", required=True)
    d.add_argument("--start", default=hex(IMAGE_BASE))
    d.add_argument("--length", default="150740", help="bytes (default: size of the v1.9 mouse image)")
    d.add_argument("--like", metavar="FILE.hex",
                   help="use this hex's address range and record layout (output diffs cleanly against it)")
    d.add_argument("--stay", action="store_true", help="remain in the bootloader afterwards")
    d.set_defaults(fn=cmd_dump)
    sub.add_parser("enter-bl").set_defaults(fn=cmd_enter)
    sub.add_parser("exit-bl").set_defaults(fn=cmd_exit)
    sub.add_parser("udev-rule").set_defaults(fn=cmd_udev)
    a = ap.parse_args(argv)
    try:
        if a.backend:
            ko1_hid.set_backend(a.backend)
        a.fn(a)
    except (HidOpenError, ProtocolError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
