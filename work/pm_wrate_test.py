"""plan/75 Next 2 (the review's Vernier point): the lock's P-write rate while tracking, per clock level. Per pp: the init core at pp
('Z' 10 flags 36: the motion side recalibrates after MODE), 2 s of motion to settle, then 4 s of motion counted: fl_writes / rt_n (writes
per read), the base P, and the level's P for 83.33 us."""
import sys, os, time
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import flock_diag as fd, sensor_lab as sl, mouse_trace as mt, serial, termios, quick_cmp as qc
from spilog import find_port
ELF = 'builds/hs/mouse_acq_v8.elf'
fd.VARS = ('fl_writes', 'rt_n', 'fl_p0c', 'fl_cals', 'fl_seq', 'fl_cur', 'pm_hr'); Y = fd.syms(ELF)
def st():
    t = fd.Teensy(); o = {}
    for k in fd.VARS:
        a, sz = Y[k]; o[k] = t.words(a, 6) if k == 'pm_hr' else (t.words(a & ~3, 1)[0] >> (8 * (a & 3))) & ((1 << (8 * min(sz, 4))) - 1)
    t.s.close(); return o
sv = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
def servo(c): sv.reset_input_buffer(); sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
fdn = qc.grab_node(); res = []
try:
    for pp10 in [int(x) for x in sys.argv[1].split(',')]:
        link, tg = mt.link_for('wired'); sl.z(link, tg, 10, 36, pp10); link = None; time.sleep(1.0)
        servo("loop 30 150 300 0"); time.sleep(2.0); a = st(); time.sleep(4.0); b = st(); servo("off"); time.sleep(0.5); qc.drain(fdn)
        reads = (b['rt_n'] - a['rt_n']) & 0xFFFFFFFF; w = (b['fl_writes'] - a['fl_writes']) & 0xFFFFFFFF
        print(f'pp {pp10 * 10}: polls {a["pm_hr"][4]}, base P {b["fl_p0c"]}, cals {a["fl_cals"]}->{b["fl_cals"]}, edges {b["fl_seq"] - a["fl_seq"]}, '
              f'reads {reads}, writes {w} = {w / max(reads, 1):.2f} a read', flush=True)
        res.append((pp10 * 10, a['pm_hr'][4], b['fl_p0c'], reads, w))
finally:
    servo("off"); time.sleep(0.3); qc.drain(fdn); os.close(fdn); sv.close()
    if 'keep' not in sys.argv[2:]: link, tg = mt.link_for('wired'); sl.z(link, tg, 10, 36, 100)   # ('keep': the level left as set)
print(res)
