# 46 -- sleep states, Competition (CE) mode, power without latency (parked, 2026-12-05)

**Status: parked** (user, 2026-12-05). Findings and options below; nothing built. Next step if resumed: option 1 behind a flag, its
latency checked with e2e_age's pulse mode; power needs a USB meter or a battery-drain run on the user's side.


Read live on the user's mouse (source build, cable and radio) and in the PAW3950 datasheet v1.1 (pp. 11, 22-24, 73-77). V unless marked.
* **The sensor never rests.** Every sensor script (startup, mode_b, mode_c, mode_d) ends with 0x40 = 0x83: bit 7, rest disabled. Live:
  0x40 = 0x83, 0x02 = 0x24 (OP_State 00 = Run, gaming mode), idle, wired and radio. **Competition on** (mode_d) writes long rest
  timers (0x77 = 0xFF, 0x7D = 0x0A: Run -> Rest1 after 26 s; 0x79 = 0xFF, 0x7E = 0x77: Rest1 -> Rest2 after 65 s; 0x7A = 0x01: Rest2 period
  4 ms; 0x7B = 0xFF: Rest2 -> Rest3 after 261 s) **and then disables rest again** (0x40 = 0x83, read live): the timers are inert. Off: the
  datasheet defaults (1 s, 10 s, 10 min), inert too.
* **The sensor has no shallow rest.** Rest1's period is 1 ms at least (0x78 >= 1, x 1 ms) and its response is up to 2 x the period: < 2 ms
  (Rest2 < 200 ms / 8 ms at competition's 4 ms period, Rest3 < 1 s). Any rest state costs up to milliseconds on the first motion.
* **Current (datasheet):** Run 1.3 mA in the high-performance setting (1 ms polling), **13 mA in the corded setting (0.125 ms polling, the
  scripts in use)**; Rest1 550 uA, Rest2 11 uA, Rest3 6 uA, shutdown 4 uA. The sensor in Run is the large consumer while the mouse is awake.
* **The CPU sleeps only shallowly.** SCB->SCR = 0x10 (SLEEPDEEP 0): idle is a bare WFI (the C1 of this core), woken in cycles. The SoC's
  deeper "idle with cache disabled" (exit 7 us, minimum residency 1 ms) is linked but never called; at 4 kHz the reads are 250 us apart, so it
  could never apply while awake anyway. The CPU's clock is fixed (256 MHz); `--clock` sets the global fabric (SPI, GPIO, timers, MRAM).
* **The radio** is disabled between idle slots (it ramps every slot anyway: no latency); HFXO stays on while the link is up (no ~800 us
  crystal start). The only deep state is the mouse's `sleep` (5 min): read timer stopped, read path down, woken by the MOTION / button level.

**Middle grounds, by latency cost:**
1. **Event-driven idle reads (no latency cost, H: less):** after N reads without motion, stop the periodic reads and read on the sensor's
   MOTION edge (fw/motion/onset.c, plan/29: the first count at any rate as early as at 8 kHz), with a slow safety read (e.g. 1 ms) for a
   missed edge. The sensor stays in Run, so nothing waits for it; the saving is the read path's (SPI, the fabric, the CPU), not the sensor's.
2. **Sensor Rest1 only after a long pause (once, up to 2 ms):** rest enabled with Run -> Rest1 at 26 s (competition's own timer); the first
   motion after such a pause is up to 2 ms late, every other motion untouched. Saves ~12 mA (13 -> 0.55) while the mouse lies still. A user
   choice, not a default.
3. Not free: a lower sensor frame rate while idle (the first motion waits up to one slow frame: 13.3k -> 4k fps is up to +175 us), or the
   high-performance register set while idle (a set of writes before full tracking).
Measurement: the latency side with e2e_age's pulse mode (isolated movements after pauses); the power side needs a USB power meter or a
battery-drain run (not measurable from here).
