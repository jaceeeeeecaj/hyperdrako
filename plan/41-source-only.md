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

1. [x] The mouse source build's needs out of modbuild into src/ (native modules, stock image, fps values, clock edit); hashes identical.
2. [x] Delete the mouse patch pipeline: modbuild's patched composition, the mouse *_patch.py, their ko1 / ko1_cfg commands, tests,
       work/ tools, FEATURES / catalog entries. (a: the pipeline; b: ko1_cfg's commands for the patched builds.)
3. [x] Receiver: drop the diagnostics above; keep the application core's patches.
4. [x] Panel: source builds (left uncommitted, as the panel's other edits).

## Progress

* Step 1 done (e17f58a): src/modules.py reads src/native_v5.json (what modbuild's module classes produced for v5's configuration),
  src/stock.py loads the stock image; mouse_build no longer imports modbuild or queue_build. Mouse image identical (437e8344).
* Kept infrastructure (not features, despite the names): out/motion_patch.py (the image class, the C motion helpers: relink, the
  simulators), out/stockdiff.py (the equivalence harness), out/manifest_patch.py (the build manifest), out/clock_patch.py (--clock).
* Step 2's lists (from the import graph, 2026-12-03):
  - mouse patch modules: out/modbuild.py, out/{abs,btn_resync,click_irq,click_log,crash_log,eager_busy,live_delta,pin_poll,plock,rlock}_patch.py,
    out/thunk.py; out/debounce_patch.py (its frame-rate preset tables move first: option_specs.py, ko1.py use them); out/stats_patch.py
    (receiver-side tools import it: out/rx_e2e.py, out/rx_link_patch.py, out/difftest.py, out/abs_e2e.py: check each).
  - ko1 / ko1_cfg / ko1_args / ko1_features / feature_catalog / FEATURES.json / option_specs: the patched mouse install path and the
    removed features' commands and entries; ko1_clicklog.py.
  - work/: queue_build, native_check, own_check, buildb_check, queue_predict, chain2_replay, native_chain, manifest_src_check (their
    patched references), anti_slam_probe, hotpath_ledger, scenarios/lock_budget, zclaims.
  - tests: the removed features' files (live_delta, pin_poll, eager_busy, rlock, plock, motion_edge, probe, buttons, c_modules,
    modbuild, resources, feature_catalog: rework) and the build-B parts of source_install.
  - hyperdrako-panel/tools/build_site.py imports modbuild: step 4.
* Step 2a: the mouse patch pipeline deleted (out/modbuild.py, the mouse *_patch.py and their specs and hex files, stats_patch, debounce_patch,
  lod_patch, irq_level_patch, thunk, rx_link_patch / rx_e2e / abs_e2e / difftest; ko1_args, ko1_clicklog, feature_catalog, option_specs,
  FEATURES.json / .md; the mouse half of ko1_features; `ko1 lod / check / rxpair`, `ko1 patch` for mouse profiles, `--build` other than
  main / stock, `--mouse-features / --mouse-options / --features-file`; selection b). Not a hole in the checks: the install's equivalence
  checks (work/native_check.py, own_check.py, native_chain.py) compare against the patch composer's images, now frozen as data
  (src/patched_refs.json via src/patched_ref.py: the v5 selection with the motion queue at its default or 1, the interrupt level stock
  or 4; own_check's two cases), reconstructed byte for byte; another configuration is refused before flashing unless --skip-tests.
  src/native_v5.json holds three module configurations (v5's; with click-core.mark on for --onset-read; with click-core.left fast for
  a test's wrong build). Hashes identical (437e8344 / d09fcbf8 / 29ef3159).
* Step 2b: `ko1 cfg`'s commands and settings for the patched builds removed (stats, lock-*, click-*, debounce-*, fps-set / hyperfps-*,
  radiolog, pinlog, pinscan, slamtest, abs, latstat / latpath, syncstat, plock*, rlockstat, motionphase, queuestat, hangstat, eagerstat,
  probe, spaceprobe, edgeprobe, chainprobe, lod-trace, sensor, channels; the "hyperdrako" settings group), then whatever that left
  unreferenced (ko1_cfg 4.8k -> 2.2k lines); `fps-status` reads the build manifest; `ko1 e2e sweep` (flipped those switches) and soak's
  reboot detection (their counters) gone; fake_hid's patched-build commands gone. Known failures, not from this: test_scene 64k scene,
  test_usb_phase rxservo shift limit (both fail at b7e693a), test_relink dongle_modules_from_source (the receiver reference hex in the
  repo root is overwritten by every dongle install: step 3 freezes it like the mouse's).
* Step 3: the receiver features dprobe, fine, rxspaceprobe, timelog, coalesce, ruler, rxprobe, relink, face, abs, abslite, chainstat are out of
  the registry, the planner, `ko1 patch` (RX_PROFILES: RXCANARY, RXSCREEN, RXLAYOUT, RXSOF, RXLAYOUTSOF, RXSOFSERVO(OFF)), the variant passes,
  `ko1 cfg` (rxlog, rxservo fine, rxprobe, rxspaceprobe, rxcoalesce, rxruler, rxchainprobe), `ko1 chain`; their leaf modules
  (rx_fine, rx_ruler, rx_coalesce, rx_probe, rx_space_probe, rx_chainstat, abs_lite), ko1_probe, ko1_chainview, specs and tests are deleted.
  rx_abs_patch (the SOF fix's builder), rx_timelog_patch (helpers of the servo) and rx_relink_patch (the post-passes' shared library) stay as
  libraries. chainstat also left the source radio core (src/dongle.py YOURS; MOD_CHAINSTAT code in fw/): v5 built without it anyway
  (usbdirect), so its hash is unchanged; the frozen receiver reference was rebuilt without it (patched_RXSOFSERVO_RAD_K_C_D_X, fad5bf28).
  The main dongle profile is RXSOFSERVO (was RXSERVO, abs-based).
* Step 4 (hyperdrako-panel, uncommitted): server/build_service.py serves a "source" catalog for a hyperdrako without FEATURES.json: the source
  build's switches as features (`base` = the build; phase-lock with its lead, grid125, pll, slot16, status-yield, onset-read, trace,
  usb-isr-debug; dongle usb-direct, pll, grid125, trace), fps and queue-depth as options, mapped to `ko1 install` flags; an older hyperdrako
  source still gets its FEATURES.json catalog. The page: the dongle's `base` carries the display and channel controls (`ui`), the terminal
  command uses the source flags, crossNotes flags grid125 / pll on one device only, a preset with nothing this hyperdrako offers is hidden;
  tune.json's "hyperdrako tune" names both generations' ids (each catalog keeps its own). tools/build_site.py writes only schema.json and
  the presets (builds.json, specs/, catalog.json and flash.js's in-browser patchers were the old in-browser patching, unused). Checked:
  test_build_service (real source builds of both devices through the service), test_site, node --check of the edited modules; the
  browser check (tests/check_webhid.py, updated) could not run on this machine (Chromium needs system libraries it lacks).
