# AGENT TASK: what LOD (lift-off distance) settings are actually possible on the KO-ONE (firmware v01.09.02.05)

You are analysing firmware for the **user's own mouse**. The question is what LOD behaviour is
possible at three levels, and where each limit comes from: the **protocol** (what a host can send), the
**firmware** (what the stock image implements) and the **sensor** (what the PAW3950 register may
support). Specific questions the user wants answered: can LOD go past 2 mm, can it be 1.5 mm, and what
is the real granularity? This is an **analysis task**: you produce tables, a report and an
experiment plan. You do **not** build patched firmware and you **never touch hardware**.

## 0. Hard rules

1. **Never run** any `ko1_flash.py` or `ko1_cfg.py` command that opens a device. The human runs hardware.
2. **Label every claim**: `V` verified in the binary by script (cite address/script), `P` public source
   (cite URL), `H` hypothesis (state the reasoning and a falsifying test), `U` unknown. Never promote H to
   V without a test. A checker script must fail if any claim or table cell lacks a label.
3. **Do not guess what an undocumented sensor register does.** Where a meaning is not in a cited public
   source it is `U`; an inference from a different PixArt sensor's datasheet is `H`.
4. Treat `CRDRAKO_54H_mouse_firmware_arch_analysis_en.md` (older builds v01.06/v01.07) as hints only.
   Its addresses do not apply to v1.9, and it says LOD handling is "backend/mode-dependent", which must be
   checked rather than assumed.
5. Do not modify the stock hex. Do not produce patched hex files. Candidate edits go in the experiment plan
   as address/old/new tables only.
6. Everything is reproducible by script from the stock hex; no hand-typed numbers except `P` citations.

## 1. Inputs

* `54H_mouse_Cpurad_App_v01.09.02.05.hex` (stock; base 0x0E067000, Thumb-2, Cortex-M33). Use
  `ko1_flash.load_hex()`.
* Panel bundle `index-fc0939af.js` (protocol class), `index-473cc18d.js` (UI), `env-models.json`.
* `ko1_cfg.py` (protocol reference). From earlier tasks, if present: `disasm/stock.asm`,
  `analysis/write_sites.csv`, `analysis/selection_logic.md`, `emulate.py`.
```
pip install capstone unicorn
```

## 2. What is already known

### Protocol and panel (V)
* Set LOD = group 1, cmd 0x08, payload `[profile, code]`; get = cmd 0x88, value in reply byte 7.
* Panel encoder: `code = value >= 1 ? value : (value*10)|128`. A fractional value >= 1 (e.g. 1.5) is
  truncated to 1 by the byte conversion. Panel decoder: `code < 128 ? code : (code-128)/10`.
* Panel options come from the model table `LOD "0.7;1;2"`. The panel also reads a sensor-model byte
  (group 1 cmd 0x8F): model 1 -> options `1;2` and DPIMax 26000; model 2 -> `0.7;1;2` and 30000.
* The panel greys nothing else about LOD; there is no UI path to other values.

### Firmware handler (V; found by hand, re-derive and extend)
The sensor worker dispatches message types through a `tbh` table at `0x0E07CEFA` (index = type - 1).
Message type 5 (LOD) is the handler at `0x0E07D09E`:
```
cache byte 0x2300BD28 <- code
if code bit7 == 0:
    page 0x18 (write 0x7F <- 0x18);  reg 0x7A <- (code & 0x7F) == 2 ? 0x8F : 0x85
elif (code & 0x7F) == 7:
    page 0x18;  reg 0x7A <- 0x00
else:
    nothing written
then 0x7F <- 0 (back to page 0)
```
Write sites: `0x0E07D0BA`, `0x0E07D0C4`, `0x0E07D0D6` (page select); value immediates at `0x0E07D0BE`
(0x8F), `0x0E07D0C8` (0x85), `0x0E07D0DA` (0x00). So the stock image distinguishes **three** behaviours:
2 mm, "everything else with bit 7 clear" (treated as 1 mm), and 0.7 mm (`0x87`); other bit-7 codes are stored
but ignored. There is no divide-by-10 anywhere in the firmware.

### Candidate facts to establish (hypotheses to test)
* `0x85` = 1 mm and `0x8F` = 2 mm look like an enable bit (0x80) plus a threshold rising by 0x0A per mm
  (about 0.1 mm per unit); 0.7 mm uses `0x00`, which does not fit that pattern (`H`, two data points).
* None of the six mode scripts (B, C, D, copy1-3) appears to write page 0x18 reg 0x7A, but they do write many
  other page-0x18/0x19/0x0C/0x14 registers whose values differ by mode (e.g. `0x18:0x79` = 0xCB vs 0xCC).
  Whether any of those change the **effective** LOD per mode is unknown (`U`).

## 3. Work plan (do in order; save an artifact at each step)

1. **Full path inventory for LOD.** Find every place the LOD code is created, stored, read or applied:
   the protocol handler for set/get (group 1 cmd 0x08/0x88; start from callers of the type-5 message poster
   near `0x0E07C8DC`), validation or clamping before storage, the profile byte that persists it (flash),
   the getter (does it return the profile byte or the cache `0x2300BD28`?), and every re-apply path
   (boot/profile apply, wake and sensor re-init, profile switch, perf-mode change, Competition). Output
   `analysis/lod_paths.md` with call graph and addresses.
