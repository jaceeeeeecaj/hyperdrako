"""teensy.py CMD [TIMEOUT] [END-MARKER...]: one command to the Teensy SWD sketch on /dev/ttyACM0, print the reply (no pyserial)."""
import os, sys, termios, time, select
cmd = sys.argv[1]; tmo = float(sys.argv[2]) if len(sys.argv) > 2 else 15; ends = [m.encode() for m in sys.argv[3:]] or [b"done", b"no answer", b"END", b"gave up", b"resumed", b"?"]
fd = os.open("/dev/ttyACM0", os.O_RDWR | os.O_NOCTTY)
a = termios.tcgetattr(fd); a[0] = 0; a[1] = 0; a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL; a[3] = 0
a[4] = a[5] = termios.B115200; a[6][termios.VMIN] = 0; a[6][termios.VTIME] = 0
termios.tcsetattr(fd, termios.TCSANOW, a)
def drain(t):
    out = b""; end = time.time() + t
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r: out += os.read(fd, 4096)
    return out
drain(0.2)
os.write(fd, b"\n"); time.sleep(0.2); drain(0.2); os.write(fd, cmd.encode() + b"\n")
out = b""; t0 = time.time()
while time.time() - t0 < tmo:
    r, _, _ = select.select([fd], [], [], 0.1)
    if r:
        out += os.read(fd, 4096)
        if any(e in out.split(b"\n")[-2] if out.count(b"\n") >= 1 else False for e in ends) and not out.endswith(b"..."): pass
        last = out.rstrip().split(b"\n")[-1] if out.strip() else b""
        if any(last.startswith(e) or e in last for e in ends) and time.time() - t0 > 0.3: out += drain(0.3); break
sys.stdout.write(out.decode(errors="replace")); os.close(fd)
