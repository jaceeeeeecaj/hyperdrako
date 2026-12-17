"""plan/75 test 4: after a sensor restart ('Z' 10 flags 36: init_retry + restart_tail), the motion side gets the requests after MODE ran
(fl_preq: P unknown; fl_rreq: recalibrate) and acts on them at the next motion: fl_pack / fl_rack follow, fl_cals +1, the lock back."""
import sys, os, time
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako', '/app/hyperdrako/out']
os.chdir('/app/hyperdrako'); os.environ.setdefault('QC_NODE', 'receiver')
import flock_diag as fd, sensor_lab as sl, mouse_trace as mt, serial, termios, quick_cmp as qc
from spilog import find_port
ELF = sys.argv[1] if len(sys.argv) > 1 else 'builds/hs/mouse_acq_v8.elf'
fd.VARS = ('fl_preq', 'fl_pack', 'fl_rreq', 'fl_rack', 'fl_cals', 'fl_cal', 'fl_seq', 'fl_cur', 'fl_p0c', 'pm_rs'); Y = fd.syms(ELF)
def st():
    t = fd.Teensy(); o = {}
    for k in fd.VARS:
        a, sz = Y[k]; o[k] = t.words(a, 5) if k == 'pm_rs' else (t.words(a & ~3, 1)[0] >> (8 * (a & 3))) & ((1 << (8 * min(sz, 4))) - 1)
    t.s.close(); return o
sv = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
def servo(c): sv.reset_input_buffer(); sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
fdn = qc.grab_node()
try:
    for rep in range(int(sys.argv[2]) if len(sys.argv) > 2 else 2):
        servo("loop 30 150 300 0"); time.sleep(2); servo("off"); time.sleep(0.5); qc.drain(fdn)
        a = st(); link, tg = mt.link_for('wired'); sl.z(link, tg, 10, 36, 100); link = None; time.sleep(1.0); b = st()
        servo("loop 30 150 300 0"); time.sleep(0.3); c = st(); time.sleep(2.5); servo("off"); time.sleep(0.5); qc.drain(fdn); d = st()
        print(f'rep {rep}:\n  before   {a}\n  restart  {b}\n  +0.3 s   {c}\n  +2.8 s   {d}', flush=True)
finally:
    servo("off"); time.sleep(0.3); qc.drain(fdn); os.close(fdn); sv.close()
