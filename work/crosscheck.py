import sys, hashlib, io, contextlib, filecmp, os, tempfile
sys.path.insert(0,'/app')
import ko1_flash as K
STOCK='/app/54H_mouse_Cpurad_App_v01.09.02.05.hex'
FILES=['/app/out/patched_B.hex','/app/out/patched_A.hex','/app/out/patched_AB.hex','/app/out/canary.hex']

print('=== 1. my loader vs ko1_flash.load_hex() ===')
import hexload
for p in [STOCK]+FILES:
    klo,kimg = K.load_hex(p)
    mlo,mbuf,recs,blob,segs,holes = hexload.load_hex(p)
    same = (klo==mlo) and (bytes(mbuf)==kimg)
    # my loader leaves gaps as 0 too, so they should agree byte-for-byte
    print('  %-28s base 0x%08X len %d  agree=%s'%(os.path.basename(p),klo,len(kimg),same))

print()
print('=== 2. my layout-preserving writer vs ko1_flash.write_hex_like() ===')
for p in FILES:
    lo,img = K.load_hex(p)
    with tempfile.NamedTemporaryFile(suffix='.hex',delete=False) as t: tmp=t.name
    K.write_hex_like(STOCK, tmp, lo, img)
    a=open(p,'rb').read(); b=open(tmp,'rb').read()
    print('  %-28s write_hex_like output identical to mine: %s  (%d vs %d bytes)'
          %(os.path.basename(p), a==b, len(a), len(b)))
    if a!=b:
        for i,(x,y) in enumerate(zip(a.split(b'\n'),b.split(b'\n'))):
            if x!=y: print('      first differing line %d:\n        mine %s\n        theirs %s'%(i+1,x[:60],y[:60])); break
    os.unlink(tmp)

print()
print('=== 3. ko1_flash.sanity_check() on every deliverable (force=False) ===')
for p in [STOCK]+FILES:
    lo,img = K.load_hex(p)
    buf=io.StringIO()
    try:
        with contextlib.redirect_stdout(buf): K.sanity_check(lo,img,False)
        print('  %-28s PASS without --force   %s'%(os.path.basename(p),buf.getvalue().strip()))
    except SystemExit as e:
        print('  %-28s REFUSED: %s'%(os.path.basename(p),e))

print()
print('=== 4. packet stream: patched vs stock, using ko1_flash.build_program_packets() ===')
slo,simg = K.load_hex(STOCK)
sp = K.build_program_packets(slo,simg,0)
print('  stock: %d packets, last carries %d bytes'%(len(sp),sp[-1][1]))
for p in FILES:
    lo,img = K.load_hex(p)
    pp = K.build_program_packets(lo,img,0)
    diff=[i for i,(x,y) in enumerate(zip(sp,pp)) if x[2]!=y[2]]
    addrs=['0x%08X'%pp[i][0] for i in diff]
    print('  %-28s %d/%d packets differ  %s'%(os.path.basename(p),len(diff),len(pp),addrs))
