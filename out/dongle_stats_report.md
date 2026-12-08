# Receiver report (plan/archive/tasks/AGENT_TASK_dongle_telemetry.md gates)

| Gate | Status |
|---|---|
| G1 map | Partial. Image bases, sizes, thread entries of the app core, the bootloader-entry handler, integrity scan done; the RX/USB path and the counter sites (section 3 of the task) are not mapped yet. |
| G2 flash + recovery + canary | **Tooling done, simulator-tested; hardware steps pending.** Details below. One open risk (U): recovery from a flashed Cpurad image that crashes. |
| G3 patch checks | Not started (telemetry patch). |
| G4 reproducibility | `ko1 patch RXCANARY CPUAPP.hex CPURAD.hex` regenerates the canary pair; checksums in `out/SHA256SUMS`. |
| G5 open questions | Listed below. |

## G2: flashing, verify, dump

**Protocol (P, from the panel bundle `index-fc0939af.js` / `index-d61b9cb8.js` and `Config/env-models.json`,
fetched 2026-10-20 from panel.crdrako.com):**

* Receiver app `373E:006B`, bootloader `373E:B06B`. Two files: `Receiver4K8KFWFile_00` =
  `54H_dongle_Cpuapp_App_v01.09.02.05.hex`, `_01` = `54H_dongle_Cpurad_App_v01.09.02.05.hex`;
  `ReceiverOneMcuMultiHex 1`. Both files on the panel server match the repo copies (SHA-256 below).
* Same `0xB0` command set as the mouse (`enterBL`, `getBLFWVer` 0x80, `erase` 0x01, `program` 0x02,
  read-back 0x83, `exitBL` 0x04); the MCU index (0 = Cpuapp, 1 = Cpurad) goes in the target byte `[2]`.
* Sequence: `enterBL(0)` once; wait for a bootloader version containing `B`; MCU 0: erase, program, verify;
  MCU 1: wait for `getBLFWVer(1)`, erase, program, verify; `exitBL(1)`; reopen `006B` and read the versions.
* Delays: MCU 0 1 ms per packet / 1 ms per 4 KiB / 1 ms per read; MCU 1 4 / 5 / 5 ms.

**Tooling (V, simulator):** `ko1_flash.py --device receiver` (`ko1 fw --device receiver ...`):
`info`, `dump` (both MCUs, layout-identical to the official files with `--like`), `flash` (both images in one
session, MCU chosen by image base, unknown bases refused, `--single` needed to write only one), `verify`,
`enter-bl`, `exit-bl`. `tests/fake_hid.py` simulates the two-MCU receiver and asserts that no packet writes
outside the targeted MCU's image. Tests: `test_program_packets_match_the_panel` (our packets equal a
line-by-line port of the panel's hex reader + packet builder, for the mouse, both receiver images and both
canaries), `test_receiver_dump_flash_verify_roundtrip`, `test_receiver_flash_guards`,
`test_receiver_canaries_reproducible`, `test_ko1_patch_and_fetch_receiver`.

**Bootloader entry (V):** the receiver's Cpurad handles group 0 / cmd 0 / `[6]=0xB0` at `0x0E0B2BB6` with the
same instructions as the mouse (`0x0E06FDA0`): store `0xA55AA55A` to `0x2FC0F000 + 0xFFC`, wait 100 ms
(`movs r0,#0x64`), `cpsid i`, reset. The Cpuapp image has no `cmp #0xB0` handler at all (whole-image scan with
`skipdata`, full coverage checked).

**Integrity (evidence, not proof):** `work/image_integrity.py` finds no CRC/SHA/MD5 constants and no
image-size/end constants in either receiver image, the same result as the mouse image (whose patched builds
boot). The only hits are a 2-byte coincidence and the vector-table base (VTOR). Whether the receiver's
bootloader checks anything is settled by the canary.

**Recovery:**

| Failure | Way back | Label |
|---|---|---|
| Flash stops part way (unplug, error, Ctrl-C) | Bootloader stays as `B06B`; `flash` detects it and is re-run | P (panel flow), V (simulator) |
| Flashed Cpuapp image misbehaves | Bootloader entry is handled by the Cpurad, so `flash` stock should still work | H: falsified if the Cpurad waits on the Cpuapp at boot (not checked) |
| Flashed Cpurad image crashes before USB commands work | None known from the host. Debug port (SWD) of the nRF54H20 as a last resort | **U** |

