"""plan/73 B1: the natural chain -- the sensor reset by 0:3A = 0x5A (lab write) -> bad reads -> stock's check -> RESTART (fixed, or stock's with pm_stock 1)."""
import sys, os, time, subprocess
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import lf_escape as le, flock_diag as fd, sensor_lab as sl, mouse_trace as mt
ELF = 'builds/hs/mouse_acq_v6.elf'; D = 0x37C0
fd.VARS = ('pm_rs', 'pm_stock', 'pm_hr'); Y = fd.syms(ELF)
def st():
    t = fd.Teensy(); b = lambda a: t.words((a + D) & ~3, 1)[0] >> (8 * ((a + D) & 3)) & 0xFF
    rs = t.words(Y['pm_rs'][0], 3); a = Y['pm_stock'][0]; ps = t.words(a & ~3, 1)[0] >> (8 * (a & 3)) & 0xFF
    r = dict(BD2D=b(0x2300BD2D), restarts=rs[0], failed=rs[1], polls=rs[2], pm_stock=ps); t.s.close(); return r
def set_stock(v):
    t = fd.Teensy(); a = Y['pm_stock'][0]; w = t.words(a & ~3, 1)[0]; sh = 8 * (a & 3)
    w = (w & ~(0xFF << sh)) | (v << sh); t.cmd(f'poke {a & ~3:08X} {w:08X}'); t.s.close()
def soft():
    for m in ('auto', 'wireless'): subprocess.run([sys.executable, 'work/ko1_dbg.py', '--via', 'wired', 'link', m], capture_output=True, timeout=30); time.sleep(5)
    time.sleep(3)
for arm in sys.argv[1].split(','):
    stock = int(arm)
    set_stock(stock)
    f = le.frame(); print(f'arm pm_stock={stock}: before frame {f:.2f} us, {le.LAST_EDGES} edges', st(), flush=True)
    link, tg = mt.link_for('wired'); print('  0:3A = 0x5A:', sl.z(link, tg, 2, 0, 0x3A, 0x5A).get('ok'), flush=True); link = None
    time.sleep(2); s = st(); f = le.frame()
    print(f'  after: {s}; frame {f:.2f} us, {le.LAST_EDGES} edges', flush=True)
    if f > 88 or le.LAST_EDGES < 60 or not s['BD2D']:
        print('  restoring: soft reset', flush=True); soft(); f = le.frame(); print(f'  after soft reset: frame {f:.2f} us, {le.LAST_EDGES} edges', st(), flush=True)
