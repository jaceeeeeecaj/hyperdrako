# 59 -- shared resources on the mouse's radio core: one owner each, and the rules (2026-12-10)

Why: on 2026-12-10 the frame lock (plan/57) added SPI work outside the read chain and the user's mouse froze, teleported and once showed
a ghost button bit. Each fix was found on the user's mouse, not on the bench. This is the inventory that should have come first: every
resource more than one context touches, who touches it from where, what breaks, and the single owner and rule for each. Labels: V (read in
the code or measured), H (inferred), U (unknown). File:line refers to the tree at commit 8eca276.

## 1. Execution contexts (lower level preempts higher; BASEPRI 0x60 in idle masks 3..7)

| Level | Context | Runs |
|---|---|---|
| 0 | IRQ40 slot timer (ZLI) | radio slot logic, TIMER020 (the slot timer) |
| 1 | IRQ44 radio (ZLI) | radio events |
| 2 | IRQ105 GPIOTE130 **while the frame lock is on** (fl_prio) | onset.c on_gpiote -> fl_edge (MOTION), then stock's button edge handler |
| 3 | IRQ418 read start, IRQ421 SPI end (--irq-level 3) | read_isr, spi_burst, early SPI start; spi_end_isr incl. fl_apply (3 polled SPI writes ~25 us) |
| 4 | IRQ39 read tail (rt_isr), IRQ109 GRTC (kernel clock, k_timer callbacks), IRQ134 USB, IRQ105 at stock level | rt_work: fl_decide, fl_apply_tail, fl_wdog, ck_tail, wheel, pl_step |
| thread | sensor thread (PAW3950 Main / Poll done), button, protocol, ... | stock sensor register read/write (0x0E06BE28 / 0x0E06BDB8), sensor scripts, sampler (paw_main.c) |

## 2. Resources and their accessors

### R1. The sensor SPI (SPIM130, its DMA buffers 0x230084C8 / C4, chip select P2.07, IRQ421)
Arbitration today: the "free" flag 0x230084CC (1 free), the in-flight byte 0x2300AAC7, the length 0x2300AAC6.
* read start: spi_burst `mouse_motion.c:4322..4328` (level 3): checks free / in-flight, then claims (a_set 0, then irq_lock). Honours the
  flag: a read whose SPI is taken is skipped (V).
* early SPI start: es_try `:4597..4611` (level 3), same pattern.
* SPI end: spi_end_isr `:116..167` (level 3) releases (AAC7 0, flag 1); fl_apply `:5014..5026` runs inside it (claims, 3 writes, releases,
  clears 421's pend).
* the frame lock's tail work: fl_take / fl_give `:4904..4933`, fl_apply_tail, fl_probe (level 4): claims, masks IRQ421, polled transfers,
  restores the burst's TX bytes and DMA pointers, clears 421's pend, unmasks.
* the SPI watchdog fl_wdog `:4938..4957` (level 4): stops the SPIM and releases the flags after 16 reads stuck.
* stock's register read / write (sensor thread): check `lda [0x230084CC]`, fail (return 0, no wait) if 0, else claim (0x0E07D89A), CS low,
  per byte a transfer that blocks on a semaphore given by the SPI-end interrupt, CS high, release (V, disassembly 0x0E06BE28).
* spi_init `:3667..3705` (boot / wake): sets everything up, flag 1.

**Hazard H1 (V, code): check-then-claim is not atomic anywhere.** Every user tests the flag and claims it in separate instructions. A
higher level that runs in between sees it free too: two owners drive the SPIM at once. Stock's sensor thread vs the read start has this
race by itself; the frame lock added a third claimant ~1000 times a second.
**Hazard H2 (V, found 2026-12-10): the tail's SPI work masked 421 and cleared its pend**, so a burst that started under it lost its END: the
read chain waited forever (the first freeze). Mitigated (time guard, fl_give leaves a started read alone); not removed.
**Hazard H3 (V, found 2026-12-10): the watchdog counted normal in-flight bursts** (529 false recoveries in 160k reads, each a broken read:
the teleports). Fixed (busy only after waiting); the watchdog itself remains a second writer of the SPIM and the flags.

### R2. The sensor's register bank (0x7F) and multi-write sequences
* sensor scripts (stock, thread): bank switches and writes as separate transfers, the SPI released between them.
* our register commands / sampler (paw_main.c `:24..190`, thread): `wr(0x7F, page)`, reads / writes, `wr(0x7F, 0)`.
* the frame lock (`:4972..4974`, `:4988 / 5005`, `:5019..5021`): bank 7 (P) or 1 (0x01:53), then bank 0.
* the motion burst reads 0x16 (in 0x00..0x3F, shared by all banks: bank-independent, V datasheet notes).

**Hazard H4 (V, code; effect U): a lock write can land inside a thread's bank sequence**: the lock ends with bank 0, the script's next
writes go to bank 0's registers. The lock checks 0x2300A8F4 == 1 ("a command running", meaning not fully known: U) before its writes, not
whether a stock script is mid-sequence.

### R3. The sensor's frame period (bank 7 0x42 P, bank 6 0x53 / 0x62 D)
* the fps preset in the sensor scripts (boot, wake, mode changes: stock, thread).
* the frame lock (fl_apply / fl_apply_tail): P 63..71 around the build's base.
* the wake re-initialises it: the lock re-writes after a read gap > 2 ms (fl_decide).
Owner when the lock is on: the lock; the scripts' writes are taken as the new base only through the gap rule (H: a mode change without a
read gap goes unnoticed).

