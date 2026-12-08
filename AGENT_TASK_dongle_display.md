# AGENT TASK: dock display engine (scenes, live metrics, host API)

> **Status (2026-11-13):** stage 0 recon done (section 2). **First stage A build exists, checked in emulation, not flashed:**
> `FACE` (`out/display_patch.py`, `out/display/engine.c`, `tests/test_display.py`; dongle feature **`face`**: `--dongle-features=+face`): one baked watch face
> (scrolling animation, big battery %, battery bar, DPI) in the Cpuapp's page tail. Gates A1..A3 (hardware) are next.
> Builds on `plan/archive/tasks/AGENT_TASK_dongle_screen.md` (sections 1, 1b), `plan/archive/tasks/AGENT_TASK_rx_display_layout.md`,
> `out/analysis/status_packet.md`, `out/analysis/rxlog_build.md` (the host command path).

## The request (user, 2026-11-13)

* Render anything on the dock's 128x64 dot-matrix screen: e.g. a fixed looping animation plus a custom watch face
  with battery level.
* Metrics and statistics available in a loop, both to the screen (templates bound to live values) and to the host
  (so the host can render anything and send it back).
* **Hard requirement: it must not touch the hot path or any main interrupt, and must not add load to them.**

## 0. Hard rules

1. Inherited: never open a device; labels V / P / H / U; stock files untouched; edit specs applied by
   `out/apply_patch.py`; receiver safety gate (`plan/archive/tasks/AGENT_TASKS_NEXT.md`).
