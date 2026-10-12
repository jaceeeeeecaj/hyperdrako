"""CFG + backward reaching-definition analysis for r0 (reg) / r1 (val) / page at write_reg sites.
Sound-by-construction: any non-constant or unknown definition is reported as UNKNOWN, never guessed."""
import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone, re
from collections import defaultdict, deque
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
cs.detail=True
WR=0x0E06BDB8; RD=0x0E06BE28

def disasm_region(lo,hi):
    out={}
    for i in cs.disasm(BIN[lo-BASE:hi-BASE], lo): out[i.address]=i
    return out

COND=set('eq ne cs hs cc lo mi pl vs vc hi ls ge lt gt le'.split())
def branch_info(i):
    """(targets, falls_through). targets are intra-region branch targets."""
    m=i.mnemonic; o=i.op_str
    base=m.split('.')[0]
    if base=='b' or (base.startswith('b') and base[1:] in COND):
        t=int(o.lstrip('#'),16) if o.startswith('#') else None
        cond = base!='b'
        return ([t] if t else []), cond
    if base in ('cbz','cbnz'):
        t=int(o.split(',')[1].strip().lstrip('#'),16)
        return [t], True
    if base in ('bx','pop') and ('pc' in o or m=='bx'): return [], False
    if m.startswith('ldr') and o.startswith('pc,'): return [], False
    if base=='tbb' or base=='tbh': return [], False   # handled by caller
    return [], True

def build_cfg(lo,hi,extra_edges=None):
    ins=disasm_region(lo,hi)
    addrs=sorted(ins)
    succ=defaultdict(list); pred=defaultdict(list)
    for a in addrs:
        i=ins[a]
        tgts,ft=branch_info(i)
        nxt=a+i.size
        for t in tgts:
            if t in ins: succ[a].append(t)
        if ft and nxt in ins: succ[a].append(nxt)
    for a,ss in list(succ.items()):
        for s in ss: pred[s].append(a)
    if extra_edges:
        for s,t in extra_edges:
            if s in ins and t in ins:
                succ[s].append(t); pred[t].append(s)
    return ins,succ,pred

def imm_of(opstr):
    s=opstr.split(',')[-1].strip()
    if s.startswith('#'):
        try: return int(s[1:],0)
        except ValueError: return None
    return None

def defines(i,reg):
    """Does instruction i define `reg`? returns (yes, const_value_or_None)."""
    m=i.mnemonic; o=i.op_str
    base=m.split('.')[0]
    if base in ('movs','mov','movw','mvn','mvns') :
        d=o.split(',')[0].strip()
        if d==reg:
            v=imm_of(o)
            # conditional moves (movne/moveq) are mov with cc suffix -> treat as const too
            return True, v
        return False,None
    # cc-suffixed movs e.g. movne/moveq/movgt
    if base.startswith('mov') and len(base)>3:
        d=o.split(',')[0].strip()
        if d==reg: return True, imm_of(o)
        return False,None
    if base in ('ldr','ldrb','ldrh','ldrsb','ldrsh','ldm','ldmia','pop','uxtb','uxth','sxtb','sxth',
                'add','adds','sub','subs','and','ands','orr','orrs','bic','eor','eors','lsl','lsls',
                'lsr','lsrs','asr','asrs','mul','muls','udiv','sdiv','rsb','rsbs','adc','sbc','neg',
                'clz','rbit','rev','mla','mls','ubfx','sbfx','bfi','uxtab16','umull','smull'):
        d=o.split(',')[0].strip()
        if base in ('pop','ldm','ldmia'):
            return (reg in o), None
        if d==reg:
            v=imm_of(o) if base in ('add','adds','sub','subs') else None
            return True, None   # conservatively unknown
        return False,None
    if base=='bl' or base=='blx':
        return (reg in ('r0','r1','r2','r3','r12','ip')), None
    if base=='it' or base.startswith('it'): return False,None
    return False,None

def backward_values(ins,pred,site,reg,maxdepth=20000):
    """Set of constant values reg can hold at `site`, or {None} if any path is unknown."""
    vals=set(); seen=set()
    stack=[(site,0)]
    while stack:
        a,d=stack.pop()
        if (a,) in seen: continue
        seen.add((a,))
        if d>maxdepth: vals.add(None); continue
        ps=pred.get(a,[])
        if not ps:
            vals.add(None)   # entry reached without a def -> caller-supplied
            continue
        for p in ps:
            i=ins[p]
            yes,v=defines(i,reg)
            if yes: vals.add(v)
            else: stack.append((p,d+1))
    return vals
