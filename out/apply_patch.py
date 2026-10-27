#!/usr/bin/env python3
"""apply_patch.py -- stock hex + patch spec -> patched hex (layout preserving).

Only the Intel-HEX data records that actually contain patched bytes are re-emitted;
every other line is copied through byte-for-byte, so a text diff against the stock
file shows exactly the edited lines and nothing else.

A spec may also carry "appended": [{"address": "0x...", "bytes": "hex"}]: new code behind the end of the stock image (the erased flash there reads
0xFF; the bytes between the stock end and an appended block are written as 0xFF). It is added as 16-byte data records, in the file's own style (case, line
terminator), after the last stock data record and before the end-of-file record; nothing else in the file moves.

Usage: apply_patch.py <stock.hex> <patch_spec.json> <out.hex>
"""
import sys, json, hashlib, re

REC = re.compile(rb'^:([0-9A-Fa-f]{2})([0-9A-Fa-f]{4})([0-9A-Fa-f]{2})((?:[0-9A-Fa-f]{2})*)([0-9A-Fa-f]{2})$')

def checksum(count, addr, rtype, data):
    s = (count + (addr >> 8 & 0xFF) + (addr & 0xFF) + rtype + sum(data)) & 0xFF
    return (-s) & 0xFF

def split_lines(blob):
    """Keep each line's exact terminator so layout is preserved."""
    out = []
    i = 0
    while i < len(blob):
        j = blob.find(b'\n', i)
        if j < 0:
            out.append((blob[i:], b'')); break
        line = blob[i:j+1]
        body = line.rstrip(b'\r\n')
        out.append((body, line[len(body):]))
        i = j + 1
    return out

def add_appended(out, appended):
    """`out` = list of lines (body + terminator). Inserts data records for the appended blocks before the end-of-file record."""
    upper, end, last_i, style, eof_i = 0, None, None, None, None
    for i, line in enumerate(out):
        body = line.rstrip(b'\r\n')
        m = REC.match(body)
        if not m:
            continue
        rtype = int(m.group(3), 16)
        if rtype == 4:
            upper = int.from_bytes(bytes.fromhex(m.group(4).decode()), 'big')
        elif rtype == 0:
            a = (upper << 16) | int(m.group(2), 16)
            end = max(end or 0, a + int(m.group(1), 16))
            last_i, style = i, (body == body.upper(), line[len(body):])
        elif rtype == 1:
            eof_i = i
    if eof_i is None or last_i is None:
        sys.exit('FATAL: no data or end-of-file record to append to')
    upper_case, term = style
    data = bytearray()
    start = end
    for a, b in sorted(appended):
        if a < start + len(data):
            sys.exit('FATAL: appended block at 0x%08X overlaps the image or another block' % a)
        data += b'\xff' * (a - start - len(data)) + b
    new, a, upper_now = [], start, (end >> 16)
    pos = 0
    while pos < len(data):
        n = min(16 - (a % 16), len(data) - pos)                 # first record only fills up to the next 16-byte boundary
        if (a >> 16) != upper_now:
            upper_now = a >> 16
            ext = upper_now.to_bytes(2, 'big')
            body = ':02000004' + ext.hex() + '%02X' % checksum(2, 0, 4, ext)
            new.append((body.upper() if upper_case else body.lower()).encode() + term)
        chunk = bytes(data[pos:pos + n])
        body = ':%02X%04X00%s%02X' % (n, a & 0xFFFF, chunk.hex(), checksum(n, a & 0xFFFF, 0, chunk))
        new.append((body.upper() if upper_case else body.lower()).encode() + term)
        a += n
        pos += n
    return out[:eof_i] + new + out[eof_i:]


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    stock_path, spec_path, out_path = sys.argv[1:4]
    blob = open(stock_path, 'rb').read()
    spec = json.load(open(spec_path))

    got = hashlib.sha256(blob).hexdigest()
    if spec.get('stock_sha256') and got != spec['stock_sha256']:
        sys.exit('FATAL: stock hex sha256 mismatch\n  expected %s\n  got      %s'
                 % (spec['stock_sha256'], got))

    edits = {}
    for e in spec['edits']:
        a = int(e['address'], 16)
        old = bytes.fromhex(e['expected_old_bytes'])
        new = bytes.fromhex(e['new_bytes'])
        if len(old) != len(new):
            sys.exit('FATAL: edit at %s changes size (%d -> %d); in-place only'
                     % (e['address'], len(old), len(new)))
        for k in range(len(old)):
            if a + k in edits:
                sys.exit('FATAL: overlapping edits at 0x%08X' % (a + k))
            edits[a + k] = (old[k], new[k])

    lines = split_lines(blob)
    upper = 0
    out = []
    applied = set()
    touched_lines = 0
    for body, term in lines:
        m = REC.match(body)
        if not m:
            out.append(body + term); continue
        count = int(m.group(1), 16); addr = int(m.group(2), 16)
        rtype = int(m.group(3), 16); data = bytearray(bytes.fromhex(m.group(4).decode()))
        if rtype == 4:
            upper = int.from_bytes(bytes.fromhex(m.group(4).decode()), 'big')
            out.append(body + term); continue
        if rtype != 0:
            out.append(body + term); continue
        base = (upper << 16) | addr
        hits = [(k, base + k) for k in range(count) if base + k in edits]
        if not hits:
            out.append(body + term); continue
        for k, a in hits:
            exp, new = edits[a]
            if data[k] != exp:
                sys.exit('FATAL: expected_old_bytes mismatch at 0x%08X: file has 0x%02X, spec says 0x%02X'
                         % (a, data[k], exp))
            data[k] = new
            applied.add(a)
        # re-emit with the template's exact geometry; only the data+checksum change
        was_upper = m.group(4) == m.group(4).upper()
        hexdata = bytes(data).hex()
        hexdata = hexdata.upper() if was_upper else hexdata
        cs = checksum(count, addr, rtype, data)
        newbody = (':%02X%04X%02X%s%02X' % (count, addr, rtype, hexdata, cs)).encode()
        if not was_upper:
            newbody = (':%02x%04x%02x%s%02x' % (count, addr, rtype, hexdata, cs)).encode()
        out.append(newbody + term)
        touched_lines += 1

    appended = [(int(a['address'], 16), bytes.fromhex(a['bytes'])) for a in spec.get('appended', [])]
    if appended:
        out = add_appended(out, appended)
    missing = set(edits) - applied
    if missing:
        sys.exit('FATAL: %d spec byte(s) not found in any data record: %s'
                 % (len(missing), ', '.join('0x%08X' % a for a in sorted(missing))))

    blob_out = b''.join(out)
    open(out_path, 'wb').write(blob_out)
    print('profile %s: applied %d edits (%d bytes) across %d record line(s)%s'
          % (spec['profile'], len(spec['edits']), len(edits), touched_lines,
             ('; appended %d bytes behind the image end' % sum(len(b) for _, b in appended)) if appended else ''))
    print('  in  %s  sha256 %s' % (stock_path, got))
    print('  out %s  sha256 %s' % (out_path, hashlib.sha256(blob_out).hexdigest()))
    print('  size %d -> %d bytes (%s)'
          % (len(blob), len(blob_out), 'identical' if len(blob) == len(blob_out) else ('longer: appended code' if appended else 'CHANGED')))

if __name__ == '__main__':
    main()
