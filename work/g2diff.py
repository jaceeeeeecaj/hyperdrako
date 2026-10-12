import sys, json; sys.path.insert(0,'/tmp/fwlibs')
import capstone, re
BASE=0x0E067000
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
def load(p):
    mem={};up=0
    for ln in open(p,'rb').read().decode().splitlines():
        m=re.match(r'^:([0-9A-F]{2})([0-9A-F]{4})([0-9A-F]{2})((?:[0-9A-F]{2})*)([0-9A-F]{2})$',ln.strip())
        if not m: continue
        n=int(m.group(1),16);a=int(m.group(2),16);t=int(m.group(3),16);d=bytes.fromhex(m.group(4))
        if t==0:
            for k,b in enumerate(d): mem[((up<<16)|a)+k]=b
        elif t==4: up=int.from_bytes(d,'big')
    lo=min(mem);hi=max(mem);buf=bytearray(hi-lo+1)
    for a,b in mem.items(): buf[a-lo]=b
    return lo,bytes(buf)
FUNCS=[('startup',0x0E08335C,0x0E083952),('B',0x0E083952,0x0E083C50),('C',0x0E083C50,0x0E083F4E),
       ('D',0x0E083F4E,0x0E084324),('copy1',0x0E084324,0x0E08464C),('copy2',0x0E08464C,0x0E084978),
       ('copy3',0x0E084978,0x0E084CA4)]
slo,sb=load('/app/54H_mouse_Cpurad_App_v01.09.02.05.hex')
for prof in ('B','A','AB'):
    plo,pb=load('/app/out/patched_%s.hex'%prof)
    spec=json.load(open('/app/out/patch_spec_%s.json'%prof))
    expected={int(e['address'],16) for e in spec['edits']}
    print('=== profile %s : instruction-stream diff over all seven sensor functions ==='%prof)
    ndiff=0; nins=0; boundary_ok=True
    for name,s,e in FUNCS:
        si=list(cs.disasm(sb[s-slo:e-slo],s)); pi=list(cs.disasm(pb[s-plo:e-plo],s))
        nins+=len(si)
        if [x.address for x in si]!=[x.address for x in pi] or len(si)!=len(pi):
            boundary_ok=False; print('   *** %s: INSTRUCTION BOUNDARIES SHIFTED ***'%name); continue
        for a,b in zip(si,pi):
            if a.bytes!=b.bytes:
                ndiff+=1
                tag='intended' if a.address in expected else '*** UNEXPECTED ***'
                print('   %-6s %08X  %-18s -> %-18s  [%s]'%(name,a.address,
                      '%s %s'%(a.mnemonic,a.op_str),'%s %s'%(b.mnemonic,b.op_str),tag))
    print('   %d instructions compared; %d changed; all at spec addresses: %s; boundaries stable: %s'%
          (nins,ndiff,ndiff==len(expected),boundary_ok))
    print()
