# Disabling PAW3950 DPI downshift — CRDRAKO KO-ONE v01.09.02.05 (radio core)

**Status: all six gates PASS for all three profiles. No stop condition triggered.**
`ko1_flash.py` arrived late in the work; §8 records the cross-checks run against it
once available, and the resolution of the FIDO-authenticator prompt seen during the
user's own first dry run.

No hardware was contacted. Nothing in this report is taken from the v1.06/v1.07
architecture analysis; that document was used only as a checklist. Every address,
opcode and register below is derived from the stock image and reproduced by script.

## 1. Ground truth

| Item | Value |
|---|---|
| Stock hex | `54H_mouse_Cpurad_App_v01.09.02.05.hex` |
| SHA-256 (hex) | `fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6` |
| SHA-256 (`stock.bin`, gaps zero-filled) | `b7196dca4c75aa9639e0f0b97f927ca47e6a86d20cfe216c1f5e0fe13a773c21` |

Every fact in the brief's §2 reproduces exactly: base `0x0E067000`, 150 740 bytes,
SP `0x23018780`, Reset `0x0E07363D`, 3 type-04 + 1 type-05 records, CRLF, uppercase,
and all five gaps at precisely the stated addresses.

## 2. What was found

* `0x0E06BDB8` = `write_reg(r0=reg, r1=value)`, `0x0E06BE28` = `read_reg(r0=reg, r1=*out)`,
  both proven from the SPI framing (`orn`/`and` with `#0x7f`). The brief's G4 hook spec
  matches the real code.
* **836 sensor write sites** (832 `bl` + 4 `b.w` tail calls), fully accounted for:
  792 in the seven straight-line scripts, 44 elsewhere.
* **No indirect calls**: no data word in the image equals `0x0E06BDB8`/`0x0E06BE28`
  (±Thumb bit), and no data word points at any script entry. The six-script structure
  is confirmed; there is no seventh script.
* All 34 edit addresses in the brief's §3 table **reproduce exactly** from independent
  dataflow, as do all six caps, both `0x1B57` sites, and the three encodings P1/P2/P3.
* The prototype's three results reproduce exactly: B = 6 edits / 6 bytes,
  A = 28 edits / 38 bytes, AB = 34 edits / 44 bytes.

### Deviations from the brief (reported, none patch-affecting)

1. **`startup` has 169 non-page-select writes, not 174** (189 calls, 20 of them `0x7F`
   page selects). The substantive claim — no downshift and no `0x0544` write in
   `startup` — is confirmed.
2. **The mode -> script mapping is the reverse of the hypothesis.** The brief suggested
   `copy1/2/3` were "one of modes 1/2/3"; the proven `tbb` table at `0x0E07D012`
   (`2A 27 24 03 10`) gives mode 1 -> `copy3`, mode 2 -> `copy2`, mode 3 -> `copy1`,
   mode 4 -> B or C, mode 5 -> D. Evidence: `copy1/2/3` differ only by writing reg
   `0x40` bits[1:0] = `00`/`01`/`10` respectively.
3. **The two 6999 sites have opposite polarity.** On a *DPI* change (worker cmd 2,
   `0x0E07CF98`), >6999 selects script **B** (cap 4000) — this is the behaviour the
   brief and the architecture document describe. On a *mode* change
   (`set_perf_mode`, `0x0E07C988`), >6999 selects script **C** (cap 7500). Which one
   is resident depends on which event happened last. Details, plus two further
   oddities (apparently inverted `active_variant` guards, and a second unexplained DPI
   shadow-variable pair), are in `analysis/selection_logic.md`.

None of these change the patch: all six scripts are patched, so every reachable
selection yields the same cap.

### No runtime writer, no self-check

