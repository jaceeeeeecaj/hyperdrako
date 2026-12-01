/* usbdbg.c -- the debug channel answered in the USB interrupt itself (plan/36): peek, "where are you" and reset / bootloader with no thread involved.

   Why: a stock request goes USB interrupt -> the dwc2 driver's thread -> usbd's thread -> HID -> the vendor's protocol thread -> our handler
   (fw/mouse/settings_cmd.c). Any of those stuck, or anything below the USB interrupt's priority spinning, and nothing answers. Here the interrupt
   recognises our request on endpoint 0 and completes the whole control transfer itself.

   The request (wired only: a vendor request to the device, not a HID report, so hidraw cannot send it: work/ko1_usbdbg.py uses usbfs):
     SETUP bmRequestType 0xC0 (vendor, device, IN), bRequest:
       0xD0 peek   wValue = address bits 0..15, wIndex = bits 16..31, wLength = 4 + 4 n (n <= 15):
                   reply word 0 = bit k: word k unreadable (bus error) or refused (outside the windows), then the n words
       0xD1 where  the context the USB interrupt interrupted, and the endpoint state (UD_WHERE_* below), wLength <= 64
       0xD2 reset  reply 'RSET', then a software reset once the reply has gone (UD_RESET_SOFS frames later)
       0xD3 boot   reply 'BOOT', the boot selector's magic (0x2FC0FFFC = 0xA55AA55A, plan/33), then the same reset: the vendor bootloader
     Anything else (other requests, other bRequest values) is stock's, untouched.

   Entry points:
     ud_vec  vector 150 (IRQ 134) in place of _isr_wrapper (0x0E073960): records EXC_RETURN, MSP, PSP (the interrupted context), then goes to
             _isr_wrapper unchanged (it dispatches through the software ISR table by IPSR, so the vector number is preserved).
     ud_isr  wraps udc_dwc2_isr_handler (0x0E075FE4, the table's entry for IRQ 134, r0 = the device): ours first, then stock's.
   With the USB interrupt raised to the highest level a kernel ISR may have (hardware level 3, 0x60: src/mouse_build.py, the priority
   argument at 0x0E08045C), it preempts the sensor reads (level 4) and everything below; only the radio's own two levels (0, 1) and code
   holding interrupts off (irq_lock: BASEPRI 0x60, or PRIMASK) are above it.

   Endpoint 0 in the driver's Buffer DMA mode (Zephyr udc_dwc2.c, ncs-v3.1.0, the version in the image):
   * A SETUP is DMA'd to DOEPDMA0's buffer; XferCompl with StupPktRcvd set says it is there, at DOEPDMA0 - 8 (as stock reads it).
     Ours: those bits are cleared before stock sees them, the reply goes out on EP0 IN (our buffer, DIEPTSIZ0 / DIEPDMA0 / DIEPCTL0
     EPEna|CNAK), EP0 OUT is armed for the status stage with CNAK (as the driver does in the IN data stage). The transfer's later events (the
     SETUP phase done, StsPhseRcvd, the status OUT's XferCompl, EP0 IN's XferCompl) are ours too, until the next SETUP.
   * The driver's thread re-arms EP0 OUT for the next SETUP. With that thread stuck EP0 OUT stays disabled and no SETUP would ever reach the
     interrupt: so at every SOF, an EP0 OUT left disabled for UD_IDLE_SOFS frames (100 ms at high speed; a healthy driver re-arms within a
     control transfer's few ms) is armed here, without CNAK (as the driver arms it for a SETUP: CNAK there can lock the DMA up while the host
     sends a data OUT packet). A stock SETUP landing in our buffer is still read by stock at DOEPDMA0 - 8; the driver drops its own queued
     buffer at every SETUP.
   * Nothing is done while the driver is hibernated (its own flag): the core's registers are not to be touched then.
   Not covered: code that keeps interrupts masked, a hang inside the USB interrupt (ours or stock's), the receiver path (it goes through the
   radio code). */
#include "../motion/m33.h"

