"""Full Thumb-2 disassembly of stock.bin with recursive-descent code/data separation."""
import sys, re; sys.path.insert(0,'/tmp/fwlibs')
import capstone
from callers import decode_branch
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read(); N=len(BIN)
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
END=BASE+N
inb=lambda a: BASE<=a<END
TBB={0x0E07D00E:(0x0E07D012,5,1)}
TBH={0x0E07CEFA:(0x0E07CEFE,11,2)}
COND=set('eq ne cs hs cc lo mi pl vs vc hi ls ge lt gt le'.split())

# ---- entry points -----------------------------------------------------------
entries=set()
for k in range(0,0x200,4):                       # vector table
    w=int.from_bytes(BIN[k:k+4],'little')
    if w&1 and inb(w&~1): entries.add(w&~1)
for o in range(0,N-4,2):                          # all direct calls/branches
    d=decode_branch(o)
    if d and inb(d[1]): entries.add(d[1])
for o in range(0,N-3):                            # thumb function pointers in data
    w=int.from_bytes(BIN[o:o+4],'little')
    if w&1 and inb(w&~1): entries.add(w&~1)
entries={e for e in entries if e%2==0}
print('entry points: %d'%len(entries))

# ---- recursive descent ------------------------------------------------------
code={}          # addr -> insn
tabledata=set()  # bytes belonging to tbb/tbh tables
work=list(entries); seen=set()
while work:
    a=work.pop()
    while True:
        if a in code or not inb(a) or a in seen: break
        try: i=next(cs.disasm(BIN[a-BASE:a-BASE+4], a, count=1))
        except StopIteration: break
        code[a]=i
        m=i.mnemonic; o=i.op_str; b=m.split('.')[0]
        nxt=a+i.size
        if a in TBB or a in TBH:
            tb=TBB.get(a) or TBH.get(a); base,n,w=tb
            for k in range(n):
                v=BIN[base-BASE+k] if w==1 else int.from_bytes(BIN[base-BASE+2*k:base-BASE+2*k+2],'little')
                t=base+2*v
                if inb(t): work.append(t)
            for k in range(n*w): tabledata.add(base+k)
            break
        if b=='b' or (len(b)==3 and b[0]=='b' and b[1:] in COND):
            try: t=int(o.lstrip('#'),16)
            except ValueError: t=None
            if t is not None and inb(t): work.append(t)
            if b=='b': break
            a=nxt; continue
        if b in ('cbz','cbnz'):
            try:
                t=int(o.split(',')[1].strip().lstrip('#'),16)
                if inb(t): work.append(t)
            except Exception: pass
            a=nxt; continue
        if b in ('bl','blx') and o.startswith('#'):
            try:
                t=int(o.lstrip('#'),16)
                if inb(t): work.append(t)
            except ValueError: pass
            a=nxt; continue
        if b=='bx' or (b=='pop' and 'pc' in o) or (m.startswith('ldr') and o.startswith('pc,')):
            break
        a=nxt
covered=set()
for a,i in code.items():
    for k in range(i.size): covered.add(a+k)
print('code bytes: %d / %d (%.1f%%)   data bytes: %d'%(len(covered),N,100*len(covered)/N,N-len(covered)))

# ---- literal pool targets ---------------------------------------------------
lit={}
for a,i in code.items():
    m=re.match(r'^(\w+), \[pc, #(-?0x[0-9a-f]+|-?\d+)\]$', i.op_str)
    if m and i.mnemonic.startswith('ldr'):
        pc=(a+4)&~3; la=pc+int(m.group(2),0)
        if inb(la): lit.setdefault(la,[]).append(a)
print('literal-pool words referenced: %d'%len(lit))

# ---- emit -------------------------------------------------------------------
FN={0x0E06BDB8:'sensor_write_reg',0x0E06BE28:'sensor_read_reg',0x0E08335C:'sensor_startup_table',
    0x0E083952:'sensor_script_B',0x0E083C50:'sensor_script_C',0x0E083F4E:'sensor_script_D',
    0x0E084324:'sensor_script_copy1',0x0E08464C:'sensor_script_copy2',0x0E084978:'sensor_script_copy3',
    0x0E07CEAC:'sensor_worker_thread',0x0E07C970:'set_perf_mode',0x0E07C934:'set_dpi',
    0x0E07CE1C:'sensor_reinit',0x0E07D006:'WORKER_CMD3_perf_dispatch',0x0E07CF3A:'WORKER_CMD2_dpi_change'}
out=[]
out.append('; Full Thumb-2 disassembly of 54H_mouse_Cpurad_App_v01.09.02.05')
out.append('; base 0x%08X  size %d bytes  ARMv8-M / Thumb-2 / little endian'%(BASE,N))
out.append('; Code/data separation by recursive descent from %d entry points.'%len(entries))
out.append('; Lines marked DATA are not reachable as code from any discovered entry point.')
out.append('')
a=BASE
while a<END:
    if a in FN: out.append(''); out.append('%s:'%FN[a])
    if a in code:
        i=code[a]
        ann=''
        m=re.match(r'^(\w+), \[pc, #(-?0x[0-9a-f]+|-?\d+)\]$', i.op_str)
        if m and i.mnemonic.startswith('ldr'):
            pc=(a+4)&~3; la=pc+int(m.group(2),0)
            if inb(la): ann='   ; =0x%08X'%int.from_bytes(BIN[la-BASE:la-BASE+4],'little')
        tgt=None
        if i.op_str.startswith('#'):
            try: tgt=int(i.op_str.lstrip('#'),16)
            except ValueError: pass
        if tgt in FN: ann='   ; -> %s'%FN[tgt]
        out.append('%08X  %-10s  %-8s %s%s'%(a,i.bytes.hex(),i.mnemonic,i.op_str,ann))
        a+=i.size
    else:
        run=a
        while run<END and run not in code: run+=1
        while a<run:
            n=min(16,run-a)
            chunk=BIN[a-BASE:a-BASE+n]
            tag='DATA'
            if a in lit: tag='DATA  <- literal referenced from %s'%', '.join('0x%08X'%x for x in lit[a][:3])
            elif a in tabledata: tag='DATA  <- branch table'
            out.append('%08X  %-32s  %s'%(a,chunk.hex(),tag))
            a+=n
open('/app/out/disasm/stock.asm','w').write('\n'.join(out)+'\n')
print('wrote /app/out/disasm/stock.asm (%d lines)'%len(out))
