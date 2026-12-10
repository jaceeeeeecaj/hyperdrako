# PAW3950DM-T5QU datasheet notes (v1.1, 29 Feb 2024, user-supplied PDF `lol.pdf`; printed page numbers run about 3 ahead of the TOC)

Only the parts that matter for latency. Everything here is the datasheet's own statement (V for "what the datasheet says"); whether the mouse firmware does it is checked separately.

## Rest states (power state section, printed pp. 22-24 and register tables pp. 74-77)
* RUN -> REST1 after 1 s without motion (`Run_Downshift` 0x77 x `Run_Downshift_Mult` 0x7D, 50 us units), REST1 -> REST2 after 10 s (0x79, mult 0x7E[2:0]), REST2 -> REST3 after 600 s (0x7B, mult 0x7E[6:4]). Bank 0x00.
* In a rest state the chip looks for motion every `Rest_Period`: REST1 1 ms (0x78), REST2 100 ms (0x7A, x4 ms), REST3 504 ms (0x7C, x8 ms). Wake-up response is up to 2 x the rest period: **< 2 ms from REST1, < 200 ms from REST2, < 1 s from REST3** (Table 11, high-performance mode).
* Rest can be disabled: read register 0x40, set bit 7, write it back (clear it to enable).
* The firmware's sensor scripts write `0x40 = 0x83` (bit 7 set, per `README_e2e_polling.md`), so with this datasheet's meaning the stock mouse has rest disabled and the sensor never sleeps: no sensor wake-up latency after a pause (H until the register is read back on a mouse; `ko1 cfg` has a sensor register read).

## Motion output (printed pp. 45-50)
* The chip accumulates motion in Delta_X/Y (regs 0x03..0x06, burst reg 0x16); the MOTION bit (reg 0x02 bit 7) is set and the MOTION pin (active low) asserts when motion data is available; reading the data clears both. Delta registers are per completed frame: there is no sub-frame (half frame) data.
* Burst read: byte 0 is the motion register; if the motion bit is 0 the host ends the burst (that is the cheap "nothing to read" path).

