import sys; sys.path.insert(0,'/tmp/fwlibs')
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
def find_words(targets,label):
    print('=== %s ==='%label)
    hits=0
    for off in range(0,len(BIN)-3):
        w=int.from_bytes(BIN[off:off+4],'little')
        if w in targets:
            print('   word 0x%08X at 0x%08X (aligned=%s)'%(w,BASE+off,(BASE+off)%4==0))
            hits+=1
    if not hits: print('   none')
    return hits
# function-pointer style references (with and without Thumb bit)
find_words({0x0E06BDB8,0x0E06BDB9},'data words referencing write_reg 0x0E06BDB8 (indirect-call risk)')
print()
find_words({0x0E06BE28,0x0E06BE29},'data words referencing read_reg 0x0E06BE28')
print()
SCRIPTS={'startup':0x0E08335C,'B':0x0E083952,'C':0x0E083C50,'D':0x0E083F4E,
         'copy1':0x0E084324,'copy2':0x0E08464C,'copy3':0x0E084978}
print('=== data words referencing the seven script entry points (dispatch tables) ===')
inv={}
for n,a in SCRIPTS.items(): inv[a]=n; inv[a|1]=n
for off in range(0,len(BIN)-3):
    w=int.from_bytes(BIN[off:off+4],'little')
    if w in inv:
        print('   -> %-8s 0x%08X referenced from 0x%08X'%(inv[w],w,BASE+off))
