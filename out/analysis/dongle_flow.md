# Dongle (Cpurad) receive path, traced from the code (2026-10-27)

**Updated 2026-10-31 (`sof_servo.md`, `usb_poll_signal.md`):** the EGU is triggered in software from the radio interrupt (`0x23000FEC`), no DPPI. The "unnamed" -8 thread is Zephyr's dwc2 driver thread and `report_submit` only queues: that thread arms the endpoint, which is the second hop open below. `hid_sof_cb` runs once per SOF (hid_0 only). The servo runs in the radio interrupt. The value-50 reading below has a competing explanation in `sof_servo.md`.

Labels: V = read in the disassembly of `54H_dongle_Cpurad_App_v01.09.02.05.hex`, H = inferred, U = unknown. Addresses are flash addresses unless marked RAM. Tools used: `work/dongle_dis.py`, scratch scripts (not in the repo).

## Architecture (V)

* The dongle's **Cpurad does everything**: radio receive, protocol handling and the USB device stack (strings: `usbhs@86000`, `USBHS_CORE`, `usbd_app`, `hid_0/1/2`, `RF_RX_RECV_Thread`, `Protocol cmd process Thread`, `Keep CPU alive Thread`, `SPI_*_Thread` for the screen).
  The **Cpuapp is a stub** (46 KB; only IPC to the radio core and to the system controller, no USB or radio peripheral addresses). So the earlier picture "dongle app core submits USB" is wrong; the whole chain is on one core, one RAM, one set of interrupts.
* Part of the code runs from RAM. The mapping for the RAM-resident code block is **RAM = flash + 0x14F3C2E4** (fit: 16 of 32 RAM function pointers land on a function prologue, next best offset 6). Example: RAM `0x23000E6C` = flash `0x0E0C4B88`.
  The block starts near flash `0x0E0C44BC` (RAM `0x230007A0`). (A copy descriptor `flash 0x0E0C36E8 -> RAM 0x230007A0, len 0x1F40` exists in the image, but that region is string/data, not the code: do not use it for code.)
  Calls between flash code and the RAM block go through `ldr.w pc, [pc]` veneers (`0x0E0C31B8..0x0E0C31EF`: seven, to RAM `0x23000839`, `0x230007ED`, `0x2300168B`, `0x23001909`, `0x23001481`, `0x23000C05`, `0x23000C4D`).

## Receive path, in order (V unless marked)

| # | Stage | Where | What |
|---|---|---|---|
| 1 | Radio receives a mouse frame | RADIO + Timer020 `0x53028000`, DPPI; EGU `0x53025000` | The frame lands in a RAM buffer (`0x230083CD`: length byte, then data). H: the radio's end event is routed by DPPI to an EGU trigger that raises IRQ 37 (`0x0E0B4880` connects IRQ `0x25` = 37, priority 3, handler RAM `0x23000E6D`, and clears the EGU events `+0x100..0x118`). The DPPI routing itself is not read. |
| 2 | IRQ 37 handler (RX put) | flash `0x0E0C4B88` (RAM `0x23000E6C`) | `queue_put(queue 0, buffer 0x230083CD+1, length [0x230083CD])` via `0x0E0C616C`, then **tail-calls a callback** `[0x23006DDC + 0x30]`. |
| 3 | The callback is the dispatcher | flash `0x0E0C49F0` (RAM `0x23000CD4`) | Registered in a callback table built at `0x0E0B4458..0x0E0B44BC` (`str 0x23000CD5 -> [obj + 0x30]`; other slots hold `0x0E0B4389`, `0x0E0B4301`, `0x0E0B4245`, `0x0E0B4361`, `0x0E0B42C9`, `0x0E0B4291`). So the dispatcher runs **inside IRQ 37**, not in a thread (H: that `0x23006DDC` and the table at `0x23006D78` are the same object or copies; both use the same slot offsets +0x18, +0x24, +0x30). |
| 4 | Dispatcher | `0x0E0C49F0` | Gets the frame back from queue 0 (`0x0E0C53E4`), decodes the header (type = `hdr & 7` in 2..6, bit 3 = totals in the abs build, sequence nibble `hdr >> 4`), builds the 8-byte entry `{flags, mode, dx, dy}` for type 2 and calls `0x0E0C44BC(type, entry, 8)`. Other types are copied into per-type buffers (`0x230083B1`, `0x230083A5`, `0x23008361`) and handed on by `0x0E0C4508` or `0x0E0C4ADC`. |
| 5 | Message to the protocol thread | `0x0E0C44BC` (`PUSH_MSG`) | Allocates a 0x18-byte block (`0x0E0C63AC`), stores length at +4 and type at +5, copies up to 16 bytes, and appends it to the kernel queue `0x23004124` (`0x0E0C6374`). **One thread hop.** |
| 6 | Protocol thread | loop at flash `0x0E0C46B4` ("Protocol cmd process Thread") | `k_queue_get(0x23004124, forever)`; switch on the type byte; type 2 (motion) calls the report builder `0x0E0C45B4(2, payload)` and later `0x0E0C4920(queue 2, ...)`, which copies from ring queue 2 of the array at **`0x23005DDC`** (stride 0x280). Sets flags (`0x230080B9`, `0x2300814C`) and arms a timer at `0x23003EB0`. U: the HID write itself and the USB IRQ (`usbhs@86000`). |
| 7 | USB | `usbhs@86000`, `hid_0/1/2` | Not traced. The earlier pipeline model names a "report submit" (`0x23000C70`) and "report-done callback" (`0x23000838`); these RAM addresses are inside the RAM block and need translating (flash `0x0E0C43` + ... ) before use. |

