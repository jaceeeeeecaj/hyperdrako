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
     ud_vec        vector 150 (IRQ 134) in place of _isr_wrapper (0x0E073960): records EXC_RETURN, MSP, PSP (the interrupted context), then goes
                   to _isr_wrapper unchanged (it dispatches through the software ISR table by IPSR, so the vector number is preserved).
     ud_isr        wraps udc_dwc2_isr_handler (0x0E075FE4, the table's entry for IRQ 134, r0 = the device): our transfer's later events hidden,
                   then stock's handler.
     ud_setup_post the stock ISR's `k_event_post(&priv->drv_evt, SETUP)` (call site 0x0E076502): the SETUP is in priv->setup by then;
                   ours -> answered here and not posted; anything else -> posted as stock does.
   With the USB interrupt raised to the highest level a kernel ISR may have (hardware level 3, 0x60: src/mouse_build.py, the priority
   argument at 0x0E08045C), it preempts the sensor reads (level 4) and everything below; only the radio's own two levels (0, 1) and code
   holding interrupts off (irq_lock: BASEPRI 0x60, or PRIMASK) are above it.

   The vendor's driver runs the core in Completer mode (GAHBCFG.DMAEN 0, read on the mouse 2026-12-01; not Zephyr's default Buffer DMA):
   * EP0 always takes a SETUP: no arming is needed for one. The stock ISR pops it from the RxFIFO (GRXSTSP status SETUP) into priv->setup
     (priv + 0x370), and on DOEPINT0.SETUP posts the SETUP event (bit 2) to its thread; that post is where ours is told apart.
   * Ours: the reply is written to EP0's TxFIFO (DIEPTSIZ0, DIEPCTL0 EPEna|CNAK, then the words at the FIFO window, as the driver's
     dwc2_tx_fifo_write); EP0 OUT is armed with CNAK for the status stage. The transfer's later events are hidden from the driver until the
     next SETUP: the status OUT's RxFIFO entries (OUT data of 0 bytes, transfer done) are popped here, DOEPINT0 XferCompl / StsPhseRcvd and
     DIEPINT0 XferCompl cleared before stock's handler reads them (stock would report "no buffer" errors to usbd for them).
   * Nothing is done while the driver is hibernated (its own flag): the core's registers are not to be touched then.
   Not covered: code that keeps interrupts masked, a hang inside the USB interrupt (ours or stock's), the receiver path (it goes through the
   radio code). */
#include "../motion/m33.h"
#ifdef MOD_TRACE
#include "../motion/trace.h"                               /* (plan/37: the SOFs into the hot-path trace, with their microframe numbers) */
#endif

#define UD_REQTYPE      0xC0u
#define UD_PEEK         0xD0u
#define UD_WHERE        0xD1u
#define UD_RESET        0xD2u
#define UD_BOOT         0xD3u
#define UD_RESET_SOFS   8u                                 /* SOFs after the reply's IN completed before the reset (1 ms at high speed) */
#define UD_MAGIC        0x31425544u                        /* 'DUB1' */

#define G_RXSTSR   0x01Cu
#define G_RXSTSP   0x020u
#define FIFO0      0x1000u                                 /* EP0's FIFO window */
#define G_INTSTS   0x014u
#define G_INTMSK   0x018u
#define D_STS      0x808u
#define D_AINT     0x818u
#define DIEPCTL0   0x900u
#define DIEPINT0   0x908u
#define DIEPTSIZ0  0x910u
#define DOEPCTL0   0xB00u
#define DOEPINT0   0xB08u
#define DOEPTSIZ0  0xB10u
#define GI_SOF     (1u << 3)
#define GI_RXFLVL  (1u << 4)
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
#define PRIV_EVT   0x90u                                   /* priv->drv_evt (the post's r0) */
#define PRIV_SETUP 0x370u                                  /* priv->setup[8] (the stock ISR's RxFIFO SETUP copy) */
#define KERNEL_CUR 0x2300A830u                             /* _kernel.cpu.current (_kernel 0x2300A828, PendSV's literal; + 8) */

enum { UD_IDLE, UD_CLAIMED };

/* The interrupted context, recorded by ud_vec (EXC_RETURN, MSP, PSP at the USB interrupt's entry). */
__attribute__((used)) volatile u32 ud_entry[3];
static u32 ud_in[16] __attribute__((aligned(4)));          /* EP0 IN: the reply */
/* State and counters (`where` reports them): */
__attribute__((used)) volatile u32 ud_state, ud_reset, ud_sofs, ud_reqs, ud_hidden, ud_last, ud_base;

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
   14 frame word bad mask (bit k: word k of the frame unreadable)  15 ud_state | ud_reqs << 8 | ud_hidden << 20 (low bits each) */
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
    ud_in[15] = (ud_state & 0xFFu) | (ud_reqs & 0xFFFu) << 8 | (ud_hidden & 0xFFFu) << 20;
    return 64;
}

static void arm_status_out(u32 b)                         /* EP0 OUT: the status stage's zero-length packet (CNAK, as the driver in a data IN stage) */
{
    R32(b + DOEPTSIZ0) = (3u << 29) | (1u << 19) | 8u;
    R32(b + DOEPCTL0) = (R32(b + DOEPCTL0) & ~EP_DIS) | EP_ENA | EP_CNAK;
}

