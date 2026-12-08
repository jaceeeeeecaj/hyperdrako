# SPDT / fast-safe click report (plan/archive/tasks/AGENT_TASK_spdt_click.md)

| Gate | Status |
|---|---|
| S1 | **Passed.** Both main switches are SPDT with NC and NO on MCU pins: left NC P0.08 / NO P0.05, right NC P2.10 / NO P2.09 (measured with the pin logger on hardware: `README_pinlog.md`). The earlier "10-entry table" lead was a table of GPIO ports; Speed Click only swaps the debounce timer-start function. |
| S2 | **Done.** Design in `README_click.md`: poll the contacts at the report tick, drop the stock left/right report in fast and safe mode, report through the firmware's own report function. The interrupt path and its re-arming stay stock. |
| S3 | **Passed in emulation.** Poller against a model (6400 ticks), hook equal to stock outside the dropped case (96), the real engine + hook + poller on nine two-contact traces at three rates (81). Mutation checks fail as they should. |
| S4 | **Done.** `ko1 cfg click-mode stock|fast|safe` (set/get/show), fake-device tests, `README_click.md`. |
| S5 | **Not done.** Hardware-timer debounce below 1 ms needs a proven-free timer; not needed by fast or safe mode. |

Not proven: behaviour on a mouse, interaction with sleep and wake, and fast mode on a chattering switch. Hardware test plan: `README_click.md`.
