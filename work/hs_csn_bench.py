import sys,time,serial,re
sys.path.insert(0,'/app/hyperdrako/work'); import spilog, teensy_edges as te
s=serial.Serial(spilog.find_port('16c0'),115200,timeout=0.2); time.sleep(0.3); s.read(65536)
RD=re.compile(r'RDBUFF (\w+) \(\d+ WAITs\) -> 0x([0-9A-F]{8})'); WR=re.compile(r'APWR AP1 0x[0-9A-F]{8} <- 0x[0-9A-F]{8}: write (\w+), read ([\w-]+) -> 0x([0-9A-F]{8})')
def cmd(c,end=None,tmo=15):
    s.reset_input_buffer(); s.write((c+'\r').encode()); out=b''; t=time.time(); last=time.time()
    while time.time()-t<tmo:
        d=s.read(4096); out+=d
        if d: last=time.time()
        if end and end.encode() in out: break
        if not end and out and time.time()-last>1.0: break
    return out.decode('latin1')
def rd(a):
    m=RD.search(cmd(f'apread1 1 {a:08X}','apread1 done'))
    if not m or m.group(1)!='OK': raise RuntimeError(f'read {a:#x} failed')
    return int(m.group(2),16)
def wr(a,v,check=True):
    m=WR.search(cmd(f'apwr1 1 {a:08X} {v:X} yes','APWR'))
    if not m or m.group(1)!='OK': raise RuntimeError(f'write {a:#x} failed')
    rb=int(m.group(3),16)
    if check and rb!=v: raise RuntimeError(f'write {a:#x} <- {v:#x} reads back {rb:#x}')
    return rb
SP=0x5F9A5000; T=0x5F9A2000; D=0x5F9A1000
def ncs(label):
    ev=te.capture(s,4000); n=[t for t,g in ev if g==0]; d=sorted(b-a for a,b in zip(n,n[1:]))
    st=f'{len(n)} NCS falls' + (f' over {n[-1]-n[0]:.0f} us, interval min {d[0]:.2f} p50 {d[len(d)//2]:.2f} max {d[-1]:.2f} us' if d else '')
    print(f'  {label}: {st}', flush=True); return len(n), (d[len(d)//2] if d else None)
def burst_events():
    wr(SP+0x100,0,check=False); wr(SP+0x108,0,check=False); time.sleep(0.05); return rd(SP+0x100), rd(SP+0x108)
def rxbuf():
    p=rd(SP+0x704); return ' '.join(f'{rd(p+4*i):08X}' for i in range(2))
cmd('fast')
print('halt the radio core:', RD.search(cmd('apread1 1 E000EDF0','apread1 done')).group(2), flush=True)
cmd('poke E000EDF0 A05F0003'); dh=rd(0xE000EDF0); print(f'  DHCSR {dh:#x} (S_HALT {dh>>17&1})', flush=True)
if not dh>>17&1: sys.exit('not halted: stopping')
orig={k:rd(a) for k,a in dict(ENABLE=SP+0x500,CSN=SP+0x610,CSNPOL=SP+0x5B8,CSNDUR=SP+0x5B0,SUB=SP+0x080,PUB=T+0x1C0,CHEN=D+0x500,P2OUT=0x5F938400,P2DIR=0x5F938410,P2CNF7=0x5F93849C).items()}
print('  originals:', {k:hex(v) for k,v in orig.items()}, flush=True)
assert orig['ENABLE']==7 and orig['CSN']==0xFFFFFFFF and orig['SUB']==0 and orig['PUB']==0 and orig['CHEN']&1==0, 'unexpected start state'
assert orig['P2OUT']>>7&1 and orig['P2DIR']>>7&1, 'P2.07 not an output high'
ok=False
try:
    print('baseline, halted, nothing wired:', flush=True); ncs('baseline')
    wr(SP+0x080,0x80000000); wr(T+0x1C0,0x80000000); wr(D+0x504,1,check=False); assert rd(D+0x500)&1
    print('A) bursts from the timer, chip select NOT connected:', flush=True)
    print('  events STARTED/END after 50 ms:', burst_events(), flush=True)
    na,_=ncs('A'); print('  RX buffer:', rxbuf(), flush=True)
    wr(D+0x508,1,check=False); assert rd(D+0x500)&1==0; time.sleep(0.01)
    wr(SP+0x500,0); wr(SP+0x610,0x47); wr(SP+0x500,7)
    print(f'  PSEL.CSN set while disabled: reads {rd(SP+0x610):#x}; ENABLE {rd(SP+0x500)}', flush=True)
    wr(D+0x504,1,check=False); assert rd(D+0x500)&1
    print('B) bursts from the timer, chip select = P2.07 (hardware):', flush=True)
    print('  events STARTED/END after 50 ms:', burst_events(), flush=True)
    nb,pb=ncs('B'); print('  RX buffer:', rxbuf(), flush=True)
    ok=True
    print(f'RESULT: control A {na} NCS falls; test B {nb} NCS falls, p50 interval {pb}', flush=True)
finally:
    print('restore:', flush=True)
    for a,v in ((D+0x508,1),):
        try: wr(a,v,check=False)
        except Exception as e: print('  !!',e)
    for a,v in ((T+0x1C0,0),(SP+0x080,0)):
        try: wr(a,v)
        except Exception as e: print('  !!',e)
    time.sleep(0.01)
    for a,v in ((SP+0x500,0),(SP+0x610,orig['CSN']),(SP+0x500,orig['ENABLE']),(SP+0x100,0),(SP+0x108,0)):
        try: wr(a,v,check=a not in (SP+0x100,SP+0x108))
        except Exception as e: print('  !!',e)
    now={k:rd(a) for k,a in dict(ENABLE=SP+0x500,CSN=SP+0x610,SUB=SP+0x080,PUB=T+0x1C0,CHEN=D+0x500).items()}
    print('  now:', {k:hex(v) for k,v in now.items()}, flush=True)
    print(cmd('ctrlreset yes',tmo=20).strip().splitlines()[-3:], flush=True)