* All 44 non-script write sites were resolved by **path-sensitive (disjunctive)**
  constant propagation (a set of states per program point, so no join can hide a
  value): 44/44 resolved, zero overflow, zero unknowns. **No code outside the six
  scripts writes `0x4E`, `0x51`, `0x52` on page 0, or register `0x44` on any page.**
  The only non-script `0x4F` writes are on **page `0x0D`** (values `0x80`/`0x82`,
  join `0x0E07D08C`) — a different bank, and exactly the trap a pattern scan falls into.
* **Integrity search: nothing found.** No CRC32/CRC32C polynomial or table, no SHA-1/
  SHA-256/SHA-512/MD5/BLAKE2 constants, no MCUboot or SUIT magic, no image-size or
  image-end constant, no "crc"/"sha"/"signature"/"verify" strings. The single
  reference to the image base (`0x0E073884`) is **vector-table relocation**
  (`memcpy` to RAM, then `SCB->VTOR = ...`), not a self-check. Nothing needs updating.

## 3. The three profiles

| Profile | Edits | Bytes | Effect | Expected write-log diffs |
|---|---|---|---|---|
| **B** | 6 | 6 | `0x0544 <- 0x45` instead of `0x05`, in all six scripts | 6 |
| **A** | 28 | 38 | downshift cap -> `0x0257` (30000 DPI) in all six scripts | 24 |
| **AB** | 34 | 44 | both | 30 |

Profile A writes `0x02` to `0x4E`/`0x51` and `0x57` to `0x4F`/`0x52`:
`0x0257` = 599, and `(599+1) x 50 = 30000` DPI, the sensor maximum.

### Encoding-correctness arguments (G2)

All edits are same-size and in place; no relocation, no code cave, no size change.
Premises verified by script: the six scripts contain **no IT block and no conditional
branch at all**, and `r4` is written only by the entry `movs r4,#0` (and restored by
`pop {r4,pc}`).

* **P1** (`movs r1,#imm` -> `movs r1,#imm'`, 14 sites): only the imm8 byte changes.
  `movs` updates N/Z, so e.g. `#0`->`#2` changes Z — but the *next* instruction is
  always `movs r0,#<non-zero reg>`, which re-sets N=0/Z=0 regardless. The APSR state
  entering the call is therefore identical, and no conditional instruction exists
  in between.
* **P2** (`mov r1,r4` -> `movs r1,#0x02`, 6 sites): `r4 = 0` from the function entry
  supplied the zero. The replacement writes only r1, so **r4 stays 0** and the tail
  page-restore `mov r1,r4; movs r0,#0x7f` still selects page 0 — confirmed by the
  emulated log, whose final page select is unchanged. `mov r1,r4` does not set flags
  and `movs r1,#2` does; as with P1 the following `movs r0,#…` overwrites N/Z before
  the call.
* **P3** (`movs r1,#0x4f; mov r0,r1` -> `movs r1,#0x57; movs r0,#0x4f`, 4x2 sites):
  r1 served as *both* the register number and the value, so changing it alone would
  change the target register; the `mov r0,r1` is therefore replaced by an explicit
  `movs r0,#0x4f` of the same 2-byte size. Flags are in fact **identical** here:
  stock ends with `mov r0,r1` (no flag write) after `movs r1,#0x4f` (N=0,Z=0);
  patched ends with `movs r0,#0x4f` (N=0,Z=0).
* r0/r1 are caller-saved and are the arguments of the immediately following call;
  both are re-initialised before any later use.

## 4. Gate results

| Gate | B | A | AB | canary |
|---|---|---|---|---|
| G1 byte diff (only spec bytes, same size/start, gaps unchanged) | PASS | PASS | PASS | PASS |
| G2 instruction diff (2418 insns compared; only intended, boundaries stable) | PASS | PASS | PASS | PASS |
| G3 hex integrity (checksums, layout, type-04/05, CRLF, uppercase, line diff, `--dry-run`) | PASS | PASS | PASS | PASS |
| G4 emulation (ordered write logs) | 6 diffs | 24 diffs | 30 diffs | 0 diffs |
| G5 independent `verify_patch.py` | PASS | PASS | PASS | PASS |
| G6 canary | — | — | — | PASS |

