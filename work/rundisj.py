import sys, json; sys.path.insert(0,'/tmp/fwlibs')
from disj import analyze
ENTRIES=[0x0E07C6A8,0x0E07C6B8,0x0E07C6E4,0x0E07C6FC,0x0E07C718,0x0E07CB1C,
         0x0E07CD4C,0x0E07CD7C,0x0E07CDC8,0x0E07CE1C,0x0E07CEAC]
sites,calls,ovf=analyze(ENTRIES,0x0E07C600,0x0E07D22C)
blsites=json.load(open('/app/work/blsites.json'))['wr']
nonscript=[a for a in blsites if not (0x0E08335C<=a<0x0E084CA4)]
W={a:[t for t in v if t[0]=='W'] for a,v in sites.items()}
W={a:v for a,v in W.items() if v}
print('non-script write sites: %d  covered: %d  overflow points: %d'%(len(nonscript),len([a for a in nonscript if a in W]),len(ovf)))
print('uncovered:',['0x%08X'%a for a in nonscript if a not in W] or 'NONE')
DOWN={0x4E,0x4F,0x51,0x52}
print('\n%-12s %-28s %s'%('site','(page,reg,val) possibilities','verdict'))
danger=[]
for a in sorted(W):
    opts=sorted(W[a], key=lambda t:tuple(-1 if x is None else x for x in t[1:]))
    def f(v): return 'None' if v is None else '0x%02X'%(v&0xFF)
    desc='; '.join('(%s,%s,%s)'%(f(p),f(r),f(v)) for _,p,r,v in opts)
    regs={r for _,p,r,v in opts}
    pages={p for _,p,r,v in opts}
    bad = any((r in DOWN and (p==0x00 or p is None)) or (r==0x44 and (p==0x05 or p is None)) or r is None
              for _,p,r,v in opts)
    verdict='*** CHECK ***' if bad else 'safe (not a downshift/0x0544 reg)'
    if bad: danger.append(a)
    print('0x%08X  %-60s %s'%(a,desc,verdict))
print('\nSites touching a downshift reg or unresolved:', ['0x%08X'%a for a in danger] or 'NONE')
