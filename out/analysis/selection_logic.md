# Sensor performance-script selection logic — v01.09.02.05 (radio core)

All addresses re-derived from the stock image. Nothing here is taken from the
v1.06/v1.07 architecture analysis; that document is used only as a checklist.

## 1. Primitives

| Symbol | Address | Signature | Proof |
|---|---|---|---|
| `sensor_write_reg` | `0x0E06BDB8` | `(r0 = reg, r1 = value) -> r0 = ok` | `orn r4,r4,#0x7f` sets the SPI write bit, `strb reg|0x80` then `strb value`, 2-byte transfer |
| `sensor_read_reg` | `0x0E06BE28` | `(r0 = reg, r1 = *out) -> r0 = ok` | `and r4,r4,#0x7f` clears the write bit, 1-byte transfer, result stored through r1 (`strb r3,[r6]`) |

16-bit sensor registers are addressed as (page, reg): the page is written to `0x7F`
first. This matches the XBAB article.

**There are no indirect calls to either primitive.** No data word anywhere in the image
equals `0x0E06BDB8`/`0x0E06BE28` (±Thumb bit), so the 836 direct call sites
(832 `bl` + 4 `b.w` tail calls) are the complete set of sensor accesses.

## 2. The seven straight-line scripts

Each disassembles with 100% linear coverage and contains no conditional branch.

| Script | Range | writes (excl. page selects) | `0x0653` fps | downshift cap | `0x0544` |
|---|---|---|---|---|---|
| `startup` | `0x0E08335C-0x0E083952` | 169 | `0x03` (12k) | **none** | **none** |
| `B`  | `0x0E083952-0x0E083C50` | 82  | `0x03` (12k) | `0x004F` = 4000 DPI | `0x05` |
| `C`  | `0x0E083C50-0x0E083F4E` | 82  | `0x02` (20k) | `0x0095` = 7500 DPI | `0x05` |
| `D`  | `0x0E083F4E-0x0E084324` | 105 | `0x02` (20k) | `0x0095` = 7500 DPI | `0x05` |
| `copy1` | `0x0E084324-0x0E08464C` | 84 | `0x03` (12k) | `0x004F` = 4000 DPI | `0x05` |
| `copy2` | `0x0E08464C-0x0E084978` | 84 | `0x03` (12k) | `0x004F` = 4000 DPI | `0x05` |
| `copy3` | `0x0E084978-0x0E084CA4` | 84 | `0x03` (12k) | `0x004F` = 4000 DPI | `0x05` |

Deviation from the brief: `startup` has **169** non-page-select writes, not 174
(189 calls total, of which 20 are `0x7F` page selects). The substantive claim —
that `startup` writes neither a downshift register nor `0x0544` — is **confirmed**.

`copy1/2/3` differ from each other only in a read-modify-write of **page 0 register
`0x40` bits[1:0]**, performed at the end of each:

| Script | Operation | resulting bits[1:0] |
|---|---|---|
| `copy1` | `and r1,r1,#0xFC` | `00` |
| `copy2` | `bic r1,r1,#3` + `orr r1,r1,#1` | `01` |
| `copy3` | `bic r1,r1,#3` + `orr r1,r1,#2` | `10` |

This is the only value in the six scripts that cannot be resolved statically (it
depends on the byte read back from the sensor); it is the single "computed write"
per copy function and it is **not** a downshift write.

## 3. The worker and its command dispatch

The sensor worker thread is at **`0x0E07CEAC`**. Its command dispatch is
`tbh [pc, r3, lsl #1]` at `0x0E07CEFA`, table at `0x0E07CEFE`, 11 entries
(`cmd = [sp+4]`, index = cmd-1):

| cmd | target | meaning |
|---|---|---|
| 1 | `0x0E07D1E4` | re-init trigger |
| **2** | `0x0E07CF3A` | **DPI change** |
| **3** | `0x0E07D006` | **performance-script dispatch** |
| 4-9, 11 | `0x0E07D06C` … | polling rate, LOD, angle snap, ripple control, reg-0x40 RMW, etc. |
| 10 | `0x0E07D1FE` | calls `sensor_reinit` (`0x0E07CE1C`) |

This confirms the architecture document's "worker `case 2` -> `case 3`" claim.

### cmd 3 — which script runs (`0x0E07D006`)

`tbb [pc, r3]` at `0x0E07D00E`, table at `0x0E07D012` = `2A 27 24 03 10`,
`r3 = mode-1`, range checked `cmp r3,#4 / bhi`:

| perf mode | target | script | cap | fps |
|---|---|---|---|---|
| 1 | `0x0E07D066` | **copy3** (reg 0x40 bits `10`) | 4000 | 12k |
| 2 | `0x0E07D060` | **copy2** (reg 0x40 bits `01`) | 4000 | 12k |
| 3 | `0x0E07D05A` | **copy1** (reg 0x40 bits `00`) | 4000 | 12k |
| 4 | `0x0E07D018` | **B or C**, by variant (below) | 4000 / 7500 | 12k / 20k |
| 5 | `0x0E07D032` | **D** | 7500 | 20k |

**This refutes the brief's hypothesis** that `copy1/copy2/copy3` are modes 1/2/3 in
that order. The mapping is reversed: mode 1 -> `copy3`, mode 2 -> `copy2`,
mode 3 -> `copy1`. (The brief asked for this to be proven or rejected.)

