# Rules for agents in this repo

Read `plan/AGENT_BRIEF.md` first. Every change follows `plan/53-rigor.md` (its rules and review checklist): one owner and an invariant per shared
variable, no fake values in it, every failure path handled, lifecycles tested (boot, relink, sleep), wire codes checked for collisions,
and a field bug captured on record before it is fixed. Anything touching the hot path, or any tangential feature (OTA, logs, tracers,
the store), also follows `plan/55-hot-path-isolation.md`: its tier, a declared gate only, one hot-path change per release.

**Brick rule.** On the KO-ONE mouse and receiver, a radio-core image that crashes before USB enumerates cannot be recovered with `ko1`.
Both can be recovered over SWD, on demand (the Teensy is wired up when needed): the mouse (`dfu2`, plan/33; also wheel + both side buttons at power-up), the receiver (`rxbl yes`, plan/48); receivers built from source also recover by themselves when they fault twice within 5 s of boot (crash log -> bootloader): 0.5.2-alpha.6 .. beta.2 and again from 0.5.2-beta.4 (f93abda); 0.5.2-alpha.5 and beta.3's receiver have no crash log: there it is SWD only. On 2026-11-29 a mouse was bricked this way (plan/32), recovered on 2026-11-30 (plan/33). Never hand the user a
flash command for a build that adds or changes code running before USB and the link are up unless it ran on an emulated boot from
reset. Before every flash command, state in one line whether the build touches the start-up path. If it does and that is not
proven, warn plainly that it can brick the device, and do not present it as a normal install.
