# 54 -- a store: our settings kept across restarts and power cycles, on both devices (design, 2026-12-10)

The user: "a proper store engine: we shouldn't be hunting for extra free space every time we need to add a value to set / get; set
shouldn't stall anything, it has to be low latency and written correctly". Today: values are built into the image (`--pll-target`, every
module option) or ride in stock's settings image, which has 6 spare bytes (out/analysis/settings_store.md: the DB builds used them all).
The receiver has nothing. Rules: plan/53 (R1..R10) apply to every line of this. Labels V / H / U.

## 1. What it is

A small key-value store, one C engine (fw/common/store.c) built into the mouse and the receiver, each with its own region of MRAM.
* **API (firmware):** `st_get(key, buf, len)` -> length or -1; `st_set(key, buf, len)` -> 0 / an error; `st_del(key)`. Keys are u16 numbers
  from one registry (fw/common/store_keys.h: key, owner, type, default, which device), values 1..32 bytes.
* **API (host):** group 1 GET 0x96 'K' on the mouse, group 6 cmd 0x7A on the receiver: get / set / delete / list / stats. `ko1 store
  get|set|del|list|stats --device mouse|receiver`, and the panel.
* **A new value = a new key in the registry.** No space hunting: the log takes any key.

## 2. Low latency (the user's requirement)

* `st_get` reads a RAM table (loaded once): a few instructions, from any context, interrupts included.
* `st_set` writes the RAM table (interrupts masked for the copy only: at most 32 bytes) and queues the key; it never touches MRAM and never
  waits. Callers see the new value at once.
* **The writer** is a thread of ours at the lowest priority (created at the first tick after start-up, not before USB: CLAUDE.md), woken by
  a semaphore. It appends the queued keys' records to MRAM, one 16-byte MRAM word at a time (an MRAM word takes ~30..200 us, V: plan/47),
  so every interrupt and every other thread preempts it; the hot path runs from RAM (--hot-ram) and does not wait on MRAM. A burst of sets
  coalesces: the writer takes the newest value of each key when it gets to it.
* `st_flush()` (and the host's `ko1 store flush`) waits for the queue to drain, for a shutdown, an update or a test.

## 3. Written correctly (power loss at any instant)

* **Log-structured, two areas A and B** (4 KB each to start; the region is 8 KB on each device). Records are appended; nothing is
  overwritten in place.
* **Record:** a header word and 0..2 value words, 16-byte aligned (one MRAM word each): `[magic 0xA5][key u16][len u8][seq u32][crc32
  u32][4 value bytes]` then the rest of the value. The CRC covers the header fields and the whole value. Written value words first, the
  header word last, so a record is either complete (its CRC holds) or not there.
* **Load:** the active area is the one whose area header (its first word: magic, generation u32, CRC) is valid with the higher generation;
  its records are scanned in order, a valid record replaces the key's value (deleted: len 0), the scan stops at the first erased word (all
  0xFF); an invalid record in between (power lost while writing it) is skipped by its length and counted.
* **Compaction:** when the active area cannot take a record, the writer copies every live key's newest record into the other area
  (erased first, word by word), then writes that area's header with generation + 1 last. Power lost before that header: the old area is
  still the active one, nothing is lost. Then the old area is erased in the background.
* **Erase** = writing 0xFF words (MRAM has no erase blocks: V, plan/47 P1); verified by reading back.
* **Every write is read back**; a mismatch is retried twice, then counted and reported (stats), and the RAM value stays as set.
* **Wear:** MRAM endurance is high (U for the exact figure on the 54H20; H: >= 10^6 per word); at one record per user action and
  compaction of a few hundred bytes, a lifetime of settings changes is far below it. A setter that changes continuously (a value set every
  frame) is a bug in the caller: the registry marks keys as "user settings" and `st_set` of an unchanged value writes nothing.

## 4. Where (V: the partition tables and the live MRAM, 2026-12-10)

| Device | Region | Why |
|---|---|---|
| mouse | `0x0E1FB800..0x0E1FD7FF` (the last 8 KB of partition 0x0F, 0x1DB800 + 0x22000) | the vendor bootloader's table (0x0E060A00) lists partition 0x0F; no reference to it in stock's image; erased on the user's mouse (sampled every 512 bytes); outside the slots the bootloader copies (6 / 7) and stock's settings (0x0B). Partitions 0x0A, 0x0C..0x0E are stock's (written, or referenced by its code); 8 / 9 probably the bootloader's flags |
| receiver | `0x0E1FB000..0x0E1FCFFF` (the last 8 KB of partition 14, 0x159000 + 0xA4000) | the table in its boot selector (0x0E09772C); stock's code addresses partitions 13 / 14 from their start (H: downloaded data); the dock scene store is the app core's (0x0E048000); the bootloader would not read it, so the engine's rule decides: written only when erased or already a store (else `foreign`, nothing written). On the user's receiver 2026-12-10: erased, formatted, 0 errors |

Before the first write on a device: the region read whole and erased (0xFF), and a write / read-back / restore of one word at its end,
over the debug channel (as plan/47's probe did).

## 5. Order of work

1. The engine in C with a host-side model, tested in the emulator on a model of MRAM: random sets / deletes / compactions with power cut at
   every word written (the store after a reload equals the last complete set of each key); queue coalescing; a full area; a corrupt record.
2. The mouse: the writer thread (stock's k_thread_create / k_sem, as btn_init and long_done use them), the region probe, the host API,
   `ko1 store`; on the hardware: sets survive a soft reset, a power cycle and a cable flash; a set costs the hot path nothing (e2e).
3. The receiver: its region checked (section 4), the same engine; the first users: the PLL target (replacing `--pll-target`'s build-only
   value: the build value becomes the default) and the link channel.
4. Moving existing build-time options to keys where a runtime change makes sense (debounce, click timings, fps), each with its default in
   the registry; the panel's settings page reads and writes them.

## 6. Open

* The writer thread's priority and stack on each device (lowest that still runs; stack measured in the emulator).
* What partition 0x0F is for on the mouse (U): the app core's? If something later writes there, the area header's CRC and generation make
  the store fall back to defaults rather than read garbage, but it should be known.

## Status (2026-12-10)

* Step 1 done: the engine and its power-cut fuzz test (cafcf0c), plus the foreign-region rule.
* Receiver: in every source build (fw/dongle/store_rx.c; `KO1_DONGLE_STORE=0` leaves it out). The writer is the keep-alive thread's idle
  loop (its `wait_us(10)` call, 0x0E0B42BE, redirected: one word per pass, else the wait). Group 6 cmd 0x7A, `ko1 store`. First keys:
  SK_PLL_AUTO / SK_PLL_TARGET, set through `ko1 cfg pll --auto` / `--target`. Hardware: the region formatted at the first boot (257
  words, 0 errors); target 104 -> restart -> 104 static; --auto on -> restart -> derived; --auto off -> restart -> the stored 104.
* Next: the mouse (its region 0x0E1FB800, a writer thread or an idle hook as on the receiver), then build options moved to keys.
