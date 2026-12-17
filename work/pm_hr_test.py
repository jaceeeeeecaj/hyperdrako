"""plan/73 B1: the boot's sensor sequence at runtime (lab 'Z' 10 flags), each variant: driver back? frame after. Soft reset if the driver stays down."""
import sys, os, time, subprocess
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import lf_escape as le, flock_diag as fd, sensor_lab as sl, mouse_trace as mt
ELF = sys.argv[2] if len(sys.argv) > 2 else 'builds/hs/mouse_acq_v3.elf'; D = 0x37C0
fd.VARS = ('pm_hr',); Y = fd.syms(ELF)
def state():
    t = fd.Teensy(); b = lambda a: t.words((a + D) & ~3, 1)[0] >> (8 * ((a + D) & 3)) & 0xFF
    a, _ = Y['pm_hr']; hr = t.words(a, 6); r = dict(BD2D=b(0x2300BD2D), BD2C=b(0x2300BD2C), hr_runs=hr[0], hr_ok=hr[1], hr_ms=round(hr[2] / 1000, 1), hr_flags=hr[3], polls=hr[4], pp=hr[5]); t.s.close(); return r
def regs():
    link, tg = mt.link_for('wired'); z = lambda *a: sl.z(link, tg, *a); z(1)
    try: return {**{f'0:{r:02X}': z(3, 0, r).get('value') for r in (0x6C, 0x68, 0x40, 0x17)}, '7:42': z(3, 7, 0x42).get('value'), '6:53': z(3, 6, 0x53).get('value')}
    finally: z(0)
def soft():
    for m in ('auto', 'wireless'): subprocess.run([sys.executable, 'work/ko1_dbg.py', '--via', 'wired', 'link', m], capture_output=True, timeout=30); time.sleep(5)
    time.sleep(3)
f = le.frame(); print(f'start: frame {f:.2f} us, {le.LAST_EDGES} edges', state(), flush=True)
for arm in (sys.argv[1] if len(sys.argv) > 1 else '4,5,7').split(','):
    flags, pp = (int(x) for x in (arm + ':0').split(':')[:2])
    link, tg = mt.link_for('wired'); r = sl.z(link, tg, 10, flags, pp); link = None
    time.sleep(1.5); s = state(); f = le.frame()
    print(f'flags {flags} pp {pp}: queued {r.get("ok")} -> {s}; frame {f:.2f} us, {le.LAST_EDGES} edges; {regs()}', flush=True)
    if not s['BD2D'] or le.LAST_EDGES < 60 or f > 88:
        print('  restoring: soft reset', flush=True); soft(); f = le.frame(); print(f'  after soft reset: frame {f:.2f} us, {le.LAST_EDGES} edges', state(), flush=True)