Mode 4 then selects on `variant = [sp+0xc]` at `0x0E07D018`:
`variant == 1` -> **script B**; `variant == 2` -> **script C**; anything else -> no script.
After the call, `active_variant` (`0x2300BD2A`) is set to the variant, or to 3 after D.

## 4. The 6999 (`0x1B57`) threshold — two sites, opposite polarity

Both `movw #0x1b57` sites predicted by the brief exist, and only those two:
`0x0E07C988` and `0x0E07CF98`.

### Site A — `set_perf_mode` (`0x0E07C970`), runs when the *mode* changes

```
perf_mode (0x2300BD2B) = r0
if r0 != 4: variant = 0            (no B/C script runs)
else: if  dpi_a(0x2300A94A) > 6999 -> variant = 2   -> script C   (cap 7500)
      elif dpi_b(0x2300A948) > 6999 -> variant = 2   -> script C   (cap 7500)
      else                          -> variant = 1   -> script B   (cap 4000)
```

### Site B — worker cmd 2, DPI change (`0x0E07CF3A`), runs when the *DPI* changes

First it writes the resolution itself (this is the DPI selector; left untouched):
`0x48/0x49 = (dpi_x/50)-1`, `0x4A/0x4B = (dpi_y/50)-1`, latch `0x47 <- 1`
(`udiv` by 50 then `subs #1` is exactly the inverse of `DPI = (v+1)*50`).
Then, only if `perf_mode == 4`:

```
if dpi_x(0x2300A96E) > 6999 or dpi_y(0x2300A96C) > 6999:
        if active_variant == 2: do nothing
        else: variant = 1  -> script B   (cap 4000)
else:
        if active_variant == 1: do nothing
        else: variant = 2  -> script C   (cap 7500)
```

**The two paths disagree.** On a DPI change, >6999 selects **B** (cap 4000); on a
mode change, >6999 selects **C** (cap 7500). The brief's and the architecture
document's table (">6999 -> variant A -> script B") is therefore correct **only for
the DPI-change path**. Which script is actually resident depends on whether the last
event was a DPI change or a mode change.

Two further observations, reported rather than relied upon:

* The `active_variant` guards in the cmd-2 path look inverted (the branch that is
  about to select variant 2 skips when `active_variant == 1`, and vice versa). The
  consequence is that a DPI change can leave the *previous* script resident.
* `set_perf_mode` reads `0x2300A94A` / `0x2300A948`, a **different** pair of DPI
  shadow variables from the `0x2300A96E` / `0x2300A96C` pair used by the DPI-change
  path. No literal anywhere in this image writes `0x2300A948/4A`; if they are written
  at all it is through a struct base pointer that static analysis here cannot resolve.
  If they are in fact zero at runtime, `set_perf_mode` always selects script B.

**Patch consequence:** this ambiguity does not affect the fix. Both B and C — and all
of copy1/2/3 and D — are patched, so every reachable selection yields the same cap.

## 5. Init ordering

`sensor_reinit` (`0x0E07CE1C`, reached from worker cmd 10) does, in order:
probe (`0x0E07CB1C`, which calls `startup`), set `sensor_ready`, **set DPI**
(`set_dpi 0x0E07C934` -> enqueues cmd 2), six config setters (polling rate, LOD, …),
and finally **set perf mode** (`set_perf_mode` -> enqueues cmd 3).

## 6. Runtime writers — can anything undo a boot-time patch?

All 44 sensor write sites outside the seven scripts were resolved by a
**path-sensitive (disjunctive) constant propagation** that keeps a set of states per
program point, so no control-flow join can hide a value. Result: 44/44 resolved,
zero state-set overflow, zero unknown registers.

Registers written outside the scripts:
`0x22, 0x3A, 0x3B, 0x40, 0x47, 0x48, 0x49, 0x4A, 0x4B, 0x55, 0x56, 0x5B, 0x68, 0x6C,
0x77, 0x78, 0x79, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F`.

* **No write to `0x4E`, `0x51` or `0x52` exists anywhere outside the six scripts.**
* The only `0x4F` writes outside the scripts are at the join `0x0E07D08C`, reached
  from `0x0E07D10E`/`0x0E07D114` with values `0x82`/`0x80` — and the page in effect
  there is **`0x0D`** (set by `0x7F <- 0x0D` at `0x0E07D106`), not page 0. Page 0 is
  restored immediately afterwards. This is a different register bank and is exactly
  the kind of site a naive pattern scan would misreport.
* **No write to register `0x44` exists anywhere outside the six scripts**, on any page.

**Conclusion: no runtime path overwrites the patched registers.** The stop condition
"a runtime path overwrites the patched registers" does not trigger.

## 7. Coverage — every reachable state

| perf mode | script | downshift cap (stock) | cap after profile A/AB | fps |
|---|---|---|---|---|
| 1 | copy3 | 4000 | 30000 (`0x0257`) | 12k |
| 2 | copy2 | 4000 | 30000 | 12k |
| 3 | copy1 | 4000 | 30000 | 12k |
| 4, variant 1 | B | 4000 | 30000 | 12k |
| 4, variant 2 | C | 7500 | 30000 | 20k |
| 5 | D | 7500 | 30000 | 20k |
| (any) | startup | writes no downshift register | unchanged | — |
| mode out of 1..5 | none | previous script remains resident | — | — |

Downshift is enabled in **every** state in which any of the six scripts has run, so
all six must be patched. Profiles A and AB do exactly that (4 registers x 6 scripts =
24 writes). Profile B instead sets `0x0544 <- 0x45` in all six.