static void send_in(u32 b, u32 n)                          /* EP0 IN: n bytes of ud_in, one packet (n <= 64), through the TxFIFO */
{
    u32 c = R32(b + DIEPCTL0);
    if (c & EP_ENA) {                                      /* a transfer of the driver's still armed: stop it first (it is obsolete: a new SETUP came) */
        R32(b + DIEPCTL0) = c | EP_SNAK | EP_DIS;
        for (u32 k = 0; k < 2000 && !(R32(b + DIEPINT0) & II_EPDIS); k++) {}
        R32(b + DIEPINT0) = II_EPDIS;
    }
    R32(b + DIEPTSIZ0) = (1u << 19) | n;
    R32(b + DIEPCTL0) = (R32(b + DIEPCTL0) & ~EP_DIS) | EP_ENA | EP_CNAK;
    for (u32 k = 0; k < (n + 3) / 4; k++)
        R32(b + FIFO0) = ud_in[k];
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
    arm_status_out(b);
    ud_reqs++; ud_last = w0;
    return 1;
}

static void sof(void)
{
    ud_sofs++;
    if (ud_reset && !(ud_reset & 0x80000000u) && --ud_reset == 0) {
        __asm__ volatile("dsb" : : : "memory");
        R32(0xE000ED0Cu) = 0x05FA0004u;                    /* AIRCR SYSRESETREQ (as NVIC_SystemReset): a software reset */
        __asm__ volatile("dsb" : : : "memory");
        for (;;) {}
    }
}

extern void orig_0e075fe4(const void *dev);

extern void S_0x0E0805C4(void *evt, u32 bits);              /* k_event_post */

/* In place of the stock ISR's k_event_post(&priv->drv_evt, BIT(DWC2_DRV_EVT_SETUP)): the SETUP is in priv->setup now. */
__attribute__((used)) void ud_setup_post(void *evt, u32 bits)
{
    u32 p = (u32)(uintptr_t)evt - PRIV_EVT + PRIV_SETUP, b = ud_base;
    u32 w0 = R8(p) | R8(p + 1) << 8 | R8(p + 2) << 16 | (u32)R8(p + 3) << 24, w1 = R8(p + 4) | R8(p + 5) << 8 | R8(p + 6) << 16 | (u32)R8(p + 7) << 24;
    ud_state = UD_IDLE;                                    /* (any SETUP ends a claim) */
    if (b && bits == 4u && setup_ours(w0, w1, b)) {
        ud_state = UD_CLAIMED;
        return;
    }
    S_0x0E0805C4(evt, bits);
}

static void hide(u32 b)                                    /* the claimed transfer's later events, before stock's handler sees them */
{
    u32 g = R32(b + G_INTSTS) & R32(b + G_INTMSK), da;
    for (u32 k = 0; k < 4 && (g & GI_RXFLVL); k++) {       /* the status OUT in the RxFIFO: EP0's OUT data (0 bytes) and its "done" */
        u32 st = R32(b + G_RXSTSR), ps = (st >> 17) & 0xFu, ep = st & 0xFu, n = (st >> 4) & 0x7FFu;
        if (ep != 0 || (ps != 2 && ps != 3)) break;        /* (a SETUP or anything else: the driver's) */
        (void)R32(b + G_RXSTSP);
        for (u32 w = 0; w < (n + 3) / 4; w++) (void)R32(b + FIFO0);
        ud_hidden++;
        g = R32(b + G_INTSTS) & R32(b + G_INTMSK);
    }
    da = R32(b + D_AINT);
    if (da & (1u << 16)) {
        u32 c = R32(b + DOEPINT0) & (OI_XFER | OI_STSPH);
        if (c) {
            R32(b + DOEPINT0) = c; ud_hidden++;
            if (c & OI_STSPH) {                            /* the status stage began: let EP0 IN go (the driver's dwc2_clear_control_in_nak) */
                u32 ic = R32(b + DIEPCTL0);
                if (ic & EP_NAKSTS) R32(b + DIEPCTL0) = (ic & ~EP_ENA) | EP_CNAK;
            }
            if (c & OI_XFER) ud_state = UD_IDLE;           /* the status OUT arrived: done */
        }
    }
    if (da & 1u) {
        u32 ii = R32(b + DIEPINT0) & II_XFER;
        if (ii) {
            R32(b + DIEPINT0) = ii; ud_hidden++;           /* our reply went: not the driver's completion */
            if (ud_reset & 0x80000000u) ud_reset &= ~0x80000000u;
        }
    }
}

__attribute__((used)) void ud_isr(const void *dev)
{
    u32 cfg = R32((u32)(uintptr_t)dev + 4), dat = R32((u32)(uintptr_t)dev + 0x10), priv = R32(dat + 0xAC);
    ud_base = 0;
    if (!(R8(priv + 0x36A) & 0x10)) {                      /* (the driver's `hibernated` bit, as its ISR tests it) */
        u32 b = R32(cfg + 0x10);
        ud_base = b;
        if (ud_state == UD_CLAIMED) hide(b);
        if (R32(b + G_INTSTS) & R32(b + G_INTMSK) & GI_SOF) {   /* (stock clears and handles the SOF itself, after us) */
            sof();
#ifdef MOD_TRACE
            u32 fn = (R32(b + 0x808u) >> 8) & 0x3FFFu;     /* DSTS.SOFFN: the host's microframe number, the same the dongle sees */
            if (!(fn & 7)) TR(TR_USOF, fn);                /* (once a frame: enough to fit the grid, light on the ring) */
#endif
        }
    }
    orig_0e075fe4(dev);
}
