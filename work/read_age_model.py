#!/usr/bin/env python3
"""read_age_model.py -- age of the newest motion in a 4 kHz report at its frame build, per read scheme (out/analysis/sensor_paced.md). H: SPI 10 us, a guessed entry-delay tail."""
# Age of the newest motion in each 4 kHz report at its frame build, us. Sensor frames F = 72.97 us, free-running (phase slides).
import random, statistics
import sys
F, R = 72.97, 250.0
SPI = float(sys.argv[1]) if len(sys.argv) > 1 else 46.0   # read start -> sample summed, us: 46 = the measured read tick to callback done (direct path, M)
rng = random.Random(1)
def entry():   # handler entry delay: mostly small, a tail (rlockstat saw up to 104 us once)
    x = rng.random()
    return rng.uniform(0, 3) if x < 0.9 else rng.uniform(3, 25) if x < 0.999 else rng.uniform(25, 100)
def run(kind, arg=0.0, n=200000):
    ages, phi = [], rng.uniform(0, F)
    for k in range(n):
        b = k * R
        phi = (phi + R * 950e-6 * rng.uniform(-1, 1)) % F
        last_end = lambda t: (t - phi) // F * F + phi           # latest frame end at or before t
        if kind == "lead":                                        # one read, `arg` us before the build
            fire = b - arg + entry()
            if fire + SPI > b: fire -= R                          # missed this build: the previous read's data (one report older)
            ages.append(b - last_end(fire))
        elif kind == "blind":                                     # reads every `arg` us, unsynchronised; the newest whose SPI finished before b
            t = (b // arg) * arg
            while t + SPI > b: t -= arg
            ages.append(b - last_end(t + entry()) )
        elif kind == "pin":                                       # pin polled every `arg` us (arg 0: idle busy-poll), read starts on detection
            e = last_end(b)
            while True:
                det = e + (rng.uniform(0, arg) if arg else rng.uniform(0, 0.2)) + entry()
                if det + SPI <= b: break
                e -= F
            ages.append(b - e)
    a = sorted(ages)
    return f"mean {statistics.mean(a):6.1f}  p99 {a[int(.99*len(a))]:6.1f}  max {a[-1]:6.1f}"
print("now, lead 80:              ", run("lead", 80))
print("now, lead 48:              ", run("lead", 48))
print("blind reads every 73 us:   ", run("blind", 72.97))
print("blind reads every 36 us:   ", run("blind", 36.5))
print("pin polled every 20 us:    ", run("pin", 20))
print("pin polled every 10 us:    ", run("pin", 10))
print("pin busy-polled in idle:   ", run("pin", 0))