2. **No hot-path changes, direct or indirect** (user rule, non-negotiable):
   * **Mouse: no change at all.** Its status message (`status_packet.md`) is not made more frequent or larger.
   * **Dongle Cpurad:** no change in phases A and B. In phase C only one hook, in the `protocol_cmd` thread
     (`0x0E0B2D94`, preemptible prio 10; the same place as RXLOG's group 6 hook). The hook only copies the
     64-byte report into a mailbox and bumps a counter. No `basepri`/`cpsid`, no lock shared with a hot thread,
     no wait, **no IPC send** (no new interrupt on either core). Never reachable from the radio, USB, SOF or
     motion roots, or from the cooperative threads (`hid_msg_consumer` -13, `usbd` -8).
   * **Indirect load counts.** Every host feature report is a control transfer handled by the stock USB interrupt
     (the one that serves 8K polling). So: no full-rate framebuffer streaming; host traffic is capped in the
     firmware (rate limiter on the Cpuapp side is not enough: the cost is paid on the Cpurad before the Cpuapp
     sees anything, so the cap lives in the host SDK and is checked by measurement, gate D3).
   * Metrics for the host come from the dongle's cached status block (`0x2F0BFC00`), never from target-2 relays
     (those go over the radio to the mouse).
3. All display logic lives on the **Cpuapp** (screen core, no radio, no USB).
4. Engine code is C, built to a fixed address with a linker script (stage 0 toolchain), and checked in Unicorn
   like every other patch. No hand-written Thumb beyond hook branches.

## 1. Architecture

```
host (ko1 screen / SDK / panel WebHID)          ── capped: ≤ ~4 reports/s steady, paced bursts for uploads
   │ 64-byte SET/GET feature report, target 0, our command range
dongle Cpurad  protocol_cmd thread (prio 10)    ── phase C only: copy to mailbox, ++seq; GET_STATUS answered here
   │ shared RAM mailbox (polled, no IPC)
dongle Cpuapp  lcd_app thread (wakes every 1 ms) ── engine_tick(): STOCK | SCENE | (low-rate) HOST pages
   │ stock framebuffer (8 x 128 B pages) + stock flush (SPI)
OLED 128x64
```

**Modes:** `STOCK` (stock/RXLAYOUT screen); `SCENE` (element list run on the dongle: animations, bitmaps,
widgets bound to variables; needs no host); `HOST` (host-written pages, low rate, keepalive, falls back to the
previous mode).

**Variables (i32 table):** 0..15 mouse status from the shared block (battery, DPI, stage, polling, quality, lock
lead, channel, CE, speed click, profile); 16..31 dongle-side (uptime, clock, link up, screen state); 32..63
host-writable (anything: CPU temp, FPS, ...). A widget renders a variable with an asset font, so "template vs
host" is not either/or: templates work offline, the host can feed numbers cheaply, or render pixels itself.

**Scene elements (planned):** `BITMAP`, `ANIM` (frames, ms/frame, loop), `TEXT(var, fmt, font)`,
`BAR(var, min, max)`, `ICONSWITCH(var, thresholds -> assets)`, `CLOCK(fmt, font)`, visibility/blink by condition.

**Assets and persistence:** phase A/B: baked into the Cpuapp image at build time
(the dongle feature `face`; later faces from a file as its options). Phase C: uploads to Cpuapp RAM (lost on unplug;
the host daemon re-sends). MRAM writes from the app core: not planned.

**Protocol (phase C, draft):** `INFO`, `MODE`, `PAGE_WRITE` (page, offset, data), `PRESENT`, `VAR_SET` (up to ~10
pairs per report), `ASSET_WRITE`, `SCENE_LOAD`, `CLOCK_SET`, `DISP` (contrast 0x81, invert, sleep/wake),
`GET_STATUS` (status block, uptime, mode). Command range: free cmds in a locally handled group (U, stage 0).

## 2. Recon so far (2026-11-13; script: `work/cpuapp_map.py`)

| # | Finding | Label |
|---|---|---|
| R1 | Cpuapp MPU regions (table `0x0E0452D0`): FLASH `0x0E000000..0x0E1FFFFF`, SRAM `0x2F000000..0x2F07FFFF` (512 KB) | V |
| R2 | RAM use: `.data` to `0x2F0010C8`, `.bss` `0x2F0010C8..0x2F003D1C` (zeroed by `0x0E03FC44`), stacks/noinit up to `0x2F0080EB` (initial MSP `0x2F007B60`) | V |
| R3 | `0x0E03D9C4` (libc malloc init) hands **`align8(0x2F0080EB)..0x2F080000` (~480 KB)** to `sys_heap_init` (`0x0E04184A`), heap struct `0x2F00189C`. The struct is referenced only from that init (one literal): **malloc/free are not linked, nothing allocates from it.** | V (refs), H (unused at run time) |
| R4 | So the middle of that arena is free RAM for the engine (framebuffer copies, assets, variables). Stay clear of the heap's init writes: its first chunk header/bucket array at the start and the end marker at the top. Proposed engine RAM: `0x2F010000..0x2F06FFFF` (384 KB). Literal words seen in that range (`0x2F00D042`, `0x2F00F412`, `0x2F00FEAB`, `0x2F01D028`, `0x2F03B179`, `0x2F06E02A`) are odd/unaligned: code-byte coincidences | H (probe: R-gate A2) |
| R5 | Framebuffer and flush: the blit `0x0E03B644` draws through the pixel setter `0x0E03B614`, then flushes all 8 pages: page table `0x2F0005A0` (8 x {3 command bytes, pointer to 128 data bytes}); **the framebuffer is `0x2F001BE2..0x2F001FE1`** (1 KB, page-major, in `.bss` right after the state struct `0x2F001BB2`), GPIO CS/DC helpers `0x0E041702/0E041712/0E04170A/0E0416FA`, SPI write `0x0E03C8A0` (cmd) and `0x0E04344E` (128-byte data) | V (read), U (SPI clock, so the frame time) |
| R6 | `lcd_app` (`0x0E03BF68`): loop `k_sem_take(.., 32 ticks = 1 ms)`, then by state byte calls the redraw `0x0E03BA48` at `0x0E03BF9E` / `0x0E03BFC6` / `0x0E03BFDC`. Those three `bl`s are the engine's hook points | V |
| R7 | Shared IPC block `0x2F0BF000..0x2F0BFFFF` is used by both cores: icmsg structures at `0x2F0BF000..` and `0x2F0BF800..` (sizes `0x20`/`0x25C`/`0x2C` in the table at `0x0E0449F0`), the vendor status block at `0x2F0BFC00..0x2F0BFC0B`. Apparent gaps: `0x2F0BF2AC..0x2F0BF7FF`, `0x2F0BFAAC..0x2F0BFBFF`, `0x2F0BFC0C..0x2F0BFFFF`. Mailbox candidate: `0x2F0BFC40..0x2F0BFFFF` (960 B) | V (users), H (gaps free) |
| R7' | **R7 corrected (2026-11-14): there are no free gaps.** The table at `0x0E0449F0` (and its twin in the Cpurad, `0x0E0C3A18..`) is Zephyr's icbmsg config: `rx {0x2F0BFA80, 44 B, 32 blocks}`, `tx {0x2F0BF280, 44, 32}`, then the two pbuf control rings `{rd 0x2F0BF800, wr 0x2F0BF820, 0x25C B at 0x2F0BF824}` and `{0x2F0BF000, 0x2F0BF020, 0x25C at 0x2F0BF024}`. The whole 4 KiB is IPC: control rings `000..27F`/`800..A7F`, data blocks app->rad `280..7FF`, rad->app `A80..FFF`. The vendor status block `C00..C0B` is the last 12 bytes of rad->app block 8: it works because icbmsg allocates first-fit and stock sends a few tiny messages (H: blocks above ~2 never used). **Mailbox candidate: rad->app blocks 20..31, `0x2F0BFE00..0x2F0BFFFF` (512 B)**, same direction and region as the vendor's block (Cpurad writes, Cpuapp reads; the Cpuapp also writes there: it clears the status tag). Probe: gate C1 | V (layout), H (unused) |
| R8 | Flash growth: the Cpuapp ends at `0x0E045C44`; the rest of its 4 KiB page (`..0x0E045FFF`, 956 B) is like RXABS's in-page tail (that Cpurad build, past its stock end, was flashed and worked). Nothing in any of the three images references `0x0E046000..0x0E0B0FFF`; the dongle Cpurad references `0x0E115800..0x0E158FFF` and `0x0E159000..0x0E1FCFFF` (`0x0E0B266C`, `0x0E0B2998`, the config/bootloader-command area). Program packets carry absolute addresses; erase has no range. Whether the bootloader accepts Cpuapp data beyond the page: **U** | V / U |
| R9 | `ko1_flash.sanity_check` refuses images over 2x the stock size (92 KB for the Cpuapp): fine for the planned engine; revisit only if assets need more | V |
| R10 | Toolchain: `pip install ziglang` gives a clang that builds `thumb-freestanding-eabi -mcpu=cortex_m33` and links absolute stock symbols via `PROVIDE(sym = addr)` in a linker script (tested). No system arm-gcc needed | V |

Indirect-load note (H, gate D3): the Cpuapp running more code from MRAM competes for the MRAM bus with the
Cpurad's MRAM-resident USB interrupt (`README_fwir.md`). Mitigation: copy assets to Cpuapp RAM at start, keep the
engine small (cache-resident), render only on change or at the animation's frame rate, never faster.

## 3. Stages and gates

### Stage 0: recon (analysis only; partly done above)
* Done: framebuffer location (R5). Finish: the redraw's arguments
  (`r0` state, `r1..r3` from `0x2F001BxX`), the SPI clock and the frame time, the 0xAE/0xAF + contrast commands.
* Write `work/cpuapp_map.py` (R1..R8 re-derived by script) and `out/analysis/dongle_display.md`.
* Toolchain: `out/display/` with the C sources, linker script (stock symbols), and a build step in `ko1 patch`.

### Stage A: Cpuapp-only engine with baked scenes (no Cpurad change, zero host traffic)
* Hooks: the three redraw `bl`s in `lcd_app` -> `engine_redraw` and the 1 ms `k_sleep` -> `engine_idle`; in `STOCK` it calls the stock redraw
  unchanged. Code in the appended area (or the 956 B page tail for a first canary-size build).
* Variables 0..31 from the existing status block and kernel uptime; clock from uptime + an offset baked at install
  (phase C sets it live).
* `SCENE` from a baked asset blob: fonts (5x7, a large 7-segment), RLE frames, element list.
* Host tool (later): faces from a file (`face.json`) as options of the `face` feature; `display_patch.py preview` shows a face from the real code.
* Checks: Unicorn run of `lcd_app` + engine against the stock framebuffer model (`out/rx_layout_patch.py` has one);
  `rx_verify_patch`; RAM writes only in the engine's region and the stock framebuffer.
* **Gate A1 (hardware, the user):** dump read-only `0x0E045C44..0x0E0B0FFF` of the Cpuapp (is it empty?), then
  flash the stock Cpuapp with a 64 KB inert tail (no code references it) and `verify`. Proves growth, or limits
  stage A to the page tail.
* **Gate A2 (hardware):** RAM probe build: fill `0x2F010000..0x2F06FFFF` with a pattern at start, re-check it
  periodically, show the count of changed words on screen. Must stay 0 over a day of normal use.
* **Gate A3:** rxlog/e2e A/B, stock Cpuapp vs engine running an animation: no measurable difference in the 8K
  path. If there is one, lower the frame rate or stop.

**Done (2026-11-13), the `FACE` build** (section 5 for how to try it):
* Engine in C (`out/display/engine.c` + `engine.ld`), built with pip `ziglang` to `out/display/engine.bin` (899 bytes, shipped with its SHA-256 in
  `engine.json`, so a build needs no compiler; `display_patch.py blob` rebuilds and compares). The blob starts with an entry table {engine_idle, engine_redraw}.
* Placed at `0x0E045C48..0x0E045FCA`, inside the stock image's last 4 KiB page (no growth past the page: does not depend on A1).
* Hooks (4 x `bl`): `0x0E03BFAA` k_sleep -> `engine_idle` (renders every 50th lcd_app pass, about 20 fps, then the same `k_sleep(32 ticks)`);
  `0x0E03BF9E/C6/DC` redraw -> `engine_redraw` (returns).
* Flush = the stock blit with height 0 (only its 8-page flush runs, R5). Values from the status block after the stock invalidate. Screen-off flag `0x2F003D05`
  respected (no drawing, no SPI while the screen sleeps).
* RAM: the stock framebuffer and one counter word at `0x2F040000` (R3/R4; **A2 still has to confirm it**). Any start value is fine.
* `display_patch.py check` (run by every build with the `face` feature): bytes (input + 4 edits + gap + engine, nothing else), engine reproducible from source, engine calls only
  k_sleep / blit / invalidate and has no `cpsid`/`msr`/`svc`/`blx`; Unicorn on the real lcd_app loop, engine, blit and flush: callee-saved registers, one
  `k_sleep(32)` per pass, 8 x (3 + 128) SPI bytes = the stock page commands + the framebuffer, screen-off path, placeholder, a 40-case value sweep with a
  write guard, and 2 frames per 100 passes. Tampered images and an engine that writes outside its RAM fail (`tests/test_display.py`).
* Frame cost (H): ~1 KB over SPI and a few thousand instructions per frame on the Cpuapp; nothing on the Cpurad.

**First hardware run (user, 2026-11-14):** the animation runs and the frame reaches the panel (hooks, timing, flush: **V on hardware**), but the face showed
its no-status placeholder. Cause (V): the stock unpack clears the status block's tag after reading it (`0x0E03C3F6`), so the engine, reading the block
itself, almost never saw it valid. Fixed: the engine reads the stock state struct (`0x2F001BB2`: +6 battery, +0xA DPI; zero at boot, DPI 0 = nothing yet),
which needs no cache maintenance (the engine now calls only k_sleep and the blit). The check now feeds the status through the **real stock unpack**
(with the no-mouse flag `0x2F000E92` cleared, as IPC 0x09 does) and asserts the battery reaches the screen; the old build fails it with exactly the
placeholder seen on the dongle. Lesson: emulate the producer of every value the engine reads, not a hand-written copy of its output.

**Hardware probe build `DPROBE` (2026-11-14, built and checked in emulation, not flashed):** `out/display/probe.c`, `display_patch.py --variant probe`.
Same hooks as the face. One flash answers A1, A2 and C1; the screen shows four counters (A, M, P, F):
* **A1:** the image carries an inert 32 KiB tail at `0x0E046000..0x0E04DFFF` (address pattern, referenced by nothing). If `flash` + `verify` pass, the Cpuapp
  image can grow past its page. If the bootloader refuses it: packets go out in address order, so the code (stock image + page tail) is already written, the
  probe still runs, and the face build goes back on.
* **A2 (A):** the first frame fills `0x2F010000..0x2F06EFFF` with `addr ^ 0xA5C3965A`; every frame re-checks 1024 words (a full pass ~5 s, counted by P),
  counts changed words and restores them. Must stay 0.
* **C1 (M):** snapshot of `0x2F0BFE00..0x2F0BFFFF` at the first frame; every frame compares after the stock invalidate and counts changed words. Must stay 0.
* F: frames / 20, a heartbeat (about 1 per second).
* Run it through a normal day: links, mouse off/on, mouse sleep, dock buttons, screen sleep/wake. Then read A, M, P.
* **On the dongle (user, 2026-11-14), flashed with `+fine,+ruler,+xtal,+dprobe --fine-setpoint 30 --clock 128`:** flash + verify passed -> **A1 met (V):
  the Cpuapp image grows past its page** (the 32 KiB tail was written and read back). First reading: A = 0, M = 0, P = 11 (about a minute). F showed
  3352914: the pass counter `PS[1]` lives in the uncleared arena and `start()` did not reset it (fixed in the source; F still ticks from wherever it began).
* **Panel finding (V on the dongle):** labels drawn at x = 2 showed cut roughly in half: the dock's window hides the first few columns. The page commands start at
  column 0 (`B0+p 00 10`), and the stock layout never draws left of x = 8 (geometry table `0x0E044D48`). All engine drawing now starts at `X0 = 8` (draw.h);
  the checks assert columns 0..7 stay empty.
```
python3 out/display_patch.py build patched_RXLAYOUT_APP.hex --variant probe        # -> patched_RXLAYOUT_APP_DPROBE.hex
python3 out/display_patch.py check patched_RXLAYOUT_APP.hex patched_RXLAYOUT_APP_DPROBE.hex --variant probe
./ko1 fw --device receiver flash patched_RXLAYOUT_APP_DPROBE.hex patched_RXSERVO_RAD.hex   # same radio core as the main build
./ko1 fw --device receiver dump --mcu app --like patched_RXLAYOUT_APP_DPROBE.hex -o dprobe_readback   # optional: read the tail back (A1)
```

### Stage B: polish
More widgets, conditions, burn-in shift (move the face a pixel every few minutes), dock button cycles faces.

### Stage C: host API (only after A3; the only Cpurad change)

**Built and checked in emulation (2026-11-14), not flashed: dongle feature `display`** (`--dongle-features=+display`; conflicts face, dprobe, abslite).
* Radio core, `out/rx_display_patch.py` + `out/display/relay.c` (392 bytes, position independent, appended behind whichever radio build; chains in front of
  the group-6 handler like rxprobe, after rxprobe and before xtal / clock). Runs only in the protocol thread. Cmds 0x70 PUT (57-byte message into the next
  slot; replies full / no engine / missing tag) and 0x71 STATUS (the mouse status bytes 1..11 + 24 bytes of engine telemetry). Cache: invalidate line 1
  (`0x0E0B87EC`), clean the slot, `dsb`, write head, clean line 0 (`0x0E0B87DC`, the call the stock status write uses).
* Mailbox `0x2F0BFE00` (R7'): line 0 radio (magic `HAD1`, head, drops), line 1 screen (magic `APP1`, tail, telemetry), 7 slots x 64 B. Each core writes
  only its own lines. Head/tail are free-running 32-bit counters, slot = counter % 7 on both sides (consistent across the wrap).
* Screen core, `out/display/host.c` (1375 bytes at `0x0E046000`, past the page: A1). Polls every 5 lcd_app passes; messages FB_WRITE (offset, <= 53
  bytes into a 1 KiB host framebuffer at `0x2F010000`), SHOW (face / host, keepalive in frames), FILL; unknown types counted. Out of step (head - tail > 7,
  a radio-core restart) -> tail = head, published. Face drawing shared with `face` (`face.h`).
* Host: `ko1_screen.py` / `ko1 screen status [--loop] [--json] | face | clear | fill | push FILE.pbm | text ... | clock`. Display.show sends only changed
  runs; "no engine" is waited out 0.3 s (the relay sets up the mailbox on the first request, the engine answers on its next poll); rate cap 10 reports/s
  default (`--rate`).
* Checks: relay vs a Python model on the real radio image (stock, RXSERVO, and the user's fine+ruler chain), 400..2000 requests; the engine end to end with
  the real relay (`display_patch.py check --variant display`): 20 FB_WRITEs with backpressure land byte for byte and reach the SPI bytes, telemetry through
  STATUS, keepalive, fill, bad messages, restart resync, lcd_app loop intact; `tests/test_screen.py`: the SDK against both (exact picture on the emulated
  panel, diffs send only changed runs, rate cap, PBM reader). Bugs found by these before any flash: the engine did not publish after a resync; the first PUT
  after power-up always got "no engine" (SDK now waits it out).
* **Gates before flashing it:** the probe (A2 / C1: A = 0, M = 0 over a day). **Before daily use:** D3 (rxlog / e2e A/B with `ko1 screen clock` running).
* **First hardware run (user, 2026-11-14, with fine + ruler + xtal, 128 MHz): works.** `ko1 screen status --loop` reads the dock's status and the engine's
  telemetry; `clock` and `text` draw (text: 21 reports, as emulated). Fixed after it: the polling code was decoded by a guessed table (showed 0 Hz; now as
  the dock's unpack does: <= 15 a divider of 1000 Hz, else (code >> 4) kHz); the engine published telemetry only when a message came (frames stuck at 102;
  now every frame, needs a reflash of the application core); Ctrl-C in `status --loop` printed a traceback; the first status after power-up said "engine
  not running" (the mailbox is set up by that request; the CLI now asks once more). Host access needs the udev rule (`ko1 fw udev-rule`) or sudo.
  Open: the probe's A / M counts were not reported before the display build replaced it; D3 not run.

* Cpurad hook as in rule 2 + `GET_STATUS`. Mailbox in rad->app icbmsg blocks 20..31 (R7'), after the probe (gate C1). fwir passes
  `irq`, `critical`, `shared`, `blocking` on the patched Cpurad: the hook is unreachable from every hot root and
  shares no RAM with them (gate C2).
* Host SDK with the rate cap (steady ≤ 4 reports/s, uploads paced), `ko1 screen ...`, panel canvas.
* **Gate D3:** rxlog/e2e A/B for: idle, `VAR_SET` at the cap, an upload burst. Any measurable effect at the steady
  cap -> lower the cap; still measurable -> drop stage C and stay with baked faces.

### Stage D: scenes and dynamic persistence (2026-11-14, built and checked in emulation, not flashed)
* **Engine v2** (`out/display/host.c`, 5734 bytes at `0x0E046000..0x0E047FFF`): a bytecode VM (15 ops: clear, rect, line, image, anim, number, text, bar,
  clock, if, set, add, face, jmp; forward jumps only, so each op runs at most once per frame), 48 variables (live mouse status from the status block,
  clock, frame, 32 host variables), a double-buffered scene (staging / active in the arena, 12000 bytes max: an upload never disturbs the running scene),
  CRC-32 + validation at commit and at load. Messages 0x04..0x0A (relay.c unchanged: messages are opaque to it).
* **Clock:** `sys_clock_tick_get` (`0x0E040F30`, V: `curr_tick` `0x2F0017B0` + the timer's elapsed, 31250 Hz) via the wrapper; re-based every frame so
  only 32-bit division is needed. Set by the host (`clock-set`, also sent by `ko1 screen scene`); lost at power-off (no RTC).
* **MRAM store:** `0x0E048000` A, `0x0E04AF00` B (0x2F00 each), test unit `0x0E04DE00` (all inside the range A1 showed the bootloader writes).
  Write = 4 word stores + `dmb` + clean + invalidate of a 16-byte unit: the mouse firmware's Zephyr `mram@e000000` driver writes the same way
  (`0x0E081BEE`: memcpy + dmb, 16-byte aligned; erase = memset 0xFF) (V), and the mouse's flash MPU region has the same attribute as the dongle's (`0x2`)
  (V). **U until the dongle runs `ko1 screen mram-test`: whether the application core may write there at run time** (ownership).
  A save writes one unit per lcd_app pass (~1 ms apart): the scene, then the header's second unit, then its first (magic) last; then the slot is read back.
  Boot loads the newest valid slot (sequence) into the active buffer. Reflashing the dongle erases the store.
* **Hot-path note (H, to measure):** both cores share the MRAM, and part of the radio core's USB interrupt runs from MRAM. A save is one 16-byte write per
  millisecond and only on request; whether a write stalls the radio core's instruction fetch measurably is gate **D4**: rxlog / e2e during repeated saves.
* **Host:** `ko1_scene.py` (JSON -> bytecode compiler with if/else and assets from rows or PBM; a pixel-exact model of the VM), `ko1 screen scene FILE
  [--save] | preview FILE | save | forget | vars | clock-set | mram-test`; `scenes/watch.json` (the request's example: wave animation, clock, battery).
* **Checks:** `tests/test_scene.py`: 80 random scenes (nested if/else, every op, clipping, negative numbers, animations) drawn by the real engine through
  the real relay and SDK = the model, pixel for pixel; the engine's variables; refused scenes (5 validation errors + a CRC mismatch) leave the running one;
  save -> power cycle -> boots into it; slots alternate A/B by sequence; FORGET -> face; **a power cut after every possible number of written units
  leaves either the old or the new scene, and the old one until the header is written**. `display_patch.py check --variant display` (run by every install)
  does a scene round trip, the MRAM test and a save + power cycle too.

### Stage E: the panel's Screen tab (2026-11-14, built, checked in a browser against the demo simulator; not used with a real dongle yet)
`hyperdrako-panel`: tab **Screen** (`web/screen-tab.js`): live preview (20 fps, the hidden 8 columns shaded, click to place), element editor (every element
type, a "show when" condition per element; nested conditions in the JSON view), image / animated-GIF import (threshold, invert, size; GIF frames through
Chrome's ImageDecoder), the dongle card (run, run and save, built-in face, forget, set clock, MRAM test, live status), scene library (examples in
`web/data/scenes`, yours in localStorage, import / export as `ko1 screen scene` JSON). `web/scene.js` is the JS port of ko1_scene; `web/screen.js` the port
of ko1_screen.Display over the panel's open Link (the receiver answers even with the mouse asleep). Demo: `tools/sim_display.py` makes the simulated
receiver answer the relay. Checks: `tests/test_scene_js.py` (scene.js in V8 vs ko1_scene: 150 random scenes, same bytes / pixels / variables; CRC; the face
vs the real engine's face), `tests/check_screen.py` (Playwright: example runs on the simulated dock and the dock shows exactly the page's preview; save,
face, forget, MRAM test; editor, image import, bad JSON; no JS / CSP errors). The panel's Install tab cannot install `display` (not a published build):
use `ko1 install dongle --dongle-features=+display`.
The face's zigzag was removed at the user's request (face.h), and the watch example no longer has a wave.
**Studio rewrite (2026-11-14, user: "much more fleshed out, like a studio"):** `screen-tab.js` is now a layer editor: tool rail (select V, pencil B,
eraser E, fill G, rectangle R, line L, text T), a dark zoomable stage (fit or 200..1600 %, pixel grid, the hidden strip), direct manipulation (click /
shift-click / marquee select; drag to move with smart guides snapping to the screen centre, the visible edge and other layers, alt off; handles resize
rectangles and bars, corners scale text / numbers / clocks, line endpoints), pixel painting into image layers (a new drawing layer if none; shift: straight
line; flood fill; flip, invert, clear, resize canvas), animation timeline (frames, add / duplicate / delete / reorder, onion skin, play), layers panel (eye,
lock, rename, drag to reorder, condition badge), properties (fields, visibility condition, align on the screen or to each other), undo / redo (200 steps),
copy / paste / duplicate, keyboard shortcuts. Scene format: `hidden: true` leaves an element out in both compilers (ko1_scene and scene.js; the random
parity scenes include it); an all-hidden scene compiles to one END. Found and fixed by the browser check: the library load re-rendered the whole view
mid-stroke (the studio no longer calls the app's render), and the canvas moved under the pointer when the side panel changed height (fixed-height studio).
`tests/check_screen.py`: 27 checks driving the studio with pointer and keys; the edited scene on the simulated dock = the preview, pixel for pixel.

### Stock font and every metric (2026-11-14, user request; built and checked in emulation and the demo browser check, not on the dongle)
* **Font "stock":** the dock's own 7 px proportional font for text / number / clock (`"font": "stock"`; bit 7 of the existing scale byte, so old scenes are
  byte-identical). Digits = the stock number renderer's glyphs (pointer table `0x2F000574`, widths `0x2F0007EE`; their bit 7 is an undrawn 8th row);
  C D E F G H I K L M N O P R S T % z cut from the stock label bitmaps, A B Y cut by hand from BATTERY, the rest drawn in the same style
  (`ko1_scene.STOCK_FONT` -> `out/display/font57.h`, the panel's scene.js). `tests/test_scene.py` checks the glyphs against the firmware.
* **Variables 112:** 48..54 new on the dongle (CE, motion sync, speed click, status nibble, DPI stages, uptime s, mouse connected: the stock no-mouse flag
  `0x2F000E92`); 64..111 `cfg_*`: the mouse's settings (polling, DPI stages 1..5, LOD code / 0.1 mm, the six panel bools, angle tune, sleep, speed click,
  panel debounce, profile, battery, charging, debounce pre / post / locks in us, fps index, lock / lead / tracking, click modes, abs, set-down, path).
  The dongle cannot read them (that would be radio traffic to the mouse): a host feeder does, as `ko1 cfg show` (`ko1 screen feed`, every 30 s; the panel
  from the values its Settings tab already read), and sends only changes. Status byte 2 bit 7 renamed status_flag (it was mislabelled "charging").
* Checks: the engine vs the model on 80 random scenes now include the stock font and cfg variables; the engine's new variables; cfg_values on a preset; the
  panel's scene.js (font, widths, VARS) and cfgValues against Python on every preset; the browser check: a stock-font layer and a fed cfg value on the
  simulated dock = the preview.

### Sample: `samples/video_to_dock.py` (2026-11-14)
Any video ffmpeg opens (file, URL, webcam) on the dock: `stream` (host pixels, real time, newest frame wins, diffs only, paced by `--rate`: ~0.5 fps for
busy video at the default 10 reports/s), `loop` (a clip as a scene animation the dongle plays itself at up to 20 fps; 46 frames at 64x32, `--save` keeps
it), `preview` (terminal). Floyd-Steinberg / Bayer / threshold. ffmpeg from the PATH or `pip install imageio-ffmpeg`. `tests/test_video_sample.py`: an
ffmpeg test video through the real relay + engine in emulation (stream frames = the engine's framebuffer; the loop scene = the model, frame for frame).

### State screens (2026-11-14, user request; built, checked in emulation and the demo browser check, not on the dongle)
A scene may carry an optional `"states"` list: `{name, enabled, var, op, value, elements}`, first match wins, otherwise the main `elements`. The compiler
(ko1_scene.with_states, scene.js withStates) turns them into an if/else chain: no engine change, no new op, no hot-path contact; a disabled state is left
out of the bytecode. Templates (STATE_TEMPLATES): `boot` (uptime < 3 s), `disconnected` (mouse_connected == 0, + the clock once set), `low_battery`
(battery < 15), `charging` (cfg_charging == 1, fed by the host). Studio: a screens bar (Main + each state: tab, on/off box, condition editor, priority
up/down, delete, "+ State screen..."), layers/undo per screen, "Live states" previews what the dock would pick from the current values.
Tests: test_scene.py test_state_screens_on_the_engine (each state reached on the real engine in emulation), random scenes with states in every parity
test, check_screen.py (add Boot + disconnected, toggle, back to main, dock = live preview).
Clone and overlays (same day): "+ State screen..." can clone any screen (Main or a state: its layers, and a state's condition, under "<name> copy");
Ctrl+C / Ctrl+V copy layers between screens. A state with "overlay": true is drawn on top of whichever screen is shown instead of replacing it (overlays
in list order, after the chosen screen); template `battery_badge` is one. Editing an overlay previews it over Main. test_overlay_states_on_the_engine.
Overlay "on" (same day): an overlay may list the screens it shows on ("on": ["@main", "<state name>", ...]; absent = all). The compiler then copies
every overlay into the end of each listed screen's branch, in list order (ops repeat, pictures are shared). Studio: "on" checkboxes per screen, "preview
over" picker; renaming / deleting / cloning a screen keeps the lists right. test_overlay_on_some_screens_only.
Note: "boot" means the engine's uptime (vars 53), i.e. the first 3 s after the dongle powers up; a saved scene shows it from power-up.

### Boot without the stock logo; the stock layout preset (2026-11-14, built and checked in emulation, not flashed)
* **Logo flash (user report: the stock CRDRAKO logo showed briefly before the scene's own boot screen).** lcd_app's setup 0x0E03BE5C (called once, from
  the thread entry 0x0E03BF68) initialises the OLED and then calls the redraw directly (`bl` at 0x0E03BF16, page 0 = image 0, the full-screen logo); the
  redraw has exactly four callers and this was the one not hooked, and the engine's first frame came only after 50 loop passes. `display` now sends that call
  to a third entry, `engine_boot` (host.c): a fresh start (state cleared, the MRAM scene loaded, even if a warm reset left the RAM marker) and frame 0
  drawn and flushed at once. Same thread, same stock blit, still only the screen core. Tests: test_boot_draws_the_saved_scene_before_the_stock_logo_can_show
  (engine_boot alone, cold and warm) and test_the_real_lcd_setup_never_sends_the_stock_logo (the real setup, OLED init included, run in Unicorn: on the
  stock image the logo pages go out over SPI; on the display image the saved scene's boot screen does, and no logo page). `face` keeps the logo (4 edits).
* **Stock preset = the stock screen.** scenes/stock-layout.json (and the panel's copy) is generated by work/stock_layout_scene.py from the firmware's own
  label bitmaps: CRDRAKO + signal icon (link quality, one segment per 25: the top-right icon is signal, not battery), DPI, BATTERY %, POLLING RATE Hz,
  MOTION SYNC, SPEED CLICK (or DEBOUNCE n while status byte 2 bit 7 is set), CE MODE. test_stock_layout_scene_is_the_stock_screen: pixel-identical to the
  stock redraw in Unicorn on 200 random states (DPI <= 30000, battery 0..100; past those stock spaces digits differently, values a mouse never sends).

### `ko1 install --scene FILE.json` (2026-11-14, built and checked in emulation, not flashed)
A scene flashed with the dongle: with +display, the JSON is compiled and validated (as the engine would) and written into the engine's store slot A (seq 1;
ko1_scene.store_slot / store_image) behind the application image, 0xFF up to it and through slot B's header (so a slot B left from earlier saves, if the
bootloader's erase does not reach it, is invalid). The image then ends at 0x0E04AF20, inside the range gate A1 showed the bootloader writes and verifies.
The dongle boots into the scene with no host; a host save replaces it. test_install_scene_option_boots_into_the_scene: that hex through the real lcd_app setup
in Unicorn shows the scene's first frame. Panel: Install, Tuning card, "Dock scene" (studio scene or library) -> `--scene` in the command + a download.

### Random values after power-up (2026-11-15, user report; fixed, checked in emulation, not flashed)
After a power-up the dock showed random values for a while. refresh_vars took the status block (0x2F0BFC00) as present when bytes 3..4 (DPI)
were non-zero; until the radio core's first write the block is leftover RAM. Now present = the stock state struct's DPI != 0: that struct is
.bss (zero at boot) and the stock unpack fills it only from a tagged block, and only with the mouse linked (no-mouse flag clear). The tests'
Dongle delivers statuses that way (tagged block, unpack); test_no_random_values_before_the_first_status: junk in the block at boot gives all
mouse variables 0, the real ones after the first status.

### USB states on the dongle (2026-11-15, read from the stock radio core; V = disassembly, nothing changed)
* The USB stack is Zephyr's device stack. Its thread (0x0E0B7078) turns driver events into messages for the application: VBUS ready / removed,
  **suspend** (sets the stack's suspended bit), **resume** (clears it), **bus reset**, SOF (to the classes: the HID SOF callback, the servo). (V)
* The application's message callback (0x0E0B32CC, registered at 0x0E0B3604) keeps a USB state byte at 0x2300814E (3 while suspended) and flags:
  suspend sets 0x230080B6 and clears 0x230080B9 / 0x2300814B; resume sets 0x230080B7 and may start a 1 s timer (0x23003EE8); bus reset sets
  0x230080B8 and starts a 4 s timer (0x23003F20); VBUS ready posts event 8 to the app queue 0x23004034; VBUS ready / removed enable / disable
  the stack. **Nothing in it resets anything.** (V)
* Both timers' expiry functions (resume 0x0E0B3254, bus reset 0x0E0B31A8) build the 8-byte message A0 00 02 02 00 7F 01 01 and, when the link
  state (0x0E0B4C40) is 8 (connected), send it to the mouse (0x0E0C31C8 with 5): the dongle tells the mouse after the host comes back. No reset. (V)
* The resets in the images: the radio core's bootloader entry (host command class 0xB0), Zephyr's fatal-error reboot (both cores), the app core's
  reset when the radio core sends 55 AA FF, and three work items (0x0E0B3744 / 37A4 / 3808) behind an event callback (codes 4, 8, 16, 64) that
  messages 0x114000 (most likely the system controller), not the USB stack. (V)
* So with VBUS kept (PC sleep; restart / shutdown when the board keeps USB powered: BIOS "ErP" off, "USB power in S4/S5"), the dongle keeps
  running: the engine's clock and state survive. Whether VBUS stays is the PC's: test with `ko1 screen status` (the engine's frame counter keeps
  counting only if the dongle did not reboot). (U until that test)
* The suspended state lives in the radio core's own RAM (0x2300....); the screen engine (application core) cannot read it. Showing "PC asleep" on
  the dock would need a small radio-core hook in the USB message callback (state changes only, not a hot path) writing it to the shared mailbox.

### 64 KiB scenes, "and" conditions (2026-11-16, engine version 3, checked in emulation, not flashed)

* **"and":** an `if` or a state may carry `"and": [{var, op, value}, ...]` (at most 15 more). Compiled into a run of the existing IF ops: each one, when
  false, skips the rest of the run and the body (to the else). No engine change; tests/test_scene.py `test_and_conditions_on_the_engine`.
* **Scenes up to 65535 bytes** (the format's 16-bit offsets and lengths; an animation still holds at most 255 frames): 64x32 holds 255 frames,
  120x64 about 68. Telemetry version 3; ko1 / the panel refuse a scene over 12000 bytes for a version 2 engine and say to reinstall.
  * RAM: staging `0x2F020000`, active `0x2F030000`, 64 KiB each (inside the arena gate A2 checked, `0x2F010000..0x2F06EFFF`).
  * MRAM store, new layout: header A `0x0E048000`, header B `0x0E048020`, body A `0x0E048040`, body B `0x0E058040` (64 KiB each), test unit
    `0x0E068040`. Headers first, so `ko1 install --scene` writes header A, an invalid header B and the scene, with no 64 KiB of padding. A store saved
    by a version 2 engine does not load (its body is elsewhere: CRC fails) and the face shows: save again. The Cpurad image starts at `0x0E0B1000`.
  * CRC-32 by nibble table (was bit by bit): a 64 KiB commit is ~3M instructions in one lcd_app pass in the emulator, ~1.3M for the power-up load of
    a 64 KiB slot (about 10..25 ms of the screen core once; the radio core is not involved).
  * **U, new gate A1b (hardware):** gate A1 showed the bootloader writes and verifies up to `0x0E04DFFF`; the store now reaches `0x0E068050`.
    Check: `ko1 install dongle ... --scene` with a scene over 24 KiB (body A then reaches past `0x0E04E000`) passes flash + verify and boots into
    it; `ko1 screen mram-test` (the test unit is now at `0x0E068040`) says ok; a 64 KiB save says saved and verified and survives a power cycle.
  * Gate D4 (MRAM writes vs the radio core's fetch) now covers longer windows: a 64 KiB save is 4096 writes, one per lcd_app pass (~4 s), the same
    rate as before.
  * Upload over the relay stays paced at 10 reports per second: 64 KiB is ~1240 reports, about 2 minutes (`--scene` at install has no such cost).

## 4. Stop conditions
* Any design that needs code on a Cpurad hot path or interrupt, or a mouse change.
* No proven-free RAM (A2 fails) and no other owned memory.
* A3 or D3 shows a measurable effect that a lower rate does not remove.

## 5. Trying the FACE build (the human)

```
./ko1 features build dongle --dongle-features=+face          # main dongle build + face: builds and runs every check, writes the hex, never flashes
./ko1 install dongle --dongle-features=+face --dry-run       # the same through the guided install (drop --dry-run to flash)
./.ko1-venv/bin/python3 out/display_patch.py preview patched_RXLAYOUT_APP.hex --battery 73 --dpi 1600 --frame 3   # the face as text
```
Before daily use: A1 is not needed for this build (it stays inside the page); A2 (RAM probe) and A3 (rxlog/e2e A/B with the face running) are.
Going back: `./ko1 install dongle` (without `face`) flashes the stock-layout Cpuapp again; the Cpurad is identical in both.
