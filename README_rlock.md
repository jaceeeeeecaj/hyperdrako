# The read lock on the radio timer (`rlock`, mouse module)

> **Broken on hardware (2026-11-18): do not use in a daily build.** With today's selections (tested with and without click-irq,
> eager-wake and live-delta, lead 80 and 92) the mouse loses its wireless link after the first pause or lift: nothing reaches the PC, not even
> clicks, until a power cycle; on the cable it still answers. `rlockstat` afterwards: not locked, 1 hand-over, 0 faults (so it locked once
> and let go through the stop / restart path, not a fault). Its 2026-11-13 hardware runs were continuous circles only. Cause not found yet:
> next step is a receiver with `linkstat` to see what the link does at the stall.
> **2026-11-19 (user): rlock alone also fails** (`--fix-a --fix-b --lod --sds --debounce-fixed --fps-fixed 20k --ce-static --xtal --path --rlock`,
> irq-level 4, clock 128), so it is rlock itself, a regression from the version that locked on hardware on 2026-11-13. Changed since: the
> period-tagged corrections (2026-11-14, emulated only, never flashed) and the default lead 92 (2026-11-18). Parked (plan/21 section 7).

**What it is.** The stock mouse reads the sensor from TIMER130, which counts the open-loop FLL16M clock, so the read drifts against the radio slot grid.
`rlock` moves the read to TIMER021. That timer sits beside the slot timer (TIMER020) and counts the same crystal, so the two cannot drift and no control
loop is needed. The read fires a fixed `lead` before the frame build, and every frame build is captured on TIMER021 in hardware (TIMER020 COMPARE[6]
-> DPPIC020 channel 10 -> TIMER021 CC3). When the dongle stretches a slot, the capture shows it exactly and one read period absorbs it. It works at every
rate from 1 to 8 kHz; at 8 kHz there is one read per 125 us slot, locked (stock reads every 115 us, unlocked). With no live grid (link down, wired,
sleep), the stock timer reads as before.

Design and checks: `out/rlock_patch.py` (docstring), `plan/16-chain-sync.md` section 2. Ground truth and the hardware runs:
`out/analysis/chain_sync_static.md` sections 8 to 10. Replaces `plock` (the two cannot be selected together).

Status: LOCKED on the user's mouse at 4 and 8 kHz with 0 faults in 10 s windows (2026-11-13). **Feel, `e2e` and sleep / wake not yet reported.**

## Build

```
ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,debounce-fixed,click-core,anti-slam,rlock,path,fps-fixed,xtal,eager-wake \
    --clock 128 --irq-level 3 --skip-tests --no-backup
```

Options (`--mouse-options k=v,...`):
* `rlock.lead=N`: the lead used while no live one is set (at power-up and after `lock-lead 0`), 48..92 us in steps of 2, default 92 (80 before 0.4.5). Valid at every
  rate. Above 92 the 125 us slot would clamp it. Below 48 the room for a negative correction is too small when reads run late. On the user's mouse,
  lead 42 at 4 kHz gave 3..6 % late reports in every window, against 0.06 % at 72 (2026-11-13).
* `rlock.diag=on`: a measurement build with the entry-delay counters (below). Off by default: production builds carry no diagnostic instructions in
  the read interrupt.

## Commands (the lock builds' codes, so the existing commands work)

| Command | Effect |
|---|---|
| `./ko1 cfg rlockstat [--seconds 10]` | state, the timing in effect, and the counters' rates over the window |
| `./ko1 cfg lock-off` / `lock-on` | the read goes back to the stock timer / is taken over again at the next hand-over test (live, not saved) |
| `./ko1 cfg lock-status` | on / off and the lead |
| `./ko1 cfg lock-lead N` | live lead, us (sent in steps of 4; clamped to slot - 32 = 93 at 4 and 8 kHz). Hands back and re-acquires. `0` = the build's default |

## Reading `rlockstat`

```
rlock: LOCKED on TIMER021
  report period 125 us, slot 125 us, read 92 us before the frame build (lead setting the build default; limit slot - 32 = 93)
  over 10 s: corrections 1.2/s (the dongle's stretches; last -13 us), holdovers 16.1/s, faults 0, hand-overs 0 (total 4)
  reads started after their frame build: 15.9/s (they miss it); largest entry delay since power-up 104 us
```

* **corrections**: read periods lengthened or shortened by a measured grid move. That is the dongle's stretch rate: about 19/s with `fine`
  (each +1 us), about 1/s of -13 us with stock's coarse 8 kHz servo (a 112 us stretch, -13 modulo the slot), 0 with no servo.
* **holdovers**: reads that found no frame-build capture since the read before. The period is kept. Eight in a row hand the read back (a fault).
* **reads started after their frame build** (only with `rlock.diag=on`; 0 otherwise): reads whose interrupt handler started at or after the frame build it was placed
  before (entry delay >= lead). Each one misses that build: its motion goes out one report later. At one read per slot (8 kHz), each one also costs
  the next read a holdover, because it took the next build's capture early. At 4 kHz, the second slot's build hides that, so holdovers stay at 0
  while late reads still happen. **At 8 kHz, holdovers about equal to late reads means the holdovers are late reads. Holdovers well above late
  reads would mean frame builds that really did not happen.**
* **largest entry delay**: the latest handler start since power-up, in us after the read compare.
* **faults**: hand-backs to the stock timer. Expected at a link loss, a rate change and sleep; not in steady motion.
* **hand-overs**: times the read moved onto TIMER021 (total since power-up in brackets).

The last two fields need a build from 2026-11-13 evening or later. Older rlock builds show 0 (the bytes are unused there).

## Late handlers after a correction (fixed 2026-11-14, emulation)

A correction lasts one period: the next read puts the period back. The first version did that unconditionally, so a next read whose handler started
late could apply the correction twice, or write the period below the timer's count so that it ran on to its safety compare. Either way one read
period came out up to a slot long, with no fault and no counter. Now each pending correction remembers which period it was written for, and the next
read restores, keeps or undoes it accordingly. No period is ever set below the count. Check: `python out/rlock_patch.py late STOCK.hex 80 0:24` (25 % of
reads 15..45 us late) gives 0 lost reads at leads 64..92 over 24 seeds; the first version lost reads in 4 of 12 seeds at 80. Not yet run on the mouse.

## Measuring the sensor's frame phase (`motion-edge`, diagnostic build, 2026-11-14; emulation only)

Add `motion-edge` to the daily selection (it needs `rlock`, `eager-wake`, `path`). While moving the mouse steadily:

```
./ko1 cfg motionphase --fps 13.3k-b --seconds 20 --raw run.json      # --fps = the build's fps-fixed setting
```

It stamps the sensor's MOTION edge (the end of the first frame with motion after each read) on TIMER021 and prints: the frame period in radio-grid time
(ppm against nominal), how fast the frame phase moves against the read and how often a full frame comes round (the beat), the edge's delay after the read
fire and its spread, and how many reads had an edge. A beat of a few seconds would match the fixed-size latency blocks seen on stock too. While the
command runs no eager read is started; the mode is off after power-up and when the command ends. `python work/motion_phase.py run.json` re-analyses a
saved run.
