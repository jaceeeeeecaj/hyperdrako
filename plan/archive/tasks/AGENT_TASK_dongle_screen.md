# AGENT TASK: receiver (dongle) screen sleep + button remap

> **Status (2026-10-20, later):** the receiver safety gate is met (dump identical to stock, canary booted), and
> the first build exists: `RXSCREEN_APP` (section 1b), checked in emulation, **not yet flashed**.
>
> **Status (2026-10-23):** new task, user-requested. Extends the receiver into territory
> `AGENT_TASK_dongle_telemetry.md` never covered: that task only maps the **radio core**
> (`Cpurad`: RX/USB/motion forwarding). This task is about the **app core** (`Cpuapp`): the dock's
> screen and physical button. Depends on `AGENT_TASK_dongle_telemetry.md` stage 2 (G2: proven
> flash + recovery) before anything here can be flashed -- that gate is global to every receiver
> change, not just telemetry.

## The request (user, 2026-10-20 clarified 2026-10-23)

* The receiver/dock has its own physical button and a small screen (confirmed below), separate
  from the mouse's own competition-edition (CE) toggle.
* Wanted: the screen **auto-sleeps on idle** (power / burn-in), and the dock's existing button is
  **remapped to force the screen on/off** instead of (or in addition to) whatever it does today.
* What the button currently does is **not yet known** -- that is the first open question below.

## 0. Hard rules (same as every other firmware task)

