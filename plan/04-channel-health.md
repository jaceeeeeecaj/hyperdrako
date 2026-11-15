# 4. Channel health and selection

## What the user wants (their words, condensed)
* A **full, deep scan of the whole band on power-on** (off to on switch), 20 to 30 s is fine; it rebuilds the channel health table, so a cold boot no longer sometimes gets a good channel set and sometimes not.
* Keep a working set of about **16 healthy channels** (best SNR / least interference), stay on them for the whole run, rotate within them using short health checks at each wake-up.
* Rotation rule: pick A (main) and B (backup); on the next wake-up scan C; if C is healthier than A it becomes main and A / B drop to their slots by SNR. The main channel is continuously re-ranked.
* Optional: tied to the power switch so it is a toggle nobody else offers.

## What the code says
* Stock: the hop list is **4 channels chosen from a 39-entry table** with the pairing address (CRC-like code at `0x0E072408..0x0E07244C`, table `0x23004740`, list written to `0x23004768`) (H); hop after 4 slots in a row without an exchange (idle slots count); next channel is the next entry of the list. So the radio has 39 candidate channels in this firmware, not 60 (U: whether 39 is the full set or the stock subset).
* The ACK is the only feedback the mouse uses for hops (`0x23009E90` vs limit `0x23009E8C`, miss counters `0x2300B396/B398/B1FF/B397/B39D`); the dongle has its own symmetric logic (not mapped, `analysis/abs_position.md`).
* Measured misses: **2.3 % of sends at 2 kHz and 3.5 % at 4 kHz are unacknowledged** (each costs a slot: 500 us / 250 us). This is the largest measured tail.

## Design questions
1. **Scan where the interference is: the dongle.** It sits next to the PC and the Wi-Fi radio and is USB powered; packet loss is decided at the receiver. A mouse-only scan measures the wrong place. Plan: the dongle scans (energy detect) in idle moments and at the power-on trigger, keeps the table, and sends the chosen set to the mouse in the ACK slot / a downlink message. The mouse additionally counts misses per channel from its own ACKs.
2. **Can the radio measure energy per channel?** (U) The nRF54H20 radio has an energy-detect task (`EDSAMPLE`); need to find how the stock driver uses the radio, how long one sample takes, and whether a scan fits idle slots without delaying a motion frame. Read the radio driver (`0x0E071xxx`) first.
3. **Power-on trigger**: the mouse booting (link-up event, state 3) tells the dongle to run the deep scan; the dongle runs it while the mouse keeps the stock channels, then both switch to the new set together.
4. **Agreement**: both ends must compute the same next channel. Cheapest path (stage A): keep the stock hop mechanism (4-channel list, hop after 4 misses) but replace *which* 4 channels are in the list with the best 4 by scan, communicated at link-up. Stage B (needs piece 6): rotation of 16 with A/B/C.
5. **Blacklist re-scan**: staggered re-checks of bad channels so they can come back.

## Steps
1. Read the mouse and dongle radio drivers: channel set, how the frequency is programmed, hop list construction, RX window, whether energy detect is already used. (Read-only, notes.)
2. Dongle-side scan primitive + table + `ko1 cfg channels` (read-only: shows quality per channel, from the dongle). No behaviour change.
3. Stage A: best-4 selection at link-up through the existing mechanism; measure unacknowledged-send rate before and after at 2 and 4 kHz (`ko1 cfg stats`).
4. Deep scan on power-on; stage B only with piece 6.