## Motion Sync (printed pp. 56-57)
* On by default after init. Off: page 0x0D reg 0x48 = 0xFC, on: 0xFD (bank switch via 0x7F around it). Makes the report-vs-time plot smoother (the datasheet's figures 29/30).
* Requirement with Motion Sync on: the host must poll at a **fixed, consistent interval (+-2 %)** whenever the MOTION pin is low, and must read the motion data **twice** after the pin goes low. Maximum polling rate: **1 kHz in high-performance and low-power gaming mode, 8 kHz corded**, 125 Hz office, 1 kHz glass. The mouse's wireless read rates are 2/4/8 kHz, above that 1 kHz limit in these modes (H: the stock firmware may configure something else).
* With Motion Sync off the MOTION pin goes low whenever the delta registers are non-zero.

## Register map and the vendor's mode setups (printed pp. 33-44, 62-77) — what is and is not documented
Named registers (bank 0x00): 0x02 Motion (bit7 MOT, bit5 Reset_Flag, bit3 Lift_Stat, bit2 OP_Mode 1=gaming/office 0=glass, bits1:0 OP_State 00 run/01..11 rest 1..3), 0x03-0x06 deltas, 0x07 SQUAL, 0x08-0x0C raw data sum/max/min/shutter, 0x15 Observation, 0x16 Motion_Burst, 0x40 Performance (bit7 AWAKE: **1 = rest disabled**; bits 1:0 are written by the mode setups: HP gaming 00, low power 01, office 10; corded writes the whole byte 0x83), 0x47 Set_Resolution, 0x48/0x49 and 0x4A/0x4B resolution X/Y (value = CPI/50 - 1: 0x0063 = 5000, 0x018F = 20000, 0x0257 = 30000), 0x56 Angle_Snap (0x0D enables), 0x5B axis control, 0x5C Motion_Control (bit7 motion pin polarity), 0x74-0x7E rest timers. Bank 0x05 0x77/0x78 Angle_Tune. Bank 0x0D 0x4F Ripple_Control (0x80 off, 0x82 on), 0x48 Motion Sync (0xFC off / 0xFD on). **Bank 0x18 0x7A Lift_Config: three discrete settings, 0x00 = A, 0x85 = B, 0x8F = C (no millimetre scale given; the text says A is the power-on default while the table's default is 0x85).** Manual lift calibration (bank 0x18: 0x41, 0x43, 0x47, 0x59 set up, results read from 0x7B/0x7C/0x7D and written back) is the only other documented lift item.

Everything else the user asked about (banks 0x05/0x06/0x09/0x0C/0x18/0x19 bulk registers) is **not described**; it appears only as values inside the mode setups, so only these facts are known:
* The vendor has four setups: HP gaming (<=1 kHz), low power (<=1 kHz), corded <7000 cpi (<=8 kHz, rest off), corded >=7000 cpi (<=8 kHz, rest off) and office (125 Hz). The mouse's scripts B and C match corded <7000 and >=7000 (C is the one used above 6999 cpi), and competition mode uses C's values.
* bank 0x06 0x53: 0x03 in HP, LP, office and corded <7000; 0x02 in corded >=7000 (the 12k / 20k fps pair seen in the firmware). No other frame-rate values are given. 0x6D/0x6E (bank 6): 0x8F/0x70 (all except corded >=7000), 0x98/0x80 for corded >=7000, with 0x6F 0x04 (HP, LP, office) or 0x07 (corded). They change only together with 0x53 in the vendor's setups, so they very likely belong to that frame-rate set (H: do not poke 0x53 alone).
* bank 0x05 0x6D/0x6E: 0xB8/0xCF (HP, corded <7000), 0xB8/0xDF (low power, office), 0xA7/0xCD (corded >=7000). 0x5F 0x90 or 0x80 (>=7000), 0x51 0x40 (HP, LP, corded <7000), 0x10 (>=7000), 0x28 (office). 0x44 is 0x05 in every setup (bit 6 clear). Not named.
* bank 0x00 0x4E/0x4F and 0x51/0x52: written as pairs after the bank switch back to 0: 0x004F in HP/LP/corded <7000 and 0x0095 in corded >=7000, which with the resolution formula (v+1) x 50 gives 4000 and 7500 -- exactly the downshift caps of scripts B and C. So yes: 16-bit values (0x4E high / 0x4F low, 0x51 high / 0x52 low, H from the pairing), DPI = (v+1) x 50 (V arithmetic, H register meaning).
* bank 0x0C 0x4A..0x4D: HP and LP: 0x4A 0x1C, 0x4B 0x14, 0x4C 0x4F, **0x4D 0x02**; corded: 0x4A 0x20, 0x4B 0x1F, 0x4C 0x5C, **0x4D 0x90** (the set-down register: the "reduced" value 0x02 is the vendor's own HP/LP value). 0x4E = 0x0A in the init flow only; **nothing says 0x0C:0x4E is lift-off** (lift is bank 0x18).
* bank 0x09 (0x40-0x73): 0x40 0x01 (HP, corded <7000, office) or 0x03 (>=7000); 0x44 0x88 or 0x98; 0x47 0x00 or 0x18; 0x4F 0x0C or 0x00; 0x51 0x04 or 0x11; 0x55 0x3F or 0x54; 0x59 0x0F or 0x20; 0x73 0x0C or 0x0E. These are the registers that differ in the corded >=7000 setup, so competition mode = the vendor's 8 kHz, 20k-fps, >=7000 cpi setup. The datasheet does not say whether they are filtering or motion processing, nor whether they add latency.
* bank 0x19 0x41..0x4C: 0x41 0x32; 0x47 0x12 (HP, LP), 0x24 (corded), 0x64 (office); 0x4B and 0x4C 0x01 (HP, LP) or 0x02 (corded, office). Not described.
* The stock `0x40 = 0x83` read on the mouse (2026-10-28, `ko1 cfg peek 0x40`) equals the vendor's corded-mode value: bit 7 set (rest disabled, so no sensor wake-up delay) and mode bits 11. Motion Sync is off on that mouse (user).
* Rest timers 0x77-0x7E at 0xFF (competition mode) matter only if rest is enabled, which `0x40 = 0x83` already prevents.

## The register map read out (2026-12-10, work/sensor_dump.py; data: out/analysis/sensor_regs/)

* Registers 0x00..0x3F read the same in every bank; only 0x40..0x7E are banked (0x7F the bank select). 0x00 = 0x53 (product ID).
* Banks 0x00, 0x05, 0x06, 0x07, 0x09, 0x0C, 0x0D, 0x18 (the ones the init scripts write): 13 live registers between two passes, all image
  statistics / exposure (0x07 SQUAL, 0x09 / 0x0A raw max / min, bank 9 0x5F, bank 0x0C 0x4F). Bank 7 0x42 = the frame period P (plan/57).
* Banks 0x01..0x16 hold undocumented content; live between passes: bank 0x0B 0x40..0x55 (4-byte groups, signed 32-bit values near 0:
  motion-estimation internals, H), bank 0x01 0x50 / 0x53 (0x53 changes completely between 40 ms reads, its neighbours do not: an 8-bit
  counter candidate, U), bank 0x08 0x44 / 0x46 / 0x56 (statistics).
* **Hazard:** a read at about **bank 0x16 reg 0x6F** (or just after) put the sensor into a state where every read returns 0x00 (product ID
  included) until the mouse re-initialises it (a soft reset: the link-mode switch). Never sweep bank 0x16 past 0x6E or banks 0x17..0x1F;
  no damage seen (after the re-init every register read back as before).
* **Fast sampling** (fw/sensor/paw_main.c code 2 << 24, work/sensor_sample.py: one register read 64 times back to back in the sensor thread,
  ~23 us a read, stamped on the read timer): no frame counter. The live registers are per-frame statistics, updated once a frame (16k-b:
  changes every ~65 us between reads 23 us apart): **bank 0x01 reg 0x53** (a new value almost every frame: 25 distinct in 64 reads; it
  changes with the mouse still), bank 0x0B 0x40..0x55, bank 0x08 0x44, SQUAL (0x07; repeats between frames). Bank 0's raw data (0x08
  sum, 0x09 max, 0x0A min) barely move (+-1 a few times a frame period). Shutter 0x0C constant on a still desk. A frame-boundary probe
  for a frame lock that works without motion: read 0x01:53 a few us apart and see where it changes (plan/57).
