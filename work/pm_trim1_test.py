"""plan/73 trim at 1 us: pm_pp poked over SWD, then the natural chain (0:3A = 0x5A -> bad reads -> RESTART = my_init(pm_pp)),
then the lock handed off (lab on), P = 67, the frame from MOTION (servo). step = (frame + 0.156) / 67."""
import sys, os, time
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import lf_escape as le, flock_diag as fd, sensor_lab as sl, mouse_trace as mt
ELF = 'builds/hs/mouse_acq_v6.elf'
fd.VARS = ('pm_rs', 'pm_pp', 'pm_hr'); Y = fd.syms(ELF)
def set_pp(v):
    t = fd.Teensy(); a = Y['pm_pp'][0]; w = t.words(a & ~3, 1)[0]; sh = 8 * (a & 3)
    w = (w & ~(0xFFFF << sh)) | (v << sh); t.cmd(f'poke {a & ~3:08X} {w:08X}'); r = t.words(a & ~3, 1)[0] >> sh & 0xFFFF; t.s.close(); return r
def rs():
    t = fd.Teensy(); r = t.words(Y['pm_rs'][0], 3); t.s.close(); return dict(restarts=r[0], failed=r[1], polls=r[2])
res = []
for pp in [int(x) for x in sys.argv[1].split(',')]:
    r0 = rs(); print(f'pp {pp}: pm_pp = {set_pp(pp)}', r0, flush=True)
    link, tg = mt.link_for('wired'); sl.z(link, tg, 2, 0, 0x3A, 0x5A); link = None
    time.sleep(0.5); le.frame(); time.sleep(1.0); s = rs()
    if s['restarts'] == r0['restarts']: le.frame(); time.sleep(1.0); s = rs()
    link, tg = mt.link_for('wired'); z = lambda *a: sl.z(link, tg, *a)
    z(1); z(2, 7, 0x42, 67); time.sleep(0.2); link = None
    f = le.frame(4); n = le.LAST_EDGES
    link, tg = mt.link_for('wired'); sl.z(link, tg, 0); link = None
    step = (f + 0.156) / 67
    print(f'  {s}; frame at P 67 {f:.3f} us ({n} edges), step {step:.4f}, P for 83.333: {(83.333 + 0.156) / step:.2f}', flush=True)
    res.append((pp, s['polls'], round(f, 3), round(step, 4)))
    time.sleep(1)
print(res)
