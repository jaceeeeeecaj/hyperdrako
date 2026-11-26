/* crash_log.c -- module `crashlog` in C (assembly: out/crash_log_patch.py wflt / whrt / whng; the reader WCRR stays there in the patched builds and is
   C in fw/mouse/settings_cmd.c in the source build).
   cl_wflt: k_sys_fatal_error_handler's first call (stock: the halt for ever): a 64-byte record in MRAM through the firmware's own storage write, then
   the firmware's reset. cl_whrt: in front of the sensor driver's tick op: arms TIMER022 once, marks the tick, starts the timer. cl_whng (vector 42):
   one sample; a hang (busy CL_LIMIT samples in a row) or a dump (both buttons held) becomes a record + reset.
   Defines: CL_HG (the RAM block), CL_HGT, CL_HGC, CL_HGL, CL_LIMIT, CL_PERIOD, CL_PMIN, CL_PSPAN, CL_COMBO, CL_STOP, CL_REC, CL_REC_OFF; RAM: CL_KERNEL (_kernel), CL_THR0..4, the driver's CL_OBS, CL_PENDING, CL_SPI_BUSY, CL_FAILS, CL_INFLIGHT, CL_RECHECK. */
#include <stdint.h>
#include "stock.h"

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R16(a) (*(volatile uint16_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define S8(a)  (*(volatile int8_t *)(uintptr_t)(a))

#define MAGIC   0x3152434Bu
#define SUMK    0x5A5A5A5Au
#define BFAR    0xE000ED38u
#define IABR    0xE000E300u
#define HANG    100u
#define DUMP    101u
#define IDLE_PRIO 14
#define T022    0x5302A000u
#define IRQ_H   42
#define P0IN    0x5F93800Cu
#define P2IN    0x5F93840Cu

extern void stock_mwrite(uint32_t off, const void *src, uint32_t n);
extern void stock_reset(void);
extern void stock_tick_op(uint32_t a, uint32_t b, uint32_t c, uint32_t d);

static __attribute__((unused)) int ram_word(uint32_t p) { return (p >> 18) == 0x8C0u && !(p & 3); }     /* a word-aligned address in 0x23000000..0x2303FFFF */

static __attribute__((unused)) const uint32_t threads[5] = { CL_THR0, CL_THR1, CL_THR2, CL_THR3, CL_THR4 };    /* usbd, usbd_app, paw_poll_done, paw_main, button_main */

__attribute__((noreturn, used)) void cl_record(uint32_t reason, uint32_t frame, uint32_t irqs, uint32_t d1, uint32_t d2)
{
    __asm__ volatile("cpsid i" ::: "memory");
    uint32_t rec[16];
    uint32_t n = R32(CL_REC) == MAGIC ? R32(CL_REC + 4) : 0;
#ifndef MUT_NOCOUNT
    n++;
#endif
    rec[0] = MAGIC; rec[1] = n; rec[2] = reason;
    for (int k = 3; k < 15; k++)
        rec[k] = 0;
#ifndef MUT_NOESF
    if (ram_word(frame)) {                                /* the frame only if it is a word-aligned RAM address (a wild pointer must not fault in here) */
        volatile uint32_t *f = (volatile uint32_t *)(uintptr_t)frame;
        rec[3] = f[6]; rec[4] = f[5]; rec[5] = f[7];
        for (int k = 0; k < 5; k++)
            rec[6 + k] = f[k];
        uint32_t p = f[0];
        if (ram_word(p)) {                                /* the object the frame's r0 points at */
            rec[12] = R32(p); rec[13] = R32(p + 4);
        }
    }
#endif
    rec[11] = R32(CL_KERNEL + 8);
    uint32_t b = R32(BFAR);
#ifndef MUT_HEXTRA
    if (reason == HANG || reason == DUMP)                 /* hang / dump: the active interrupts in place of BFAR */
        b = irqs;
#endif
    rec[14] = b;
#ifndef MUT_HRT
    if (reason == HANG || reason == DUMP) {               /* the sensor driver's state in place of "at r0"; a hang: the context bins in place of r0..r3 */
        rec[12] = d1; rec[13] = d2;
        if (reason == HANG)
            for (int k = 0; k < 4; k++)
                rec[6 + k] = R32(CL_HGT + 4 * k);
    }
#endif
#ifndef MUT_HDUMP
    if (reason == DUMP)                                   /* a dump: the threads' state | prio << 8 | pended_on << 16 */
        for (int k = 0; k < 5; k++)
            rec[6 + k] = (R8(threads[k] + 0xD) | (uint32_t)R8(threads[k] + 0xE) << 8) | R32(threads[k] + 8) << 16;
#endif
    uint32_t s = SUMK;
#ifdef MUT_SUM
    for (int k = 0; k < 14; k++)
#else
    for (int k = 0; k < 15; k++)
#endif
        s += rec[k];
    rec[15] = s;
#ifndef MUT_NOSAVE
    stock_mwrite(CL_REC_OFF, rec, 64);
#endif
    __asm__ volatile("dsb sy" ::: "memory");
    __asm__ volatile("movw r0, #0\n\tmovt r0, #2\n1:\tsubs r0, #1\n\tbne 1b" ::: "r0", "cc");     /* a short wait (0x20000 turns) */
#ifndef MUT_NORESET
    stock_reset();
#endif
    for (;;)
        ;
}

/* WFLT: r0 = reason, r1 = the exception frame (the fatal error handler's call); from WHNG also r2 = the active interrupts, r3 / ip = the driver's state */
__attribute__((naked, noreturn)) void cl_wflt(void)
{
    __asm__ volatile("push {ip, lr}\n\tbl cl_record");    /* (ip: the fifth argument) */
}

/* in front of the driver's tick op: its four arguments go on unchanged */
void cl_whrt(uint32_t a, uint32_t b, uint32_t c, uint32_t d)
{
    uint8_t f = R8(CL_HG);
    if (!(f & 1)) {
#ifndef MUT_HARM
        R8(CL_HG) = f | 1;
        R32(T022 + 4) = 1; R32(T022 + 0xC) = 1;                                 /* stop, clear */
        R32(T022 + 0x504) = 0; R32(T022 + 0x508) = 3; R32(T022 + 0x510) = 5;   /* timer, 32 bit, 1 us */
        R32(T022 + 0x540) = CL_PERIOD; R32(T022 + 0x200) = 1;                  /* CC0 = the period, COMPARE0 -> CLEAR */
        R32(T022 + 0x140) = 0; R32(T022 + 0x304) = 0x10000;
        R8(0xE000E400u + IRQ_H) = 0;                                           /* NVIC level 0 */
        R32(0xE000E284u) = 1u << (IRQ_H - 32); R32(0xE000E104u) = 1u << (IRQ_H - 32);
        f = R8(CL_HG);
#endif
    }
#ifndef MUT_HTICK
    f |= 2; R8(CL_HG) = f;
#endif
#ifndef MUT_HTICKS
    R16(CL_HG + 4) = (uint16_t)(R16(CL_HG + 4) + 1);
#endif
    R32(T022) = 1;
    stock_tick_op(a, b, c, d);
}

/* vector 42 (TIMER022): entered with LR = EXC_RETURN and nothing pushed: cl_sample gets both */
__attribute__((naked)) void cl_whng(void)
{
    __asm__ volatile("mov r0, lr\n\tmov r1, sp\n\tb cl_sample");
}

void cl_sample(uint32_t exc, uint32_t msp)
{
#ifndef MUT_HCLR
    R32(T022 + 0x140) = 0;
    (void)R32(T022 + 0x140);
#endif
#ifndef MUT_HRAND
    uint32_t x = R16(CL_HGL);                             /* the next sample period: P_MIN + (xorshift16 & P_SPAN) us */
    if (!x)
        x = 0xACE1;
    x = (x ^ x << 7) & 0xFFFF;
    x ^= x >> 9;
    x = (x ^ x << 8) & 0xFFFF;
    R16(CL_HGL) = (uint16_t)x;
    R32(T022 + 0x540) = (x & CL_PSPAN) + CL_PMIN;
#endif
    uint8_t f = R8(CL_HG);
    uint32_t ticks = R16(CL_HG + 4);                      /* read ticks in this window */
#ifndef MUT_HWIN
    R16(CL_HG + 4) = 0;
#endif
    (void)ticks;
#ifndef MUT_HCOMBO
    if ((R32(P0IN) & 0x120) == 0x100 && (R32(P2IN) & 0x600) == 0x400) {     /* both buttons held: COMBO in a row = the dump */
        uint32_t c = R16(CL_HGC) + 1u;
        R16(CL_HGC) = (uint16_t)c;
        if (c >= CL_COMBO) {
            R8(CL_HG + 1) = DUMP;
            goto rec;
        }
    } else {
        R16(CL_HGC) = 0;
    }
#endif
#ifndef MUT_HIDLE
    if (exc & 8) {                                        /* thread mode: the current thread's priority */
        uint32_t cur = R32(CL_KERNEL + 8);
#ifdef MUT_HPRIO
        int idle = cur == R32(CL_KERNEL + 0xC);
#else
        int idle = S8(cur + 0xE) >= IDLE_PRIO;
#endif
        if (idle) {
            R16(CL_HG + 2) = 0;
#ifndef MUT_HBINCLR
            for (int k = 0; k < 4; k++)
                R32(CL_HGT + 4 * k) = 0;
#endif
            if (f & 2) {
                R16(CL_HG + 6) = 0;
            } else {
                uint32_t n = R16(CL_HG + 6) + 1u;
                R16(CL_HG + 6) = (uint16_t)n;
                if (n >= CL_STOP) {
#ifndef MUT_HSTOP
                    R32(T022 + 4) = 1;
#endif
                    R16(CL_HG + 6) = 0;
                }
            }
            R8(CL_HG) = f & ~2;
            return;
        }
    }
#endif
    R8(CL_HG) = f & ~2;
    {
#ifdef MUT_HCOUNT
        uint32_t n = R16(CL_HG + 2);
#else
        uint32_t n = R16(CL_HG + 2) + 1u;
#endif
        R16(CL_HG + 2) = (uint16_t)n;
    }
#ifndef MUT_HBIN
    {
        uint32_t ctx = (exc & 8) ? 1 : (R32(msp + 0x1C) & 0x1FF) + 1;     /* 1 = a thread, else the interrupted exception's number + 1 */
#ifdef MUT_HBINS
        for (uint32_t k = 0; k < 12; k += 4) {
#else
        for (uint32_t k = 0; k < 16; k += 4) {
#endif
            uint32_t v = R16(CL_HGT + k);
            if (v == ctx || v == 0) {
                if (v == 0)
                    R16(CL_HGT + k) = (uint16_t)ctx;
                R16(CL_HGT + k + 2) = (uint16_t)(R16(CL_HGT + k + 2) + 1);
                break;
            }
        }
    }
#endif
    if (R16(CL_HG + 2) < CL_LIMIT)
        return;
    R8(CL_HG + 1) = HANG;
rec: __attribute__((unused));
    uint32_t frame;
#ifdef MUT_HFRAME
    frame = msp;
#else
    if (exc & 4)
        __asm__ volatile("mrs %0, psp" : "=r"(frame));
    else
        frame = msp;
#endif
    uint32_t irqs = 0;                                    /* the first two active interrupts other than 42, + 1 each: low / high half */
    for (uint32_t i = 0; i < 16; i++) {
        uint32_t w = R32(IABR + 4 * i);
#ifndef MUT_HIRQ
        if (i == 1)
            w &= ~(1u << (IRQ_H - 32));
#endif
        while (w) {
            uint32_t bit = (uint32_t)__builtin_ctz(w) + 32 * i + 1;
            if (!irqs) {
                irqs = bit;
                w &= w - 1;
            } else {
                irqs |= bit << 16;
                goto done;
            }
        }
    }
done:;
    uint32_t d1 = 0, d2 = 0;
#ifndef MUT_HDRV
    d1 = R8(CL_OBS) | (uint32_t)R8(CL_OBS + 1) << 8 | (uint32_t)R8(CL_PENDING) << 16 | (uint32_t)R8(CL_PENDING + 1) << 24;   /* obs, obs_b, pending, enabled */
    d2 = R8(CL_SPI_BUSY) | (uint32_t)R8(CL_FAILS) << 8 | (uint32_t)R8(CL_INFLIGHT) << 16 | (uint32_t)R8(CL_RECHECK) << 24;   /* spi busy, fails, in flight, re-check */
#endif
    register uint32_t a0 __asm__("r0") = R8(CL_HG + 1), a1 __asm__("r1") = frame, a2 __asm__("r2") = irqs, a3 __asm__("r3") = d1, a4 __asm__("ip") = d2;
    __asm__ volatile("bl cl_wflt" :: "r"(a0), "r"(a1), "r"(a2), "r"(a3), "r"(a4));
    for (;;)
        ;
}
