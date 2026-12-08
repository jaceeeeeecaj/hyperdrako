# AGENT TASK: receiver dock screen layout (Phase Lock, channel/quality) + receiver build verifier

> **Status (2026-10-21, done in emulation, not flashed):** L1, L2, L3 met with protocol v2 (backward compatible
> both ways): `out/rx_verify_patch.py`, `out/analysis/status_packet.md`, `out/rx_link_patch.py` (mouse
> `ABLODLOCKDBRX`), `out/rx_layout_patch.py` (dock `RXLAYOUT_APP`), `out/rx_e2e.py` (message path through all four
> images), `README_rx_layout.md`. PHASE LOCK shows OFF or the lead in us, SIGNAL the quality number. Channel number not drawn (carried in the extension).
> G5 (boot path) is a 300k-instruction bounded trace, not a proof. The first, non-compatible variant (phase lock
> in the motion-sync bit) was replaced.
> Original status: not started. Split out of `AGENT_TASK_dongle_screen.md` (read its sections 1 and
> 1b first: everything below builds on them). Depends on nothing that is not already in the repo.

## The request (user, 2026-10-20)

Dock screen today, top to bottom (labels left, values right):

| Line | Shows | Image ids (`work/rx_screen_images.py`) |
|---|---|---|
| 1 | `CRDRAKO` + 4 signal bars (bars "not used") | `0x01`; bars `0x02`–`0x06` |
| 2 | DPI 800 | label `0x07`, number |
| 3 | BATTERY 44 % | `0x08`, number, `%` `0x0a` |
| 4 | POLLING RATE 2000 Hz | `0x09`, number, `Hz` `0x0b` |
| 5 | MOTION SYNC off | `0x0c`, `ON` `0x0d` / `OFF` `0x0e` |
| 6 | SPEED CLICK both | `0x0f`, `BOTH` `0x10` / `LEFT` `0x11` / `RIGHT` `0x12` / `OFF` `0x13` |
| 7 | CE MODE off | `0x14`, `ON` `0x15` / `OFF` `0x16` |

Wanted:
1. Remove line 1 (CRDRAKO + bars).
2. Replace MOTION SYNC with **PHASE LOCK** (the hyperdrako mouse feature: on/off; lead optional).
3. Replace CE MODE with the **active radio channel** or **channel quality**.
4. Receiver builds go through the same verification flow as mouse builds (`ko1 patch` → independent verifier →
   feature checker), not only a feature checker.

## 0. Hard rules (inherited, plus)

1. Never open a device; the human flashes and tests. Label claims V / P / H / U.
2. Same-size edit specs only, applied by `out/apply_patch.py`; stock files untouched.
3. **No receiver radio-core (Cpurad) changes in this task.** None are needed (section 1); a crashing Cpurad
   image has no known host-side recovery (`out/dongle_stats_report.md`).
4. Mouse changes follow the mouse rules in `AGENT_TASKS_NEXT.md` (RAM proofs, nothing new before the link is
   up, nothing in the radio interrupt or sensor-read path, `stats_patch.py check`-style equivalence).
5. Mouse and receiver builds are versioned as a pair. A patched screen core paired with a stock mouse, or the
   reverse, must still show sane values (see stage 3, compatibility).

## 1. What is already known (V unless marked; details in `AGENT_TASK_dongle_screen.md`)

* **Data path:** mouse → radio packet whose first payload byte is `0x09` → receiver Cpurad thread
  (`0x0E0C46B4`, type-4 item, `[6] == 9`, at `0x0E0C47D6`) copies the next **11 bytes verbatim** to shared RAM
  `0x2F0BFC01` after writing tag `0x0C` at `0x2F0BFC00`, then flushes the cache → Cpuapp polls the block
  (`0x0E03C26C`, reached through a pointer at `0x0E045B0C`), unpacks it into the screen state struct
  `0x2F001BB2` and sets per-line redraw bits in `0x2F001BB0` (bit n = line n+1).
* **Status block layout** (offsets in the shared block, `[0]` = `0x0C`):

  | Byte | Use on the screen core |
  |---|---|
  | 1 | bits 7–6 profile, 5–3 DPI stage count, 2–0 active stage |
  | 2 | bit 7 a flag (selects a number instead of LEFT/RIGHT/BOTH on line 6), bits 6–0 battery % |
  | 3–4 | DPI, big-endian |
  | 5 | polling code (decoded to Hz) |
  | 6 | **0–100 → signal bars** (0 none, 1–25 one … 76–100 four) |
  | 7 | bit 0 CE, bit 1 motion sync, bits 3–2 speed click, bits 7–4 a small number |

  So every value on the screen is decided **by the mouse**; the Cpurad never interprets the bytes.
* **Renderer:** `draw_image(id)` `0x0E03B9C0` (geometry table `0x0E044D48`, `[x, y, w, h]`; bitmap pointer
  table RAM `0x2F000508`), blit `0x0E03B644`, number renderer `0x0E03B740`, full-redraw / per-line redraw in
  `0x0E03BA48`. Bitmaps and the pointer table are `.data`: flash = RAM + (`0x0E045AD4 − 0x2F000F68`).
  Panel 128×64, SSD1306-style, column-major bitmaps (1 byte = 8 vertical pixels, LSB on top).
