# R3 background pack: phasing the dongle's USB submit to the host poll

Compiled by `work/r3_pack.py` from the system model, the FWIR images and the repository notes. Regenerate with `work/fwir_build_all.sh && python3 work/r3_pack.py`. For the agent working on `plan/archive/tasks/AGENT_TASK_usb_submit_phase.md`: this is starting evidence, not a result. Basis tags: V code, M measured, D datasheet, H inferred, U unknown.

## 1. What R3 is and why it is first in line

  R3 Arrival phase at the dongle: the servo at 4 kHz (consistency)  [effort hook, risk medium, evidence M]  stages: d_consumer, d_usbd, host_usb, d_sof_timer
      status: built (RXSERVO, on by default for testing; RXFINE, fine servo, default off, not in the main build; v1 failed on hardware, v3 held only with the dongle xtal (M 2026-11-05), v4 (4 + 8 kHz, interrupt SOF, xhci_clock_sync.md) held at both rates on hardware 2026-11-07 apart from 1..2 large moves per 10 s in bursts of late SOF interrupts (M); v5..v7 guarded them branch by branch; v8 (2026-11-09) replaces stock's decision with one gated phase estimator, emulation only: out/analysis/sof_sync_research.md); decoded, measured with RXTIMELOG, simulated; NOT A/B-tested on hardware; mouse-side effect unmeasured
      why: Measured on the user's dongle: free-running at 4 kHz the arrival phase sweeps the whole microframe and the wait from radio end to the host's collect is a mean of 101 us (p99 166). Stock starts the servo only at 8 kHz; RXSERVO runs it at 4 kHz. The poll lands about 4 us after the SOF hook; the dongle needs about 40 us at the median (tail ~60) from frame end to collectable; a frame arriving later than about RX phase 85 misses its poll (misses 6 % at 80, 48 % at 85, 94 % at 90). So moving the band later does not help.
      gain: the COARSE servo (what is built) gives consistency, not mean: the simulation puts the spread of the wait at ~137 -> ~55 us with the mean about unchanged. A FINE servo that holds the arrival phase near RX 60..65 would, from the measured miss curve, give a mean wait of ~60..70 us against 101 free-running with almost no misses: about -30 us of mean (H; small samples; plan/14). The earlier 'up to 50 us' was too high
      verify: README_rxservo.md: `ko1 cfg rxservo off/on` with `ko1 e2e smoke --label ...` three times each, order swapped, then `ko1 e2e compare`. Single runs so far: servo-on late 1.30 % / missed 2.01 % / p99 493 us vs servo-off 0.84 / 1.10 / 363 (inside the noise allowance). Open: the mouse-side effect (a grid step is one report with +byte us of read-to-frame wait, about once a second), the dongle stage split (log defect: CC6/CC7 do not exist on TIMER131), poll stability on other ports, small signed moves. The 8 -> 4 kHz link-switch reset is in RXFINE, emulated, active only with the fine servo set; whether a rate change always passes link-up is U. Coarse A/B at 4 kHz, fast motion, 2 runs a side: late 0.94 -> 0.22 %, p99 375 -> 255 us (M). RXFINE v1 did not hold (d 0..74, age median 212: arrival refreshed only for t <= 51, H); v2 takes its own capture, emulation only; `ko1 cfg rxservo fine watch` shows stale_pct, README_rxfine.md

The latency budget it sits in (model, reference configuration; the air time is unmeasured and left out):

```
Latency budget, mean per stage (model; reference configuration; NOT a measurement of the whole chain):
  Sensor age                       37 us  (0..75)  [H] free-running read vs a 75 us frame
  Read -> frame build (lead)       92 us  (92)  [V] the lock holds the read `lead` before the build; the software path's tail must fit inside it (direct path: 46 us mean, 99.6 % under 60 us)
  Frame build -> air               10 us  (10)  [V] built 10 us before the boundary
  Air + dongle receive           ?            [U] air time and ACK handling unmeasured: not in the sum
  Dongle processing                20 us  (10..30)  [H] ISR + hop + report build (README_latency 10..30 us)
  USB poll wait                    62 us  (0..125)  [H] uniform over the 125 us microframe unless the submit is phased to the poll
  sum of the known stages         221 us  + unknown: Air + dongle receive
  Absolute end-to-end latency is not measured anywhere; ko1 e2e measures regularity. Only the lead (V) and the read-callback tail (M) are measured here.
```

## 2. The clocks and the loops that touch this stage

```
Clocks (who owns time) and the loops that tie them:
  sensor frame       owner sensor             period 75 us at 13.3k fps               corrected by: nothing (free-running)  [H]
  read timer         owner mouse crystal      period report period (250 us at 4 kHz)  corrected by: patched lock + idle tracking against the slot capture  [V]
  mouse slot grid    owner mouse (TIMER020)   period 125 us at 4 kHz (H)              corrected by: only the dongle's 0xAA correction frame  [V]
  dongle slot grid   owner dongle (TIMER020)  period same nominal period              corrected by: itself: timer cleared at each received ADDRESS  [V]
  dongle SOF timer   owner dongle             period 250 us, captured per SOF         corrected by: state machine measures the SOF interval (123..127 us valid)  [V]
  host microframes   owner host               period 125 us                           corrected by: the host controller; only observed  [V]
  L1 Read lock (patched): mouse slot grid -> read timer: retimes the read so the sample is read `lead` before the frame build. State: active; lead 92..94 us in the user's profiles
  L2 Idle tracking (patched): slot grid -> read timer: feed-forward trim for the 1.1..1.3 permille crystal difference while idle. State: on in the profile; README_latency records it as checked in emulation only, not measured on a mouse
  L3 Dongle follows the mouse (stock): received frame -> dongle slot grid: timer cleared at each ADDRESS, next slot = period - 19 us. State: V in code; sof_servo.md (replaces the 'bounded 19 us step' reading)
  L4 Host-SOF servo (stock at 8 kHz; RXSERVO runs it at 4 kHz; RXFINE adds a default-off 1 us hold inside the band, v4 at 4 and 8 kHz on the USB interrupt's SOF capture): USB SOF phase + frame-arrival phase -> mouse slot grid: 0xAA in the ACK stretches one mouse slot by the byte (only later, never earlier). Band: arrival 0..74 us after a SOF. d 75..94 -> byte 200 - d, landing on d = 75 (mod 125); d 95..124 -> byte 40; no SOF seen -> byte 50. State: started only when the link comes up at 8 kHz (code 0x80, V); at other rates only if an 8 kHz link ran before (H). Holds d near 75 when the mouse is slow against the host, saws through 0..40 when fast. RXABSSOF also changes when it fires. How the real loop behaves is U: nothing measured. sof_servo.md
  untied / caution: sensor frame <-> read timer
  untied / caution: dongle submit <-> host poll (nothing aligns the submit to the poll)
  untied / caution: L3 -> L4 -> L1 are in series: a grid step from the dongle lands as a phase step for the read lock
```

```
L3 Dongle follows the mouse (stock)
  received frame -> dongle slot grid: timer cleared at each ADDRESS, next slot = period - 19 us
  state: V in code; sof_servo.md (replaces the 'bounded 19 us step' reading)

L4 Host-SOF servo (stock at 8 kHz; RXSERVO runs it at 4 kHz; RXFINE adds a default-off 1 us hold inside the band, v4 at 4 and 8 kHz on the USB interrupt's SOF capture)
  USB SOF phase + frame-arrival phase -> mouse slot grid: 0xAA in the ACK stretches one mouse slot by the byte (only later, never earlier). Band: arrival 0..74 us after a SOF. d 75..94 -> byte 200 - d, landing on d = 75 (mod 125); d 95..124 -> byte 40; no SOF seen -> byte 50
  state: started only when the link comes up at 8 kHz (code 0x80, V); at other rates only if an 8 kHz link ran before (H). Holds d near 75 when the mouse is slow against the host, saws through 0..40 when fast. RXABSSOF also changes when it fires. How the real loop behaves is U: nothing measured. sof_servo.md
```

## 3. The stages on the dongle side, with code facts (stock and patched)

```
[d_radio] Dongle radio + timer  (Dongle hardware; hardware peripheral)
  does: Receives the frame; the radio interrupt clears the dongle's slot timer (TIMER020) at EVENTS_ADDRESS and runs the next slot as period - 19 us, so the grid is re-anchored on every frame, not stepped.
  time: re-anchor: timer cleared at the ADDRESS interrupt; next slot end = period - 19 us (ADDRESS comes 17..21 us into a slot on time)  [V] (sof_servo.md)
  flow: <- air_frame (rf); <- d_radio (phase, L3 dongle follows); -> d_egu_isr (irq, EGU -> IRQ 37); -> air_ack (rf, ACK); -> d_radio (phase, L3 dongle follows)
  revisions touching it: R7
```

```
[d_egu_isr] Receive ISR  (Dongle interrupts; interrupt, hw 6, IRQ 37)
  does: EGU020 raises IRQ 37: queue_put of the frame, then tail-calls the dispatcher through rf_cb_table+0x30, which decodes the header and builds {flags, mode, dx, dy}.
  time: dispatch: small (about 360 static instructions)  [V] (fwir static count)
  code: rx_put_isr 23000e6c 28 B 11 instr; worst path app 364 svc 1023 mram 213 loops 1  | patched: 11 instr, app 407 svc 1013 mram 250
  code: rx_dispatcher 23000cd4 372 B 152 instr; worst path app 310 svc 1013 mram 213 loops 1  | patched: 154 instr, app 353 svc 1003 mram 250
  note: Hardware level 6: the USB interrupt (level 4) can run on top of it (static finding, unmeasured).
  flow: <- d_radio (irq, EGU -> IRQ 37); -> d_push (call)
  revisions touching it: R5
```

```
[d_push] push_msg (hop)  (Dongle interrupts; interrupt, hw ?)
  does: Allocates a 0x18-byte message and appends it to the protocol queue 0x23004124: the ONE thread hop on the receive path.
  time: hop: queue + switch to a cooperative thread  [U] (not measured)
  code: push_msg 230007a0 72 B 32 instr; worst path app 194 svc 993 mram 163 loops 1
  flow: <- d_egu_isr (call); -> d_consumer (queue, thread hop)
```

```
[d_consumer] HID consumer  (Dongle threads; thread, prio -13 (cooperative))
  does: ('SPI_Prepare_Thread') loops on k_queue_get; type 2 (motion) builds the report into ring queue 2; submits straight away when USB is idle.
  time: report build + submit: about 10..30 us  [H] (README_latency.md)
  code: hid_msg_consumer 23000998 404 B 166 instr; worst path app 847 svc 4751 mram 565 loops 14
  code: report_builder 23000898 250 B 90 instr; worst path app 227 svc 1196 mram 121 loops 2
  code: ring_put 23000b74 140 B 52 instr; worst path app 49 svc 10 mram 0 loops 0
  note: Cooperative -13: only interrupts preempt it. ring_put masks with basepri; peek/pop take no lock (safe only because both consumers are cooperative: do not change priorities).
  flow: <- d_push (queue, thread hop); -> d_ring (queue, ring_put); -> host_usb (usb, submit if idle)
  revisions touching it: R3
```

```
[d_ring] Report ring (queue 2)  (Dongle threads; shared queue / state)
  does: Array at 0x23005DDC (stride 0x280); ring 2 is the HID report queue shared by the consumer (put/peek) and usbd (pop/peek).
  code: ring_pop 23000c4c 56 B 26 instr; worst path app 24 svc 0 mram 0 loops 0
  code: ring_peek 23000c04 68 B 28 instr; worst path app 26 svc 10 mram 0 loops 0
  note: Shared state without locks: constraint C2.
  flow: <- d_consumer (queue, ring_put); -> d_usbd (queue, pop at IN-complete)
```

```
[d_usb_isr] USB ISR  (Dongle interrupts; interrupt, hw 4, IRQ 134)
  does: USBHS interrupt: for a SOF builds a type-5 event and calls the event callback (usbd_event_carrier = k_msgq_put NO_WAIT); also endpoint-done events.
  time: rate: 8000 SOF/s plus one IN-complete per report  [V] (dongle_flow.md)
  time: worst path: ~2100 application + ~10400 kernel static instructions (all event types)  [V] (fwir static count; real SOF path: U)
  code: usbhs_isr 0e0b8034 1932 B 671 instr; worst path app 2108 svc 10409 mram 2108 loops 42  | patched: 670 instr, app 2116 svc 10409 mram 2116
  code: usbd_event_carrier 0e0b7068 10 B 4 instr; worst path app 29 svc 1017 mram 29 loops 0
  patched: RXABSSOF: a 28-byte hook captures the SOF-sync timer into CC1 (SOFTIMER+0x44) at ISR entry
  note: Hardware level 4, above the receive ISR (6).
  flow: -> d_usbd (queue, events (NO_WAIT))
  revisions touching it: R4, R5
```

```
[d_sof_timer] SOF-sync timer  (Dongle hardware; hardware peripheral)
  does: 0x5F9A3000, 1 us ticks, 250 us period; captured per SOF and when a mouse frame is processed; feeds the host-SOF servo.
  time: capture point (stock): after the usbd thread processes the SOF event, not at the SOF edge  [V] (dongle_flow.md)
  revisions touching it: R3, R4
```

```
[d_usbd] usbd thread  (Dongle threads; thread, prio -8 (cooperative))
  does: k_msgq_get loop over USB events: SOF -> hid_sof_cb (stores the SOF phase; the servo itself runs in the radio interrupt on each frame); IN-complete -> hid_in_complete (ring pop, submit next report). The submit only queues: the dwc2 driver thread arms the endpoint.
  time: SOF-to-capture latency (stock): interrupt-to-thread latency, not measured  [U] (dongle_flow.md)
  code: usbd 0e0b7078 316 B 116 instr; worst path app 1096 svc 6741 mram 1096 loops 21
  code: hid_sof_cb 23001908 174 B 77 instr; worst path app 68 svc 0 mram 0 loops 0  | patched: 76 instr, app 67 svc 0 mram 0
  code: hid_in_complete 23000838 78 B 33 instr; worst path app 110 svc 10 mram 9 loops 3
  code: report_submit 23000c88 66 B 27 instr; worst path app 26 svc 0 mram 3 loops 2
  patched: hid_sof_cb reads the ISR-captured CC1 instead of CC0 (removes the queue hop from the SOF reference)
  note: Cooperative -8: cannot run until the -13 consumer blocks.
  flow: <- d_ring (queue, pop at IN-complete); <- d_usb_isr (queue, events (NO_WAIT)); -> host_usb (usb, submit); -> air_ack (phase, L4 SOF phase -> 0xAA)
  revisions touching it: R3, R4
```

```
[host_usb] USB host poll  (USB and host; host)
  does: High speed, bInterval 1: the host polls every 125 us regardless of the polling rate; a report waits for the next poll.
  time: wait: 0..125 us, mean ~62 us; only moving the frame arrival changes it, holding a report cannot (usb_submit_phase_design.md)  [H] (structure V (lsusb bInterval 1))
  time: report rate: follows the mouse: 1998 Hz at 2000, 3998 Hz at 4000  [M] (e2e smoke)
  flow: <- d_consumer (usb, submit if idle); <- d_usbd (usb, submit); -> host_os (usb)
  revisions touching it: R3
```

## 4. Who can run on top of whom (hardware levels decoded from `irq_connect`, identical code to the mouse's)

```
irq  37  prio 3 flags 0 -> hw 6   handlers rx_put_isr   (set at f0e0b4880)
irq  40  prio -4 flags 0 -> hw 7, prio 0 flags 1 -> hw 0   handlers slot_timer_isr,irq40   (set at f0e0b41c0, f0e0b4584)
irq  44  prio 1 flags 1 -> hw 1   handlers irq44   (set at f0e0b45e8)
irq  96  prio 1 flags 0 -> hw 4   handlers -   (set at f0e0b941c)
irq 105  prio 1 flags 0 -> hw 4   handlers -   (set at f0e0b906c)
irq 109  prio 1 flags 0 -> hw 4   handlers -   (set at f0e0b97e4)
irq 134  prio 1 flags 0 -> hw 4   handlers usbhs_isr   (set at f0e0c082a)
irq 454  prio 1 flags 0 -> hw 4   handlers -   (set at f0e0c220a)
```

Interrupts that can preempt the receive interrupt (IRQ 37, level 6), static upper bounds in instructions, not time:

```
irq134   hw 4           app 2108 + svc 10409  loops 42  [usbhs_isr]
irq44    hw 1           app 500 + svc 30  loops 6  [irq44]
irq40    hw 0 [connect sites disagree: 0/7] app 390 + svc 0  loops 9  [irq40, slot_timer_isr]
```

Threads (Zephyr priority; negative = cooperative: never preempted by another thread, only by interrupts):

```
usbd_app           prio -16  app    23 svc   1017  loops 1
hid_msg_consumer   prio -13  app   847 svc   4751  loops 14
thread_unnamed     prio  -8  app  6167 svc  31809  loops 89
usbd               prio  -8  app  1096 svc   6741  loops 21
rf_rx_recv         prio  -6  app   423 svc    996  loops 10
sysworkq           prio   0  app   173 svc   2450  loops 6
spi_update_long    prio   3  app   578 svc   3254  loops 6
protocol_cmd       prio  10  app   415 svc   3030  loops 10
keep_cpu_alive     prio  14  app    21 svc      0  loops 2
rf_test            prio   ?  app 21284 svc   2048  loops 522
```

## 5. Static call trees of the stages that matter (FWIR `flow`; `call`/`tail` with resolved arguments; braces = the function's own reads / writes)

### rx_put_isr

```
rx_put_isr   {R:rx_frame_buf.b R:rf_cb_table+0x30}
  call queue_put(0x0,_,_,a3)
    call f0e0c3076(_,a1,a2)
  tail rx_dispatcher   {W:@2300835f.b W:@23008360.b W:@2300835e.b R:@23008152.b R:@2300835f.b R:@23008360.b R:@2300835e.b}
    call queue_get(frame{+0x0:sp-0x30,+0x3c:a4},a1,a2,frame{+0x30:a4,+0x34:a5},_,frame{+0x30:a4,+0x34:a5})
      call f0e0bd636(rf_cb_table+0x3c,a1,rf_cb_table+0x3c,a0)
      call f0e0b4d50(0x0)
        ... 1 callees
    call push_msg(0x2,frame{+0x38:a4,+0x3c:a5},0x8)
      call block_alloc(0x18,a1,a2,a3)
        ... 1 callees
      call f0e0c3090(_,0x0,0x12)
      call f0e0c3076(_,a1,0x10) (above)
      call kqueue_append(protocol_queue)
        ... 1 callees
    call f0e0c3076(_,frame{+0x2e:a4,+0x32:a5}) (above)
    call f230007ec
      call block_alloc(0x18,a1,a2,a3) (above)
      call f0e0c3090(_,0x0,0x12) (above)
      call f0e0c3076(_,a1,0x10) (above)
      call kqueue_append(protocol_queue) (above)
    call f0e0b22fc(@23008361)
      tail f0e0c3076(cfg_buffer,a0,a1,a3,a4,a5) (above)
    call f0e0c3090(@23008361,0x0) (above)
```

### usbhs_isr

```
usbhs_isr   {W:[[a0+0x4]+0x10]+0x58 W:USBHS+0x100 W:[[a0+0x10]+0xac]+0x36a.b W:[[a0+0x4]+0x10]+0x14 W:[[a0+0x10]+0xac]+0x338.h W:[[a0+0x10]+0xac]+0x33a.h R:a0+0x4 R:[a0+0x4]+0x10 R:a0+0x10 R:[a0+0x10]+0xac R:[[a0+0x10]+0xac]+0x36a.b R:[[a0+0x4]+0x10]+0x58 ...}
  call f0e0c0998(_,0x80)
    tail f0e0c3014(a0,a1,a2,a3,a4,a5)
      tail f0e0bcf54(a0,a1,a1,a3,a4,a5)   {W:a0+0x8 R:a0+0x8}
        ... 3 callees
  call f0e0c0998(_,0x40) (above)
  icall [[a0+0x10]+0x98](a0,frame{+0x4:0x0,+0x8:a0,+0x34:a4,+0x38:a5})
  call f0e0c08e2(a0,_,_,0x1000)   {W:[[a0+0x4]+0x10]+0x814 W:[[a0+0x4]+0x10]+0x810 W:[[a0+0x4]+0x10]+0x18 W:[[a0+0x4]+0x10]+0x800 W:[[a0+0x10]+0xac]+0x36a.b R:a0+0x4 R:[a0+0x4]+0x10 R:a0+0x10 R:[a0+0x10]+0xac R:[[a0+0x10]+0xac]+0x36d.b R:[[a0+0x4]+0x10]+0x18 ...}
    call f0e0c08ce   {R:a0+0x10}
  call f0e0c0840(_,0x20)
    tail f0e0bcf54(a0,0x0,a1,a3,a4,a5) (above)
  call f0e0c0998(_,0x1) (above)
  call f0e0c0120(a0,0x4,0x0)   {R:a0+0x10 R:[a0+0x10]+0x98}
    icall [[a0+0x10]+0x98](a0,frame{+0x4:a2,+0x8:a0,+0x14:a4,+0x18:a5},a2)
  call f0e0c0044(a0,0x0,_,@80000000)   {R:a0+0x10}
  call f0e0c0120(a0,0x2,0x0) (above)
  call f0e0c0044(a0,0x1,_,0x800) (above)
  call f0e0c0120(a0,0x3,0x0) (above)
  call f0e0c0998(_,0x20) (above)
  call f0e0c0072(a0)   {R:a0+0x10}
  call f0e0c00f8   {R:a0}
    tail f0e0c29a6(_,0x0,a2,a3,a4,a5)   {R:a0 R:a0+0x4}
      call f0e0c3064(a0,a1)   {R:a0-0x4}
        ... 1 callees
  call f0e0c0120(a0,0x7,-0x69) (above)
  call f0e0c0998 (above)
  call f0e0c08b8   {W:[a0+0x10]+0x10 R:a0+0x10 R:[a0+0x10]+0x10}
  call f0e0c00c2
    tail k_queue_get(a0,a1,0x0,0x0,a4,a5)   {W:a0 W:a0+0x4 R:a0 R:[a0] R:a0+0x4 R:@23007fd4 R:[@23007fd4]+0x10}
      call f0e0c29a6(_,0x1) (above)
      call k_pend(_,_,_,a3,a2,a3)   {W:@23007ff4 R:@23007fd4}
        ... 3 callees
  call f0e0c0138(a0,_,0x0)   {R:a0+0x10 R:[a0+0x10]+0x98}
    call f0e0c002c(_,a1,a2,a0)
    icall [[a0+0x10]+0x98](_,frame{+0x14:a4,+0x18:a5})
  call dwc2_xfer_next(a0)   {W:[[a0+0x10]+0xac]+0x36b.b R:a0+0x10 R:[a0+0x10]+0xac R:a1+0x18.b R:[[a0+0x10]+0xac]+0x36b.b}
    call f0e0c00f8(a1,a1,a2) (above)
    call f0e0b78f8(a0,_,a1)   {R:a2+0x18.b R:a0+0x4 R:[a0+0x4]+0x10 R:a0+0x10 R:a2+0x1a.h R:[a0+0x10]+0xac ...}
      call f0e0c08ce(_,_,_,a0) (above)
      call f0e0bedd6   {R:a0+0x4.h R:a0+0x6.h R:a0+0x8 R:a0}
      tail f0e0c0840(_,_,_,_,a4,a5) (above)
    tail f0e0c008c(a1,0x1,_,_,a4,a5)   {W:a0+0x14.b R:a0+0x14.b}
    call f0e0c06fa(a0)   {R:a0+0x10 R:[a0+0x10]+0xa4}
    call f0e0b768c(a0,a1)   {R:a0+0x4 R:a1+0x19.b R:a1+0x1a.h R:[a0+0x4]+0x10 R:a1+0x18.b R:a0+0x10 ...}
      call f0e0c0840 (above)
    call f0e0c00c2(a1) (above)
    tail f0e0c0138(a0,_,-0x6f,_,a4,a5) (above)
  call f0e0bedc6   {W:a0+0x4.h W:a0 R:a0+0x4.h R:a0}
  call f0e0c09d4
  call f0e0c0998(_,_,_,0x1) (above)
  call f0e0c0998(_,0x8) (above)
  call f0e0b768c(a0) (above)
  call f0e0bedd6 (above)
  call f0e0bed7e   {W:a0+0x4.h R:a0+0x4.h R:a0}
  call f0e0beda2   {W:a0+0x4.h R:a0+0x4.h R:a0}
    tail f0e0bed42(a1,_,_,a0,a4,a5)   {W:a1.b W:a1+0x2.b W:a1+0x1.b W:a1+0x3.b}
  call f0e0c0998(_,0x4) (above)
  call f0e0c0874   {W:[a0+0x10]+0x900 R:a0+0x10 R:[a0+0x10]+0x900}
  call f0e0bedb8   {W:a0+0x4.h R:a0+0x4.h R:a0}
  call f0e0b78f8(a0) (above)
  call f0e0c08ce (above)
  call f0e0c0072(a0,_,@80048000) (above)
  call f0e0c1124(a0,_,0x0,0x0)   {W:[[a0+0x10]+0xac]+0x342.h W:[[a0+0x10]+0xac]+0x33c.h W:[[a0+0x10]+0xac]+0x33e.h R:a0+0x10 R:a0+0x4 R:a1+0x18.b R:[a0+0x10]+0xac R:[a0+0x4]+0x10 R:[[a0+0x10]+0xac]+0x36a.b ...}
    call f0e0c08ce (above)
    call f0e0c0998 (above)
    tail f0e0c008c(a1,0x0,_,_,a4,a5) (above)
    call k_event_wait_all(_,_,_,0x0,0x0,0x0)
      tail k_event_wait(a0,a1,_,a3,a4,a5)   {W:a0+0x8 R:a0+0x8}
        ... 2 callees
    call k_event_wait_all(_,_,0x0,a3,0xc35,0x0) (above)
  call f0e0c0998(_,0x10000) (above)
```

### hid_sof_cb

```
hid_sof_cb   {W:SOFTIMER+0x40 W:sof_prev.b W:sof_cur.b W:@23008004.h W:SOFTIMER+0xc W:sof_state.b R:@230083c5.b R:sof_state.b R:sof_cur.b R:SOFTIMER+0x540 R:@230083c4.b R:@23008004.h ...}
```

### hid_in_complete

```
hid_in_complete   {W:@230080b4.b R:@2300803b R:@2300803f R:@23005dc8.b}
  call ring_pop(0x2,a1,a2,a3)
  call ring_peek(0x2,@23008037)   {W:a1.b}
    call f0e0c3076
  call f0e0bd50e(hid_busy)
  call report_submit(@23005dc8,0x8)   {R:hid_dev_state}
    call f0e0bff3c(_,_,a0,hid_dev_state)   {R:a0+0x8 R:[a0+0x8]+0x4}
      itail [[a0+0x8]+0x4](a0,a1,a2,_,a4,a5)
```

### report_submit

```
report_submit   {R:hid_dev_state}
  call f0e0bff3c(_,_,a0,hid_dev_state)   {R:a0+0x8 R:[a0+0x8]+0x4}
    itail [[a0+0x8]+0x4](a0,a1,a2,_,a4,a5)
```

## 6. The stock host-SOF servo: the code to decode (deliverable A)

`sync_map.md` places the servo at flash `0xe0c5b88..0xe0c5f06` (alias of the RAM-resident block, run address `0x23001e6c..0x230021ea`; RAM = flash + `0x14F3C2E4`). Below: every function that overlaps that range, as an annotated listing (each line shows the effect FWIR resolved: constants, named variables, peripheral registers). The task is to turn this into a reference model and prove it against the code in emulation.

### radio_isr `0x230019d8` (0x814 bytes, whole function; listing limited to the servo range plus 0x40 either side)

```
23001e28:  ; cond -> 23001e6c 23001e48
  23001e2c  ldr      r1, [pc, #0x1ac]                  
  23001e2e  adds     r2, #1                            
  23001e30  sub.w    r0, r1, #0x40                     
  23001e34  bl       #0x23002630                        ; call f0e0c3076(@23006f21,@23006f61,_,RADIO+0x0)
  23001e38  movs     r2, #0                            
  23001e3a  ldr      r3, [pc, #0x1d0]                  
  23001e3c  ldr      r6, [pc, #0x1d0]                  
  23001e3e  strb     r2, [r3]                           ; w @23008418.b=0x0
  23001e40  ldr      r3, [pc, #0x1bc]                  
  23001e42  ldrb     r3, [r3]                           ; r sof_state.b
  23001e44  cmp      r3, #3                            
  23001e46  bne      #0x23001e6c                       
23001e48:  ; cond -> 23001e6c 23001e4a
  23001e48  cbnz     r5, #0x23001e6c                   
23001e4a:  ; cond -> 2300215a 23001e54
  23001e4a  ldr      r1, [pc, #0x1c8]                  
  23001e4c  ldrb     r0, [r1]                           ; r servo_pending.b
  23001e4e  cmp      r0, #0                            
  23001e50  beq.w    #0x2300215a                       
23001e54:  ; cond -> 2300215a 23001e66
  23001e54  ldrb     r3, [r6]                           ; r seq_down.b
  23001e56  ldrb.w   r2, [r4, #0x10a]                   ; r @23006f22.b
  23001e5a  adds     r3, #1                            
  23001e5c  eor.w    r3, r3, r2, lsr #1                
  23001e60  lsls     r7, r3, #0x1f                     
  23001e62  bmi.w    #0x2300215a                       
23001e66:  ; fall -> 23001e6c
  23001e66  ldr      r3, [pc, #0x1b0]                  
  23001e68  strb     r5, [r1]                           ; w servo_pending.b=0x0
  23001e6a  strb     r5, [r3]                           ; w servo_hits.b=0x0
23001e6c:  ; cond -> 23001eb0 23001ea4
  23001e6c  ldr.w    r8, [pc, #0x1ac]                  
  23001e70  ldr      r0, [pc, #0x168]                  
  23001e72  bl       #0x230015c4                        ; call ack_payload_build(@23006f61)
  23001e76  ldrb.w   r3, [r8]                           ; r seq_up.b
  23001e7a  ldrb.w   r1, [r4, #0x10a]                   ; r @23006f22.b
  23001e7e  eor.w    r2, r1, r3                        
  23001e82  lsls     r0, r2, #0x1f                     
  23001e84  itt      pl                                
  23001e86  eor      r3, r3, #1                        
  23001e8a  strb.w   r3, [r8]                           ; w seq_up.b
  23001e8e  ldrb     r3, [r6]                           ; r seq_down.b
  23001e90  it       pl                                
  23001e92  movs     r7, #1                            
  23001e94  add.w    r2, r3, #1                        
  23001e98  eor.w    r2, r2, r1, lsr #1                
  23001e9c  it       mi                                
  23001e9e  movs     r7, #0                            
  23001ea0  lsls     r2, r2, #0x1f                     
  23001ea2  bmi      #0x23001eb0                       
23001ea4:  ; fall -> 23001eb0
  23001ea4  eor      r3, r3, #1                        
  23001ea8  movs     r0, #1                            
  23001eaa  strb     r3, [r6]                           ; w seq_down.b
  23001eac  bl       #0x2300257c                        ; call f2300257c(0x1)
23001eb0:  ; cond -> 23001ec6 23001eb2
  23001eb0  cbnz     r5, #0x23001ec6                   
23001eb2:  ; fall -> 23001ec6
  23001eb2  ldrb     r2, [r6]                           ; r seq_down.b
  23001eb4  ldrb.w   r3, [r8]                           ; r seq_up.b
  23001eb8  orr.w    r3, r3, r2, lsl #1                
  23001ebc  strb.w   r3, [r4, #0x14a]                   ; w @23006f62.b
  23001ec0  movs     r3, #4                            
  23001ec2  strb.w   r3, [r4, #0x189]                   ; w @23006fa1.b=0x4
23001ec6:  ; cond -> 23001f0c 23001ed6
  23001ec6  ldrb.w   r3, [r4, #0x10a]                   ; r @23006f22.b
  23001eca  ldr      r2, [pc, #0x114]                  
  23001ecc  lsrs     r3, r3, #2                        
  23001ece  str      r3, [r2]                           ; w @23006fa8
  23001ed0  ldrb.w   r3, [r4, #0x10b]                   ; r @23006f23.b
  23001ed4  cbz      r7, #0x23001f0c                   
23001ed6:  ; cond -> 23001f02 23001ede
  23001ed6  adds     r3, #0x58                         
  23001ed8  uxtb     r3, r3                            
  23001eda  cmp      r3, #1                            
  23001edc  bls      #0x23001f02                       
23001ede:  ; cond -> 23001f02 23001ee6
  23001ede  movs     r0, #0                            
  23001ee0  bl       #0x230025ec                        ; call f230025ec(0x0,_,@23006fa8)
  23001ee4  cbnz     r0, #0x23001f02                   
23001ee6:  ; cond -> 23001f02 23001eee
  23001ee6  ldrb.w   r2, [r4, #0x109]                   ; r @23006f21.b
  23001eea  cmp      r2, #2                            
  23001eec  bls      #0x23001f02                       
23001eee:  ; fall -> 23001f02
  23001eee  ldr      r0, [pc, #0x130]                  
  23001ef0  subs     r2, #1                            
  23001ef2  uxtb     r2, r2                            
  23001ef4  strb     r2, [r0], #1                       ; w rx_frame_buf.b
  23001ef8  ldr      r1, [pc, #0x128]                  
  23001efa  bl       #0x23002630                        ; call f0e0c3076(_,@23006f23)
  23001efe  bl       #0x23000fec                        ; call egu_trigger
23001f02:  ; cond -> 23001f0c 23001f08
  23001f02  ldr      r3, [pc, #0x124]                  
  23001f04  ldrb     r3, [r3]                           ; r @230083cc.b
  23001f06  cbnz     r3, #0x23001f0c                   
23001f08:  ; fall -> 23001f0c
  23001f08  ldr      r2, [pc, #0x120]                  
  23001f0a  strh     r3, [r2]                           ; w @23008012.h=0x0
23001f0c:  ; cond -> 23001f20 23001f14
  23001f0c  ldrb.w   r3, [r4, #0x10b]                   ; r @23006f23.b
  23001f10  cmp      r3, #0xa9                         
  23001f12  bne      #0x23001f20                       
23001f14:  ; fall -> 23001f20
  23001f14  ldr      r3, [pc, #0x110]                  
  23001f16  ldrb     r2, [r3]                           ; r @230083cc.b
  23001f18  cmp      r2, #1                            
  23001f1a  itt      ne                                
  23001f1c  movs     r2, #1                            
  23001f1e  strb     r2, [r3]                           ; w @230083cc.b=0x1
23001f20:  ; cond -> 23001f50 23001f24
  23001f20  ldrb     r5, [r4, #4]                       ; r rf_cb_table+0x40.b
  23001f22  cbnz     r5, #0x23001f50                   
23001f24:  ; cond -> 23001f50 23001f4c
  23001f24  movs     r6, #1                            
  23001f26  mov      r1, r5                            
  23001f28  ldr      r0, [pc, #0x104]                  
  23001f2a  strb     r6, [r4, #4]                       ; w rf_cb_table+0x40.b=0x1
  23001f2c  bl       #0x23001088                        ; call f23001088(@23006dc0,0x0)
  23001f30  bl       #0x23002628                        ; call f0e0bd670
  23001f34  mov      r1, r6                            
  23001f36  ldr      r0, [pc, #0xfc]                   
  23001f38  bl       #0x23002628                        ; call f0e0bd670(@23006dc4,0x1)
  23001f3c  mov      r1, r5                            
  23001f3e  ldr      r0, [pc, #0xf8]                   
  23001f40  bl       #0x23002628                        ; call f0e0bd670(@23006dd4,0x0)
  23001f44  ldr      r3, [pc, #0xf4]                   
  23001f46  ldrb     r3, [r3]                           ; r rate_code.b
  23001f48  cmp      r3, #0x80                         
  23001f4a  bne      #0x23001f50                       
23001f4c:  ; fall -> 23001f50
  23001f4c  bl       #0x23002610                        ; call sof_sm_start
23001f50:  ; cond -> 23001bf0 23001f58
  23001f50  ldrb     r3, [r4, #8]                       ; r rf_cb_table+0x44.b
  23001f52  cmp      r3, #0                            
  23001f54  beq.w    #0x23001bf0                       
23001f58:  ; tail -> 0e0bd670
  23001f58  movs     r5, #0                            
  23001f5a  ldr      r2, [pc, #0x64]                   
  23001f5c  ldr      r3, [pc, #0x6c]                   
  23001f5e  ldr      r2, [r2]                           ; r @23008410
  23001f60  movs     r1, #1                            
  23001f62  str      r2, [r3, #0xc]                     ; w rf_cb_table+0xc
  23001f64  ldr      r2, [pc, #0xd8]                   
  23001f66  ldr      r0, [pc, #0xdc]                   
  23001f68  ldrh     r2, [r2]                           ; r @23008014.h
  23001f6a  strb     r5, [r4, #8]                       ; w rf_cb_table+0x44.b=0x0
  23001f6c  strh     r2, [r3, #6]                       ; w rf_cb_table+0x6.h
  23001f6e  ldr      r2, [pc, #0xd8]                   
  23001f70  ldrb     r2, [r2]                           ; r @23008420.b
  23001f72  strb     r2, [r3, #0xb]                     ; w rf_cb_table+0xb.b
  23001f74  bl       #0x230015a4                        ; call f230015a4(@23006db8,0x1,_,rf_cb_table)
  23001f78  bl       #0x23002628                        ; call f0e0bd670
  23001f7c  mov      r1, r5                            
  23001f7e  ldr      r0, [pc, #0xcc]                   
  23001f80  add      sp, #8                            
  23001f82  pop.w    {r4, r5, r6, r7, r8, lr}          
  23001f86  b.w      #0x23002628                        ; tail f0e0bd670(@23006dc8,0x0,_,_,a4,a5)
23001f8a:  ; fall -> 23001f90
  23001f8a  ldrh     r3, [r2]                           ; r slot_period.h
  23001f8c  uxth     r3, r3                            
  23001f8e  subs     r3, #0x13                         
23001f90:  ; jmp -> 23001e08
  23001f90  ldr      r2, [pc, #0x58]                   
  23001f92  str.w    r3, [r2, #0x54c]                   ; w TIMER020+0x54c
  23001f96  ldr.w    r3, [r2, #0x54c]                   ; r TIMER020+0x54c
  23001f9a  subs     r3, #0x14                         
  23001f9c  str.w    r3, [r2, #0x548]                   ; w TIMER020+0x548
  23001fa0  b        #0x23001e08                       
23001fa2:  ; cond -> 23002050 23001fac
  23001fa2  ldrh     r1, [r2]                           ; r slot_period.h
  23001fa4  uxth     r1, r1                            
  23001fa6  subs     r1, #0x50                         
  23001fa8  cmp      r3, r1                            
  23001faa  bge      #0x23002050                       
23001fac:  ; cond -> 23001e08 23001fb6
  23001fac  ldrb.w   r3, [sp, #7]                      
  23001fb0  cmp      r3, #0                            
  23001fb2  beq.w    #0x23001e08                       
23001fb6:  ; jmp -> 23001f90
  23001fb6  ldrh     r3, [r2]                           ; r slot_period.h
  23001fb8  uxth     r3, r3                            
  23001fba  subs     r3, r3, r0                        
  23001fbc  b        #0x23001f90                       
23002050:  ; cond -> 23001e08 2300205c
  23002050  ldrh     r1, [r2]                           ; r slot_period.h
  23002052  uxth     r1, r1                            
  23002054  subs     r1, #0x50                         
  23002056  cmp      r3, r1                            
  23002058  blt.w    #0x23001e08                       
2300205c:  ; cond -> 2300208c 2300205e
  2300205c  cbz      r5, #0x2300208c                   
2300205e:  ; cond -> 230020ce 23002080
  2300205e  ldrh     r1, [r2]                           ; r slot_period.h
  23002060  ldrh     r2, [r2]                           ; r slot_period.h
  23002062  uxth     r1, r1                            
  23002064  subs     r3, r1, r3                        
  23002066  uxtah    r2, r3, r2                        
  2300206a  ldr      r3, [pc, #0x180]                  
  2300206c  str.w    r2, [r3, #0x54c]                   ; w TIMER020+0x54c
  23002070  ldr.w    r2, [r3, #0x54c]                   ; r TIMER020+0x54c
  23002074  subs     r2, #0x14                         
  23002076  str.w    r2, [r3, #0x548]                   ; w TIMER020+0x548
  2300207a  ldrb.w   r3, [sp, #7]                      
  2300207e  cbz      r3, #0x230020ce                   
23002080:  ; cond -> 23001bf0 2300208a
  23002080  ldrb.w   r3, [sp, #7]                      
  23002084  cmp      r3, #0                            
  23002086  beq.w    #0x23001bf0                       
2300208a:  ; jmp -> 23001e22
  2300208a  b        #0x23001e22                       
2300208c:  ; cond -> 230020bc 23002092
  2300208c  ldr      r3, [pc, #0x160]                  
  2300208e  ldrb     r3, [r3]                           ; r link_latch.b
  23002090  cbz      r3, #0x230020bc                   
23002092:  ; cond -> 230020ce 23002098
  23002092  ldrb.w   r3, [sp, #7]                      
  23002096  cbz      r3, #0x230020ce                   
23002098:  ; cond -> 23001bf0 230020a2
  23002098  ldrb.w   r3, [sp, #7]                      
  2300209c  cmp      r3, #0                            
  2300209e  beq.w    #0x23001bf0                       
230020a2:  ; jmp -> 23001e28
  230020a2  ldr      r3, [pc, #0x150]                  
  230020a4  ldr.w    r2, [r3, #0x400]                   ; r RADIO+0x400
  230020a8  orr      r2, r2, #1                        
  230020ac  str.w    r2, [r3, #0x400]                   ; w RADIO+0x400
  230020b0  ldr      r2, [pc, #0x144]                  
  230020b2  str.w    r2, [r3, #0xed0]                   ; w RADIO+0xed0=@23006f61
  230020b6  movs     r2, #1                            
  230020b8  str      r2, [r3]                           ; w RADIO+0x0=0x1
  230020ba  b        #0x23001e28                       
230020bc:  ; cond -> 230020d0 230020c8
  230020bc  movs     r3, #1                            
  230020be  ldr      r2, [pc, #0x134]                  
  230020c0  str      r3, [r2, #8]                       ; w RADIO+0x8=0x1
  230020c2  ldrb.w   r2, [sp, #7]                      
  230020c6  cbz      r2, #0x230020d0                   
230020c8:  ; jmp -> 23001bf0
  230020c8  ldrb.w   r3, [sp, #7]                      
  230020cc  b        #0x23001bf0                       
230020ce:  ; fall -> 230020d0
  230020ce  movs     r3, #0                            
230020d0:  ; cond -> 230020ea 230020de
  230020d0  ldr      r1, [pc, #0x128]                  
  230020d2  ldr      r0, [pc, #0x12c]                  
  230020d4  ldr      r2, [r1]                           ; r @23006fa8
  230020d6  ldr      r0, [r0]                           ; r @23006fa4
  230020d8  adds     r6, r2, #1                        
  230020da  cmp      r6, r0                            
  230020dc  blo      #0x230020ea                       
230020de:  ; fall -> 230020ea
  230020de  subs     r2, #1                            
  230020e0  str      r2, [r1]                           ; w @23006fa8
  230020e2  ldr      r1, [pc, #0x120]                  
  230020e4  ldrb     r2, [r1]                           ; r @23008418.b
  230020e6  adds     r2, #1                            
  230020e8  strb     r2, [r1]                           ; w @23008418.b
230020ea:  ; cond -> 23001bf0 230020f4
  230020ea  ldrb.w   r2, [sp, #7]                      
  230020ee  cmp      r2, #0                            
  230020f0  beq.w    #0x23001bf0                       
230020f4:  ; cond -> 23001bf0 230020fa
  230020f4  cmp      r3, #0                            
  230020f6  bne.w    #0x23001bf0                       
230020fa:  ; jmp -> 23001e1c
  230020fa  b        #0x23001e1c                       
230020fc:  ; cond -> 2300212a 2300210a
  230020fc  ldr      r0, [pc, #0x108]                  
  230020fe  ldrh     r1, [r0]                           ; r slot_period2.h
  23002100  uxth     r1, r1                            
  23002102  subs     r1, #0x50                         
  23002104  cmp      r3, r1                            
  23002106  ldr      r1, [pc, #0xfc]                   
  23002108  bge      #0x2300212a                       
2300210a:  ; jmp -> 23001e12
  2300210a  ldr      r3, [pc, #0xe0]                   
  2300210c  ldr.w    r0, [r3, #0x54c]                   ; r TIMER020+0x54c
  23002110  ldrh     r2, [r2]                           ; r slot_period.h
  23002112  uxth     r2, r2                            
  23002114  subs     r2, r0, r2                        
  23002116  str.w    r2, [r3, #0x54c]                   ; w TIMER020+0x54c
  2300211a  ldr.w    r2, [r3, #0x54c]                   ; r TIMER020+0x54c
  2300211e  subs     r2, #0x14                         
  23002120  str.w    r2, [r3, #0x548]                   ; w TIMER020+0x548
  23002124  movs     r3, #0                            
  23002126  strb     r3, [r1]                           ; w @23008418.b=0x0
  23002128  b        #0x23001e12                       
2300212a:  ; cond -> 2300214e 2300212c
  2300212a  cbz      r5, #0x2300214e                   
2300212c:  ; jmp -> 23002080
  2300212c  ldrh     r2, [r0]                           ; r slot_period2.h
  2300212e  ldrh     r0, [r0]                           ; r slot_period2.h
  23002130  uxth     r2, r2                            
  23002132  subs     r3, r2, r3                        
  23002134  uxtah    r0, r3, r0                        
  23002138  ldr      r3, [pc, #0xb0]                   
  2300213a  str.w    r0, [r3, #0x54c]                   ; w TIMER020+0x54c
  2300213e  ldr.w    r2, [r3, #0x54c]                   ; r TIMER020+0x54c
  23002142  subs     r2, #0x14                         
  23002144  str.w    r2, [r3, #0x548]                   ; w TIMER020+0x548
  23002148  movs     r3, #0                            
  2300214a  strb     r3, [r1]                           ; w @23008418.b=0x0
  2300214c  b        #0x23002080                       
2300214e:  ; cond -> 23002098 23002158
  2300214e  ldr      r3, [pc, #0xa0]                   
  23002150  strb     r5, [r1]                           ; w @23008418.b=0x0
  23002152  ldrb     r3, [r3]                           ; r link_latch.b
  23002154  cmp      r3, #0                            
  23002156  bne      #0x23002098                       
23002158:  ; jmp -> 230020c8
  23002158  b        #0x230020c8                       
2300215a:  ; cond -> 230021e0 23002162
  2300215a  ldr      r2, [pc, #0xb0]                   
  2300215c  ldrb     r3, [r2]                           ; r sof_cur.b
  2300215e  cmp      r3, #0xff                         
  23002160  beq      #0x230021e0                       
23002162:  ; cond -> 230021b8 2300217e
  23002162  ldr      r7, [pc, #0xac]                   
  23002164  ldrb.w   ip, [r2]                           ; r sof_cur.b
  23002168  ldrb     r3, [r7]                           ; r sof_prev.b
  2300216a  cmp      ip, r3                            
  2300216c  ldrb     r3, [r2]                           ; r sof_cur.b
  2300216e  ldrb     r7, [r7]                           ; r sof_prev.b
  23002170  it       lo                                
  23002172  subs     r3, #6                            
  23002174  subs     r3, r3, r7                        
  23002176  uxtb     r3, r3                            
  23002178  subs     r3, #0x78                         
  2300217a  cmp      r3, #0xa                          
  2300217c  bhi      #0x230021b8                       
2300217e:  ; cond -> 230021b8 23002198
  2300217e  ldr      r3, [pc, #0x94]                   
  23002180  ldrb.w   ip, [r3]                           ; r sof_arrival.b
  23002184  ldrb     r7, [r2]                           ; r sof_cur.b
  23002186  ldrb     r3, [r3]                           ; r sof_arrival.b
  23002188  cmp      ip, r7                            
  2300218a  ldrb     r7, [r2]                           ; r sof_cur.b
  2300218c  it       lo                                
  2300218e  subs     r3, #6                            
  23002190  subs     r3, r3, r7                        
  23002192  uxtb     r3, r3                            
  23002194  cmp      r3, #0x7c                         
  23002196  bhi      #0x230021b8                       
23002198:  ; cond -> 230021be 2300219e
  23002198  cmp      r3, #0x5e                         
  2300219a  ldr      r7, [pc, #0x7c]                   
  2300219c  bls      #0x230021be                       
2300219e:  ; cond -> 230021b8 230021aa
  2300219e  ldrb     r3, [r7]                           ; r servo_hits.b
  230021a0  adds     r3, #1                            
  230021a2  uxtb     r3, r3                            
  230021a4  cmp      r3, #1                            
  230021a6  strb     r3, [r7]                           ; w servo_hits.b
  230021a8  bls      #0x230021b8                       
230021aa:  ; fall -> 230021b0
  230021aa  movs     r0, #0x28                         
  230021ac  ldr      r3, [pc, #0x6c]                   
  230021ae  strb     r0, [r3]                           ; w servo_byte.b=0x28
230021b0:  ; fall -> 230021b2
  230021b0  movs     r3, #1                            
230021b2:  ; fall -> 230021b4
  230021b2  strb     r3, [r1]                           ; w servo_pending.b
230021b4:  ; fall -> 230021b8
  230021b4  movs     r3, #0                            
  230021b6  strb     r3, [r7]                           ; w servo_hits.b=0x0
230021b8:  ; jmp -> 23001e6c
  230021b8  movs     r3, #0xff                         
  230021ba  strb     r3, [r2]                           ; w sof_cur.b=0xff
  230021bc  b        #0x23001e6c                       
230021be:  ; cond -> 230021d8 230021c2
  230021be  cmp      r3, #0x4a                         
  230021c0  bls      #0x230021d8                       
230021c2:  ; cond -> 230021b8 230021ce
  230021c2  ldrb     r0, [r7]                           ; r servo_hits.b
  230021c4  adds     r0, #1                            
  230021c6  uxtb     r0, r0                            
  230021c8  cmp      r0, #1                            
  230021ca  strb     r0, [r7]                           ; w servo_hits.b
  230021cc  bls      #0x230021b8                       
230021ce:  ; jmp -> 230021b0
  230021ce  ldr      r0, [pc, #0x4c]                   
  230021d0  rsb.w    r3, r3, #0xc8                     
  230021d4  strb     r3, [r0]                           ; w servo_byte.b
  230021d6  b        #0x230021b0                       
230021d8:  ; cond -> 230021b4 230021dc
  230021d8  cmp      r0, #0                            
  230021da  beq      #0x230021b4                       
230021dc:  ; jmp -> 230021b2
  230021dc  movs     r3, #0                            
  230021de  b        #0x230021b2                       
230021e0:  ; jmp -> 23001e6c
  230021e0  movs     r2, #0x32                         
  230021e2  ldr      r3, [pc, #0x38]                   
  230021e4  strb     r2, [r3]                           ; w servo_byte.b=0x32
  230021e6  movs     r3, #1                            
  230021e8  strb     r3, [r1]                           ; w servo_pending.b=0x1
  230021ea  b        #0x23001e6c                       
```

## 7. Peripheral registers touched on the USB and SOF path (starting list for deliverable B)

```
P5f99c000+0x354                f0e0ba570 (w)
SCS+0xd04                      f0e0bc248 (r), f0e0bc248 (w)
```

USBHS is reached through a device/context pointer, so most accesses show as `[ptr]+0xNNN`. Offsets already known (`dongle_flow.md`): `+0x808` device status, frame number in bits 8..21 (`V`, `0x0E0B80CE`).
`fwir.py touch 0x808 --ir out/ir/dongle_rad_stock.fwir` lists the readers; check the USBHS register map for a SOF / frame event that can be published to DPPI (`U`).

## 8. What our dongle patch (RXABSSOF) already changes on this path

```
functions: 2 added, 0 removed, 3 changed
+ f0e0c8010 (112 B) ctx isr:rx_put_isr  calls -  writes w @23007ee4.b, w @23007ee6.h, w @23007ee8.h
+ f0e0c8080 (28 B) ctx isr:usbhs_isr  calls -  writes w SOFTIMER+0x44, w SOFTIMER+0x548
~ usbhs_isr size 1938->1938
    - icall [[a0+0x10]+0x98](a0,frame{+0x4:0x0,+0x8:a0,+0x34:a4,+0x38:a5})
    - r [a0+0x10]+0x98
    - r a0+0x10
    + call f0e0c8080(a0,_,_,0x0)
    + icall ?(_,frame{+0x4:0x0,+0x8:a0,+0x34:a4,+0x38:a5})
~ rx_dispatcher size 378->378
    + call f0e0c8010
~ hid_sof_cb size 174->174
    - r SOFTIMER+0x540
    - r sof_cur.b
    - w SOFTIMER+0x40=0x1
    - w sof_cur.b
    + r SOFTIMER+0x544
    + r SOFTIMER+0x548
    + w sof_cur.b=[SOFTIMER+0x544]
    + w sof_prev.b=[SOFTIMER+0x548]
root costs (static upper bounds, app/svc instructions) that changed:
* irq134: app 2108->2116  svc 10409->10409  mram 2108->2116  loops 42->42
* irq37: app 364->407  svc 1023->1013  mram 213->250  loops 1->1
findings new in the patched image:
  + [irq] hid_msg_consumer (prio -13) can be preempted by 6 contexts, upper bound 15939 static instructions in total
  + [irq] irq37 (hw 6) can be preempted by 3 contexts, upper bound 13445 static instructions in total
  + [irq] usbd (prio -8) can be preempted by 7 contexts, upper bound 21537 static instructions in total
  + [flash] usbhs_isr: 2116 of 2116 application instructions on the worst path run from MRAM, not RAM
  + [flash] rx_put_isr: 250 of 407 application instructions on the worst path run from MRAM, not RAM
  + [service] irq37: 13 kernel/utility calls on the worst path, up to 1013 static instructions
  + [indirect] usbhs_isr: 2 resolvable-looking and 1 unknown-target calls on its worst path (counted as zero cost)
findings gone:
  - [irq] hid_msg_consumer (prio -13) can be preempted by 6 contexts, upper bound 15898 static instructions in total
  - [irq] irq37 (hw 6) can be preempted by 3 contexts, upper bound 13437 static instructions in total
  - [irq] usbd (prio -8) can be preempted by 7 contexts, upper bound 21496 static instructions in total
  - [flash] usbhs_isr: 2108 of 2108 application instructions on the worst path run from MRAM, not RAM
  - [flash] rx_put_isr: 213 of 364 application instructions on the worst path run from MRAM, not RAM
  - [service] irq37: 14 kernel/utility calls on the worst path, up to 1023 static instructions
  - [indirect] usbhs_isr: 2 resolvable-looking and 0 unknown-target calls on its worst path (counted as zero cost)
```

## 9. Open questions, in the order they unlock work

1. What steady-state arrival phase (frame arrival after a SOF) does the stock servo hold, and why that band? (deliverable A) `U`
2. Which signal tells the dongle when the host collected a report, and with what latency/jitter? The IN-complete callback runs in `usbd` after a queue hop (`V`); a hardware SOF/poll capture is `U`. (B)
3. How long is the real SOF path in `usbhs_isr`, and how often does it collide with a receive (USB level 4 runs on top of receive level 6)? The static bound covers all event types and says little. `U`
4. How does the host reach the dongle at runtime (counters, log dump)? No channel found yet; `Protocol cmd process Thread` (`0x0E0B2D94`, prio 10) is the candidate. `U` (D)
5. Does a held report ever miss the poll it was timed for, and what does the second interface (several HID interfaces) do to the schedule? `U`

## 10. Glossary

* **SOF** (Start of Frame): the packet the host sends at the start of every USB frame; at high speed once per 125 us microframe (8000 per second). A device that watches it knows the host's microframe boundaries.
* **Poll**: the host asks the IN endpoint for data once per microframe (`bInterval 1`); a report that is ready after the poll waits for the next.
* **Hardware level**: NVIC priority 0 (most urgent) .. 7; equal levels cannot preempt each other; the kernel's irq_lock (BASEPRI 0x60) masks levels >= 3.
* **Cooperative thread**: negative Zephyr priority; once running it keeps the CPU until it blocks; only interrupts preempt it.

## 11. Reproduce

```
work/fwir_build_all.sh
python3 work/r3_pack.py
python3 work/fwir_system.py show R3
python3 work/fwir.py flow usbhs_isr --depth 3 --ir out/ir/dongle_rad_stock.fwir
python3 work/fwir.py asm hid_sof_cb --image official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex --ram-block 0x0E0C44BC:0x230007A0:0x3B48 --symbols work/fwir_symbols_dongle_rad.txt
```
