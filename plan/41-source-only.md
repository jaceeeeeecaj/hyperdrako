# 41 -- source only: the patch pipeline and the features v5 did not use, removed (2026-12-03, the user's decision)

The user: "source only, panel too"; drop selection b; "we don't want to port things over from patches that we weren't using in v5".

## What v5 uses (traced: the dry-run installs below, every Python function that ran, every file opened)

* Mouse: `ko1 install mouse --from-source --usb-isr-debug --grid125 --trace --pll --slot16 --phase-lock 40 --queue-depth 1 --status-yield
  --clock 128 --irq-level 4`. Selection a: fix-a, fix-b, sds, lod, ce-static, debounce-fixed, fps-fixed (all already C: own.VALUES, the
  sensor scripts), click-core, anti-slam, path, xtal (C modules), motion-queue.
* Receiver: `ko1 install dongle --from-source --trace --grid125 --usb-direct --pll --channels 2478 --clock 128`. Radio core from source
  (usbdirect, pll, chanset, linkstat, servo, sof, xtal); the application core (screen, layout, display relay) is a patched stock image:
  no source build for it exists.
* Patch-era code the mouse source build really runs: modbuild's native-module classes (ClickCore, AntiSlam, Path, Xtal, MotionQueue,
  their helpers), stats_patch.load_image, debounce_patch.fps_values, clock_patch (the global clock edit), manifest_patch, motion_patch.Img,
  stockdiff (the equivalence harness). Every other out/*_patch.py only runs its module body (modbuild imports them all).
* The receiver's build runs the receiver patches for real (display, rx_display, rx_chanset, rx_linkstat, rx_servo, xtal, apply_patch).

## Baseline: these must not change (hash of the image before its manifest)

| Image | sha256 (prefix) |
|---|---|
| mouse, the command above | 437e8344a087c215 |
| receiver radio core | d09fcbf8208bb665 |
| receiver application core with display (patched_RXLAYOUT_APP_DISPLAY.hex) | 29ef3159515efc3d |

## Removed (mouse): every feature not in selection a

legacy click, db, lock, rx, track; rejected abslite, eager-busy; abs, btn-resync, buttons, click-irq, clicklog, crashlog (superseded by
fw/mouse/fault.c), eager-wake (the source-native idea is fw/motion/onset.c, kept), live-delta, motion-edge, pin-poll, plock, probe,
queuestat, rlock, spaceprobe; selection b; the patched mouse builds and their `ko1` commands.

## Removed (receiver, step 3): diagnostics and unused experiments

dprobe, fine, rxspaceprobe, timelog, coalesce, ruler, rxprobe, relink, face, abs, abslite, chainstat (conflicts with usbdirect).
Kept: layout, display, servo, sof, chanset, linkstat, xtal (the application core stays patched).

## Steps (each: the affected tests, the three hashes above identical, a commit)

1. [ ] The mouse source build's needs out of modbuild into src/ (native modules, stock image, fps values, clock edit); hashes identical.
2. [ ] Delete the mouse patch pipeline: modbuild's patched composition, the mouse *_patch.py, their ko1 / ko1_cfg commands, tests,
       work/ tools, FEATURES / catalog entries.
3. [ ] Receiver: drop the diagnostics above; keep the application core's patches.
4. [ ] Panel: source builds (left uncommitted, as the panel's other edits).

## Progress
