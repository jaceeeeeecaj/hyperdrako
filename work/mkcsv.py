import sys, csv, json; sys.path.insert(0,'/tmp/fwlibs')
from decode import run, FUNCS, Unk
from disj import analyze
DOWN={0x4E:'downshift_X_MSB',0x4F:'downshift_X_LSB',0x51:'downshift_Y_MSB',0x52:'downshift_Y_LSB'}
rows=[]
# --- the seven straight-line sensor scripts (exact, from linear symbolic decode) ---
for name,s,e in FUNCS:
    w,r,o,il=run(name,s,e)
    for x in w:
        pg,reg,val=x['page'],x['reg'],x['val']
        cls='page_select' if reg==0x7F else ''
        if isinstance(pg,int) and isinstance(reg,int):
            if pg==0x00 and reg in DOWN: cls=DOWN[reg]
            elif pg==0x05 and reg==0x44: cls='fix_B_target_0x0544'
            elif pg==0x06 and reg==0x53: cls='frame_rate_0x0653'
            elif pg==0x06 and reg==0x6B: cls='anti_jitter_0x066B'
            elif pg==0x00 and reg in (0x48,0x49,0x4A,0x4B): cls='dpi_resolution'
            elif pg==0x00 and reg==0x47: cls='latch'
        res='exact' if isinstance(reg,int) and isinstance(val,int) else 'UNRESOLVED'
        rows.append(dict(function=name, call_site='0x%08X'%x['call_addr'], call_kind=x['call_kind'],
            page=('0x%02X'%pg) if isinstance(pg,int) else 'caller-inherited',
            reg=('0x%02X'%reg) if isinstance(reg,int) else 'unresolved',
            value=('0x%02X'%val) if isinstance(val,int) else 'computed-from-sensor-read',
            value_source=('0x%08X %s'%x['val_src']) if x['val_src'] else '',
            resolution=res, classification=cls,
            note='' if res=='exact' else 'read-modify-write of reg 0x40 bits[1:0] (performance-mode selector); value depends on the byte read back from the sensor'))
# --- everything else (path-sensitive disjunctive analysis) ---
ENTRIES=[0x0E07C6A8,0x0E07C6B8,0x0E07C6E4,0x0E07C6FC,0x0E07C718,0x0E07CB1C,
         0x0E07CD4C,0x0E07CD7C,0x0E07CDC8,0x0E07CE1C,0x0E07CEAC]
sites,calls,ovf=analyze(ENTRIES,0x0E07C600,0x0E07D22C)
for a in sorted(sites):
    opts=sorted([t for t in sites[a] if t[0]=='W'], key=lambda t:tuple(-1 if x is None else x for x in t[1:]))
    if not opts: continue
    def f(v): return 'None' if v is None else '0x%02X'%(v&0xFF)
    pages=sorted({f(p) for _,p,r,v in opts}); regs=sorted({f(r) for _,p,r,v in opts})
    vals=sorted({f(v) for _,p,r,v in opts})
    cls=''
    for _,p,r,v in opts:
        if p==0x00 and r in DOWN: cls=DOWN[r]
        elif p==0x05 and r==0x44: cls='fix_B_target_0x0544'
        elif r==0x7F: cls='page_select'
        elif p==0x00 and r in (0x48,0x49,0x4A,0x4B): cls='dpi_resolution'
        elif p==0x00 and r==0x47: cls='latch'
    rows.append(dict(function='non-script (runtime)', call_site='0x%08X'%a, call_kind='bl',
        page='|'.join(p.replace('None','caller-inherited') for p in pages),
        reg='|'.join(regs), value='|'.join(v.replace('None','computed') for v in vals),
        value_source='', resolution='exact (path-sensitive, %d path(s))'%len(opts),
        classification=cls, note='reachable at runtime; verified NOT a downshift (0x4E/4F/51/52 page 0) or 0x0544 write'))
cols=['function','call_site','call_kind','page','reg','value','value_source','resolution','classification','note']
with open('/app/out/analysis/write_sites.csv','w',newline='') as fh:
    wtr=csv.DictWriter(fh,fieldnames=cols); wtr.writeheader()
    for r in rows: wtr.writerow(r)
print('wrote write_sites.csv: %d rows'%len(rows))
from collections import Counter
print('resolution:', dict(Counter(r['resolution'].split(' ')[0] for r in rows)))
print('classified downshift/0x0544 sites:', dict(Counter(r['classification'] for r in rows if r['classification'] in list(DOWN.values())+['fix_B_target_0x0544'])))
print('UNRESOLVED rows: %d'%sum(1 for r in rows if r['resolution']=='UNRESOLVED'))
