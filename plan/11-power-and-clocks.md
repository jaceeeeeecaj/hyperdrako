# 11. Power and clock setup (research started 2026-10-29)

Goal (user): the most stable clock setup and good power management, as little dynamic clocking as possible; downclock rather than thermal-throttle.

## What the documentation says (Nordic, nRF Connect SDK; web sources at the end)
* Clock domains: LFCLK, HFXO, FLL16M, application-core HSFLL, radio-core HSFLL, secure-domain HSFLL, global HSFLL. Local HSFLLs are "clocked at their highest frequency by default". Only the application core (DVFS-capable) has runtime frequency requests (64 / 128 / 320 MHz via the system controller's DVFS service). The global HSFLL (fabric, MRAM, RAM, fast peripherals) is requested through GDFS: 64 / 128 / 256 / 320 MHz.
* No page mentions temperature or thermal throttling for this chip. Lowering a local HSFLL makes the CPU run longer and raises energy use.
* Sleep states: Active, Idle (not clocked, cache kept), Idle with cache disabled (min residency 1 ms, exit latency 7 us), local suspend to RAM (DVFS domains only). `pm_policy_state_lock_get()` / `pm_policy_latency_request_add()` keep a domain out of deep states.

## What the images do (verified in the firmware, `work/pm_survey.py`, `work/flow_map.py`, `out/clock_patch.py`)
* **Mouse = radio-core image only.** No application core runs there, so no CPU frequency scaling exists for it at all.
* **Idle is a bare WFI.** The idle thread (`0x0E072734`) loops on `arch_cpu_idle` (`0x0E07E770`). The SoC's `pm_state_set` (`0x0E074130`: cache-disabled idle, `0x0E0740B4` / `0x0E074110` = cache power down / up through the MEMCONF power control at `0x53012000 + 0x500`, bits 6 and 7 = the radio core's icache and dcache) is linked in but has no caller and no pointer anywhere in the image. The policy-driven sleep states are not used, so there is no cold-cache wake-up to remove.
* **Global HSFLL is driven once, to the lowest setting.** Device `hsfll120` (configuration table 64 / 128 / 256 / 320 MHz) is Nordic's `nrf_hsfll_global` driver. Its init (`0x0E076DC4` mouse, `0x0E0B8848` dongle radio core) asks GDFS for `GDFS_FREQ_LOW` (`movs r0, #3`, 64 MHz) and waits for the confirmation. The only other caller of the GDFS request function is the driver's own work handler, and no other code references the device, so nothing ever requests another frequency: **the global clock is a constant 64 MHz after boot** in the mouse and the dongle's radio core. (Nordic's Kconfig: "The GDFS service will default to HIGH frequency until it receives a lower frequency request", i.e. 320 MHz is the power-on state and stock firmware lowers it.)
* **HFXO is requested with radio sessions.** Mouse `0x0E06CBD8` requests it through the clock driver (`api->request`), waits, then starts the radio side; `0x0E06CC24` releases it. While the link is up it stays on; the start-up cost (about 800 us per Nordic) is paid when a radio session starts.
* **Dongle application core** links the DVFS handler (`dvfs_service_handler_task_id` string); what it requests is not yet read.
* Radio-core CPU frequency: fixed (Nordic: 256 MHz); no software control found or expected.

## Why the global clock may matter here
Every access to a global-domain register (report timer `0x5F9A2000`, GPIO ports `0x5F938000`, SPI) and every instruction-cache refill from MRAM crosses the fabric, which runs at the global HSFLL frequency. README_latency.md already found the report timer "in a slower clock domain". At 64 MHz those accesses are about five times slower than at 320 MHz; ISR length, and the variance of it, is partly this. Raising the global clock is a constant, not dynamic; it costs current while the global domain is awake.

## The experiment (`out/clock_patch.py`)
One byte per image: the GDFS setting in that boot request (0 = 320 MHz, 1 = 256, 2 = 128, 3 = 64 stock). Found through the device structure, not a fixed address; the checker proves exactly one byte differs.
* Builds: `patched_RXABSSOF_G320_RAD.hex` (dongle radio core; always flashed with `patched_RXLAYOUT_APP.hex`). The mouse no longer needs a separate file: its click builds carry the slider (below), and `clock_patch.py` refuses them (the request there goes through WGCL).
* Other values: `python3 out/clock_patch.py spec IN.hex --freq medhigh|medlow|low -o SPEC.json`, then `out/apply_patch.py IN.hex SPEC.json OUT.hex`, then `clock_patch.py check`.
* Protocol: change one thing at a time. (1) Mouse only: `ko1 e2e smoke --label g64`, then flash G320, `ko1 e2e smoke --label g320`, three runs each, `ko1 e2e compare`. (2) Dongle only, same. (3) Both. Watch battery drain of the mouse over a day.
* Risk: low. 320 MHz is the chip's power-on state, so the request is a no-op for the system controller. Costs mouse battery. Not tested on a device; no emulation of the system controller exists.

## Decision (user, 2026-10-29): a static clock chosen by `ko1 install`, no run-time setting
A saved `ko1 cfg set clock` slider was built first (a settings-block byte, a boot function in front of the driver's request, commands 0xF3..0xF7) and then **removed**: too much new firmware code for a setting that is only applied at power-up. The click builds are back to exactly the earlier checked builds (rebuilt byte for byte). What stays:
* `ko1 install --clock 64|128|256|320` builds the one-byte variant (`out/clock_patch.py`, checked) of the mouse build and of the dongle's radio core, whichever is being installed (`DEFAULT_CLOCK` at the top of the install section of `ko1.py`, 64 = stock = unchanged). To change the clock, install again.
* Experiment protocol: change one thing at a time (mouse, then dongle at 320 on its own), `ko1 e2e smoke` three times each, `ko1 e2e compare`; watch the mouse's battery. A run on 2026-10-29 had the mouse at 128 MHz after a power-up and "felt so different"; the polling rate had also changed from 2000 to 4000 Hz, so that comparison is not clean.

## Open
* Cost in battery of 320 MHz on the mouse (needs a measurement; 128 / 256 as middle options).
* Read the dongle application core's DVFS requests; the screen core is not timing critical.
* MRAM latency / auto-power-down (set by the system controller); the `mram@e000000` device is used by the settings writes.
* Whether radio-core local HSFLL can be touched (LRCCONF) - not needed unless the CPU clock proves to vary.

## Sources
https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/app_dev/device_guides/nrf54h/ug_nrf54h20_architecture_clockman.html ,
.../ug_nrf54h20_architecture_pm.html , .../ug_nrf54h20_pm_optimization.html ; Zephyr `soc/nordic/nrf54h/soc_power.c`, `drivers/clock_control/clock_control_nrf_hsfll_global.c`, `Kconfig.nrf` (CLOCK_CONTROL_NRF_HSFLL_GLOBAL_REQ_LOW_FREQ).

## Sleep states, Competition mode, power without latency (2026-12-05)

Parked: plan/46-power-states.md.
