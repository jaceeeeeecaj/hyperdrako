# AGENT TASK: receiver (dongle) telemetry for the KO-ONE 8K receiver

> **Progress (2026-10-20):** Stage 2 tooling is done and simulator-tested: `ko1 fw --device receiver`
> (dump / flash / verify / info, protocol taken from the panel source), the `RXCANARY` canary pair, and the
> bootloader-entry mechanism. Hardware steps and one open recovery risk remain. See `out/dongle_stats_report.md`.

> **Status (2026-10-20):** the receiver is now in scope for functional changes too (`AGENT_TASKS_NEXT.md`,
> decisions). This task is task 3 there: its gate G2 (flash, verify, recovery) and the canary are the receiver
> safety gate for every later receiver build, including `AGENT_TASK_wireless_link.md`. Use the shared
> emulation harness from `AGENT_TASK_test_framework.md` when it exists, and fill in the receiver image
> profiles (`out/emu_images/`) and kernel API tables as part of Stage 1.

You are working on firmware for the **user's own receiver** (CRDRAKO KO-ONE 8K receiver, USB `373E:006B`,
bootloader `373E:B06B`). The goal is to count what only the receiver can see on the radio-to-USB path,
and to let `ko1_cfg.py` read and reset those counters, the same way the mouse-side `ABLODSTATS` build
does (see `README_stats.md`). The work runs in stages, and each stage has a stop gate. You **never touch
hardware**: the human flashes and runs everything.

## 0. Hard rules

1. **Never run** any `ko1_flash.py` or `ko1_cfg.py` command that opens a device. You may read, import and
   extend them, and test them only against the simulator in `tests/fake_hid.py`.
2. **Label every claim**: `V` verified in the binary by script (cite address/script), `P` public source (cite
   URL), `H` hypothesis (reasoning plus a falsifying test), `U` unknown. Never promote H to V without a test.
3. **Work on the v01.09.02.05 receiver images** (section 1). The public v01.07.01.14 images are hints only;
   their addresses do not carry over.
4. **Do not modify the stock files.** Patches are same-size, in-place edit specs in the existing
   `patch_spec_*.json` format, applied by `out/apply_patch.py` and checked by independent scripts.
5. **No flashing path, no patch.** Stage 3 (building a patched image) only starts after Stage 2 has proven
   how the receiver is flashed and how it is recovered from a bad image (section 4, G2).
6. Nothing may change what the host sees from an unpatched receiver: reports, descriptors, timing, panel
   protocol replies. The only additions are counters and a hidden read/reset command.

## 1. Inputs

* **Provided** in `official-firmware/`:
  `54H_dongle_Cpuapp_App_v01.09.02.05.hex` and `54H_dongle_Cpurad_App_v01.09.02.05.hex`. The panel lists them
  in `env-models.json` as `Receiver4K8KFWFile_00/01`, folder `TD013`
  (`https://panel.crdrako.com/Config/fwfiles/TD013/<name>`). Record the SHA-256 of both.
* **Hints:** the public v01.07.01.14 receiver images in
  [8e9nQxe/Wireless-mouse-firmware-reverse-engineering](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering)
  (`CRDRAKO/54H_dongle_Cpu{app,rad}_App_v01.07.01.14.bin`).
* **Repo:**
  * `README_e2e_polling.md`: what is known about the receiver
  * `README_stats.md` and `out/stats_patch.py`: the mouse-side pattern to copy (cave, wrappers, read/reset,
    Unicorn checker)
  * `out/apply_patch.py` and `out/verify_patch.py`: the patch pipeline
  * `ko1_flash.py`: the mouse bootloader protocol (class `0xB0`)
  * `ko1_cfg.py`: target 0 = receiver itself

## 2. Known from v01.07 (re-derive everything on v1.09)

