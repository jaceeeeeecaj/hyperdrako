# 62 -- OTA mode: the mouse's update in a mode of its own (plan, 2026-12-13; nothing built)

**Goal.** An update over the air that nothing else in the mouse can interrupt: not the sensor, not a stall in the read path, not a bug in
the hot path we are debugging, not stock's spurious restarts. The update must still survive what can't be prevented (a reset, a dead
host tool): it resumes, it never installs anything unchecked, and it always ends with the mouse back in its normal app.

## Why (2026-12-12 / 13, on the hardware)

Today's OTA (plan/47: `fw/mouse/ota.c` + the receiver's bulk mode, `fw/dongle/bulk.c`) runs **inside the normal app**: the mouse's bulk
mode shares the core with the sensor's read chain, the frame lock, the stock threads and the USB status path. Failures seen:

* **The mouse restarted mid-transfer** (stock's reset request after spurious USB status events, plan/61 s8): the session lives in RAM
  (`ota_state`), so the next DATA is refused "not begun / not verified" (12-12 11:41 at block 32 / 76; 12-13 03:3x at the first block, the
  mouse's uptime 16 s).
* **A transfer hung and the host tool was killed by its timeout** (12-13 03:18, 400 s): the receiver stayed in bulk mode (it leaves only on
  the host's EXIT), so it passed no motion until `ko1 ota exit` (the rig blind from 03:22).
* **Corrupted pieces** on the receiver without `--ota` (the settings-channel path, ~1 KB/s, 12-12): refused safely after 3 passes.
* The host tool gives up on the first refusal although most of the image is already in the slot.

Nothing of this ever installed a bad image (the CRC / vector checks held), but every failure needed a person.

## The design

### 1. Entering: a reset into OTA mode

* The host asks over the normal link (settings channel, 'O' op 10 ENTER, [9] the bulk channel). The mouse answers, then writes an
  **entry word** into retained RAM (`0x2FC0Fxxx`, next to the crash log's records in `fw/mouse/fault.c`; the exact word chosen and checked
  free) -- a magic, the channel, a boot count -- and resets the radio core.
* **Early in boot** our code reads the word. If it holds the magic, it **clears it at once** (so a crash or a hang in OTA mode boots the
  normal app next time: fail-safe) and runs the OTA loop instead of the rest of the start-up. Without the magic: one load and a compare,
  the normal boot unchanged.
* Where "early" is: after the clock tree and the radio's power are up (the radio needs HFXO), before stock's threads, the sensor, USB and
  the link start. The exact hook is the first open question (below); it is start-up-path code, so **the brick rule applies in full**.

### 2. The mode: one loop, nothing else

* Interrupts off; no threads, no sensor, no USB, no link. The **radio polled** (EVENTS_END / DISABLED), the receiver's bulk protocol as it
  is (`fw/motion/ota_bulk.h`: DATA 48 B, BEGIN, VERIFY, INSTALL, PING, the ACK with seq / status / state). Most of the mouse's packet
  handling exists already (`bk_radio` in `fw/mouse/ota.c`); it moves from an interrupt into the loop.
* **No session to lose.** DATA is always accepted into the secondary slot (SEC 0x0E106000, bounds checked); BEGIN only records the size and
  CRC the host expects. VERIFY computes the CRC over the slot and checks the vector table; INSTALL requires a passing VERIFY **in this
  boot** with the same CRC. After any reset the host re-sends BEGIN, diffs the slot block by block (CRC op) and sends only what differs.
* The watchdog (WDT010) fed by the loop. The copier is today's (RAM, interrupts off, SEC -> PRI, reset).

### 3. Leaving: always back to the normal app

* INSTALL: copy and reset (the new app boots normally: the entry word was cleared on entry).
* EXIT packet from the host: reset into the normal app.
* **Idle timeout**: no packet for N s (start: 10 s) -> reset into the normal app. A hard ceiling too (e.g. 10 min).
* A fault in the loop: the crash log's handler resets; the entry word is already clear -> the normal app.

### 4. The receiver: bulk mode that ends by itself

* `fw/dongle/bulk.c`: a **host watchdog** -- no group-6 command for N s (start: 5 s) -> the radio-core reset (today's EXIT path). A killed
  or crashed tool can no longer leave the receiver deaf.
* No other change: START / PUT / STATUS / EXIT as they are; the hot path untouched (VTOR swap at START, plan/55 T6 holds).

### 5. The host: `ko1 ota mouse` resumes

* ENTER -> wait for the mouse's first ACK in OTA mode (PING) -> START bulk -> BEGIN -> diff -> DATA -> VERIFY -> INSTALL -> confirm the new
  CRC over the normal link after the restart.
* On a refusal / no ACK / the mouse's state gone: PING; if the mouse is in OTA mode, BEGIN again and continue with the blocks that differ;
  if it is back in its app, ENTER again. Only a **no-progress timeout** (no block acknowledged for N s), never an overall one.
* Always EXIT the receiver on the way out (`finally`), and the receiver's own watchdog behind it.

## Safety (CLAUDE.md, plan/53, plan/55)

* **Brick rule:** the entry check is start-up-path code. It goes on the mouse only after it ran on an **emulated boot from reset** in both
  cases (no magic: the normal boot, instruction for instruction the same path after the check; magic: the loop entered, the word cleared).
  The flash command that first carries it states that plainly. Recovery without the cable: the Teensy (`dfu2` / `bl yes`, plan/33) -- wired
  before the first install of this code.
* The first install of the new code still goes over today's fragile OTA path (retry if needed; or SWD). From then on updates use the mode.
* **Fail-safe by construction:** the magic is consumed on entry; every exit is a reset into the normal app; the vendor bootloader and its
  partition table are not touched (plan/52 stays the alternative, not needed for this).
* **Isolation (plan/55):** the OTA loop and its packet code are tier X (`.cold`, after the hot code, as the receiver's bulk code is); the
  only hot-adjacent change is the entry check, a declared gate at boot. T6 on the build: the hot path's functions at the same addresses
  with the same instructions (`work/elf_isolation.py`).

## Steps

1. **Find the hook.** Trace stock's start-up on the emulator: the first point after the clocks / HFXO / radio power and before the kernel
   starts threads. Record it (address, what is up, what is not) here.
2. **Retained RAM.** Pick the entry word; check it survives a radio-core soft reset (SWD: write, reset, read) and is cleared by a power-up.
3. **The loop** (`fw/mouse/ota_mode.c`, built only with `--ota`): polled radio + today's packet handling made stateless + the copier.
   Unit-run it on the emulator against a scripted receiver (the chain2 model has the receiver's bulk side).
4. **The entry check** + ENTER op; emulated boot both ways (the gate above).
5. **Receiver host watchdog** in `bulk.c`; emulated, then on the receiver (it recovers by itself from a crash loop since beta.4).
6. **Host tool**: the resume logic, the no-progress timeout, EXIT in `finally`.
7. **On the hardware** (Teensy wired): first install over today's path; then the tests below.

## Tests on the hardware (each must end with the new image running, or the old one untouched, without a person)

* A normal update; the rig running the whole time (motion back afterwards).
* The host tool killed mid-transfer -> the receiver back by itself within its timeout; the mouse back in its app after its idle timeout;
  the next `ko1 ota mouse` resumes (only the missing blocks sent).
* The mouse reset mid-transfer (SWD AIRCR, or power) -> the host resumes.
* A deliberately corrupted DATA -> VERIFY refuses, the tool resends, INSTALL only after a pass.
* The receiver unplugged mid-transfer -> the mouse back in its app after its idle timeout.
* A frame-lock build with its freezes (plan/61 s10) as the running app: the update unaffected (nothing of the app runs in the mode).

## Open

* The hook (step 1): how much of stock's start-up must run for the radio (clock tree, HFXO, the radio's power domain, the MPU), and
  whether a point exists before stock's threads where it all is up.
* Whether the mouse's radio address / power / data rate for bulk mode can be set without the link's code having run (today bulk mode
  reuses what the link set up).
* The entry word's place in retained RAM and its reset behaviour (step 2).
