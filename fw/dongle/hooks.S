/* hooks.S -- the place inside Zephyr's USB interrupt (udc_dwc2_isr_handler) where the dongle's modules look, as a call site: every register and the
   flags as the interrupt leaves them, then the two stock instructions the call replaced (chainstat's other hooks went with it, plan/41). */
    .syntax unified
    .thumb
    .section .text.usb_sof_hook, "ax", %progbits
    .global usb_sof_hook
    .thumb_func
usb_sof_hook:                                              @ was: movs r3, #5; ldr r2, [r4, #0x10]
    push {r0, r1, r2, r3, r4, ip, lr}
    mrs r4, apsr
    push {r4}
#ifdef MOD_SOF
    bl sof_capture
#endif
    pop {r4}
    msr apsr_nzcvq, r4
    pop {r0, r1, r2, r3, r4, ip, lr}
    movs r3, #5
    ldr r2, [r4, #0x10]
    bx lr
