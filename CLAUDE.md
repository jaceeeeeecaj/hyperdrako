# Rules for agents in this repo

Read `plan/AGENT_BRIEF.md` first.

**Brick rule.** On the KO-ONE mouse and receiver, a radio-core image that crashes before USB enumerates cannot be recovered from
the host (only through the debug port, maybe not at all). On 2026-11-29 a mouse was lost this way (plan/32). Never hand the user a
flash command for a build that adds or changes code running before USB and the link are up unless it ran on an emulated boot from
reset. Before every flash command, state in one line whether the build touches the start-up path. If it does and that is not
proven, warn plainly that it can brick the device, and do not present it as a normal install.
