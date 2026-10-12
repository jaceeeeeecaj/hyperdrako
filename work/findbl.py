import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
WR=0x0E06BDB8; RD=0x0E06BE28
def bl_target(off):
    """Decode Thumb-2 BL at off; return target or None."""
    if off+4>len(BIN): return None
    w1=int.from_bytes(BIN[off:off+2],'little'); w2=int.from_bytes(BIN[off+2:off+4],'little')
    if (w1 & 0xF800)!=0xF000: return None
    if (w2 & 0xD000)!=0xD000: return None   # BL (not BLX/B.W)
    S=(w1>>10)&1; imm10=w1&0x3FF
    J1=(w2>>13)&1; J2=(w2>>11)&1; imm11=w2&0x7FF
    I1=1-(J1^S); I2=1-(J2^S)
    imm=(S<<24)|(I1<<23)|(I2<<22)|(imm10<<12)|(imm11<<1)
    if S: imm-= (1<<25)
    return BASE+off+4+imm
hits={WR:[],RD:[]}
for off in range(0,len(BIN)-4,2):
    t=bl_target(off)
    if t in hits: hits[t].append(BASE+off)
for name,t in (('write_reg',WR),('read_reg',RD)):
    print('%s (0x%08X): %d BL sites' % (name,t,len(hits[t])))
# cluster call sites into contiguous regions
def clusters(addrs, gap=0x80):
    out=[]
    for a in addrs:
        if out and a-out[-1][1]<=gap: out[-1][1]=a; out[-1][2]+=1
        else: out.append([a,a,1])
    return out
print()
print('write_reg call-site clusters (start, end, count):')
for a,b,n in clusters(hits[WR]): print('   0x%08X - 0x%08X : %4d sites' % (a,b,n))
print()
print('read_reg call-site clusters:')
for a,b,n in clusters(hits[RD]): print('   0x%08X - 0x%08X : %4d sites' % (a,b,n))
import json; json.dump({'wr':hits[WR],'rd':hits[RD]}, open('/app/work/blsites.json','w'))