1. **Never run** any `ko1_flash.py` / `ko1_cfg.py` command that opens a device. Read, import, extend;
   test only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U` (`AGENT_TASKS_NEXT.md`). Never promote H to V without a test.
3. **Do not modify the stock files.** Same-size patch specs, applied by `out/apply_patch.py`.
4. **No functional receiver patch is flashed before the receiver safety gate holds**
   (`AGENT_TASKS_NEXT.md`): `AGENT_TASK_dongle_telemetry.md` G2 (flash, verify, recovery from a bad
   image, all simulator-tested) + a backup dump of the stock receiver + a canary flashed and
   verified. **This task cannot reach its own Stage 3 before that gate passes, independently of how
   finished the button/screen analysis is.**
5. **Persistent tools:** analysis scripts in `work/`, specs/checkers in `out/`, reports here or in
   `dongle_stats_report.md`.

## 1. What is confirmed so far (V)

* `official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex`: image base `0x0E03A800`, size 46148
  bytes (end `0x0E045C44`) -- much smaller than the mouse (424 KB) or the receiver's own radio core
  (`Cpurad`, 94 KB). Initial SP `0x2F007B60` (RAM base `0x2F00....`), reset vector `0x0E03D2D5`.
* Three Zephyr thread-name strings in the image's tail (`0xE044Dxx`), each referenced exactly once
  as a 4-byte literal pointer from the thread's static init record, 8 bytes after that record's
  entry-function pointer (empirical layout, found by `word_refs` + neighbourhood dump; see
  `work/dongle_dis.py`):

  | Thread | Name string addr | Entry function |
  |---|---|---|
  | `app_btn` | `0x0E044D38` | `0x0E04161A` |
  | `lcd_app` | `0x0E044D40` | `0x0E03BF68` |
  | `pic_sched_app` | `0x0E044DB4` | `0x0E03C048` |

* Three device-tree GPIO controller name strings: `gpio@938000`, `gpio@938400`, `gpio@939200`
  (addrs `0xE044EF3/EFF/F0B`) -- likely the nRF54H20 app-core GPIO ports used for the button and
  any LCD control lines (chip-select / data-command / reset / backlight).
* `app_btn`'s entry (`0x0E04161A`) is a `bl init; while(1) { bl poll(0x20,0); bl dispatch; }` shape
  (disassembled, see `work/dongle_dis.py official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex
  0x0E04161A 0x0E041720`). Three small helper functions near it (`0x0E041634`, `0x0E041652`,
  `0x0E041698`/`0x0E0416B0`/`0x0E0416C8`) look like GPIO pin-interrupt-callback registration
  (`pin_mask |= 1<<pin` into a `gpio_callback` struct, then a `PIN_CNF`-shaped register write at
  `+0x80` of a per-pin-indexed base) called with small integer pin codes (`0x123`/`0x124`/`0x125`,
  `0xAE`/`0xAF`) -- **H:** these look like Zephyr's packed `(port<<5)|pin` GPIO pin codes, not yet
  decoded to an actual physical pin/silkscreen.
* **Tool:** `work/dongle_dis.py` -- a generic (not single-image-hardcoded, unlike the old mouse-era
  `work/fwdis.py`/`decode.py`) Intel-hex loader + capstone Thumb disassembler + literal-word-reference
  finder, usable on either dongle image.
* **Environment fix:** `unicorn`/`capstone` (listed in `requirements-build.txt` but never installed
  in this sandbox) are now in a Linux venv at `.ko1-venv/` made by `./ko1 setup` (gitignored; not
  `.ko1-env`, which is `ko1.cmd`'s Windows Python). Run repo tools with `./.ko1-venv/bin/python3 ...`. This also fixes the two
  tests that were failing for lack of them (`test_stats_build_reproducible_and_checked`,
  `test_debounce_builds_reproducible_and_checked`) -- unrelated to this task, just discovered while
  setting it up.
* **A display command path, traced from the button thread's own helper block** (`0x0E041634`..
  `0x0E0416C8`, same code region as `app_btn`'s dispatch helpers): a small function at
  `0x0E04171A` takes a byte in `r0`, drives two GPIO pin-setters (pin codes `0x123`/`0x125`, almost
  certainly chip-select and data/command lines) around one SPI-style transfer. Two one-line wrappers
  call it with literal command bytes: `0x0E041680` with `r0=0xAF`, `0x0E041686` with `r0=0xAE`.
  **0xAE / 0xAF is the SSD130x-family OLED command set for display OFF/ON** -- so these two wrappers
  are, almost certainly, the stock firmware's own `display_off()` / `display_on()`.
* **A candidate `enter_sleep()` already exists** at `0x0E03C1E0`, inside `lcd_app`'s body: it calls
  one other function (`0x0E043348`), then `display_off()` (confirmed above), then sets a byte flag
  via a fixed RAM pointer. It is never reached by a direct `bl`/`b` in this image; the only reference
  to it anywhere is as a **function-pointer literal at `0x0E045AD4`**, in a small table that also
  holds a RAM address `0x2F000F60` (used twice, at the two words before the function pointer) and a
  second function pointer `0x0E040F61` (appearing both 6 words before and 8 words after the
  `enter_sleep` pointer). **H:** this has the shape of a `k_timer`/`k_work`-style static definition
  table (an idle/expiry timer calling `enter_sleep` on timeout, `0x2F000F60` being its period or
  RAM-resident timer object, `0x0E040F61` a second, shared timer/work callback) -- i.e. **stock
  firmware may already auto-sleep the screen on an idle timer**, which would mean this task's "idle
  auto-sleep" half is mostly already done; only the duration and the button remap would be new.
  **Correction (2026-10-20):** the first caller scans ran without capstone `skipdata` and silently
  stopped at the first undecodable word, so "no callers of `display_on()`" was wrong. With the fixed
  `work/dongle_dis.py` (full-image coverage checked), `display_on()` (`0x0E041680`) has two direct
  callers, `bl` at `0x0E03C49C` and `0x0E03C4EC` (V) -- the wake path, not yet read. `display_off()`
  still has exactly one (`enter_sleep`, `0x0E03C1E8`).

## 1b. Resolved (2026-10-20) and the RXSCREEN build

All V by disassembly unless marked; script: `out/rx_screen_patch.py` (spec + Unicorn check).

* **Three dock buttons**, polled by `app_btn` on `gpio@938000` (0x5F938000) pins 11 / 9 / 8 every `K_MSEC(1)`,
  10 equal samples to debounce. `btn_handler` (0x0E03B2E4, one caller at 0x0E03B4E0) gets r0 = 0 press / 1
  release, r1 = button, and sends a mouse config packet (target 2, group 1) to the Cpurad: button 0 (P0.11)
  cmd 2 = next DPI stage, button 1 (P0.9) cmd 0 = next polling rate from a 7-entry table, **button 2 (P0.8)
  cmd 0x13 = CE toggle**. All are ignored while flag 0x2F000E92 is set (mouse not connected).
* **Tick rate 31250 Hz** (the stock `K_MSEC(5)` waits are 157 ticks; `K_MSEC(1)` = 32).
* **IPC from the Cpurad** (`ipc_service` endpoint `ep0`, header `55 AA`, handler 0x0E03C474): `0x08` sets the
  no-mouse flag, wakes the screen, restarts the sleep timer for 9375000 ticks = **300 s**; `0x09` clears the
  flag, wakes the screen, **stops** the timer; `0xFF` resets the app core. On the Cpurad, `0x09` is posted
  together with a link state of 3 and `0x08` with state 0 (H: connected / disconnected; matches the buttons
  being disabled under `0x08`). So stock keeps the screen on for as long as the mouse is connected.
* **Sleep timer:** `k_timer` at 0x2F000F48 (its `.data` initializer is the table at 0x0E045AD4: timeout handler
  0x0E040F61, wait queue 0x2F000F60, expiry = `enter_sleep` 0x0E03C1E0 = `k_timer_stop`, `display_off` (0xAE),
  screen_off flag 0x2F003D05 = 1). `display_on` (0xAF) is called only from the `0x08`/`0x09` paths.
* **`RXSCREEN_APP`** (Cpuapp only; the Cpurad stays stock): see the docstring of `out/rx_screen_patch.py`. In
  short: CE button toggles the screen (no CE command any more); any button press while the screen is off only
  wakes it; DPI/polling presses with the screen on restart the timer; connecting starts the timer instead of
  stopping it. `--sleep-seconds` (default 300, the stock value) sets the timeout. 90 bytes of new code in place
  of the old CE branch (proven reachable only for button 2), plus two `bl` retargets; no new RAM.
  `rx_screen_patch.py check` passes 25/25 (stock facts it relies on, every button × press/release × screen
  state, the timer call's arguments, callee-saved registers, SP, no RAM writes but the stack and the flag).
* **Known risk (H):** `display_on`/`display_off` now also run from the `app_btn` thread. Stock already calls
  them from the timer (ISR) and the IPC callback, i.e. not under a lock, so a button press during a screen
  redraw could garble one frame until the next redraw. No crash path seen.
* **Not changed:** the screen still wakes on mouse connect/disconnect (stock behaviour). Mouse motion or clicks
  do not reach the app core, so they do not wake the screen; use a dock button.

## 2. Open questions (U, cheapest resolution first)

1. **What does the button do today?** Trace `app_btn`'s dispatch call (`0xE03B484`) and whichever
   pin-change callback actually fires to find out: cycle display page? Send something over the
   radio (CE toggle, pairing)? Wake the screen (see #3)? -- static trace, no hardware needed.
2. **Which GPIO pin is the button, physically?** Decode the `0x123`/`0x124`/`0x125` pin codes
   against the three `gpio@93xx00` controllers; cross-check against the nRF54H20 app-core pinout
   (P). No hardware confirmation possible without the human (a `ko1 cfg` style readback, later).
3. **What turns the screen back ON?** `display_on()` is called from `0x0E03C49C` and `0x0E03C4EC`
   (section 1). Read both sites and their callers; if the button event reaches either, that also
   answers question 1.
4. **Confirm/refute the idle-timer hypothesis** (section 1, H): decode the table at `0x0E045AD4`
   properly -- is `0x0E040F61` really a sibling timer callback, is `0x2F000F60` a period or a RAM
   object pointer, and what (if anything) arms this timer and with what duration. A public Zephyr
   `struct k_timer`/`struct z_thread_stack_element`-style reference would help confirm the struct
   layout instead of guessing from field shape alone.
5. **Free code space and free RAM on this core** -- unexplored; needed for Stage 3 once G2 passes.

## 3. Work plan

### Stage 1: map (analysis only, no gate -- can run now)
1. Resolve open questions 1-4 above: full disassembly of `app_btn`, `lcd_app`, `pic_sched_app` and
   their callees; a call graph; the GPIO pin mapping; the LCD command set; any existing idle/sleep
   logic.
2. Find free code space (cave) and free RAM on the app core, with reachability proofs (same
   standard as every other patch in this repo).
3. Write `out/analysis/dongle_screen_btn.md` with the full map, each claim labelled.

**Gate SG1:** the button's current action, the physical pin, and the LCD on/off command are all
`V`, or listed as `U` with the cheapest hardware-assisted way to resolve them (the human can be
asked to run a `ko1 cfg`-style readback or describe what the button currently does, once that
command exists -- not before).

### Stage 2: design (analysis only)
1. Decide the idle-sleep timeout and whether the remap is "button always force-toggles" or
   "button wakes on idle-state, toggles on awake-state" (depends on what the button does today --
   can't finalize until SG1).
2. Write the patch design (same-size edits only) and a Unicorn-based `check` plan mirroring
   `out/stats_patch.py check`'s equivalence model (hooked function runs the original code with the
   same arguments, RAM outside the new block is byte-identical).

### Stage 3: patch -- **blocked until `AGENT_TASK_dongle_telemetry.md` G2 passes**
Not started. No patched dongle hex gets built, let alone flashed, before the flash/verify/recovery
path and a flashed+verified canary exist. A broken app-core image likely does not take the radio
link down (it is a separate core from `Cpurad`/USB), but the recovery path must be proven for this
core too before anything is written to it -- do not assume the app core is lower-risk without
checking its own bootloader entry/recovery path in Stage 2 of the telemetry task.

## 4. Stop conditions (report, do not proceed)

* The app core's bootloader entry/recovery cannot be shown independently of the radio core's --
  stop before any flash-path work on this core specifically, even if `Cpurad`'s G2 passes.
* The LCD controller needs a sequence not already present in stock code (new init payloads) and
  that sequence cannot be proven safe in emulation (no real display model available) -- report and
  prefer reusing an existing stock sleep/wake command over inventing one.
