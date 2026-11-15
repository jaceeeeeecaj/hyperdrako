#!/usr/bin/env python3
"""hop_sim.py -- both ends' channel-hop rules at 4 kHz, as traced in out/analysis/chain_sync_static.md sections 11 and 13 (plan/17 WP4).

    python3 work/hop_sim.py [--seconds 60] [--loss 0.02] [--ack-loss 0.02] [--seed 1] [--dwell 4]

Model (each line is V unless marked H):
  mouse, every 125 us slot: it sends (H: every slot at 4 kHz). Not ACKed -> count += 1; ACKed with data -> count -= 1 if count > 0
  (0x23002E84; H: the mouse always has data while moving). count >= 4 -> count = 0, index = (index + 1) % 5 (0x23002F72). The frame carries the count
  (header bits 2+).
  dongle: a frame on its channel and not lost -> count = the frame's count (0x23001EC6); if count + 1 >= 4 -> count -= 1, flag = 1 (0x230020DE);
  TIMER020 cleared at that frame. No frame for 230 us -> COMPARE[2]: count += 1 if flag else 2, flag = 0; count >= dwell -> count = 0,
  index = (index + 1) % 5 (0x230010D8), and the timer runs on: COMPARE[2] every 250 us (SHORTS COMPARE3_CLEAR, CC3 = 250).
  Teardown (section 11): 96 empty slots on either end (not modelled further: reported as a gap > 12 ms).
  --dwell N: the candidate fix, the dongle's later steps after the first one waiting N counts instead of 4.
Output: the histogram of gaps between delivered frames, in ms.
"""
import argparse
import collections
import random


def run(seconds, loss, ack_loss, seed, dwell=4, burst=None):
    rng = random.Random(seed)
    m_idx = d_idx = 0
    m_cnt = d_cnt = 0
    d_flag = 0
    d_steps = 0                                          # steps since the dongle last received (for the fix: the first one at 4, later ones at `dwell`)
    t, slot = 0, 125
    d_next_cmp = 230                                     # the dongle's next COMPARE[2]
    last_rx, gaps = 0, []
    while t < seconds * 1e6:
        lost = rng.random() < loss or (burst is not None and burst[0] <= t < burst[1])
        rx = (m_idx == d_idx) and not lost
        if rx:
            if t - last_rx > 2 * slot:
                gaps.append((t - last_rx) / 1000.0)
            last_rx = t
            d_cnt, d_steps = m_cnt, 0
            if d_cnt + 1 >= 4:
                d_cnt -= 1
                d_flag = 1
            d_next_cmp = t + 230
            acked = rng.random() >= ack_loss
        else:
            acked = False
        # mouse bookkeeping at the next frame build
        if acked:
            if m_cnt > 0:
                m_cnt -= 1
        else:
            m_cnt += 1
            if m_cnt >= 4:
                m_cnt, m_idx = 0, (m_idx + 1) % 5
        t += slot
        # dongle compares that fall into this slot
        while d_next_cmp <= t:
            d_cnt += 1 if d_flag else 2
            d_flag = 0
            need = 4 if d_steps == 0 else dwell
            if d_cnt >= need:
                d_cnt, d_idx, d_steps = 0, (d_idx + 1) % 5, d_steps + 1
            d_next_cmp += 250
    return gaps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--loss", type=float, default=0.02)
    ap.add_argument("--ack-loss", type=float, default=0.02)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--dwell", type=int, default=4)
    a = ap.parse_args()
    g = run(a.seconds, a.loss, a.ack_loss, a.seed, a.dwell)
    h = collections.Counter(round(x, 1) for x in g if x >= 1.0)
    print(f"{len(g)} gaps > 2 slots; >= 1 ms: {sum(h.values())}; >= 5 ms: {sum(1 for x in g if x >= 5)}; longest {max(g) if g else 0:.2f} ms")
    for k in sorted(h)[-15:]:
        print(f"  {k:6.1f} ms  x{h[k]}")


if __name__ == "__main__":
    main()
