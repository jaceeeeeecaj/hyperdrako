# 6. Gated listening, repeat send, backup channel

## Goal (user's picture)
Radio wakes just before its TX slot, quickly checks the channels, re-syncs, sends the absolute positions on the main channel, repeats on a known good backup, then sleeps without listening for the ACK. Listen only every N slots to keep the link counters and the clock honest.

## What the mouse code says (V unless marked)
* Slot state `0x2300B394` (4 sent / waiting, 6 no ACK, 8 acked). The ACK handler `0x0E087CB4`, case 4 at `0x0E087E90`: valid-ACK flag set -> state 8 and the receive-window bit cleared, else state 6. It writes no timer register: the mouse transmits on a fixed grid of its own clock.
* What an ACK still does: state 6 vs 8 (resend the staged frame vs build a new one), the miss counters that trigger hops and link-lost, the link quality byte, and the downlink data in the ACK slot.
* The receive window is opened and closed by DPPI channels set up around `0x0E088D4C..78` and `0x0E087D2A..40` (not mapped yet): the part that needs care.

## Plan
1. **Forced ACK on skip slots**: set the state to 8 before the slot-end ISR runs (easy). A click edge must not be lost: use the **edge-pending rule** from plan/02 item 3 (no skip slot while a button change waits for its ACK; no counter, no frame change).
2. **Receive window off** on skip slots: map the DPPI channels and the radio shortcut that start RX after TX; prove in emulation that nothing else depends on them.
3. **Listen slot every N**: feeds the miss counters, carries the downlink data, the dongle reports its miss counts and phase in that slot. N set by drift and by how fast a bad channel must be detected.
4. **Repeat send**: the dongle has **one radio**: it cannot hear two channels in the same slot. A backup channel therefore needs a shared hop schedule that both ends compute (time diversity: main in slot n, backup in slot n+1) -- this is a link-layer redesign, not a patch. Alternative cheap redundancy: send the same totals frame twice on the same channel in consecutive slots when the miss rate is high.
5. Experiment first (piece 4's data decides): a build that forces ACK and keeps listening, to see what the ACK rate does to the stock hop logic.

## Risks
Very high. Decide only after pieces 3 and 4 have numbers on how many sends are really lost, and whether a better channel set fixes most of them.
