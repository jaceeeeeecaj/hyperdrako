"""Standalone Intel HEX loader/writer for analysis (ko1_flash.py is absent)."""
import re

class Rec:
    __slots__=('raw','count','addr','rtype','data','csum','lineno','eol')
    def __init__(self, raw, lineno):
        self.raw=raw; self.lineno=lineno
        m=re.match(r'^:([0-9A-Fa-f]{2})([0-9A-Fa-f]{4})([0-9A-Fa-f]{2})((?:[0-9A-Fa-f]{2})*)([0-9A-Fa-f]{2})(\r?\n?)$', raw)
        if not m: raise ValueError(f'line {lineno}: malformed record {raw!r}')
        self.count=int(m.group(1),16); self.addr=int(m.group(2),16); self.rtype=int(m.group(3),16)
        self.data=bytes.fromhex(m.group(4)); self.csum=int(m.group(5),16); self.eol=m.group(6)
        if len(self.data)!=self.count:
            raise ValueError(f'line {lineno}: count {self.count} != data len {len(self.data)}')
        s=(self.count + (self.addr>>8) + (self.addr&0xFF) + self.rtype + sum(self.data)) & 0xFF
        if ((-s)&0xFF)!=self.csum:
            raise ValueError(f'line {lineno}: bad checksum')

def parse(path):
    with open(path,'rb') as f: blob=f.read()
    text=blob.decode('ascii')
    lines=text.splitlines(keepends=True)
    return [Rec(l,i+1) for i,l in enumerate(lines)], blob

def load_hex(path):
    """Return (lo, bytearray, recs, blob, segs) ; segs = list of (addr,len) written spans."""
    recs, blob = parse(path)
    upper=0; mem={}; segs=[]
    for r in recs:
        if r.rtype==0:
            a=(upper<<16)|r.addr
            for i,b in enumerate(r.data):
                if a+i in mem: raise ValueError(f'line {r.lineno}: overlap at {a+i:08X}')
                mem[a+i]=b
            segs.append((a,len(r.data)))
        elif r.rtype==4: upper=int.from_bytes(r.data,'big')
        elif r.rtype==2: upper=int.from_bytes(r.data,'big')>>12  # not used here
        elif r.rtype in (1,3,5): pass
        else: raise ValueError(f'line {r.lineno}: unexpected record type {r.rtype:02X}')
    lo=min(mem); hi=max(mem)
    buf=bytearray(hi-lo+1)
    holes=[]
    for a in range(lo,hi+1):
        if a in mem: buf[a-lo]=mem[a]
        else: holes.append(a)
    return lo, buf, recs, blob, segs, holes

def gap_ranges(holes):
    out=[]
    for a in holes:
        if out and a==out[-1][1]+1: out[-1][1]=a
        else: out.append([a,a])
    return [(a,b) for a,b in out]
