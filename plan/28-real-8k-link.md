# 28 -- A real 8 kHz radio link (chain sync, the project proper)

**Measured (2026-11-27, work/dongle_trace.py at the 8 kHz setting, with our source mouse and with queue2):** the dongle's slot is 250 us at 8 kHz as at
4 kHz; one frame received and acknowledged per slot; USB at 8 kHz. Stock's 8 kHz is 8 kHz on USB over a 4 kHz radio link.

**Why (read from the dongle's code):** the rate function (0x23001700) sets the mouse's slot to 125 us (0x2300801A, PERIOD) and the dongle's receive window
to twice that (0x23008018, WINDOW) for both 0x40 (4 kHz) and 0x80 (8 kHz); the only difference is 0x2300841E (USB pacing, 2 / 1). `rx_window` takes a frame
in the first half ("inside the mouse's own slot") or in the second half as a retry (the `again` header test): two tries per 250 us. On the mouse, the second
half's frame build sends a frame without new data (the mouse trace: "a frame, no queue taken"); motion queued before it waits for the next 250 us.

Air time: a frame + its acknowledgement ~65 us (the dongle trace: ADDRESS at 287 us, the ACK's END at 342 us): one slot of 125 us has room.

**Step 1 (done, in the simulator; `src/dongle.py` link8k, off by default):** the 8 kHz branch's doubling removed (0x230018DE: lsls -> nop): the window is one
slot. The link-loss counter counts 1 a slot when the window is one slot (`fw/motion/dongle_motion.c`, the same time). Chain simulator, our mouse at 8 kHz:
the link holds, all motion delivered, as many reports; but SPI end -> dongle receive median unchanged (179.6 us) and p99 worse (430 -> 1805 us at 2 % loss):
the mouse still paces "new frame, retry" over two slots, and a lost frame now has no retry half.

**Step 2 (next):** the mouse's slot logic (our C: slot_start, slot_boundary, radio_irq, frame_build) reads how it chooses a new frame or a retry; make it a new
frame every slot, a missed acknowledgement's motion into the next frame (motion is cumulative: X / Y keep accumulating until a send succeeds). Measure in the
chain simulator, then with both traces on the hardware (the dongle trace: slot period 125, a frame in each; the mouse trace: every frame build takes motion).
