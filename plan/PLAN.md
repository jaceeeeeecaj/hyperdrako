# Plans: index (rebuilt 2026-12-08)

Live plans below; the patch era's plans (01-10, 13-18, 21, 22, 25), its task briefs and the old index (PLAN_patch_era.md) are in
[archive/](archive/), under the same numbers: a `plan/NN` reference may point there. The patch pipeline itself was retired by plan/41
(source only). Read [AGENT_BRIEF.md](AGENT_BRIEF.md) first; recovery and flashing rules are in the repo's CLAUDE.md.

| # | File | What |
|---|---|---|
| 11 | [11-power-and-clocks.md](11-power-and-clocks.md) | Power and clock setup (research started 2026-10-29) |
| 12 | [12-lift-off-and-surfaces.md](12-lift-off-and-surfaces.md) | Lift-off and difficult surfaces (started 2026-10-30) |
| 19 | [19-link-telemetry.md](19-link-telemetry.md) | Link telemetry: counters, a tracer and a live reader for the radio (design, 2026-11-15) |
| 20 | [20-hop-protocol.md](20-hop-protocol.md) | Hop protocol: low-latency, low-jitter channel use (design, 2026-11-16) |
| 23 | [23-buttons.md](23-buttons.md) | the button path, rebuilt from the reference design (2026-11-20) |
| 24 | [24-timing-end-to-end.md](24-timing-end-to-end.md) | the motion pipeline end to end: same age for every sample, as small as possible (2026-11-21) |
| 26 | [26-stock-as-source.md](26-stock-as-source.md) | the stock firmware as our source (user, 2026-11-25) |
| 27 | [27-timing-framework.md](27-timing-framework.md) | Timing as a designed, measured property of our hot path |
| 28 | [28-real-8k-link.md](28-real-8k-link.md) | 8 kHz end to end (chain sync, the project proper) |
| 29 | [29-instant-first-count.md](29-instant-first-count.md) | The first count at low polling rates as fast as at 8 kHz |
| 30 | [30-usb-flow.md](30-usb-flow.md) | A deterministic report path: motion as state, the HID IN endpoint armed on the USB clock (2026-11-28) |
| 31 | [31-radio-pll.md](31-radio-pll.md) | the radio slot phase-locked to the USB SOF (replacing stock's band servo) |
| 32 | [32-boot-recorder.md](32-boot-recorder.md) | Boot to first motion: what decides the cursor's phase |
| 33 | [33-swd-and-boot-selector.md](33-swd-and-boot-selector.md) | SWD access and the mouse's boot selector (recovery from a dead-before-USB image) |
| 34 | [34-usb-debug-channel.md](34-usb-debug-channel.md) | A privileged debug channel over USB / the receiver (to outlive the SWD wires of plan/33) |
| 35 | [35-factory-backup.md](35-factory-backup.md) | Backing up the mouse's factory MRAM (the parts no update writes) |
| 36 | [36-usb-isr-debug.md](36-usb-isr-debug.md) | The debug channel answered in the USB interrupt (parallel access to a hung mouse, wired) |
| 37 | [37-e2e-age.md](37-e2e-age.md) | Each sample's age, sensor to host, measured on the devices on one clock (the gauge for chain sync) |
| 38 | [38-interference.md](38-interference.md) | what gets in the way of motion (2026-12-02) |
| 39 | [39-timing-chain.md](39-timing-chain.md) | the chain's timing windows, end to end (2026-12-03) |
| 40 | [40-alignment-design.md](40-alignment-design.md) | alignment, done properly: host-agnostic, lowest age, no disruption (2026-12-03, after 0.5.2-alpha.1) |
| 41 | [41-source-only.md](41-source-only.md) | source only: the patch pipeline and the features v5 did not use, removed (2026-12-03, the user's decision) |
| 42 | [42-fast-clicks.md](42-fast-clicks.md) | fast clicks without misclicks (2026-12-04) |
| 43 | [43-unattended-tightening.md](43-unattended-tightening.md) | the unattended tightening loop (methodology, 2026-12-04) |
| 44 | [44-16k-32k-readiness.md](44-16k-32k-readiness.md) | a chain ready for 16 / 32 kHz between the endpoints (research, 2026-12-04) |
| 45 | [45-wireless-algorithm.md](45-wireless-algorithm.md) | a wireless algorithm against interference that cannot make things worse (proposal, 2026-12-04) |
| 46 | [46-power-states.md](46-power-states.md) | sleep states, Competition (CE) mode, power without latency (parked, 2026-12-05) |
| 47 | [47-ota-dfu.md](47-ota-dfu.md) | firmware over the air: the mouse updated through the receiver (phase 1 done 2026-12-09: the bootloader's two slots) |
| 48 | [48-receiver-swd-and-crashlog.md](48-receiver-swd-and-crashlog.md) | The receiver: SWD, its boot selector, and a way back without SWD (2026-12-06) |
| 49 | [49-receiver-hrt-report-path.md](49-receiver-hrt-report-path.md) | The receiver's report path above the kernel's lock (HRT), the endpoint's one owner (2026-12-06) |
| 50 | [50-device-issues.md](50-device-issues.md) | The device-side issues after plan/49 (2026-12-06) |
| 51 | [51-sensor-probing.md](51-sensor-probing.md) | Probing the sensor: its frame clock and the stages firmware cannot see (2026-12-08) |
| 52 | [52-ota-bootloader-swd.md](52-ota-bootloader-swd.md) | OTA with the vendor bootloader doing the install: a small, safe change to it over SWD (plan, 2026-12-09) |
| 53 | [53-rigor.md](53-rigor.md) | rigor: the rules every change is held to (shared state, failures, lifecycles, wire collisions, capture before cure), the review checklist, the code audit and its findings (2026-12-10) |
| 54 | [54-store.md](54-store.md) | a store: our settings across restarts and power cycles on both devices (log in MRAM, RAM-first set, a writer thread; design, 2026-12-10) |
| 55 | [55-hot-path-isolation.md](55-hot-path-isolation.md) | the hot path kept apart from tangential features: tiers H0 / H1 / B / X, rules T1..T10 (gates, no work at hot level, one hot change per release, mechanical isolation proof, budgets, --lean), alpha.6..beta.4 classified (2026-12-10) |
| 56 | [56-processor-model.md](56-processor-model.md) | how the two processors work: boot, the priority ladder (decoded), the eight ways background work reaches the hot path, the readout (irqscope timeline, pcscope SWD sampling, static), patterns for the nRF54H20 with sources, the bottom-up review of beta.5 (2026-12-10) |
| 57 | [57-wireless-latency.md](57-wireless-latency.md) | the wireless path: every stage's latency and spread, the e2e gauge on today's config, idle-WFI, the phase-lock lead (26) (2026-12-10) |
| 58 | [58-global-resources-uicr.md](58-global-resources-uicr.md) | the chip's UICR / PERIPHCONF read over SWD: DPPIC133 not the radio core's; what a hardware SPI start would take and how dangerous (2026-12-10) |
| 59 | [59-shared-resources.md](59-shared-resources.md) | shared resources on the mouse's radio core: one owner each, the rules (2026-12-10) |
| 60 | [60-hardware-clocked-read.md](60-hardware-clocked-read.md) | the sensor read clocked by the radio's timer in hardware, `--radio-read` (2026-12-11) |
| 61 | [61-one-clock-pipeline.md](61-one-clock-pipeline.md) | **start here to resume (2026-12-11):** the one-clock pipeline, every stage's status, steps A (host poll position), B (frame lock on the radio clock: A/B pending), C (hardware SPI start) |
