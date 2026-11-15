# The radio link: what the stock firmware programs, what the nRF54H20 RADIO offers, and what is left on the table (2026-11-11)

Labels: **V** read in the code (FWIR `touch` / `asm` on the stock images), **M** measured on the user's hardware (repo logs), **D** vendor data
(the hal_nordic `nrf54h20_radiocore.svd`, the Zephyr devicetree, Nordic pages), **P** other public source, **H** inferred (reason given), **U** unknown.
Companion to `state_review_20261111.md`. Nothing here was built or flashed.

## 1. What the link runs today (V, both ends identical unless noted)

Register names from the radio-core SVD (`RADIO_S` at `0x5302C000`); values resolved by `work/fwir.py touch RADIO` on the stock images.

| Register | Value | Meaning (D) | Where (V) |
|---|---|---|---|
| `MODE` 0x500 | `0x9` | **Nrf_4Mbit_0BT6**: Nordic proprietary 4 Mbps GFSK, BT 0.6, h 0.5 | link init: mouse `0x0E071EA4`, dongle `0x0E0B45E8` |
| `TXPOWER` 0x710 | `0x1C` data and ACK TX, `0x18` init / some ACK-handler paths, `0x03` in the pairing/search path | **+8 dBm** in use, +4 dBm, -20 dBm; **maximum `0x1F` = +10 dBm** | mouse `slot_start_tx`, dongle `radio_isr`; `rf_rx_recv` on both |
| `TIMING` 0x704 | `1` | **fast ramp-up** (~40 us TXEN/RXEN -> READY, P: Nordic datasheets; legacy ~130..140 us) | link init |
| `PCNF0` 0xE20 | `(1 << 24) \| 6` | 6-bit LENGTH, no S0/S1, **16-bit preamble** (PLEN chosen from MODE) | link init `0x0E071F0A` |
| `PCNF1` 0xE28 | `0x01040040` | MAXLEN 64, **4-byte base address** (+1 prefix = 5 bytes), big-endian, **whitening off** | link init |
| `CRCCNF` / `CRCPOLY` / `CRCINIT` | `2` / `0x11021` / `0xFFFF` | **CRC-16 CCITT**, address included | link init |
| `TXADDRESS` / `RXADDRESSES` | 2 / bit 2 (data link); 0 / bit 0 then 1 / bit 1 (pairing path) | logical address 2 for the link | init, `rf_rx_recv` |
| `FREQUENCY` 0x708 | per hop, `2400 + n` MHz (D: bits 0..6, MAP 0) | the 5-entry hop table from the dongle's connect frame (V: mouse `0x0E087DD2` copies it to `hop_table` `0x2300B3A0`) | `0x23001CA8` (mouse) |
| TX -> RX turnaround | `PUBLISH_PHYEND` -> DPPI ch4 -> `SUBSCRIBE_RXEN` | hardware turnaround, no CPU (radio_window.md) | `0x0E0720D0` |
| `SHORTS` 0x400 | set per state | READY_START etc. | many |

On air, one motion frame: 16 preamble + 40 address + 6 length + ~48..56 payload + 16 CRC bits = **~126..134 bits = 32..34 us at 4 Mbps** (H from the
format above and the frame layout in plan/02). With two 40 us ramps and a short ACK (~20..26 us) one exchange takes ~100 us of the 125 us slot (H).
That is why the link must run 4 Mbps: at 2 Mbps the same exchange needs ~150 us and no longer fits an 8 kHz slot (H, arithmetic).

**Never used anywhere in either image (V: no access found by FWIR):**
`TASKS_RSSISTART` / `RSSISAMPLE` (and the `ADDRESS_RSSISTART` shortcut), `TASKS_EDSTART` / `EDCTRL` / `EDSAMPLE` (energy detect), `TASKS_CCASTART` /
`CCACTRL` (clear-channel assessment), `TIFS`, `EVENTS_CRCERROR` as a statistic, the bit counter (`BCSTART` / `BCMATCH`), device-address match
(`DAB` / `DAP`), antenna switching (`PSEL.DFEGPIO`, `SWITCHPATTERN`), and the TX power above +8 dBm.

