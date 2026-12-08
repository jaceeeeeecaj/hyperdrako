# 2. Absolute positions

## Goal
Positions sent as 16-bit running totals; the dongle turns them into deltas. A lost or late frame costs no counts, retries need no ACK for position, and it is the base for gated listening and redundancy.

## Built and flashed
* Dongle (`out/rx_abs_patch.py`, profiles `RXHOOK0` pass-through and `RXABS`; flashed with `RXLAYOUT`): hook at `0x0E0C4A60`, function at `0x0E0C8010` (112 bytes), baseline at `0x23007EE4` (a move to entry 31 `0x23007F78` was tried and rolled back on 2026-10-28).
  Header bit 3 marks a totals frame; stock frames pass through and invalidate the baseline; a step of 16384 or more resyncs.
* Mouse (click build, setting `abs`, default **off**, `ko1 cfg abs on|off`): running totals added in the motion callback; each motion frame carries its own sample's totals (`WSND`); a frame with no motion queued (button, wheel)
  takes the live totals (`WHDR`) -- the first version put 0, 0 there and teleported the cursor on a double click; a **resent** frame is refreshed with the newest totals (`WRTX`).
* Checks: `abs_cases` (1100 cases against stock, mutation-checked), `out/abs_e2e.py` (mouse callback + header bytes feeding the dongle dispatcher, up to 80 % loss, 50 % refused sends).

## The module (2026-11-02, built, NOT flashed): `abs` in out/modbuild.py, code in `out/abs_patch.py`
Rebuilt for the hot-path rules (plan/15): same-size edits in place only, no cave, no RAM, no setting, no call out. Pairs with the dongle as it is (RXABS, RXABSSOF, RXSERVO).
* **Totals = the stock sums** (`0x2300A94E` x, `0x2300A94C` y): the clear after a send (`0x0E0706BC` beq -> nop) and the two clears in state 7 (`0x0E070630`) are gone.
* **One token** in the radio's motion queue (queue 2): the send test (`0x0E070674`) becomes "sample moved and queue 2 empty" (`ldrb.w` of the queue's empty flag `0x2300B73E`, 12-bit offset from the `A94C` base already in `r7`; `muls`). No backlog can form, and no queued frame is older than the sample before it.
* **Live totals in every frame**: the frame builder (`0x0E088ACA..0x0E088B15`, RAM code) loads x and y in one word at build time (`ldr; ror #16; str`), header `0x0A`. Button and wheel frames carry the live totals too, so the dongle needs no 0, 0 rule. The bytes come from three redundant reloads of the wheel byte `0x2300B20C` (only the priority-0 slot interrupt and code that cannot preempt it write it). `0x2300B1FA` stays 2 (the ACK handler tests `> 2`).
* **Cable**: plugging in (`0x0E06E2C4`, transport -> 0) now goes through `PLUG` (sums = 0, then the stock timer start), which lives in 10 bytes freed in the wired branch (its 8-byte report zeroed with two words). Unplugging resets the mouse (`0x0E06E376`).
* Ledger against stock (4 kHz, link up): motion send -5, idle sample -1, frame build +0 (wheel frame -3), every slot-end row +0, read and SPI +0. Gate in modbuild: no row may grow against the same selection without `abs`, the motion row must shrink.
* Checks (`abs_patch.py check`, run by modbuild/`ko1 features build`): callback against stock and a model (500 cases, wired equal to stock), the real builder with the real queue code against stock (600), the real transport thread for the plug-in, static branch targets, and an end-to-end run (real callback, real queue, real builder) through the real dispatchers of RXABS, RXABSSOF and RXSERVO with loss up to 70 % and no-ACK resends (120 scenarios, ~15 000 frames). Path coverage gated; 7 mutations caught.
* Build: `ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,plock,path,abs` (or any subset with `abs`). The rejected standalone is now `abslite`.

### Open on the dongle: the baseline survives a mouse reset
The mouse's totals restart at 0 after any reset (power switch, cable unplugged); the dongle keeps its baseline, so the first totals frame hands on `new - old baseline` unless one axis steps 16384 or more (`out/abs_patch.py dongle` shows it on the real dispatcher: 4 of 12 random baselines jump). Same for the legacy click build and ABSLITE. U: whether the dongle's own link code rewrites `0x23007EE4` (entry 18 of the link table) on a reconnect, which would hide it. Fix candidates: (a) dongle: clear the baseline's valid byte where the link drops (cold path); (b) mouse: send the first frame after a reset in stock format (invalidates the baseline; costs a RAM flag and loses one frame's counts). Ask the user whether a cursor jump after switching the mouse on has been seen before building either.

## Open
1. **Feel**: "lands on the same spot on deceleration" (good) but "slightly more delayed than rel" (user). Hypothesis: giving every frame the live totals bunched movement (lumpier reports); fixed by per-sample totals, **not yet tested on the hardware**.
   If it persists: compare the per-report size sequence of rel and abs under the same loss in emulation (cheap), then the dongle timing log (piece 3).
2. **Default on / collapse**: the user wants abs as the main path. Plan: default on once the pair is flashed and tested; keep the `abs off` switch (costs nothing); stop writing new code for the relative path.
   Safety: a new mouse with a stock dongle runs away -> a handshake (the dongle announces support in the ACK slot) before defaulting on.
3. **Button edge counter**: stock never loses a click edge (queued states + ACK retry). Needed before gated listening (piece 6): a frame can be lost without ACK. There is no spare bit in the flags byte (5 button bits + wheel); needs an extra byte in the frame.
   **Design change (2026-10-28): no counter and no frame change.** The mouse can keep click edges reliable locally: a slot may be a skip slot (forced ACK, no listening) only while no button change is waiting for its ACK. Keep `last_acked_buttons`; the moment the button bits differ from it (an edge is pending), every slot is a normal, listening slot until a frame carrying that state is ACKed. Press and release are both edges, so both travel reliably; pure motion (the totals make a lost frame harmless) is what gets gated. No new byte in the frame, no dongle change, stock dongles stay compatible. Cost: a few instructions at the slot decision (needs the gated-listening hook), one RAM byte on the mouse. The abs refresh at retransmit (`WRTX`) is already built; this edge rule is part of piece 6.
4. **Large steps**: resync at 16384 counts per frame is a policy. After a long outage the cursor jumps by the whole movement for short gaps (catch-up) or stays (resync) -- make the gap threshold settable if it matters.
5. **Wired mode**: untested with abs (the motion callback has a separate wired branch); the mouse should send stock traffic on the cable.
6. State 7 (link searching) drops motion in stock; with totals nothing is dropped and the first frame after reconnect carries the whole backlog (resync if over 16384).

## Interfaces to remember
Frame: `[len 7, hdr 0x02|0x0A, flags (5 button bits, wheel), dx16, dy16]`; mouse TX staging at `0x2300B2D4`; builder `0x0E088A20`; resend copy at `0x0E088C0E`; dongle dispatcher `0x0E0C49F0`.
