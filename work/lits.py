import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone, re
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
def word(a): return int.from_bytes(BIN[a-BASE:a-BASE+4],'little')
NAMES={0x2300A96E:'dpi_x',0x2300A96C:'dpi_y',0x2300BD2B:'perf_mode',0x2300BD2A:'active_variant'}
def show(lo,hi,label):
    print('=== %s ==='%label)
    for i in cs.disasm(BIN[lo-BASE:hi-BASE], lo):
        txt='%08X  %-8s %s'%(i.address,i.mnemonic,i.op_str)
        m=re.match(r'^(r\w+|sb|sl|fp|ip), \[pc, #(0x[0-9a-f]+|\d+)\]$', i.op_str)
        if m and i.mnemonic.startswith('ldr'):
            pc=(i.address+4)&~3; la=pc+int(m.group(2),0); w=word(la)
            txt+='     ; literal@0x%08X = 0x%08X %s'%(la,w,'<-- '+NAMES[w] if w in NAMES else '')
        print(txt)
    print()
show(0x0E07C970,0x0E07C9C8,'perf-mode SETTER fn 0x0E07C970 (called on mode change)')
show(0x0E07CF90,0x0E07CFC0,'cmd2 DPI-CHANGE handler tail (re-selection)')
show(0x0E07CFE2,0x0E07CFF2,'cmd2 variant path at 0x0E07CFE2')
