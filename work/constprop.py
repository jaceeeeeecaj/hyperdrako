"""Forward constant propagation over (r0..r12, PAGE) with merge-to-unknown.
Recursive-descent CFG discovery => literal pools are never decoded as code.
Unknown is contagious; nothing is ever guessed."""
import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone
from collections import defaultdict
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
WR=0x0E06BDB8; RD=0x0E06BE28
REGS=['r0','r1','r2','r3','r4','r5','r6','r7','r8','sb','r9','r10','sl','r11','fp','r12','ip','lr']
COND=set('eq ne cs hs cc lo mi pl vs vc hi ls ge lt gt le'.split())

def ins_at(a):
    try: return next(cs.disasm(BIN[a-BASE:a-BASE+4], a, count=1))
    except StopIteration: return None

TBB={0x0E07D00E:(0x0E07D012,5)}    # proven: perf-mode, 5 byte entries
TBH={0x0E07CEFA:(0x0E07CEFE,11)}   # proven: worker cmd dispatch, 11 halfword entries

def succs(i):
    a=i.address; m=i.mnemonic; o=i.op_str; b=m.split('.')[0]
    if a in TBB:
        base,n=TBB[a]
        return [base+2*BIN[base-BASE+k] for k in range(n)]
    if a in TBH:
        base,n=TBH[a]
        return [base+2*int.from_bytes(BIN[base-BASE+2*k:base-BASE+2*k+2],'little') for k in range(n)]
    if b=='b' or (b[0]=='b' and b[1:] in COND and b!='bl' and b!='bx' and b!='blx'):
        t=int(o.lstrip('#'),16) if o.startswith('#') else None
        cond=(b!='b')
        out=[t] if t is not None else []
        if cond: out.append(a+i.size)
        return out
    if b in ('cbz','cbnz'):
        return [int(o.split(',')[1].strip().lstrip('#'),16), a+i.size]
    if b=='bx' or (b=='pop' and 'pc' in o) or (m.startswith('ldr') and o.startswith('pc,')):
        return []
    return [a+i.size]

def analyze(entry, name, stop_at=None):
    init={r:None for r in REGS}; init['PAGE']=None
    state={entry:dict(init)}
    work=[entry]; writes=[]; reads=[]; othercalls=set(); seen=set()
    recs=defaultdict(list)
    while work:
        a=work.pop()
        if stop_at and a>=stop_at: continue
        i=ins_at(a)
        if i is None: continue
        seen.add(a)
        st=dict(state[a]); m=i.mnemonic; o=i.op_str; b=m.split('.')[0]
        def setr(r,v): st[r]=v
        def imm(s):
            s=s.strip()
            if s.startswith('#'):
                try: return int(s[1:],0)
                except ValueError: return None
            return None
        if b in ('movs','mov','movw') and m.split('.')[0]==b and len(b)<=4:
            parts=[x.strip() for x in o.split(',')]
            if len(parts)==2:
                d,s=parts
                setr(d, imm(s) if s.startswith('#') else st.get(s,None))
        elif b.startswith('mov') and b not in ('movs','mov','movw'):
            d=o.split(',')[0].strip(); setr(d,None)      # cc-suffixed: conservative
        elif b in ('bl','blx'):
            tgt=None
            if o.startswith('#'):
                try: tgt=int(o.lstrip('#'),16)
                except ValueError: tgt=None
            if tgt==WR:
                recs[a].append((st['PAGE'], st['r0'], st['r1']))
                writes.append((a, st['PAGE'], st['r0'], st['r1']))
                if st['r0']==0x7F: st['PAGE']=st['r1']
                elif st['r0'] is None: st['PAGE']=None   # could have been a page write
            elif tgt==RD:
                reads.append((a, st['PAGE'], st['r0']))
            else:
                othercalls.add(tgt if tgt is not None else 'INDIRECT@0x%08X'%a)
            for r in ('r0','r1','r2','r3','r12','ip','lr'): setr(r,None)
        elif b in ('push','pop','nop','it','cmp','cmn','tst','teq','isb','dsb','msr','mrs','dmb','cpsid','cpsie'):
            if b=='pop':
                for r in REGS:
                    if r in o: setr(r,None)
        else:
            parts=[x.strip() for x in o.split(',')]
            if parts and parts[0] in REGS: setr(parts[0],None)
            if b in ('strd','ldrd') and len(parts)>1 and parts[1] in REGS: setr(parts[1],None)
        for s in succs(i):
            if s is None: continue
            if stop_at and s>=stop_at: continue
            if s< BASE or s>=BASE+len(BIN): continue
            old=state.get(s)
            if old is None:
                state[s]=dict(st); work.append(s)
            else:
                merged={k:(old[k] if old[k]==st.get(k) else None) for k in old}
                if merged!=old: state[s]=merged; work.append(s)
    return writes, reads, othercalls, seen
