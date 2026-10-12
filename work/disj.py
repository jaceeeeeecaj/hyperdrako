"""Path-sensitive (disjunctive) constant propagation: keeps a SET of states per program point,
so a control-flow join can never hide a register value. Overflow is reported, never silently dropped."""
import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone
from collections import defaultdict
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
WR=0x0E06BDB8; RD=0x0E06BE28
REGS=('r0','r1','r2','r3','r4','r5','r6','r7','r8','sb','sl','fp','r12','ip','lr')
COND=set('eq ne cs hs cc lo mi pl vs vc hi ls ge lt gt le'.split())
TBB={0x0E07D00E:(0x0E07D012,5)}
TBH={0x0E07CEFA:(0x0E07CEFE,11)}
IDX={r:k for k,r in enumerate(REGS)}; PAGE=len(REGS)
def ins_at(a):
    try: return next(cs.disasm(BIN[a-BASE:a-BASE+4], a, count=1))
    except StopIteration: return None
def succs(i):
    a=i.address; m=i.mnemonic; o=i.op_str; b=m.split('.')[0]
    if a in TBB:
        base,n=TBB[a]; return [base+2*BIN[base-BASE+k] for k in range(n)]
    if a in TBH:
        base,n=TBH[a]; return [base+2*int.from_bytes(BIN[base-BASE+2*k:base-BASE+2*k+2],'little') for k in range(n)]
    if b=='b' or (len(b)==3 and b[0]=='b' and b[1:] in COND):
        t=int(o.lstrip('#'),16) if o.startswith('#') else None
        return ([t] if t is not None else [])+([a+i.size] if b!='b' else [])
    if b in ('cbz','cbnz'): return [int(o.split(',')[1].strip().lstrip('#'),16), a+i.size]
    if b=='bx' or (b=='pop' and 'pc' in o) or (m.startswith('ldr') and o.startswith('pc,')): return []
    return [a+i.size]
def imm(s):
    s=s.strip()
    if s.startswith('#'):
        try: return int(s[1:],0)
        except ValueError: return None
    return None
def step(i, st):
    st=list(st); m=i.mnemonic; o=i.op_str; b=m.split('.')[0]
    def S(r,v):
        if r in IDX: st[IDX[r]]=v
    emit=None
    if b in ('movs','mov','movw'):
        p=[x.strip() for x in o.split(',')]
        if len(p)==2:
            d,s=p; S(d, imm(s) if s.startswith('#') else (st[IDX[s]] if s in IDX else None))
    elif b.startswith('mov'):
        S(o.split(',')[0].strip(), None)
    elif b in ('bl','blx'):
        tgt=int(o.lstrip('#'),16) if o.startswith('#') else None
        if tgt==WR:
            emit=('W', st[PAGE], st[IDX['r0']], st[IDX['r1']])
            if st[IDX['r0']]==0x7F: st[PAGE]=st[IDX['r1']]
            elif st[IDX['r0']] is None: st[PAGE]=None
        elif tgt==RD: emit=('R', st[PAGE], st[IDX['r0']], None)
        else: emit=('C', tgt, None, None)
        for r in ('r0','r1','r2','r3','r12','ip','lr'): S(r,None)
    elif b in ('push','nop','it','cmp','cmn','tst','teq','isb','dsb','dmb','msr','mrs','cpsid','cpsie','b','bx'):
        pass
    elif b=='pop':
        for r in REGS:
            if r in o: S(r,None)
    elif b in ('cbz','cbnz'): pass
    else:
        p=[x.strip() for x in o.split(',')]
        if p and p[0] in IDX: S(p[0],None)
        if b in ('strd','ldrd','umull','smull') and len(p)>1 and p[1] in IDX: S(p[1],None)
    return tuple(st), emit
def analyze(entries, lo, hi, cap=400):
    init=tuple([None]*(len(REGS)+1))
    states=defaultdict(set); work=[]
    for e in entries:
        states[e].add(init); work.append((e,init))
    sites=defaultdict(set); calls=defaultdict(set); overflow=set()
    while work:
        a,st=work.pop()
        i=ins_at(a)
        if i is None or not (lo<=a<hi): continue
        ns,emit=step(i,st)
        if emit:
            k,x,y,z=emit
            if k=='W': sites[a].add(('W',x,y,z))
            elif k=='R': sites[a].add(('R',x,y,None))
            else: calls[a].add(x)
        for s in succs(i):
            if s is None or not (lo<=s<hi): continue
            if len(states[s])>=cap: overflow.add(s); continue
            if ns not in states[s]:
                states[s].add(ns); work.append((s,ns))
    return sites, calls, overflow
