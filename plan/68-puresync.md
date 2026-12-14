# plan/68 -- PureSync: a frame sync by a timed sensor write (2026-12-14)

## What the Beast X V2 8K "PureSync" firmware does (V, diff against the stock v0.0.15.0 images)
* Stock and PureSync differ by one patched word in the main image (mouse 0x208A8, receiver 0x17E4C) plus an appended block (~7.8 KB mouse,
  ~4.8 KB receiver). The patch turns a command dispatcher's default case (unknown -> status 0xA3) into a branch to the block: a new
  vendor command **0xFE** (sub-commands 0x80..0x85, 0x01, 0x02; 0x80 answers the signature "5KLS" = 0x534C4B35).
* 0xFE installs a **runtime patcher** (uninstall too): stock's RAM code (0x2007A800.. = flash 0x150E8..) is checked against the original
  instruction words, the MPU switched off (0xE000ED94), and branches written into the sensor read (0x2007AFB0), the sensor write
  (0x2007AFE0), the read timer's interrupt (0x2007B046) and one site in the low RAM code (0x2000589A); in mode 5 a function pointer
  (0x2000AA0C) too. Its own code runs from RAM at 0x2007C200 (copied from flash 0x3F518), state at 0x2007C100.
* The sensor's frame registers (6:53, 6:62, 7:42) stay stock's constants (per-mode scripts, e.g. 1/1/37 or 1/1/40): **no frame-length
  steering**. Instead the read timer is taken over: the read (CC[1]) placed at an anchor + an offset (25..32 us in one mode), and a timed
  sensor write (one configured bank / register / value) made >= 6 us past the anchor; the timer's count at that write's end becomes the new
  anchor. So the write is used to restart the sensor's frame at a known time and the reads follow it. The register comes from the 0xFE
  payload (the PC app): not in either image.
* The receiver: `app_timer_set_sof_mode` / `restore_sof_publish`: its radio timer slaved to the USB SOF (DPPI).

## Ours: KO1_MOUSE_PURESYNC=1 (MOD_PURESYNC, frame-lock builds; off at run time)
* fw/motion/mouse_motion.c ps_slot (in fl_apply, the read chain's SPI-end slot, sl_probe's pattern): every ps_every reads, the register
  (ps_bank, ps_reg, ps_val; default bank 0 0x40 = 0x83) written ps_off us after the read; the lock hands off while on. 'Z' 5 / 6
  (fw/mouse/settings_cmd.c), work/puresync.py. No .cdata (zero-init, defaults applied at use).
* Built: builds/running/mouse_ps_v1.hex (+ ELF in builds/hs). A build without the switch has no ps_ symbols.

## First test (V, wireless, servo bursts, lock off, every 4th read at 40 us)
No register tried restarts the PAW3950's frame: data age stayed spread over the frame (mean ~39.5, p90 ~72..73 us, as free-running) for
0:40=0x83, 7:42=67, 6:53=1, 6:62=1, 7:40=64, 7:41=15, 7:43=0 (each its current value). Open: the register (and value) the Beast's PC app
sends with 0xFE; the PAW3955 may have a frame-restart write the PAW3950 lacks.

## The Beast's sync register, and the sweep (V, 2026-12-14)
* The Beast's mode routine ends with bank 0, **0x40 = 0x83** (or 0x03 when the host's flag bit 6 is set: rest allowed), and its timed
  write accepts the value 0x83 whatever the bank: their sync write is almost certainly 0:40 = 0x83, the run / rest mode register. Stock
  KO-ONE writes 0:40 with 0x03, 0x80 and 0x83.
* On the PAW3950, none restarts the frame (servo, wireless, lock off, every 4th read at 60 us, Teensy data age; a restart would collapse
  the age's spread):
  * 0:40 0x03 -> 0x83 back to back (ps_val2, 'Z' 7): p90 72.9 us (off 73..75).
  * **work/ps_sweep.py over every register stock writes (229, out/rig/ps_sweep_stock.json), each its current value: p90 median 73.6 +-
    1.8 us, the lowest 66.4 (= the closing baseline 67.8); the frame 81.7..82.0 us throughout.**
* So rewriting a register with its own value doesn't move the PAW3950's frame. Left: writes that change a value (each a behaviour change:
  only with a reason), or the Beast's situation -- rest allowed (0x03) and 0x83 written to force the sensor out of rest, which restarts
  its frame only if it had entered rest (seconds without motion), i.e. a pause-end resync rather than a per-read lock.

## The idle trick (V, 2026-12-14, builds/running/mouse_ps_v5.hex; work/ps_idle.py; no light probe, no SWD: results over 'Z' 9)
Each trial: 0:40 = 0x03 (rest allowed), the mouse still 3 s, then the one-shot wake ('Z' 8): 0:40 = 0x83 written 61 us after a read, and
0x01:53 read back to back in that read's slot and the next 7 (to ~1.8 ms after the write; out/rig/ps_idle_rest.json, control with rest off
in ps_idle_control.json).
* **In rest, 0x01:53 reads 0** (the frames stopped); with rest off it changes every frame as always.
* **The first frame after the wake comes 341..867 us after the write** (8 trials: 341, 552, 573, 591, 3x ~636..726, 867): not fixed.
* **The frames' phase after the wake, folded on the frame (81.6 us), differs trial to trial**: 22, 71, 48, 26, 66, 29, 9, 60 us -- as
  random as the control's (22, 60). The PAW3950 resumes on its own timer; the write doesn't place the frame.
So on this sensor neither a rewrite (the sweep) nor the wake from rest restarts the frame at the write: PureSync's mechanism (as read from
the Beast's code) doesn't carry over to the PAW3950. The frame lock (steering P) stays our way to hold the phase.
