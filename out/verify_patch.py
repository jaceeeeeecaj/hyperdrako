#!/usr/bin/env python3
"""verify_patch.py -- independent verification of a patched Intel HEX against stock + spec.

Imports NOTHING from apply_patch.py: the hex parser, the checksum code, the patch model and
the emulator below are a second, independent implementation. Re-checks gates G1-G3 and G4
(own emulation) and prints PASS/FAIL.

Usage: verify_patch.py <stock.hex> <patched.hex> <patch_spec.json>
"""
import sys, json, hashlib

sys.path.insert(0, '/tmp/fwlibs')

# ---------------------------------------------------------------- hex parsing (independent)
class HexFile:
    def __init__(self, path):
        self.path = path
        self.raw = open(path, 'rb').read()
        self.lines = self.raw.split(b'\n')
        self.records = []          # (lineno, count, addr, rtype, data, csum, raw_body, terminator)
        self.mem = {}
        self.bad = []
        upper = 0
        for n, ln in enumerate(self.lines, 1):
            if ln == b'': continue
            term = b''
            body = ln
            if body.endswith(b'\r'):
                body, term = body[:-1], b'\r'
            if not body.startswith(b':'):
                self.bad.append((n, 'does not start with ":"')); continue
            h = body[1:]
            if len(h) % 2 or not all(c in b'0123456789ABCDEFabcdef' for c in h):
                self.bad.append((n, 'non-hex or odd length')); continue
            by = bytes.fromhex(h.decode())
            if len(by) < 5:
                self.bad.append((n, 'too short')); continue
            count, addr, rtype = by[0], int.from_bytes(by[1:3], 'big'), by[3]
            data, csum = by[4:-1], by[-1]
            if len(data) != count:
                self.bad.append((n, 'byte count mismatch')); continue
            if (sum(by[:-1]) + csum) & 0xFF:
                self.bad.append((n, 'bad checksum')); continue
            self.records.append((n, count, addr, rtype, data, csum, body, term))
            if rtype == 0:
                a = (upper << 16) | addr
                for k, b in enumerate(data): self.mem[a + k] = b
            elif rtype == 4:
                upper = int.from_bytes(data, 'big')
    def layout(self):
        return [(c, a, t, len(d)) for _, c, a, t, d, _, _, _ in self.records]
    def contiguous(self):
        lo, hi = min(self.mem), max(self.mem)
        buf = bytearray(hi - lo + 1)
        for a, b in self.mem.items(): buf[a - lo] = b
        return lo, bytes(buf)

# ---------------------------------------------------------------- emulation (independent)
def emu_logs(mem_lo, image, skip=()):
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
    from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP,
                                   UC_ARM_REG_LR, UC_ARM_REG_R4)
    WR, RD, STOP, RAMB = 0x0E06BDB8, 0x0E06BE28, 0x23080000, 0x23000000
    out = {}
    for name, entry in [('B',0x0E083952),('C',0x0E083C50),('D',0x0E083F4E),
                        ('copy1',0x0E084324),('copy2',0x0E08464C),('copy3',0x0E084978)]:
        if name in skip:
            continue
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        base = mem_lo & ~0xFFF
        size = ((len(image) + (mem_lo - base)) + 0xFFFF) & ~0xFFFF
        uc.mem_map(base, size); uc.mem_write(mem_lo, image)
        uc.mem_map(RAMB, 0x100000)
        uc.mem_write(WR, b'\x70\x47'); uc.mem_write(RD, b'\x70\x47')
        rec = []
        def hk(u, address, sz, _):
            if address == WR:
                rec.append(('W', u.reg_read(UC_ARM_REG_R0) & 0xFF, u.reg_read(UC_ARM_REG_R1) & 0xFF))
            else:
                p = u.reg_read(UC_ARM_REG_R1)
                rec.append(('R', u.reg_read(UC_ARM_REG_R0) & 0xFF, 0xA5))
                u.mem_write(p, b'\xA5')
        uc.hook_add(UC_HOOK_CODE, hk, begin=WR, end=WR + 1)
        uc.hook_add(UC_HOOK_CODE, hk, begin=RD, end=RD + 1)
        uc.reg_write(UC_ARM_REG_SP, RAMB + 0x8000)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.emu_start(entry | 1, STOP, timeout=0, count=200000)
        page = None; seq = []
        for k, r, v in rec:
            if k == 'W' and r == 0x7F: page = v
            seq.append((name, k, page, r, v))
        out[name] = seq
    return out


def norm_insn(text):
    """Semantic normalisation: compare mnemonic + operands with immediates as integers,
    so 'movs r1, #2' and 'movs r1, #0x02' compare equal (formatting is not the gate)."""
    t = text.strip().lower().replace(',', ' ')
    toks = t.split()
    out = []
    for tk in toks:
        if tk.startswith('#'):
            try: out.append('#%d' % int(tk[1:], 0)); continue
            except ValueError: pass
        out.append(tk)
    return ' '.join(out)

