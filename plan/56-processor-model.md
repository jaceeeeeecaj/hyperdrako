# 56 -- how the two processors really work: boot, who runs when, how background work reaches the hot path, the readout, the patterns, and a bottom-up review of beta.5 (2026-12-10)

The user, 2026-12-10: "wtf is the bootstrap process and how can background stuff potentially affect everything ... how work gets divided and
prioritized ... a readout of all interrupts, timeline-wise ... what are the right approaches for this MCU", then: "gather intelligence on
correct MCU embedded patterns for this MCU ... look at beta.5's hot path and the state of the processors, build it partially bottom up; the
code needs to check out".

This file is the model. plan/55 is the rulebook built on it, and plan/53 covers state and failure paths. Labels: **V** verified (code, a
register read, a measurement), **H** inferred, **U** unknown, **N** Nordic's documentation (sources at the end; secondhand summaries are
marked as such).

## 1. The platform (both devices: nRF54H20, our code on the radio core)

* **CPU.** Radio core: a Cortex-M33. Nordic gives its clock as 256 MHz (N). Our builds set a `--clock` of 64 / 128 / 256: the radio core's
  clock divider (V, ko1 --clock). 8 interrupt priority levels (3 bits, V).
* **Memories:**
  * **Radio-core local RAM, 0x23000000..** Single-cycle, "TCM-like", recommended for timing-critical code and data (N). Stock already runs
    its radio block from here (0x0E086AB4 -> 0x23000C58, V). `--hot-ram` moves our read chain here too (V).
  * **MRAM_10, 0x0E000000..0x0E0FFFFF:** executable images (N). Fetches from it go through a cache. A miss costs wait states we have not
    measured (U), and an MRAM access can wake the global domain (N).
  * **MRAM_11, 0x0E100000..:** writable data. "Writes can increase access latency for other cores reading from MRAM_11" (N, from a
    summary). Several things of ours live here: the mouse app's tail (it runs to 0x0E106000), the secondary slot where OTA stages,
    and the store (receiver 0x0E1FB000, mouse planned 0x0E1FB800).
  * Global RAM, 0x2F000000. Retained RAM, 0x2FC0F000: secure-only, survives a reset of the radio core (V, plan/33).