Other RF threads (V): `RF_RX_RECV_Thread` is a **poll loop** at flash `0x0E0C50B4` (RAM `0x23001398`): it polls three event flags (`0x23006DBC`, `0x23006DC4`, `0x23006DB8`) and calls handlers (`0x0E0C4F60`, callbacks `[0x23006DDC+0x18]` and `[0x23006DDC+0x24]`), then sleeps (`0x0E0C63DC(0x20, 0)`) between passes. It is not the frame path.
`Keep CPU alive Thread` is created at `0x0E0B4454`.

## Timers and the SOF servo (details in `sync_map.md`)

* SOF timer `0x5F9A3000` (250 us period): captured per SOF by the routine at flash `0x0E0C5624` (RAM `0x23001909`, a veneer target, so it runs as an interrupt handler, H: the USB SOF interrupt) and at each frame in the slot code.
* Slot timer `0x53028000`: retimed from received frames by the state machine at `0x0E0C5700..0x0E0C5FFF`; the correction frame `0xAA` is built at `0x0E0C52E0` and goes out in the next ACK.

## Interrupt map of the dongle Cpurad (V from the software ISR table and the irq-connect calls; 2026-10-27)

**Corrected 2026-11-24 (V, raw vector words):** IRQ 40, 44 and 418 have direct vector entries (`0x0E0B4AE4`, `0x0E0B4AB0`, `0x0E0B1AA4`); the IRQ 40 table handler `0x0E0BA84C` below never runs from the vector. All others: every vector points at Zephyr's common ISR wrapper (`0x0E0B5CB8`); the real handlers are in the software ISR table (flash `0x0E0C6C9C..`) or set at run time by the connect helper `0x0E0B5B88(irq, prio)`.
nRF54H20 interrupt numbers follow the peripheral address: IRQ = (base >> 12) & 0xFF (Timer020 `0x53028000` = 40, EGU020 `0x53025000` = 37, RADIO `0x5302C000` = 44, USBHS `usbhs@86000` = 134).

| IRQ | Peripheral | Priority | Handler (flash) | Notes |
|---|---|---|---|---|
| 40 | Timer020 (slot timer) | 0 (highest) | `0x0E0BA84C` (static); set up in `0x0E0B4584` | The slot grid. Reaches only two functions in the static graph: it calls through callback slots. |
| 37 | EGU020 | 3 | `0x0E0C4B88` (dynamic, from `0x0E0B4880`) | RX put, then the dispatcher (see above). |
| 44 | RADIO | ? | set in `0x0E0B45E8` | Handler not read yet. |
| 134 | USBHS | 1 | `0x0E0B8034`, arg `0x0E0C36C8` (static) | Reaches 74 functions in the static graph. |
| 96, 105, 109, 454 | other | 1 | `0x0E0B92B0`, `0x0E0BA3EC`, `0x0E0BA608` (touches `0x5F99C000`, GRTC-like), U | not identified |

