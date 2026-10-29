# 9. Tooling and tests

## What exists
* `out/stats_patch.py check` -- emulation checker for the mouse builds: real stock code in Unicorn, reference models, mutation checks, write guard (`0x2300B7A8..0x2300B866`, stack, reply packet; the four stock writes the totals hooks took over and the staged frame's dx/dy are allowed explicitly). Click: `click_cases`, `click_hook_cases`, `click_chain`, `click_edge_cases`, `hd_load_cases`, `abs_cases`.
* `out/rx_link_patch.py check`, `out/rx_e2e.py` -- dock status feed (mouse and receiver Cpurad).
* `out/rx_abs_patch.py check` + `out/dongle_emu.py` -- the dongle's radio-core dispatcher and ring queue, run for real; `out/abs_e2e.py` -- mouse callback and header bytes into the dongle dispatcher with losses.
* `out/verify_patch.py` -- independent verifier (hex, bytes, instructions, sensor write-log emulation); understands appended code. `out/apply_patch.py` -- applier (appended records).
* Diagnostic builds: `ABLODLOCKDBPINLOG` (button pins), `ABLODLOCKDBRADIOLOG` (slot grid vs read timer; no phase lock in that build), `ko1 cfg pinlog|radiolog`.
* `tests/test_ko1.py` (about 40 tests, ~3 minutes) with a fake device (`tests/fake_hid.py`); every spec and hex regenerates byte for byte and is listed in `out/SHA256SUMS`.

* `work/flow_map.py` -- static flow map (functions, call edges incl. veneers / RAM-code addresses / function-pointer literals, interrupt roots, peripherals per function) for the mouse and dongle images; `out/analysis/dongle_flow.md` has the first results.

* `ko1 e2e smoke|compare` (`ko1_e2e.py`, `README_e2e.md`): host-only end-to-end check (~10 s) of the report stream plus the device state, results as JSON, run-to-run comparison with noise allowances. Tests: synthetic streams and the fake device.

## Rules for new work
1. A reference model and a mutation check for every new function (a deliberately wrong build must fail); check the stock-equivalence of everything that is not meant to change.
2. A write guard: new code writes only the allowed RAM.
3. A link-level test where the change spans both ends (`abs_e2e.py` pattern).
4. Windows: the private Python has hidapi, unicorn, capstone; no keystone. Specs carry assembled bytes; `ko1 patch ... --skip-tests` and the checks must work without an assembler.
5. Regenerating needs the venv with keystone (`./ko1 setup` on Linux; the scratch venv in the agent sandbox).

## Gaps
* The click chain test does not model the stock speed click or timer paths, the all-zero debounce set, or preemption between the poll and the edge interrupt (the exclusive-monitor try-lock is only exercised sequentially).
* No test exercises the wired USB mode.
* No hardware-in-the-loop: every behaviour claim about timing is an estimate until the logs of pieces 3 and 4 exist.
