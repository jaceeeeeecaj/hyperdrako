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
