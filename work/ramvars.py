import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
def word(a): return int.from_bytes(BIN[a-BASE:a-BASE+4],'little')
def litref(ins_addr, offset, wide=False):
    pc=(ins_addr+4)&~3
    return pc+offset
print('=== resolve PC-relative literals in the selection logic ===')
for a,off,label in [(0x0E07CF40,0x204,'sl = &dpi_x'),(0x0E07CF48,0x200,'sb = &dpi_y'),
                    (0x0E07CF90,0x1BC,'r3 = &perf_mode'),(0x0E07CFA2,0x1B0,'r3 = &active_variant'),
                    (0x0E07D022,0x130,'r3 = &active_variant (post-B/C)'),(0x0E07D038,0x118,'r3 = &active_variant (post-D)')]:
    la=litref(a,off); print('  0x%08X %-32s literal@0x%08X = 0x%08X'%(a,label,la,word(la)))
TARGETS={}
for a,off in [(0x0E07CF40,0x204),(0x0E07CF48,0x200),(0x0E07CF90,0x1BC),(0x0E07CFA2,0x1B0)]:
    TARGETS[word(litref(a,off))]=None
print('\n=== every literal-pool word equal to those RAM addresses (all code that can reach them) ===')
for t in sorted(TARGETS):
    locs=[BASE+o for o in range(0,len(BIN)-3) if int.from_bytes(BIN[o:o+4],'little')==t]
    print('  RAM 0x%08X referenced by %d literal(s): %s'%(t,len(locs),', '.join('0x%08X'%x for x in locs)))
print('\n=== all movw #0x1b57 (6999) encodings in the image ===')
pat=bytes.fromhex('41f65731')
i=0
while True:
    j=BIN.find(pat,i)
    if j<0: break
    print('  0x%08X  movw r1,#0x1b57'%(BASE+j)); i=j+1
for rd in range(0,13):
    enc=None
print('  (searching all registers)')
for o in range(0,len(BIN)-3,2):
    w1=int.from_bytes(BIN[o:o+2],'little'); w2=int.from_bytes(BIN[o+2:o+4],'little')
    if (w1&0xFBF0)==0xF240:
        i4=(w1>>10)&1; imm4=w1&0xF; imm3=(w2>>12)&7; imm8=w2&0xFF
        val=(imm4<<12)|(i4<<11)|(imm3<<8)|imm8
        if val==0x1B57:
            print('    0x%08X movw r%d,#0x1b57'%(BASE+o,(w2>>8)&0xF))
