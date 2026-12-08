"""system_facts.py -- the curated layer of the system model: domains, clocks, servo loops, the pipeline as nodes and edges, the latency budget,
constraints and revision candidates. Everything that can come from the code (addresses, hardware priorities, static instruction counts) is filled in
by fwir_system.py from the FWIR images; this file holds what the code cannot say: roles, timings with their provenance, and the design reading.

Provenance tags on every timing / claim:  V read in the code   M measured on the user's hardware   D datasheet   H inferred (reason given)   U unknown
Sources are the repo's own notes (out/analysis/*.md, README_*.md); a claim marked V or M there is carried over unchanged, nothing is upgraded here.
"""

# lane = a row of the map (an execution / hardware domain); col = position along the motion path in time order
LANES = [
    ("sensor", "Sensor", "PAW3950, SPI slave, own clock"),
    ("mhw", "Mouse hardware", "nRF54H20 radio core peripherals: timers, SPIM+DMA, DPPI, RADIO"),
    ("misr", "Mouse interrupts", "hardware priority 0 (most urgent) .. 7"),
    ("mthr", "Mouse threads", "Zephyr; lower number = more urgent, negative = cooperative"),
    ("air", "Air", "2.4 GHz proprietary link, slot grid, 39-entry hop table"),
    ("dhw", "Dongle hardware", "nRF54H20 radio core peripherals (the app core is an IPC stub)"),
    ("disr", "Dongle interrupts", "hardware priority 0 .. 7"),
    ("dthr", "Dongle threads", "cooperative threads are not preempted by other threads"),
    ("host", "USB and host", "host controller polls; OS input stack"),
]

KINDS = {  # kind -> legend text
    "sensor": "sensor", "hw": "hardware peripheral", "isr": "interrupt", "thread": "thread", "queue": "shared queue / state", "air": "radio link", "host": "host",
}

CONFIG = ("Reference configuration for the numbers: wireless, 4 kHz polling, 13.3k fps sensor, phase lock on (lead 92 us), direct path, absolute positions, "
          "global clock 64 MHz (user profile ko1-profile1). Slot period = half the report period (V at 1 kHz and 2 kHz, H at 4 kHz: 125 us).")

