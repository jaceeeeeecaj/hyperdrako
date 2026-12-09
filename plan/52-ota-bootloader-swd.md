# 52. OTA with the vendor bootloader doing the install: a small, safe change to it over SWD (plan, 2026-12-09)

The user: "do one where there is SWD involved and possibly modifying the vendor bootloader in a SAFE way". Plan only; nothing built.
Builds on plan/47 (phase 1 and the bootloader read). Labels: V verified, H inferred, U unknown.

## Why

plan/47's route installs with our own RAM copier over the running application. The vendor bootloader already has a proven install (the
7 -> 6 copy, 0x0E053E28, the "copying" flag for a cut copy) but runs it only on the USB exit command (V). One change makes it run without
a host: **at start-up, with "pending" set, install and reset into the application.** Then an OTA is: the mouse writes the secondary, checks
its hash, sets "pending", resets into the bootloader (stock's own reset 0x0E06EDB4, the one `ko1 fw enter-bl` uses). No copier of ours runs
over the live image, and a power cut mid-copy is finished by the bootloader on the next power-up (its "copying" flag), with no cable.

## What changes in the bootloader (the whole change)

At its start-up (0x0E053AA0, after it loads its flags, 0x0E053D94): if +4 == 0xA5A55A5A (pending) or +8 == 0x5AA55AA5 (copying), do what
the exit command does from that point (0x0E05428A: mark copying, 0x0E053E28 copy, the application core's pair if flagged, mark done,
0x0E053D70 reset). That is a call into code that exists: a branch of a few instructions plus a small stub, placed in the bootloader's free
tail (its slot is 0x14000; the image's end and the free space: to be measured) or in place of a dead path. Nothing else in it changes:
USB, the HID commands, the flags' format, the cable flow all stay as they are.

Rejected: a timeout that leaves the bootloader without a host (it would also leave during a cable flash that pauses), a new bootloader
(MCUboot or our own: far more code on the one path that must never fail), anything that touches the boot selector (0x0E048000, the wheel +
side buttons check) or IronSide.

## Safety: what must be true before the first write

| # | Requirement | How | State |
|---|---|---|---|
| S1 | A complete, verified copy of the bootloader | `work/ko1_dbg.py dump 0x0E053000 0x0E067000`, two passes identical (sha256 2cb9e472..) | V (out/analysis/factory/, local) |
| S2 | SWD can **write** MRAM, verified on a harmless region first (the secondary slot, or an erased page) | a Teensy MRAM write routine (plan/35 lists it as not built): write, read back over SWD and through the peek | U, to build |
| S3 | SWD can write the bootloader's region (IronSide / the SPU may protect it) | one word in the bootloader's free tail, written and restored | U |
| S4 | The patched bootloader proven in the emulator from reset | Unicorn on the dumped image: start-up with the flags clear (USB path as before), pending (copy, reset), copying (resumed), and a power cut at every 2 KB step | to build |
| S5 | The restore works | the original written back over SWD, compared word for word, before the patched one is ever written | to do once S2 / S3 pass |
| S6 | The boot selector and the application are untouched by the patch | the write is limited to 0x0E053000..0x0E066FFF in the Teensy routine itself (refuses anything else) | to build |

## The order on hardware (SWD wired the whole time)

1. S2 on the secondary slot (an identical image written back: the next cable flash rewrites it anyway). Stop if it fails.
2. S3: one word in the bootloader's free tail, written, read, restored. Stop if protected (then plan/47's route only).
3. S5: the original bootloader rewritten from the dump, verified, the mouse booted, `ko1 fw enter-bl` / `exit-bl` / a cable flash work.
4. The patched bootloader written, verified; with the flags clear: a cable flash and `exit-bl` behave exactly as before.
5. Pending set by hand (the bootloader's flag area), a reset into the bootloader: it installs and starts the application with no host.
6. Only then the OTA path (plan/47 steps 2-3 with "pending" + reset instead of the RAM copier).

## Recovery at every step

* A broken application: wheel + side buttons -> the bootloader -> `ko1 fw flash` (unchanged by the patch: the USB path is the same code).
* A broken bootloader with a good application: the mouse still boots its application (the boot selector starts it directly, V: soft
  resets never went through the bootloader); the bootloader is rewritten from S1 over SWD.
* Both broken: SWD (`dfu2` / a full write of S1 and an image).
* The receiver is not changed by this plan.

## Costs and risks

* The bootloader is the cable recovery path: a fault in the patch on the pending path only (the USB path is untouched) leaves the
  bootloader looping on install; the boot selector still starts the application only if the bootloader is not chosen. H: the selector
  chooses the bootloader on the button combo and on the application's request (0x0E06EDB4), so a pending flag that never clears could
  loop. The stub clears "pending" only once the copy has completed, and gives up after N tries (a counter in the flag area), then falls
  back to the unchanged USB path. To be settled with S4.
* Every vendor update of the bootloader would remove the patch (H: the vendor's updates write from 0x0E067000 up only, plan/35; the
  bootloader itself is not in the update files).
* Size: 1-2 days for S2 / S3 (the Teensy write routine), 1-2 days for the patch and S4, then plan/47's steps 2-3 (bulk mode, `ko1 ota`)
  as before, minus the RAM copier.

## Decision

plan/47's route first (no bootloader change, cable rescue). This plan if: the RAM copier's power-cut window matters in practice (an OTA
with the battery low), or a cable-free rescue is wanted. S2 is worth doing either way: it also makes plan/35's factory restore possible.