* **Peripherals: two kinds, and the cost of touching them differs.**
  * **Local to the radio domain (0x53xxxxxx):** RADIO 0x5302C000, TIMER020 0x53028000 (the slot grid), EGU020, WDT010. Fast.
  * **Global domain (0x5Fxxxxxx):** the read timer 0x5F9A2000, the report timer 0x5F9A3000, GRTC 0x5F99C000, GPIOTE130 0x5F934000,
    SPIM, USBHS. These run on a 16 MHz clock, and a faster core "wastes multiple cycles waiting for the peripherals to respond" (N).
  * So every register read or write to a 0x5F address on the hot path is a stall of several dozen CPU cycles at 128 / 256 MHz (H: the
    exact number is U). Polling one is the worst case (hotpath_ledger's note on the report timer).
* **Power states.** Nordic's example values (N, not measured on ours): an idle state with the cache off has a 7 us exit latency; s2ram
  33 us; the HFXO starts in ~800 us. Whether the vendor image lets the radio core enter these while the link runs is U. If it does, the
  first instruction after an event pays the wake-up and refills the cache. How much background work keeps the core awake changes that.

## 2. Boot, from power to a moving cursor

1. **Chip level (N):** the system controller's ROM powers up MRAM and the secure domain. The secure domain's ROM checks IronSide SE
   (0x0E000000..0x0E02FFFF, which faults on every read from the debugger, V). IronSide configures global resources and releases the
   application core (0x0E030000) and the radio core, which start in parallel from MRAM.
2. **The radio core's boot selector, 0x0E048000** (V, plan/33). It runs at every radio-core reset, in this order:
   * the reset reason plus the retained magic 0x2FC0FFFC -> the bootloader;
   * else wheel + both side buttons held for 50 ms -> the bootloader;
   * else the retained words: run the app, or copy an update (secondary -> primary, 0x9F000 bytes), or the bootloader;
   * else an image check, then **the app at 0x0E067000**.
3. **Zephyr start-up inside the app** (H: standard Zephyr 4.1 / NCS 3.1, the versions are V from the boot banner):
   * the reset vector, then data / bss initialised, then the RAM-resident blocks copied from MRAM into local RAM;
   * the init levels in order: PRE_KERNEL_1 (clock control, the interrupt controller, the GRTC system timer), PRE_KERNEL_2, POST_KERNEL
     (drivers: SPIM, GPIOTE, the radio, the USB stack), APPLICATION;
   * then main(). The vendor's main creates its threads (§3), starts the watchdog (1 s, V plan/50), the sensor and the radio; USB
     enumerates (wired) or the link comes up.
4. **Where our code joins** (V):
   * Relinked functions run whenever stock calls them, from the first call, so anything we put in start-up code runs before USB.
     That is the brick rule's reason: plan/32 bricked a mouse this way.
   * Tick hooks (bn_tick) start at the first 1.024 ms tick, after the kernel is up.
   * The receiver's store loads in the keep-alive thread's first pass.
   * The crash log decides at boot whether to go to the bootloader.
5. **Why boot matters for timing.** The lifecycles (plan/53 R4) run through here: link-up, relink and wake each re-run part of this
   path. State that is "not ready yet" at the first tick (the storm's root) is decided here.

## 3. Who runs when: the priority ladder (V: decoded from every irq_connect call, `fwir_analyze.py irqs`, 2026-12-10)

Hardware level 0 is the highest. Equal levels never preempt one another: a level-4 handler that is running delays every other level-4
interrupt until it returns. Zephyr's `irq_lock()` (and every kernel critical section: `k_sem_give`, scheduler, timers) raises BASEPRI.
That masks every level except the zero-latency ones (flags 1).

### Mouse (stock levels; `--irq-level 4` moves 418 / 421 / 308 to level 4)

| Level | IRQ (handler) | Masked by the kernel's lock? |
|---|---|---|
| 0, zero latency | 40 slot timer (slot_end) | no |
| 1, zero latency | 44 radio (radio_ack / ACK handler) | no |
| 4 | 96 (?), **105 GPIOTE130** (buttons, onset), **109 GRTC = the kernel's system clock: k_timer callbacks run here, stock's 1.024 ms tick 0x0E06BFFC and our bn_tick (H: the identification is by its 0x5F99C000 accesses)**, 134 USBHS, 386, 420, 454 | yes |
| 5 | 37 EGU020, 434 | yes |
| 7 (stock) / **4 (our --irq-level 4)** | **418 read timer, 421 SPI end** (the read chain), 308 (buttons) | yes |

Threads (Zephyr numbering; negative = cooperative, never preempted by another thread):
* usbd_app -16, usbd -8 and the dwc2 driver thread -8;
* system work queue 0 (the per-button debounce timers);
* Button event Main 2;
* **PAW3950 Poll done 6** (the motion callback, unless `path direct`), macro Main 6;
* PAW3950 Main 7;
* RF_RX_RECV 8; SPI_Prepare, rf_voice, system mode 9; Protocol cmd, RF_RX_DECODE, Sleep check 10;
* LED 11, battery 12, Keep CPU alive 14.

**What `--irq-level 4` means.** It puts the read chain at the level of the busiest group: USB, GPIOTE and the system clock. The read
interrupt can no longer be preempted by the system clock's work, but it waits behind it. Every k_timer callback (stock's tick, our
bn_tick: the boot log, the reset snapshot, sbtn and its radio sends) that is running when a read is due delays that read by the
callback's whole length. At stock's level 7 the opposite held: everything at level 4 preempted the read.

### Receiver

| Level | IRQ | Masked by the kernel's lock? |
|---|---|---|
| 0, zero latency | 40 slot timer | no |
| 1, zero latency | 44 radio | no |
| 4 | 96, 105, 109 (GRTC, the system clock), **134 USBHS**, 454 | yes |
| 6 | **37 EGU (rx_put_isr: the frame from the radio to the dispatcher)** | yes |

Threads: SPI_Prepare -13 (in fact the motion / HID message consumer), usbd -8, RF_RX_RECV -6, SPI_update_Long 3, Protocol cmd 10,
Keep CPU alive 14 (our store's writer). The two cooperative threads share the HID ring without a lock. That is safe only because neither
preempts the other (dongle_flow.md).

## 4. How background work reaches the hot path: the eight channels

A low-priority thread cannot preempt an interrupt, so how can it delay one? Through these. Each comes with an example found in this
repo, or a suspect.

1. **The kernel's lock.** Any thread, at any priority, that calls into the kernel (`k_sleep`, `k_sem_give`, `k_msgq_put`, a timer start)
   briefly masks every non-zero-latency interrupt: the read chain, USB, GPIOTE, the EGU. A background loop that does this often adds
   latency to everything.
   * V, plan/50 / 862ef1a: the receiver's dispatch stalls were stock's 2 ms k_sleep loops holding z_tick_sleep's lock.
2. **The same level.** Everything at level 4 queues behind whatever level-4 handler is running (§3). Work added to the system clock's
   callbacks is work added in front of the read chain (with `--irq-level 4`) and of USB.
3. **Cooperative threads.** On the receiver, a USB event waits for the -13 consumer to block, and vice versa (dongle_flow.md).
4. **Memory.**
   * Code fetched from MRAM pays cache misses. Background code that runs through a lot of MRAM evicts the hot path's cached lines
     (H, U by how much).
   * MRAM_11 writes (the store, OTA staging) slow MRAM_11 reads (N).
   * Moving code shifts which lines collide in the cache, so an unrelated feature can change hot timing just by moving it (H; plan/55 T6
     counts placement).
5. **The global domain's bus.** Every 0x5F peripheral access stalls for the slow clock (N). A background thread polling a global
   register shares that bridge with the hot path's accesses (H).
6. **Power states.** If background work keeps the core awake or asleep differently, the hot path's wake-up latency and cache refill
   change with it (N; whether the vendor image enters these states with the link up is U).
7. **Shared queues and state.** The radio's send queues, the msgq, `send` called from five contexts (fwir). A background producer fills
   a queue the hot path needs, or holds its lock. (V: the storm and the queued boot-time reports, plan/53.)
8. **The radio schedule.** Anything that changes what a slot carries or when the mouse answers (V: B173 in OTA builds, plan/55 T5).

## 5. The readout: three instruments, each seeing what the others cannot

### A. irqscope: a timeline of every interrupt and thread switch (firmware; trace builds only, a tangential feature under plan/55)

* **The vector table in RAM, every entry a stub:**
  * the stub stamps entry (DWT CYCCNT: one load, cycle resolution) and the IRQ number into a RAM ring;
  * calls the original handler as a function (a Cortex-M handler is an ordinary function);
  * stamps exit.
* **PendSV** (Zephyr's context switch) is wrapped the same way, and its exit stamps the incoming thread (`_kernel.current`), so thread
  switches appear on the timeline too.
* **Latency for timer interrupts:** entry time minus the compare value that fired. A long latency with no other handler running means
  someone held the kernel's lock. This is how channel 1 is caught without instrumenting every lock.
* **Outputs:**
  * a 16..32 KB ring of 8-byte records (~2000..4000 events: tens of ms at ~30 k interrupts / s), recorded in windows: armed, then stopped
    by a trigger such as a late read or a gap (as the trace's triggers do);
  * per-vector counters that run all the time: count, total cycles, longest run, longest latency.
* **On the host:**
  * the dump goes out over the debug channel (or bulk);
  * `ko1 irqscope` converts it to Chrome / Perfetto trace JSON, viewed in our own timeline page or Perfetto, one lane per IRQ and per
    thread;
  * the counters are shown as a table.
* **Its own cost** (~10..20 cycles per entry and exit, H) is measured and printed with every capture. It perturbs what it measures,
  equally in both builds of an A/B.

### B. pcscope: where the CPU spends its time, from outside (SWD, zero firmware change)

* The Teensy (already wired to the mouse) reads the M33's DWT PC sample register (PCSR, 0xE000101C) in a loop over SWD.
* Each sample is mapped to its function and context using the zmap names (out/analysis/zmap) and the build's symbols.
* It works on **any image, including alpha.5, beta.3, beta.4 and stock**, so it compares versions without building anything into them.
* It reads the CPU share of each function and context, and how often the core is idle (WFI).
* **U:** whether PCSR is implemented on this core (it is optional; an unimplemented one reads 0xFFFFFFFF), and the sample rate the
  bit-banged SWD reaches (H: tens of thousands a second; statistical, so it needs seconds of samples). The first test answers both.

### C. Static: before anything runs (exists)

* fwir's passes on any image:
  * `irqs`: the table above;
  * `critical`: code under BASEPRI or cpsid, with lengths;
  * `interference`: what can delay a function;
  * `flash`: hot instructions fetched from MRAM;
  * `shared`: state written from contexts that preempt each other.
* hotpath_ledger: instructions per hot row. **Broken on current builds:** it writes stock RAM addresses that the hot-RAM layout has
  moved. To fix, plan/55 §4.5.

## 6. The patterns for this MCU (what correct looks like)

* **P1. Let the hardware keep time.**
  * Timer compare -> DPPI -> SPIM START, GRTC / TIMER capture of an event via DPPI: hardware triggers have fixed latency, CPU interrupts
    do not (N: Nordic's PPI sequencer does exactly timer-driven SPIM transfers).
  * Where a timestamp matters, capture it in hardware, never by reading a timer in software after an interrupt. The stock servo's
    software capture is a known defect (dongle_flow.md).
* **P2. Hot code and hot data in radio-core local RAM; nothing on the hot path fetched from MRAM** (N; fwir `flash` = 0 is the proof).
  MRAM_11 writes only while the hot path is idle, or proven harmless by measurement.
* **P3. Few global-domain register accesses on the hot path, and never a poll of one.** Read a global register once and keep the value;
  prefer local peripherals (0x53) and events routed by DPPI. Count accesses per hot row (the ledger already counts peripheral
  accesses).
* **P4. Priorities by deadline, not by habit:**
  * hard deadlines in zero-latency interrupts, which may call no kernel API and touch no kernel-inspected data (N);
  * the hot chain on a level nothing tangential shares;
  * interrupts that call the kernel kept short;
  * a hand-off to a thread only when the work cannot be bounded, since each hop is a context switch and a scheduling wait (N).
* **P5. Every critical section is a latency for every masked interrupt.** Know the longest one in each image (fwir `critical`; irqscope
  latency) and give it a budget.
* **P6. Between contexts: lock-free single-producer / single-consumer rings or latest-wins mailboxes.** Not kernel queues on the hot path
  (N: Nordic's real-time framework uses exactly a latest-wins mailbox -> zero-latency IRQ -> fixed queue -> EGU doorbell -> workqueue).
  Each shared word has one owner (plan/53 R1).
* **P7. Bounded work per interrupt:** no unbounded loops, no busy-waits, no allocation, no logging in hot or zero-latency contexts (N).
* **P8. Power and latency are configured, not left to chance:** request a latency bound while the link runs (pm_policy, MRAM low-latency
  mode; N). What the vendor image does is U, to read.
* **P9. Measure at both ends with known instrument cost, and report the spread** (plan/55 §3).

## 7. The bottom-up review of beta.5 (the code must check out)

beta.5 is alpha.5 plus the storm fix: the last version that felt right. It is the base to understand and verify first. The current dev is
then reviewed as differences from it.

Layer by layer. Each layer writes its findings into `out/analysis/state_beta5_<device>.md` with V / H / U, and goes on only when every
item is verified or listed as a finding to fix.

* **L0, the platform as configured.** Clock (--clock 128 vs the documented 256: what the divider really gives), cache on / off, the MRAM
  latency mode, which power states are enabled, and what code and data are in local RAM vs MRAM (from the build's map: every hot function
  located).
* **L1, interrupts as built.** The vector table and every level with the build's flags (`--irq-level 4`); the longest critical section in
  each context (fwir `critical`); measured on the hardware with irqscope: the rate, duration and latency of every interrupt.
* **L2, threads and kernel objects.** Every thread, its priority, what it blocks on, and what it hands to whom (semaphores, queues, k_timer
  callbacks). The hand-offs on the motion path and on the click path. The CPU share per context with pcscope.
* **L3, the hot chain, function by function.** For each one:
  * its context;
  * the owner and invariant of every shared word it touches (plan/53 R1);
  * its instruction count (the ledger, fixed);
  * where it fetches from (RAM / MRAM);
  * every peripheral it touches (local / global, polled or not);
  * every failure path (plan/53 R3);
  * against P1..P7, the deviations listed.
* **L4, everything else, classified by plan/55's tiers.** What runs at level 4 alongside the read chain, what calls the kernel how often,
  what touches MRAM_11.

Then the same review for the receiver, and then dev's features one at a time against the reviewed beta.5 (plan/55 T3).

## 8. Order of work

1. pcscope's first test on the mouse (PCSR present? samples a second?). It needs only the Teensy sketch, no firmware.
2. L0 / L1 for beta.5's mouse from the build and fwir (static), and the ledger fixed (plan/55 §4.5).
3. irqscope (firmware + host), first on beta.5's mouse, then the receiver.
4. L2..L4 with the measurements, then the receiver, then dev's differences.

## Sources (N)

* Nordic: nRF54H20 memory layout, https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/app_dev/device_guides/nrf54h/ug_nrf54h20_architecture_memory.html
* Nordic: nRF54H20 power management optimization, https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/app_dev/device_guides/nrf54h/ug_nrf54h20_pm_optimization.html
* Nordic: nRF54H20 boot sequence, https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/app_dev/device_guides/nrf54h/ug_nrf54h20_architecture_boot.html
* Nordic: nRF54H20 domains (clocks, global peripherals at 16 MHz), https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/app_dev/device_guides/nrf54h/ug_nrf54h20_architecture_cpu.html
* Nordic: App-domain real-time framework (RTFW), https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/libraries/others/rtfw.html
* Nordic: PPI sequencer, https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/drivers/ppi_seq.html
* Zephyr: interrupts (direct ISRs, zero-latency rules, offloading), https://docs.zephyrproject.org/latest/kernel/services/interrupts.html
* Zephyr: tracing hooks (sys_trace_isr_enter / exit, thread switch), https://docs.zephyrproject.org/latest/services/tracing/index.html
* Nordic DevZone: ZLI and irq_lock (MPSL's zero-latency interrupts cannot be masked), https://devzone.nordicsemi.com/f/nordic-q-a/91827/config_zero_latency_irqs-zli-and-mpsl---blocking-irqs-not-possible
* Memfault: profiling firmware on Cortex-M (PC sampling), https://interrupt.memfault.com/blog/profiling-firmware-on-cortex-m

The memory and power pages were read through a fetch tool that returned summaries of their lower parts. Their numbers are marked N and
are to be checked against the nRF54H20 product specification before anything depends on them.

## Status (2026-12-10): pcscope's first readout, the mouse on beta.5

* **The sampler works** (V): the Teensy sketch's `pcs N` reads DWT PCSR without halting. With `half 2` it takes ~850 samples a second
  with no failed reads (`half 10` ~235 a second, the default 50 ~50). PCSR is implemented on this core.
* **The image on the mouse is beta.5 from the panel, with `--irq-level 3`** (manifest). Rebuilt in the beta.5 worktree, its code bytes
  matched the device's bytes at the hot spot (read over SWD), so its ELF symbolises the samples. Stock addresses do **not** apply:
  source builds relink stock's functions (U_<stock address> symbols in the build's a.elf).
* **81 % of 12 113 samples: stock's "Keep CPU alive" thread (entry 0x0E06ABBC, priority 14) spinning.** Its loop: k_sem_take(A), a
  semaphore call, k_sem_take(B), then `while (flag) ;` on a byte in local RAM. **0 samples in WFI.** The core never sleeps while this
  runs: the vendor keeps it awake on purpose (no wake-up latency, the cache stays warm; P8). So the real work fits in ~19 % of the
  CPU, and the background spin costs nothing on the bus (a RAM byte, a loop the cache holds). But anything that stops this spin (a
  change to that thread, its semaphores or its flag) would bring sleep states and their wake-up latency into the hot path: a channel 6
  hazard to check in every build. On the receiver the same thread is the store's writer (plan/54); st_idle returns at once when idle.
* The mouse's activity during the capture (idle / moving, cable / wireless) was not recorded: the next captures are labelled (idle,
  constant synthetic motion, clicks) and long (60 s).
* Tools: `pcs.py` / `pcmap.py` in the session scratchpad; to make into `work/pcscope.py` (capture, symbolise with the build's ELF, per
  function / thread / context table, A/B of two captures).

### Captures 2026-12-10 (work/pcscope.py; 60 s each, 51 000 samples; the mouse on its cable, fresh boot after each flash; same flags, Q3)

| Build, mode | keep-alive spin | asleep (arch_cpu_idle) | the rest (work) |
|---|---|---|---|
| beta.5, auto (cable), idle | 81.3 % | 0 % | 18.7 % |
| dev (+ota), auto (cable), idle | **0 %** | **77.7 %** | 22.3 % |
| beta.5, link mode (radio), idle | 18.2 % | ~37 % | ~45 % |
| dev, link mode, idle | 16.8 % | ~37 % | ~46 % |
| beta.5, link mode, synthetic motion | 15.1 % | 33.3 % | 51.6 % |
| dev, link mode, synthetic motion | 14.6 % | 34.5 % | 50.9 % |
| beta.5, auto (cable), synthetic motion | 56.3 % | 0 % | 43.7 % |

* **With the radio running, beta.5 and dev spend the CPU the same way** (every function within a few tenths of a percent; the dev
  features cost no measurable CPU). **Both sleep a third of the time between radio events**, so stock's keep-alive covers only part of the
  radio's activity: in between, the idle thread runs `pm_system_suspend`. Which power state it then enters is U. If it is a deep one,
  every read interrupt that lands in that window pays the exit latency and a cache refill: a jitter source in stock and every build alike.
* **On the cable (no radio), beta.5 keeps the core awake and dev lets it sleep.** Same mode, same boot. The keep-alive's on / off
  functions (0x0E06AC88 / 0x0E06ACB4) are callbacks in the vendor radio's config block (0x23009D90 + 0x38 / + 0x3C, filled by
  0x0E071C9C). One of dev's changes alters when they run on the cable: to bisect with plan/55's `--no-X` builds.
* **The keep-alive pattern** (a priority-14 thread spinning on a RAM flag so the idle thread never runs) is a workaround, not the right
  tool. Zephyr's own is a PM constraint: `pm_policy_state_lock_get()` on the states that must not be entered, or
  `pm_policy_latency_request_add()` with the latency the hot path tolerates. The idle thread then only executes WFI: the core stops its
  clock, keeps its state and cache, and wakes in about the interrupt's own latency, at a fraction of the power. To try as a hot-path
  change (plan/55 T3): a constraint held while the link is up, the spin left idle, A/B on jitter (irqscope latency, jitter_ab) and on
  battery current.

### The sleep states, from the code (V, stock image; the relinked builds keep stock's tables)

The image's PM state table (pm_state_cpu_get_all -> 0x0E085E30) holds two states for the radio core:
* SUSPEND_TO_IDLE substate 2: minimum residency 5000 us, exit latency 7 us;
* SUSPEND_TO_RAM: minimum residency 200 000 us, exit latency 33 us.

`pm_policy_next_state` (0x0E07E5EA) picks the deepest unlocked state whose residency + latency fits before the next kernel timeout.
Stock's 1.024 ms k_timer tick is always pending, so neither state ever fits while it runs: **the core only ever does plain WFI**
(arch_cpu_idle), and wakes in about the interrupt's own latency. Deep sleep is not in the hot path. (H: unless the tick timer is
stopped in a long-idle mode; then SUSPEND_TO_IDLE with its 7 us could be taken.)

What the idle path does cost: every idle entry runs the policy (pm_system_suspend -> pm_policy_next_state -> the per-state lock check)
**with interrupts locked** (Zephyr's idle loop locks before the PM call and unlocks in arch_cpu_idle's WFI; H for this build, standard
Zephyr). A read, SPI-end or USB interrupt that arrives in that window waits for it. The pm_* functions take ~1.5 % of the CPU during
radio use (captures above), spread over thousands of idle entries a second: short windows, many of them. The keep-alive spin avoids
this by never letting the idle thread run. Candidate fix (a hot-path change, plan/55 T3): while the link is up, idle goes straight to
WFI without the policy (or the policy's states locked and its walk skipped). Measured by irqscope's latency for the read interrupt,
before and after.

Battery operation over SWD: the Teensy did not connect with the cable out (ground reference); not pursued. irqscope reads out through
the receiver, so the battery case is measured with it instead.

## Status (2026-12-10, later): irqscope v1 and the idle-WFI A/B

* **The cable keep-alive difference was not dev's** (R9: the first comparison was confounded). Bisect: lean dev (no sbtn / button net /
  boot log / reset info / OTA) no spin; with the frequency term off no spin; beta.5 with RAM moved 0x400 no spin; **plain beta.5 again
  no spin either**. Whether stock's radio code leaves the keep-alive on while cabled depends on history not yet pinned down (a link-mode
  round trip did not bring it back). Stock behaviour, in every build; not on the radio path, where the builds are equal.
* **irqscope v1 = the read interrupt's latency** (`KO1_MOUSE_RDLAT=1`, fw/motion/mouse_motion.c rl_take; work/rdlat.py): the read
  timer's count captured at read_isr's start (it clears at its compare event), a 1/4 us histogram read twice over the debug peek and
  differenced. The all-interrupt timeline (vector wrapping) is v2, still to do.
* **Idle straight to WFI** (`KO1_MOUSE_IDLEWFI=1`, idle_pm at the idle loop's pm_system_suspend call 0x0E07AFEC; off by default, plan/55
  T3). The idle loop raises BASEPRI 0x60 (masks levels 3..7, the read chain included) before the timeout lookup and the policy. With the
  radio on or the cable in, idle_pm returns "no state" and the loop goes to WFI; otherwise stock's policy runs. Wiring checked in the
  built image (call site -> veneer -> idle_pm in RAM; the radio flag relocated; the fallback to the relinked pm_system_suspend). A
  runtime switch for A / B: the debug channel's 'I' (iw_off), `rdlat.py --alternate`.
* **Results** (dev + --ota, Q3, link mode = the radio carries motion; reads delayed over 5 us):

| | separate flashes A1 / B1 | A2 / B2 | one build, switched ABBA, 8 x 2 x 8 s |
|---|---|---|---|
| link idle, policy | 0.26 %, max 10.0 us | 0.022 %, max 7.25 us | 0.076 %, max 9.25 us, p99 3.0 |
| link idle, WFI | 0.0016 %, max 6.25 us | 0.0000 %, max 4.75 us | 0.0028 %, max 8.0 us, p99 2.5 |
| link motion, policy | 0.19 %, max 11.5 us | 0.027 %, max 6.25 us | 0.141 %, max 9.0 us, p99 3.0 |
| link motion, WFI | 0.0024 %, max 5.5 us | 0.0008 %, max 6.0 us | 0.0021 %, max 6.25 us, p99 2.25 |

  Cable (auto mode, the keep-alive off this time), interleaved: policy 0.35 % over 5 us, max 10.0 us, p99 3.0; WFI 0.17 %, max 9.5
  us, p99 2.5: half, so on the cable most of the remaining slow reads have another cause (U: USB's kernel calls, irq_lock elsewhere;
  irqscope v2's job).
  Every link-mode comparison favours WFI: the reads over 5 us drop 27..67x in the interleaved run. Run-to-run spread between flashes
  is large (A1 vs A2: 10x), so interleaved runs of one build are the method; separate flashes only as a check.
* Next: the battery case (rdlat over the receiver: `--via receiver`), then the switch as a ko1 option with its default decided by the
  user, then irqscope v2.
