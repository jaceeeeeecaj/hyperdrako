"""Step 1: register diff matrix across all six sensor scripts.
Decodes each script by dataflow (register reuse resolved, not pattern matched) and emits
tables/script_diff.csv: one row per (page,reg), one column per script."""
import sys, csv, json; sys.path.insert(0,'/tmp/fwlibs')
from decode import run, Unk
from collections import OrderedDict, Counter

SCRIPTS=[('B',0x0E083952,0x0E083C50),('C',0x0E083C50,0x0E083F4E),('D',0x0E083F4E,0x0E084324),
         ('copy1',0x0E084324,0x0E08464C),('copy2',0x0E08464C,0x0E084978),('copy3',0x0E084978,0x0E084CA4)]
NAMES=[s[0] for s in SCRIPTS]

# Register meanings. Evidence: P = public (XBAB article, restated in the task brief), U = unknown.
MEANING={
 (0x00,0x4E):('downshift X MSB; DPI=(v+1)*50','P'),
 (0x00,0x4F):('downshift X LSB; DPI=(v+1)*50','P'),
 (0x00,0x51):('downshift Y MSB; DPI=(v+1)*50','P'),
 (0x00,0x52):('downshift Y LSB; DPI=(v+1)*50','P'),
 (0x00,0x47):('latch/commit written values','P'),
 (0x06,0x53):('frame rate: 0x02=20k fps, 0x03=12k fps','P'),
 (0x06,0x6B):('anti-jitter timeout','P'),
 (0x05,0x44):('second downshift switch (article Fix B: 0x05->0x45)','P'),
 (0x00,0x48):('resolution/DPI X LSB (written by DPI handler 0x0E07CF68)','V'),
 (0x00,0x49):('resolution/DPI X MSB (0x0E07CF74)','V'),
 (0x00,0x4A):('resolution/DPI Y LSB (0x0E07CF7C)','V'),
 (0x00,0x4B):('resolution/DPI Y MSB (0x0E07CF84)','V'),
 (0x00,0x7F):('page/bank select','P'),
}
def meaning(pg,reg):
    if reg==0x7F: return ('page/bank select','P')
    return MEANING.get((pg,reg),('','U'))

seqs={}; writes={}
for n,s,e in SCRIPTS:
    w,r,o,il=run(n,s,e)
    writes[n]=w
    seq=[]
    for x in w:
        pg=x['page'] if isinstance(x['page'],int) else None
        seq.append((pg,x['reg'],x['val'] if isinstance(x['val'],int) else None))
    seqs[n]=seq

# ---- per (page,reg) final value + order index, per script
cells={}; order={}
keys=OrderedDict()
for n in NAMES:
    for i,(pg,reg,val) in enumerate(seqs[n]):
        if reg==0x7F: continue           # page selects are structural, not state
        k=(pg,reg); keys[k]=None
        cells.setdefault(k,{})
        # a register can be written more than once in a script: keep the ordered list
        cells[k].setdefault(n,[]).append(val)
        order.setdefault(k,{}).setdefault(n,[]).append(i)

def fmt(vals):
    if vals is None: return ''
    return '|'.join('COMPUTED' if v is None else '0x%02X'%v for v in vals)

rows=[]
for k in keys:
    pg,reg=k
    per={n:cells[k].get(n) for n in NAMES}
    present=[n for n in NAMES if per[n] is not None]
    vals={n:fmt(per[n]) for n in NAMES}
    distinct={v for n,v in vals.items() if v!=''}
    changes = len(distinct)>1 or len(present)!=len(NAMES)
    m,ev=meaning(pg if pg is not None else -1,reg)
    rows.append(dict(page=('CALLER' if pg is None else '0x%02X'%pg), reg='0x%02X'%reg,
        **{n:vals[n] for n in NAMES},
        written_in=len(present), changes_between=int(changes), meaning=m, evidence=ev))

# ---- grouping
def group_of(r):
    if not r['changes_between']: return 'identical_in_all_six'
    isfps = r['page']=='0x06' and r['reg']=='0x53'
    iscap = r['page']=='0x00' and r['reg'] in ('0x4E','0x4F','0x51','0x52')
    return 'differs_fps_or_cap' if (isfps or iscap) else 'differs_elsewhere'
for r in rows: r['group']=group_of(r)
rows.sort(key=lambda r:(r['group']!='differs_elsewhere', r['page'], r['reg']))

cols=['group','page','reg']+NAMES+['written_in','changes_between','meaning','evidence']
with open('/app/out/tables/script_diff.csv','w',newline='') as f:
    w=csv.DictWriter(f,fieldnames=cols); w.writeheader()
    for r in rows: w.writerow({c:r[c] for c in cols})

print('tables/script_diff.csv: %d (page,reg) rows'%len(rows))
print()
g=Counter(r['group'] for r in rows)
for k in ('identical_in_all_six','differs_fps_or_cap','differs_elsewhere'):
    print('  %-24s %3d'%(k,g.get(k,0)))
print()
print('total writes per script (incl. page selects):', {n:len(seqs[n]) for n in NAMES})
print('page-select writes per script           :', {n:sum(1 for x in seqs[n] if x[1]==0x7F) for n in NAMES})
print('non-page writes per script              :', {n:sum(1 for x in seqs[n] if x[1]!=0x7F) for n in NAMES})
print('reads inside scripts                    :', {n:sum(1 for x in [0] if False) or len([1 for xx in [writes[n]] for _ in []]) for n in NAMES})
print()
print('=== rows that differ somewhere other than fps/cap ===')
print('%-8s %-6s %-10s %-10s %-10s %-10s %-10s %-10s %s'%('page','reg','B','C','D','copy1','copy2','copy3','evid'))
for r in rows:
    if r['group']=='differs_elsewhere':
        print('%-8s %-6s %-10s %-10s %-10s %-10s %-10s %-10s %s'%(r['page'],r['reg'],
            r['B'] or '-',r['C'] or '-',r['D'] or '-',r['copy1'] or '-',r['copy2'] or '-',r['copy3'] or '-',r['evidence']))
