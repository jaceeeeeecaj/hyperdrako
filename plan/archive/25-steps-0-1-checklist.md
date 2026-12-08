# plan/25 -- steps 0 and 1 of plan/24: what "complete" means (2026-11-25)

Step 0, ownership. Done when each has its file and its check:
- 0.1 every peripheral access has an owner, driver objects included (devices table from the image's device structs)
- 0.2 RAM: the whole used range accounted for (code, data, stacks, objects), the rest listed as unknown with its size
- 0.3 the modules' claims merged: every module's edit site -> the stock function it is in; hardware, RAM
- 0.4 mouse motion path in C: read interrupt, tick op, burst start, SPI end ... radio (the first three were missing)
- 0.5 dongle motion path in C; the USB arm / complete: Zephyr source, named, not rewritten
- 0.6 it composes with the modules of a real selection (functions a module edits stay the module's)
Step 1, the simulator. Done when:
- 1.1 both images on one clock, executing, with instruction time and preemption (levels, basepri, cooperative threads)
- 1.2 the sensor's frames (period, drift), the read timer, SPI time
- 1.3 the radio by its registers: DPPI gating, channel, loss, retry, ACK, grid correction
- 1.4 SOF, host polls with jitter and missed polls
- 1.5 p50 / p99 of every stage and of the age
- 1.6 it reproduces the hardware: chainstat's stages, the 696 Hz merging, missed ticks by speed, the off-grid share; build B runs in it
Not reachable without the user's device: `queuestat` on the mouse, build B's hardware numbers of today.

## Status 2026-11-25: every item done; what each rests on
- 0.1 `work/zdevices.py`: 34 / 29 peripherals, none without an owner. 0.2 `work/zram.py`: no range unowned. 0.3 `work/zclaims.py` (25 of the mouse's modules; `clicklog` and `motion-edge` do not
  compose alone; dongle modules: 13). 0.4, 0.5 `fw/motion`, `zmap/README.md`. 0.6 `motion_patch.py --on`, `tests/test_motion_on_modules.py`.
- 1.1 - 1.4 `out/chain2.py`. 1.5 printed by it. 1.6 `work/chain2_replay.py`, `chain2_cal.py`, `chain2_grid.py`, `tests/test_chain2.py`.
- Fitted, so not evidence by themselves: the USB hop times, the arrival phase, the slow tail (its frequency is measured). Not fitted: missed ticks by speed, gap sizes, 696 Hz, the depth-2 run.
- Open by nature: `queuestat` (predicts 7..8 waiting at depth 8), the 1.24 ms itself, the off-grid share of a given run (its phase is unknown).
