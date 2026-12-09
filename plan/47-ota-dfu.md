# 47 -- firmware over the air: the mouse updated through the receiver (plan, 2026-12-05)

The user: "what would it take to build out a DFU bootloader that can receive firmware over air from the receiver". Plan only; nothing built.
Labels: V verified, H inferred, U unknown.

## The principle: no new bootloader

The vendor's USB bootloader (373E:B06A, `ko1 fw`) stays exactly as it is. The update runs inside our application: it receives the image,
checks it, and writes it over itself from RAM. A failed or interrupted update leaves at worst a broken application, and the cable rescue
still works: the boot selector (wheel + both side buttons at power-up, plan/33) or SWD (the Teensy). So an over-the-air update is never a
brick risk, and nothing new runs before USB (the brick rule's concern does not arise).

## The path

```
host --(USB, vendor HID, 64-byte chunks)--> receiver --(radio, bulk mode)--> mouse: staging -> verify -> RAM copier -> reset
```

1. **Host -> receiver.** A new vendor command (group 6, a free code) carries `{offset, length, chunk, CRC}`; the receiver relays and does not
   keep the image. `ko1 ota mouse FILE.hex`: the image's address range checked against the mouse's (`0x0E067000..`), its hash sent first,
   the chunks, then "commit". Resumable: the mouse reports the highest contiguous offset it has.
2. **Receiver -> mouse: a bulk mode.** Today the downlink rides in ACK payloads, ~5 bytes a slot (V, plan/20 S2): ~155 KB would take 30 s
   or more. In bulk mode (entered by a downlink item, like 0xAE; left by timeout or "commit") the mouse sends no motion and listens
   continuously; the receiver sends full frames (up to 64 bytes, MAXLEN, V: radio_link_capabilities.md) at 4 Mbit/s, each acknowledged
   with its offset (a lost frame is sent again). H: a few seconds for the image with the acknowledgements.
3. **Mouse: stage, verify, copy.**
   * Chunks into a staging area of MRAM behind the current image, if the radio core's partition has the room (U); else straight over the
     application (the cable rescue covers a failure).
   * Verify the whole staged image before anything is replaced: the hash sent first, the product (the image's own manifest), the load
     address and size.
   * The copier: a small function in RAM (our hot-RAM code already runs from RAM, V), interrupts off, erases and writes the application
     region from the staging area, then resets. Power lost during the copy: a broken application, rescued by cable.

## Phase 1: probes before any real work (one diagnostic build, SWD attached)

| # | Question | How | Decides |
|---|---|---|---|
| P1 | Can the running radio-core firmware write its own application region? | erase and write one unused MRAM page inside the application's range from our code (MRAMC, as the stock settings driver does for its pages), read back | **everything**: if the region is write-protected at run time (system controller / SPU settings, as DPPIC133 was, plan/39), no over-the-air update without replacing the bootloader, and that is not done |
| P2 | How much MRAM does the radio core's partition have behind the image (end `0x0E08CBA0`, V)? | the partition's end from the UICR / the system controller's configuration, or reads until a bus error | staging vs writing straight over |
| P3 | MRAM write / erase speed from the radio core | time P1's page | the copy's length, the bulk mode's pace |
| P4 | What the vendor bootloader checks before it starts an application (a checksum, a header, a flag) | its code (the bootloader's image is not in official-firmware: a read through SWD) and a test image with one byte changed, flashed by cable | what the copied image must satisfy |

Stop after phase 1 if P1 fails or P4 shows a check we cannot meet.

## Phases

| Phase | What | Checks | Size (H) |
|---|---|---|---|
| 1 | The probes above | on the mouse, SWD as the safety net | 1-2 days |
| 2 | Bulk mode on both ends | the chain simulator (both firmwares, loss), as --abs was | 2-4 days |
| 3 | `ko1 ota` and the receiver's relay command | the host side against the fake HID devices (tests/fake_hid.py) | 1 day |
| 4 | Staging, verification, the RAM copier | the emulator: the copier on a model of MRAM, power cut at every step (the application broken, never the bootloader) | 2-3 days |
| 5 | Hardware bring-up | with the Teensy attached; the first updates of an identical image | 1-2 days |

## Rules

* The vendor bootloader is never written, by anything.
* The image is verified completely before the first byte of the application is erased.
* The copier runs from RAM with interrupts off and touches only the application's range (checked in code, not only by the host).
* The receiver is not updated this way (it is on USB and has its own DFU; it has no rescue, so nothing new for it).
* Off by default: a build flag (`--ota`) on both ends until phase 5 has run.

## Open

* Whether the receiver needs to hold more than a frame (the host's USB pace against the radio's): measured in phase 3.
* Signing: not planned (one user's devices); the hash covers integrity, not authorship.

## Phase 1 results (2026-12-09, on the mouse, cable; diagnostic build `KO1_MOUSE_OTAPROBE=1`, `work/ota_probe.py`)

* **P1, writes: V.** The running radio core writes MRAM with plain stores (stock's MRAM driver, `mram@e000000`, is memcpy + DMB, V): behind
  the image (0x0E08D000, 0x0E0C0000, 0x0E0FFFF0) and inside it (a manifest line), no bus fault, read back, restored. A write survives the
  radio core's own soft reset.
* **The vendor bootloader has two slots: V.** Primary 0x0E067000 (runs), secondary **0x0E106000** (+0x9F000, the same size): a byte-for-byte
  copy of the flashed image (22 sampled words: primary = secondary = the file), stale bytes mirrored too. A `ko1 fw flash` writes both.
* **The bootloader copies secondary -> primary when it runs: V.** A line changed in the primary is put back by an `enter-bl` / `exit-bl`
  round trip (it looked like "writes do not persist" at first); a line changed in the **secondary** shows up in the primary after the round
  trip, and the app boots with it. The copy is blind: no hash or CRC of the image is checked (the changed line broke only the manifest's own
  CRC). Stock's settings (0x0E1A7000) are not touched by it (lod-mm survived the round trip).
* **The bootloader does not leave by itself with a USB host: V** (still `b06a` after 90 s without `exit-bl`). Without USB (wireless, on
  battery): U, not testable here (the battery is disconnected). When the copy happens (at entry or at `exit-bl`): U.
* P3 (speed): DWT's cycle counter does not count on this core (0 cycles); to be timed another way. P2: the secondary slot ends at
  0x0E1A5000 (if it mirrors the primary's 0x9F000), below the settings page 0x0E1A7000: H.

### What it changes in the design

The update is: the mouse writes the new image into the **secondary slot**, verifies it there (a hash over the whole image, sent first),
then restarts into the vendor bootloader, whose own copy installs it. No RAM copier of ours, no erase of the running application: a
transfer cut anywhere leaves the running app untouched (only the secondary is spoiled, and the next cable flash rewrites both). The open
point is the last step without a cable: whether the bootloader, entered with no USB host, copies and starts the app by itself. If it
waits for `exit-bl` like on the cable, a wireless update needs one cable step (or a way to trigger the copy that the bootloader takes
without a host: to be found in its code, 0x0E053000..0x0E066FFF, readable through the peek).

### The vendor bootloader, read (2026-12-09: `work/ko1_dbg.py dump 0x0E053000 0x0E067000`, 80 KB, two passes identical; kept local in
out/analysis/factory/, not committed: vendor code)

A Zephyr app ("usbd_dfu", "CRDRAKO KO-ONE DFU", NCS 3.1.0), DFU over USB HID. Its partition table (0x0E060A00): id 5 bootloader 0x53000
(0x14000), **6 primary 0x67000 (0x9F000), 7 secondary 0x106000 (0x9F000)**, 8 0x1A5000 (0x800), 9 0x1A5800 (0x800), more for the
application core's pair (0x11 / 0x12 near 0x0E1FF000) and 0x10 (0x0E1FD800). V.
* The HID command handler (0x0E05400C): cmd 2 writes at the host's address **+0x9F000** (into the secondary) and sets the persistent flag
  "pending" (state at RAM 0x23000780, saved to a small flash area: +4 = 0xA5A55A5A); cmd 4 (`exit-bl`) flushes the last page, and if
  pending: marks "copying" (+8 = 0x5AA55AA5), **copies 7 -> 6 in 2 KB steps** (0x0E053E28: read secondary, write primary, the whole 0x9F000),
  the application core's pair too when written (0x0E053E90), marks done, resets (0x0E053D70, SYSRESETREQ). No hash or CRC of the image. V.
* The copy has one caller: the exit command. At start-up the bootloader only loads its flags and starts USB (0x0E053AA0): **no install
  without a host's exit command**, and it stays in the bootloader with USB present (90 s seen). V (linear-sweep disassembly; one caller).

### The design, revised

1. Stage: the mouse writes the received image into the **secondary** (0x0E106000), never touching the running primary.
2. Verify: a hash over the whole staged image (sent first), plus the vector table's plausibility, before anything else.
3. Install: our RAM copier copies secondary -> primary in the bootloader's own 2 KB steps, interrupts off, then resets. It writes only
   0x0E067000..0x0E106000 (checked in code).
4. Rescue: also set the bootloader's "pending" flag (its flag area, id 4: to be located) before the copy. Power lost mid-copy -> a broken
   primary, but the secondary is complete and verified: wheel + side buttons at power-up, then `ko1 fw exit-bl`, and the bootloader's own
   copy finishes the install. No reflash needed.
Phase 2 (the radio bulk mode) and phase 3 (`ko1 ota`, the relay) as planned; phase 4 shrinks to the copier and the flag.

## Status and the work left (2026-12-09)

Feasible without a new bootloader; phase 1 is done (above). The flow:

```
PC --ko1 ota--> receiver --radio, bulk mode--> mouse: secondary slot (0x0E106000) -> hash check -> RAM copier: secondary -> primary -> reset
                                                     (the bootloader's "pending" flag set first: a cut copy is finished by `exit-bl` on the cable)
```

| Step | What | Checks | Size (H) |
|---|---|---|---|
| 2 | Bulk mode on mouse and receiver: today's downlink rides in ACK payloads, ~5 bytes a slot (an image would take 30 s or more); full frames, each acknowledged with its offset | the chain simulator, both firmwares, loss | 2-4 days |
| 3 | `ko1 ota mouse FILE.hex` and the receiver's relay command (group 6, a free code); resumable (the mouse reports its highest contiguous offset) | the host side against tests/fake_hid.py | 1 day |
| 4 | The RAM copier (2 KB steps, interrupts off, only 0x0E067000..0x0E106000, checked in code) and the bootloader's pending flag (its flag area, id 4: to be located) | the emulator: the copier on a model of MRAM, a power cut at every step (the primary broken, the secondary intact, the flag set) | 1-2 days |
| 5 | Hardware: the first updates of an identical image, the cable in as the backup | the mouse, then the rescue path tried once on purpose | 1 day |

About a week to the first wireless update. Off by default (`--ota` on both ends) until step 5 has run. The alternative that lets the
vendor bootloader do the install itself (it would need a change to the bootloader, over SWD) is plan/52.

## Built and run on the hardware (2026-12-09)

`ko1 install mouse ... --ota` and `ko1 install dongle ... --ota`; `ko1 ota mouse FILE.hex [--bulk] [--via receiver|wired]`, `ko1 ota status`,
`ko1 ota exit`. All V on the user's mouse and receiver.

**Staging and install (fw/mouse/ota.c).** The image goes into the bootloader's second slot (0x0E106000), is checked whole there (CRC-32 and
the vector table), then a copier run from RAM (MPU off, interrupts off, the watchdog reloaded every 1 KB, its NMI off) copies SEC -> PRI and
resets the radio core. No pending flag of the bootloader is used: a copy cut by power loss needs the cable rescue. MRAM writes from the
radio core: ~0.2..1 byte/us (48 bytes 30..200 us; reads ~20 bytes/us).

**Two transports.**
* The settings relay (no receiver change; group 1 GET 0x96 'O', 32 bytes a request): ~2.3 KB/s, a full image in ~60..80 s. Found on the
  way: a relayed message's 10th piece with its last bit has the header 0xAD (type 5 | last | 10 << 4), the PLL's clock-trim code: the mouse
  took it as a trim (the request lost, the slot clock detuned until the link dropped). In --ota builds a coded item must be a short payload
  (length 3); a message piece is length 6. **The daily --pll builds still have this** (a 37..40-byte settings message). The relay also drops
  trailing zeros, and the mouse sleeps in radio mode while idle: each OTA request resets its idle counter. A piece now answered in the next
  slot (as the coded items).
* **Bulk mode (fw/motion/ota_bulk.h, fw/dongle/bulk.c, fw/mouse/ota.c):** for one update the link's radio and slot-timer interrupts are bulk
  mode's (one flag at their top; nothing else on the hot path). The mouse is armed over the relay (op 9), the receiver started (group 6 cmd
  0x7F); the mouse takes the radio at the receiver's first packet heard in its receive window, before its link would time out, or after 60 ms.
  The receiver sends 53-byte packets (type, seq, 24-bit offset, 48 bytes) from a 32-place ring the host fills over USB, the mouse writes them
  into SEC in its radio interrupt and answers each (a repeated seq gets the same ACK); the receiver resends after 1.2 ms (its slot timer,
  its DPPI to the radio cut, is the clock). VERIFY and INSTALL are packets too. It ends with a reset on both ends: the mouse's install (or
  after 15 s without a packet), the receiver's EXIT. **150 KB in 2.8 s (54 KB/s; ~1 % of packets sent again), the same with every MRAM line
  rewritten**: the host's USB requests are the limit now. Chain simulator (both firmwares): work/bulk_sim.py, tests/test_ota_bulk.py (5 and
  30 % of packets and ACKs lost, install).

Hardware runs: installs over the cable and the relay (full images), bulk mode twice (an identical-code image, then a full rewrite), an abort
(the receiver's EXIT mid-transfer: the receiver back at once, the mouse after 16 s, its running image untouched).
The receiver got its crash log back for this (alone from c5b9e8e: a receiver image that faults at start-up comes up in its bootloader).