Priorities (Zephyr numbering, a lower number preempts a higher one): the slot timer (0) preempts everything, the USB interrupt (1) preempts the receive interrupt (3). So while the dispatcher runs, the USB interrupt can run in the middle of it, and the slot timer can run in the middle of both (V for the numbers; H for the latency effect: a USB event can delay the dispatcher by the USB handler's run time).

## The two callbacks (H)

Two small stubs, `0x0E0BD5CE` (b.w to the routine at `0x0E0C5624`) and `0x0E0BD5D2` (b.w to `0x0E0C4554`), sit in a driver-API table at `0x0E0C3950..0x0E0C3970` next to `set_callback / get_callback / set_mode` accessors (`0x0E0BD593`, `0x0E0BD5A5`, `0x0E0BD5B5`; the callbacks live at `obj + 0x54 + 4 x index`).
* `0x0E0C5624` measures the interval between its own calls with the SOF-sync timer and only makes sense if it is called once per USB start-of-frame (125 us high speed, 1 ms full speed). Called "SOF callback" (H).
* `0x0E0C4554` pops ring queue 2 of the array at `0x23005DDC`, copies the next 8-byte report to `0x23005DC8` and submits it with `0x0E0C49A4`, which writes it through the HID device API (`0x0E0C63D4` -> `0x0E0BFF3C`, a device-API call: `dev->api->fn`), guarded by the busy flag `0x23006D4C`; if the queue is empty it clears the flag (`0x0E0C631C` -> `0x0E0BD50E` = atomic clear). Called "IN-complete callback" (H).
* Not yet shown: which code calls these two through the table (the static call graph only reaches the stubs through data words). That is the missing link between the USB interrupt (134) and these callbacks.

## HID class layer (V for the structures, H for the callback roles)

* `0x2300296C` is an array of **three 0x5C-byte HID device-state records** (the strings `hid_dev_0/1/2`, `hid_0/1/2`): `[0]` = the device pointer, `[0x54]` = a callback pointer, `[0x58]` and `[0x5A]` = flags. The lookup `get_obj(dev)` is `0x0E0B3178` (compares `dev` with the three device pointers). The motion report is written to device 0 (`0x0E0C49A4` uses `[0x2300296C]`).
* The accessors `0x0E0BD575` (set ready flags), `0x0E0BD593` (set callback), `0x0E0BD5A5` (get callback), `0x0E0BD5B5` (set mode flag) sit in a table at `0x0E0C3950` together with the two callback stubs `0x0E0BD5D3` -> `0x0E0C4554` and `0x0E0BD5CF` -> `0x0E0C5624`. The layout matches Zephyr's HID class operations (`int_in_ready` and `sof` among them), so `0x0E0C4554` is the "interrupt IN endpoint ready" callback (the previous report left the bus: pop it from ring queue 2, submit the next) and `0x0E0C5624` the "start of frame" callback. This is the strongest evidence so far for the roles; the call from the USB class code is not traced.
* The thread `usbd_app` (entry `0x0E0B1AEC`) only blocks on a semaphore (`0x23004094`) in a loop: it is not the context of those callbacks. The callbacks run in the thread `usbd` (see "USB event path" below).

## USB event path: where the HID callbacks run (V for the chain; H where marked; 2026-10-27)

1. **USB interrupt (IRQ 134, priority 1), handler `0x0E0B8034`.** For a start-of-frame it reads the device status register (`+0x808`, frame number in bits 8..21 = `ubfx #8, #0xe`), stores the frame number, builds a 16-byte event on its stack with the **type byte 5** (Zephyr's `UDC_EVT_SOF`) and calls `data->event_cb(dev, &event)` (`ldr r3, [r2, #0x98]; blx r3`, `0x0E0B80CE..0x0E0B80DE`).
2. **Event callback = `usbd_event_carrier`, `0x0E0B7068`** (H: the pointer `0x0E0B7069` is stored in the USB context at init and ends up in `data->event_cb`; the wiring through the driver data is not read). It only does `k_msgq_put(0x2300405C, event, K_NO_WAIT)` (`0x0E0BB960`).
3. **Thread `usbd`**, created at `0x0E0B71C0` (entry `0x0E0B7078`, stack `0x23012140`, 0x400 bytes, **priority -8 = cooperative**), loops `k_msgq_get(0x2300405C, forever)` and switches on the eight event types (`cmp #7`, table at `0x0E0B709E`). It runs the class callbacks: SOF (type 5) -> the HID `sof` callback (`0x0E0C5624`), endpoint request (type 6, an IN transfer finished) -> the HID `int_in_ready` callback (`0x0E0C4554`). (H for which case reaches which callback: the thread's switch and `0x0E0BF2A4` / `0x0E0BFCAE` were not followed to the class call.)
4. The queue depth of `0x2300405C` is 256 messages of 12 bytes (V, static definition at `0x0E0C7D78`); events are put with no wait, so a full queue would drop events, but it would take a 256-event backlog.

What this changes:
* The two HID callbacks run **in thread context after a queue hop**, not in the USB interrupt. The IN-complete -> next-report submit therefore waits for the `usbd` thread to run.
* The SOF-sync timer capture (`0x0E0C5624`, CC0 of `0x5F9A3000`) is taken when the `usbd` thread **processes** the SOF event, not at the SOF edge. The stock host-clock servo (`sync_map.md`) therefore measures the SOF phase plus the interrupt-to-thread latency (the carrier put, a context switch, any other cooperative thread ahead of it).
* H, consistent with the `syncstat` runs: events share one queue and one thread: SOF at 8000 per second plus IN-complete events at up to the polling rate. At 4 kHz that is about 12000 events per second through `usbd`. A late or dropped SOF event makes consecutive captures differ by about 250 us instead of 125, which fails the servo's 120..130 us sanity check, and the servo then sends the blind 50 us shift (value 50). At 1 and 2 kHz the load is lower and no corrections were seen. Not proven: it needs the queue depth, or a measurement of how often SOF events are late or lost.

## Dongle threads and priorities (V from the `k_thread_create` call sites and the name set right after each; 2026-10-27)

Zephyr numbering: a lower number is a higher priority; **negative priorities are cooperative** (once such a thread runs it keeps the CPU until it blocks; no other thread preempts it, only interrupts do).

| Name | Entry (flash) | Priority | Stack | Role |
|---|---|---|---|---|
| `usbd_app` | `0x0E0B1AEC` | -16 | 0x2000 | only `k_sem_take(0x23004094, forever)` in a loop (idle) |
| `SPI_Prepare_Thread` | `0x0E0C46B4` (RAM `0x23000999`) | **-13** | 0x800 | **the motion/HID message consumer** (see receive path above), despite the name |
| `SPI_update_Long_Thread` | `0x0E0B1DF8` | 3 | 0x800 | screen update (H) |
| `usbd` | `0x0E0B7078` | **-8** | 0x400 | USB event thread (HID SOF and IN-complete callbacks) |
| (unnamed) | `0x0E0C13DC` | -8 | 0x200 | not identified |
| `RF_RX_RECV_Thread` | `0x0E0C50B4` (RAM `0x23001398`) | -6 | 0x400 | poll loop, not the frame path |
| `Protocol cmd process Thread` | `0x0E0B2D94` | 10 | 0x400 | host configuration commands (H) |
| `Keep CPU alive Thread` | `0x0E0B42B4` | 14 | 0x200 | |
| `RF_test_Thread` | `0x0E0B2E58` | ? | 0x400 | |
| system work queue | `0x0E0BBDF8` | 0 | | |

Consequences (H for the timing effect, V for the numbers):
* The thread that builds and queues the HID reports (-13) and the `usbd` thread (-8) are both cooperative. When a new message arrives, `usbd` cannot run until the -13 thread blocks, and the -13 thread cannot be preempted by `usbd`. Every USB event is delayed by up to one message's processing time; a burst of messages delays it by the whole burst.
* The next-report submit after an IN transfer completes goes through the `usbd` thread (callback `0x0E0C4554`), so at high rates it waits for the cooperative -13 thread, while a report arriving when USB is idle is submitted straight from the -13 thread.
* The `usbd` event queue (`0x2300405C`) is **12-byte messages x 256** (static definition at `0x0E0C7D78`; buffer `0x230162BC..0x23016EBC`). Overflow would need a backlog of 256 events (about 20 ms at 12000 events per second), so lost SOFs from overflow are unlikely; **late, bunched processing** is the likelier source of failed SOF intervals.

## Why the thread priorities must not be changed (V, 2026-10-27)

The HID report ring queue 2 (array `0x23005DDC`) is shared by two threads: the cooperative message consumer (`0xE0C46B4`, priority -13) puts reports in (`0x0E0C4890`, which masks interrupts with `basepri` around the put) and peeks (`0x0E0C4920`); the cooperative `usbd` thread (-8) pops (`0x0E0C4968`, from the IN-complete callback `0x0E0C4554`) and peeks. **Peek and pop take no lock.** They are safe only because both threads are cooperative (they never interleave). Making either thread preemptible (a non-negative priority) would let a pop run between the other thread's peek and its submit, which can send the same report twice or corrupt the queue's empty/full flags. Swapping the two cooperative priorities buys nothing: a cooperative thread is never preempted by another thread, so the priority number only picks who runs when the current thread blocks. So the thread-ordering idea is closed: the delay it would address (a USB event waits for the message in progress) is real but small (about one message's processing time), and the only safe change would be to shorten the consumer's work, which needs timing data we do not have.

## Candidate fix for the SOF reference (H, not built)

* The stock servo needs the phase of the SOF. It takes it in the `usbd` thread callback (`0x0E0C5624`): a software capture of the SOF-sync timer (`str ..., [timer, #0x40]`, then `ldr ..., [timer, #0x540]`), i.e. after the queue hop. Two defects follow: the value includes the thread's latency and jitter, and the capture/read pair is not atomic against the slot interrupt, which uses the **same** capture register (CC0 of the same timer, `0x0E0C5B0E`): an interrupt between the two instructions makes the thread read the slot interrupt's capture (a wrong phase).
* The USB interrupt already builds the SOF event (`0x0E0B80CE`, type 5, priority 1, ahead of the thread by the whole queue hop). A small hook there could capture the SOF-sync timer into **CC1** (`TASKS_CAPTURE[1]` at `+0x44`, result in `+0x544`), a register the firmware does not otherwise use on that timer (H: the five code references to `0x5F9A3000` only use CC0, CC3 and the shortcut register). The callback would then read CC1 instead of CC0 and skip its own capture. The phase reference is then the SOF edge, not the thread, and the race is gone. No RAM is needed (the state lives in timer registers), which avoids the dongle RAM question in `dongle_ram.md`.
* Needs: a hook at the USB interrupt (flash, 8..12 bytes) plus a function in the tail of the dongle image (`0x0E0C8010`, proven executable by RXHOOK0/RXABS), and edits to two instruction pairs in the RAM-resident callback. It would change when the dongle sends `0xAA` corrections, hence the mouse's slot grid.

## Tool

`work/flow_map.py` (new): `roots`, `who ADDR`, `reach ADDR`, `periph BASE` over a firmware image; follows veneers, RAM-code addresses (`--ram-delta`) and function-pointer literals. Dongle Cpurad: `--ram-delta 0x14F3C2E4`. It reports the static graph only; table-driven calls show up as "word"/"ptr" holders.

## Corrections to earlier notes

1. "Radio ISR -> ring queue -> dispatcher -> protocol thread -> forwarding thread -> USB submit (three thread hops)" (`pipeline_model.md`): the dispatcher runs in the radio-side interrupt (IRQ 37), and there is one proven thread hop (the `0x23004124` queue); whether there is a second one before the USB write is open.
2. "Ring queues 2..6 are initialised and never used by the Cpurad" (`abs_position.md`, `plan/08`): there are **two** ring-queue arrays. The array at `0x23006FC4` (init loop counts to 6, so queues 0..5, not 0..6) and the array at **`0x23005DDC`** (stride 0x280), whose **queue 2 is used** by the protocol thread (`0x0E0C473E: movs r0, #2; bl 0x0E0C4920`). Free queue space is therefore not established; see `dongle_ram.md`.
3. The dispatcher is not a thread entry. `RF_RX_RECV_Thread` is the poll loop above.

## Open, in the order that matters

1. The unnamed thread at `0x0E0C13DC` (priority -8), the `RF_test_Thread` priority, and the timing of the HID write inside the device-API call (`0x0E0BFF3C` -> the USB device controller driver). The first real data for the "USB poll wait" stage.
2. DPPI routing from the radio to IRQ 37 (which radio event, so what "frame received" timestamps mean).
3. Whether a second thread hop exists between the protocol thread and the USB write (`0x23003EB0` timer, `icmsg_workq`, `sysworkq`).
4. The ring-queue array at `0x23005DDC`: its size and which queues are used.
