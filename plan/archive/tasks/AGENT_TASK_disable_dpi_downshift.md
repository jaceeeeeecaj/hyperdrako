# AGENT TASK (rev 2): disable PAW3950 DPI downshift in CRDRAKO KO-ONE firmware v01.09.02.05

You are working on firmware for the **user's own mouse**. The deliverable is a set of
**patched Intel HEX files proven correct offline**, plus the evidence. You never touch
hardware; the human flashes. A wrong firmware is the failure mode we cannot accept, so this
task is **fail-closed**: if any gate fails or anything is ambiguous, stop and report.

Rev 2 corrects rev 1: the firmware has **six** sensor scripts (not two), and four of them
write the downshift registers with register-reuse encodings that a naive pattern scan misses.

## 0. Hard rules

1. **Never run** `ko1_flash.py` commands that talk to a device (`info`, `flash`, `verify`,
   `dump`, `enter-bl`, `exit-bl`, `list`). Only `flash --dry-run` is allowed.
2. **Never invent an address, opcode or register.** Every claim must come from the binary
   (disassembly, byte diff, emulation) and be reproducible by script.
3. Prefer **in-place, same-size edits**. No code injection, no relocation, no size change.
   A code cave needs the human's explicit approval first.
4. `54H_mouse_Cpurad_App_v01.09.02.05.hex` is **read-only ground truth** (record its SHA-256).
   Write output to a new directory.
5. Everything is scripted: `apply_patch.py` (stock + spec -> patched hex) and an
   **independent** `verify_patch.py` (stock + patched + spec -> PASS/FAIL) that imports
   nothing from the applier.
6. **Non-goals.** Do not change the 6999 DPI selector, frame-rate registers (`0x0653`), the
   anti-jitter register (`0x066B`), button/macro/protocol code, vectors, or version bytes.
   Describe the selector in the report; do not alter it.
7. Treat `CRDRAKO_54H_mouse_firmware_arch_analysis_en.md` as **unverified hints** (it covers
   older builds v01.06/v01.07 in IDA; its `sub_E...` addresses do not match v1.9).

## 1. Inputs and environment

Inputs: stock hex, `ko1_flash.py` (use `load_hex()`, `write_hex_like()`, `sanity_check()`),
the XBAB article (`Investigating_and_fixing_PAW3950_DPI_downshifts...html`), and the older
architecture analysis above.
```
pip install capstone keystone-engine unicorn
```
Optional: Ghidra headless, radare2. `write_hex_like(template,out,lo,data)` re-emits a hex with
the template's exact record layout, so a patched file differs from stock only on edited records.

## 2. Facts (verified)

* Target: nRF54H20 **radio core**, ARMv8-M, **Thumb-2**, little endian. Raw image (no
  MCUboot/SUIT wrapper, no signature/CRC trailer found), base **0x0E067000**, 150,740 bytes,
  vector table at base (SP=0x23018780, Reset=0x0E07363D). NCS v3.1.0 / Zephyr 4.1.99.
* Stock hex: 3 type-04 records, 1 type-05 record, CRLF, uppercase, short records around 5
  gaps (`0x0E06779C-9F`, `0x0E085712-13`, `0x0E08586C-6F`, `0x0E08A69D-9F`, `0x0E08B870-73`;
  the flasher zero-fills them).
* Transport and tooling proven on hardware: dump read back byte-exact; stock re-flash verified
  and booted. The bootloader update protocol carries no signature or key.

### Sensor facts (XBAB article)
* 16-bit sensor registers: write the MSB ("page") to **0x7F**, then the value to the low byte.
* Downshift DPI is 16-bit, `DPI = (value+1)*50`: **X = 0x4E (MSB), 0x4F (LSB)**,
  **Y = 0x51 (MSB), 0x52 (LSB)**, page 0x00; `0x47 <- 0x01` latches.
