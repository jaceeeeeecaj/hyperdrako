# Sensor phase, Part 2: MOTION pin, measurement and decision (2026-10-31)

Deliverables 2A and 2C of `AGENT_TASK_phase_alignment.md`. Labels as there. Static reading only. **Nothing here changes behaviour, and no sensor-age figure is measured.**

## 2A. Is MOTION wired and used?

**Result: no code path in the sensor read uses a MOTION input (V). Which pin carries it, if any, is U. One candidate: P2.03 (H).**

Every direct GPIO access in the stock image's lifted code was listed from `out/ir/mouse_stock.fwir`. Port bases `0x5F938000` + `0x200 * port` (table `0x0E085B8C`), `IN` at `+0xC`.

| Access | Where | What it is | Label |
|---|---|---|---|
| `IN` of a given port and pin | `0x0E068664` | The button records' reader; callers are the button paths plus one in the radio block | V |
| P0 `IN` bit 9 | `0x0E06B6C0`, after `0x0E069518` | A power/idle loop with a watchdog, not the sensor path | V, purpose H |
| P1 `IN`, P6 `IN` | `0x0E06A9C4`, `0x0E068144` | Single reads outside the sensor driver | V, purpose U |
| P2 `OUTSET`/`OUTCLR` | `0x0E0705E4`, `0x0E0707F4`, on pins `0x47` and `0x48` (P2.07, P2.08) | Set, clear, set with 1.5 ms waits: reset pulses, not inputs. `0x0E07D948` then polls a sensor register for `0x51`/`0x53` | V, reset H |

The read path has no GPIO access: read timer IRQ 418 -> `paw_tick_op` -> `spi_burst` -> SPI end IRQ 421 (V, FWIR). Its gate is on the motion register's content after the read.

GPIOTE is only configured from the button records at `0x2300452D` (`button_path.md`, V). **Record 4: type 0, P2.03, on a GPIOTE channel, with no entry in the button table.** It is the one interrupt-capable input with no known job. That makes it a candidate for MOTION (H, from elimination only; a spare button footprint would look the same). The record's edges go to the generic handlers; no consumer that ties them to the read was found.

**Cheapest test, no new firmware:** `ABLODLOCKDBPINLOG` already samples P2.03 on every report tick. Flash it, `ko1 cfg pinlog cfg`, `ko1 cfg pinlog start`, move the mouse without clicking, `ko1 cfg pinlog show`. If P2.03 changes with motion and is still when the mouse is, it is MOTION. If not, the pin is not among the 12 logged, and P1.x, P2.x spares need a wider scan.

## 2B. The measurement build: not built, and why

It histograms read tick minus last MOTION edge, so it needs the pin. Building it on a guess spends the scarce space (about 494 bytes in the proven tail) on a logger that may watch a dead input, and a wrong GPIOTE setup could disturb button input. **So 2B is not delivered; it waits for the P2.03 test above.** This is a gap against the task's definition of done.

Design, when the pin is known: GPIOTE IN event -> DPPI -> capture of a free-running timer, so no interrupt and no cost per edge. At the read tick, read the capture and bin `(tick - capture) / 8 us` into a 16-entry histogram, about 16 instructions per read and 32 bytes of RAM in the checked block; `ko1 cfg` command to read it; stray-write guard as in `out/stats_patch.py`.

What the datasheet says it will show (D): with Motion Sync off, which the user's mouse is (user, datasheet notes), the pin goes low whenever the delta registers are non-zero and clears on the read. So an edge marks a frame boundary only on the first frame with motion after a read. At high speed nearly every read interval has motion, which is what the histogram needs; at low speed the samples thin out.

## 2C. Decision

No behaviour change is justified now: the size of the jitter is H (uniform age 0..one frame, 75 us at 13.3k fps), and nothing has measured it.

| Option | Cost | Verdict |
|---|---|---|
| (i) An `fps` preset whose period divides R: 16k fps gives 4 frames per 250 us read, 12k gives 3 | None: a setting, plus `ko1 e2e` A/B | **Do this first if anything.** It does not remove the phase; frame and read then beat at the ppm difference, so the age is near-constant for seconds and wanders slowly. Whether that feels better is unknown. Also check that the presets really give those rates: the datasheet only names the 12k / 20k pair, H |
| (ii) Motion Sync | None: a setting. The user runs it off | The datasheet caps Sync at 1 kHz in the modes it lists and asks for a fixed poll within 2 %; the phase lock moves one read per grid step, and the fine servo would do so 18 times a second by 1 us of 250, 0.4 %. Do not change it |
| (iii) Nudge the sensor side | Not possible | The frame clock is free (U as to any register) |
| (iv) Dithered lead following the frame phase | Needs 2B, a model, and changes the lock block | Only if 2B shows a large age jitter. It also needs a frame-phase signal at read time that may not exist below full speed |
| MOTION -> DPPI -> SPIM START | A redesign of the lock | No: it unpins the read from the radio slot |

**Recommendation:** run the P2.03 test. Do no firmware work on the sensor phase before it. If MOTION is found, build 2B. Until then Part 2 stays ahead of no other item: the coarse-servo A/B and the lead sweep in `plan/14` have clearer returns.

2D is not done, as 2C finds no measured payoff.
