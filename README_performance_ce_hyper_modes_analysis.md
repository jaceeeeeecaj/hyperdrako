# Hyper and Competition (CE): how v01.09.02.05 turns them into sensor behaviour

Source: static disassembly plus Unicorn emulation of the real firmware code
(`out/scripts/hyper_comp_trace.py`, results in `out/tables/hyper_comp_selection.csv`).
No hardware measurements. No PAW3950 register map was available, so register
differences are described, not interpreted.

Reading order: 1 inputs, 2 scripts and their differences, 3 how a script gets
chosen, 4 who requests what, 5 resulting behaviour, 6 gaps.

---

## 1. Inputs

Three bytes in the active profile (stride `0xD6`) decide the outcome:

| Byte | Meaning | Values |
|---|---|---|
| `+0x53` | Polling code | `0x08`=125, `0x04`=250, `0x02`=500, `0x01`=1000, `0x20`=2000, `0x40`=4000, `0x80`=8000 Hz |
| `+0x57` | Hyper | 0 or 1 (`value != 0`) |
| `+0x5B` | CE | 0 or 1 (`value != 0`) |

Two more inputs matter: the cached DPI of each axis (is either above 6999?) and the sensor backend type (byte at `0x23009D24`; 3 is assumed for a PAW3950 mouse, 2 rejects CE on).

---

## 2. The sensor scripts and how they differ

A **perf mode** selects a **script**: a fixed list of sensor register writes run by the sensor worker thread. Hyper and CE never write sensor registers themselves; they only influence which mode is requested.

| Mode | Script | Used for |
|---|---|---|
| 2 | `copy2` | Base tuning |
| 4, variant 1 | B | Mode 4 when both cached DPI axes ≤ 6999 |
| 4, variant 2 | C | Mode 4 when either axis > 6999 |
| 5 | D | CE script |

Modes 1 and 3 (`copy3`, `copy1`) exist in the worker, but no Hyper, CE or polling path selects them.

### What differs between the scripts (register writes)

| Pair | Differing entries | What the difference is |
|---|---|---|
| B vs C | 19 | The DPI-dependent variant. C carries the values used above 6999 DPI. |
| B vs D | 32 | 19 are D using C's values. The rest are D's extras (below). |
| C vs D | 13 | All extras: preload, repeated writes, repeated tail. Bodies otherwise match (81 of 92 registers). |
| B vs `copy2` | 52 | Larger gap, including the page-0x18 analog block (about 20 registers). |

So **D = C's body plus extras**, and at low DPI that makes D differ from B in two ways at once: C's values, and the extras.

D's extras:
- A preload of `0x3F/0x00/0x3F/0x00` into registers `0x48`-`0x4B`, latched with `0x47 = 1`. The DPI code writes `DPI/50 - 1`, so this reads as 3200 CPI. The preload page is "caller-inherited", so the match with the DPI registers is an inference.
- Page-0 register `0x40` written five times (B writes it once).
- A tail block on page 0 (regs `0x77`, `0x79`, `0x7A`, `0x7B`, `0x7D`, `0x7E`) repeated twice. This page-0 `0x7A` is not the LOD register.

### What applying each mode does around the script

| Mode | Sequence in the worker |
|---|---|
| 2 | Run `copy2`. |
| 4 | Run B or C, store the variant byte. |
| 5 | Run D, store variant byte `3`, busy-wait `0x4E20` µs (about 20 ms), call set-DPI with the cached DPI to undo the preload. |

The 20 ms comes from a microsecond busy-wait routine whose final loop was not read. The set-DPI call is confirmed; the cached values were not set in the harness.

### Interaction with LOD
No perf script writes page-0x18 register `0x7A` (the LOD register). Only the LOD worker writes it, plus a startup reset. 23 other page-0x18 registers differ between {B, C, D} and {`copy1`..`copy3`}.

Which script is faster or smoother is not determinable from firmware. The names "high performance" and "competition" come from an older analysis and are not evidence of behaviour.

---

## 3. How a script gets chosen

1. A handler calls `0x0E07C970` (ops+`0xC`) with a mode number.
2. That function does nothing if the sensor-ready flag is clear. Otherwise it stores the mode at `0x2300BD2B` and queues a type-3 message.
3. The 6999 DPI test happens only for mode 4: variant 1 if both cached axes ≤ 6999, else variant 2. Every other mode uses variant 0.
4. The worker (`0x0E07D006`) maps mode to script and runs it.

Most handlers first read the current mode through ops+`0x8` and skip the request if it already equals the target.

The DPI worker re-posts mode 4 when either axis crosses 6999 (disassembly at `0x0E07CF98`, not emulated).

---

## 4. Who requests which mode

Four paths request a mode. Each stores its own bit first, then acts only if the edited profile is the active one.