# ---- nodes -------------------------------------------------------------------------------------------------------------------------------------
# ir: {"img": "mouse"|"dongle", "fns": [names whose static cost is summed]}   timing: [(what, value, tag, source)]
NODES = [
    dict(id="s_frame", name="Sensor frame", lane="sensor", col=2, kind="sensor",
         does="PAW3950 integrates motion in frames and accumulates counts; an SPI burst returns the last completed frame, so a read's data is 0..one frame old.",
         timing=[("frame period", "75 us at 13.3k fps (50 us at 20k)", "H", "fps preset; datasheet gives no frame time"),
                 ("age of a read", "0..75 us, mean ~37 us (free-running read vs frame)", "H", "pipeline_model.md"),
                 ("set-down smoothing", "reduced (0x0C:0x4D = 0x02) after a landing", "V", "hyperdrako-set-down-smoothing")],
         clocks=["sensor frame"], notes=["Lift flag, SQUAL, motion sync live here; the firmware never gates motion on Lift_Stat (README_lod.md).",
                                         "Datasheet 7.5.2: with Motion Sync on, the MCU must poll at a fixed interval (+-2 %) and read the deltas twice after MOTION goes low."]),
    dict(id="m_rdtimer", name="Read timer", lane="mhw", col=1, kind="hw",
         does="RDTIMER 0x5F9A2000, 1 us ticks from the mouse's own crystal, compare = report period; its compare raises IRQ 418.",
         timing=[("period", "report period: 250 us at 4 kHz, 500 us at 2 kHz (115 us at 8 kHz)", "V", "README_latency.md"),
                 ("drift vs radio grid", "1.1..1.3 permille (idle slots)", "M", "radiolog")],
         clocks=["read timer"], patched=["LOCK: retimes CC0 against the slot capture (lead before the frame build)", "TRACK: feed-forward trim while idle"]),
    dict(id="m_tick_isr", name="Read tick ISR", lane="misr", col=1, kind="isr", irq=418,
         ir={"img": "mouse", "fns": ["rdtimer_tick", "rdtimer_isr", "paw_tick_op"]},
         does="Clears the compare, counts against the report divider, gates on the sensor state, then calls spi_burst. A start is refused (returns 0) while the previous transfer is still in flight; after two refusals in a row it calls spi_abort.",
         timing=[("work", "~145 instructions in the tick op, plus ISR entry and kernel calls", "V", "fwir static count; not a time")],
         notes=["Runs at the LOWEST hardware level (7): everything urgent can run on top of it.",
                "Re-inits the sensor after 4 consecutive bad reads (observation byte != 0xB7)."]),
    dict(id="m_spi", name="SPI burst + DMA", lane="mhw", col=2, kind="hw",
         ir={"img": "mouse", "fns": ["spi_burst", "spi_abort"]},
         does="spi_burst programs SPIM EasyDMA for 6 bytes (status, observation, dx16, dy16) with basepri raised, starts the transfer and returns; the end interrupt (IRQ 421) completes it. spi_abort is the recovery path, not part of a normal read.",
         timing=[("transfer", "~10 us (8 MHz SPI, 6 bytes + setup)", "V", "README_latency.md"),
                 ("tick -> decode", "~30 us median (SPI + DMA + second interrupt)", "M", "LAT build, mouse_flow.md"),
                 ("recovery (spi_abort)", "after two consecutive refused starts: TASKS_STOP, wait up to 100 x 1 us for STOPPED, reset the SPIM on timeout", "V", "read in code (0x0E06BC70, called from 0x0E07CD0A); whether it ever runs: U")],
         notes=["The read is ASYNCHRONOUS: the stock note 'synchronous inside the interrupt' was wrong (corrected 2026-10-31)."]),
    dict(id="m_spiend_isr", name="SPI end ISR", lane="misr", col=3, kind="isr", irq=421,
         ir={"img": "mouse", "fns": ["irq421", "paw_decode_op"]},
         does="Clears the end event, calls the decode op through the driver vtable (+0x44): stores flags/dx/dy, then k_sem_give (stock) or, with 'path direct', calls the motion callback itself (patched WPTH).",
         timing=[("direct path: read tick -> callback done", "mean 46.3 us; 99.6 % in 30..59 us; 0.03 % >= 90 us", "M", "LAT build, wireless, 7 s windows"),
                 ("thread path: read tick -> callback done", "mean 65.3 us; 19.8 % >= 90 us", "M", "LAT build")],
         patched=["path direct (WPTH at the decode op's tail): motion_cb runs here instead of in the poll thread"],
         notes=["Same hardware level (7) as the read tick ISR: they cannot preempt each other."]),
    dict(id="m_poll", name="Poll-done thread", lane="mthr", col=3, kind="thread", prio=6,
         ir={"img": "mouse", "fns": ["paw_poll_done"]},
         does="Stock path: k_sem_take loop; on each decoded sample calls the motion callback. Bypassed when 'path direct' is on.",
         timing=[("thread hop", "mean 15.9 us (p99 80 us)", "M", "LAT build")], notes=["Priority 6: below every interrupt, the work queue (0) and the button thread (2)."]),
    dict(id="m_motion_cb", name="Motion callback", lane="misr", col=4, kind="isr",
         ir={"img": "mouse", "fns": ["motion_cb"]},
         does="Adds dx/dy, absolute totals, state checks and calls send() to queue a motion entry for the radio.",
         timing=[("callback body", "mean 10.2 us direct, 13.4 us thread (p99 20 / 60 us)", "M", "LAT build")],
         notes=["Runs in IRQ 421 (direct) or in the poll thread (stock). Static: the poll-thread path including the callback is ~610 application instructions, ~460 of them executed from MRAM."]),
    dict(id="m_send", name="TX queue (send)", lane="mthr", col=5, kind="queue",
         ir={"img": "mouse", "fns": ["send"]},
         does="RAM-resident send(): appends the entry to the radio TX queue (8 deep). Called from five contexts of different priority.",
         timing=[("deadline", "the entry must be queued before the frame build, 10 us before the slot boundary", "V", "README_latency.md")],
         notes=["No priority-masking section is visible inside send (static); who protects the queue state is OPEN (revision R9)."]),
    dict(id="m_slot_timer", name="Slot timer", lane="mhw", col=5, kind="hw",
         does="TIMER020 0x53028000: CC3 = slot period; compares publish to DPPI (START, TXEN, DISABLE, STOP) and raise IRQ 40.",
         timing=[("slot period", "125 us at 4 kHz (H), 250 us at 2 kHz, 500 us at 1 kHz", "V", "README_latency.md"),
                 ("grid correction", "dongle can move it with an 0xAA correction frame: CC3 = period + byte", "V", "sync_map.md")],
         clocks=["mouse slot grid"], notes=["Not retimed by ordinary ACKs; only by the 0xAA frame."]),
    dict(id="m_slot_isr", name="Slot ISR + build", lane="misr", col=5, kind="isr", irq=40,
         ir={"img": "mouse", "fns": ["slot_start_tx", "irq40", "slot_timer_isr", "slot_end", "frame_builder"]},
         does="At the slot end, 10 us before the boundary, builds the frame from the TX queue and sets the DPPI channels; the radio then fires at the boundary.",
         timing=[("frame build", "10 us before the boundary", "V", "README_latency.md")],
         patched=["LOCK / TRACK hooks live on this path (slot capture for the read lock): static worst path grew 2077 -> 2252 instructions"],
         notes=["Hardware level 0 (zero-latency flag): preempts everything, so its length adds to every other path."]),
    dict(id="m_radio", name="RADIO + DPPI", lane="mhw", col=6, kind="hw",
         does="Timer020 compares drive RADIO START/TXEN/DISABLE/STOP through DPPI channels 0..3; channel 4 (TX end -> RXEN) opens the ACK receive window.",
         timing=[("slot boundary -> air", "~10 us plus air time", "H", "README_latency.md"), ("ACK window", "unknown length", "U", "pipeline_model.md")]),
    dict(id="m_ack_isr", name="ACK ISR", lane="misr", col=7, kind="isr", irq=44,
         ir={"img": "mouse", "fns": ["irq44", "radio_ack"]},
         does="State machine at the slot end: ACK received -> state 8 (build next), no ACK -> state 6 (resend next slot); applies a 0xAA correction to the slot timer.",
         timing=[("retries", "2.3 % of frames at 2 kHz, 3.5 % at 4 kHz; each costs one slot", "M", "radiolog / pipeline_model.md"),
                 ("channel health", "0.5..1 % misses, no bad channel", "M", "channels diagnostic, 30 s")],
         notes=["Hardware level 1."]),
    dict(id="air_frame", name="Motion frame", lane="air", col=6, kind="air",
         does="One motion frame per read (absolute totals in the abs build); channel hop after 4 slots without an exchange; 39-entry hop table.",
         timing=[("air time", "tens of us", "U", "README_latency.md")]),
    dict(id="air_ack", name="ACK + downlink", lane="air", col=7, kind="air",
         does="ACK payload carries the downlink: 0xAA {correction byte} (grid correction), 0xA8 keep-alive, settings.",
         timing=[("correction", "byte 106..125 (shift toward the next microframe), 40 or 50 (small steps)", "V", "sync_map.md; units H")]),
    dict(id="d_radio", name="Dongle radio + timer", lane="dhw", col=6, kind="hw",
         does="Receives the frame; the radio interrupt clears the dongle's slot timer (TIMER020) at EVENTS_ADDRESS and runs the next slot as period - 19 us, so the grid is re-anchored on every frame, not stepped.",
         timing=[("re-anchor", "timer cleared at the ADDRESS interrupt; next slot end = period - 19 us (ADDRESS comes 17..21 us into a slot on time)", "V", "sof_servo.md")], clocks=["dongle slot grid"]),
    dict(id="d_egu_isr", name="Receive ISR", lane="disr", col=7, kind="isr", irq=37,
         ir={"img": "dongle", "fns": ["rx_put_isr", "rx_dispatcher"]},
         does="EGU020 raises IRQ 37: queue_put of the frame, then tail-calls the dispatcher through rf_cb_table+0x30, which decodes the header and builds {flags, mode, dx, dy}.",
         timing=[("dispatch", "small (about 360 static instructions)", "V", "fwir static count")],
         notes=["Hardware level 6: the USB interrupt (level 4) can run on top of it (static finding, unmeasured)."]),
    dict(id="d_push", name="push_msg (hop)", lane="disr", col=8, kind="isr",
         ir={"img": "dongle", "fns": ["push_msg"]},
         does="Allocates a 0x18-byte message and appends it to the protocol queue 0x23004124: the ONE thread hop on the receive path.",
         timing=[("hop", "queue + switch to a cooperative thread", "U", "not measured")]),
    dict(id="d_consumer", name="HID consumer", lane="dthr", col=8, kind="thread", prio=-13,
         ir={"img": "dongle", "fns": ["hid_msg_consumer", "report_builder", "ring_put"]},
         does="('SPI_Prepare_Thread') loops on k_queue_get; type 2 (motion) builds the report into ring queue 2; submits straight away when USB is idle.",
         timing=[("report build + submit", "about 10..30 us", "H", "README_latency.md")],
         notes=["Cooperative -13: only interrupts preempt it. ring_put masks with basepri; peek/pop take no lock (safe only because both consumers are cooperative: do not change priorities)."]),
    dict(id="d_ring", name="Report ring (queue 2)", lane="dthr", col=9, kind="queue",
         ir={"img": "dongle", "fns": ["ring_pop", "ring_peek"]},
         does="Array at 0x23005DDC (stride 0x280); ring 2 is the HID report queue shared by the consumer (put/peek) and usbd (pop/peek).",
         notes=["Shared state without locks: constraint C2."]),
    dict(id="d_usb_isr", name="USB ISR", lane="disr", col=9, kind="isr", irq=134,
         ir={"img": "dongle", "fns": ["usbhs_isr", "usbd_event_carrier"]},
         does="USBHS interrupt: for a SOF builds a type-5 event and calls the event callback (usbd_event_carrier = k_msgq_put NO_WAIT); also endpoint-done events.",
         timing=[("rate", "8000 SOF/s plus one IN-complete per report", "V", "dongle_flow.md"), ("worst path", "~2100 application + ~10400 kernel static instructions (all event types)", "V", "fwir static count; real SOF path: U")],
         patched=["RXABSSOF: a 28-byte hook captures the SOF-sync timer into CC1 (SOFTIMER+0x44) at ISR entry"],
         notes=["Hardware level 4, above the receive ISR (6)."]),
    dict(id="d_sof_timer", name="SOF-sync timer", lane="dhw", col=9, kind="hw",
         does="0x5F9A3000, 1 us ticks, 250 us period; captured per SOF and when a mouse frame is processed; feeds the host-SOF servo.",
         timing=[("capture point (stock)", "after the usbd thread processes the SOF event, not at the SOF edge", "V", "dongle_flow.md")], clocks=["dongle SOF timer"]),
    dict(id="d_usbd", name="usbd thread", lane="dthr", col=10, kind="thread", prio=-8,
         ir={"img": "dongle", "fns": ["usbd", "hid_sof_cb", "hid_in_complete", "report_submit"]},
         does="k_msgq_get loop over USB events: SOF -> hid_sof_cb (stores the SOF phase; the servo itself runs in the radio interrupt on each frame); IN-complete -> hid_in_complete (ring pop, submit next report). The submit only queues: the dwc2 driver thread arms the endpoint.",
         timing=[("SOF-to-capture latency (stock)", "interrupt-to-thread latency, not measured", "U", "dongle_flow.md")],
         patched=["hid_sof_cb reads the ISR-captured CC1 instead of CC0 (removes the queue hop from the SOF reference)"],
         notes=["Cooperative -8: cannot run until the -13 consumer blocks."]),
    dict(id="host_usb", name="USB host poll", lane="host", col=11, kind="host",
         does="High speed, bInterval 1: the host polls every 125 us regardless of the polling rate; a report waits for the next poll.",
         timing=[("wait", "0..125 us, mean ~62 us; only moving the frame arrival changes it, holding a report cannot (usb_submit_phase_design.md)", "H", "structure V (lsusb bInterval 1)"),
                 ("report rate", "follows the mouse: 1998 Hz at 2000, 3998 Hz at 4000", "M", "e2e smoke")], clocks=["host microframes"]),
    dict(id="host_os", name="OS input stack", lane="host", col=12, kind="host",
         does="evdev / HID stack, then the game. Outside the mouse.",
         timing=[("interval regularity at 2 kHz", "0.16 % late, p99 540 us, no stalls", "M", "ko1 e2e smoke")],
         notes=["Absolute end-to-end latency is NOT measured anywhere (no photodiode): ko1 e2e measures regularity, not delay."]),
    # click path, same lanes
    dict(id="m_buttons", name="Button contacts", lane="mhw", col=0, kind="hw",
         does="Two contacts per main button, read by GPIOTE edge and by the read tick poll.", timing=[("poll", "<= one read tick after a contact change", "V", "pipeline_model.md")]),
    dict(id="m_click", name="Click + debounce", lane="mthr", col=2, kind="thread",
         ir={"img": "mouse", "fns": ["click_edge", "button_main"]},
         does="Stock: edge interrupt -> debounce engine (work queue timers) -> report. Patched: the two main buttons are evaluated in the edge interrupt (safe/fast modes), poll as the fallback.",
         timing=[("release", "still tick-bound", "V", "pipeline_model.md")],
         patched=["CLICK/DB: edge hook, click modes safe/fast, debounce timer argument 1000 -> 32 in four places"]),
]

