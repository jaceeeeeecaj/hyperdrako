# Receiver radio-core hook for absolute positions (`RXHOOK0`, `RXABS`)

**Status:** `RXHOOK0` and `RXABS` are flashed and working on the user's receiver (stock mouse). The mouse side (running totals, setting `abs`, on by default in a fresh settings block) is in the click build
(`ABLODLOCKDBTRACKCLICK[RX]`) and checked in emulation; **not yet flashed**. Design: `out/analysis/abs_position.md`. The Cpuapp (screen) image is not touched.

## What is changed

One 16-byte site in the receive dispatcher (`0x0E0C4A60`, where the dx and dy of a motion frame are copied into the report entry) calls a small function
that sits **behind the end of the stock Cpurad image** (`0x0E0C8010`; the image ends 4 bytes into a 4 KiB page, and the probe `dump --start 0x0E0C8000` showed
the rest of that page is erased flash, `0xFF`). The patched image is 30 (`RXHOOK0`) or 124 (`RXABS`) bytes longer than stock.

| Profile | Function | Effect |
|---|---|---|
| `RXHOOK0` | does exactly what the 16 bytes did | none: **the first flash**, to prove on the hardware that bytes behind the image end are written, verified and executed |
| `RXABS` | header bit 3 clear (every stock frame): the same copy, and the baseline is invalidated. Bit 3 set (a mouse sending running totals): `delta = total - baseline`, baseline = total; the first frame and any step of 16384 counts or more only set the baseline (delta 0) | a stock mouse behaves exactly as before; the totals frames are turned into deltas |

The baseline is 6 bytes at `0x23007EE4`. **Analysis 2026-10-28:** this is not unused queue memory as first assumed: it is inside a 32-entry link table at `0x23007E04` (12-byte entries; `0x23007EE4` is entry 18, see `out/analysis/dongle_ram.md`), unproven either way. A build with the baseline moved to entry 31 (`0x23007F78`) was made and **rolled back at the user's request** (it felt like more latency; the code difference was under a microsecond, so this is unexplained). The code for it is in git history of this session only; the constants are described in `dongle_ram.md`.

## Keep the dock screen layout: use `RXLAYOUTABS`

The two receiver cores are patched independently: `RXLAYOUT` changes the Cpuapp (the dock screen), `RXABS` / `RXHOOK0` change the Cpurad (radio, USB). Flashing the **stock** Cpuapp
with a patched Cpurad puts the screen core back to stock, so if you use the dock screen layout flash the pair built by `RXLAYOUTABS`:

```
./ko1 patch RXLAYOUTABS official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
sudo ./ko1 fw --device receiver flash patched_RXLAYOUT_APP.hex patched_RXABS_RAD.hex
```
(The mouse still needs the status feed build, `ABLODLOCKDBTRACKCLICKRX`, for the screen to show the phase-lock lead and the signal.)

## Build, back up, flash (Linux; use `.\ko1` on Windows)

```
./ko1 patch RXHOOK0 official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
sudo ./ko1 fw --device receiver dump -o receiver_backup --like official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex --like official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
sudo ./ko1 fw --device receiver flash official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex patched_RXHOOK0_RAD.hex --dry-run
sudo ./ko1 fw --device receiver flash official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex patched_RXHOOK0_RAD.hex
```
(`flash` asks for both images; the Cpuapp one is the stock file.) `flash` verifies every byte it wrote, including the ones behind the stock end. If the verify fails, the
bootloader did not take them: re-flash the stock pair (`receiver_backup_app.hex` and `receiver_backup_rad.hex` are byte-identical to the official files).

After `RXHOOK0`: the receiver and mouse must work exactly as before. Then flash `RXABS` the same way; with the stock mouse it also behaves as before.

## If something is wrong

* The function only runs when a motion frame is processed. With the **mouse switched off** the receiver should still enumerate and accept `ko1 fw --device receiver ...`, so
  switch the mouse off, plug in the receiver and flash the stock pair back.