* Not yet known (**U**): where the mouse builds and sends the `0x09` status packet, and which mouse values it
  reads. Candidate sender routine for other packets: `0x0E06C2F8` (cmd in r0, buffer, length) — none of its
  call sites use `0x09`, so the status packet goes another way.

## 2. Work plan

### Stage 1: receiver build verifier (`out/rx_verify_patch.py`)
The receiver counterpart of `out/verify_patch.py`, reusing its independent `HexFile` parser:
* G3 hex: records parse; layout, type-04/05 records, CRLF and case identical; only lines with patched bytes
  differ; file size unchanged.
* G1 byte: same base and size; changed bytes ⊆ spec bytes; spec old values in stock, new values in patched;
  gaps unchanged.
* G2 insn: edits same-size; edited code decodes as Thumb; every `bl` in an edit lands in the image.
* A check that patched code is **not on the boot path** (e.g. emulation from the reset vector with
  peripherals stubbed, comparing stock and patched traces), as evidence for the "nothing before USB/link is
  up" rule. If this part is impractical, document why and rely on the static reachability proofs instead.
* Wire it into `ko1.py: cmd_patch_rx` before the feature checker, for every RX profile (`RXCANARY`,
  `RXSCREEN`, later ones), with the same unicorn/capstone guard. Tests in `tests/test_ko1.py`, including
  "stock fails / tampered byte fails".

**Gate L1:** `RXCANARY_APP`, `RXCANARY_RAD`, `RXSCREEN_APP` all PASS; a hand-tampered copy FAILS.

### Stage 2: find the mouse's status packet
* Locate in `54H_mouse_Cpurad_App_v01.09.02.05.hex` the code that builds the `0x09` status payload (byte 7
  bit-packing CE / motion sync / speed click, battery in byte 2, DPI big-endian in 3–4) and where it is
  queued for the radio. Cheap leads: the receiver-side layout above; the mouse settings fields read by
  `ko1_cfg` (CE `0x93`, motion sync `0x89`, speed click `0x9A`); the radio TX queues documented in
  `README_stats.md`.
* Record: the function, how often it runs (periodic / on change), what fills byte 6 today (H: constant, since
  the user sees the bars unused), and a free byte/bit budget.
* Find on the mouse: phase-lock on/off (the LOCK builds' state, `ko1_cfg.lock_status`), the current radio
  channel index (`0x2300A95C`, `README_stats.md` `hops`), and the link-quality figure (`0x2300B395`).

**Gate L2:** status builder, its trigger, and each source value at `V`; write `out/analysis/status_packet.md`.

### Stage 3: the matched pair
* **Mouse build** (on top of the user's `ABLODLOCKDB`): put phase-lock on/off in byte 7 bit 1 (the old motion
  sync bit) and the channel (or a 0–100 quality) where the screen can show it — byte 6 drives the bars; byte 7
  bits 7–4 or byte 2 bit 7 select a number path on line 6 (decode which before choosing). Make the status
  packet go out when these change if it is only sent on change today.
* **Screen-core build** (on top of `RXSCREEN_APP`):
  * line 1: draw nothing (skip images `0x01`–`0x06`, or blank their bitmaps — data-only if possible);
  * line 5: label bitmap `0x0c` redrawn as `PHASE LOCK` (fits the 57×7 slot if the font is condensed, else
    widen via the geometry table — data edits);
  * line 7: label `0x14` → `CHANNEL` (or `LINK`), value from the mouse byte via the existing number renderer
    or the bars images moved to that line.
* **Compatibility:** a stock mouse sends motion sync in bit 1 and (H) a constant byte 6 → the patched screen
  then shows motion sync under a PHASE LOCK label and a meaningless channel. Either accept and document, or
  have the mouse set a marker (e.g. a reserved bit) and make the screen fall back to stock labels without it.
* Checkers: a `*_patch.py check` for each side in the style of `out/rx_screen_patch.py` / `out/stats_patch.py`
  (emulate the changed functions on stock vs patched, enumerate inputs, guard RAM writes), plus Stage 1's
  verifier and `verify_patch.py` for the mouse.

**Gate L3:** both builds pass all checkers; `ko1 patch` regenerates both from stock; checksums in
`out/SHA256SUMS`; a README section with flash order (mouse and receiver each have their own stock fallback).

## 3. Stop conditions

* The status packet cannot be found or changed without touching the mouse's radio interrupt or sensor path.
* A screen change needs new code on the Cpurad.
* No free bit/byte can carry the channel without breaking a stock receiver's display.

## 4. For the human, afterwards

Flash the mouse build (`ko1 fw flash`), then the screen-core build with the stock Cpurad
(`ko1 fw --device receiver flash patched_<NAME>_APP.hex <stock Cpurad>`), verify both, and check the screen:
no line 1, PHASE LOCK follows `ko1 cfg set lock on/off`, the channel/quality line changes when the link hops.
