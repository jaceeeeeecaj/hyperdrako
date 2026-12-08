# AGENT TASK: link rates and packets (receiver rate independent of the mouse, packet sizing, receiver latency)

You are working on firmware for the **user's own mouse and receiver** (CRDRAKO KO-ONE, mouse radio core
`54H_mouse_Cpurad_App_v01.09.02.05.hex`; receiver `54H_dongle_Cpuapp_App_v01.09.02.05.hex` and
`54H_dongle_Cpurad_App_v01.09.02.05.hex`, all in `official-firmware/`). Triage and the other tasks:
`AGENT_TASKS_NEXT.md`. Channel management is `AGENT_TASK_wireless_link.md`.

## The requests (verbatim)

> Implement a state to configure the dongle at 4khz or 8khz independent of the mouse to always have fast clicks
> without running the mouse at 8khz

> Figure out if you can have the dongle run 16mhz spi as well if it's wired if not leave it at 8

> Further more optimize the packet size for each polling rate, min maxing crc and payload size etc and ack
> packet size from the dongle for best performance at each polling rate.

> ko-one should be able to do 4khz flat if you get the firmware to sync timers

What each means in firmware:
* **Receiver rate independent of the mouse.** Today the radio slot length is tied to the polling code on
  **both** ends (`README_latency.md`, last table). The request: radio slots at 8 kHz (125 µs), so a click
  waits at most 125 µs for a slot, while the mouse keeps reading the sensor and sending motion at 4 kHz.
  * **Mouse side:** the read timer and motion cadence stay at 4 kHz, but the radio runs 8 kHz slots. Clicks
    and other short packets go in the next slot; motion every other slot. Empty slots cost radio power.
  * **Receiver side:** slots at 8 kHz; USB output either at the motion rate or at 8 kHz with empty reports
    suppressed.
  * State the battery cost (radio on twice as often).
