# plan/26 -- the stock firmware as our source (user, 2026-11-25)

Goal (user): own as much of the codebase as possible, decouple from stock, and replace patches by code changes.

## The method
Stock is not patched any more: it is rebuilt from relocatable source by a linker, and functions of it are replaced by C files.
`work/relink.py` splits both radio-core images into units (a function with its pools and tables; constants; .data) with every reference symbolic.
A change is then: edit / add C, link. Anything may grow, shrink or move; what nothing refers to drops out.

## State (2026-11-25)
* **Byte-identical rebuild of both images** from the generated source (mouse 1293 units, dongle 933). Code and data are told apart for all but 64 / 40 bytes.
* **Everything can move (S):** all flash and RAM-code units padded and shuffled: the same air trace and the same reports at the same times in the whole-chain simulator.
  An audit finds no absolute code / constant address without a relocation (found and fixed on the way: nine function pointers in a packed table, on halfword boundaries).
  The simulator runs the motion path only; for the rest the proof is the audit.
* **C replaces stock by linking:** the 17 + 16 motion functions from `fw/motion`, no trampolines, no freed bytes, no fixed addresses; also in shuffled images. Never run on hardware.

## Not done, in order
1. **RAM is still at fixed addresses** (.data, .bss, stacks): RAM code cannot grow past its block (asserted), variables cannot be added except at free addresses. Next: RAM symbols
   (from `rammap_<dev>.csv`), then .data / .bss as units.
2. **The modules build on byte edits.** Each becomes source: an edit site becomes C or an edited unit. Order: the ones in the user's build.
3. **Reading and naming the vendor code** (mouse 403 unread + 145 partly noted functions, 53 KB; dongle 199 + 49, 17 KB), each checked first against NCS samples and libraries: real sources replace units.
4. **Zephyr / nrfx from source** instead of units (named functions: 603 / 544), where the rebuilt reference matches; the rest stays as units.
5. C for the vendor's critical parts: link and pairing, rates, long messages, wheel, sleep, settings, battery, buttons; same differential tests, same cost rule.
6. First run of a relinked image on hardware (the user's call): the stock-identical one needs no test; a shifted one does.
