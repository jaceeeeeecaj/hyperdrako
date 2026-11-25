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
