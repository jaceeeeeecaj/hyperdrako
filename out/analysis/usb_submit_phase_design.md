# Aligning the USB submit: design (deliverable E, 2026-10-31)

**Updated by the first measurements: `rxlog_results_20261031.md`.** Poll, processing and drift below were placeholders; the results note replaces them and changes the recommendation: enable the servo at 4 kHz, do not move the band later.

**Do not build this before the data from `README_rxlog.md` exists.** Labels: **V** code, **D** datasheet, **H** inferred, **U** unknown. All numbers come from `work/usb_phase_sim.py` (`out/analysis/usb_phase_sim_results.txt`); its poll position, processing time, tail and drift are placeholders. **No latency gain is claimed.**

## Recommendation

1. **Drop hold-and-release.** It was the original idea (plan/03 step 2, "removes ~62 us"). A report that is ready waits for the poll whether it waits in the endpoint or in the dongle's memory: the poll comes when it comes. Holding moves the same wait to another place and adds a way to miss the poll. In the model it never beat an immediate submit: mean 0 to +2 us at margin 8, and at margin 4 misses of 4 % at 4 kHz and 49 % at 8 kHz. The one thing a hold could give is fresher data merged into the report, which is a different change.
2. **The lever is the frame arrival phase.** Only moving when frames arrive changes the wait, which means the mouse's grid, which means the servo.
3. **First decide what the servo should do at 4 kHz**, your reference rate: today it does not run there at all. Getting a locked phase at 4 kHz is a bigger change in consistency than any target tuning: in the model the spread of the wait goes from about 130 us to about 60..85 us.
4. **Then move the band later, by a measured amount, not a fixed one.** The size comes from `poll phase - processing p99 - a margin`.
5. **Replace large moves by small ones** if the log shows frequent moves. See below.

## Simulation results

Wait from radio END to the host's collect, pooled over 24 start phases, 4 kHz, `poll_offset` 15 us (U), processing 10..30 us plus a 1 % tail to 60 us (U). `band +N` is the servo running with ISR capture, its band moved N us later.

| Drift | Strategy | Mean | p1 | p99 | Spread | Late > 60 us |
|---|---|---|---|---|---|---|
| +2 ppm | stock (no servo) | 88 | 15 | 147 | 132 | 0.1 % |
| | band +0 | 94 | 64 | 125 | 60 | 0.1 % |
| | band +30 | 72 | 34 | 117 | 84 | 0.3 % |
| | band +40 | 75 | 24 | 152 | 128 | 4.1 % |
| | hold, margin 8 | 90 | 16 | 147 | 131 | 0.1 % |
| -2 ppm | stock (no servo) | 86 | 22 | 151 | 129 | 2.0 % |
| | band +0 | 104 | 68 | 135 | 68 | 0 % |
| | band +30 | 80 | 37 | 122 | 85 | 0.2 % |
| | band +50 | 79 | 18 | 151 | 133 | 8.0 % |
| +20 ppm | stock (no servo) | 81 | 17 | 149 | 132 | 5.4 % |
| | band +0 | 71 | 62 | 110 | 47 | 0.2 % |
| | band +30 | 47 | 33 | 107 | 75 | see results file |

What the table says, read in the priority order of C5:

* Tail first: **locking at all** cuts p99 and the spread at every drift; band +0 alone is worse on the mean at small drift and better on everything else.
* The **later band has a cliff**. At +2 ppm, +30 is the best and +40 has lost it: p99 back to 152, late 4 %. With a heavier tail (5 % of frames) the cliff arrives at +30: p99 161. **That edge moves with `poll_offset`, which is unmeasured**, so no fixed number can be chosen from here.
* Drift regime changes the gain by a factor of 2 to 3. The sign is unknown.
* At 8 kHz the band moves bring little and raise misses: reports leave one per poll, and a late one queues behind. **The model's backlog depends on `duty`, unmeasured.** Leave 8 kHz alone until measured.

## Is the stock band wrong for latency?

The task's question. Partly. `d = 75` puts the report about 95 us after the SOF, so it is collected by the next microframe's poll with room to spare: it is a **robust** choice, and it leaves about 30..40 us of the wait on the table if the poll is early in the microframe (H; `poll_offset` U). Band and set point look designed against missing the poll, not for the lowest latency (H: from the arithmetic; no document).

## The change

Three pieces, in order. Each stands alone and defaults to stock.

**Step 1, the servo at the user's rate.** Remove the gate at `0x23001F48` (`cmp r3, #0x80`), for 4 kHz only. Dongle only. It starts TIMER131 and the state machine, and `0xAA` begins to reach the mouse at 4 kHz, which stock has never done from a cold link. So this is a behaviour change on the air and must be a setting, default off. Needs the settings path to the dongle: group 6 again, in RAM, lost at power off, which is the safe default.

