import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone, re
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
def word(a): return int.from_bytes(BIN[a-BASE:a-BASE+4],'little')
for t in (0x2300A948,0x2300A94A,0x2300BD2D):
    locs=[BASE+o for o in range(0,len(BIN)-3) if int.from_bytes(BIN[o:o+4],'little')==t]
    print('RAM 0x%08X  literals at: %s'%(t,', '.join('0x%08X'%x for x in locs)))
print()
print('=== fn 0x0E07CE1C literal resolution (init order / mode source) ===')
NAMES={0x2300A96E:'dpi_x_applied',0x2300A96C:'dpi_y_applied',0x2300BD2B:'perf_mode',
       0x2300BD2A:'active_variant',0x2300A948:'cfg_B',0x2300A94A:'cfg_A',0x2300BD2D:'sensor_ready'}
for i in cs.disasm(BIN[0x0E07CE1C-BASE:0x0E07CE7A-BASE], 0x0E07CE1C):
    txt='%08X  %-8s %s'%(i.address,i.mnemonic,i.op_str)
    m=re.match(r'^(r\w+|sb|sl|fp|ip), \[pc, #(0x[0-9a-f]+|\d+)\]$', i.op_str)
    if m and i.mnemonic.startswith('ldr'):
        pc=(i.address+4)&~3; la=pc+int(m.group(2),0); w=word(la)
        txt+='   ; lit@0x%08X = 0x%08X %s'%(la,w,NAMES.get(w,''))
    print(txt)
