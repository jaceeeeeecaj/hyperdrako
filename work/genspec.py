"""Generate patch_spec_{B,A,AB}.json from the dataflow analysis (not hand-transcribed)."""
import sys, json; sys.path.insert(0,'/tmp/fwlibs')
import capstone
from decode import run, FUNCS, Unk
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
def ins(a):
    i=next(cs.disasm(BIN[a-BASE:a-BASE+4],a,count=1)); return i
def txt(a):
    i=ins(a); return '%s %s'%(i.mnemonic,i.op_str)
def b(a,n): return BIN[a-BASE:a-BASE+n]
SCRIPTS=['B','C','D','copy1','copy2','copy3']
DOWN={0x4F:('X_LSB',0x57),0x4E:('X_MSB',0x02),0x52:('Y_LSB',0x57),0x51:('Y_MSB',0x02)}
data={}
for name,s,e in FUNCS:
    w,r,o,il=run(name,s,e); data[name]=w
specB=[]; specA=[]
for fn in SCRIPTS:
    for x in data[fn]:
        pg,reg,val=x['page'],x['reg'],x['val']
        if pg==0x05 and reg==0x44:
            a=x['val_src'][0]
            assert b(a,2)==bytes([0x05,0x21]), (fn,hex(a),b(a,2).hex())
            specB.append(dict(profile='B',fn=fn,address='0x%08X'%a,offset=a-BASE,
                expected_old_bytes='05',new_bytes='45',encoding='P1',
                instruction_before=txt(a),instruction_after='movs r1, #0x45',
                sensor_effect='page 0x05 reg 0x44: value 0x05 -> 0x45 (article Fix B)',
                reason="Fix B: write 0x45 instead of 0x05 to sensor register 0x0544 in script %s"%fn))
        if pg==0x00 and reg in DOWN:
            lab,newval=DOWN[reg]
            a=x['val_src'][0]
            old=b(a,2)
            if old[1]==0x21 and old[0]!=0x21:        # movs r1,#imm  -> P1
                nxt=a+2
                if b(nxt,2)==bytes([0x08,0x46]):     # mov r0,r1     -> P3
                    specA.append(dict(profile='A',fn=fn,address='0x%08X'%a,offset=a-BASE,
                        expected_old_bytes='%02x'%old[0],new_bytes='%02x'%newval,encoding='P3a',
                        instruction_before=txt(a),instruction_after='movs r1, #0x%02x'%newval,
                        sensor_effect='page 0x00 reg 0x%02X (%s) value 0x%02X -> 0x%02X'%(reg,lab,val,newval),
                        reason='Fix A part 1/2 (P3): r1 supplied BOTH reg and value via "mov r0,r1"; set r1 to the new value'))
                    specA.append(dict(profile='A',fn=fn,address='0x%08X'%nxt,offset=nxt-BASE,
                        expected_old_bytes='0846',new_bytes='%02x20'%reg,encoding='P3b',
                        instruction_before=txt(nxt),instruction_after='movs r0, #0x%02x'%reg,
                        sensor_effect='reg operand now an explicit immediate (was copied from r1)',
                        reason='Fix A part 2/2 (P3): replace "mov r0,r1" with "movs r0,#0x%02x" so the register number survives the value change (same 2-byte size)'%reg))
                else:
                    specA.append(dict(profile='A',fn=fn,address='0x%08X'%a,offset=a-BASE,
                        expected_old_bytes='%02x'%old[0],new_bytes='%02x'%newval,encoding='P1',
                        instruction_before=txt(a),instruction_after='movs r1, #0x%02x'%newval,
                        sensor_effect='page 0x00 reg 0x%02X (%s) value 0x%02X -> 0x%02X'%(reg,lab,val,newval),
                        reason='Fix A (P1): change imm8 only'))
            elif old==bytes([0x21,0x46]):            # mov r1,r4     -> P2
                specA.append(dict(profile='A',fn=fn,address='0x%08X'%a,offset=a-BASE,
                    expected_old_bytes='2146',new_bytes='%02x21'%newval,encoding='P2',
                    instruction_before=txt(a),instruction_after='movs r1, #0x%02x'%newval,
                    sensor_effect='page 0x00 reg 0x%02X (%s) value 0x%02X -> 0x%02X'%(reg,lab,val,newval),
                    reason='Fix A (P2): r4 (=0 from function entry) supplied the zero; replace with an immediate. r4 itself is unchanged and still 0 for the tail page-restore'))
            else:
                raise SystemExit('unrecognised encoding at 0x%08X: %s'%(a,old.hex()))
order={'B':0,'C':1,'D':2,'copy1':3,'copy2':4,'copy3':5}
specB.sort(key=lambda d:(order[d['fn']],d['offset']))
specA.sort(key=lambda d:(order[d['fn']],d['offset']))
specAB=[dict(x,profile='AB') for x in specA]+[dict(x,profile='AB') for x in specB]
specAB.sort(key=lambda d:d['offset'])
def meta(name,spec,expect_edits,expect_bytes,expect_logdiff):
    nb=sum(len(x['new_bytes'])//2 for x in spec)
    assert len(spec)==expect_edits,(name,len(spec),expect_edits)
    assert nb==expect_bytes,(name,nb,expect_bytes)
    return dict(profile=name, image_base='0x0E067000', image_size=len(BIN),
        stock_sha256='fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6',
        stock_bin_sha256='b7196dca4c75aa9639e0f0b97f927ca47e6a86d20cfe216c1f5e0fe13a773c21',
        edit_count=len(spec), byte_count=nb, expected_write_log_differences=expect_logdiff,
        edits=spec)
for nm,sp,ec,bc,ld in [('B',specB,6,6,6),('A',specA,28,38,24),('AB',specAB,34,44,30)]:
    m=meta(nm,sp,ec,bc,ld)
    json.dump(m, open('/app/out/patch_spec_%s.json'%nm,'w'), indent=1)
    print('patch_spec_%s.json : %d edits, %d bytes, expect %d write-log diffs  [matches prototype]'%(nm,m['edit_count'],m['byte_count'],ld))
print()
from collections import Counter
print('profile A encodings:', dict(Counter(x['encoding'] for x in specA)))
print('profile A per-fn edits:', dict(Counter(x['fn'] for x in specA)))