### R4. The read timer TIMER130 (0x5F9A2000)
* CC0, the read period: rd_period `:3789..3791` (CLEAR, then CC0; the report-rate work item, thread), pl_step -> pl_cc0 `:4455..4458`
  (read tail, level 4; guarded since 8eca276), stock's start 0x0E06C138 (CC0 1000, start: boot / wake) and stop 0x0E06C1E0 (sleep).
  The radio code's `t[...]` writes are TIMER020's, not this timer's (V, corrected 2026-12-10).
* captures: CC1 fl_now / pl_cc0 (tail) and the sampler's stamps (paw_main.c `:94`, thread); CC2 fl_edge (level 2); CC3 rdlat (spi_end_isr)
  and onset's edge (onset.c).
* TASKS_CLEAR: rd_period; fl_edge's stall recovery (8eca276).

**Hazard H5 (V, caught on the mouse): CC0 written below the count is never matched**; the timer runs to its wrap (minutes) and no read
comes. pl_step runs in the tail, and the tail ran > 250 us late at least 18 times in ~2 min (pl_late, worst 55.8 us past). Guarded now
(pl_cc0); the lateness itself is unexplained (U1).
**Hazard H6 (V, code): CC1 is captured by the tail and by the sampler's thread**; a tail capture between the sampler's capture and its
read gives the sampler a wrong stamp (debug data only).