#define UD_REQTYPE      0xC0u
#define UD_PEEK         0xD0u
#define UD_WHERE        0xD1u
#define UD_RESET        0xD2u
#define UD_BOOT         0xD3u
#define UD_IDLE_SOFS    800u                               /* SOFs with EP0 OUT disabled before it is armed here (100 ms at high speed) */
#define UD_RESET_SOFS   8u                                 /* SOFs after the reply's IN completed before the reset (1 ms at high speed) */
#define UD_MAGIC        0x31425544u                        /* 'DUB1' */

#define G_INTSTS   0x014u
#define G_INTMSK   0x018u
#define D_STS      0x808u
#define D_AINT     0x818u
#define DIEPCTL0   0x900u
#define DIEPINT0   0x908u
#define DIEPTSIZ0  0x910u
#define DIEPDMA0   0x914u
#define DOEPCTL0   0xB00u
#define DOEPINT0   0xB08u
#define DOEPTSIZ0  0xB10u
#define DOEPDMA0   0xB14u
#define GI_SOF     (1u << 3)
#define GI_IEP     (1u << 18)
#define GI_OEP     (1u << 19)
#define EP_ENA     (1u << 31)
#define EP_DIS     (1u << 30)
#define EP_SNAK    (1u << 27)
#define EP_CNAK    (1u << 26)
#define EP_NAKSTS  (1u << 17)
#define OI_XFER    (1u << 0)
#define OI_SETUP   (1u << 3)
#define OI_STSPH   (1u << 5)
#define OI_STUP    (1u << 15)
#define II_XFER    (1u << 0)
#define II_EPDIS   (1u << 1)
#define BL_WORD    0x2FC0FFFCu
#define BL_MAGIC   0xA55AA55Au
#define KERNEL_CUR 0x2300A830u                             /* _kernel.cpu.current (_kernel 0x2300A828, PendSV's literal; + 8) */

enum { UD_IDLE, UD_CLAIMED };

/* The interrupted context, recorded by ud_vec (EXC_RETURN, MSP, PSP at the USB interrupt's entry). */
__attribute__((used)) volatile u32 ud_entry[3];
static u32 ud_out[16] __attribute__((aligned(4)));         /* EP0 OUT: the SETUPs (up to 3 back to back) and the status stage */
static u32 ud_in[16] __attribute__((aligned(4)));          /* EP0 IN: the reply */
/* State and counters (`where` reports them): */
__attribute__((used)) volatile u32 ud_state, ud_idle, ud_reset, ud_sofs, ud_reqs, ud_arms, ud_last;

/* ud_vec: naked, so nothing is pushed: LR is still EXC_RETURN when _isr_wrapper takes over. r0..r3 are already in the exception frame. */
extern void S_0x0E073960(void);
__attribute__((naked, used)) void ud_vec(void)
{
    __asm__ volatile(
        "mov r0, lr\n"
        "mrs r1, msp\n"
        "mrs r2, psp\n"
        "ldr r3, =ud_entry\n"
        "stm r3, {r0, r1, r2}\n"
        "b.w S_0x0E073960\n"
        ".ltorg\n");
}

static int peek_ok(u32 a)                                  /* the debug peek's windows (fw/mouse/settings_cmd.c): no secure firmware */
{
    return (a >= 0x0E030000u && a < 0x0E200000u) || (a >= 0x20000000u && a < 0x30000000u) ||
           (a >= 0x50000000u && a < 0x60000000u) || (a >= 0xE0000000u && a < 0xE0100000u);
}

static u32 peek_word(u32 a, u32 *err)                      /* a bus error is ignored and reported, not taken (FAULTMASK + CCR.BFHFNMIGN) */
{
    u32 fm, ccr, v;
    if (!peek_ok(a)) { *err = 1; return 0; }
    __asm__ volatile("mrs %0, faultmask\n cpsid f" : "=r"(fm) : : "memory");
    ccr = R32(0xE000ED14u);
    R32(0xE000ED14u) = ccr | (1u << 8);
    R32(0xE000ED28u) = 0xFF00u;
    __asm__ volatile("dsb\n isb" : : : "memory");
    v = R32(a);
    __asm__ volatile("dsb\n isb" : : : "memory");
    *err = (R32(0xE000ED28u) & 0xFF00u) != 0;
    R32(0xE000ED28u) = 0xFF00u;
    R32(0xE000ED14u) = ccr;
    __asm__ volatile("dsb\n isb\n msr faultmask, %0" : : "r"(fm) : "memory");
    return v;
}

