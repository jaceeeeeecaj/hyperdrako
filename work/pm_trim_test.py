"""plan/73: the sensor's frame step vs the 0x6C poll period of its calibration -- the C init (lab 'Z' 10 flags 36, pp in 10 us units), then
the lock handed off (lab on), P = 67 written, the frame from MOTION (servo). step = (frame + 0.156) / 67."""
import sys, os, time, subprocess
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import lf_escape as le, flock_diag as fd, sensor_lab as sl, mouse_trace as mt
ELF = 'builds/hs/mouse_acq_v6.elf'
fd.VARS = ('pm_hr',); Y = fd.syms(ELF)
def hr():
    t = fd.Teensy(); w = t.words(Y['pm_hr'][0], 6); t.s.close(); return dict(ok=w[1], polls=w[4], pp=w[5])
res = []
for pp10 in [int(x) for x in sys.argv[1].split(',')]:
    link, tg = mt.link_for('wired'); z = lambda *a: sl.z(link, tg, *a)
    z(10, 36, pp10); time.sleep(1.5); h = hr()
    z(1); z(2, 7, 0x42, 67); time.sleep(0.2)
    link = None
    f = le.frame(4); n = le.LAST_EDGES
    link, tg = mt.link_for('wired'); sl.z(link, tg, 0); link = None
    step = (f + 0.156) / 67
    print(f'pp {pp10 * 10} us: {h}; frame at P 67 {f:.3f} us ({n} edges), step {step:.4f} us, P for 83.333: {(83.333 + 0.156) / step:.2f}', flush=True)
    res.append((pp10 * 10, h['polls'], f, step))
    time.sleep(1)
print(res)
