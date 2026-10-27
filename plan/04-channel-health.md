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
