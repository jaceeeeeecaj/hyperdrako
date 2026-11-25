# Stock hot paths in named terms: mouse (54H_mouse_Cpurad_App_v01.09.02.05.hex)

Per stage of the hot-path ledger: the instructions it runs, then each function with its count; Zephyr / nrfx / USB names from the
reference build match (out/analysis/zephyr_map.md), `vendor` otherwise, with the first repo note that discusses it.

## read timer interrupt: 143 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e07cc84 | 38 | vendor | README_click.md:38 |
| 0x0e06c0a8 | 34 | vendor | README_e2e_polling.md:20 |
| 0x0e0709b4 | 23 | vendor | README_e2e_polling.md:21 |
| 0x0e06a9c4 | 22 | vendor | out/analysis/sensor_phase.md:15 |
| 0x0e06bf3c | 8 | vendor | README_e2e_polling.md:23 |
| 0x0e073844 | 7 | _arch_isr_direct_pm |  |
| 0x0e073384 | 6 | z_arm_exc_exit |  |
| 0x0e08334e | 5 | vendor |  |

## SPI end interrupt: 113 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e06ba8c | 37 | vendor | README_e2e_polling.md:25 |
| 0x0e07ca04 | 34 | vendor | README_e2e_polling.md:25 |
| 0x0e07d83a | 9 | nrf_gpio_pin_set |  |
| 0x0e06ba38 | 9 | nrf_gpio_pin_port_decode |  |
| 0x0e073844 | 7 | _arch_isr_direct_pm |  |
| 0x0e073384 | 6 | z_arm_exc_exit |  |
| 0x0e08334e | 5 | vendor |  |
| 0x0e07d89a | 5 | vendor |  |
| 0x0e07b370 | 1 | z_impl_k_sem_give |  |

## motion sample: sum and send: 73 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0705f8 | 65 | vendor | README_e2e_polling.md:26 |
| 0x0e07d932 | 3 | vendor | out/analysis/mouse_flow.md:75 |
| 0x0e06e448 | 1 | vendor | out/analysis/mouse_flow.md:75 |
| 0x0e084e98 | 1 | vendor | out/analysis/abs_position.md:45 |
| 0x0e084ea0 | 1 | vendor | README_e2e_polling.md:27 |
| 0x0e06b964 | 1 | vendor | out/analysis/mouse_flow.md:75 |
| 0x0e068b9c | 1 | vendor | out/analysis/anti_slam.md:32 |

## idle sample: 39 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0705f8 | 34 | vendor | README_e2e_polling.md:26 |
| 0x0e07d932 | 2 | vendor | out/analysis/mouse_flow.md:75 |
| 0x0e06e448 | 1 | vendor | out/analysis/mouse_flow.md:75 |
| 0x0e084e98 | 1 | vendor | out/analysis/abs_position.md:45 |
| 0x0e068b9c | 1 | vendor | out/analysis/anti_slam.md:32 |

## slot end: build the frame: 299 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e088b6c | 118 | vendor | README_latency.md:22 |
| 0x0e084ca4 | 76 | memcpy | out/analysis/selection_logic.md:32 |
| 0x0e088a20 | 65 | vendor | README_e2e_polling.md:32 |
| 0x0e0893e8 | 19 | vendor | out/analysis/eager_wake.md:30 |
| 0x0e08908c | 16 | vendor | out/analysis/abs_position.md:125 |
| 0x0e089328 | 3 | vendor | README_e2e_polling.md:30 |
| 0x0e089524 | 2 | vendor |  |

## slot end: idle, worst of 130: 146 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e088b6c | 76 | vendor | README_latency.md:22 |
| 0x0e088a20 | 41 | vendor | README_e2e_polling.md:32 |
| 0x0e08908c | 16 | vendor | out/analysis/abs_position.md:125 |
| 0x0e087b04 | 8 | vendor | out/analysis/abs_position.md:107 |
| 0x0e089328 | 3 | vendor | README_e2e_polling.md:30 |
| 0x0e088e6a | 2 | vendor | out/analysis/hop_static.md:107 |

## slot end: no ACK, resend: 130 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e088b6c | 67 | vendor | README_latency.md:22 |
| 0x0e084ca4 | 38 | memcpy | out/analysis/selection_logic.md:32 |
| 0x0e08908c | 16 | vendor | out/analysis/abs_position.md:125 |
| 0x0e087b04 | 8 | vendor | out/analysis/abs_position.md:107 |
| 0x0e089524 | 1 | vendor |  |

## button edge: left press: 129 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e086c6c | 54 | vendor | README_click.md:132 |
| 0x0e087508 | 47 | vendor | README_click.md:40 |
| 0x0e06a7c8 | 13 | vendor |  |
| 0x0e06a89c | 3 | vendor | README_debounce.md:224 |
| 0x0e06a8c0 | 3 | vendor | out/analysis/button_path.md:28 |
| 0x0e07d6e2 | 2 | vendor | plan/01-click-path.md:41 |
| 0x0e089534 | 1 | vendor | plan/01-click-path.md:41 |
| 0x0e089514 | 1 | vendor |  |
| 0x0e08964c | 1 | vendor |  |
| 0x0e07b000 | 1 | z_impl_k_msgq_put |  |
| 0x0e0895b4 | 1 | vendor |  |
| 0x0e08951c | 1 | vendor |  |
| 0x0e086abc | 1 | vendor | README_debounce.md:180 |

