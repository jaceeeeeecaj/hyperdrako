# Emulation and testing tools

| Tool | What |
|---|---|
| `out/emu_harness.py` | Shared Unicorn harness: `Machine("mouse_rad" \| "dock_rad" \| "dock_app")` from a profile in `out/emu_images/*.json` (RAM, peripherals, RAM-code and `.data` copies). Stubs (`m.stub(addr, fn \| ret \| jump=)`), `m.call()`, `watch_writes()` with a guard, `trace_call()`, `preempt()` (suspend a call at an instruction address, run a second one inside it). `selftest` checks the harness. |
| `out/rx_e2e.py` / `ko1 rxpair` | The dock status message through mouse, radio fragments, dock Cpurad, dock app core and screen (uses the harness). |
| `work/scenarios/battery_replay.py` | The mouse battery thread on a scripted ADC series. |
| `work/scenarios/report_race.py` | Preemption scan of the report builder (stability task, H7). |
| `out/stats_patch.py check`, `out/verify_patch.py`, `out/rx_*_patch.py check`, `out/rx_verify_patch.py` | Per-build checkers. They keep their own Unicorn setup; porting them is stage 1's open part (build hashes must not change). |

Harness rules learned the hard way (all in `emu_harness.py`'s docstrings): a stub rewrites the PC and ends the
translation block; a global memory-write hook next to stubs made Unicorn skip a stub on its first execution, so write
logging is opt-in and ranged; `preempt()` takes an instruction address (a count restarts after every stub).
Receiver Cpurad and mouse RAM code are run at their flash addresses; calls within the RAM-code region keep their
offsets, calls out of it go through `ldr pc` thunks (V).
