import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone, re
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read(); N=len(BIN)
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)

# --- 1. over-approximate ALL pc-relative literal targets (sweep every 2-byte offset) ---
lit=set()
for o in range(0,N-3,2):
    for i in cs.disasm(BIN[o:o+4], BASE+o, count=1):
        m=re.match(r'^(\w+), \[pc, #(-?0x[0-9a-f]+|-?\d+)\]$', i.op_str)
        if m and i.mnemonic.startswith('ldr'):
            pc=(i.address+4)&~3; la=pc+int(m.group(2),0)
            for k in range(4): lit.add(la+k)
        if i.mnemonic in ('adr','add') and 'pc' in i.op_str:
            pass
# --- 2. over-approximate ALL branch/call targets ---
from callers import decode_branch
btgt=set()
for o in range(0,N-4,2):
    d=decode_branch(o)
    if d: btgt.add(d[1])
for o in range(0,N-3,2):
    for i in cs.disasm(BIN[o:o+4], BASE+o, count=1):
        mn=i.mnemonic.split('.')[0]
        if (mn=='b' or mn.startswith('b')) and i.op_str.startswith('#'):
            try: btgt.add(int(i.op_str.lstrip('#'),16))
            except ValueError: pass
        if mn in ('cbz','cbnz'):
            try: btgt.add(int(i.op_str.split(',')[1].strip().lstrip('#'),16))
            except Exception: pass
# --- 3. tbb/tbh table byte ranges (all we can discover by sweep) ---
tbl=set()
for o in range(0,N-4,2):
    w=BIN[o:o+4]
    if w[:2]==b'\xdf\xe8':   # tbb/tbh [pc,...]
        a=BASE+o+4
        for k in range(64): tbl.add(a+k)   # conservative 64-byte table window
# --- 4. zero runs ---
runs=[]; i=0
while i<N:
    if BIN[i]==0:
        j=i
        while j<N and BIN[j]==0: j+=1
        if j-i>=16: runs.append((BASE+i,BASE+j-1,j-i))
        i=j
    else: i+=1
print('zero runs >=16 bytes: %d'%len(runs))
VEC=(BASE,BASE+0x200)   # keep well clear of the vector table (explicit non-goal)
cands=[]
for a,b,n in runs:
    if a<VEC[1]: continue
    mid=a+n//2
    blocked=[x for x in range(mid-3,mid+4) if x in lit or x in btgt or x in tbl]
    if blocked: continue
    cands.append((a,b,n,mid))
print('candidate padding runs clear of literals/branch targets/tables: %d'%len(cands))
for a,b,n,mid in cands[:12]:
    print('   0x%08X-0x%08X (%d bytes)  mid 0x%08X'%(a,b,n,mid))
if cands:
    a,b,n,mid=max(cands,key=lambda t:t[2])
    print()
    print('CHOSEN: longest run 0x%08X-0x%08X (%d bytes), canary byte at 0x%08X'%(a,b,n,mid))
    print('  preceding 16 bytes: %s'%BIN[a-BASE-16:a-BASE].hex().upper())
    print('  following 16 bytes: %s'%BIN[b-BASE+1:b-BASE+17].hex().upper())
    print('  in literal set? %s   in branch targets? %s   in table window? %s'%(mid in lit, mid in btgt, mid in tbl))
    open('/app/work/canary_addr.txt','w').write('0x%08X'%mid)
