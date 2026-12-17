"""plan/75 test 5: is 08:62 the clock trim? Per value: the init core at 1000 us (08:62 = 0x18, the boot level), then 08:62 written by lab
'Z' 2, read back, the lock handed off (lab on), P = 67, the frame from MOTION (servo) -- as pm_trim1_test.py."""
import sys, os, time, subprocess
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import lf_escape as le, sensor_lab as sl, mouse_trace as mt, flock_diag as fd
fd.VARS = ('pm_rs',); Y = fd.syms('builds/hs/mouse_acq_v8.elf')
def rs():
    t = fd.Teensy(); r = t.words(Y['pm_rs'][0], 1)[0]; t.s.close(); return r
def rd(b, r):
    o = subprocess.run([sys.executable, 'work/sensor_dump.py', '--watch', f'{b:x}:{r:x}', '--seconds', '0.3'], capture_output=True, text=True, timeout=60).stdout
    return o.strip().splitlines()[-1].split('=')[-1] if o.strip() else '?'
res = []
for v in [int(x, 0) for x in sys.argv[1].split(',')]:
    link, tg = mt.link_for('wired'); sl.z(link, tg, 10, 36, 100); link = None; time.sleep(1.5)
    r0 = rs(); before = rd(8, 0x62)
    if v >= 0:
        link, tg = mt.link_for('wired'); sl.z(link, tg, 2, 8, 0x62, v); link = None; time.sleep(0.2)
    after = rd(8, 0x62)
    link, tg = mt.link_for('wired'); z = lambda *a: sl.z(link, tg, *a)
    z(1); z(2, 7, 0x42, 67); time.sleep(0.2); link = None
    f = le.frame(4); n = le.LAST_EDGES
    link, tg = mt.link_for('wired'); sl.z(link, tg, 0); link = None
    end = rd(8, 0x62); r1 = rs()
    print(f'08:62 {v:#x}: read {before} -> {after} (after the run {end}); frame at P 67 {f:.3f} us ({n} edges); natural restarts during: {r1 - r0}', flush=True)
    res.append((v, before, after, end, round(f, 3), n))
link, tg = mt.link_for('wired'); sl.z(link, tg, 10, 36, 100); link = None
print(res)