EDGES = [  # (from, to, kind, label)
    ("s_frame", "m_spi", "data", "last completed frame"),
    ("m_rdtimer", "m_tick_isr", "irq", "compare -> IRQ 418"),
    ("m_tick_isr", "m_spi", "dma", "spi_burst starts the DMA"),
    ("m_spi", "m_spiend_isr", "irq", "SPIM END -> IRQ 421"),
    ("m_spiend_isr", "m_poll", "sem", "k_sem_give (stock)"),
    ("m_spiend_isr", "m_motion_cb", "call", "direct call (patched)"),
    ("m_poll", "m_motion_cb", "call", ""),
    ("m_motion_cb", "m_send", "queue", "entry"),
    ("m_send", "m_slot_isr", "queue", "before P-10 us"),
    ("m_slot_timer", "m_slot_isr", "irq", "IRQ 40"),
    ("m_slot_timer", "m_radio", "dppi", "compares -> radio tasks"),
    ("m_slot_isr", "m_radio", "task", "frame built"),
    ("m_radio", "air_frame", "rf", "TX at the boundary"),
    ("air_frame", "d_radio", "rf", ""),
    ("d_radio", "d_egu_isr", "irq", "EGU -> IRQ 37"),
    ("d_egu_isr", "d_push", "call", ""),
    ("d_push", "d_consumer", "queue", "thread hop"),
    ("d_consumer", "d_ring", "queue", "ring_put"),
    ("d_ring", "d_usbd", "queue", "pop at IN-complete"),
    ("d_usb_isr", "d_usbd", "queue", "events (NO_WAIT)"),
    ("d_consumer", "host_usb", "usb", "submit if idle"),
    ("d_usbd", "host_usb", "usb", "submit"),
    ("host_usb", "host_os", "usb", ""),
    ("d_radio", "air_ack", "rf", "ACK"),
    ("air_ack", "m_radio", "rf", ""),
    ("m_radio", "m_ack_isr", "irq", "IRQ 44"),
    ("m_buttons", "m_click", "irq", "edge / poll"),
    ("m_click", "m_send", "queue", "button report"),
    # phase servos (dashed)
    ("m_slot_timer", "m_rdtimer", "phase", "L1 read lock (patched)"),
    ("m_ack_isr", "m_slot_timer", "phase", "L4 0xAA correction (stock)"),
    ("d_radio", "d_radio", "phase", "L3 dongle follows"),
    ("d_usbd", "air_ack", "phase", "L4 SOF phase -> 0xAA"),
]

