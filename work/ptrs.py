import sys; sys.path.insert(0,'/tmp/fwlibs')
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
LO,HI=0x0E07C600,0x0E07D300
SETTERS={0x0E07C814:'set_?_814',0x0E07C844:'set_?_844',0x0E07C874:'set_?_874',0x0E07C8A4:'set_?_8A4',
         0x0E07C8D4:'set_?_8D4',0x0E07C904:'set_?_904',0x0E07C934:'set_dpi_934',0x0E07C970:'set_perfmode_970',
         0x0E07C6A8:'fn_6A8',0x0E07C6B8:'fn_6B8',0x0E07C6E4:'get_perfmode_6E4',0x0E07C6FC:'fn_6FC',
         0x0E07C718:'fn_718',0x0E07CB1C:'fn_CB1C',0x0E07CD4C:'fn_CD4C',0x0E07CD7C:'fn_CD7C',
         0x0E07CDC8:'fn_CDC8',0x0E07CE1C:'reinit_CE1C',0x0E07CEAC:'worker_CEAC'}
print('=== data words pointing anywhere into 0x%08X-0x%08X ==='%(LO,HI))
hits=[]
for off in range(0,len(BIN)-3):
    w=int.from_bytes(BIN[off:off+4],'little')
    if LO<=(w&~1)<HI:
        a=BASE+off
        hits.append((a,w))
for a,w in hits:
    t=w&~1
    print('  at 0x%08X -> 0x%08X  %s'%(a,w,SETTERS.get(t,'(mid-function / unknown entry)')))
print()
print('total: %d'%len(hits))
