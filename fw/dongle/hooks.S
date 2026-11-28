/* hooks.S -- the two places inside Zephyr's USB interrupt (udc_dwc2_isr_handler) where the dongle's modules look, as call sites: every register and the
   flags as the interrupt leaves them, then the two stock instructions the call replaced. */
    .syntax unified
    .thumb
    .section .text.usb_sof_hook, "ax", %progbits
    .global usb_sof_hook
    .thumb_func
usb_sof_hook:                                              @ was: movs r3, #5; ldr r2, [r4, #0x10]
    push {r0, r1, r2, r3, r4, ip, lr}
    mrs r4, apsr
    push {r4}
#ifdef MOD_CHAINSTAT
    bl cs_sof
#endif
#ifdef MOD_SOF
    bl sof_capture
#endif
#ifdef MOD_USBDIRECT
    bl ud_sof                                              @ plan/30: the arm scheduled on the USB clock
#endif
    pop {r4}
    msr apsr_nzcvq, r4
    pop {r0, r1, r2, r3, r4, ip, lr}
    movs r3, #5
    ldr r2, [r4, #0x10]
    bx lr

    .section .text.usb_col_hook, "ax", %progbits
    .global usb_col_hook
    .thumb_func
usb_col_hook:                                              @ was: ldr r3, [r4, #4]; ldr r7, [r3, #0x10]
    push {r0, r1, r2, r3, r4, ip, lr}
    mrs r4, apsr
    push {r4}
    bl cs_col
    pop {r4}
    msr apsr_nzcvq, r4
    pop {r0, r1, r2, r3, r4, ip, lr}
    ldr r3, [r4, #4]
    ldr r7, [r3, #0x10]
    bx lr

    .section .text.arm_hook, "ax", %progbits
    .global arm_hook
    .thumb_func
arm_hook:                                                  @ was: bl dwc2_xfer_next (r1 = the endpoint config)
    push {r0, r1, r2, r3, r4, lr}
    mov r0, r1
    bl cs_arm
    pop {r0, r1, r2, r3, r4, lr}
    b.w S_0x0E0C0CF4

    .section .text.sub_hook, "ax", %progbits
    .global sub_hook
    .thumb_func
sub_hook:                                                  @ the HID write veneer's target: the stamp, then the write with its arguments
    push {r0, r1, r2, r3, r4, lr}
    bl cs_sub
    pop {r0, r1, r2, r3, r4, lr}
    b.w S_0x0E0BFF3C