# ---- clocks and phase -------------------------------------------------------------------------------------------------------------------------
CLOCKS = [
    dict(name="sensor frame", owner="sensor", period="75 us at 13.3k fps", corrected_by="nothing (free-running)", tag="H"),
    dict(name="read timer", owner="mouse crystal", period="report period (250 us at 4 kHz)", corrected_by="patched lock + idle tracking against the slot capture", tag="V"),
    dict(name="mouse slot grid", owner="mouse (TIMER020)", period="125 us at 4 kHz (H)", corrected_by="only the dongle's 0xAA correction frame", tag="V"),
    dict(name="dongle slot grid", owner="dongle (TIMER020)", period="same nominal period", corrected_by="itself: timer cleared at each received ADDRESS", tag="V"),
    dict(name="dongle SOF timer", owner="dongle", period="250 us, captured per SOF", corrected_by="state machine measures the SOF interval (123..127 us valid)", tag="V"),
    dict(name="host microframes", owner="host", period="125 us", corrected_by="the host controller; only observed", tag="V"),
]
LOOPS = [
    dict(id="L1", name="Read lock (patched)", frm="mouse slot grid", to="read timer", what="retimes the read so the sample is read `lead` before the frame build", state="active; lead 92..94 us in the user's profiles"),
    dict(id="L2", name="Idle tracking (patched)", frm="slot grid", to="read timer", what="feed-forward trim for the 1.1..1.3 permille crystal difference while idle", state="on in the profile; README_latency records it as checked in emulation only, not measured on a mouse"),
    dict(id="L3", name="Dongle follows the mouse (stock)", frm="received frame", to="dongle slot grid", what="timer cleared at each ADDRESS, next slot = period - 19 us", state="V in code; sof_servo.md (replaces the 'bounded 19 us step' reading)"),
    dict(id="L4", name="Host-SOF servo (stock at 8 kHz; RXSERVO runs it at 4 kHz; RXFINE adds a default-off 1 us hold inside the band, v4 at 4 and 8 kHz on the USB interrupt's SOF capture)", frm="USB SOF phase + frame-arrival phase", to="mouse slot grid", what="0xAA in the ACK stretches one mouse slot by the byte (only later, never earlier). Band: arrival 0..74 us after a SOF. d 75..94 -> byte 200 - d, landing on d = 75 (mod 125); d 95..124 -> byte 40; no SOF seen -> byte 50",
         state="started only when the link comes up at 8 kHz (code 0x80, V); at other rates only if an 8 kHz link ran before (H). Holds d near 75 when the mouse is slow against the host, saws through 0..40 when fast. RXABSSOF also changes when it fires. How the real loop behaves is U: nothing measured. sof_servo.md"),
]
UNTIED = ["sensor frame <-> read timer", "dongle submit <-> host poll (nothing aligns the submit to the poll)", "L3 -> L4 -> L1 are in series: a grid step from the dongle lands as a phase step for the read lock"]

