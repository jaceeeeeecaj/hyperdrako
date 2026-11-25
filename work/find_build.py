#!/usr/bin/env python3
"""find_build.py -- which generated hex is the one on the device: by the build manifest inside it (ko1 features installed prints the first 16 digits).
    find_build.py bf5e393cb7b7b25c [FOLDER ...]      default: this project's folder and the one above it. Standard library only; reads, writes nothing.
Exit status 0 = found. The manifest is the last build step, so the file that carries it is the image that was flashed."""
import os, struct, sys, zlib, json
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path[:0] = [ROOT]


def data(path):
    hi, mem = 0, {}
    for line in open(path, errors="ignore"):
        line = line.strip()
        if not line.startswith(":"): continue
        r = bytes.fromhex(line[1:])
        if r[3] == 4: hi = struct.unpack(">H", r[4:6])[0] << 16
        elif r[3] == 2: hi = struct.unpack(">H", r[4:6])[0] << 4
        elif r[3] == 0: mem[hi + struct.unpack(">H", r[1:3])[0]] = r[4:-1]
    if not mem: return 0, b""
    lo, end = min(mem), max(a + len(b) for a, b in mem.items())
    if end - lo > 1 << 22: return 0, b""
    buf = bytearray(b"\xff" * (end - lo))
    for a, b in mem.items(): buf[a - lo:a - lo + len(b)] = b
    return lo, bytes(buf)


def manifest(buf):
    k = -1
    while True:
        k = buf.find(b"KO1M", k + 1)
        if k < 0: return None
        try:
            _, ver, fl, n, crc = struct.unpack_from("<IBBHI", buf, k)
            p = buf[k + 12:k + 12 + n]
            if ver == 1 and len(p) == n and zlib.crc32(p) == crc:
                return json.loads(zlib.decompress(p) if fl & 1 else p)
        except (struct.error, ValueError, zlib.error): pass


want, dirs = sys.argv[1].lower().rstrip("."), sys.argv[2:] or [ROOT, os.path.dirname(ROOT)]
hits, n, seen, dev = [], 0, set(), []
for d in dirs:
    for top, sub, files in os.walk(d, onerror=lambda e: None):
        sub[:] = [x for x in sub if x not in (".git", "node_modules", "__pycache__")]
        for f in files:
            p = os.path.realpath(os.path.join(top, f))
            if not f.lower().endswith(".hex") or p in seen: continue
            seen.add(p); n += 1
            try: lo, b = data(p)
            except (OSError, ValueError): continue
            m = manifest(b)
            if m and m.get("pre_sha256", "").startswith(want): hits.append((p, m, lo, len(b)))
            elif m and m.get("dev") == "mouse": dev.append((m.get("built"), m.get("ko1"), m.get("pre_sha256", "")[:16], p))
for p, m, lo, k in hits: print(f"FOUND {p}\n      {m.get('ko1')} built {m.get('built')} {m.get('dev')} {lo:#010x}..{lo + k:#010x}\n      {', '.join(m.get('features', []))}\n      {m.get('options')}")
if not hits:
    print(f"not found among {n} hex files. Newest mouse builds with a manifest:")
    for x in sorted(dev, key=lambda z: str(z[0]), reverse=True)[:8]: print("  ", *x)
sys.exit(not hits)