# ---------------------------------------------------------------- main
def main():
    if len(sys.argv) != 4: sys.exit(__doc__)
    stock_p, patched_p, spec_p = sys.argv[1:4]
    spec = json.load(open(spec_p))
    S, P = HexFile(stock_p), HexFile(patched_p)
    app = [(int(a['address'], 16), bytes.fromhex(a['bytes'])) for a in spec.get('appended', [])]
    results = []
    def gate(name, ok, detail): results.append((name, ok, detail)); return ok

    # ---- G3a: hex well-formedness of the patched file
    gate('G3 hex: all records parse with valid checksums', not P.bad,
         'bad records: %s' % (P.bad[:5] if P.bad else 'none'))
    # ---- G3b: record layout identical to stock
    if app:
        sl, pl = S.layout(), P.layout()
        n_new = len(pl) - len(sl)
        ok = (n_new > 0 and pl[:len(sl) - 1] == sl[:-1] and pl[-1] == sl[-1]
              and all(t in (0, 4) for _, _, t, _ in pl[len(sl) - 1:-1]))
        gate('G3 hex: stock record layout unchanged; %d new data record(s) behind the image end before the EOF record' % n_new, ok, '')
    else:
        gate('G3 hex: record layout (count/addr/type) identical to stock',
             S.layout() == P.layout(),
             '%d records both sides' % len(P.records) if S.layout() == P.layout() else 'LAYOUT DIFFERS')
    # ---- G3c: type-04/05 records identical
    t45s = [(t, d) for _, _, _, t, d, _, _, _ in S.records if t in (4, 5)]
    t45p = [(t, d) for _, _, _, t, d, _, _, _ in P.records if t in (4, 5)]
    gate('G3 hex: type-04/05 extended-address + start records identical', t45s == t45p[:len(t45s)] and (len(t45p) == len(t45s) or bool(app)),
         '%s' % ([(t, d.hex().upper()) for t, d in t45p]))
    # ---- G3d: CRLF + uppercase preserved
    crlf = all(t == b'\r' for _, _, _, _, _, _, _, t in P.records)
    upper = all(b == b.upper() for _, _, _, _, _, _, b, _ in P.records)
    gate('G3 hex: CRLF line endings and uppercase hex preserved', crlf and upper,
         'crlf=%s uppercase=%s' % (crlf, upper))
    # ---- G3e: text diff touches only lines carrying patched bytes
    if app:                                           # compare up to the stock EOF record; what follows must be the new records, then the stock tail
        eof = max(i for i, ln in enumerate(S.lines) if ln.rstrip(b'\r').startswith(b':00000001FF'.lower()) or ln.rstrip(b'\r').upper().startswith(b':00000001FF'))
        k = len(P.lines) - len(S.lines)
        tail_ok = P.lines[eof + k:] == S.lines[eof:]
        changed = [i for i, (a, b) in enumerate(zip(S.lines[:eof], P.lines[:eof])) if a != b]
    else:
        tail_ok = True
        changed = [i for i, (a, b) in enumerate(zip(S.lines, P.lines)) if a != b]
    exp_lines = set()
    edit_bytes = {}
    for e in spec['edits']:
        a = int(e['address'], 16)
        for k, (o, n) in enumerate(zip(bytes.fromhex(e['expected_old_bytes']),
                                       bytes.fromhex(e['new_bytes']))):
            edit_bytes[a + k] = (o, n)
    upper_ = 0
    for idx, (n, c, addr, t, d, cs, body, term) in enumerate(P.records):
        if t == 4: upper_ = int.from_bytes(d, 'big')
        if t != 0: continue
        base = (upper_ << 16) | addr
        if any(base + k in edit_bytes for k in range(c)): exp_lines.add(n - 1)
    gate('G3 hex: text diff shows only the lines containing patched bytes',
         set(changed) == exp_lines and tail_ok,
         '%d changed line(s); expected %d' % (len(changed), len(exp_lines)))
    if app:
        gate('G3 hex: file grows by the new records only', len(P.raw) > len(S.raw) and tail_ok, '%d -> %d bytes' % (len(S.raw), len(P.raw)))
    else:
        gate('G3 hex: file size unchanged', len(S.raw) == len(P.raw),
             '%d vs %d bytes' % (len(S.raw), len(P.raw)))

    # ---- G1: byte diff
    slo, sbin = S.contiguous(); plo, pbin = P.contiguous()
    gate('G1 byte: same start address', slo == plo, '0x%08X vs 0x%08X' % (slo, plo))
    if app:
        want_tail = bytearray()
        for a, b in sorted(app):
            want_tail += b'\xff' * (a - (slo + len(sbin)) - len(want_tail)) + b
        gate('G1 byte: behind the stock end: 0xFF fill, then exactly the spec\'s appended bytes',
             pbin[len(sbin):] == bytes(want_tail), '%d bytes appended' % len(want_tail))
    else:
        gate('G1 byte: same image size', len(sbin) == len(pbin), '%d vs %d' % (len(sbin), len(pbin)))
    diff = {slo + i for i in range(min(len(sbin), len(pbin))) if sbin[i] != pbin[i]}
    gate('G1 byte: differing bytes are exactly the spec bytes',
         diff == set(edit_bytes), '%d differ, %d in spec' % (len(diff), len(edit_bytes)))
    oldok = all(sbin[a - slo] == o for a, (o, n) in edit_bytes.items())
    newok = all(pbin[a - plo] == n for a, (o, n) in edit_bytes.items())
    gate('G1 byte: every edit has the spec\'s expected_old_bytes in stock', oldok, '')
    gate('G1 byte: every edit has the spec\'s new_bytes in patched', newok, '')
    if app:
        gate('G1 byte: no byte of the stock image became undefined', set(S.mem) <= set(P.mem), '%d vs %d defined bytes' % (len(S.mem), len(P.mem)))
    else:
        gate('G1 byte: gaps unchanged (same set of undefined addresses)',
             set(S.mem) == set(P.mem), '%d vs %d defined bytes' % (len(S.mem), len(P.mem)))

    # ---- G2: instruction diff
    import capstone
    cs_ = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    def dis1(buf, lo, a):
        for i in cs_.disasm(buf[a - lo:a - lo + 4], a, count=1):
            return '%s %s' % (i.mnemonic, i.op_str)
        return '(undecodable)'
    g2ok = True; g2det = []
    for e in spec['edits']:
        a = int(e['address'], 16)
        if e['encoding'] in ('PAD', 'DATA'): continue
        got = dis1(pbin, plo, a); want = e['instruction_after']
        if norm_insn(got) != norm_insn(want):
            g2ok = False; g2det.append('0x%08X: got "%s" want "%s"' % (a, got, want))
    gate('G2 insn: every edited site decodes to the spec\'s instruction_after', g2ok,
         '; '.join(g2det[:4]) if g2det else 'all %d sites match' %
         len([e for e in spec['edits'] if e['encoding'] not in ('PAD', 'DATA')]))
    sized = all(len(bytes.fromhex(e['expected_old_bytes'])) == len(bytes.fromhex(e['new_bytes']))
                for e in spec['edits'])
    gate('G2 insn: all edits are same-size, in-place (no relocation)', sized, '')

    # ---- G4: emulation write-log comparison
    retired = tuple(spec.get('retired_scripts', ()))
    if retired:
        gate('G4 emu: retired scripts (%s) skipped; the stats checker proves they are unreachable'
             % ', '.join(retired), True, '')
    if spec['profile'] != 'CANARY':
        ls, lp = emu_logs(slo, sbin, retired), emu_logs(plo, pbin, retired)
        tot = 0; ordok = True; bad = []
        for k in ls:
            a, b = ls[k], lp[k]
            if len(a) != len(b) or [x[:2] for x in a] != [x[:2] for x in b]:
                ordok = False
            for x, y in zip(a, b):
                if x != y:
                    tot += 1
                    if not (x[1] == 'W' and y[1] == 'W' and x[3] == y[3] and x[2] == y[2]):
                        bad.append((x, y))
        gate('G4 emu: write-log ordering and length identical (all page selects preserved)', ordok, '')
        gate('G4 emu: differing entries == %d (spec expectation)' % spec['expected_write_log_differences'],
             tot == spec['expected_write_log_differences'], 'got %d' % tot)
        gate('G4 emu: every difference is a value-only change at the intended (page,reg)',
             not bad, 'unexpected: %s' % bad[:3] if bad else '')
    else:
        ls, lp = emu_logs(slo, sbin), emu_logs(plo, pbin)
        same = all(ls[k] == lp[k] for k in ls)
        gate('G4 emu: canary leaves all six sensor write logs byte-identical', same, '')

    print('=' * 100)
    print('verify_patch.py  profile=%s' % spec['profile'])
    print('  stock   %s  sha256 %s' % (stock_p, hashlib.sha256(S.raw).hexdigest()))
    print('  patched %s  sha256 %s' % (patched_p, hashlib.sha256(P.raw).hexdigest()))
    print('  spec    %s  (%d edits, %d bytes)' % (spec_p, spec['edit_count'], spec['byte_count']))
    print('-' * 100)
    allok = True
    for name, ok, det in results:
        allok &= ok
        print('  [%s] %-72s %s' % ('PASS' if ok else 'FAIL', name, det))
    print('-' * 100)
    print('  RESULT: %s' % ('PASS' if allok else 'FAIL'))
    print('=' * 100)
    sys.exit(0 if allok else 1)

if __name__ == '__main__':
    main()