# ---- latency budget (mean, reference configuration; model, not a measurement of the whole) -------------------------------------------------------
BUDGET = [
    dict(stage="Sensor age", mean=37, lo=0, hi=75, tag="H", node="s_frame", note="free-running read vs a 75 us frame"),
    dict(stage="Read -> frame build (lead)", mean=92, lo=92, hi=92, tag="V", node="m_slot_isr",
         note="the lock holds the read `lead` before the build; the software path's tail must fit inside it (direct path: 46 us mean, 99.6 % under 60 us)"),
    dict(stage="Frame build -> air", mean=10, lo=10, hi=10, tag="V", node="m_radio", note="built 10 us before the boundary"),
    dict(stage="Air + dongle receive", mean=None, lo=None, hi=None, tag="U", node="d_radio", note="air time and ACK handling unmeasured: not in the sum"),
    dict(stage="Dongle processing", mean=20, lo=10, hi=30, tag="H", node="d_consumer", note="ISR + hop + report build (README_latency 10..30 us)"),
    dict(stage="USB poll wait", mean=62, lo=0, hi=125, tag="H", node="host_usb", note="uniform over the 125 us microframe unless the submit is phased to the poll"),
]

# ---- constraints (things that must not be broken) ---------------------------------------------------------------------------------------------
CONSTRAINTS = [
    ("C1", "Wired USB mode stays stock."),
    ("C2", "Dongle thread priorities must not change: the report ring has no locks; it is safe only because both users are cooperative (dongle_flow.md)."),
    ("C3", "Settings that change behaviour default to proven behaviour; diagnostic builds are kept as files but not retested actively."),
    ("C4", "Dongle flashes: backup first, always the pair patched app + patched radio core."),
    ("C5", "Consistency over raw speed: judge a change by its tail and its loss rate before its mean."),
]

