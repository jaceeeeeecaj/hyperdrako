# 7. Mouse software path and the delta algorithm

## Where the time goes (V)
Read tick -> SPI burst -> decode -> semaphore -> sensor thread -> motion callback (`0x0E0705F8`) -> radio queue. 70 to 95 us from the read to the entry being queued; the lead (86 us) pays for it. It is the one large fixed term the mouse can still shrink.

## A. Shorter path (experiment)
* **Measured and built into the main blob (2026-10-27):** direct call: mean read-to-callback 65 -> 46 us, tail at 90 us or more 19.8 % -> 0.03 % (LAT build, wireless). Saved setting `ko1 cfg set path thread|direct`, default thread. Next: lower the lock lead to match, then judge the feel.
* **Built as a measurement and a switch (2026-10-27):** `ABLODLOCKDBTRACKCLICKLAT[RX]` logs where the read-to-queue time goes and lets `ko1 cfg latpath direct|thread` A/B the direct call without reflashing (see `out/analysis/mouse_flow.md`). Not yet run on a mouse.
* **Mapped (2026-10-27, `out/analysis/mouse_flow.md`):** the read-timer interrupt does the SPI read, the decode and the semaphore give; the thread `PAW3950 Poll done Thread` (priority 6, preemptible) only waits for that semaphore and calls the motion callback. Nothing else runs in it. The open check is whether the callback's nine callees ever block.
* Run the motion callback directly from the SPI-done interrupt instead of through the semaphore and the sensor thread. Expected gain 40 to 60 us and less jitter, which also lets the lead and its floor come down.
* Risks: stack depth in the interrupt, locking assumptions (the callback takes the radio queue lock), sensor errors / reinit paths that currently run in the thread. Needs the thread's other duties mapped first.
* Gate: a build that logs the read-to-queue time (radiolog-style) before and after.

## B. Replace the stock delta algorithm
* Stock: sums `A94E/A94C`, carry reinjection (`case 8`, flag `0x20`), periodic flush, state-7 drop, a wired-mode branch (transport mode 1) in the same function.
* With absolute positions as the main path the sums only decide *when* a frame is sent. A totals-only callback (add to totals, queue one motion token if none pending) would be ~100 bytes against ~480 and free ~300 to 400 bytes.
* Risk: **wired USB mode lives in the same function**; the link tests do not cover it. Do it only after abs has been proven for a while, and keep the stock function reachable for the wired branch.

## C. Feature cuts that free space (stock features the user does not use)
Angle snap, ripple and motion sync are each a 48-byte wrapper (`0x0E07C874`, `0x0E07C8A4`, `0x0E07C904`): 144 bytes. Zeroing their entries in the sensor driver table (`0x0E086468`, `0x0E086470`, `0x0E086474`) and patching the three direct calls in the re-init
(`0x0E07CE3A`, `0x0E07CE4A`, `0x0E07CE5A`) removes them. **Hidden risk**: the firmware writes "off" to the sensor at every start; without it the sensor keeps its power-on default, which may be ON. Read the sensor init table first. Small gain; not needed now that the tail exists.