* **16 MHz SPI.** Two candidates:
  * **The mouse's sensor SPI (V: 8 MHz,** motion burst `0x0E06BF3C(0x16, 6)`, `README_e2e_polling.md`). Going
    to 16 MHz saves a few µs per read (6 bytes plus command), only if the PAW3950 allows it (U: check the
    datasheet's maximum SCLK and timing) and the board traces are clean.
  * **The receiver:** its v1.07 thread list has an `SPI_Prepare_Thread` (`AGENT_TASK_dongle_telemetry.md`,
    section 2). It may be code shared with the mouse that never runs, or a real SPI device. Find out first.
  * "If not wired, leave it at 8."
* **Packet sizing per polling rate.** The frame format (preamble, address, header, payload, CRC length), the
  PHY bit rate, and the ACK format, tuned per rate so a frame plus its ACK fit the slot with the most margin
  for a retry.
  * The trade-off to quantify: a shorter CRC means more undetected corrupted frames (wrong motion or a phantom
    click); state the undetected-error rate for each CRC length at the measured error rates.

## 0. Hard rules

1. **Never open a device.** Host tools are tested only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U`.
3. **Stock files are not modified.** Mouse and receiver patches are same-size edit specs, checked in emulation.
4. **Receiver safety gate** (`AGENT_TASKS_NEXT.md`): no functional receiver build before task 3's gate G2, a
   `dump` backup and a verified canary.
5. **Pairs and fallbacks:** a rate or packet-format change needs both ends. A patched mouse with a stock
   receiver (or the reverse) keeps the stock link; the new format is used only after both ends confirm it.
6. **Radio limits:** stock channel set, stock TX power. PHY bit rates and packet formats are limited to what
   the radio supports. A PHY that stock never uses is listed for the user's decision, not chosen silently.
7. **No CRC below what keeps phantom clicks negligible:** state the bound (for example under one undetected
   corrupted frame per N hours at the measured error rate) and keep every profile under it.
8. **SPI above the sensor's datasheet maximum is not allowed.** If the maximum is unknown, the faster clock is
   an experimental, off-by-default setting with a read-back check (a known register read must match).
9. **Timing paths:** instruction budgets in the radio interrupt on both ends; nothing new before link-up.
10. **RAM** on both ends proven unused, every write guarded. Mouse: `0x2300B867` is never written.

## 1. Work plan (in order; each stage ends with a gate)

### Stage 1: map

* Rate plumbing on both ends: where the polling rate sets slot length, read timer, USB behaviour, the 8 kHz
  115/125 µs scheme (`0x0E06C240`), and what the receiver does per rate.
* Frame and ACK formats per rate:
  * PHY bit rate
  * address length
  * header fields
  * payload layouts (motion, click type 7, battery, config)
  * CRC length and polynomial
  * ACK content (empty or payload)
  * airtime and the time left in each slot
* Receiver-side latency: radio ISR → FIFO → forwarding thread (priority −13, `0x23000998` on the receiver) →
  USB submit; USB timing against the host's 125 µs polls.
* SPI: mouse SPI peripheral config (clock divider, mode); the receiver's SPI thread, its peripheral and its
  pins, or the proof that it never runs.

**Gate R1:** `out/analysis/link_rates.md`: per-rate tables of slot timing, frame and ACK formats with airtime;
the receiver latency path; the SPI answers. Every item labelled.

### Stage 2: design (simulated)

* **Decoupled rates:** a mouse mode "radio 8 kHz, motion 4 kHz". Show the click latency gain (worst case
  250 → 125 µs), the battery cost, and how the receiver's USB output behaves (no duplicate or empty reports to
  the host). Also the reverse case if it is useful (radio 4 kHz with motion at 2 kHz).
* **Packet profiles per rate:** payload trimmed to what each rate needs; CRC length per the rule-7 bound; ACK
  minimal or carrying useful data (for example the channel quality exchange from `AGENT_TASK_wireless_link.md`).
  For each profile: airtime, slot margin, retries that fit in a slot, undetected-error rate.
* **Receiver latency:** forward from the radio ISR instead of the thread (saves the thread hop, estimated
  10–30 µs; H), and align the USB submit to the host poll.
* **SPI:** the clock choice per the datasheet answer.
* Use the task-2 harness's two-ended link simulation for timing, where it applies.

**Gate R2:** a written design with the numbers. The user's choices are recorded before building (which
profiles, whether to try a new PHY, whether the faster SPI is worth it).

### Stage 3: build and check (after the receiver safety gate)

* Mouse and receiver specs, each feature behind a setting:
  * `ko1 cfg set radio-rate 4000|8000` (independent of `polling`)
  * `ko1 cfg set link-profile stock|tuned`
  * `ko1 cfg set sensor-spi 8|16` (only if allowed)
* Checks:
  * stock settings bit-identical to stock behaviour
  * all four stock/patched combinations link
  * frame formats round-trip between the real mouse TX code and the real receiver RX code in emulation
  * radio interrupt budgets
  * the SPI read-back check

**Gate R3:** all checks pass; README section with the trade-offs and recovery.

## 2. Test plan for the human

1. Receiver backup and canary (task 3), then the receiver build, then the mouse build.
2. Clicks: with `polling 4000`, compare `radio-rate 4000` and `8000` on click latency (a click-to-photon or
   LED test if available; otherwise `ko1 cfg link` timestamps of button reports).
3. Motion: `ko1 cfg link --rate 4000` with `link-profile stock` and `tuned`, 60 s each.
4. Battery: one soak run (`ko1 soak`) per radio rate, same use, to measure the drain.

## 3. Gates summary (record each in `out/link_rates_report.md`)

| Gate | Passed when |
|---|---|
| R1 | rates, formats, receiver latency, SPI mapped |
| R2 | design with numbers, user's choices |
| R3 | builds checked in every combination |

## 4. Stop conditions

* The receiver safety gate cannot be met: stop after R2.
* Slot length cannot be changed on one end without the other: decoupled rates need a matched pair. That is
  fine with rule 5, so report it and continue; stop only if a stock partner cannot be detected.
* No CRC length shorter than stock meets the rule-7 bound: keep the stock CRC and tune payload and ACK only.
