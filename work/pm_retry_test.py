"""plan/75: init_retry through lab 'Z' 10 (flags as hard_restart; bit 5 = my_init with the retry) -- no motion needed."""
import sys, os, time
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import flock_diag as fd, sensor_lab as sl, mouse_trace as mt
ELF = sys.argv[2] if len(sys.argv) > 2 else 'builds/hs/mouse_acq_v7.elf'
fd.VARS = ('pm_rs', 'pm_hr', 'fl_rreq', 'fl_rack', 'fl_cals'); Y = fd.syms(ELF)
def st():
    t = fd.Teensy(); r = t.words(Y['pm_rs'][0], 5); h = t.words(Y['pm_hr'][0], 6)
    o = dict(rs=r, ok=h[1], ms=h[2] / 1000, polls=h[4], rreq=t.words(Y['fl_rreq'][0], 1)[0], rack=t.words(Y['fl_rack'][0], 1)[0], cals=t.words(Y['fl_cals'][0], 1)[0]); t.s.close(); return o
for a in sys.argv[1].split(','):
    fl, pp10 = (int(x) for x in (a.split(':') + ['100'])[:2])
    b = st(); link, tg = mt.link_for('wired'); sl.z(link, tg, 10, fl, pp10); link = None
    time.sleep(2.5); print(f'flags {fl} pp {pp10 * 10}: before {b}\n          after  {st()}', flush=True)
