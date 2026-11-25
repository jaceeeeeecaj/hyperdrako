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
1. **RAM: done 2026-11-25 (S).** .data, .bss and the rest (stacks, heaps) are symbols; they move when RAM code or our variables grow (by 64, the stacks' alignment); the MPU's RAM-code region follows.
   Our C has its own .data / .bss, set up by the image's start-up code (run in emulation). Everything moved by 1 MB in the simulator: same frames, no access to the old place. Inside a section the
   order stays stock's (objects are not separate yet). The mouse's RAM map was cut at 0x23020000; it reaches 0x230239A4 (USB / dmm heaps), corrected.
2. **Module builds are source too, as a bridge (S, 2026-11-25):** `relink.py --on BUILD.hex` splits a composed build, the modules' appended code and edits included: the user's mouse build, build B and
   the dongle build are byte-identical (one padding byte behind an odd length) and behave the same shuffled with their RAM moved, and with our C linked in (15 mouse / 12 dongle functions; the rest
   are the modules'). Found on the way: `ldr.w pc` with its word on a halfword boundary, module code aligned between words. A module itself still makes byte edits. Next: each module as source
   (an edited C function, or a unit), starting with the user's: path, motion-queue, xtal, click-core, anti-slam, debounce-fixed, then the sensor scripts (fix-a, fix-b, lod, sds, ce-static, fps-fixed).
3. **Reading and naming the vendor code** (mouse 403 unread + 145 partly noted functions, 53 KB; dongle 199 + 49, 17 KB), each checked first against NCS samples and libraries: real sources replace units.
4. **Zephyr / nrfx from source** instead of units (named functions: 603 / 544), where the rebuilt reference matches; the rest stays as units.
5. C for the vendor's critical parts: link and pairing, rates, long messages, wheel, sleep, settings, battery, buttons; same differential tests, same cost rule.
6. First run of a relinked image on hardware (the user's call): the stock-identical one needs no test; a shifted one does.
