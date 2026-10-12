"""Strict symbolic linear decoder for the sensor script functions.
Fail-closed: any unmodelled instruction raises."""
import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone, csv, json, re
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
cs.detail=True
WR=0x0E06BDB8; RD=0x0E06BE28

class Unk:
    """Symbolic unknown with provenance."""
    def __init__(self,why): self.why=why
    def __repr__(self): return 'UNK(%s)'%self.why

def bl_target(ins):
    return int(ins.op_str.lstrip('#'),16)

def run(name,start,end):
    regs={}            # reg name -> int or Unk
    stack={}           # sp offset -> int or Unk
    setby={}           # reg -> (addr, mnemonic+ops)
    page=Unk('page not yet set')
    page_src=None
    writes=[]; reads=[]; other=[]
    ins_list=list(cs.disasm(BIN[start-BASE:end-BASE], start))
    for ins in ins_list:
        a=ins.address; m=ins.mnemonic; o=ins.op_str
        def rec_write(call_kind):
            nonlocal page, page_src
            reg=regs.get('r0', Unk('r0 never set')); val=regs.get('r1', Unk('r1 never set'))
            regb = (reg & 0xFF) if isinstance(reg,int) else reg
            valb = (val & 0xFF) if isinstance(val,int) else val
            if isinstance(regb,int) and regb==0x7F:
                page = valb; page_src=a
            writes.append(dict(fn=name, call_addr=a, call_kind=call_kind,
                reg=regb, val=valb, page=page,
                reg_src=setby.get('r0'), val_src=setby.get('r1')))
        if m=='movs':
            d,s=[x.strip() for x in o.split(',')]
            if s.startswith('#'):
                regs[d]=int(s[1:],16) if s.lower().startswith('#0x') else int(s[1:],0)
                setby[d]=(a,'%s %s'%(m,o))
            else: raise ValueError('movs reg,reg at %08X: %s'%(a,o))
        elif m in ('mov','mov.w'):
            d,s=[x.strip() for x in o.split(',')]
            if s.startswith('#'):
                regs[d]=int(s[1:],0); setby[d]=(a,'%s %s'%(m,o))
            else:
                regs[d]=regs.get(s,Unk('%s unset'%s)); setby[d]=(a,'%s %s'%(m,o))
        elif m=='movw':
            d,s=[x.strip() for x in o.split(',')]
            regs[d]=int(s[1:],0); setby[d]=(a,'%s %s'%(m,o))
        elif m=='add.w':
            d,s1,s2=[x.strip() for x in o.split(',')]
            if s1=='sp' and s2.startswith('#'):
                regs[d]=('SPOFF',int(s2[1:],0)); setby[d]=(a,'%s %s'%(m,o))
            else: raise ValueError('add.w at %08X: %s'%(a,o))
        elif m=='add':
            parts=[x.strip() for x in o.split(',')]
            if parts[0]=='sp' and parts[1].startswith('#'): pass   # sp adjust at epilogue
            else: raise ValueError('add at %08X: %s'%(a,o))
        elif m in ('strb.w','strb'):
            d,mem=o.split(',',1); d=d.strip(); mem=mem.strip()
            mm=re.match(r'^\[sp,\s*#(0x[0-9a-f]+|\d+)\]$',mem)
            if not mm: raise ValueError('store at %08X: %s'%(a,o))
            stack[int(mm.group(1),0)]=regs.get(d,Unk('%s unset'%d))
        elif m in ('ldrb.w','ldrb'):
            d,mem=o.split(',',1); d=d.strip(); mem=mem.strip()
            mm=re.match(r'^\[sp,\s*#(0x[0-9a-f]+|\d+)\]$',mem)
            if not mm: raise ValueError('load at %08X: %s'%(a,o))
            regs[d]=stack.get(int(mm.group(1),0),Unk('stack slot unset'))
            setby[d]=(a,'%s %s'%(m,o))
        elif m in ('and','bic','orr'):
            parts=[x.strip() for x in o.split(',')]
            if len(parts)==2: parts=[parts[0],parts[0],parts[1]]
            d,s1,s2=parts
            v1=regs.get(s1,Unk('%s unset'%s1))
            v2=int(s2[1:],0) if s2.startswith('#') else regs.get(s2,Unk('%s unset'%s2))
            if isinstance(v1,int) and isinstance(v2,int):
                regs[d]={'and':v1&v2,'bic':v1&~v2,'orr':v1|v2}[m]
            else:
                regs[d]=Unk('%s of sensor-read value (%s)'%(m,o))
            setby[d]=(a,'%s %s'%(m,o))
        elif m=='bl':
            t=bl_target(ins)
            if t==WR: rec_write('bl')
            elif t==RD:
                p=regs.get('r1'); reg=regs.get('r0')
                reads.append(dict(fn=name,call_addr=a,reg=(reg&0xFF) if isinstance(reg,int) else reg,
                                  page=page, ptr=p))
                if isinstance(p,tuple) and p[0]=='SPOFF':
                    stack[p[1]]=Unk('byte read from sensor reg 0x%02X at %08X'%(reg if isinstance(reg,int) else -1,a))
                else: raise ValueError('read_reg with non-stack ptr at %08X'%a)
            else: other.append((a,'bl 0x%08X'%t))
            regs.pop('r0',None); regs.pop('r1',None)   # caller-saved, dead
            setby.pop('r0',None); setby.pop('r1',None)
        elif m=='b.w':
            t=bl_target(ins)
            if t==WR: rec_write('b.w(tailcall)')
            else: other.append((a,'b.w 0x%08X'%t))
        elif m in ('push','pop','pop.w','nop'): pass
        else: raise ValueError('UNMODELLED %s at %08X: %s %s'%(m,a,m,o))
    return writes,reads,other,ins_list

FUNCS=[('startup',0x0E08335C,0x0E083952),('B',0x0E083952,0x0E083C50),('C',0x0E083C50,0x0E083F4E),
       ('D',0x0E083F4E,0x0E084324),('copy1',0x0E084324,0x0E08464C),('copy2',0x0E08464C,0x0E084978),
       ('copy3',0x0E084978,0x0E084CA4)]
if __name__=='__main__':
    allw=[]; allr=[]
    for name,s,e in FUNCS:
        w,r,o,il=run(name,s,e)
        unres=[x for x in w if not isinstance(x['reg'],int) or not isinstance(x['val'],int)]
        pagunk=[x for x in w if not isinstance(x['page'],int)]
        print('%-8s writes=%3d reads=%d other_calls=%d unresolved_regval=%d unknown_page=%d'
              %(name,len(w),len(r),len(o),len(unres),len(pagunk)))
        if o: print('          other calls:',o)
        allw+=w; allr+=r
    json.dump({'w':[{k:(repr(v) if isinstance(v,Unk) else v) for k,v in x.items()} for x in allw]},
              open('/app/work/writes.json','w'), default=repr)
    print('\nTOTAL writes %d, reads %d'%(len(allw),len(allr)))