2. **Exhaustive truth table.** For all 256 code values: what is stored, what is cached, which sensor writes
   happen (page, reg, value, order) and what the getter then returns. Generate by **Unicorn emulation** of
   the worker handler and the protocol handler (hook `0x0E06BDB8` to log writes), and cross-check against
   your static reading. Output `tables/lod_truth_table.csv`. State explicitly the answers for "3 mm", "1.5 mm",
   "0.5 mm" and every code the panel can emit.
3. **Is there any other host-reachable way to touch LOD or arbitrary sensor registers?** Enumerate every
   protocol group/command handler (including unknown or debug ones), and prove for each `write_reg` call
   site whether register number or value can come from host-controlled bytes. Say plainly whether a raw
   register pass-through exists. If none: the only LOD control from the host is the type-5 message.
4. **Register context.** Build `tables/lod_register_context.csv`: every write (all scripts, startup table,
   handlers) to page 0x18 and to any register whose neighbours are LOD-related, with values per mode.
   Report whether any script or startup write could override or modify reg 0x18:0x7A, and whether the value
   written by the handler survives a script application and a sensor re-init (or is re-sent).
5. **Does LOD depend on mode?** Compare the page-0x18/0x19 values across the six scripts. State which
   differences could plausibly affect lift detection (`H`) and which cannot be judged (`U`). Also check
   whether the firmware reads the sensor-model byte or any mode state inside the LOD path.
6. **Sensor-model dependence.** Find how the "sensor model" byte (group 1 cmd 0x8F) is derived (the
   identity probe near `0x0E07CB1E` reads product/revision registers), what values map to model 1 vs 2, and
   whether anything else in the firmware branches on it. Say which model the KO-ONE reports if the binary
   shows it, otherwise leave it to the human (`ko1_cfg.py info`).
7. **Public sources.** Search for what is public about LOD/lift-off control on PAW3950 and sibling PixArt
   sensors (PAW3395 and PMW33xx datasheets describe a lift-off configuration register; community
   write-ups; open-source firmware). For each source record URL, what it documents, and how it maps to
   `0x18:0x7A`. Do not quote more than a short phrase. Mark everything not on a PAW3950 page as `H`.
8. **Answer the user's questions** in a table, each with level of confidence: past 2 mm? 1.5 mm? finest
   step at the protocol layer, at the firmware layer, and (as `H`/`U`) at the sensor? Does it differ per
   mode or sensor model? Is it persisted per profile and re-applied after wake?
9. **Experiment plan** (analysis only). Design the cheapest safe experiments that would discover what the
   register supports, each as a same-size in-place edit table (address, old bytes, new bytes) with predicted
   outcome, risk and rollback. Examples to consider: change the 1 mm immediate (`0x0E07D0C8`) to values
   around the extrapolation, change the 2 mm immediate (`0x0E07D0BE`) upward, and a variant that makes the
   "bit 7 set" branch write `code`-derived values. Prefer one change per build. Note that edits must not
   alter instruction size or flags in a way that changes control flow.
10. **Measurement protocol and tool.** Write a repeatable lift-off test: a rig using stacked shim
    stock or plastic sheets of known thickness under the mouse feet while the sensor stays over a mat,
    how to read the cutoff height, repeats and controls (surface, DPI, mode held fixed; finish with a DPI
    change if the resident script matters). Write `scripts/lod_probe.py` (python-evdev) that counts motion
    events over a timed standardised slide at each height and prints a table. Unit-test it offline with
    synthetic data.

## 4. Gates (record each in `lod_report.md`)

* **G1 reproducibility**: one command regenerates every table from the stock hex.
* **G2 two-source agreement**: static decode and Unicorn emulation agree on all 256 codes.
* **G3 completeness**: all host-reachable paths to reg 0x18:0x7A are enumerated with a proof that no
  others exist (or the exceptions listed).
* **G4 evidence discipline**: the checker passes; every `V` cites an address or script.
* **G5 honesty on unknowns**: every `U` is in an "open questions" section with the cheapest way to resolve
  it (datasheet, logic analyzer on the sensor SPI bus, or a measured experiment).

## 5. Deliverables (`out/`)

`lod_report.md` (answers table first, then evidence), `analysis/lod_paths.md`,
`tables/lod_truth_table.csv`, `tables/lod_register_context.csv`, `sources.md`, `experiment_plan.md`,
`scripts/` (generators, Unicorn harness, checker, `lod_probe.py` with tests), `SHA256SUMS`.

## 6. Stop conditions (report, do not proceed)

* The protocol handler cannot be located or emulated: say exactly where the trail ends.
* A prior statement (including in this brief) is contradicted by the binary: state the contradiction first.
* A needed fact is `U` with no cheap resolution: list it instead of guessing.

## 7. What the human will do afterwards

Run `ko1_cfg.py info` to report the sensor-model byte, optionally run the lift-off rig for the stock
three settings as a baseline, and decide whether to commission an experimental build from the plan (built
and verified with the existing patch pipeline, flashed only after the canary has passed).
