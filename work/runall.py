import sys, json; sys.path.insert(0,'/tmp/fwlibs')
from constprop import analyze
ENTRIES=[('cb_C6A8',0x0E07C6A8,0x0E07C7CC),('cb_C6B8',0x0E07C6B8,0x0E07C7CC),
         ('cb_C6E4',0x0E07C6E4,0x0E07C7CC),('cb_C6FC',0x0E07C6FC,0x0E07C7CC),
         ('cb_C718',0x0E07C718,0x0E07C7CC),
         ('fn_CB1C',0x0E07CB1C,0x0E07CC54),
         ('fn_CD4C',0x0E07CD4C,0x0E07CE1C),('fn_CD7C',0x0E07CD7C,0x0E07CE1C),
         ('fn_CE1C',0x0E07CE1C,0x0E07CEAC),
         ('worker_CEAC',0x0E07CEAC,0x0E07D22C)]
DOWN={0x4E:'X_MSB',0x4F:'X_LSB',0x51:'Y_MSB',0x52:'Y_LSB'}
agg={}   # addr -> set of (page,reg,val)
for name,s,e in ENTRIES:
    w,r,oc,seen=analyze(s,name,stop_at=e)
    for a,pg,reg,val in w: agg.setdefault(a,set()).add((pg,reg,val))
    print('%-12s 0x%08X: %3d write sites, %d reads, %3d insns'%(name,s,len(w),len(r),len(seen)))
SCRIPT_RANGES=[(0x0E08335C,0x0E084CA4)]
blsites=json.load(open('/app/work/blsites.json'))['wr']
nonscript=[a for a in blsites if not any(lo<=a<hi for lo,hi in SCRIPT_RANGES)]
print('\nnon-script write_reg BL sites: %d ; covered by analysis: %d'%(len(nonscript),len([a for a in nonscript if a in agg])))
missing=[a for a in nonscript if a not in agg]
print('UNCOVERED sites:', ['0x%08X'%a for a in missing] or 'none')
print('\n=== all non-script write sites: (page, reg, val) ===')
hits=[]
for a in sorted(agg):
    for pg,reg,val in sorted(agg[a], key=lambda t:tuple(-1 if x is None else x for x in t)):
        pgs=('0x%02X'%pg) if pg is not None else 'UNKNOWN'
        rgs=('0x%02X'%reg) if reg is not None else 'UNKNOWN'
        vls=('0x%02X'%(val&0xFF)) if val is not None else 'UNKNOWN'
        flag=''
        if pg==0x00 and reg in DOWN: flag='  <<<< DOWNSHIFT %s >>>>'%DOWN[reg]; hits.append(a)
        if pg==0x05 and reg==0x44: flag='  <<<< 0x0544 >>>>'; hits.append(a)
        if pg is None and reg in DOWN: flag='  [reg matches downshift but page UNKNOWN -> must resolve]'; hits.append(a)
        if pg is None and reg==0x44: flag='  [reg 0x44, page UNKNOWN -> must resolve]'; hits.append(a)
        if reg is None: flag+='  [reg UNKNOWN -> must resolve]'; hits.append(a)
        print('  0x%08X  page=%-7s reg=%-7s val=%-7s%s'%(a,pgs,rgs,vls,flag))
print('\nSITES NEEDING MANUAL RESOLUTION:', ['0x%08X'%a for a in sorted(set(hits))] or 'NONE')
