import sys; sys.path.insert(0,'/tmp/fwlibs')
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
def decode_branch(off):
    """Return (kind,target) for Thumb BL/B.W/B<cond>.W/B(T2)/B(T1) at off, else None."""
    if off+2>len(BIN): return None
    w1=int.from_bytes(BIN[off:off+2],'little')
    if (w1&0xF800)==0xF000 and off+4<=len(BIN):
        w2=int.from_bytes(BIN[off+2:off+4],'little')
        S=(w1>>10)&1; imm10=w1&0x3FF
        J1=(w2>>13)&1; J2=(w2>>11)&1; imm11=w2&0x7FF
        if (w2&0xD000)==0xD000: kind='bl'
        elif (w2&0xD000)==0x9000: kind='b.w'
        else: return None
        I1=1-(J1^S); I2=1-(J2^S)
        imm=(S<<24)|(I1<<23)|(I2<<22)|(imm10<<12)|(imm11<<1)
        if S: imm-=(1<<25)
        return kind, BASE+off+4+imm
    return None
SCRIPTS={0x0E08335C:'startup',0x0E083952:'B',0x0E083C50:'C',0x0E083F4E:'D',
         0x0E084324:'copy1',0x0E08464C:'copy2',0x0E084978:'copy3'}
print('=== direct callers of each sensor script ===')
found={v:[] for v in SCRIPTS.values()}
for off in range(0,len(BIN)-4,2):
    d=decode_branch(off)
    if d and d[1] in SCRIPTS:
        found[SCRIPTS[d[1]]].append((BASE+off,d[0]))
for n in ('startup','B','C','D','copy1','copy2','copy3'):
    print('  %-8s (0x%08X): %s'%(n,[k for k,v in SCRIPTS.items() if v==n][0],
        ', '.join('%s@0x%08X'%(k,a) for a,k in found[n]) or 'NO DIRECT CALLER FOUND'))
