#!/usr/bin/env python3
"""emulate.py -- run each sensor script under Unicorn and dump the ordered sensor write log.

ARM / Thumb / M-class, image mapped at 0x0E067000, RAM at 0x23000000.
write_reg (0x0E06BDB8) is stubbed to `bx lr` and hooked to log (r0&0xFF, r1&0xFF).
read_reg  (0x0E06BE28) is stubbed to `bx lr` and hooked to store a deterministic byte through r1.
Both stubs are identical for stock and patched images, so they cannot mask a difference.

Usage: emulate.py <image.hex> <out.log>
"""
import sys, re
sys.path.insert(0, '/tmp/fwlibs')
from unicorn import *
from unicorn.arm_const import *

BASE   = 0x0E067000
WR     = 0x0E06BDB8
RD     = 0x0E06BE28
STOP   = 0x23080000
RAMB   = 0x23000000
RAMSZ  = 0x00100000
READ_BYTE = 0xA5

SCRIPTS = [('B',0x0E083952),('C',0x0E083C50),('D',0x0E083F4E),
           ('copy1',0x0E084324),('copy2',0x0E08464C),('copy3',0x0E084978)]

def load_hex(path):
    mem={}; upper=0
    for line in open(path,'rb').read().decode('ascii').splitlines():
        m=re.match(r'^:([0-9A-Fa-f]{2})([0-9A-Fa-f]{4})([0-9A-Fa-f]{2})((?:[0-9A-Fa-f]{2})*)([0-9A-Fa-f]{2})$', line.strip())
        if not m: continue
        n=int(m.group(1),16); a=int(m.group(2),16); t=int(m.group(3),16); d=bytes.fromhex(m.group(4))
        if t==0:
            for k,b in enumerate(d): mem[((upper<<16)|a)+k]=b
        elif t==4: upper=int.from_bytes(d,'big')
    lo=min(mem); hi=max(mem)
    buf=bytearray(hi-lo+1)
    for a,b in mem.items(): buf[a-lo]=b
    return lo, bytes(buf)

def run_one(image_lo, image, entry):
    uc=Uc(UC_ARCH_ARM, UC_MODE_THUMB|UC_MODE_MCLASS)
    mstart=image_lo & ~0xFFF
    msize=((len(image)+(image_lo-mstart))+0xFFFF)&~0xFFFF
    uc.mem_map(mstart, msize)
    uc.mem_write(image_lo, image)
    uc.mem_map(RAMB, RAMSZ)
    # stub both sensor primitives with `bx lr`
    uc.mem_write(WR, b'\x70\x47')
    uc.mem_write(RD, b'\x70\x47')
    log=[]
    def hook(u, address, size, _):
        if address==WR:
            log.append(('W', u.reg_read(UC_ARM_REG_R0)&0xFF, u.reg_read(UC_ARM_REG_R1)&0xFF))
        elif address==RD:
            ptr=u.reg_read(UC_ARM_REG_R1)
            log.append(('R', u.reg_read(UC_ARM_REG_R0)&0xFF, READ_BYTE))
            u.mem_write(ptr, bytes([READ_BYTE]))
    uc.hook_add(UC_HOOK_CODE, hook, begin=WR, end=WR+1)
    uc.hook_add(UC_HOOK_CODE, hook, begin=RD, end=RD+1)
    sp=RAMB+0x8000
    uc.reg_write(UC_ARM_REG_SP, sp)
    uc.reg_write(UC_ARM_REG_LR, STOP|1)
    for r in (UC_ARM_REG_R0,UC_ARM_REG_R1,UC_ARM_REG_R2,UC_ARM_REG_R3,UC_ARM_REG_R4,
              UC_ARM_REG_R5,UC_ARM_REG_R6,UC_ARM_REG_R7):
        uc.reg_write(r,0)
    uc.emu_start(entry|1, STOP, timeout=0, count=200000)
    return log

def fmt(log):
    out=[]; page=None
    for kind,reg,val in log:
        if kind=='W':
            if reg==0x7F: page=val
            out.append('W page=%s reg=0x%02X val=0x%02X'%('0x%02X'%page if page is not None else '??',reg,val))
        else:
            out.append('R page=%s reg=0x%02X -> 0x%02X'%('0x%02X'%page if page is not None else '??',reg,val))
    return out

def main():
    img_path, out_path = sys.argv[1], sys.argv[2]
    lo, img = load_hex(img_path)
    lines=[]
    for name, entry in SCRIPTS:
        log=run_one(lo, img, entry)
        nw=sum(1 for k,_,_ in log if k=='W'); nr=len(log)-nw
        lines.append('### %s @0x%08X : %d writes, %d reads'%(name,entry,nw,nr))
        lines+=['%s  %s'%(name,s) for s in fmt(log)]
    open(out_path,'w').write('\n'.join(lines)+'\n')
    print('%s -> %s (%d log lines)'%(img_path,out_path,len(lines)))

if __name__=='__main__':
    main()