### R5. NVIC settings
* IRQ105 priority: fl_prio `:4778..4779` raises it to level 2 while the lock is on. **IRQ105 is shared with stock's button edges**
  (on_gpiote calls stock's handler after ours): stock's button logic then runs at level 2, preempting the read chain and the tail where
  the click core runs (H: the ghost 0x10 button bit on 2026-12-10, seen 5 of 5 clicks once, not reproduced since: U3).
* IRQ421 enable / pend: fl_take / fl_give / fl_apply (above).
* IRQ39 (the tail): rt_pend re-enables it every time (stock's 0x0E0781C4 disables it).

### R6. GPIOTE130 (0x5F934000) and its IRQ
* onset.c's MOTION channel (CONFIG, INTEN of this core's group, EVENTS_IN); stock's button channels (P0.08, P2.10) in the same group /
  IRQ. Reading INTENSET0/1 resets the mouse (memory, 2026-11-17): never.

### R7. RAM state shared across levels
* fl_t / fl_seq: written by fl_edge (level 2), read by fl_decide (level 4) as a pair, not atomically (benign: the newest edge wins).
* the click core's and the wheel's state: moved into the tail (plan/57 read tail; WH1 atomics in the button thread).
* lock state (fl_want / fl_cur): fl_decide (tail) and fl_apply (SPI end, level 3).

## 3. Unknowns (each needs a measurement, not a guess)
* **U1** what delays the read tail by more than a read period (at level <= 4: the GRTC's k_timer callbacks, USB, the SPI end's fl_apply,
  the radio's ZLIs, IRQ105 at level 2 with stock's button handler).
* **U2** the freeze the user saw after 8eca276 with no timer stall and no glitch counted: reads stopping some other way, frames not sent,
  the link, or the receiver.
* **U3** the ghost button bit 0x10.
* **U4** what 0x2300A8F4 means exactly, and whether stock marks its script sequences at all.
* **U5** the worst-case run time of each level with the lock on.

## 4. Ownership and rules (to implement, in this order)
1. **R1, one claim primitive.** `spi_take()` / `spi_give()`: an atomic compare-and-swap on 0x230084CC (LDREX / STREX; an exception between
   them fails the STREX, so a preempting claimant always wins cleanly). Used by the read start, the early start, the lock, and stock's
   register read / write (wrapped). No one masks IRQ421 or clears its pend but the read chain itself.
2. **R1, no SPI work in the tail.** The lock's writes and the pause probe move into the read chain's own slot: right after the burst's SPI
   end (where fl_apply already runs, level 3, the next read ~230 us away), every read, motion or not. The tail does decisions only. The
   watchdog goes; the claim primitive and the read chain's own timeout replace it.
3. **R2, bank sessions.** A thread sequence that switches banks holds the SPI claim for the whole sequence (the wrapper around stock's
   sensor message worker takes it per message); the lock writes only when it can take the claim, so never inside a sequence.
4. **R4, one CC0 writer at run time.** pl_cc0 only (with its count guard); rd_period goes through it; stock's start / stop only at boot,
   wake and sleep. Captures: CC1 the lock / phase lock (tail only), CC2 MOTION, CC3 rdlat / onset; the sampler stamps with the GRTC.
5. **R5, IRQ105 at stock's level.** Its level-2 gain (edge timing) comes back only on an IRQ line of its own, once the GPIOTE group routing
   is proven on the bench.
6. **R7** stays as it is (single writer per variable, benign pairs documented).

## 5. Verification (plan/53 / plan/55 apply)
* A lateness / freeze recorder: per read the tail's start after its read (a histogram and the worst with its GRTC time), the longest gap
  between reads and between frames sent, and irqscope v2's interrupt timeline around the worst one (trace builds).
* Each rule above lands alone, with its counter, and a bench soak (all safety counters 0, the recorder's worst within budget) before the
  user's mouse gets it.

## 6. Corrections (2026-12-11)
* **Stock RAM moves in source builds.** relink.py's linker script puts stock's data, bss and noinit behind the grown RAM code, each by its own
  amount (the daily build: data and bss +0x1740, noinit +0x1A40). The relinker relocates our C's literals; tools reading a stock variable by
  its stock address read other memory. work/stockaddr.py translates (ko1_dbg.py peek --elf). Readings on 2026-12-10 taken at stock addresses
  are void: "SPI-free flag stuck 0 / read-in-flight set" (the first freeze, H2's evidence), "link flags 0x2300B20E/F = 0" (why the lock
  "never wrote"), the macro mask and profile reads. Our own variables (fl_*, rt_n, lr_*) and peripheral registers (the CC0 / count capture,
  H5) were read correctly. H2's mechanism stays plausible from the code; its evidence is gone: to be measured again.
* **The ghost Forward button (U3, 2026-12-11)** reproduced on the daily build: stock's pressed mask (0x23009D40, real 0x2300B480) held 0x10
  (Forward) with nothing pressed, so every left / right report from stock's click report carried it (0x11 then our retry's 0x01; 0x10 then
  0x00 on release). A press and release of Forward cleared it: a lost release. Suspect: our C of stock's GPIO edge handler for the buttons
  (0x23001208: SENSE flipped after each edge; an edge between the read and the flip is never seen). R8: the button state, shared between the
  edge interrupt and stock's button thread; click-glue resends only the buttons it owns (left / right).
* **A BusFault in the read tick (2026-12-11, captured in the crash log, not yet explained).** Build: the plain `--frame-lock` build (state 0;
  on the mouse 17:24..17:56 and 18:04..18:10), 52.9 s after a boot, IRQ 418 (read_isr), PC = read_tick's `R32(ops + 0x40)` with ops (stock
  0x23009D28, the motion driver's ops pointer, relocated in the source build) = 0x00070101: BFAR 0x00070141. One fault, the mouse reset.
  R9: stock's driver structure read at level 3 by every read; who writes it and when (a wake / mode change re-initialising it, or a stray
  write of ours) is U. To do: find stock's writers of 0x23009D28 (disassembly), check whether a source build's relocation leaves any write
  to the old place, then guard the read (a range check costs one compare) only if a legitimate transient exists.
  Findings (2026-12-11, V): the pointer is paw_drv_obj+4 (stock 0x23009D24, an 8-byte object: mode byte, ops pointer), 0x2300BD68 in the
  plain frame-lock build. Stock's only writers of +4 (fwir touch paw_drv_obj): 0e06b884 (0), 0e070808 (0x0E086454 or 0), 0e070944
  (0x0E086454): never 0x00070101. So another writer hit it: H1 a stock access left at an original address that is now this one (a pointer
  computed or handed to a peripheral (DMA) without relocation), H2 an overrun of a neighbour, H3 our C. The bytes 01 01 07 00 look like
  data, not a pointer. Next: catch the writer in the act: a DWT data-address write watchpoint on that word over SWD (the Teensy), halting on a
  write, then the PC (the mouse freezes until resumed: a debug session with the user); or a check in read_tick that logs the value and
  the read count once (a measurement build only).
  Static checks (2026-12-11, V): every pointer-sized RAM word is relocated by relink.emit (literal pools and data); stock builds no RAM
  address with movw / movt; the 16 KB noinit area's descriptor (stock 0x0E08B9C0: 0x2300BD40, 0x4000) relocated in the build. Below
  paw_drv_obj lies stock's USB control-transfer state (0x23009CE4..: state, wValue 0x300, wLength 0x20, ...) with a 51-byte data buffer at
  0x23009CF1 ending at paw_drv_obj (copy routines 0e06d8c4 / 0e06d9d8): an overrun of it would write exactly here. Replays (V): 400 lock
  queries over the cable, 300 rounds of lock query + 16-word peek in link mode radio with the cable in, 300 rounds of 1- and 16-word peeks +
  lock queries through the receiver on battery: no fault. The user: the crash happened on battery (no USB host: the control buffer idle).
  Not reproduced. Next: the watchpoint (a Teensy sketch command `watch ADDR`: DWT comparator 0 on the word, write match, halt; on each
  halt read the PC (DCRSR) and the word; a legitimate value (0 or 0x0E086454, stock's writes at sensor init / wake) resumes at once, any
  other is reported with its PC and the mouse left halted for inspection), then normal use on battery until it fires.
