# Dongle timing log (`RXTIMELOG`, `ko1 cfg rxlog`)

A measurement build for the dongle. It records when each frame reaches the radio interrupt, when its report is submitted, when the endpoint is armed and when the host collects it. It changes no behaviour beyond a small cost per event. Details and evidence: [`out/analysis/rxlog_build.md`](out/analysis/rxlog_build.md).

**Status: checked in emulation only. It has never run on a dongle.**

## Build and flash

```
ko1 patch RXTIMELOG <stock Cpuapp.hex> <stock Cpurad.hex>
ko1 fw --device receiver dump -o receiver_backup --like <stock Cpuapp.hex> --like <stock Cpurad.hex>
ko1 fw --device receiver flash patched_RXLAYOUT_APP.hex patched_RXTIMELOG_RAD.hex --dry-run
```

Back up first, and always flash the pair. Your mouse stays as it is.

Risk you should know about: three of the hooks run on any USB transfer, so also during enumeration. A fault there happens before the host can reach the dongle, and that case has no recovery except the SoC debug port. It passes in emulation; no hardware has run it.

## Measure

1. **Check the RAM first.** Nothing is proven free, and this step only reads.
   ```
   ko1 cfg rxlog probe
   ```
   Use the mouse for a minute and run it again. **If the sum changed, stop**: something else owns that RAM. Do not run `start`; tell me.
2. **Log at your polling rate**, moving the mouse fast and steadily:
   ```
   ko1 cfg rxlog start
   ko1 cfg rxlog status        # records reaches 4080 in a fraction of a second
   ko1 cfg rxlog show --raw run1.json
   ```
3. **See a sweep** over seconds, and the sign of the clock drift:
   ```
   ko1 cfg rxlog start --slow 64
   ko1 cfg rxlog show --raw slow.json
   ```
4. Repeat at 4 kHz and 8 kHz, each after replugging the dongle, so a previous 8 kHz link cannot leave the servo half-started.

`status` shows `sof_state`: 3 means the stock servo is running, 0 means it never started.

## Reading it

| Line | Meaning |
|---|---|
| radio ISR -> dispatcher | Receive interrupt latency |
| dispatcher -> submit | Thread hop plus report build |
| submit -> endpoint armed | Second thread hop, the dwc2 driver |
| armed -> host collected | The wait this work is about |
| radio ISR -> host collected | The whole dongle stage. Look at its p99 and max first |
| collected -> usbd callback | How late the thread-level signal is |
| frame arrival histogram | Where frames land after the SOF interrupt. A single narrow peak is locked; a flat spread means free-running |
| host collected histogram | **The poll phase.** A narrow peak means the host polls at a steady place in the microframe |

Phases are relative to the SOF interrupt, not the SOF edge, so they carry that interrupt's latency.

With `--slow`, compare the phase at the start and the end of the log: if it rises, the mouse is slower than the host; if it falls, faster. Send `run1.json` and `slow.json` back for the design step.

The log stops by itself when it is full. To go back to normal, flash the main dongle build again.
