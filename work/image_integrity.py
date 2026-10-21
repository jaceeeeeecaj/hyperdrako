"""Does an application image check itself (CRC, hash, signature, size/end constants, bootloader magic)?
Generic version of the mouse-era work/integrity.py: takes any Intel-hex path.

    ./.ko1-venv/bin/python3 work/image_integrity.py official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex

A hit is a lead, not proof; zero hits for every family is evidence (not proof) that a 1-byte change in dead
data is not caught by the image itself. Whether the bootloader checks anything is only settled by a canary.
"""
import sys

sys.path.insert(0, "work")
import hexload  # noqa: E402

PATTERNS = [
    ("CRC32 reflected poly 0xEDB88320", bytes.fromhex("2083B8ED")),
    ("CRC32 normal poly 0x04C11DB7", bytes.fromhex("B71DC104")),
    ("CRC32 table[1] 0x77073096", bytes.fromhex("96300777")),
    ("CRC32C poly 0x82F63B78", bytes.fromhex("783BF682")),
    ("SHA-256 h0 0x6A09E667", bytes.fromhex("67E6096A")),
    ("SHA-256 k0 0x428A2F98", bytes.fromhex("982F8A42")),
    ("SHA-1/MD5 init 0x67452301", bytes.fromhex("01234567")),
    ("MD5 T1 0xD76AA478", bytes.fromhex("78A46AD7")),
    ("MCUboot IMAGE_MAGIC 0x96f3b83d", bytes.fromhex("3db8f396")),
    ("MCUboot TLV info magic 0x6907", bytes.fromhex("0769")),
    ('"SUIT"', b"SUIT"),
    ('"MCUBOOT"/"mcuboot"', b"cuboot"),
    ('"signature"', b"signature"),
    ('"sha256"', b"sha256"),
    ('"crc"', b"crc"),
    ('"CRC"', b"CRC"),
]


def scan(path):
    base, buf, *_ = hexload.load_hex(path)
    data = bytes(buf)
    n = len(data)
    out = {"path": path, "base": base, "size": n, "hits": {}}
    for name, p in PATTERNS:
        hits, i = [], data.find(p)
        while i >= 0:
            hits.append(base + i)
            i = data.find(p, i + 1)
        out["hits"][name] = hits
    for label, val in (("image base", base), ("image size", n), ("image end", base + n),
                       ("size-4", n - 4), ("end-4", base + n - 4)):
        p = val.to_bytes(4, "little")
        hits, i = [], data.find(p)
        while i >= 0:
            if i % 4 == 0:
                hits.append(base + i)
            i = data.find(p, i + 1)
        out["hits"][f"geometry: {label} 0x{val:08X}"] = hits
    return out


def main():
    for path in sys.argv[1:]:
        r = scan(path)
        print(f"{r['path']}: base 0x{r['base']:08X} size {r['size']} end 0x{r['base'] + r['size']:08X}")
        for name, hits in r["hits"].items():
            print(f"  {name:42s} {len(hits):3d} hit(s) " + ", ".join(f"0x{h:08X}" for h in hits[:6]))


if __name__ == "__main__":
    main()
