#!/usr/bin/env python3
"""rx_crash.py -- the receiver's crash log over USB (fw/dongle/crashlog.c, plan/48; group 6 cmd 0x7E): the last two faults of its radio core,
kept in retained RAM across resets and the bootloader (not across unplugging).

    python3 work/rx_crash.py               # show both records (the same printout as `work/ko1_dbg.py crash` for the mouse)
    python3 work/rx_crash.py clear         # clear both
    python3 work/rx_crash.py test N        # plant a fault: 2 UsageFault, 3 BusFault, 4 wild stack, 5 kernel panic (the receiver resets, ~2 s)
                                           #   6 S: hang the protocol thread S seconds (0: for ever: unplug to recover; no watchdog)

Two faults in a row, each within 5 s of the receiver's boot, send it to its bootloader (USB 373E:B06B): `./ko1 fw --device receiver --yes exit-bl`
goes back to the app, or flash it from there. `test 2` twice quickly (within 5 s of the reset) shows that path."""
import os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [os.path.dirname(HERE), HERE]
import ko1_cfg as kc
from ko1_dbg import crash_show


def cmd(link, op, arg=0, rounds=3):
    for _ in range(6):
        n = link.xfer(kc.pkt(0, 4, 6, 0x7E, op, arg), rounds=rounds, poll=5)
        if n[6] == 0x46 and n[5] == 0x7E:
            return bytes(n)
        time.sleep(0.02)
    raise SystemExit(f"rx_crash: no valid reply (last {bytes(n[:12]).hex(' ')}): a receiver build without the crash log (before plan/48)?")


def main(argv):
    dev, _ = kc.open_device("receiver"); link = kc.Link(dev, 0.01)
    if argv and argv[0] == "clear":
        r = cmd(link, 1); print("cleared" if r[7] == 1 else f"reply {r[6:8].hex(' ')}"); return 0
    if argv and argv[0] == "test":
        op = int(argv[1], 0); arg = int(argv[2], 0) if len(argv) > 2 else 0
        if op not in (2, 3, 4, 5, 6, 7): raise SystemExit("test 2..7")
        try:
            r = link.xfer(kc.pkt(0, 4, 6, 0x7E, op, arg), rounds=2, poll=30)
            print(f"reply {bytes(r[5:8]).hex(' ')}" + (" (0xEE: did not fault)" if r[7] == 0xEE else ""))
        except Exception as e:  # noqa: BLE001  (a planted fault resets the receiver before it answers)
            print(f"sent ({e.__class__.__name__}: the receiver is resetting)")
        return 0
    b = b""
    for pg in range(8):
        r = cmd(link, 0, pg)
        if r[7] != pg: raise SystemExit(f"page {pg}: reply {r[6:8].hex(' ')}")
        b += r[8:40]
    w = list(struct.unpack("<64I", b))
    crash_show(w[:32], "last crash"); crash_show(w[32:], "the one before")
    r = cmd(link, 0, 8)                                    # (plan/49: the reboot log, page 8: stock's own software resets)
    if r[7] == 8:
        v = struct.unpack_from("<8I", bytes(r), 8)
        if v[0] == 0x3142524B:
            name = {1: "reset A 0x0E0B2288", 2: "reset B 0x0E0B36F0 (after a settings save)", 3: "reset C 0x0E0B63F8", 4: "reboot under the lock 0x0E0B4E68"}.get(v[2], v[2])
            print(f"stock software resets: {v[1]}; the last: {name}, called from {v[3]:#010x}, {(v[5] << 32 | v[4]) / 1e6:.3f} s after boot, reset reason then {v[6]:#x}")
        else:
            print("stock software resets: none recorded")
    r = cmd(link, 0, 9)                                    # (plan/50: the watchdog's hang record, page 9)
    if r[7] == 9:
        v = struct.unpack_from("<4I", bytes(r), 8)
        print(f"watchdog: hung at PC {v[1]:#010x} (LR {v[2]:#010x}), {v[3] / 1e6:.3f} s after boot" if v[0] == 0x31445F4B else "watchdog: no hang recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
