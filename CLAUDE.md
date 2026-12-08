# Rules for agents in this repo

Read `plan/AGENT_BRIEF.md` first.

**Brick rule.** On the KO-ONE mouse and receiver, a radio-core image that crashes before USB enumerates cannot be recovered with `ko1`.
Both can be recovered over SWD, on demand (the Teensy is wired up when needed): the mouse (`dfu2`, plan/33; also wheel + both side buttons at power-up), the receiver (`rxbl yes`, plan/48) or, in source builds since plan/48, by itself when it faults twice within 5 s of boot (crash log -> bootloader); a hang or a crash in stock's own start-up still needs SWD. On 2026-11-29 a mouse was bricked this way (plan/32), recovered on 2026-11-30 (plan/33). Never hand the user a
flash command for a build that adds or changes code running before USB and the link are up unless it ran on an emulated boot from
reset. Before every flash command, state in one line whether the build touches the start-up path. If it does and that is not
proven, warn plainly that it can brick the device, and do not present it as a normal install.
