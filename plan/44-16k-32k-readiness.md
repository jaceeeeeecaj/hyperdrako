# 44 -- a chain ready for 16 / 32 kHz between the endpoints (research, 2026-12-04)

The user: the endpoints stay what they are (the sensor's SPI read at one end, USB polling at 8 kHz at the other); everything between them
should be able to carry 16 or 32 kHz. Periods: 16 kHz = 62.5 us, 32 kHz = 31.25 us. Labels: V verified (code, register read or
measurement), P published (a source below), H inferred, U unknown.

## The one idea

**Decouple the sample rate from the frame rate and from the report rate.** One radio exchange per sample cannot reach 16 kHz (below). What
can: the mouse samples at 16 / 32 kHz, each radio frame carries every sample since the last one (or cumulative counters), the receiver keeps
the newest total, and the report the host takes at each 8 kHz poll holds motion up to ~31..62 us before the poll instead of up to 125 us.
The host still sees 8 kHz; **what it gains is age**: the newest motion in each report is younger, and the age spread shrinks with the
sample period.

## Stage by stage (today's numbers: plan/39, 8 kHz stream, 2026-12-03/04)

| Stage | Today | At 16 kHz (62.5 us) | At 32 kHz (31.25 us) | Needs |
|---|---|---|---|---|
| Sensor frame | 13.3k-b preset: 75 us frame (V); the chip reaches ~20 k fps (P, not the datasheet) | fresh data at most every ~50..75 us | reads beyond the sensor's frame rate repeat zeros | endpoint (left as is); a 20k preset for 16 kHz |
| SPI burst (7 bytes) | 11.8 us transfer, start at +6.4 after the read interrupt (V) | fits | fits, ~40 % of the period | endpoint; the clock / tSRAD are not public (U) |
| Read path CPU (decode, motion_cb, queue put) | SPI end 18.2 -> queue put 27.6 us median (V) | fits | 27.6 us of 31.25: does not fit as one chain per read at 128 MHz | 256 MHz (plan/39 estimate: ~half the CPU part); a minimal per-read path (accumulate only; queue / frame work once per frame) |
| Phase lock / timers | read and slot timers at 16 MHz, steps 1/16 us (V, --slot16) | ready | ready | a read period of SLOT/2 or SLOT/4 on the same lock (TIMER130 CC0) |
| Radio exchange (frame + ACK) | 4 Mbps GFSK (MODE 0x9), fast ramp-up (TIMING 1, ~40 us P), CRC-16, 16-bit preamble, 5-byte address (V); frame build -> END ~43 us, ADDRESS -> END 21 us (V); one exchange ~100 of the 125 us slot (H) | **one exchange per sample does not fit** | does not fit | batching (below), or a no-ACK stream |
| Receiver END -> arm | 15.7 us at 128 MHz (V; sim 8.2 with the inline arm, which wedged the endpoint: off) | fits once per frame | per-frame receive at 32 k frames/s would be ~50 % of the radio core at 128 MHz (H) | one arm per microframe (the PLL's), the newest total folded in at arm time |
| PLL / host alignment | END held so the arm lands m + safety before the poll (V); penalty 16 us after missed polls (V, open) | unchanged: still one report per microframe | unchanged | the derived set point (plan/39), the penalty fixed |
| Instrumentation | 1024-event rings, wrap + joint stop (e2e_age, 30e74d6) | rings span ~3..5 ms | ~1..2 ms | per-sample stamps in the frame; the sampler (TR_SAMP) for long runs |

## The radio: three ways to carry 16 / 32 k samples

Today's exchange (H from the numbers above): ramp ~19 us after the build, preamble + address ~14 us, payload + CRC ~21 us, then TX -> RX
turnaround and the ACK. ~100 us. The radio is already at its fastest PHY (4 Mbps is the 54H20's top proprietary rate, P) and fast ramp-up.

| Scheme | How | Rate | Loss | Cost |
|---|---|---|---|---|
| **A. Batched frames, one exchange per 125 us slot** (recommended first) | each frame carries 2 (16 k) or 4 (32 k) samples, each with its sub-slot index; or one cumulative counter pair plus the newest sample's stamp | 16 / 32 k samples, 8 k frames | as today: the ACK and the resend in the slot's second half (plan/28) | +4 bytes per extra sample: +8 us air at 4 Mbps (2 extra = +16 us: fits the ~25 us of slack, H); protocol change on both ends |
| **B. No-ACK stream, the radio kept in TX** | frames chained (END -> START shortcut, the radio not disabled between them: one ramp, H for the 54H20's exact shortcut names); cumulative counters (plan/02's absolute positions) so a lost frame is healed by the next; a back-channel slot every N frames for the PLL step, channel and buttons' ACK | a ~26..35 us frame: ~28..38 k frames/s (H) | a lost frame costs one sample's freshness, no resend | the receiver handles every frame (CPU above); buttons need their own reliable path; regulatory duty cycle (U) |
| **C. Shorter exchange** | fast RX <-> TX switching without DISABLED (P: ESB on the 54H20, CONFIG_ESB_FAST_SWITCHING), a shorter address (3 bytes), 8-bit length, a smaller ACK | maybe 2 exchanges per slot (16 k) (H) | per-exchange ACK | the tightest timing; the ISR must finish inside the turnaround (P: a 40 us turnaround leaves the receiver little time, DevZone) |

A gives 16 / 32 k sampling with today's link structure and costs only payload; B is the only one that makes the radio itself run at
~32 k; C buys little over A.

## The host side (the endpoint, for completeness)

* High-speed USB: one interrupt poll per 125 us microframe at most (P); "high bandwidth" endpoints carry up to 3 packets per microframe, all
  taken at one poll (P): batches, not a faster cadence. The 54H20's USB is USB 2.0 high-speed, so the mouse and the receiver are capped at
  8 kHz whatever the chain does.
* A standard HID mouse report has one dx / dy: the OS sums. Several samples per report only help with a custom report and software that
  reads it (a measurement tool; no game).
* So at the host the 16 / 32 k chain shows up as **age** (the newest motion in the report is younger) and a smaller age spread.

## Expected gain (H, to be measured with e2e_age)

At 8 kHz today the motion in a report is between ~120 and ~245 us old (read -> take, median / p99). The sample period sets the floor of the
"motion waited for the next read" part, which the age above does not even count (it starts at the read): a hand movement waits on average
half a read period before it is read. 8 kHz: 62.5 us on average; 16 kHz: 31; 32 kHz: 16. Together with the frame carrying the newest
sample: **~30..45 us younger on average at 16 kHz, ~45..60 at 32 kHz**, plus the PLL penalty (16 us) and the slot-miss tail fixed first.

## Order of work

1. PLL penalty and slot misses (8 kHz, today's chain: the gains do not depend on anything here).
2. Read path split: per read only accumulate (SPI + decode), the queue / frame work once per frame; measure it at 256 MHz too.
3. Read at 2x the slot rate on the same lock (16 kHz sampling), frames unchanged: the frame takes the newest total. No protocol change:
   the frame already carries summed motion. Measure the age.
4. Only then a protocol change: A (per-sample stamps in the frame), or B if 32 k on the radio itself is wanted.

## The sensor's SPI (PAW3950DM-T5QU datasheet v1.1, from the user, 2026-12-04)

* SPI mode 3, **fSCLK max 16 MHz** (p. 9, p. 27). tSRAD (address -> first data bit) **1 us**, tBEXIT (NCS high after a burst) **300 ns**,
  tNCS-SCLK 120 ns, tSRR / tSRW 2.5 us between ordinary commands (not inside a burst). Motion_Burst (0x16): up to 12 bytes, order Motion,
  Observation, dX L/H, dY L/H, SQUAL, RawData sum / max / min, Shutter H/L (p. 51); bytes after the first need no gaps (p. 30).
* Read methods: polling, or the MOTION pin's interrupt (Fig. 25), the vendor's own path for a read on new motion (plan/29's onset read).
* **On this mouse (V, read live 2026-12-04):** the sensor's SPIM is 0x5F9A5000 (a global-domain instance), PRESCALER 2, CONFIG 6:
  8 MHz SCK (H: the global domain's 16 MHz peripheral clock / 2; the instances that run faster have their own pins, and the sensor's chip
  select is P2.07). The burst is 7 bytes back to back (address + 6), 7 us on the wire, no tSRAD gap (the vendor's code; the deltas are
  good). Measured SPI start -> end interrupt 11.8 us: ~5 us is the global domain's start and end. **This endpoint stays at ~12 us**; 16 MHz
  would need another SPIM on the sensor's pins (U whether the global instances allow prescaler 1).

## Unknowns to settle on our own hardware (no datasheet needed)

* The radio's real ramp and turnaround on the 54H20: the trace already has the radio events; add READY / TXEN stamps (U).
* The sensor's real limit for back-to-back bursts (tSRAD / tBEXIT are not public, eager_wake.md): read at 2x and 4x the frame rate and
  check for repeated / corrupt deltas.
* The receiver's CPU per frame at 256 MHz.

## Sources

* Nordic ESB on the nRF54H20 (fast ramp-up 40 us, fast switching without DISABLED): https://nrfconnectdocs.nordicsemi.com/ncs/2.9.0-nRF54H20-rc1/nrf/protocols/esb/index.html
* nRF54H20 product page (2.4 GHz proprietary up to 4 Mbps): https://www.nordicsemi.com/Products/nRF54H20
* DevZone, fast ramp-up leaves the receiver ~40 us for its radio interrupt: https://devzone.nordicsemi.com/f/nordic-q-a/125628/strange-behavior-with-esb-driver-fast-ramp-up-on-nrf52840
* USB high-speed: 125 us microframes, up to 3 interrupt transactions per microframe: https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/12411792 ; interrupt interval semantics: https://www.keil.com/pack/doc/mw/USB/html/_u_s_b__interrupt__transfers.html
* PAW3950 frame rate (~20 k fps, secondary source): https://esportsmice.com/sensors/paw3950
* In the repo: out/analysis/radio_link_capabilities.md (the radio's registers), plan/39 (the measured chain), plan/28 (the 8 kHz link),
  out/analysis/eager_wake.md (sensor timing unknowns).