G3 detail: every record parses with a valid checksum, the record layout
(count/address/type of all 9437 records) is **identical** to stock, the type-04/05
records are identical, CRLF and uppercase are preserved, the file size is unchanged,
and the text diff touches only the lines carrying patched bytes (6 / 15 / 21 / 1
lines). `ko1_flash.py flash <file> --dry-run` returns exit 0 for all four files
**without `--force`**, and `sanity_check()` passes on each (base `0x0E067000`,
SP `0x23018780` in RAM, Reset `0x0E07363D` Thumb and in range, size under 1 MiB).

G4 detail: the write log has **identical length and ordering** for stock and patched in
every case, so all page selects are preserved; every difference is a value-only change
at the intended `(page, reg)`. Emulated per-script write counts (95/95/122/97/97/97)
independently match the static analysis.

G6 detail: the canary flips one byte at **`0x0E06806F`** (`0x00 -> 0x46`), inside the
4-byte alignment padding `0x0E06806C-0x0E06806F` between a function ending in an
unconditional branch at `0x0E06806A` and the next function prologue at `0x0E068070`
(called from three sites). Proven by script: no pc-relative literal load in the image
covers it, no branch/call target lands in it, no data word points into it, no `tbb`/`tbh`
table covers it, and it is unreachable by fall-through. Even under the impossible
assumption of execution the halfword goes from `movs r0,r0` to `mov r0,r0`. Its
emulated write logs are byte-identical to stock.

## 5. Recommendation

Flash order **B -> A -> AB**, as the brief suggests. B is the smallest change (6 bytes,
one uniform edit) but its effect rests only on the article's anecdote. A is the
article's documented fix and is the one with a mechanism that matches what the
disassembly shows. Expect the documented side effect of A: possible 1-count cursor
jitter at rest above ~7000 DPI. Rollback is always the stock hex.

## 6. Non-goals — confirmed untouched

The 6999 DPI selector (described in `analysis/selection_logic.md`, §4, not altered),
the frame-rate register `0x0653`, the anti-jitter register `0x066B`, button/macro/
protocol code, the vector table and the version bytes are all byte-identical to stock
in every profile — this follows from G1, which proves the *only* differing bytes are
the spec bytes.

## 7. Deliverables

`report.md`, `patch_spec_{A,B,AB,CANARY}.json`, `apply_patch.py`, `verify_patch.py`,
`emulate.py`, `patched_{B,A,AB}.hex`, `canary.hex`, `disasm/stock.asm`,
`analysis/write_sites.csv` (836 rows; 833 exact, 3 the known reg-0x40 read-modify-writes),
`analysis/selection_logic.md`, `emu/writelog_{stock,B,A,AB}.txt`,
`emu/g2_instruction_diff.txt`, `SHA256SUMS`.

Reproduce with:

```
python3 apply_patch.py  <stock.hex> patch_spec_B.json patched_B.hex
python3 verify_patch.py <stock.hex> patched_B.hex patch_spec_B.json     # prints PASS
```

## 8. The flasher, and the FIDO prompt

`ko1_flash.py` was absent for most of this work, so `apply_patch.py` and
`verify_patch.py` each contain their own independent Intel-HEX implementation. Once
the file became available, four cross-checks were run against the real thing:

1. **Loader agreement.** `ko1_flash.load_hex()` and the loader used for the analysis
   return the same base (`0x0E067000`) and byte-identical 150 740-byte images for the
   stock file and all four outputs.
2. **Writer agreement.** Re-emitting each output through the real
   `ko1_flash.write_hex_like(stock, …)` produces a file **byte-identical** to the one
   `apply_patch.py` produced (424 147 bytes each). The layout-preservation requirement
   is therefore met by the project's own definition, not merely by mine.