static u32 reply_peek(u32 addr, u32 len)
{
    u32 n = (len - 4) / 4, bad = 0;
    if (len < 8) return 0;
    if (n > 15) n = 15;
    addr &= ~3u;
    for (u32 k = 0; k < n; k++) {
        u32 e = 0;
        ud_in[1 + k] = peek_word(addr + 4 * k, &e);
        bad |= e << k;
    }
    ud_in[0] = bad;
    return 4 + 4 * n;
}

/* where: 0 magic 'DUB1'  1 EXC_RETURN  2 the frame's address (MSP or PSP by EXC_RETURN bit 2)  3 PC  4 LR  5 xPSR  6 r0  7 r1
   8 r12 (stacked)  9 MSP  10 PSP  11 BASEPRI (unchanged by the exception entry: the interrupted code's)  12 ICSR  13 _kernel.cpu.current
   14 frame word bad mask (bit k: word k of the frame unreadable)  15 ud_state | ud_reqs << 8 | ud_arms << 20 (low bits each) */
static u32 reply_where(void)
{
    u32 exc = ud_entry[0], msp = ud_entry[1], psp = ud_entry[2], f = (exc & 4u) ? psp : msp, bad = 0, e, bp;
    static const u8 fw[6] = { 6, 5, 7, 0, 1, 4 };          /* the stacked words read: PC, LR, xPSR, r0, r1, r12 */
    ud_in[0] = UD_MAGIC; ud_in[1] = exc; ud_in[2] = f;
    for (u32 k = 0; k < 6; k++) {
        e = 0;
        ud_in[3 + k] = (f & 3u) ? (e = 1, 0u) : peek_word(f + 4u * fw[k], &e);
        bad |= e << k;
    }
    __asm__ volatile("mrs %0, basepri" : "=r"(bp));
    ud_in[9] = msp; ud_in[10] = psp; ud_in[11] = bp; ud_in[12] = R32(0xE000ED04u);
    e = 0; ud_in[13] = peek_word(KERNEL_CUR, &e);
    ud_in[14] = bad;
    ud_in[15] = (ud_state & 0xFFu) | (ud_reqs & 0xFFFu) << 8 | (ud_arms & 0xFFFu) << 20;
    return 64;
}

static void arm_out(u32 b, u32 cnak)                       /* EP0 OUT: up to 3 SETUPs or one 64-byte packet into ud_out */
{
    R32(b + DOEPTSIZ0) = (3u << 29) | (1u << 19) | 64u;
    R32(b + DOEPDMA0) = (u32)(uintptr_t)ud_out;
    R32(b + DOEPCTL0) = (R32(b + DOEPCTL0) & ~EP_DIS) | EP_ENA | cnak;
}

static void send_in(u32 b, u32 n)                          /* EP0 IN: n bytes of ud_in, one packet (n <= 64) */
{
    u32 c = R32(b + DIEPCTL0);
    if (c & EP_ENA) {                                      /* a transfer of the driver's still armed: stop it first (it is obsolete: a new SETUP came) */
        R32(b + DIEPCTL0) = c | EP_SNAK | EP_DIS;
        for (u32 k = 0; k < 2000 && !(R32(b + DIEPINT0) & II_EPDIS); k++) {}
        R32(b + DIEPINT0) = II_EPDIS;
    }
    R32(b + DIEPTSIZ0) = (1u << 19) | n;
    R32(b + DIEPDMA0) = (u32)(uintptr_t)ud_in;
    R32(b + DIEPCTL0) = (R32(b + DIEPCTL0) & ~EP_DIS) | EP_ENA | EP_CNAK;
}

