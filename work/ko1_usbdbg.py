#!/usr/bin/env python3
"""ko1_usbdbg.py -- the debug channel the mouse's USB interrupt answers itself (plan/36, fw/mouse/usbdbg.c; a build with `--usb-isr-debug`).

    sudo python3 work/ko1_usbdbg.py where [--n 200] [--ms 5]   the context the USB interrupt interrupted: PC, LR, thread; --n: a PC histogram
    sudo python3 work/ko1_usbdbg.py peek ADDR [WORDS]           words (up to 15) at ADDR, '!' for a word that is unreadable or refused
    sudo python3 work/ko1_usbdbg.py reset                       a software reset
    sudo python3 work/ko1_usbdbg.py boot                        into the vendor bootloader (then `ko1` can flash; `ko1_flash.py --yes exit-bl` back)

Wired only (the mouse on its cable, 373e:006a). A vendor control request to the device: no HID, no driver claim, through usbfs (root, or a udev
rule giving the device node to you). It is answered with every thread of the mouse stuck, and with anything below the USB interrupt spinning."""
import argparse, collections, ctypes, fcntl, glob, os, struct, sys, time

VID, PID = 0x373E, 0x006A
PEEK, WHERE, RESET, BOOT = 0xD0, 0xD1, 0xD2, 0xD3


class Ctrl(ctypes.Structure):
    _fields_ = [("bRequestType", ctypes.c_uint8), ("bRequest", ctypes.c_uint8), ("wValue", ctypes.c_uint16), ("wIndex", ctypes.c_uint16),
                ("wLength", ctypes.c_uint16), ("timeout", ctypes.c_uint32), ("data", ctypes.c_void_p)]


USBDEVFS_CONTROL = (3 << 30) | (ctypes.sizeof(Ctrl) << 16) | (ord("U") << 8) | 0     # _IOWR('U', 0, struct usbdevfs_ctrltransfer)


def device():
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            if int(open(f"{d}/idVendor").read(), 16) == VID and int(open(f"{d}/idProduct").read(), 16) == PID:
                return "/dev/bus/usb/%03d/%03d" % (int(open(f"{d}/busnum").read()), int(open(f"{d}/devnum").read()))
        except (OSError, ValueError):
            continue
    sys.exit("no mouse on a cable (373e:006a). The channel is wired only.")


def request(fd, req, value=0, index=0, length=64, timeout_ms=500):
    buf = ctypes.create_string_buffer(max(length, 1))
    c = Ctrl(0xC0, req, value & 0xFFFF, index & 0xFFFF, length, timeout_ms, ctypes.cast(buf, ctypes.c_void_p))
    n = fcntl.ioctl(fd, USBDEVFS_CONTROL, c)
    return buf.raw[:n]


def peek(fd, addr, words=1):
    words = max(1, min(15, words))
    r = request(fd, PEEK, addr & 0xFFFF, addr >> 16, 4 + 4 * words)
    if len(r) < 8:
        sys.exit(f"short reply ({len(r)} bytes): not a --usb-isr-debug build?")
    bad, vals = struct.unpack_from("<I", r)[0], struct.unpack_from(f"<{(len(r) - 4) // 4}I", r, 4)
    return [(None if bad >> k & 1 else v) for k, v in enumerate(vals)]


FIELDS = ("magic", "exc_return", "frame", "pc", "lr", "xpsr", "r0", "r1", "r12", "msp", "psp", "basepri", "icsr", "thread", "frame_bad", "state")


def where(fd):
    r = request(fd, WHERE, length=64)
    if len(r) < 64 or r[:4] != b"DUB1":
        sys.exit(f"unexpected reply {r[:8].hex()}: not a --usb-isr-debug build?")
    return dict(zip(FIELDS, struct.unpack("<16I", r)))


def describe(w):
    mode = "thread (PSP)" if w["exc_return"] & 4 else "an interrupt (MSP)" if w["xpsr"] & 0x1FF else "MSP"
    irq = w["xpsr"] & 0x1FF
    act = w["icsr"] & 0x1FF
    s = [f"interrupted: {mode}" + (f", exception {irq} active (IRQ {irq - 16})" if irq >= 16 else f", exception {irq}" if irq else ""),
         f"  PC {w['pc']:#010x}  LR {w['lr']:#010x}  xPSR {w['xpsr']:#010x}  r0 {w['r0']:#x}  r1 {w['r1']:#x}  r12 {w['r12']:#x}" +
         ("  (frame partly unreadable)" if w["frame_bad"] else ""),
         f"  current thread {w['thread']:#010x}  BASEPRI {w['basepri']:#04x}{'  (interrupts at and below this level masked: irq_lock)' if w['basepri'] else ''}",
         f"  ICSR {w['icsr']:#010x} (active {act}{f' = IRQ {act - 16}' if act >= 16 else ''}, pending {w['icsr'] >> 12 & 0x1FF})  MSP {w['msp']:#010x}  PSP {w['psp']:#010x}",
         f"  channel: state {w['state'] & 0xFF}, requests {w['state'] >> 8 & 0xFFF}, EP0 armed by the interrupt {w['state'] >> 20} times (the driver's thread did not)"]
    return "\n".join(s)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("where"); w.add_argument("--n", type=int, default=1); w.add_argument("--ms", type=float, default=5)
    p = sub.add_parser("peek"); p.add_argument("addr", type=lambda x: int(x, 0)); p.add_argument("words", type=int, nargs="?", default=1)
    sub.add_parser("reset"); sub.add_parser("boot")
    a = ap.parse_args()
    fd = os.open(device(), os.O_RDWR)
    try:
        if a.cmd == "peek":
            for k, v in enumerate(peek(fd, a.addr, a.words)):
                print(f"{a.addr + 4 * k:#010x}: " + ("!" if v is None else f"{v:#010x}"))
        elif a.cmd == "where":
            if a.n <= 1:
                print(describe(where(fd)))
            else:
                pcs, th = collections.Counter(), collections.Counter()
                for _ in range(a.n):
                    x = where(fd); pcs[x["pc"]] += 1; th[x["thread"]] += 1
                    time.sleep(a.ms / 1000)
                print(f"{a.n} samples; PCs:")
                for pc, c in pcs.most_common(20):
                    print(f"  {pc:#010x}  {c:5d}  {100 * c / a.n:5.1f} %")
                print("threads: " + ", ".join(f"{t:#x} {c}" for t, c in th.most_common(8)))
        elif a.cmd in ("reset", "boot"):
            try:
                r = request(fd, RESET if a.cmd == "reset" else BOOT, length=4)
                print(f"{a.cmd}: {r!r}")
            except OSError as e:
                print(f"{a.cmd}: sent ({e}: the mouse went away, as expected)")
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
