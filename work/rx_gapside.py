"""rx_gapside.py SECONDS -- plan/50: which side a gap in the receiver's host reports is on. Every 1 s usbdirect op 6's runs (longest run of microframes a report waited armed and uncollected = the host not polling; with no arm at all = nothing from the mouse; runs >= 8 = 1 ms), then cleared (op 5)."""
import sys, time, struct; sys.path[:0] = ['/app/hyperdrako']
import ko1_cfg as kc
dev, _ = kc.open_device("receiver"); link = kc.Link(dev, 0.01)
end = time.time() + float(sys.argv[1])
link.xfer(kc.pkt(0, 2, 6, 0x7C, 5, 0), rounds=3, poll=5)
while time.time() < end:
    time.sleep(1.0)
    n = link.xfer(kc.pkt(0, 4, 6, 0x7C, 6), rounds=3, poll=5)
    link.xfer(kc.pkt(0, 2, 6, 0x7C, 5, 0), rounds=3, poll=5)
    a, b = struct.unpack_from("<2I", bytes(n), 9 + 40)
    print(f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} wait_max {a & 0xFF} noarm_max {a >> 8 & 0xFF} wait8 {b & 0xFFFF} noarm8 {b >> 16}", flush=True)