3. **`sanity_check()` passes without `--force`** for stock and all four outputs.
4. **Packet-level diff** via the real `build_program_packets()`: stock is 4711 packets
   (last carries 20 bytes). Differing packets — B 6, A 12, AB 18, canary 1 — and every
   differing packet lies inside the six sensor scripts (`0x0E0839xx`-`0x0E084Cxx`),
   except the canary's single packet at `0x0E068060`, which is the one containing
   `0x0E06806F`.

`flash --dry-run` returns exit 0 for `patched_B.hex`, `patched_A.hex`,
`patched_AB.hex` and `canary.hex`, with no warnings and no `--force`.

### The FIDO-authenticator prompt did not come from this tool

The user's first dry run printed `Please touch the FIDO authenticator.`, which
appeared to contradict the brief's "the bootloader update protocol carries no
signature or key". It does not. Audit of `ko1_flash.py`:

* Imports are `argparse, fcntl, glob, os, sys, time` (plus a local `struct`). Nothing
  else.
* Zero occurrences of `fido`, `webauthn`, `ctap`, `u2f`, `touch`, `authenticat`,
  `sign`, `hmac`, `crypto`, `secret`, `token`, `password`, `socket`, `urllib`,
  `requests`, `http`, `subprocess`, `exec` or `eval`.
* The only two `input()` calls are the "Enter bootloader now?" and "ERASE and reflash?"
  confirmations, both on the real-flash path.
* `cmd_flash()` returns at the `--dry-run` branch **before** `ensure_bootloader()` —
  the dry-run path never opens a device node at all.
* Re-running the same four dry-runs here produced **no FIDO prompt**.

The prompt therefore originated elsewhere in the operator's environment (a `sudo`
configured with `pam_u2f`, a shell wrapper, an agent, or similar), not from the
flashing protocol. The brief's claim stands, and it is independently corroborated by
the protocol itself: payload bytes 11..63 are obfuscated with a **static XOR 0x55**
(`build_program_packets`, `read32`) over a plaintext header carrying only
target/length/class/command/length/address. There is no key material, no signature
field, and no nonce anywhere in the packet format.

One caveat worth repeating from the tool's own docstring: *"Untested against real
hardware by its author."* The brief records that transport and tooling were
nonetheless proven on this device (byte-exact dump, stock re-flash verified and
booted), which supersedes that warning for this particular mouse.

## 9. What to do next (hardware)

1. A backup must exist (`dump --like stock.hex`). Keep it.
2. Flash `canary.hex`. If it boots and `info` reads 1.9.2.5, the bootloader accepts
   modified images. If it does not boot, reflash stock — and the whole approach is
   dead regardless of patch quality.
3. Flash `patched_B.hex`, confirm `verify OK` and that it boots, then run the test
   matrix below.
4. If downshift persists, flash `patched_A.hex`, then `patched_AB.hex`.
   Rollback = the stock hex.

### Hardware test matrix (`DPIXYEnable=1`, X=2000, Y=30000)

Draw a slow physical 45-degree diagonal in Paint, then a fast one. Slow slope =
effective Y/X.

| Config | Script (stock) | Cap | Slow slope | Fast slope |
|---|---|---|---|---|
| Hyper off | copy2 (mode 2) | 4000 | ~2:1 | 15:1 |
| Hyper on, Competition off (Y>6999) | B via mode 4 | 4000 | ~2:1 | 15:1 |
| Competition on | D (mode 5) | 7500 | ~3.75:1 | 15:1 |

A fixed build should show ~15:1 slow **and** fast in every row. Repeat at the lowest
and highest polling rate. Also check rest jitter above ~7000 DPI (the expected side
effect of Fix A).

Interpretation note, from §2 deviation 3: if a row does not match, the likely cause is
the mode-change path selecting the *other* variant. Toggling the DPI (rather than the
mode) last forces the DPI-change path, which is the polarity the matrix assumes.
