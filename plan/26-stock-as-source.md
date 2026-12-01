# plan/26 -- the stock firmware as our source (user, 2026-11-25)

Goal (user): own as much of the codebase as possible, decouple from stock, and replace patches by code changes.

## The method
Stock is not patched any more: it is rebuilt from relocatable source by a linker, and functions of it are replaced by C files.
`work/relink.py` splits both radio-core images into units (a function with its pools and tables; constants; .data) with every reference symbolic.
A change is then: edit / add C, link. Anything may grow, shrink or move; what nothing refers to drops out.

## State (2026-11-25)
* **Byte-identical rebuild of both images** from the generated source (mouse 1293 units, dongle 933). Code and data are told apart for all but 64 / 40 bytes.
* **Everything can move (S):** all flash and RAM-code units padded and shuffled: the same air trace and the same reports at the same times in the whole-chain simulator.
  An audit finds no absolute code / constant address without a relocation (found and fixed on the way: nine function pointers in a packed table, on halfword boundaries).
  The simulator runs the motion path only; for the rest the proof is the audit.
* **C replaces stock by linking:** the 17 + 16 motion functions from `fw/motion`, no trampolines, no freed bytes, no fixed addresses; also in shuffled images. Never run on hardware.

## Not done, in order
1. **RAM: done 2026-11-25 (S).** .data, .bss and the rest (stacks, heaps) are symbols; they move when RAM code or our variables grow (by 64, the stacks' alignment); the MPU's RAM-code region follows.
   Our C has its own .data / .bss, set up by the image's start-up code (run in emulation). Everything moved by 1 MB in the simulator: same frames, no access to the old place. Inside a section the
   order stays stock's (objects are not separate yet). The mouse's RAM map was cut at 0x23020000; it reaches 0x230239A4 (USB / dmm heaps), corrected.
2. **Module builds are source too, as a bridge (S, 2026-11-25):** `relink.py --on BUILD.hex` splits a composed build, the modules' appended code and edits included: the user's mouse build, build B and
   the dongle build are byte-identical (one padding byte behind an odd length) and behave the same shuffled with their RAM moved, and with our C linked in (15 mouse / 12 dongle functions; the rest
   are the modules'). Found on the way: `ldr.w pc` with its word on a halfword boundary, module code aligned between words. **Native now (`src/`, `python3 src/mouse_build.py`):** path, xtal, click-core, anti-slam are C linked in (calls from stock, stock functions wrapped; no trampolines, no addresses of ours), their RAM symbolic;
   fix-a, fix-b, sds, ce-static, fps-fixed are values in `fw/sensor` (the seven sensor scripts, 5.5 KB of stock, as tables), debounce-fixed and motion-queue in `fw/mouse`. Equal to the patched build on every
   hooked entry (`work/native_check.py`, `own_check.py`) and frame for frame in the simulator, also shuffled with the RAM moved. `lod` too since then: the settings command handler (0x0E06EE3C, 775 instructions: rate, stages, CPI, LOD and the other per-profile settings, `fw/mouse/settings_cmd.c`) and the sensor's thread (0x0E07CEAC, `fw/sensor/paw_main.c`) are C, equal to stock and, with the module, to the patched build (`work/own_check.py`: 99 % of their instructions reached; planted errors seen). **The user's mouse selection has no byte edit left.** The source build
   keeps all sensor modes (patched builds give up three for code space). The scripts cost about 8 instructions more per register write (mode change only; the write itself is an SPI transfer): an exception to the cost rule.
   **Build B from source (2026-11-26):** eager-wake, click-irq and crashlog are C linked in too (`src/selections.py` b; `src/modules.py` generic: each
   module's C from its own definition, references between modules by name, hooks as calls, wraps and pointer words, also in .data's image and the
   vectors). crashlog was assembly only: `fw/features/crash_log.c` (WFLT, WHRT, WHNG; `crashlog.impl=c` in the patched builds, default still asm), its
   reader in `fw/mouse/settings_cmd.c`. `work/buildb_check.py`: against the patched build B as installed (path, xtal, crashlog in assembly), 18 entries
   entered through each image's own tables (software ISR 105 / 41, vectors 418 / 42, the tick word), 0 differences on 150 states each, 7 planted
   errors seen; crashlog's C passes its module checks with 24 of 25 mutations caught (hcount crashes the checker, as for the assembly).
   Open: path's and xtal's C "made tracking worse on the mouse" on 2026-11-20 (modbuild IMPL_ASM_DEFAULT) with no cause found; their C and assembly
   are equal in emulation (calls, stores, order). The source build uses the C, so a hardware run is the test.
   **IRQ level and manifest (2026-11-26):** `--irq-level` is a build option (two argument bytes, `fw/mouse/irq.c` for IRQ 421's connect): equal to the composed build plus the
   irq_level pass on every hooked entry and the SPI / read-timer set-up. The build manifest is C data (`src/manifest.py` generates `manifest.c`, out/manifest_patch.py's format), read by
   our C (mouse GET 0x96 'M' in settings_cmd.c, dongle group 6 cmd 0x79 in group6.c); `pre_sha256` is the same build without the manifest. `work/manifest_src_check.py`: exact pages back, every
   other request as without it, four broken readers seen.
   **`ko1 install --from-source`:** the mouse image and the dongle's radio core from source (the dongle's application core still from the patches); fixed selections, takes --clock, --irq-level,
   --channels. Before anything is flashed: native_check / own_check (mouse) and dongle_native_check against the patched radio core built with the same options, plus the manifest read back. Never flashed yet.
   **First hardware runs (2026-11-27):** the dongle's radio core from source works. The mouse from source streamed garbage over the radio (USB fine);
   bisected on the mouse: the relink, the modules' C and our other C work (`--stock-motion`); of fw/motion's 17, `motion_cb` alone breaks wireless (the cursor jumps,
   moving makes clicks). Our `motion_cb` equals stock in everything we can test: 100 % of stock's code on 3000 states, the whole frame sent, the order of the
   shared accesses, the lift calls, the stored pointers, the chain simulator under loss / outages / speed; a variant with stock's stack frame and veneers breaks
   too. Suspected: timing against the radio slot (the reads are aligned to the slots; the slot side takes from the same queue), which no model here resolves.
   Until found: `motion_cb` stays stock's unit (`--motion-c` without it), the other 16 are ours.
   **Dongle (2026-11-26, `src/dongle.py`):** the user's seven modules as C in `fw/dongle` (servo.c: sof + servo; linkstat, chanset, chainstat, xtal, relay (display),
   group6.c, hooks.S: the two sites inside Zephyr's USB interrupt): calls, wraps, pointer words and two straight-line sites, no trampolines. Equal to the patched
   build on every entry they touch (`work/dongle_native_check.py`, 300 random states each; 9 planted errors seen) and in the simulator, frames and host reports (also shuffled,
   RAM moved). The clock (G128, one immediate) is a build option on both devices. Not checked: chanset's auto scan (not the user's setting; its waits need a radio model).
   Found on the way: the linker's long-branch veneers were forced to 2-byte alignment (SUBALIGN), which breaks their literal: removed; byte-identity holds without it.
3. **Reading and naming the vendor code** (mouse 403 unread + 145 partly noted functions, 53 KB; dongle 199 + 49, 17 KB), each checked first against NCS samples and libraries: real sources replace units.
4. **Zephyr / nrfx from source** instead of units (named functions: 603 / 544), where the rebuilt reference matches; the rest stays as units.
5. C for the vendor's critical parts: link and pairing, rates, long messages, wheel, sleep, settings, battery, buttons; same differential tests, same cost rule.
6. First run of a relinked image on hardware (the user's call): the stock-identical one needs no test; a shifted one does.

## Vendor code to C, batch of 2026-11-29

The vendor functions our C still called on its paths (Zephyr's kernel, libgcc and libc left as they are), each in fw/motion/mouse_motion.c and
in out/stockdiff.py's registry (0 differences on 2000..3000 random states each; peripheral accesses in order, RAM, calls and their arguments):
* wheel (0x0E06A9C4): the encoder's quadrature decoder, modes 0..3+, the "recent" flag; 100 % of stock reached; group `wheel`.
* read_disp (0x0E0709B4): the read dispatcher (divider, tick op, mode-0 / mode-1 button and count events); 99.4 % (the miss: an alignment nop).
  Stock's message on its stack has bytes it never writes: the stub compares the ones it does (stub spec `m<n>@<reg>+<off>|r0=<v>`).
  Its atomics (0x0E07D932 atomic_get, 0x0E07D938 atomic_and) are inline in ours: stock's register use assumes their clobbers (IPA-RA).
* flag_ae83 (0x0E06E448), dppi_off04 (0x0E0720A8), paw_kick (0x0E07CC54), evt_post (0x0E06C2F8), boot_mode (0x0E06B964), link_mode
  (0x0E0724DC), bring_put (0x0E072608): 100 % each.
Costs: on average equal or cheaper; worst paths +0..+7 instructions. Mutations planted in the wheel and the dispatcher caught. Not run on hardware.

## Vendor code to C, batch of 2026-11-30: the click path's unpatched part

The button path (vendor, ~4 KB; `out/analysis/button_path.md`): a click is sent from the edge path in the RAM code, not from the button thread.
The functions no module of the user's selection wraps or patches, each in fw/motion/mouse_motion.c and out/stockdiff.py (2000 random states each,
return values compared where they return one; mutations planted in the edge, timer and a work item caught):
* btn_fall / btn_rise (0x23001058 / 0x23001130): the GPIOTE edge interrupts (one body, the press polarity swapped); 100 %.
* btn_timer (0x23000F3C): the debounce timer (lockout end, press / release report through the dispatch, the lockouts' start); 98.1 % (the
  misses: a state byte read twice in a row, equal in any single-threaded run).
* pin_level (0x0E068664): a pin's level from stock's port table (`RODATA()`: stock's constants wherever the linker put them); the missed 27 %:
  stock's trap for a port without an entry (3, 4, 5, 8), never used.
* btn_wk_d8c / dd8 / fe4 / 903c / 9094: the debounce work items (cached level or pin read); 100 %.
Not yet: the edge handler 0x23000E10, the timer start 0x23000C60, the dispatch 0x230016AC (the click module wraps them: the relink drops a module's
wrap on a function our C replaces, to be extended first), the send 0x0E06A604 (a module's value edit inside), button_liftoff (anti-slam's call
redirects inside), button_main and 0x0E06E608 (the event thread: after the click is sent).

## Vendor code to C, batch of 2026-12-01: the click module's wrapped functions

* The relink keeps a module's wrapper in front of a function our C replaces (`work/relink.py` build: every reference, stock's asm, our C
  through `S_0x<a>`, other modules, goes to the wrapper; our C is renamed `orig_<a>`, the wrapper's original; our C calling it by its own name,
  around the wrapper, is refused). `tests/test_wrap_c.py`: a stand-in for the timer start behind click-core's `ck_tstart`, and the refusal.
* btn_tstart (0x23000C60): the lockout start (two fast paths with callbacks, five debounce work items scheduled in ticks); 100 %.
* btn_edge (0x23000E10): the edge handler (press / release, armed / reported, the hold-off answers); 100 %.
* btn_dispatch (0x230016AC): the dispatch (the pressed mask, the radio's type-7 message or the wired report, the button queue); 100 %.
  With click-core: built with `MOD_CLICK`, a full queue drops the new event (the module's value edit at 0x0E08762A, which the source build
  then leaves out): equal to stock with that edit (`test_dispatch_with_the_click_module`).
  2000 random states each, mutations caught (`tests/test_motion_c.py`). The harness learnt that a stub may keep r1..r3 / r12 (stock's
  callers rely on `atomic_get`, `lda r0, [r0]; bx lr`, keeping them) and to compare a module's variant against stock with its edit.
Not yet: the send 0x0E06A604 (a module's value edit inside), button_liftoff (anti-slam's call redirects inside), button_main and 0x0E06E608.
