import sys
sys.path.insert(0,'/tmp/fwlibs')
import capstone
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
cs.detail=True
def dis(start,end,show=True):
    out=[]
    off=start-BASE
    for i in cs.disasm(BIN[off:end-BASE], start):
        out.append(i)
        if show: print('%08X  %-12s %-8s %s' % (i.address, i.bytes.hex(), i.mnemonic, i.op_str))
    return out
if __name__=='__main__':
    a=int(sys.argv[1],16); b=int(sys.argv[2],16); dis(a,b)
