# Battery path and the % step 100 -> 99 (stability task, stage 2 / gate G2)

Image: `54H_mouse_Cpurad_App_v01.09.02.05.hex`. V = read in the disassembly and replayed in Unicorn
(`work/scenarios/battery_replay.py`, `work/scenarios/report_race.py`); H = inferred; U = unknown.

## Where (V)

| What | Where |
|---|---|
| Battery thread | `0x0E06834C`, loop with `k_sleep(0x7A12 ticks = 1 s)` at `0x0E068558` |
| ADC read | `0x0E06818C` (driver call); completion callback `0x0E068154` counts the sample and gives the semaphore |
| Window | 16 raw samples at `0x23004348`; average = sum >> 4 (`0x0E0682C0`, `0x0E0681F8`) |
| Curve | RAM `0x23004428`: 11 x 10 ADC values, 2806 (0 %) .. 3486 (100 %), about 6.8 LSB per %; `.data` copy at flash `0x0E08A284` |
| State | `0x2300A972` (0 fill window, 1 first value, 2/3 running), charger pin GPIO `0x5F938C0C` bit 0 (low = charging) -> `0x2300AE81` |
| % | `0x2300AE82` new, `0x2300473C` published; scaled copy `0x2300473D` = % * 2.5625 (255 at 100 %) |
| 100 % latch | `0x2300A971` |
| Change path | `0x0E068462..0x0E0684C2`: publish, then `0x0E06E608(3)` (report 3 = battery) if `0x2300A974 == 1` (set by `0x0E06811C` when the host/dongle asks for battery reports), dirty flag `0x2300AACE` = 1 |

## What one % step runs (V, replay)

Everything from `0x0E0681F8` (new %), the compare/publish block, `0x0E06E608(3)` (one radio message, type 7 or 4) and
the dirty flag (the next 500-tick poll of `0x0E06BFFC` then sends the status report 9). **No flash write, no
settings save, no sensor script, no mode change, no extra thread.** Steps 100 -> 99 and 99 -> 98 run the same
instructions (the only difference is the 100 % latch block `0x0E06846E..0x0E06847A`, not entered going down).

## Hysteresis (V, replay)

* Discharging (`0x2300AE81 == 0`): the new % can only be lower than the published one (`min`). Plugged in: only higher.
* ADC noise on the 100/99 boundary: with +-40 LSB (6 %) at most 3 level changes and 3 reports in 400 s, never an up-step
  while discharging. H2 (flapping at a step boundary) is **refuted** for the discharge case.
* Plugging and unplugging every 3 s makes the level jump between the charge curve and the discharge curve (67
  changes in 200 s). That needs a flaky cable, not normal use. Charging raw values are not replayed realistically (U).

## Verdicts on the task's hypotheses

| # | Verdict |
|---|---|
| H1 level change runs something heavy | **Refuted** for the battery thread itself: report 3 + dirty flag only |
| H2 flapping at a boundary | **Refuted** when discharging; only plug flapping repeats the path |
| H3 cable -> wireless switch half-initialised | **Not replayed** (the transport thread is not part of this stage) |
| H4 a hook of ours | Not decided by this stage. The user's crashes predate the status extension |
| H5 power hardware | U (needs the reset reason; crash-capture build) |
| H6 receiver | U (needs receiver counters / host USB log) |
| H7 (new) the report builder `0x0E06E608` is not re-entrant | **Confirmed in emulation, small window** (below) |

## H7: the report builder has no lock (V, emulation)

`0x0E06E608(id)` keeps the report ring index in `0x2300AE41` (read, used, incremented at the end) and fills the 8-byte
ring entry at `0x2300AE8C + 8*(idx+2)`. It is called from at least four contexts: the battery thread (3), the
timer function `0x0E06BFFC` (9, 0x19; kernel timer context, preempts threads), the host-request handler `0x0E06811C`
(3) and about 15 settings handlers. `report_race.py` suspends one call after every instruction, runs a second call to
completion, resumes the first:

* **Out-of-bounds write.** At ring index 7 the builder stores 8 (`0x0E06E6A6`), then loads, compares and resets it
  (`0x0E06E6A8..0x0E06E6B0`). A second call inside those 3 instruction boundaries uses index 8 and writes its 8-byte
  entry at **`0x2300AEDC..0x2300AEE3`**, 8 bytes past the ring. That range holds four byte variables
  (`0x2300AEDD..AEE0`) of another module (code at `0x0E0714xx..0x0E0718xx`: it writes peripheral registers and
  uses `0x7A12`-tick timeouts, H: power/LED/transport state). Happens for (3, 9), (3, 0x19) and the reverse.
* **Corrupt report.** Report 9 (92 instructions) preempted by a short report mixes bytes in 76 of 92 positions. Report 9 has
  a single caller (the timer function) and threads cannot preempt that, so this needs a second timer-context
  caller: not seen.
* Probability: the OOB window is about 3 instructions (< 0.2 us) and needs a report call from the timer context at
  that moment, once per 8 reports. Per battery step that is of the order 1e-7 or less. **Real but far too rare to be
  the "occasional" glitch**, unless more contexts call the builder than found here (U).

## What is not known

* The cause of the reported glitches. Nothing found in the battery path explains a crash at 100 -> 99.
* Whether the glitches come from the mouse, the receiver or the link (needs the soak logs: `README_stats.md`).
* Whatever runs concurrently: the replay covers the battery thread only; the radio, sensor and transport threads are
  not replayed.

## Next (needs the human)

1. `ko1 soak` A/B runs (protocol in `README_stats.md`): stock / `AB` against `ABLODLOCKDB`, from 100 % down to 85 %.
2. Stage 3, the crash-capture build (fault handlers record PC/LR/CFSR/reset reason into memory that survives a reset):
   without it a crash and a link drop cannot be told apart from the host. Not built yet: it needs a proven
   reset-surviving location, and a bad choice can brick the mouse.