* Radio core: image base `0x0E0B1000` (best literal fit), RAM code `0x230007A0..0x230026C0` loaded from
  `0x0E0C44AC`; `.bss` clear `0x230042C0..0x23008414`. Strings: `CRDRAKO KO-ONE 8K RECEIVER`, `usbd_app`,
  `RF_RX_RECV_Thread`, `SPI_Prepare_Thread`, `Protocol cmd process Thread`, `hid_dev_0..2`. The USB device
  (`usbhs@86000`) is on the **radio core**. The app core (`Cpuapp`) holds `lcd_app`, `app_btn` and
  `pic_sched_app` (display, buttons).
* USB: high-speed. Every HID IN endpoint has `bInterval = 1` (descriptors from `0x0E0C6BAF`), so the host
  polls every 125 µs regardless of the polling setting.
* Radio schedule per polling code (RAM `0x230016E4`): the same table as the mouse (slot 500 µs at 1 kHz,
  250 µs at 2 kHz, 2 slots per report).
* SOF lock (RAM `0x230018F0`, called per SOF via `0x0E0BD5C2`): it captures timer `0x5F9A3000` each frame. It
  switches the cycle to 250 ticks if the period reads 0x7A..0x7F, or 1000 ticks if it reads 0x3E5..0x3EA.
* Motion to USB:
  * received motion goes into queue 2 (7 queues × 0x280 bytes at `0x23005DBC`, each created with capacity
    25 × 25-byte entries, init `0x0E0B2214`)
  * the forwarding thread (RAM `0x2300098C`) peeks the head entry (`0x23000BEC`) and sends it as one 8-byte
    report through `0x23000C70`, which sets busy flag `0x23006D2C` and calls `hid_device_submit_report`
    (`0x0E0BFF30` → `0x0E0BFE9C`)
  * the completion path (RAM `0x23000838`) pops the entry and sends the next one
  * nothing is merged or paced
* Link watchdog thread: RAM `0x23001380`.

## 3. What to count (target list)

| Counter | Where (to locate on v1.9) | Why |
|---|---|---|
| frames received OK, by type (motion / button / status / config) | radio RX handler (RAM), after CRC check | baseline rate |
| frames with bad CRC / address mismatch | radio END/CRCERROR handling | radio errors only the receiver sees |
| duplicate frames (sequence/NACK bit unchanged → retransmission) | RX handler sequence check | lost ACKs, the mouse's retries seen from the far side |
| ACKs sent | TX of ACK / payload-in-ACK | |
| motion entries pushed to queue 2 / push refused (queue full) | queue push sites | dropped motion at the receiver |
| queue-2 depth high-water mark | push site | USB-side backlog |
| USB reports submitted / submit refused because busy (`0x23006D2C` == 1) / submit error | `0x23000C70` | host not polling, or slow |
| report-done callbacks | `0x23000838` | |
| SOF count, SOF-lock state changes (250 ↔ 1000) | `0x230018F0` | USB clock sync events |
| link-lost / reconnect events | link watchdog thread | |
| radio slots without a received frame | slot timer handler | idle vs missed slots |

For each counter: give the exact address, the context it runs in (ISR or thread), whether a single writer
holds, and evidence that the site is the intended event (`V` or `H` + test).

## 4. Work plan (do in order; each stage ends with a gate)

### Stage 1: map (analysis only)
1. Load both v1.9 receiver images and find each image base, the vector table, the RAM-code and `.data` copy
   ranges, and the `.bss` range. Disassemble flash plus the RAM code at run addresses (as the scratch tools did
   for the mouse).
2. Re-locate every v1.07 item in section 2 on v1.9 and record differences.
3. Find the RX path: radio ISR → frame decode → per-type dispatch → queue pushes. Find CRC-error handling,
   sequence/duplicate detection and ACK generation. Produce `analysis/dongle_rx_path.md` with a call graph.
4. Find the USB path end to end, including what happens when the queue is full or USB is busy.
5. Find the receiver's own config protocol (target 0 in `ko1_cfg.py`). Pick a hidden command or request
   length that the panel never sends (prove it from the panel bundle if available, otherwise list which
   commands the panel uses and pick one outside them).
