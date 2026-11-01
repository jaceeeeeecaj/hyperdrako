# Fast end-to-end check (`ko1 e2e`)

Host-only, about 10 seconds, meant to run after every flash or major change so an obvious regression shows up at once.

```
sudo ./ko1 e2e smoke --label clickrx-baseline      # Linux: reads /dev/input, needs sudo; Windows: keep the console focused
sudo ./ko1 e2e smoke --label after-change
./ko1 e2e compare e2e_results/*baseline*.json --vs e2e_results/*after-change*.json
```

**smoke** reads the device state first (firmware versions, polling, DPI, features the build has, every saved setting), then captures the report stream while you move the mouse fast in circles, once and continuously. The capture is cut into **samples** (windows) of `--window` seconds (default 6) of fast steady motion; each is judged on its own. Seconds slower than 25 cm/s are left out, because a tick without motion sends no report and looks exactly like a lost one. The device is not queried during the capture (it would disturb the radio link).

How many samples: it stops after `--min-windows` (default 2) clean samples, about 15 s. If any sample is not clean it keeps going up to `--max-windows` (default 5) to tell a one-off from the usual state. `--windows N` takes exactly N.

Verdict: the pooled numbers (median per metric; worst case for max and p99.9; mean stalls per sample) decide PASS / WARN / FAIL, and a bad sample among good ones gives **WARN: intermittent** with the sample listed, which is the stutter that comes and goes. A majority of failing samples is FAIL. Alone, a sample FAILs on a rate under 90% of the polling rate, any stall (a gap of 20 to 300 ms inside steady motion whose first report afterwards carries the motion that was held up: the link delivered it late) or over 5% late reports, and WARNs over 2% late. The result goes to `e2e_results/<time>_<label>.json`; exit code 1 on FAIL.

**Live feedback.** `smoke` shows one line that updates while it samples, and `ko1 e2e live` shows the same line until Ctrl+C. It covers the last second:

```
[ ok ] 62.4 cm/s  1998 Hz  late   0.2%  bunched  0.0%  p99   530 us  max   1005 us   [sample 1: 4/6 s]
[slow]  9.1 cm/s  too slow to judge (need 25+): move faster
[BAD!] 58.0 cm/s  1710 Hz  late   9.8%  bunched  0.4%  p99  2000 us  max  62000 us  STALL 62 ms
```

Use `live` when you need to move the dongle, a cable or the mouse and watch what changes; it asks the device nothing after the first read, so it does not disturb the link. On a terminal the line rewrites itself; in a log or pipe it prints one line a second. When you stop it, it prints a summary of everything it judged.

A gap of 20 to 300 ms whose next report does *not* carry that motion is reported as a **pause** and is not judged: the hand stopped or turned, or the counts were lost (with absolute positions on, lost counts are recovered, so a real link stall shows as a jump; a stop shows as nothing).

**compare** takes several runs per side and compares the medians, metric by metric, with a noise allowance per metric, and prints which settings or firmware versions differ. Samples inside a file count, and it warns below 4 samples a side: your own link has bad patches of a few seconds that come and go, so one sample is not a measurement.

**slow** (`sudo ./ko1 e2e slow --label NAME`, 30 s) is for small, slow aims with stops and starts, where `smoke` sees nothing: it ignores slow seconds. Reports only come when there are counts, so late and missed mean nothing here. The capture is cut into bursts of motion, and anything over 25 cm/s is left out. Numbers, each against the burst's own local pace:

| Number | Meaning |
|---|---|
| off the polling grid, grid error | Reports that land between ticks. Host timestamps, so the PC adds some of this |
| hitches | A gap at least 5 times the local gap, then one report at least twice the local size: motion held up, then delivered in a lump |
| jumps | One report of 8+ counts and 6 times the local size, with no gap before it |
| direction flips | Sign changes on the main axis. Some are the hand; a rise between two runs is not |
| speed wobble | Median change of speed between 5 ms bins, against the local speed |

It has no pass or fail limits, because there is no baseline yet: the verdict is INFO, or FAIL only when there was too little slow motion. Compare runs with `ko1 e2e compare`, several a side, since hands differ between runs far more than in `smoke`. These numbers also measure the sensor and the surface, not only the link. The thresholds and allowances are first guesses (`ko1_e2e.py`).

Not measured (no common clock, no repeatable motion): absolute latency, tracking accuracy. The thresholds and the compare rules are in `ko1_e2e.py` (`METRICS`, `FAIL_*`).