# ---- revision candidates ------------------------------------------------------------------------------------------------------------------------
# effort: config (no flash) | byte (one-byte/immediate patch) | hook (new code) | large; status: all 'not started'; every gain is a MODEL estimate unless stated
REVISIONS = [
    dict(id="R1", title="Retune lock-lead for the direct path", nodes=["m_slot_isr", "m_spiend_isr"], effort="config", risk="low",
         status="a setting plus a ready tool (`ko1 e2e sweep --vary lock-lead --repeat 3`); not a work item: the user runs it when they want to",
         why="The lead is the read->build budget and it is the biggest software term (92 us). It was tuned with the thread path (lead 64: 19 % misses, 80: 0.9 %, 96: 0.5 %). "
             "With the direct path the read->callback tail is far shorter (99.6 % in 30..59 us, 0.03 % >= 90 us) and the profiles still use 92..94.",
         gain="each 4 us step of lead is 4 us of mean latency; 92 -> ~72 would be ~20 us if the miss rate stays near 0.1 % (a miss costs one slot, 125 us at 4 kHz, and is a tail event)",
         tag="H", verify="`ko1 e2e sweep --vary lock-lead --repeat 3` (current lead and five lower, whole 4 us steps, ~12 s each, restored afterwards, names the lowest that held); then confirm over several minutes of real use"),
    dict(id="R2", title="Raise the sensor-read interrupts above the level-4..6 ones", nodes=["m_tick_isr", "m_spi", "m_spiend_isr"], effort="hook", risk="medium",
         status="built and checked (ko1 install mouse --irq-level 3); not flashed, not measured",
         why="IRQ 418 (read tick) and 421 (SPI end) sit at the lowest hardware level, 7. A read starts only if the previous transfer's end interrupt has run (spi_burst returns 0 while it is in flight); "
             "two refusals in a row trigger the stop-and-reset recovery. So an IRQ 421 held up for a whole read period costs reads, and interrupts at levels 4..6 (EGU020, IRQ 434, five more whose handlers the static graph cannot see) can run on top of both. "
             "Level 3 is the most urgent level the kernel's irq_lock (BASEPRI 0x60) still masks, so kernel calls from these ISRs stay legal. IRQ 421's priority register is shared with the SPIM interrupt-enable write, so it needs an 8-byte stub in the free tail. "
             "The button interrupt (IRQ 308, H) moves WITH them: all three call send() (the radio queue) and are mutually non-preemptive at level 7 in stock; moving only the read chain would let it interrupt a send() from the button interrupt.",
         gain="static: the contexts that can run on top of the sensor chain drop from 9 to 2 (every level 4/5 interrupt leaves; the radio and slot-timer ISRs, which must stay ahead, remain), "
              "worst-case interference 6953 -> 5290 instructions (-24 %). How often levels 4..6 fire in wireless use is unknown, so expect a small tail effect, not a mean change; "
              "it only lets R1 go lower if the tail measurably shrinks",
         tag="H", verify="A/B on the main build: `ko1 install mouse --irq-level 3` vs plain, then `ko1 e2e compare` (late %, p99, stalls) over several minutes of real use. The LAT build cannot take the stub (4 free tail bytes). "
                         "Shared state (static, global variables only): of the 7 level-4/5 handlers read from the software ISR table (96, 109, 386, 420, 454, EGU020, 434) six share none with the sensor chain; IRQ 434 shares five, "
                         "two read-write ones that are the kernel's interrupt-exit bookkeeping (f0e073844 / f0e072d28, called by all three ISRs, built for nesting) and three read-only. Not covered: state reached through pointers, and timing assumptions inside those handlers."),
    dict(id="R3", title="Arrival phase at the dongle: the servo at 4 kHz (consistency)", nodes=["d_consumer", "d_usbd", "host_usb", "d_sof_timer"], effort="hook", risk="medium",
         status="built (RXSERVO, on by default for testing; RXFINE, fine servo, default off, not in the main build; v1 failed on hardware, v3 held only with the dongle xtal (M 2026-11-05), v4 (4 + 8 kHz, interrupt SOF, xhci_clock_sync.md) held at both rates on hardware 2026-11-07 apart from 1..2 large moves per 10 s in bursts of late SOF interrupts (M); v5..v7 guarded them branch by branch; v8 (2026-11-09) replaces stock's decision with one gated phase estimator, emulation only: out/analysis/sof_sync_research.md); decoded, measured with RXTIMELOG, simulated; NOT A/B-tested on hardware; mouse-side effect unmeasured",
         why="Measured on the user's dongle: free-running at 4 kHz the arrival phase sweeps the whole microframe and the wait from radio end to the host's collect is a mean of 101 us (p99 166). "
             "Stock starts the servo only at 8 kHz; RXSERVO runs it at 4 kHz. The poll lands about 4 us after the SOF hook; the dongle needs about 40 us at the median (tail ~60) from frame end to collectable; "
             "a frame arriving later than about RX phase 85 misses its poll (misses 6 % at 80, 48 % at 85, 94 % at 90). So moving the band later does not help.",
         gain="the COARSE servo (what is built) gives consistency, not mean: the simulation puts the spread of the wait at ~137 -> ~55 us with the mean about unchanged. A FINE servo that holds the arrival phase near RX 60..65 would, from the measured miss curve, give a mean wait of ~60..70 us against 101 free-running with almost no misses: about -30 us of mean (H; small samples; plan/14). The earlier 'up to 50 us' was too high",
         tag="M", verify="README_rxservo.md: `ko1 cfg rxservo off/on` with `ko1 e2e smoke --label ...` three times each, order swapped, then `ko1 e2e compare`. Single runs so far: servo-on late 1.30 % / missed 2.01 % / p99 493 us vs servo-off 0.84 / 1.10 / 363 (inside the noise allowance). "
                         "Open: the mouse-side effect (a grid step is one report with +byte us of read-to-frame wait, about once a second), the dongle stage split (log defect: CC6/CC7 do not exist on TIMER131), poll stability on other ports, small signed moves. The 8 -> 4 kHz link-switch reset is in RXFINE, emulated, active only with the fine servo set; whether a rate change always passes link-up is U. Coarse A/B at 4 kHz, fast motion, 2 runs a side: late 0.94 -> 0.22 %, p99 375 -> 255 us (M). RXFINE v1 did not hold (d 0..74, age median 212: arrival refreshed only for t <= 51, H); v2 takes its own capture, emulation only; `ko1 cfg rxservo fine watch` shows stale_pct, README_rxfine.md"),
    dict(id="R4", title="SOF reference at the interrupt or in hardware", nodes=["d_usb_isr", "d_sof_timer", "d_usbd"], effort="large", risk="medium",
         why="Stock takes the SOF phase in the usbd thread after a queue hop (adds interrupt-to-thread jitter to L4). RXABSSOF captures at ISR entry; USB (level 4) and receive (6) share the core, so ISR entry jitter remains.",
         gain="a cleaner phase reference for R3; size not measured", tag="U",
         verify="check whether the USBHS publishes a SOF event to DPPI (then the capture needs no CPU); compare SOF-capture jitter with the timing log"),
    dict(id="R5", title="Receive vs USB interrupt order on the dongle", nodes=["d_egu_isr", "d_usb_isr"], effort="byte", risk="medium",
         why="USB (level 4) can run on top of the receive ISR (level 6). Swapping delays the SOF capture instead; which matters more depends on R4 and on how long the real SOF path is.",
         gain="removes up to one USB-ISR run from the frame-arrival path; unknown size", tag="U", verify="measure the real SOF-event path length first (toggle pin / DWT), then decide"),
    dict(id="R6", title="Read on the sensor's MOTION pin (hardware chain)", nodes=["s_frame", "m_rdtimer", "m_spi"], effort="large", risk="high",
         why="Reads are free-running against the sensor frame (age 0..75 us, mean ~37 us). MOTION pin -> GPIOTE -> DPPI -> SPIM START would phase the read to the frame and remove IRQ 418 and spi_burst from the path. "
             "Datasheet 7.5.2 demands fixed-interval polling (+-2 %) and two reads per MOTION assertion when Motion Sync is on.",
         gain="up to ~37 us of sensor age plus the CPU start path; large redesign of the lock", tag="H", verify="the read path has no GPIO access (V); the MOTION pin is U, P2.03 the one candidate (H): test it with the existing PINLOG build, then measure the pin timing vs the read tick; out/analysis/sensor_phase.md"),
    dict(id="R7", title="Simplify the servo chain", nodes=["m_slot_timer", "m_rdtimer", "m_ack_isr", "d_radio"], effort="large", risk="medium",
         why="Three loops act in series (dongle follow, host-SOF correction, read lock) plus idle tracking. A grid step lands as a phase step for the read lock. If the 0xAA corrections fire constantly the loops hunt.",
         gain="steadier phase (consistency), not mean latency", tag="U", verify="read `ko1 cfg syncstat` on the SYNC diagnostic build during play: how often 0xAA arrives and how large the steps are"),
    dict(id="R8", title="Audit the hooks in the level-0 slot ISR", nodes=["m_slot_isr"], effort="hook", risk="low",
         why="The patched slot ISR's static worst path grew 2077 -> 2252 instructions (+175, from the lock hooks); level 0 preempts every other path, so its length is added to all of them.",
         gain="removes avoidable preemption time from the sensor chain and the radio; size U", tag="H", verify="radiolog slot-ISR timing; read which hook code can move to the read ISR"),
    dict(id="R9", title="Audit send() protection", nodes=["m_send"], effort="config", risk="low",
         why="send() is entered from five contexts of different priority (slot ISR, read ISR, poll thread, macro thread, radio) and updates the queue state; no basepri section is visible in the function.",
         gain="rare corruption or stalls if unprotected; otherwise none", tag="U", verify="read send() and its callers (asm send); triage the shared-state finding in the symbol file"),
    dict(id="R10", title="Sensor age: frame rate", nodes=["s_frame"], effort="config", risk="low",
         why="Mean age is half a frame: 37 us at 13.3k fps, 25 us at 20k. The fps setting exists.", gain="~12 us at best; may cost power or noise", tag="H",
         verify="`ko1 cfg set fps` and e2e compare; datasheet 7.2 for the mode limits"),
    dict(id="R11", title="Adaptive set point for the lead (optional, careful part of phase alignment)", nodes=["m_slot_isr", "m_rdtimer"], effort="large", risk="high",
         status="design only (plan/archive/14-dynamic-phase.md: phase tracking holds static set points; adapting the set point is a separate decision); do R1 first and let its result decide",
         why="The lead is the one phase with a mean-latency payoff and it is a hand-tuned constant. An AIMD controller in the lock block (a miss raises it by 8 us, N clean reports lower it by 4 us, bounded) would follow the real software tail across surfaces, polling rates and paths. "
             "A servo grid step costs the read lock only one report (the lock re-measures at every motion slot end), so feeding grid steps into the read timer is not worth building.",
         gain="the same as R1 where the optimum is stable; better where it moves. Unknown until R1's sweep shows whether it moves",
         tag="U", verify="prerequisite: a miss signal in the click build (a tick-to-queue timestamp like the LAT build's); the caves are >99 % full across builds (free tail only); the lock once stopped all motion, so the checker model must be extended first"),
]