So the receiver safety gate (`plan/archive/tasks/AGENT_TASKS_NEXT.md`) is: backup with `dump`, re-flash stock and verify, the
canary, and only then functional builds; Cpurad patches add nothing before USB is up and never touch the
bootloader-entry handler.

**Canary (V, by script):** `work/find_canary.py` (re-derives the mouse's already-proven canary byte
`0x0E06806F`, as a check of itself). The receiver toolchain pads with a `nop` before literal pools rather than
zeros; the chosen sites are such a `nop` right after a `bx lr`, in text that runs from flash; no branch,
literal load, data pointer or tbb/tbh table reaches them; the byte change makes the halfword `mov r0, r0`.

| Spec | Byte | Old → new | Patched hex SHA-256 |
|---|---|---|---|
| `patch_spec_RXCANARY_APP.json` | `0x0E03B2BB` (after `bx lr` at `0x0E03B2B8`) | `bf` → `46` | `52d27c78ef08615eab51faf01f8c0f312e01558d477e117a5b5164431c398197` |
| `patch_spec_RXCANARY_RAD.json` | `0x0E0B1D9B` (after `bx lr` at `0x0E0B1D98`) | `bf` → `46` | `b22b340748c2cc81cf520c5174c362f98c3758aeb4dadaac30cd66c16d835c2d` |

Stock SHA-256: Cpuapp `21c5f7339842d415c4b697fee59cbc7c3c17c3cc0e7dfad1fafdabe2fdcc141d`, Cpurad
`921b7583c57d3a06a57af643e37229f75d2bf23546c56d6bc639f4b34bb99c08`.

### Hardware results

* **2026-10-20, `dump` (V, hardware):** `ko1 fw --device receiver dump --like <both stock files>` on the user's
  receiver produced `receiver_backup_app.hex` and `receiver_backup_rad.hex`, both byte-identical to the
  official files (SHA-256 `21c5f733…` / `921b7583…`). Shown on hardware: bootloader entry from `006B`, the
  `B06B` bootloader, `0xB0` read-back with target 0 (Cpuapp) and 1 (Cpurad) at the panel's addresses, exit
  back to the app. The receiver runs stock v01.09.02.05 on both cores.

* **2026-10-20, canary (V, hardware):** the user flashed the `RXCANARY` pair
  (`patched_RXCANARY_APP.hex` `52d27c78…`, `patched_RXCANARY_RAD.hex` `b22b3407…`) with
  `ko1 fw --device receiver flash` and the receiver booted. So the bootloader writes both cores through this
  tool and accepts a modified image on each: no signature or CRC check on either core. (The `verify`
  output and the normal-use check of mouse/battery %/screen were not pasted; re-run `verify` to record it.)

### Receiver safety gate (`plan/archive/tasks/AGENT_TASKS_NEXT.md`)

| Condition | Status |
|---|---|
| flash, verify shown | flash: done on hardware (canary booted). verify: simulator; hardware run to confirm |
| stock receiver backed up with `dump` | done, identical to the official files |
| canary flashed and verified | flashed and booted |
| recovery from a bad image | interrupted flash: P + simulator; crashing Cpurad image: **U** (see above) |

Functional receiver builds may now be built and checked. Every Cpurad build keeps the rules above (nothing
new before USB is up, bootloader-entry handler untouched), since a crashing Cpurad image has no known way back.

## Open questions (U)

* Recovery from a crashing Cpurad image (above). Cheapest evidence: find whether the bootloader also stays up
  when the app area is invalid (first word `0xFFFFFFFF`) — the panel's interrupted-update path suggests so —
  and whether the receiver has a hardware button path into the bootloader (none seen in the app images).
* Whether the Cpurad waits for the Cpuapp at boot (decides how safe Cpuapp-only patches are).
* Whether `exitBL(0)` after flashing only the Cpuapp is accepted (the tool always exits with target 1, like
  the panel).