* **Fix A** (article's documented fix): `0x02` to 0x4E and 0x51, `0x57` to 0x4F and 0x52
  (0x0257 -> 30000 DPI, the sensor max; KO-ONE `DPIMax` is 30000). Side effect: possible
  1-count cursor jitter at rest above ~7000 DPI.
* **Fix B** (article's alternative, side effects unknown): write `0x45` instead of `0x05` to
  register **0x0544** (page 0x05, reg 0x44).
* Context only: `0x0653` (0x02 = 20k fps, 0x03 = 12k fps), `0x066B <- 0x20`.

## 3. Leads from a preliminary decode (UNVERIFIED: re-derive everything)

The sensor init is **straight-line code**; each write is `movs r1,#value; movs r0,#reg;
bl 0x0E06BDB8` (the "write register" function; `0x0E06BE28` is a matching read). Some writes
reuse registers instead of constants (see encodings below). The startup table
(fn at 0x0E08335C, 174 writes) contains **no** downshift or 0x0544 writes.

### Six perf-script functions (each writes 0x0544 <- 0x05)
| Fn (start-end) | Writes | `0x0653` | Downshift cap written | Likely doc mode |
|---|---|---|---|---|
| B `0x0E083952-0x0E083C50` | 82 | 0x03 (12k) | 0x004F = 4000 DPI | 4A (>6999 DPI variant) |
| C `0x0E083C50-0x0E083F4E` | 82 | 0x02 (20k) | 0x0095 = 7500 DPI | 4B (<=6999 variant) |
| D `0x0E083F4E-0x0E084324` | 105 | 0x02 (20k) | 0x0095 = 7500 DPI | 5 (Competition; extra DPI preload + tail repeated twice) |
| copy1 `0x0E084324-0x0E08464C` | 84 | 0x03 | 0x004F = 4000 DPI | one of modes 1/2/3 |
| copy2 `0x0E08464C-0x0E084978` | 84 | 0x03 | 0x004F = 4000 DPI | one of modes 1/2/3 |
| copy3 `0x0E084978-0x0E084CAE` | 84 | 0x03 | 0x004F = 4000 DPI | one of modes 1/2/3 |

copy1-3 begin `push {r0,r1,r4,lr}; movs r4,#0` and read reg 0x40 first (the doc's read-modify-
write modes 1-3). The mode column is a hypothesis from content matches; prove or reject it.
The 6999 (`0x1B57`) threshold appears at `0x0E07C988` and `0x0E07CF98` (movw), consistent
with the doc's "mode 4 picks script by DPI" logic.

### Three encodings you must handle
* **P1** `movs r1,#imm` -> change the imm8 byte only (`xx 21`).
* **P2** `mov r1,r4` (bytes `21 46`, r4 = 0 set by `movs r4,#0` at function entry) supplies the
  zero for 0x4E and 0x51 in copy1-3 -> replace with `movs r1,#0x02` (`02 21`), same size.
* **P3** `movs r1,#0x4f; mov r0,r1; bl` writes 0x4F with value 0x4F (r1 serves as both
  register and value; bytes `4f 21 08 46`) -> `movs r1,#0x57; movs r0,#0x4f` (`57 21 4f 20`).
`movs` sets flags; the next instruction is another `movs` and the call clobbers APSR, so no
flag consumer exists; you must still prove it. r0/r1 are caller-saved and dead after the call.

### Prototype result (static symbolic decode of a throwaway copy; NOT a deliverable)
* **Profile B**: 6 edits, 6 bytes, write-log differences: exactly the six `0x0544` pairs.
* **Profile A**: 28 edits, 38 bytes, write-log differences: exactly 24 pairs
  (4 registers x 6 scripts, each to 0x02/0x57).
* **Profile AB**: 34 edits, 44 bytes. After each patch only the 1 computed write per
  copy-function (the `0x40` read-modify-write) remains unresolved, as before.

Edit sites (old -> new), value bytes only unless shown:

| Fn | Profile B (0x0544) | Profile A (4F, 4E, 52, 51) |
|---|---|---|
| B | `0E083974` 05->45 | `0E083BF4` 4F->57 and `0E083BF6` `08 46`->`4F 20` (P3); `0E083BFC` 00->02; `0E083C04` 4F->57; `0E083C0C` 00->02 |
| C | `0E083C72` 05->45 | `0E083EF2` 95->57; `0E083EFA` 00->02; `0E083F02` 95->57; `0E083F0A` 00->02 |
| D | `0E083F98` 05->45 | `0E084218` 95->57; `0E084220` 00->02; `0E084228` 95->57; `0E084230` 00->02 |
| copy1 | `0E084356` 05->45 | `0E0845D6` 4F->57 and `0E0845D8` `08 46`->`4F 20` (P3); `0E0845DE` `21 46`->`02 21` (P2); `0E0845E6` 4F->57; `0E0845EE` `21 46`->`02 21` (P2) |
| copy2 | `0E08467E` 05->45 | `0E0848FE`+`0E084900` (P3); `0E084906` (P2); `0E08490E` 4F->57; `0E084916` (P2) |
| copy3 | `0E0849AA` 05->45 | `0E084C2A`+`0E084C2C` (P3); `0E084C32` (P2); `0E084C3A` 4F->57; `0E084C42` (P2) |

### What the older analysis says (use as a checklist, not as truth)
Hyper / Competition / polling code select perf mode: Hyper off -> mode 2; Hyper on -> mode 4;
Competition on (with Hyper) -> mode 5; mode 4 chooses variant A when either axis DPI > 6999 and
B when both <= 6999, re-run after each DPI write (worker `case 2` -> `case 3`). The polling code
also feeds the choice. It reports no MCU-side smoothing/filtering between sensor decode and the
host report. Status: **six scripts, values and 6999 threshold match v1.9; the selection logic
and the "no software filtering" claim are unverified in v1.9.**

## 4. Work plan (do in order; save an artifact at each step)

1. **Disassemble.** Build `stock.bin` (contiguous, base 0x0E067000, gaps zero-filled; assert it
   equals `load_hex()`). Full Thumb disassembly with code/data separation; save
   `disasm/stock.asm`. Recover functions; name `0x0E06BDB8` (write reg) and `0x0E06BE28`
   (read reg) and decode their calling conventions.
2. **Re-derive the leads.** Reproduce the six-function table, every call site of
   `bl 0x0E06BDB8`, the page (0x7F) in effect and the (reg,val) at each site, resolving
   register-reuse by real dataflow, not pattern matching. Output `analysis/write_sites.csv`
   and classify every unresolved site.
3. **Selection logic.** Find the code that chooses a script (the worker, the perf-mode
   dispatcher, the two `0x1B57` sites). Produce `analysis/selection_logic.md`: for every
   (Hyper, Competition, polling code, DPI x/y) the script that runs and the downshift cap
   and fps it implies. Confirm or refute the doc's table. Also find **runtime writers** of
   0x4E-0x52, 0x0544, 0x7F that could undo a boot-time patch (DPI-change handlers etc.).
4. **Coverage analysis.** For every reachable state, state whether downshift is on and with
   which cap. Decide which profiles are sufficient.
5. **Integrity search.** Look for any firmware-side CRC/hash/length check over the image or
   flash. Report either way; if one exists, the patch must update it provably.
6. **Write `patch_spec.json`** per profile: `{address, expected_old_bytes, new_bytes, reason,
   instruction_before, instruction_after}`.
7. **Apply** with `apply_patch.py` using layout-preserving output. Produce
   `patched_B.hex` (6 edits), `patched_A.hex`, `patched_AB.hex`; never overwrite stock.

Profile intent: **B** is the smallest, uniform change but its effect is only the article's
anecdote; **A** is the article's documented fix but has more edits and mixed encodings;
**AB** is the belt-and-braces combination. Recommended hardware order: B, then A, then AB.

## 5. Verification gates (all must PASS per profile; record in `report.md`)

* **G1 byte diff**: only the bytes in the spec differ; same size and start address.
* **G2 instruction diff**: only the intended instructions change, nothing else; P1/P2/P3 edits
  match the encodings above; liveness/flag argument written out for P2 and P3.
* **G3 hex integrity**: valid checksums; type-04/05 and record boundaries identical to stock;
  text diff shows only edited lines; `ko1_flash.py flash <file> --dry-run` passes **without
  `--force`**; CRLF/uppercase preserved.
* **G4 emulation**: Unicorn (ARM, Thumb, M-class), image at 0x0E067000, RAM at 0x23000000.
  Hook `0x0E06BDB8` to log `(r0&0xFF, r1&0xFF)` and return (PC=LR); hook `0x0E06BE28` to store a
  deterministic byte through r1 and return. Run **each of the six functions in full** for stock
  and patched. Ordered write logs must be identical except the intended pairs (including all
  0x7F page selects). Expected differences: B 6, A 24, AB 30 (re-derive; do not trust).
* **G5 independent verification**: `verify_patch.py` re-checks G1-G3 and compares both logs;
  prints PASS. Record SHA-256 of every deliverable.
* **G6 canary**: `canary.hex` = stock with **one** byte changed in provably unreferenced
  padding (e.g. a gap byte; prove no instruction, literal pool or table covers it). It tests
  whether the bootloader rejects *any* modified image, independent of patch quality.

## 6. Deliverables (`out/`)

`report.md`, `patch_spec_{A,B,AB}.json`, `apply_patch.py`, `verify_patch.py`,
`patched_{B,A,AB}.hex`, `canary.hex`, `disasm/stock.asm`, `analysis/write_sites.csv`,
`analysis/selection_logic.md`, emulation logs, `SHA256SUMS`.

## 7. Stop conditions (report, do not proceed)

* A reachable state applies a downshift write that cannot be patched in place.
* A runtime path overwrites the patched registers.
* A self check (CRC/hash/signature) is found and cannot be updated provably.
* A lead in section 3 does not reproduce, or a gate fails.
* The six-script structure turns out to be wrong (e.g. a seventh script or an indirect call).

## 8. What the human will do afterwards (print this at the end)

1. Backup exists (`dump --like stock.hex`). Keep it.
2. Flash `canary.hex`; if it boots and `info` reads 1.9.2.5, the bootloader accepts modified
   images. If not, reflash stock.
3. Flash `patched_B.hex`, confirm `verify OK` and boot; run the test matrix below.
4. If downshift persists, flash `patched_A.hex`, then `patched_AB.hex`. Rollback = stock hex.

### Hardware test matrix (slope test, independent X/Y DPI available: `DPIXYEnable=1`)
Set X=2000, Y=30000, draw a slow physical 45-degree diagonal in Paint, then a fast one.
Slow slope = effective Y/X. Hypothesis for **stock**:

| Config | Cap | Slow slope | Fast slope |
|---|---|---|---|
| Hyper off | 4000 | ~2:1 | 15:1 |
| Hyper on, Competition off (Y>6999 selects script B) | 4000 | ~2:1 | 15:1 |
| Competition on | 7500 | ~3.75:1 | 15:1 |

A fixed build should show ~15:1 slow and fast in every row. Repeat at the lowest and highest
polling rate (the polling code feeds script selection). Also check rest jitter above ~7000 DPI
(expected side effect of Fix A). Report which rows do not match; the selection-logic table is
how the agent should interpret them.

## Appendix: encodings

* `movs rD,#imm8` (T1): bytes `imm8, 0x20|D`. `movs r1,#v` = `v 21`; `movs r0,#r` = `r 20`.
* `mov r1,r4` = `21 46`; `mov r0,r1` = `08 46`.
* `bl`: 32-bit pair; target = addr + 4 + signed offset. Consecutive BLs to one target differ by
  -4 in offset per 8-byte step.
* A patched value must fit in 8 bits (0x57, 0x02, 0x45 do).
