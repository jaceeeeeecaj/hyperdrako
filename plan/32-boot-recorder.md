# 32. Boot to first motion: what decides the cursor's phase

Goal: find everything that can change the total phase of cursor motion between boots (priorities, order, timer start
phases, assumptions), measured, not modelled. Probes in C (relink wraps, pointer words, snapshots), no asm in vendor code.

## Step 0: where priorities and order are decided (static read, 2026-11-29)

Tools: `out/analysis/zmap` tables, call sites with constant arguments (scratch `boot/sites.py`, `who.py`).
Zephyr level mapping here: prio + 3 -> hardware level (0 = highest, 7 = lowest); flags 1 (zero latency) -> 0; prio -4 wraps to 7.

### Interrupt priorities

| IRQ | what | mouse: set where -> level | dongle: set where -> level |
|---|---|---|---|
| 40 | slot timer (TIMER020) | link set-up 0x0E071E44 -> **0** (system mode thread, prio 9); RF test 0x0E071B28 -> **7** | link set-up 0x0E0B4584 -> **0** (main); RF test 0x0E0B41C0 -> **7** |
| 44 | radio | link set-up 0x0E071EA4 (argument computed) -> 1 | 0x0E0B45E8 -> 1 |
| 418 | mouse: read timer | 0x0E06C138 (main) -> **7** (prio -4 wraps; our `--irq-level` overrides) | timer130: never set (reset default) |
| 421 | mouse: SPI end | 0x0E06BB0C -> 7 | - |
| 308 | mouse: GPIOTE (motion pin) | 0x0E0699CC -> 7 | - |
| 434 | mouse: buttons | 0x0E0693F4 -> 5 | - |
| 37 | EGU020 | 0x0E06ACDC -> 5 | 0x0E0B4880 -> 6 |
| 109, 134, 96, 105, 386, 420, 454 | GRTC (kernel tick), USB, IPC, GPIOTE130, SAADC, PWM, UART | Zephyr drivers -> 4 | same -> 4 |

* IRQ 40's two set-ups: the level-7 one runs only from the RF-test thread, which only the protocol command 0xA0 creates
  (0xB0 = bootloader), started 3125 ticks (100 ms) later. Not reached in normal use; if 0xA0 is ever sent, the slot timer
  sits at the lowest level until the next link set-up. Record it anyway (the recorder checks IRQ 40's level at every milestone).
* Level 4 is shared: on the mouse the read path (with `--irq-level 4`) ties with the kernel tick, USB, IPC, battery ADC, LED PWM;
  on the dongle the USB interrupt (SOF, usbdirect, servo/PLL) ties with the kernel tick and IPC. Equal levels do not preempt:
  whichever is pending first runs first. A periodic one (the LED thread sleeps 32 ticks = 1 ms; dongle threads 63 ticks = 2 ms)
  beats against the 125 us grid with a phase fixed at boot. **Candidate for per-boot phase.**

### Threads (priority; negative = cooperative)

Mouse: PAW3950 Poll done 6 and macro Main 6 share a level; 9: SPI_Prepare, rf_voice, system mode; 10: Sleep Wakeup, Protocol cmd,
RF_RX_DECODE. Time slicing compiled in, slice 625 ticks (20 ms): matters only if a thread runs 20 ms without blocking.
Created suspended and resumed later: mouse 0x0E072464 (link set-up, from the system mode thread), dongle 0x0E0B4BB8 (link set-up, main).
Mouse radio set-up happens in the system mode thread (prio 9), so its time after reset depends on scheduling; the dongle's is in main.

### Sleeps (ticks of 31.25 kHz): periodic wakeups that interfere

Mouse: LED effect 32 (1 ms), PAW main 4, battery / sleep check 1563, 0x0E06CDDC 25000, usbd_app 157, 0x0E07CB1C 313.
Dongle: 63 (2 ms) in usbd_app's loops, 0x0E0B32CC, Keep CPU alive; 25000 in 0x0E0B20A0.

## Step 1: the recorder (to build)

One record format on both devices: (16 MHz time, kind, id, value); ring in retained RAM, read out over USB as the traces.
* C wraps (relink, symbolic): `arm_irq_priority_set`, `arm_irq_enable/disable`, `z_impl_k_thread_create` (+ each thread
  entry's first run via its pointer word), `z_impl_k_thread_suspend/resume`, `k_sched_lock/unlock`, the link set-ups above,
  timer starts in named drivers, clock start-up, USB enumeration, first SOF, first sync, first slot, first read, first motion.
* Snapshots at milestones (C): all NVIC levels and enables, BASEPRI, every timer's counter / compares / prescaler, DPPI channel
  links, thread priorities and states, the slot / read / SOF phases.
* Inline writes (vendor code storing straight to a timer or DPPI): seen by the snapshots; convert that function when its time matters.
* After first motion: the phase chain per frame (read -> slot -> frame -> arrival -> endpoint -> SOF), as now.
* `work/boot_diff.py`: N boots per device, flags every event whose order, value or time varies.
