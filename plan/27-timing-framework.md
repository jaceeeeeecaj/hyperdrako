# 27 -- Timing as a designed, measured property of our hot path

Why: our `motion_cb` broke wireless on the mouse while equal to stock in every check we had (plan/26, 2026-11-27), and our read chain "feels
stranger" than queue2, as path's / xtal's C did on 2026-11-20. Those checks compare one call at a time: functionally equal, single-threaded, untimed.
The mouse is a hard real-time chain (reads aligned to radio slots), and the new hot path (chain sync) will be tighter than stock's, so "close to stock"
cannot be the gate: each step gets a budget against the radio slot, and three tools check it.

1. **On-device timestamp trace (done, 2026-11-27; not yet run on the mouse).** `ko1 install mouse --from-source --trace`; read with
   `work/mouse_trace.py`. TIMER022 (runs through sleep; free unless crashlog), a one-shot ring of 1024 events at 0x23024000, above all of stock's RAM
   (ends 0x230239A8: nothing of stock's moves). Points: read timer, burst start, SPI end, decode, motion_cb in / out, queue put, slot timer, queue take,
   frame build, radio interrupt. Our C inline (`fw/motion/trace.h`), stock's functions through wrappers that record the same (`fw/mouse/trace_wrap.c`,
   in flash so stock's RAM layout stays: one flash fetch per wrapped call on the stock side). The timer's frequency is measured against the host clock.
   `work/trace_check.py`: armed every point records, armed or not nothing else changes (both builds). Found on the way: stock's spi_burst takes its fill
   byte in r2, which nothing on the read path sets (random on the device too): wrappers pass all four argument registers.
2. **Interleaving explorer (done, 2026-11-27, `work/interleave.py`).** The function cut at every instruction boundary (respecting PRIMASK / BASEPRI
   against the preemptor's level), the preemptor run there, resumed; plus the cut right after it returns (a tail call in one version is a return in
   the other). Outcomes: the shared RAM and every peripheral write and call. First use: motion_cb (stock's vs ours, the rest of the image the same)
   preempted by the slot interrupt (TIMER020, IRQ 40: Zephyr priority 0, above irq_lock) building a frame from the motion queue, on states where both
   really share it: no outcome only ours can produce (20 states); a planted q_put that publishes before it writes is seen in half of them. So the
   motion_cb fault on the mouse is not a race with the slot over the queue. Pitfalls found: a cut list shorter than the path hides outcomes.
   First trace (source build, 4 kHz): read -> motion queued 35 us median; SPI end -> decode 3..6 us, decode -> motion_cb 3..4 us (flash code); the
   stock-side trace build (wrappers in flash in the radio interrupts) lost the link: flash code does not belong in the radio path.
**Checkpoint (2026-11-27): the source build's default is all 17 of fw/motion's functions as our C with the whole hot path in RAM** (`ko1 install mouse
--from-source`; RAM moves by 0x600: the first moved-RAM image, it runs on the mouse). Our motion_cb works from RAM (38 motion entries, nothing refused, no
weirdness); from flash it broke wireless: its location, not its logic. Measured (4 kHz reads, 8 kHz slots, 125.35 us): motion reaches the queue ~37 us after
its read; the slot's frame is built at ~115 us after the slot boundary; the read's phase in the slot is set at each start (71, 87, 123 us seen), so motion
either makes the next frame (queue wait ~14 us) or misses it by a few us (~120 us): up to a slot of latency decided per boot. Next: the phase lock (chain
sync's first step) and the trace's own cost subtracted.
**Phase lock (chain sync step 1, done 2026-11-27, default in the source build: `--phase-lock 50`).** Each read captures the slot timer's count (TIMER020
CC7, its phase in the slot) and sets the read timer's next period to the nominal minus the error to (frame build CC6 - lead), up to 30 us a read (the slot
grid jumps ~40 us when the link re-syncs). Measured on the mouse (4 kHz): phase held within -4..+3 us; lead 45 missed the frame build on the slow reads
(p90 read-to-queue 63 us), 70 caught all but parked motion ~42 us, 50: every motion entry before its frame build (margin min +7.6 us), queue wait
median 15 us, p90 20 us (before: 14..120 us median by boot, p90 up to 130). One wait of ~2 slots in 29 (the radio's own, to be looked at).
At 8 kHz stock's set-period writes 115 us: ~8.7 kHz reads (queuestat's 8695/s) drifting against the 125 us slot, no hardware link. The lock holds a whole
number of slots near the nominal (125 / 250 / 500 / 1000 us); from 115 it had settled 10 us off. Chain simulator, lead 50: 8 kHz motion age median
441 -> 367 us, p99 817 -> 666; 4 kHz 366 -> 291, SPI end to the dongle's receive 151 -> 60 us.
On the mouse, 8 kHz: the lock's own timer accesses cost ~10 us, so it runs after the read is started, with the slot timer captured at the read's entry: read phase
65.0 us (the target), read-to-queue 32 us median / 39 p99, margin min +10.6 us, queue wait median 20 us; default lead 45. Left: ~1 motion entry in 10 waits
an extra slot (up to ~5) though it made its frame build: the radio side (retransmissions?), for the dongle trace.
Found on the way: the trace's defines replaced the lock's (traced lock builds had no lock); the trace costs 0.69 us a point (subtracted).
3. **Cycle model in the chain simulator.** Costs per memory region from the trace; chain-sync designs tried offline at real resolution.
4. Then the first design change measured with all three: the hot path from RAM.

**Moved-RAM emulation (2026-11-27).** `work/native_check.py` M translates stock's addresses for a moved image (state written, arguments, word values in RAM as a
bijection, the RAM compared in stock's layout); buildb_check runs on the source build B as it builds now (RAM moved 0xd40): 0 differences on all 18 entries
x 60 states against the installed patched build B, but one: own ci_wcia, state 13, STATS+0x5D is 0x12 where the patched build writes 0x05 (not the
harness: the moved image's raw RAM holds 0x12). Open; accepted by name in buildb_check.KNOWN until found.
