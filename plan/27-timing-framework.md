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
2. **Interleaving explorer (next).** Each interrupt-side function cut at every instruction boundary, each sharer run there; the set of outcomes must stay
   within the spec (first: stock's set).
3. **Cycle model in the chain simulator.** Costs per memory region from the trace; chain-sync designs tried offline at real resolution.
4. Then the first design change measured with all three: the hot path from RAM.