## 2. What the hardware can do that the firmware does not (D: SVD field definitions)

| Capability | Registers | What it gives | Cost / limits |
|---|---|---|---|
| **Per-packet RSSI** | `SHORTS.ADDRESS_RSSISTART`, `RSSISAMPLE` (7 bits, read as positive -dBm) | received level of every frame (dongle) and every ACK (mouse), for free in hardware | a read at END in the radio ISR (a few instructions); valid only in RX after READY and START (P: Nordic RSSI chapter). No RSSIEND event on nRF54 (P) |
| **Energy detect** | `TASKS_EDSTART`, `EDCTRL.EDPERIOD` (4 us steps, default 128 us), `EDCNT`, `EDSAMPLE` | channel occupancy **without transmitting**: the scan the user asked for in plan/04 | the radio must be in RX on that channel; a channel change costs a disable and a ~40 us ramp (P) |
| **CCA** | `CCACTRL`, `CCASTART`, shortcuts to TXEN/DISABLE | listen-before-talk | adds latency to every send; wrong tool for a mouse (H) |
| **+2 dB TX power** | `TXPOWER = 0x1F` (+10 dBm) | +2 dB signal-to-interference | more TX current (nRF54L15 for scale: 4.8 mA at 0 dBm, 9.8 mA at +8 dBm, P; the H20's own table: U) |
| **CRC-24** | `CRCCNF.LEN = 3`, a 24-bit polynomial | 256x fewer undetected corrupt frames | +8 bits = 2 us air; both ends must change together |
| **4 Mbps BT 0.4** | `MODE = 0xA` | narrower spectrum, more inter-symbol interference; sensitivity effect not published (P: DevZone) | both ends; only as an A/B with data |
| **Whitening** | `PCNF1.WHITEEN`, `DATAWHITEIV` | breaks long 0/1 runs | Nordic: no performance improvement for ESB (P); both ends; **not recommended** |
| **Lower rates** (2 / 1 Mbps, LR) | `MODE` | ~3 dB better sensitivity per halving (H: noise bandwidth) | do not fit a 125 us slot (section 1) |
| **Antenna diversity** | `PSEL.DFEGPIO`, `SWITCHPATTERN` | switch between antennas | needs a second antenna and a switch on the board: U, very likely absent |

## 3. What the hardware logs already show about the link (M)

**The hop sets.** `ko1 cfg rxservo fine watch --raw` records the dongle's `FREQUENCY` at each sample. Distinct values per run:

| Run | Channels seen (MHz) | Changes between ~41 ms samples |
|---|---|---|
| `v7_4k.json` (10 s) | 2406, 2415, 2429, 2455, 2477 | 9.5 /s |
| `v8_4k.json` (30 s) | 2406, 2415, 2429, 2455, 2477 | **16.7 /s** |
| `v8_8k.json` (30 s) | 2407, 2415, 2444, 2455, 2474 | **19.6 /s** |
| `v9_4k.json` (5 s) | 2404, 2459, 2474 (one channel held for most of the run) | 0.4 /s |

* The link hops over **5 channels chosen per link by the dongle**, spread over 2404..2477 MHz. They are **not** the 39-entry table (2411..2473 in 13
  clusters of three) that plan/04 assumed; that table feeds the pairing/search code (V: every `x mod 39` site indexes it, `0x0E0B4B5C`,
  `0x0E0C51E6`, `0x0E0C588E`). Where the dongle draws the 5 link channels from is **U** (next step 1).
* Hop activity differs by **~50x between sessions** (0.4 vs 16..20 changes per 41 ms sample, a lower bound on hops/s because of the sampling). The
  stock rule hops after 4 slots in a row without an exchange (V, README_stats), so a high rate means runs of lost exchanges. The RF environment, not
  the firmware, changes between those sessions (H), and with it the feel.
* **Wi-Fi overlap.** 2.4 GHz Wi-Fi channels 1 / 6 / 11 are centred at 2412 / 2437 / 2462 MHz and 20 MHz wide (P, IEEE 802.11 channel plan), so they
  cover about 2402..2422, 2427..2447 and 2452..2472 MHz. In the 4 kHz set, 2406, 2415 (ch 1), 2429 (ch 6) and 2455 (ch 11) sit inside them; only
  2477 is outside. In the 8 kHz set, four of five again. Which channel the user's router uses is **U**; usually only one is busy.
* **Link budget (H, arithmetic).** Free-space loss at 1 m and 2.44 GHz is ~40 dB. With +8 dBm and 10..20 dB of hand/body/antenna loss the dongle
  sees roughly -42..-52 dBm. Sensitivity at 4 Mbps is not published; scaling Nordic's 1 Mbps figure (-99 dBm, D) by the 4x bandwidth gives about
  -93 dBm. That is **~40 dB of margin**: at desk distance the link is limited by interference, not by signal. +2 dB of TX power changes little; the
  channel choice and the noise around the dongle change a lot.
* **Noise at the dongle.** USB 3.x links radiate broadband noise into 2.4..2.5 GHz; Intel documented wireless-mouse lag near a USB 3.0 drive and a
  noise-floor rise of nearly 20 dB (P, Intel white paper, figure via secondary summaries). The dongle sits on the PC's USB.
* The 3.5 % unacked sends at 4 kHz (M, plan/04) and the 10.7 ms dropouts (state_review s4.1) are the costs. Whether the dropouts are failed hop
  re-acquisitions is **U**; section 5 step 3 tests it.

## 4. Opportunities, ranked by expected effect on the measured problems

| # | Change | Where | Expected effect | Cost / risk |
|---|---|---|---|---|
| 1 | **Placement**: dongle on an extension, away from USB 3 ports, drives, hubs and the PC case; router's 2.4 GHz channel noted (or 2.4 GHz off if all clients use 5 GHz) | none | the largest single lever when the link is interference-limited (P, H) | zero; measure with the hop meter (section 5 step 2) |
| 2 | **Link telemetry (dongle)**: per channel, frames OK, CRC errors (`EVENTS_CRCERROR`), and the RSSI of good frames (`ADDRESS_RSSISTART`, read `RSSISAMPLE` at END); a `ko1 cfg` command to read it | dongle radio ISR | no behaviour change; tells weak signal (low RSSI) from interference (CRC errors at good RSSI) from absence (no ADDRESS), per channel | a few instructions per frame in the radio ISR (level 1); RAM for ~5 x 3 counters (the v8 block at `0x23028000` has room, sof_sync_research.md) |
| 3 | **Dongle-chosen channel set** (AFH-like): the dongle already decides the 5 link channels and sends them in the connect frame; choose them away from the busy Wi-Fi channel (first a fixed set from a setting, later ranked by ED) | dongle only | removes the overlapped channels; Bluetooth's AFH does the same by PER / RSSI classification (P) | one site once the generator is found; the mouse copies whatever it receives (V), so no mouse change; keep >= 3 channels spread over the band so one interferer cannot take them all |
| 4 | **Energy-detect scan** at power-on / link-up and while the mouse sleeps: `EDSTART` with EDPERIOD 128 us per channel, all 78 channels in ~13 ms plus ramps | dongle only | a channel table without transmitting (plan/04's request) that feeds item 3 | must not run while the link is up and busy; ~40 us per channel change (P) |
| 5 | **TX power +10 dBm** (`0x1C` -> `0x1F` at the TX sites) | both ends, one immediate each | +2 dB SIR; matters only if item 2 shows misses at marginal RSSI | battery on the mouse (TX at ~34 us per 250 us at 4 kHz, ~13 % duty, H); H20 current table U |
| 6 | **CRC-24** | both ends, matched pair | integrity: with CRC-16 about 1 in 65,536 corrupted frames passes; a passed corrupt button byte is a phantom click (H: standard CRC bound, real corruption rate U) | +2 us air (fits); breaks pairing with a stock end, so a matched pair with a fallback |
| 7 | Hop policy: hop on N consecutive CRC errors as well as on silence; re-acquire faster after a hop | both ends | shorter outages, if item 2 and section 5 step 3 show the 10.7 ms gaps are re-acquisition | protocol work, plan/04 stage B and AGENT_TASK_wireless_link |
| - | Not recommended: whitening (no gain, P), CCA (adds latency), slower PHYs (do not fit the slot), BT 0.4 without data (direction unknown), antenna diversity (hardware) | | | |

## 5. Next steps, cheapest first

1. **Find the link-channel generator in the dongle** (static, no device): the connect-frame builder that writes the bytes the mouse reads at
   `0x0E087DD2` (frame offset `0x49..`). Record in `work/fwir_symbols_dongle_rad.txt`. Decides whether item 3 is one site.
2. **Hop meter, no new firmware.** On a fine dongle, `ko1 cfg rxservo fine watch --seconds 30 --raw X.json` already logs `FREQUENCY`; changes per
   second is a link-health number. Compare: dongle on the PC's rear USB vs on an extension cable 1 m from the PC; the router's 2.4 GHz channel noted;
   2.4 GHz Wi-Fi off for one run. Three runs each, order swapped. Also run `python3 work/e2e_gaps.py` on e2e runs of each placement.
3. **Correlate the 10.7 ms dropouts with hops.** Run `ko1 e2e smoke` and the watch at the same time (or `ko1 cfg stats` on the main legacy build for
   `hops`, `no_ack`, `link_lost`); a dropout that coincides with a burst of channel changes is a hop re-acquisition.
4. Build item 2 (telemetry) as a default-off diagnostic dongle variant, with the plan/09 kit (real-code checker, model, mutations, write guard).
5. Only with item 2's numbers: item 3 (channel set), then item 5 or 6.

## Sources

* nRF54H20 radio-core SVD (register map and field encodings): https://github.com/zephyrproject-rtos/hal_nordic (`nrfx/bsp/stable/mdk/nrf54h/nrf54h20/nrf54h20_radiocore.svd`)
* nRF54H20 product page (up to +10 dBm TX, -99 dBm at BLE 1 Mbps, 4 Mbps proprietary): https://www.nordicsemi.com/Products/nRF54H20
* Nordic, interframe spacing and fast ramp-up (nRF54 family): https://docs.nordicsemi.com/r/bundle/ps_nrf54lm20a/page/radio.html-ifs ; RSSI chapter: https://docs.nordicsemi.com/r/bundle/ps_nrf54lm20a/page/radio.html-rssi
* DevZone: 4 Mbps BT 0.6 vs 0.4: https://devzone.nordicsemi.com/f/nordic-q-a/115068/what-is-the-difference-between-the-nrf_4mbit_0bt6-and-nrf_4mbit_0bt4-in-nrf54l15-radio-mode ; frequency switching: https://devzone.nordicsemi.com/f/nordic-q-a/118919/nrf54l15-2-4g-frequency-switching-time ; RSSI on nRF54L: https://devzone.nordicsemi.com/f/nordic-q-a/118460/rssi-sampling-on-nrf54l ; ESB whitening: https://devzone.nordicsemi.com/f/nordic-q-a/42804/enabling-data-whitening-for-esb-data-communication ; TX current nRF54L: https://devzone.nordicsemi.com/f/nordic-q-a/122221/about-tx-current-consumption-in-nrf54l/540549
* Ezurio, ESB with the 4 Mbps PHY (sensitivity traded for rate): https://www.ezurio.com/documentation/enhanced-shockburst-esb-with-4-mbps-phy-on-the-bl54l15-1
* Bluetooth AFH channel classification (PER / RSSI, minimum channel counts): https://mathworks.com/help/wlan/ug/noncollaborative-coexistence-modeling-between-bluetooth-bredr-le-and-wlan-networks.html , https://www.everythingrf.com/community/how-bluetooth-avoids-wi-fi-interference-adaptive-frequency-hopping-and-coexistence-explained
* Intel, USB 3.0 RFI impact on 2.4 GHz devices: https://www.intel.com/content/www/us/en/content-details/841692/usb-3-0-radio-frequency-interference-impact-on-2-4-ghz-wireless-devices-white-paper.html
