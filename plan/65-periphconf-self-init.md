# 65 -- the firmware adds its own DPPI grant, once, only on the proven IronSide (plan, 2026-12-13)

**Goal.** One firmware flash is enough for any KO-ONE mouse: the radio-core firmware (KO1_MOUSE_HWSTART builds) checks that the chip runs
the IronSide SE release on which PERIPHCONF entry 174 (SPU133 FEATURE.DPPIC.CH[0] -> the radio core, plan/58 / plan/63) was proven
accepted, that the vendor's table is exactly the one we know, and that the slot after it is empty; then it writes the entry once and resets
so IronSide applies it. Anything else: it changes nothing and the hardware start stays off (the read keeps its software start).

## Why the care (plan/53, the brick rule)

This writes the chip's boot configuration. A refused entry is a boot error: IronSide holds the application core, the radio core never
starts (it is booted by the app core), the mouse is off USB and only a debugger brings it back (plan/58's rehearsal: AP0 + DEBUGWAIT).
A user without a Teensy cannot. So the write is gated to the exact case already proven on hardware, and every other case is a no-op.

## Conditions (all; read-only checks, in this order)

1. **IronSide's version** from the radio core's boot report (0x2F88F980): magic 0x4D69546F and version word 0x1602000E (22.2.0+14) -- the
   release whose allow list accepted entry 174 (V 2026-12-13). Others: no write (a list to extend only after a test on that release).
2. **UICR's PERIPHCONF pointer** (0x0FFF8068 / 6C / 70) = {0xFFFFFFFF, 0x0E1FE000, 0x200}: the table where we know it, room for 512.
3. **The vendor's table**: entries 0..173 (1392 bytes at 0x0E1FE000) hash to the value of our dump (out/analysis/factory, plan/64 s2).
4. **The slot**: the line 0x0E1FE570..7F either already holds {0x5F9A0680, 0x00030100, ~0, ~0} (done: nothing to write) or is erased (all
   0xFFFFFFFF) with the next line erased too. Anything else: no write.
5. **Not already active**: DPPIC133 CHENSET bit 0 does not stick (the grant missing at runtime; a sticking bit = granted, nothing to do).

## The write (once)

* In bn_tick (stock's 1.024 ms tick, after stock's init), at ~3 s after boot, the hardware start not armed (it is off at boot).
* The 16-byte line {0x5F9A0680, 0x00030100, 0xFFFFFFFF, 0xFFFFFFFF} as four word stores to one MRAM word (the controller commits the
  16-byte word whole: H -- a power loss mid-way leaves it erased, not half-written), dsb, read back.
* Read back wrong: the line rewritten to all 0xFFFFFFFF and read back (MRAM rewrites, V plan/58); no reset; status "write failed".
* Read back right: status "written", then the reset (WDT's NMI off, AIRCR, as the OTA's bk_reset): a local reset is a global one; IronSide
  applies the table at that boot. The next boot finds the entry (condition 4: done) and CHEN bit 0 sticking: status "active". No loop:
  the reset follows only a write, and a write only an erased slot.

## Using it

* hs_arm only when the grant is active (the CHEN check at boot) -- no "late start" fallback churn on a mouse without it.
* Status for the host: 'H' with [8] = 3 -> [7] the init status (0 not run, 1 active, 2 written (resetting), 3 IronSide differs, 4 UICR
  differs, 5 table differs, 6 slot not empty / unknown content, 7 write failed, 8 present in the table but not active), [8..11] the
  IronSide version word seen.
* `KO1_MOUSE_HSINIT=0` builds without it (the hardware start then needs the grant from SWD, as today).

## Open / to prove first (V needed before it ships)

* **The radio core can write 0x0E1FE000's region** (it writes MRAM_11 elsewhere: OTA staging 0x0E106000, the store 0x0E1FB000; this region
  may be protected differently): SWD AP1 write of an identical value on the table's erased tail line.
* **A radio-core reset applies the table**: remove entry 174 (SWD, AP0), flash, watch the firmware write it and reset, check CHEN.
* The bn_tick context (a timer's or a thread's) for a ~200 us MRAM write once: acceptable either way; recorded.

## Residual risk (stated with the flash command)

The write happens only on a chip in exactly the state of the mouse where the entry was proven. The remaining risk is a fault during the
write itself (power loss mid-commit) leaving a damaged line; mitigated by the single 16-byte word (H). Recovery then is SWD (plan/58 s2).

## Built and proven (2026-12-13 ~16:30, V)

* Code: fw/motion/mouse_motion.c (hs_init_run / hs_init_tick, from bn_tick ~3 s after boot; hs_gates needs hs_init == 1),
  fw/mouse/settings_cmd.c ('H' [8] = 3: the status, the IronSide word), src/mouse_build.py (KO1_MOUSE_HSINIT=0: check only),
  work/hwstart.py init. FNV-1a of the vendor's 174 entries: 0x1745A771.
* The radio core writes MRAM_11 here (SWD AP1): a pattern on the scratch line and back; FF over the table's erased tail: no fault. **The
  controller commits a 16-byte line whole**: the first three words read back unchanged, the line appeared at the fourth (a power loss
  mid-line leaves it erased: the torn-entry risk above is closed).
* tests/test_hwstart.py: the write + one AIRCR reset on the proven case; no MRAM write and no reset for another IronSide (3), a changed
  table (5), an occupied slot (6), our entry present but not live (8). 12 passed.
* **On the mouse** (builds/running/mouse_flock_hs_v4.hex): entry 174 removed over SWD first (DEBUGWAIT, pcdel, CTRL-AP reset: CHEN bit 0 no
  longer sticks); flashed; the kernel log: boot at 15097.99 s, the firmware's own reset at 15100.77 s (~2.8 s in: checks, write, reset),
  boot at 15101.54 s; the slot holds {0x5F9A0680, 0x00030100}; 'H' init = 1 (live); no further reset (20 s+); the hardware start on:
  12612 bursts by the compare in 3 s, late 0.