## Risks
High: both ends must agree, a mistake loses the link (recoverable by reflashing, the dongle's recovery rules apply). Link behaviour is only provable in emulation for the code paths, not for the RF environment.

## Finding: the dongle's 39-entry table (read from receiver_backup_rad.hex, 2026-10-28)
Hop-list lookup at `0x0E0B4B64` (table literal `0x23002E80` = flash `0x0E0C6B9C`): 11 12 13 | 16 17 18 | 21 22 23 | 26 27 28 | 31 32 33 | 37 38 39 | 41 42 43 | 46 47 48 | 51 52 53 | 56 57 58 | 61 62 63 | 66 67 68 | 71 72 73 (39 bytes). If the byte is the RADIO FREQUENCY value (MHz above 2400, H, offset `0x708`), these are 13 clusters of three adjacent 1 MHz channels from 2411 to 2473 MHz, 5 MHz apart. Three channels 1 MHz apart see nearly the same interferer (a Wi-Fi channel is ~20 MHz wide), so the real diversity is about 13 independent spots, not 39 (let alone 60). The bytes right after the table (2 30 50 80, repeated) look like the pairing/default list (not checked). Same lookup in the mouse is expected, not yet compared. A scan of 13 cluster centres would cover the table.

### Mouse table and the frequency write (2026-10-28)
* The mouse carries the identical 39-byte table (flash `0x0E08A59C`, followed by `2 30 50 80` twice), so both ends use the same 13 clusters.
* The dongle function `0x0E0B3CA0(mode, ch)` (callers `0x0E0B3DEC/3E50/3EE0/3FE4`) writes `RADIO+0x708` (= FREQUENCY, H). With `mode != 0xF` it writes `ch` unchanged, so the table values are MHz above 2400 (V for the arithmetic, H for the register meaning). With `mode == 0xF` it maps an IEEE 802.15.4 channel 11..26 to `5*ch - 50` (2405..2480 MHz), anything else to 5. Which mode the link uses is not checked.

## Mouse hop mechanics read from the code (2026-10-28)
* The 4-byte hop list at `0x23004768` is built by `0x0E072410..` from the table at `0x23004740` (the 39 bytes; the pairing value picks 4 entries). It is two **sets of two** channels: `list[set * 2 + idx]`.
* The slot setup writes the channel to RADIO FREQUENCY (`+0x708`) at `0x0E0884DE`: `r3 = list[[0x2300B206] * 2 + [r8]]` (`0x2300B206` = the set, `[r8]` toggles 0/1 each slot: `0x2300B3A5` flips at `0x0E089040`). So the stock radio alternates between two channels and changes set after 4 misses in a row (HOPIDX `0x2300A95C`).
* So one pairing uses **only 4 of the 39 channels** and mostly 2 of them. A per-channel miss count therefore has at most 4 entries, and it shows whether the pairing's channels are the problem.
* The ACK decision `0x0E087E90..` (flag `0x2300B208`, state 8 acked / 6 missed) is the natural counting point: its first two instructions (`ldr r2, [pc, #0x80]; ldrb r3, [r2]` at `0x0E087E90/92`, 4 bytes) can be replaced by a `bl` to a function that does the same two loads and then counts.

## Plan: `CHAN` diagnostic build, `ko1 cfg channels`
1. Mouse diagnostic profile (like SYNC and LAT, kept out of the main blob): per list slot `sent` and `unacked` 16-bit counters, a copy of the 4 list bytes (so the tool can show MHz), and the hop count. The STATS block is full (192 bytes: 32 counter words, 12 phase words, 4 lock words); the counters reuse phase words the way SYNC and LAT do.
2. `ko1 cfg channels`: table of the 4 channels (MHz = 2400 + value, per `0x0E0B3CA0`), sends, unacked, rate, and the totals; `--seconds` to watch a window.
3. Measure over a normal day at 2k and 4k. If one channel carries most misses, choose a better set (stage A: replace the 4-channel derivation on both ends so the list is the best 4 of 39); if the rate is the same everywhere, interference is not the cause and channel selection will not help.
Not possible without the radio spec or a scan: ranking the other 35 channels. The first deliverable only judges the 4 in use.

## Hardware result (2026-10-28): the first CHAN counters did not measure what they claimed, and why (corrected 2026-10-29)
First run on a mouse (`ko1 cfg channels --seconds 20`, mouse moving): every send landed in "not in the list" and "unacked" equalled the sends. Reading the radio code at its RAM addresses (`work/ram_dis.py`; a flash-address disassembly gives wrong call targets for the RAM block) shows both assumptions were wrong:
* **The branch at `0x0E087E90` is not "acked vs missed".** It is a step of the ACK handler's state machine that runs in every slot: flag `0x2300B208` set -> state 8, clear -> state 6 (waiting). The ACK handler as a whole is driven by the radio events (`+0x21c`, `+0x208`, `+0x20c`, `+0xe0c`...).
* **The channel is not looked up in the 4-byte list at `0x23004768`.** The hop table is **5 entries at `0x2300B3A0`**, copied from the dongle's connect packet (bytes `0x49..` of the connect frame, `0x0E087DD2`); the current position is `HOPIDX` (`0x2300A95C`), advanced modulo 5 at `0x0E088DD6` when a counter reaches the limit at `0x23009E8C` (the "4 misses"); the set-channel function `0x23001CA8` (flash `0x0E087B04`) writes the value to RADIO `+0x708` (FREQUENCY) and sets `+0x7C`. So `+0x708` was the right register, but the values come from the 5-entry table, not the 4-byte list (whose `[51, 18, 67, 37]` is something else, likely the initial pairing channels).
## Redesigned diagnostic (built 2026-10-29)
`WCHS` runs inside the slot-end wrapper `WRAD`, right after the stock slot-end handler, and classes each slot with the rule the statistics build used on hardware (state 8 before and the previous slot's end state 4 = acked; state 6 or 4 before = missed; else idle), counting against `HOPIDX`. Read with `ko1 cfg channels`: per hop-table entry the acked and missed slots in a window and the % missed. Needs the phase lock on (its default). Mouse build `ABLODLOCKDBTRACKCLICKCHAN[RX]`.
What the numbers will tell: whether the bad patches of your `link` runs sit on one or two of the five channels (interference there) or are spread evenly (then not RF channel quality). Also RADIO FREQUENCY's low byte at the last counted slot is kept beside the table so the table-to-register link can be confirmed.
