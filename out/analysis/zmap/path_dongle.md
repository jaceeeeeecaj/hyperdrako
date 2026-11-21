# Stock hot paths in named terms: dongle (54H_dongle_Cpurad_App_v01.09.02.05.hex)

Per stage of the hot-path ledger: the instructions it runs, then each function with its count; Zephyr / nrfx / USB names from the
reference build match (out/analysis/zephyr_map.md), `vendor` otherwise, with the first repo note that discusses it.

## frame received: radio interrupt: 311 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0c541c | 213 | vendor | README_e2e_polling.md:72 |
| 0x0e0c3076 | 68 | vendor |  |
| 0x0e0c52e0 | 19 | vendor | out/analysis/abs_position.md:92 |
| 0x0e0c6308 | 5 | vendor | out/analysis/usb_submit_phase_background.md:405 |
| 0x0e0c634c | 2 | vendor | out/analysis/usb_submit_phase_background.md:330 |
| 0x0e0c62d4 | 2 | vendor |  |
| 0x0e0c4d08 | 2 | vendor | out/analysis/dongle_flow.md:3 |

## frame received: via vector 44: 321 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0c541c | 213 | vendor | README_e2e_polling.md:72 |
| 0x0e0c3076 | 68 | vendor |  |
| 0x0e0c52e0 | 19 | vendor | out/analysis/abs_position.md:92 |
| 0x0e0b4ab0 | 10 | vendor |  |
| 0x0e0c6308 | 5 | vendor | out/analysis/usb_submit_phase_background.md:405 |
| 0x0e0c634c | 2 | vendor | out/analysis/usb_submit_phase_background.md:330 |
| 0x0e0c62d4 | 2 | vendor |  |
| 0x0e0c4d08 | 2 | vendor | out/analysis/dongle_flow.md:3 |

## slot end, no frame: via vector 40: 58 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0c4df4 | 36 | vendor | out/analysis/chain_sync_static.md:69 |
| 0x0e0c5f3c | 12 | vendor | out/analysis/chain_sync_static.md:67 |
| 0x0e0b4ae4 | 10 | vendor |  |

## SOF callback (servo): 24 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0c541c | 24 | vendor | README_e2e_polling.md:72 |

## USB interrupt: SOF branch: 2 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0b7d64 | 2 | vendor | README_rx_abs.md:88 |

## dispatcher: delta frame: 151 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0c49a4 | 48 | vendor | README_latency.md:25 |
| 0x0e0b4d2c | 47 | vendor |  |
| 0x0e0c3076 | 34 | vendor |  |
| 0x0e0c53e4 | 17 | vendor | README_e2e_polling.md:68 |
| 0x0e0bd636 | 2 | vendor |  |
| 0x0e0c63c4 | 1 | vendor |  |
| 0x0e0c6334 | 1 | vendor |  |
| 0x0e0c44bc | 1 | vendor | README_fwir.md:81 |

## dispatcher: totals frame: 151 instructions

| function | instr | name | note |
|---|---|---|---|
| 0x0e0c49a4 | 48 | vendor | README_latency.md:25 |
| 0x0e0b4d2c | 47 | vendor |  |
| 0x0e0c3076 | 34 | vendor |  |
| 0x0e0c53e4 | 17 | vendor | README_e2e_polling.md:68 |
| 0x0e0bd636 | 2 | vendor |  |
| 0x0e0c63c4 | 1 | vendor |  |
| 0x0e0c6334 | 1 | vendor |  |
| 0x0e0c44bc | 1 | vendor | README_fwir.md:81 |

