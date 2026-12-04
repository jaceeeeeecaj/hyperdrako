#!/usr/bin/env python3
"""buttons_watch.py -- what the PC receives from the buttons (evdev: every KO-ONE input node) next to the mouse's own button state (the debug
peek over the cable: stock's pressed mask, the last button mask sent, the middle button's debounce state), for SECONDS, printed at the end.

    sudo python3 work/clicks/buttons_watch.py [SECONDS] [--ramdelta 0x1580]

The RAM addresses are stock's plus the build's RAM shift (the hot path in RAM moves stock's RAM: 0x1580 for the 2026-12-04 builds)."""
import os, struct, select, time, threading, sys
HERE=os.path.dirname(os.path.abspath(__file__)); ROOT=os.path.dirname(os.path.dirname(HERE)); sys.path[:0]=[ROOT, os.path.join(ROOT, "work")]
import argparse
ap=argparse.ArgumentParser(); ap.add_argument("seconds", nargs="?", type=float, default=30); ap.add_argument("--ramdelta", type=lambda v: int(v, 0), default=0x1580); ap.add_argument("--pc-only", action="store_true", help="only the PC side (stock firmware has no debug channel)")
A=ap.parse_args(); D=A.ramdelta; SECS=A.seconds
print(f"watching the buttons for {SECS:g} s: go (one LEFT click first, as a reference; then the button you are checking)", flush=True)
devs=[]; cur=None
for l in open("/proc/bus/input/devices"):
    if l.startswith("N: Name="): cur=l.split("=",1)[1].strip().strip('"')
    if l.startswith("H: Handlers=") and cur and "KO-ONE" in cur:
        for h in l.split("=",1)[1].split():
            if h.startswith("event"): devs.append("/dev/input/"+h)
fds=[]
for p in devs:
    try: fds.append(os.open(p, os.O_RDONLY|os.O_NONBLOCK))
    except OSError: pass
names={0x110:"LEFT",0x111:"RIGHT",0x112:"MIDDLE",0x113:"SIDE",0x114:"EXTRA"}
t0=time.time(); out=[]; lock=threading.Lock()
def ev():
    while time.time()-t0<SECS:
        r,_,_=select.select(fds,[],[],0.2)
        for fd in r:
            buf=os.read(fd,24*256)
            for k in range(0,len(buf)-23,24):
                sec,usec,typ,code,val=struct.unpack_from("llHHi",buf,k); t=sec+usec/1e6
                if typ==1:
                    with lock: out.append(f"{t-t0:7.3f}s PC   {names.get(code,hex(code)):6s} {'down' if val==1 else 'up' if val==0 else 'rep'}")
th=threading.Thread(target=ev); th.start()
import ko1_dbg as kd
if not A.pc_only: link, target = kd.link_for("wired")
prev=None
while time.time()-t0<SECS and A.pc_only: time.sleep(0.2)
while time.time()-t0<SECS:
    a,_,_=kd.peek3(link, target, 0x23009D40 + D, 1, wait=1)
    s,_,_=kd.peek3(link, target, (0x2300B20A + D) & ~3, 1, wait=1)
    bsa=(0x2300A977 + D + 48) & ~3
    bs,_,_=kd.peek3(link, target, bsa, 3, wait=1)
    ports=[]
    for pa in (0x5F938000, 0x5F938200, 0x5F938400, 0x5F938600):
        w,_,_=kd.peek3(link, target, pa + 0xC, 1, wait=1); ports.append(w[0] if w and w[0] is not None else 0)
    sent=(s[0] >> 8 * ((0x2300B20A + D) & 3)) & 0xFF
    v=(a[0] & 0xFF, sent, b"".join(x.to_bytes(4,"little") for x in bs).hex(), tuple(ports))
    if v!=prev:
        with lock: out.append(f"{time.time()-t0:7.3f}s fw   pressed mask {v[0]:#04x}  last sent {v[1]:#04x}  middle engine {v[2]}  pins P0..P3 " + " ".join(f"{x:08x}" for x in v[3]))
        prev=v
th.join()
print("\n".join(sorted(out)))