### 4a. Host Hyper packet (group 1 cmd `0x0B`, `0x0E06F43E`)
1. Profile byte 0 gives status `0xA2`.
2. Store `+0x57 = (value != 0)`.
3. Value 0 with polling code above `0x1F` (≥2 kHz): exit, no request.
4. Otherwise: CE stored on requests mode 5, CE off requests mode 4.

The value written does not choose between 2 and 4. This handler never requests mode 2.

### 4b. Host CE packet (group 1 cmd `0x13`, `0x0E06F4C4`)
1. Profile byte 0 gives status `0xA2`. Value exactly 1 on backend type 2 gives `0xA3`.
2. Store `+0x5B = (value != 0)`, set a settings-changed flag, post event `0xD`.
3. CE on requests mode 5.
4. CE off: polling ≤ `0x10` (≤1 kHz) requests mode 2, above that mode 4.

This handler never reads `+0x57`.

### 4c. Polling re-apply (`0x0E06E920`, after a polling change)
- Polling ≤ `0x10`: CE on requests mode 5, CE off mode 2.
- Polling `0x20`, `0x40`, `0x80`: CE on requests mode 5, CE off mode 4.

This path never reads `+0x57`.

### 4d. Action table (Hyper ids `0x6B/0x6C`, CE ids `0x75/0x76`; `0x0E06C7C0`, `0x0E06C834`)
What calls this table was not found in the image.
- Hyper off requests mode 2, regardless of CE and polling.
- Hyper on: CE on requests mode 5, CE off mode 4.
- CE handler: stored Hyper off requests mode 2 even when CE is turned on. Stored Hyper on requests mode 5 (CE on) or 4 (CE off).

This is the only path where one bit gates the other.

### Other readers of the bits
`+0x57` is also copied into a state report (`0x0E06E874`), a status struct (`0x0E071CB8`) and the Hyper getter (cmd `0x8B`). `+0x5B` is also read by the CE getter (cmd `0x93`).

---

## 5. Resulting behaviour

### Mode requested by each path (backend 3)

| Hyper | CE | Host Hyper pkt | Host CE pkt | Polling re-apply | Action table |
|---|---|---|---|---|---|
| off | off | 4 at ≤1 kHz, none at ≥2 kHz | 2 at ≤1 kHz, 4 at ≥2 kHz | 2 at ≤1 kHz, 4 at ≥2 kHz | 2 |
| on | off | 4 | 2 at ≤1 kHz, 4 at ≥2 kHz | 2 at ≤1 kHz, 4 at ≥2 kHz | 4 |
| off | on | 5 at ≤1 kHz, none at ≥2 kHz | 5 | 5 | 2 |
| on | on | 5 | 5 | 5 | 5 |

"Skipped if already in that mode" applies throughout and is not shown.

### Differences in effect

- **CE on vs CE off** (host and polling paths): the sensor moves to script D (mode 5), with the preload, 20 ms wait and DPI re-write. CE off lands on script B or C (mode 4) or `copy2` (mode 2) depending on rate and path.
- **Hyper on vs Hyper off with CE on**: no difference on the host and polling paths. Both reach mode 5, with identical instruction sequences. They differ only through the action table (mode 5 vs mode 2) and in what the mouse reports back.
- **Hyper on vs Hyper off with CE off**: at ≥2 kHz the polling re-apply gives mode 4 either way, and a host Hyper-off packet sends nothing. At ≤1 kHz, Hyper on can hold mode 4 until the next polling re-apply or host CE-off packet switches to mode 2.
- **Order dependence**: the final mode follows the last request, not the stored bits.

### Examples at 800 DPI (variant 1, so mode 4 is script B)

| State | Result |
|---|---|
| CE off, Hyper on, 4000 Hz | Mode 4 (B) from every path |
| CE off, Hyper on, 1000 Hz | Mode 4 after a host Hyper-on packet or action-table Hyper on; mode 2 after a polling re-apply or host CE-off |
| CE on, Hyper on | Mode 5 (D) from every path |
| CE on, Hyper off | Mode 5 (D) from host and polling paths; mode 2 only via the action table |

---

## 6. Not covered

- Boot and profile-switch path (re-applies the cached mode byte at `0x2300BD2B`).
- Which backend value a real mouse reports. Backend type 2 rejects CE on and was not traced further.
- Whether receiver-relayed packets reach the same handlers.
- Whether the 3200 CPI preload is ever visible as cursor motion.
- What calls the action table.
- The effect of any script on latency, jitter or tracking.

## 7. How to verify

1. Capture the sensor SPI bus with a logic analyzer while driving each path. This confirms the script, the 20 ms gap and the DPI restore.
2. Patch the mode request (`0x0E07C970`) to force mode 2, 4 or 5, then compare jitter, tracking and latency at fixed settings in randomised runs.
