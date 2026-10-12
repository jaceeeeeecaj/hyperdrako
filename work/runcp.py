import sys; sys.path.insert(0,'/tmp/fwlibs')
from constprop import analyze
FNS=[('fn_C6A8_cluster1',0x0E07C6A8,0x0E07C7CC),
     ('fn_CB1C_cluster2',0x0E07CB1C,0x0E07CC54),
     ('fn_CD7C_cluster3',0x0E07CD7C,0x0E07CE1C),
     ('worker_CE1C',0x0E07CE1C,0x0E07D22C)]
DOWN={0x4E:'X_MSB',0x4F:'X_LSB',0x51:'Y_MSB',0x52:'Y_LSB'}
total=0
for name,s,e in FNS:
    w,r,oc,seen=analyze(s,name,stop_at=e)
    total+=len(w)
    print('=== %s  0x%08X-0x%08X : %d write sites, %d reads, %d insns reachable'%(name,s,e,len(w),len(r),len(seen)))
    for a,pg,reg,val in sorted(w):
        pgs=('0x%02X'%pg) if pg is not None else 'UNKNOWN'
        rgs=('0x%02X'%reg) if reg is not None else 'UNKNOWN'
        vls=('0x%02X'%(val&0xFF)) if val is not None else 'UNKNOWN'
        flag=''
        if pg==0x00 and reg in DOWN: flag='  <<< DOWNSHIFT %s >>>'%DOWN[reg]
        if pg==0x05 and reg==0x44: flag='  <<< 0x0544 FIX-B REG >>>'
        if reg is None or pg is None: flag+='  [unresolved]'
        print('    0x%08X  page=%-7s reg=%-7s val=%-7s%s'%(a,pgs,rgs,vls,flag))
    if oc: print('    other calls:', sorted('0x%08X'%x if isinstance(x,int) else x for x in oc))
    print()
print('TOTAL non-script write sites analysed: %d (expected 44)'%total)
