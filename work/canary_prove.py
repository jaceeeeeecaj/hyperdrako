import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone, re
from callers import decode_branch
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read(); N=len(BIN)
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
PAD=(0x0E06806C,0x0E06806F); TGT=0x0E06806F
print('candidate padding 0x%08X-0x%08X ; canary byte 0x%08X'%(PAD[0],PAD[1],TGT))
print()
print('context:')
for i in cs.disasm(BIN[0x0E068060-BASE:0x0E068080-BASE], 0x0E068060):
    mark=' <== PADDING' if PAD[0]<=i.address<=PAD[1] else ''
    print('   %08X  %-10s %-8s %s%s'%(i.address,i.bytes.hex(),i.mnemonic,i.op_str,mark))
print()
ok=True
# (a) no pc-relative literal load anywhere targets a word overlapping the padding
hits=[]
for o in range(0,N-3,2):
    for i in cs.disasm(BIN[o:o+4], BASE+o, count=1):
        m=re.match(r'^(\w+), \[pc, #(-?0x[0-9a-f]+|-?\d+)\]$', i.op_str)
        if m and i.mnemonic.startswith('ldr'):
            pc=(i.address+4)&~3; la=pc+int(m.group(2),0)
            if not (la+4<=PAD[0] or la>PAD[1]): hits.append((i.address,la))
print('(a) pc-relative literal loads covering the padding: %d  %s'%(len(hits),hits[:5]))
ok &= not hits
# (b) no branch/call target lands inside the padding
bt=[]
for o in range(0,N-4,2):
    d=decode_branch(o)
    if d and PAD[0]<=d[1]<=PAD[1]: bt.append((BASE+o,d[0],d[1]))
for o in range(0,N-3,2):
    for i in cs.disasm(BIN[o:o+4], BASE+o, count=1):
        mn=i.mnemonic.split('.')[0]
        t=None
        if mn[0]=='b' and i.op_str.startswith('#'):
            try: t=int(i.op_str.lstrip('#'),16)
            except ValueError: t=None
        if mn in ('cbz','cbnz'):
            try: t=int(i.op_str.split(',')[1].strip().lstrip('#'),16)
            except Exception: t=None
        if t is not None and PAD[0]<=t<=PAD[1]: bt.append((i.address,mn,t))
print('(b) branch/call targets inside the padding: %d  %s'%(len(bt),bt[:5]))
ok &= not bt
# (c) no data word anywhere in the image points into the padding (table / function pointer)
dw=[BASE+o for o in range(0,N-3) if PAD[0]<=(int.from_bytes(BIN[o:o+4],'little')&~1)<=PAD[1]]
print('(c) data words pointing into the padding: %d  %s'%(len(dw),['0x%08X'%x for x in dw[:5]]))
ok &= not dw
# (d) not reachable by fall-through: preceding instruction is unconditional
prev=list(cs.disasm(BIN[0x0E068068-BASE:0x0E06806C-BASE], 0x0E068068))
print('(d) instruction immediately before padding: %s %s  (unconditional? %s)'
      %(prev[-1].mnemonic,prev[-1].op_str, prev[-1].mnemonic.split('.')[0]=='b'))
ok &= prev[-1].mnemonic.split('.')[0]=='b'
# (e) next function entry is a BL target => padding is inter-function alignment
callers=[BASE+o for o in range(0,N-4,2) if (lambda d: d and d[1]==0x0E068070)(decode_branch(o))]
print('(e) 0x0E068070 is a call target from %d site(s): %s'%(len(callers),['0x%08X'%x for x in callers[:5]]))
ok &= bool(callers)
# (f) not inside any tbb/tbh table window
tb=[BASE+o for o in range(0,N-4,2) if BIN[o:o+2]==b'\xdf\xe8' and BASE+o+4<=PAD[1] and BASE+o+4+64>PAD[0]]
print('(f) tbb/tbh tables within 64 bytes before the padding: %d'%len(tb))
ok &= not tb
print()
old=BIN[TGT-BASE]; new=0x46
hw_old=int.from_bytes(BIN[TGT-1-BASE:TGT+1-BASE],'little')
hw_new=(hw_old & 0x00FF) | (new<<8)
def dec(hw):
    for i in cs.disasm(hw.to_bytes(2,'little'),0x1000,count=1): return '%s %s'%(i.mnemonic,i.op_str)
    return '(undefined)'
print('canary edit: 0x%08X  0x%02X -> 0x%02X'%(TGT,old,new))
print('  halfword 0x%04X (%s) -> 0x%04X (%s)  [benign even under the impossible assumption of execution]'
      %(hw_old,dec(hw_old),hw_new,dec(hw_new)))
print()
print('ALL CANARY PRECONDITIONS PROVEN:', ok)
