import sys; sys.path.insert(0,'/tmp/fwlibs')
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
N=len(BIN)
print('image: base 0x%08X size %d (0x%X) end 0x%08X'%(BASE,N,N,BASE+N))
print()
print('=== 1. CRC polynomial / table constants ===')
pats={
 'CRC32 reflected poly 0xEDB88320':bytes.fromhex('2083B8ED'),
 'CRC32 normal poly 0x04C11DB7':bytes.fromhex('B71DC104'),
 'CRC16-CCITT 0x1021':bytes.fromhex('2110'),
 'CRC16 0x8005/0xA001':bytes.fromhex('01A0'),
 'CRC32C Castagnoli 0x82F63B78':bytes.fromhex('783BF682'),
 'CRC table entry [1] 0x77073096':bytes.fromhex('96300777'),
}
for name,p in pats.items():
    hits=[BASE+i for i in range(len(BIN)-len(p)+1) if BIN[i:i+len(p)]==p]
    print('  %-34s %d hit(s) %s'%(name,len(hits),', '.join('0x%08X'%h for h in hits[:8])))
print()
print('=== 2. hash algorithm init constants ===')
h={'SHA-256 h0 0x6A09E667':bytes.fromhex('67E6096A'),'SHA-256 k0 0x428A2F98':bytes.fromhex('982F8A42'),
   'SHA-1 0x67452301':bytes.fromhex('01234567'),'MD5 0xD76AA478':bytes.fromhex('78A46AD7'),
   'SHA-512 0x6A09E667F3BCC908':bytes.fromhex('08C9BCF3'),'BLAKE2 0x6A09E667':bytes.fromhex('67E6096A')}
for name,p in h.items():
    hits=[BASE+i for i in range(len(BIN)-len(p)+1) if BIN[i:i+len(p)]==p]
    print('  %-34s %d hit(s) %s'%(name,len(hits),', '.join('0x%08X'%h2 for h2 in hits[:8])))
print()
print('=== 3. image-geometry constants (a self-check would need base/size/end) ===')
for label,val in [('base 0x0E067000',0x0E067000),('size 0x00024CD4',N),('end 0x0E08BCD4',BASE+N),
                  ('size-4',N-4),('end-4',BASE+N-4)]:
    p=val.to_bytes(4,'little')
    hits=[BASE+i for i in range(len(BIN)-3) if BIN[i:i+4]==p]
    print('  %-22s (0x%08X) %d hit(s) %s'%(label,val,len(hits),', '.join('0x%08X'%x for x in hits[:10])))
print()
print('=== 4. bootloader/image-format magics ===')
mg={'MCUboot IMAGE_MAGIC 0x96f3b83d':bytes.fromhex('3db8f396'),'SUIT/CBOR tag 0xD86BA2':bytes.fromhex('d86ba2'),
    'NRF DFU "nRF5"':b'nRF5','"SUIT"':b'SUIT','"MCUBOOT"':b'MCUBOOT','zephyr banner':b'Zephyr',
    '"CRC"':b'CRC','"crc"':b'crc','"sha"':b'sha','"SHA"':b'SHA','"signature"':b'signature','"verify"':b'verify'}
for name,p in mg.items():
    hits=[BASE+i for i in range(len(BIN)-len(p)+1) if BIN[i:i+len(p)]==p]
    print('  %-34s %d hit(s) %s'%(name,len(hits),', '.join('0x%08X'%x for x in hits[:6])))
