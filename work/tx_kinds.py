#!/usr/bin/env python3
"""tx_kinds.py -- what the mouse's radio sent, slot by slot (plan/38; a trace build with TR_TX), from work/mouse_trace.py --json captures.

    python3 work/tx_kinds.py run.json

Prints the frames sent by kind (new / resend / keep-alive / empty / connect) and channel, the resend rate per channel, and for every motion entry
that waited more than 100 us in the queue: what was sent in the slots it waited through.
"""
import collections, json, sys

TR_QPUT, TR_QGET, TR_TX = 7, 8, 25
KIND = {1: "connect", 2: "resend", 3: "empty", 4: "keep-alive", 5: "new"}


def main(path):
    d = json.load(open(path)); mhz = d["mhz"]
    kinds, per_ch, waits = collections.Counter(), collections.defaultdict(collections.Counter), []
    for ev in d["captures"]:
        tx = [(t / mhz, x >> 16, x >> 8 & 0xFF, x & 0xFF) for t, i, x in ev if i == TR_TX]
        for _, k, ch, ty in tx:
            kinds[KIND.get(k, k)] += 1; per_ch[ch][KIND.get(k, k)] += 1
        puts = [t / mhz for t, i, x in ev if i == TR_QPUT and x == (0x10 | 2)]
        gets = [t / mhz for t, i, x in ev if i == TR_QGET and x == (0x10 | 2)]
        for p in puts:                                     # (depth 1: the next take after the put is this entry's)
            g = next((x for x in gets if x > p), None)
            if g is not None and g - p > 100:
                waits.append((round(g - p, 1), [(KIND.get(k, k), ch, hex(ty)) for t, k, ch, ty in tx if p < t < g]))
    print(f"frames sent: {dict(kinds)}")
    print("per channel (FREQUENCY):")
    for ch in sorted(per_ch):
        c = per_ch[ch]; n = sum(c.values())
        print(f"  {ch:3}: {n:5} frames, resends {c['resend']:4} ({100 * c['resend'] / n:5.1f} %)  {dict(c)}")
    print(f"motion entries that waited > 100 us: {len(waits)}")
    for w, sent in waits[:30]:
        print(f"  {w:6.1f} us: sent meanwhile {sent}")
    why = collections.Counter(k for _, sent in waits for k, _, _ in sent)
    print(f"what took those slots: {dict(why)}")


if __name__ == "__main__":
    main(sys.argv[1])
