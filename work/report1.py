import sys; sys.path.insert(0,'/tmp/fwlibs')
from decode import run, FUNCS, Unk
TARGET={0x4E:'X_MSB',0x4F:'X_LSB',0x51:'Y_MSB',0x52:'Y_LSB'}
print('=== count reconciliation: does the table\'s "Writes" column exclude 0x7F page selects? ===')
print('%-8s %6s %6s %8s   %s'%('fn','total','pg7F','non-7F','claimed'))
CLAIM={'startup':174,'B':82,'C':82,'D':105,'copy1':84,'copy2':84,'copy3':84}
data={}
for name,s,e in FUNCS:
    w,r,o,il=run(name,s,e); data[name]=(w,r)
    pg=sum(1 for x in w if x['reg']==0x7F); tot=len(w)
    print('%-8s %6d %6d %8d   %d %s'%(name,tot,pg,tot-pg,CLAIM[name],'OK' if tot-pg==CLAIM[name] else '*** MISMATCH ***'))
print()
print('=== 0x0653 (frame rate) and 0x0544 writes, and downshift regs 0x4E/4F/51/52 on page 0 ===')
for name,s,e in FUNCS:
    w,r=data[name]
    print('--- %s'%name)
    for x in w:
        pg=x['page']; reg=x['reg']; val=x['val']
        pgi=pg if isinstance(pg,int) else None
        tag=None
        if pgi==0x05 and reg==0x44: tag='FIX-B SITE  0x0544'
        elif pgi==0x06 and reg==0x53: tag='ctx 0x0653 fps'
        elif pgi==0x06 and reg==0x6B: tag='ctx 0x066B'
        elif pgi==0x00 and reg in TARGET: tag='DOWNSHIFT %s'%TARGET[reg]
        if tag:
            vs=('0x%02X'%val) if isinstance(val,int) else repr(val)
            print('    %08X  page=%s reg=0x%02X val=%s   <%s>   val_src=%s'%
                  (x['call_addr'],('0x%02X'%pgi),reg,vs,tag,x['val_src']))
print()
print('=== D: writes with unknown (caller-inherited) page ===')
for x in data['D'][0]:
    if not isinstance(x['page'],int):
        print('    %08X reg=0x%02X val=0x%02X  page=%r'%(x['call_addr'],x['reg'],x['val'],x['page']))
print()
print('=== unresolved writes (computed from sensor read) ===')
for name in ('copy1','copy2','copy3'):
    for x in data[name][0]:
        if not isinstance(x['val'],int) or not isinstance(x['reg'],int):
            print('    %-6s %08X page=%r reg=%r val=%r'%(name,x['call_addr'],x['page'],x['reg'],x['val']))
    for rd in data[name][1]:
        print('    %-6s READ  %08X page=%r reg=0x%02X'%(name,rd['call_addr'],rd['page'],rd['reg']))
