"""plan/73 B1: the sensor init's chip-select pattern, boot (soft reset) vs stock's RESTART (lab 'Z' 10 flags 4), from the Teensy's ncsl."""
import sys, os, time, json, subprocess
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import serial, sensor_lab as sl, mouse_trace as mt
from spilog import find_port
def start(ts, ms): ts.reset_input_buffer(); ts.write(f"ncsl {ms}\r".encode())
def finish(ts, ms):
    out = b""; end = time.time() + ms / 1000 + 12
    while time.time() < end:
        out += ts.read(65536)
        if b"NCSL done" in out: break
    ev = []
    for line in out.decode(errors="replace").splitlines():
        if line.startswith("E "):
            p = line.split()[1:]; ev += [(int(p[i]) / 600.0, int(p[i + 1])) for i in range(0, len(p) - 1, 2)]
    return sorted(ev)
def init_seq(ev):
    """the init: NCS falls not on the read grid -- the longest run of falls with gaps < 200 us that is not periodic 250 us reads"""
    n = [x for x, g in ev if g == 0]
    runs, cur = [], [n[0]] if n else []
    for a, b in zip(n, n[1:]):
        if b - a < 200: cur.append(b)
        else: runs.append(cur); cur = [b]
    if cur: runs.append(cur)
    # the init is the run(s) between the last long silence and the start of steady reads: take the biggest cluster of dense falls
    big = max(runs, key=len) if runs else []
    return n, runs, big
def report(name, ev):
    n, runs, big = init_seq(ev)
    gaps = sorted(b - a for a, b in zip(n, n[1:]))
    long_gaps = [round(b - a) for a, b in zip(n, n[1:]) if b - a > 300]
    print(f'{name}: {len(n)} NCS falls, {len(runs)} runs; biggest dense run {len(big)} falls over {round(big[-1] - big[0]) if big else 0} us; '
          f'gaps >300 us (first 30): {long_gaps[:30]}', flush=True)
    return dict(n=n, runs=[len(r) for r in runs])
ts = serial.Serial(find_port('16c0'), 115200, timeout=0.3); ts.write(b'\r'); time.sleep(0.2); ts.read(65536)
res = {}
# RESTART
start(ts, 1500); time.sleep(0.05)
link, tg = mt.link_for('wired'); print('restart queued', sl.z(link, tg, 10, 4).get('ok'), flush=True); link = None
ev = finish(ts, 1500); res['restart'] = report('RESTART', ev)
json.dump(ev, open('out/rig/initcap_restart.json', 'w'))
time.sleep(1)
# boot: link auto (no reset), then wireless (the core reboots) inside the log
subprocess.run([sys.executable, 'work/ko1_dbg.py', '--via', 'wired', 'link', 'auto'], capture_output=True, timeout=30); time.sleep(5)
start(ts, 5000); time.sleep(0.05)
subprocess.run([sys.executable, 'work/ko1_dbg.py', '--via', 'wired', 'link', 'wireless'], capture_output=True, timeout=30)
ev = finish(ts, 5000); res['boot'] = report('BOOT', ev)
json.dump(ev, open('out/rig/initcap_boot.json', 'w'))
ts.close()
