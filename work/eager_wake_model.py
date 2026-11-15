#!/usr/bin/env python3
"""eager_wake_model.py -- first-count delay after a pause: stock (locked read) against eager read (layer A) and eager frame (layer B).

    python3 work/eager_wake_model.py [--n 200000] [--rate 4000] [--lead 80] [--json]

AGENT_TASK_eager_motion_wake.md, stage 1. Notes: out/analysis/eager_wake.md. Labels in the comments as everywhere (V code, M measured, D datasheet, H inferred).

What is measured: from the moment the first motion data exists in the sensor (frame complete; the MOTION pin falls at the same time, D) to the
TXEN of the radio transmission that carries it. Everything after TXEN (ramp, air, dongle, USB poll) is the same for all three, except that the
eager frame of layer B lands on the dongle off its grid (handled in the design, not here).

The model:
  * reads every R, slots every S (sof_servo.md rate table, V); the lock puts a slot `lead` after each read (plock: CC0 = period - lead, V), so slot
    boundaries sit at lead + k*S on the read grid. With 2 slots per read (1..4 kHz) the second one is free for anything queued in time.
  * a queued entry goes out at the first slot start at or after it is queued: the state-8 slot start builds a frame from the queue at every slot
    and sends it in that slot (0x0E088C38..0x0E088C9C, B1F5 set unless all three queues stay backlogged: V).
  * P: read start to entry queued, direct path: tick to callback done, 30..59 us, mean 46 (M, LAT build). Drawn triangular(30, 62, 46) (H shape).
  * stock: the next read tick, then P; the entry makes the slot `lead` after the tick when P <= lead, else the next one.
  * A: the read starts at the edge + `edge_us` (GPIOTE interrupt entry, H), then P, then the next slot.
  * F (no MOTION pin): while idle the read runs every R / poll_div, one of them on the regular locked read; a poll that sees motion is
    queued after P like any read. Steady motion goes back to one read per R.
  * B: as A, but if the next slot is more than `guard` after the entry is queued, the mouse starts TX at once (+ `cpu_us`); otherwise it waits for
    the slot (the radio must be free before the slot's DPPI TXEN fires; guard = ramp + air + margin, H).
Unknowns kept visible as parameters: edge_us, cpu_us, guard, P's shape. The model says nothing about feel.
"""
import argparse
import json
import random

RATES = {1000: (1000, 500), 2000: (500, 250), 4000: (250, 125), 8000: (125, 125)}   # report Hz -> (read period R, slot period S), us (V)


def draw_p(rng):
    return rng.triangular(30.0, 62.0, 46.0)


def first_slot_at_or_after(t, lead, S):
    """Slot starts at lead + k*S (k any integer). The first one >= t."""
    k = -((lead - t) // S)                          # ceil((t - lead) / S)
    return lead + k * S


def simulate(rate=4000, n=200000, lead=80.0, edge_us=2.0, cpu_us=3.0, guard=90.0, seed=1, poll_div=4):
    R, S = RATES[rate]
    lead = min(lead, R / 2 - 8) if R / 2 - 8 > 0 else 0.0   # plock refuses a lead above R/2 - 8 (LEAD_MARGIN, V); then the read sits on the slot
    rng = random.Random(seed)
    out = {"stock": [], "A": [], "B": [], "F": [], "B_offgrid": 0}
    for _ in range(n):
        e = rng.uniform(0.0, R)                     # data ready, on the read grid (reads at 0, R, 2R ...)
        # stock: the next read tick at or after e; a read exactly at e sees the data (D: the frame is complete)
        tick = R if e > 0 else 0.0
        q = tick + draw_p(rng)
        out["stock"].append(first_slot_at_or_after(q, lead, S) - e)
        # A: eager read at the edge
        qa = e + edge_us + draw_p(rng)
        slot_a = first_slot_at_or_after(qa, lead, S)
        out["A"].append(slot_a - e)
        # F: no pin; while idle the sensor is polled every R / poll_div, one poll on each regular read (so the locked phase is kept)
        rp = R / poll_div
        poll = (int(e // rp) + (1 if e % rp else 0)) * rp
        out["F"].append(first_slot_at_or_after(poll + draw_p(rng), lead, S) - e)
        # B: eager frame unless the slot is close
        if slot_a - qa > guard:
            out["B"].append(qa + cpu_us - e)
            out["B_offgrid"] += 1
        else:
            out["B"].append(slot_a - e)
    return {"rate": rate, "R": R, "S": S, "lead": lead, "n": n, **out}


def summary(res):
    def st(xs):
        s = sorted(xs)
        return {"mean": round(sum(s) / len(s), 1), "p50": round(s[len(s) // 2], 1), "p99": round(s[int(len(s) * 0.99)], 1), "max": round(s[-1], 1)}
    return {"rate": res["rate"], "R": res["R"], "S": res["S"], "lead": res["lead"],
            "stock": st(res["stock"]), "A": st(res["A"]), "B": st(res["B"]), "F": st(res["F"]), "B_offgrid_pct": round(100.0 * res["B_offgrid"] / res["n"], 1)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200000)
    ap.add_argument("--rate", type=int, choices=sorted(RATES), action="append")
    ap.add_argument("--lead", type=float, default=80.0)
    ap.add_argument("--edge", type=float, default=2.0)
    ap.add_argument("--cpu", type=float, default=3.0)
    ap.add_argument("--guard", type=float, default=90.0)
    ap.add_argument("--poll-div", type=int, default=4)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rows = [summary(simulate(r, a.n, a.lead, a.edge, a.cpu, a.guard, poll_div=a.poll_div)) for r in (a.rate or sorted(RATES))]
    if a.json:
        print(json.dumps(rows, indent=1))
        return
    print("first count: data ready -> TXEN, us (mean / p50 / p99)")
    print(f"{'rate':>5} {'R':>5} {'S':>4} {'lead':>5} | {'stock':>19} | {'A eager read':>19} | {'B eager frame':>19} | B off-grid | {'F idle poll R/' + str(a.poll_div):>19}")
    for r in rows:
        f = lambda d: f"{d['mean']:5.0f} /{d['p50']:5.0f} /{d['p99']:5.0f}"
        print(f"{r['rate']:5d} {r['R']:5d} {r['S']:4d} {r['lead']:5.0f} | {f(r['stock'])} | {f(r['A'])} | {f(r['B'])} |    {r['B_offgrid_pct']:5.1f} % | {f(r['F'])}")


if __name__ == "__main__":
    main()
