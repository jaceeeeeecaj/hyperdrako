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