**Step 2, the band.** Move the SOF reference, not the arrival: the RXABSSOF function in the USB interrupt (flash tail, `ra.sof_lines`) adds a shift to CC1 after the capture, mod 250 (capture registers are writable; the next capture overwrites them, H: to be confirmed in the first test). `cur` and `prev` then carry the shift, so `d` reads `shift` us lower and band, set point and `d > 124` rejection all move later by `shift`. That is what `measure_shift` models. It needs no edit in the RAM block, which `bl` cannot reach from the tail anyway. About 20 bytes, level 4. Shift held in RAM, default 0 = stock. Size: `poll_phase - processing_p99 - margin - 75`.

**Step 3, small moves (only if the log shows frequent large moves).** Today a mouse that is slow against the host gets a 123 us stretch per correction, each a phase step for the read lock (L1). A stretch of 1..4 us would do the same work near the set point, with **a stock mouse**, for a mouse that is **fast** against the host: `byte` is added as is. A slow mouse cannot be shortened: the byte is unsigned. Options then: keep the large step, or a mouse patch that reads the byte as signed. That needs a pair change, and a mouse that accepts it first.

Hook points: `0x23001F48` (start gate, in the RAM block: a one-instruction edit, since it cannot branch to the tail), the RXABSSOF function (band), `0x230021CE` / `0x230021AA` (byte, RAM block, inline only), mouse `0x230021A2` (apply, step 3 signed only). Code space: under 100 bytes in the free part of the page (`0x0E0C833E..0x0E0C9000`, ~3200 bytes free after RXTIMELOG); no new RAM beyond a shift byte, in RAM whose ownership the probe has settled.

**Do not add COLLECT to the loop yet.** The first version sets the shift from a measurement by hand. A live poll estimate in the loop is a second servo on top of a servo that may hunt; it comes only if the poll phase turns out to move.

## Failure modes

| Failure | Effect | Answer |
|---|---|---|
| Poll phase not stable (host, hub, other traffic) | A fixed shift lands past the poll: wait jumps by 125 us | Measure on several ports first; stay ≥ the p99 of its movement away |
| Report after the poll | One microframe late: a +125 us outlier | Margin from the measured processing p99, not its mean |
| Tail heavier than modelled | The cliff comes earlier | The tail is the first number to read in the log |
| USB suspend / resume, SOF stops | `cur` stays 0xFF: stock's blind +50 fires at each frame | Stock behaviour; with no USB the mouse's frames have no use anyway. Keep it |
| 8 kHz link, then 4 kHz, same power cycle | State 3 with a stopped timer: blind +50s only | Reset `sof_state` when the link drops, if step 1 is built. Needs a hook at `sof_timer_stop` |
| Several HID interfaces | hid_1 and hid_2 have no `sof` callback (V), and bit 18 of GINTSTS is any IN endpoint: a keyboard-style report on hid_1 looks like a poll | Filter COLLECT by DAINT if COLLECT ever joins a loop; today the decoder takes the first per frame |
| Grid move lands on the read lock (L1) | Phase step: a late read | Watch `ko1 e2e`, syncstat. This is why step 3 exists |
| Servo starts where it never ran before | Unknown mouse-side effect at 4 kHz, from a cold link | Setting, default off. Syncstat build for the first test. RAM-held, so a replug restores stock |

**Degrading:** every setting is held in RAM and defaults to off, so a replug is stock. If the SOF interval check fails, the state machine stays out of state 3 and the servo is silent (V, existing behaviour). A step 1 build with no valid SOF sends nothing beyond stock's own +50.

## A/B test plan

Before anything:

1. RXTIMELOG at 4 kHz and 8 kHz, cold link each (`README_rxlog.md`).
2. Test the 8 kHz gate on the existing SYNC build: replug, link at 4 kHz, `ko1 cfg syncstat --seconds 60` while moving. Expect 0 corrections. Switch to 8 kHz and back to 4 kHz without replugging, repeat. Expect value 50 only. That proves or kills the re-reading in `sof_servo.md`.
3. Syncstat at 8 kHz on RXABSSOF and on RXABS: tells whether the 8 kHz moves predicted for RXABSSOF exist.

Then, one change at a time, same mouse, same surface, same port:

```
sudo ./ko1 e2e smoke --label baseline-4k
# flash or enable step N
sudo ./ko1 e2e smoke --label stepN-4k
./ko1 e2e compare e2e_results/*baseline-4k*.json --vs e2e_results/*stepN-4k*.json
```

Run each at least three times, swapping the order. `ko1 e2e` measures regularity, not latency: expect a better late share and p99 interval at step 1, and no change at step 2. Step 2's gain must come from the log: `radio ISR -> host collected` mean and p99, before and after. Pass needs: late share no worse, lost reports no worse, p99 of the dongle stage no worse, **then** the mean. Any regression in tail or loss rejects the step, whatever the mean did.