static int setup_ours(u32 w0, u32 w1, u32 b)
{
    u32 type = w0 & 0xFFu, req = (w0 >> 8) & 0xFFu, val = w0 >> 16, idx = w1 & 0xFFFFu, len = w1 >> 16, n;
    if (type != UD_REQTYPE || req < UD_PEEK || req > UD_BOOT) return 0;
    if (len > 64) len = 64;
    if (req == UD_PEEK) n = reply_peek(val | idx << 16, len);
    else if (req == UD_WHERE) n = reply_where();
    else {
        ud_in[0] = req == UD_RESET ? 0x54455352u : 0x544F4F42u;      /* 'RSET' / 'BOOT' */
        n = 4;
        if (req == UD_BOOT) R32(BL_WORD) = BL_MAGIC;
        ud_reset = 0x80000000u | UD_RESET_SOFS;            /* armed: the countdown starts when the reply's IN has completed */
    }
    if (n > len) n = len;
    send_in(b, n);
    arm_out(b, EP_CNAK);                                   /* the status stage (and the next SETUP) */
    ud_reqs++; ud_last = w0;
    return 1;
}

static void sof(u32 b)
{
    ud_sofs++;
    if (ud_reset && !(ud_reset & 0x80000000u) && --ud_reset == 0) {
        __asm__ volatile("dsb" : : : "memory");
        R32(0xE000ED0Cu) = 0x05FA0004u;                    /* AIRCR SYSRESETREQ (as NVIC_SystemReset): a software reset */
        __asm__ volatile("dsb" : : : "memory");
        for (;;) {}
    }
    if (R32(b + DOEPCTL0) & EP_ENA) { ud_idle = 0; return; }
    if (++ud_idle >= UD_IDLE_SOFS && ud_state == UD_IDLE) { /* the driver did not re-arm EP0 OUT: its thread is stuck. Arm it for a SETUP */
        arm_out(b, 0);
        ud_idle = 0; ud_arms++;
    }
}

extern void orig_0e075fe4(const void *dev);

__attribute__((used)) void ud_isr(const void *dev)
{
    u32 cfg = R32((u32)(uintptr_t)dev + 4), dat = R32((u32)(uintptr_t)dev + 0x10), priv = R32(dat + 0xAC);
    if (!(R8(priv + 0x36A) & 0x10)) {                      /* (the driver's `hibernated` bit, as its ISR tests it) */
        u32 b = R32(cfg + 0x10), g = R32(b + G_INTSTS) & R32(b + G_INTMSK), da = R32(b + D_AINT);
        if ((g & GI_OEP) && (da & (1u << 16))) {
            u32 oi = R32(b + DOEPINT0);
            if ((oi & OI_XFER) && (oi & OI_STUP)) {        /* a SETUP: ours, or the end of any claim (a new transfer is the driver's) */
                u32 p = R32(b + DOEPDMA0) - 8u;
                ud_state = UD_IDLE;
                if (!(p & 3u) && p >= 0x23000000u && p + 8u <= 0x23040000u && setup_ours(R32(p), R32(p + 4), b)) {
                    R32(b + DOEPINT0) = OI_XFER | OI_STUP | (oi & (OI_SETUP | OI_STSPH));
                    ud_state = UD_CLAIMED;
                }
            } else if (ud_state == UD_CLAIMED) {           /* the claimed transfer's own events */
                u32 c = oi & (OI_XFER | OI_SETUP | OI_STSPH);
                R32(b + DOEPINT0) = c;
                if (c & OI_STSPH) {                        /* the status stage began: let EP0 IN go (the driver's dwc2_clear_control_in_nak) */
                    u32 ic = R32(b + DIEPCTL0);
                    if (ic & EP_NAKSTS) R32(b + DIEPCTL0) = (ic & ~EP_ENA) | EP_CNAK;
                }
                if (c & OI_XFER) {                         /* the status OUT arrived: done; EP0 OUT armed for the next SETUP */
                    ud_state = UD_IDLE;
                    arm_out(b, 0);
                }
            }
        }
        if ((g & GI_IEP) && (da & 1u) && ud_state == UD_CLAIMED) {
            u32 ii = R32(b + DIEPINT0) & II_XFER;
            if (ii) {
                R32(b + DIEPINT0) = ii;                    /* our reply went: not the driver's completion */
                if (ud_reset & 0x80000000u) ud_reset &= ~0x80000000u;
            }
        }
        if (g & GI_SOF) sof(b);                            /* (stock clears and handles the SOF itself, after us) */
    }
    orig_0e075fe4(dev);
}