* If the receiver does not enumerate at all there is no known way back from the host (only the SoC's debug port). That is why the first flash is the do-nothing hook and why
  the checker runs 2800 frames through the real dispatcher and ring queue, checks every write of the function and fails a deliberately wrong build.

## Checks (`out/rx_abs_patch.py check`)

The Unicorn harness `out/dongle_emu.py` runs the real dispatcher `0x0E0C49F0` and the real ring-queue code on the stock image. Checks: image bytes equal stock outside the hook and the
appended function; the function stays inside the 4 KiB page and has no stray branch; `RXHOOK0` gives the stock entry for every frame and leaves RAM unchanged; `RXABS` gives the stock
entry for stock-format frames and the reference model's `delta` for totals frames (wrap-around at 65536, lost frames, steps at the resync limit, a stock-format frame in between);
every write is inside the dispatcher's frame, the stack or the 6 baseline bytes. The test suite also checks that the specs and hexes regenerate byte for byte, that a wrong function and
the stock image fail, and that the longer image flashes and verifies on the simulated receiver.

## The mouse side (click build, setting `abs`, on by default in a fresh settings block)

* `ko1 cfg abs on|off` (also `set abs on`, `get abs`; saved on the mouse with the other settings; `click-reset` turns it off). **Turn it on only after the receiver runs `RXABS`**: a stock
  receiver reads the totals as movement.
* Four small hooks in the mouse image (functions in the freed CE-mode space and the copy1 body): the two `sum += sample` accumulations of the motion callback `0x0E0705F8` also add to two running 16-bit
  totals (always, so the totals never miss a sample); the motion send (`0x0E0706B6`) puts the totals as of that sample in the payload when the setting is on; 16 bytes of the frame builder (`0x0E088B04`, RAM
  code) write the header `0x0A` instead of `0x02` and give a frame with no motion queued (a button or wheel event) the live totals; and 16 bytes of the slot-end handler (`0x0E088C0E`, RAM code) refresh the dx / dy of a
  motion frame that is being RESENT (no ACK) with the newest totals, so the motion queued behind it needs no slot of its own. With the setting off every byte on the air equals stock. The stock sums still decide *when* a frame is sent.
* Why a button frame gets the live totals: its queue entry is 0, 0, which a receiver reads as "the totals are now 0": the baseline resets and the next frame teleports the cursor. The first version did exactly that on a double click
  (found on the hardware, 2026-10-23). Why a motion frame keeps its own sample's totals: giving every frame the live totals bunched the movement into the first of two queued frames (lumpier reports than stock).
* Why nothing is lost: a frame that never arrives only means the receiver's next delta is bigger; a refused send leaves the motion in the stock sums and the next frame carries
  the totals anyway.

Checks: `out/stats_patch.py check` (700 cases: the callback and the header bytes against stock, setting on and off, send refused, state 7, wrap-around; mutation-checked) and
`out/abs_e2e.py` (the patched mouse callback feeding the patched receiver dispatcher, 12000 samples, up to 80 % of frames lost and up to 50 % of sends refused: the receiver's deltas add up
to exactly the change of the totals between the first and the last frame that arrived; a receiver that subtracts the wrong way fails it).

Flash order: receiver `RXABS` first (done), then the mouse: `./ko1 patch ABLODLOCKDBTRACKCLICKRX ...` and `./ko1 fw flash patched_ABLODLOCKDBTRACKCLICKRX.hex`, then
`sudo ./ko1 cfg abs on`. If the cursor misbehaves: `sudo ./ko1 cfg abs off`.

Building and checking the receiver files needs only `unicorn` and `capstone` (what `ko1`'s Windows setup installs): the assembled bytes of the hook and the function are stored in
`out/patch_spec_RXHOOK0_RAD.json` / `out/patch_spec_RXABS_RAD.json` (the tests regenerate them with the assembler and require them to be identical). Files that matter on a copy of the repo:
`ko1.py`, `out/rx_abs_patch.py`, `out/dongle_emu.py`, those two spec files, and the prebuilt `patched_RXLAYOUT_APP.hex` / `patched_RXABS_RAD.hex` in the repo root (flash those directly if you do not want to build).

## Diagnostic profile `RXABSSOF` (RXABS + the SOF phase fix)

`ko1 patch RXLAYOUTABSSOF CPUAPP.hex CPURAD.hex` writes `patched_RXLAYOUT_APP.hex` (the same dock screen layout as `RXLAYOUTABS`, byte for byte) and `patched_RXABSSOF_RAD.hex`: the radio core of `RXABS` (nothing of it changes) plus two
edits and 28 more bytes behind it. Why: the stock host-clock servo takes the SOF phase in the `usbd` thread after a queue hop (analysis in `out/analysis/dongle_flow.md`, "USB event path" and "Candidate fix"), so its reference includes thread latency and
can be corrupted by the slot interrupt using the same capture register. Here the USB interrupt captures the SOF-sync timer itself:

* `0x0E0B80CE` (the dwc2 SOF branch of the USB interrupt `0x0E0B8034`): `movs r3, #5; ldr r2, [r4, #0x10]` become `bl` to a 28-byte function behind the abs function (`0x0E0C8080`): CC2 = previous capture, then TASKS_CAPTURE[1] (CC1 = now), then the two
  displaced instructions. It touches only `ip`, CC2 and TASKS_CAPTURE[1] of the timer `0x5F9A3000`; no RAM.
* `0x0E0C563C` (HID `sof` callback, state 3, 18 bytes): `prev = CC2` and `cur = CC1` (low bytes) instead of a software capture of CC0.

Checks (`out/rx_abs_patch.py check`, mode `sof`): the whole image equals the generator's; the dispatcher / ring queue / totals-model tests of `RXABS` re-run on the combined image; the interrupt function in Unicorn (registers as stock leaves them, CC2 = the old CC1,
only the two allowed writes); the callback in Unicorn for every state (states other than 3: the whole RAM and the timer window equal stock's; state 3: prev/cur from CC2/CC1, no software capture, everything else equal); the mouse-to-receiver link test
`out/abs_e2e.py` passes with this image. Four deliberately wrong builds are rejected (wrong capture register, prev/cur swapped, the old software capture kept, the bl pointing at the wrong function).

Flashing: the same rules as `RXABS` (back up the receiver first; always the pair `patched_RXLAYOUT_APP.hex` + `patched_RXABSSOF_RAD.hex`, never a patched Cpurad with the stock Cpuapp). It replaces `RXABS` on the receiver; to go back, flash `patched_RXLAYOUT_APP.hex` + `patched_RXABS_RAD.hex`
(or the stock pair from the backup). Not verified on hardware: that nothing else on the dongle uses CC1 or CC2 of that timer (static: five code references, all CC0/CC3), and the effect on the mouse's slot-grid corrections. A fault in the new interrupt function would stop the receiver
enumerating on USB, and there is no known host-side recovery for that (SoC debug port only); the stock-image tail is proven executable by `RXHOOK0` / `RXABS`.

## Dongle variant `coalesce` (experimental, off unless selected)

A new motion report is merged into the newest **queued** HID report (never the one on the bus) when the buttons are equal and the sums fit, so a backlog after
missed host polls stops growing, and a full ring no longer drops reports. While the host polls on time every byte equals stock. Details, checks and limits:
`out/rx_coalesce_patch.py` (docstring), `AGENT_TASK_rx_abs_correctness.md` section 2, `FEATURES.md`. It does not need `abs` and is applied to whichever radio core
the selection builds (after `relink`, before `xtal` and the clock).

```
./ko1 features build dongle --dongle-features=layout,abs,sof,servo,relink,coalesce        # build and check only, nothing is flashed
sudo ./ko1 install dongle --dongle-features=layout,abs,sof,servo,relink,coalesce          # backs up the receiver, flashes the pair, verifies
python3 out/rx_coalesce_patch.py backlog official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex      # stock against coalesce on a host stall, in emulation
```
Same safety rules as every receiver build: back up first, always the pair. To go back, flash the same selection without `coalesce`.
