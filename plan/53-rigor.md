# 53 -- rigor: rules for every change, and the audit of the code we have (2026-12-10)

Why this exists. The side-button storm (fixed in cce14d0): click-core's refresh "forgot" the radio's last-sent button mask by writing its
complement into it (`0x2300B20A`, which means *the mask the radio took*); with the link down the send failed, the fake 0xFF stayed, the next
mask built from it (0xFC) went out at the connect: middle, back and forward pressed on the host, re-sent every 100 ms. It shipped from
2026-11-20 to 0.5.2-beta.4. Nothing about it was exotic: a fake value in shared state, a failure path nobody asked about, a transition
nobody tested, a fix stacked on a fix. The same day had two more of the same family: the 0xAD collision (a relayed message piece taken as the
PLL's trim) and the queued boot-time reports. This file is the standard every change is held to, and the method for auditing what exists.

Status labels as elsewhere: V verified (code, a register read, a measurement), H inferred, U unknown.

## 1. The rules

**R1. One owner per piece of state, and a written invariant.** Every RAM word that more than one function reads (stock's or ours) has one
writer (or one writer per documented phase) and a sentence that is true at every instant: "`0x2300B20A` holds the last mask `radio_send`
queued". Put the sentence in a comment at the definition (or, for stock's RAM, at our first use of it). Code that needs a different
meaning gets its own variable.

**R2. No fake values in meaningful state.** Never write a sentinel, a complement, 0xFF "to force" something, or a guess into a variable
other code reads as data. To force an action, use a flag of your own. (The storm.)

**R3. Every call that can fail has its failure handled, and the state after the failure is checked.** Radio sends (3 / 6 / 7), queue puts,
MRAM writes, a reply that does not come, a peripheral that does not answer. Ask: if this fails now, what is left behind, and what does the
next tick do with it? Undo what assumed success, or do not write until success.

**R4. Lifecycles, not just steady state.** Every feature is reasoned about and tested through: power-up, soft reset, the bootloader round
trip, link loss, relink (mouse restart, receiver restart), sleep / wake, wired <-> wireless, a full queue, a lost frame, a lost ACK. State
that lives in RAM across a soft reset (retained RAM, RAM above stock's, anything without zeroing) is either re-validated (magic + CRC) or
cleared at boot. Nothing is believed or reported while it cannot be right (booting, no link, a pin just reconfigured).

**R5. Wire formats are checked for collisions in both directions.** Any byte that selects meaning (a header, a code, a type) is checked
against every other producer that writes the same position: stock's and ours, every length. A new code value gets a table of who else can
produce it. (0xAD = type 5 | last | piece 10 = the PLL's trim; 0x1C button bits from a mask built of other owners' bits.) Prefer a second
discriminator (length, a fixed field) over a value alone.

**R6. A fix lists what it writes, who else reads that, and what happens if the next step fails.** In the commit message. If the answer to
the third is "it assumes success", it is not done (R3).

**R7. Capture before cure.** For a field bug: first get the bad event itself on record (the receiver's trace trigger, the mouse's trace,
hidraw / evdev side by side, a counter at the suspected writer) with nobody touching the device, then name the cause, then fix. Theories
from old notes are leads, not evidence. A fix that "should help" is not shipped as the fix. (cce14d0 took one triggered capture; the hours
before it went to three wrong causes.)

**R8. Tests state properties and are run against the environment failing, not only the code.** "No button reaches the host without a press;
every release arrives; the radio's mask equals the physical buttons within N ms of link-up" over randomized lifecycles in the chain
simulator (both real firmwares), with sends failing, outages, restarts. The MUT_* mutations change our code; add environment faults too.

**R9. Measurements that can be contaminated say so.** A capture on the user's live mouse includes the user. Mark which events are known to
be ours (synthetic motion, a trigger) and do not draw a conclusion from one that could be the user's hand.

**R10. Say what is verified and what is assumed.** In code comments, commit messages and replies: V / H / U. "Done" means checked on the
device or in the emulator, and which.

## 2. Review checklist (every change, before the build)

1. What RAM does it write? Owner and invariant of each (R1). Any fake value (R2)?
2. Which calls can fail? What is left behind on each failure (R3)?
3. Boot, soft reset, link loss, relink, sleep, wired/wireless: what does it do in each (R4)? Does anything it keeps outlive a reset?
4. Any byte that selects meaning, sent or received: who else can produce that value there (R5)?
5. Which existing fix does it touch or sit on, and does that fix's assumption still hold (R6)?
6. Hot path: cycles added per read / frame / slot, and in which interrupt?
7. Start-up path: does anything run before USB and the link (CLAUDE.md's brick rule)?
8. The test that would fail without this change: property, lifecycle, failure injected (R8).

## 3. The audit: method

For each module (fw/motion, fw/mouse, fw/features, fw/dongle, fw/sensor; stock's code we transcribed counts: it was written without these
rules):

1. **State inventory.** Every RAM address written (`R8/R16/R32(0x23...)`, our statics, retained RAM `0x2FC0...`, RAM above stock's): writer(s),
   readers, invariant. Flag: more than one writer, no invariant, a fake value, survives a soft reset without validation.
2. **Failure inventory.** Every call whose result is ignored or only partly handled; every early `return` that skips undoing a write.
3. **Wire inventory.** Every header / code / type byte on the radio (uplink frames, ACK payloads, relayed message pieces), on USB (group 1 /
   6 commands, replies), and in the mailboxes: a table of value -> producer -> length, collisions marked.
4. **Lifecycle walk.** For each item above: power-up, soft reset, relink, sleep, wired/wireless: what value it has, who sets it.
5. **Findings** go to the table in section 5 with a severity (user-visible / latent / cosmetic) and a reproduction or a capture plan (R7).
6. **Regression test** for every finding fixed, in the chain simulator or the emulator, as a property (R8).

## 4. First suspects (from what we already know; to audit first)

| Area | Why suspect | Rule |
|---|---|---|
| click-core's report retry / refresh (fw/features/click_glue.c) | built the mask from `sent` (other owners' bits taken on trust); fixed in cce14d0 (link down; a forget whose send fails is undone, sends failing at random in tests/test_click_retry.py) | R1 R2 R3 |
| `0x2300B20A` writers in general | radio_send, click-core's forget, sbtn's resend: three writers / correctors of one byte | R1 |
| the one-shot button byte `0x2300B20B` (send_now) | stays set when the radio is busy or the link is down, ORed into the next frame whenever that is | R3 R4 |
| downlink coded items 0xAA..0xAE vs relayed message pieces | fixed only in `--ota` builds (length check); daily `--pll` builds still collide | R5 |
| uplink frame types (rx_dispatch `h & 7`) | every mouse producer of a type-2 header (motion, send_now, abs totals 0x0A): lengths and fields not cross-checked | R5 |
| receiver state above stock's RAM (usbdirect 0x23028600, pll 0x23028700, trace 0x23029000) | survives a soft reset; magic-only validation | R4 |
| stock's macro mask `0x23009C70` ORed into presses but not releases | already caused phantom presses once (2026-11-19) | R1 |
| mouse sleep / wake path and the pins | stock rewrites pin configs and GPIOTE channels; our engines heal them per tick: who wins, and what a read sees meanwhile | R4 |
| sbtn's resend and click-core's retry | the same "correct own bits of `sent`" pattern twice: consistent with each other? | R1 |
| OTA bulk mode ending 1-2 packets short (seen 3 times 2026-12-10) | a failure path in the host / receiver handshake not understood | R3 R7 |

## 5. Findings

| # | Date | Area | Finding | Severity | Status |
|---|---|---|---|---|---|
| 1 | 2026-12-10 | click-core refresh | complement left as the radio's mask with the link down -> middle + side buttons at every connect | user-visible | fixed cce14d0; regression tests/test_click_retry.py (an outage with sends failing at random: no mask with foreign bits, nothing sent or changed while down; fails on the old code) |
| 2 | 2026-12-09 | downlink codes | relayed message piece 10 with last bit = 0xAD, taken as the PLL trim | user-visible (link drops) | fixed in --ota builds; daily builds open |
| 3 | 2026-12-10 | sbtn (ours, new) | reports made while booting / unlinked queued and sent at the connect | user-visible | fixed e496be1 |

* **2026-12-10, `WH1` (0x2300AE88) lost update (stock's, mirrored by our C; fixed).** The button event thread (priority 2) counted wheel
  bindings 0x10 / 0x11 with `AE88 = AE88 + 1`; the motion callback in the SPI-end interrupt reads it into the report and clears it. An
  interrupt between the thread's load and store sends and clears the steps, and the store brings them back: a double scroll step. Fixed with
  an atomic add / subtract in the thread (fw/motion/mouse_motion.c). `WH2` (0x2300AB84) is stored whole by the macro thread: safe.
  Found by the shared-state analysis for plan/57's read tail.
