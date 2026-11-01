# Dongle (Cpurad) RAM: what is known about free space (2026-10-27)

Labels: V = read in the code, H = inferred, U = unknown.

## The assumption that is in doubt

`abs_position.md` and `plan/08` say ring queues 2..6 (5 x 0x280 bytes from `0x230074C4`) are initialised and never used, and the RXABS baseline lives in "queue 6" at `0x23007EE4`. Findings that contradict or weaken this:

* The queue init loop (`0x0E0BD522`) counts to 6 (`cmp r4, #6`), so it creates queues **0..5**, not 0..6 (V). "Queue 6" does not exist as a queue.
* The queue array starts at `0x23006FC4` with stride 0x280 (V). `0x23006FC4 + 3 x 0x280 = 0x23007744`, and a kernel object is referenced exactly there (`0x23007744`, `0x23007748`, `0x2300774C`), so the array cannot be 6 deep at that address (H).
  Whatever the explanation (a different base for later queues, or the init writing over kernel data before it is initialised), "5 free queues" is **not** established.
* The range `0x23007744..0x23008440` holds heavily used Zephyr data: `0x23007FCC` is the kernel struct (36 literal references, fields at +0x8, +0x14, +0x24), `0x23007C80` has 13 references, `0x23007F84` 3 (V).
* `0x23007E04` is an array of 12-byte entries (pin-style records with bytes at +8 and +9), referenced by 10 functions. `0x23007EE4` (the RXABS baseline) is `0xE0` bytes into it, which is inside entry 18 if the table has that many entries (U: the table length).
* The dongle's startup (`0x0E0B5BEC`) copies its vector table to `0x23000000` and has no bss-zero loop of its own, so the bss/data extents are set by whatever loads the image (U).

## Update (same day, after tracing the receive path: `dongle_flow.md`)

* There are two ring-queue arrays: `0x23006FC4` (init loop creates queues 0..5) and `0x23005DDC` (stride 0x280; the protocol thread uses its queue 2 via `0x0E0C4920`). "Queues 2..6 are never used" is wrong for the second array and unproven for the first.
* The RAM-resident code block maps as RAM = flash + 0x14F3C2E4.

## What is known to work

The RXHOOK0 and RXABS builds were flashed by the user and the dongle behaved normally, with the mouse unaffected. That shows the baseline write did not break anything in the short tests done. It does not show the bytes are unowned: a 4-byte write into a pad byte or rarely used field would look the same.

## Consequence

* A new dongle log needs RAM, and no region is proven free. Do not place a ring in "queues 2..6".
* The existing RXABS baseline location needs the same check.

## Ways to settle it (see the decision in the session)

1. RAM-ownership probe (a dongle flash): at the first motion frame, fill candidate regions with a pattern; a dump command reports later how many bytes changed. Evidence, not proof (rare writers).
2. Keep the log tiny and put it in memory the patch can prove it owns: bytes inside our own appended image are flash (read-only), so not usable. Peripheral scratch registers hold a few bytes only.
3. Find the loader's section sizes (the app core's memory map / manifest) to learn the real bss end and heap.

## Static ownership check (2026-10-28), corrected the same day

An earlier version of this section claimed the baseline lies inside initialised data. **That was wrong** (a decimal/hex slip: `587219172` is `0x230040E4`, not `0x23007DE4`).

* The last bytes of the stock image (`0x0E0C7D80..0x0E0C8004`) are the initial values of the RAM **data** section, and it maps with the same offset as the code: **RAM = flash + `0x14F3C2E4`** (the list heads there point at themselves, e.g. `0x230040E4`). The data section ends at RAM `0x230042E8` (V).
* So `0x23007EE4` (the RXABS baseline) is **above the end of the initialised data**: it is in zero-initialised or uninitialised RAM (bss / noinit / heap). Who owns it is decided by the code that reaches it, not by the image (U).
* The nearest base pointers (literal words): `0x23007E04` (7 literal refs; entries of 12 bytes with a pointer at +0 and +4 and bytes at +8 and +9, indexed `base + 12 * n`) and `0x23007F84`. `0x23007EE4` is `0xE0` bytes into the first, i.e. entry 18, byte +8 (`18 * 12 + 8`), **if that table has 19 or more entries** (U: its length).

### What the code says about the table at `0x23007E04` (2026-10-28)

* It is a **32-entry table of 12-byte entries**: `0x23007E04 + 32 * 12 = 0x23007F84`, exactly the next object (V, the gap between the two literal pointers). An entry holds a pointer at +0 and at +4, and a byte at +8 and +9 (the function `0x0E0BACE8` fills entry `idx`: `str r6, [tab, idx * 12]`, `str r5, [tab + idx * 12 + 4]`; `0x0E0BA93A` and the others read +8 or +9 depending on a domain test `== 0xF`). Reads as a per-channel link table of the radio's DPPI/PPIB-style connections (H).
* The index passed at the three call sites (`0x0E0B3D86`, `0x0E0B3DCC`, `0x0E0B411C`) is the byte variable **`0x23008153`**, read in six functions. Its value is set at run time (not in the image), so which entry the radio uses is **U**. The first free channel is the usual choice, so a low number is likely (H).
* The baseline `0x23007EE4..EE9` covers entry 18 (+8..+11) and the first 2 bytes of entry 19. It collides with the stock use only if the index byte is 18 or 19 (or another caller uses those entries).
* Evidence it is not in use: RXABS writes the baseline on every totals frame. If the radio's own entry 18/19 were there, those writes would overwrite its pointers and channel bytes, and the link would have shown it (setup, hops, disconnect and reconnect were all exercised on the user's dock over days; no cursor teleports reported). Not proof.

Options still open: move the baseline to the top of the table (entry 31 = `0x23007F78..`, 6 of its 12 bytes) as extra margin, add a run-time guard that disables abs when `0x23008153` is 18 or 19, or run the RAM probe for proof. The edge counter and gated-listening state would share the same upper entries (28..31 = `0x23007F54..0x23007F83`, 48 bytes).

### Empirical result (2026-10-28, user): moving the baseline to entry 31 made the dongle feel worse, rolling back fixed it
The only difference between the two dongle builds was the baseline address (`0x23007F78` against `0x23007EE4`; 26 more bytes of code in the guard variant, under a microsecond). The user felt the entry-31 build as higher latency and the rollback as better. A change of address alone should not do that, so **the 6 bytes at `0x23007F78..F7D` are very likely live data of something else** (H: a table entry or a field the radio or USB code reads on the hot path; writing the baseline there on every totals frame disturbed it). Consequences:
* Do **not** use entries 28..31 (`0x23007F54..0x23007F83`) for new state; the earlier "candidate home" suggestion is withdrawn.
* `0x23007EE4` has run for days without a visible problem and is the better location, but it is still not proven free.
* If a new dongle state byte is ever needed, take it from a region first proven by the RAM probe, not by the link-table reasoning.

## Update (2026-10-31, `rxlog_build.md`)

The firmware's MPU set-up registers RAM `0x23000000..0x23030000`; reset MSP is `0x23013E80`; the highest static objects end near `0x2301FF3C` (H for the last size). `0x23028000..0x2302C000` has no static reference and is the timing log's block, far from the link table. Not proven free: `ko1 cfg rxlog probe` is the read-only test.