6. Find **free code space**: dead code (such as an unused sensor/backend, test thread or debug path) with proof
   it is unreachable. Also find **free RAM**: unused capacity in a fixed-size structure, as the mouse build
   used queue 2 entries 8..23, with proof that no access reaches it.

**G1:** every row of section 3 has an address with `V`, or is listed under open questions with the cheapest
way to resolve it. Cave and RAM have reachability proofs.

### Stage 2: flashing and recovery (analysis plus tooling, no hardware)
1. Determine the receiver's update path:
   * is it the same `0xB0` bootloader protocol as the mouse (`ko1_flash.py`), at PID `B06B`?
   * how are the two images (`ReceiverOneMcuMultiHex = 1`) written: one combined transfer or two?
   * what is verified (CRC, signature), and what happens on a bad image
2. Find out whether the receiver's bootloader survives a bad application image, i.e. whether the device can
   always re-enter the bootloader (button, timeout, USB command handled by the bootloader itself).
3. Extend `ko1_flash.py` with receiver support only if the protocol is shown to be the same. Include `dump`
   (back up the stock receiver flash first) and `verify`. Add simulator coverage in `tests/fake_hid.py`.

**G2:**
* a documented, simulator-tested flash and verify path
* a documented recovery path from a broken application image
* a canary plan: a 1-byte patch in a dead string or padding, flashed and verified before any functional
  patch

If recovery cannot be shown, **stop** and report; do not proceed to Stage 3.

### Stage 3: patch
1. Write `out/dongle_stats_patch.py`, modelled on `out/stats_patch.py`:
   * a counter block in the proven-free RAM
   * wrappers in the cave that count and then run the original code with the original arguments, via table
     pointers or `bl` sites only
   * a read/reset command: length-selected pages of 16 bytes, plus a reset
   * a `check` command that emulates each hooked function on stock and patched images and requires
     identical calls and RAM outside the counter block, plus correct counter movement. It also emulates the
     read/reset paths and runs a reference scan proving nothing else reaches the cave.
2. Make `verify_patch.py`-equivalent gates work for the receiver images: hex layout, byte diff, instruction
   diff, record layout.
3. Produce `out/patch_spec_DONGLESTATS*.json` and the patched hex(es), and add the checksums to `out/SHA256SUMS`.

**G3:** all checks pass. Radio timing paths (anything that runs per slot or per SOF) get only
single-increment hooks. List their added cycle counts.

### Stage 4: tooling and docs
1. `ko1_cfg.py`: `rx-stats` / `rx-stats-reset` (target 0), with deltas, `--log` CSV, `--once`, a clean error
   on stock firmware, and simulator tests. Optionally `stats --both` reads mouse and receiver counters side by
   side.
2. Write `README_dongle_stats.md`: build, canary-first flashing, recovery, counter meanings, limits. Link it from
   `README.md`.

## 5. Gates summary (record each in `dongle_stats_report.md`)

* **G1** map complete, with reachability proofs for the cave and the RAM
* **G2** flashing and recovery shown, plus a canary plan
* **G3** emulation equivalence and counter checks pass, timing cost listed
* **G4** reproducibility: one command regenerates specs, hex and reports from the stock files
* **G5** honesty: every `U` is in an open-questions list with the cheapest resolution

## 6. Stop conditions (report, do not proceed)

* The v1.9 receiver files are not provided: do Stage 1 on v1.07 only, mark every address "v1.07, re-check",
  and stop before Stage 2.
* The receiver images are encrypted or signed so that any change is rejected: report the evidence and stop.
* No recovery path from a bad image can be shown. (Since plan/48: SWD on demand, `rxbl yes`, and the crash log's boot-loop exit.)
* Free code space or RAM cannot be proven unused.
* A hook site runs inside a timing-critical radio window and cannot be made a single increment.

## 7. What the human does afterwards

Provide the two v1.9 receiver hex files, back up the receiver with the new `dump` command, flash the canary
and verify it, then flash the telemetry build. Compare `rx-stats` with the mouse's `stats` and with
`ko1 cfg link` for the same scenarios.
