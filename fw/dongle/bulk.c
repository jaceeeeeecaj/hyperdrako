/* bulk.c -- plan/47 step 2: the receiver's half of the mouse's update in bulk mode (module ota, `ko1 install dongle --ota`; the packets:
   fw/motion/ota_bulk.h, the mouse's half: fw/mouse/ota.c). Nothing here runs until the host starts it; then the link's radio and slot-timer
   interrupts are this file's (their vectors swapped at START) until the host's EXIT resets the radio core.

   The host fills a ring of packets over USB (group 6 cmd 0x7F, the protocol thread); the radio interrupt sends the oldest, listens for its
   ACK, and sends the next one when it has it. Bulk mode takes the two interrupts by their vectors (2026-12-11, plan/55 T1): START copies the
   vector table into its own block with bk_radio / bk_slot in the entries for IRQ 44 (the radio) and IRQ 40 (the slot timer) and points VTOR
   there (stock's table is read-only after start-up); EXIT resets the radio core, whose start-up sets VTOR to its own table again (so "bulk mode is on" is read from the vector, never a flag that could outlive the reset). So the receiver's hot path has no bulk-mode code in it at all: radio_irq and the slot
   handler are the same instructions as in a build without --ota (work/hotdiff.py), not a flag checked at their top. A packet without its ACK after BK_TMO us is sent again (the slot timer's interrupt, which keeps
   ticking with its DPPI to the radio cut, and every host request, check it). USB, the report path and everything else run on.

   Group 6 cmd 0x7F: [6] op
     1 START   [7] the channel (2400 + n MHz): the radio is bulk mode's from now on (result 3: refused, VTOR not where stock puts it)
     2 PUT     [7] type, [8..] its bytes after the seq (DATA 51, BEGIN 8, INSTALL 4, VERIFY / PING 0): queued with the next seq
     3 STATUS  nothing queued
     4 EXIT    the radio core reset (USB comes back in ~2 s, the link as before)
   reply [6] 'K', [7] result (0 ok, 1 ring full, 2 not started, 0xEE unknown), [8] free places, [9..12] packets acknowledged, [13] the last
   ACK's status, [14] its state, [15..18] its info, [19] the radio's step (0 idle, 1 sending, 2 waiting for the ACK, 3 sending again),
   [20] the seq last acknowledged, [21..24] packets sent again, [25] on (1). */
#include "dongle.h"
#include "../motion/ota_bulk.h"
#ifdef MOD_OTA
#define BK_N    32u
#define BK_TMO  1200u                                      /* us: the mouse writes 48 bytes into MRAM before it answers (~30..200 us), a VERIFY takes ~20 ms */
/* (2026-12-11, plan/55 T6) the state in a fixed block of the radio core's own RAM, not in .bss: a .bss of 2 KB would move stock's noinit RAM
   (placed after our .bss) and with it the hot path's data. The block: above the trace's ring (0x23029000 + 16 + 8 * 1024 + its sampler, to
   ~0x2302B100) and below the RAM's end (0x23030000: bus errors from there, read 2026-12-11); 0x2302C000.. read as never written. Its
   contents are only meaningful while bulk mode runs: START sets every field. */
#define BK_BASE 0x2302C000u
struct bk {
    volatile u32 head, tail, step, t, acked, resent, seqn;
    volatile u8 last[8];
    u8 ackb[16];
    u8 ring[BK_N][64];
};
#define B ((struct bk *)(uintptr_t)BK_BASE)
_Static_assert(BK_BASE + sizeof(struct bk) <= 0x2302D000u, "bulk mode's state runs into its vector table");
/* (2026-12-11, on the hardware) stock's RAM vector table (0x23000000) is read-only after start-up (an MPU region: the first START's write to
   it faulted, MemManage DACCVIOL at 0x230000F0). So START copies the table into this block, changes the two entries there and points VTOR at
   the copy; EXIT's reset gives stock's start-up its own table back. Bulk mode runs exactly while VTOR points here. */
#define BK_VT     0x2302D000u                              /* (aligned to 4 KB, above the table's size: VTOR's rule) */
#define BK_VT_LEN (0x7A0u / 4u)                            /* (16 system vectors + the radio core's interrupts: stock's table, 0x0E0B1000..0x0E0B17A0) */
_Static_assert(BK_VT + 4u * BK_VT_LEN <= 0x23030000u, "bulk mode's vector table runs past the radio core's RAM");
static u32 bk_live(void)                                   /* (bulk mode runs: VTOR is ours. Stock's start-up sets it at every boot, so this cannot be stale
                                                              after EXIT's reset, as a flag in RAM would be) */
{
    return R32(0xE000ED08u) == BK_VT;
}

static void bk_send(void)                                  /* the oldest packet out (the radio is disabled) */
{
    if (B->head == B->tail) {
        B->step = 0;
        return;
    }
    BK_RAD(0xED0) = (u32)(uintptr_t)B->ring[B->tail % BK_N];
    B->step = 1;
    B->t = R32(BK_GRTC);
    BK_RAD(0x000) = 1;                                      /* TXEN */
}

__attribute__((used)) void bk_radio(void)                 /* the radio interrupt in bulk mode */
{
    if (!BK_RAD(0x220))
        return;
    BK_RAD(0x220) = 0;
    if (B->step == 1) {                                     /* sent: listen for the ACK */
        BK_RAD(0xED0) = (u32)(uintptr_t)B->ackb;
        B->step = 2;
        BK_RAD(0x004) = 1;                                  /* RXEN */
        return;
    }
    if (B->step == 3) {                                     /* (disabled for a resend) */
        B->resent++;
        bk_send();
        return;
    }
    if (B->step != 2)
        return;
    volatile u8 *a = B->ackb, *p = B->ring[B->tail % BK_N];
    if (BK_RAD(0xE0C) == 1 && a[0] >= 8 && a[1] == BK_ACK && a[2] == p[2]) {
        for (u32 k = 0; k < 8; k++)
            B->last[k] = a[1 + k];
        B->tail++;
        B->acked++;
        bk_send();
        return;
    }
    BK_RAD(0x004) = 1;                                      /* something else, or a CRC error: listen on until the time-out */
}

static void bk_check(void)                                 /* the time-out (interrupts off or in an interrupt) */
{
    if (B->step == 2 && (u32)(R32(BK_GRTC) - B->t) > BK_TMO) {
        B->step = 3;
        BK_RAD(0x010) = 1;                                  /* DISABLE: its DISABLED event sends it again */
    } else if (B->step == 0 && B->head != B->tail) {
        bk_send();
    }
}

__attribute__((used)) void bk_slot(void)                  /* the slot timer's interrupt in bulk mode */
{
    volatile u32 *t = (volatile u32 *)0x53028000u;
    for (u32 o = 0x140; o <= 0x158; o += 4)
        t[o / 4] = 0;
    bk_check();
}

int bk_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x7F)
        return 0;
    u32 op = q[6], r = 0, pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    if (op == 1) {
        if (!bk_live()) {
            B->head = B->tail = B->acked = B->resent = 0;
            B->seqn = 0;
            B->step = 0;
            for (u32 k = 0; k < 8; k++) B->last[k] = 0;
            const volatile u32 *vt = (const volatile u32 *)(uintptr_t)R32(0xE000ED08u);   /* VTOR: stock's table */
            volatile u32 *nv = (volatile u32 *)(uintptr_t)BK_VT;
            if (((u32)(uintptr_t)vt >> 24) != 0x23u && ((u32)(uintptr_t)vt >> 24) != 0x0Eu) {
                r = 3;                                      /* (a table where it is not expected: no bulk mode, nothing changed) */
            } else {
                for (u32 k = 0; k < BK_VT_LEN; k++)
                    nv[k] = vt[k];
                bk_radio_take(q[7] > 100 ? 78 : q[7]);
                nv[16 + 44] = (u32)(uintptr_t)&bk_radio;    /* (the radio's interrupt is bulk mode's: stock's shim and radio_irq no longer run) */
                nv[16 + 40] = (u32)(uintptr_t)&bk_slot;     /* (the slot timer's) */
                __asm__ volatile("dsb sy" ::: "memory");
                R32(0xE000ED08u) = BK_VT;                   /* (VTOR: the copy) */
                __asm__ volatile("dsb sy\n isb sy" ::: "memory");
                R32(0x53028000u) = 1;                       /* the slot timer runs: the time-out's clock */
            }
        }
    } else if (op == 2) {
        u32 type = q[7], n = type == BK_DATA ? 51 : type == BK_BEGIN ? 8 : type == BK_INSTALL ? 4 : (type == BK_VERIFY || type == BK_PING) ? 0 : 99;
        if (!bk_live()) r = 2;
        else if (n == 99) r = 0xEE;
        else if (B->head - B->tail >= BK_N) r = 1;
        else {
            volatile u8 *p = B->ring[B->head % BK_N];
            p[0] = (u8)(2 + n); p[1] = (u8)type; p[2] = (u8)B->seqn++;
            for (u32 k = 0; k < n; k++)
                p[3 + k] = q[8 + k];
            __asm__ volatile("dsb sy" ::: "memory");
            B->head++;
        }
    } else if (op == 4) {
        R32(0x53013328u) = 1;                               /* (the watchdog's NMI off, as every reset of ours) */
        __asm__ volatile("dsb sy" ::: "memory");
        R32(0xE000ED0Cu) = 0x05FA0004u;
        for (;;)
            ;
    } else if (op != 3) {
        r = 0xEE;
    }
    u32 on = bk_live();
    if (on)
        bk_check();
    u32 acked = B->acked, resent = B->resent;
    q[6] = 0x4B; q[7] = (u8)r; q[8] = (u8)(BK_N - (B->head - B->tail));
    q[9] = (u8)acked; q[10] = (u8)(acked >> 8); q[11] = (u8)(acked >> 16); q[12] = (u8)(acked >> 24);
    q[13] = B->last[2]; q[14] = B->last[3];
    for (u32 k = 0; k < 4; k++) q[15 + k] = B->last[4 + k];
    q[19] = (u8)B->step; q[20] = B->last[1];
    q[21] = (u8)resent; q[22] = (u8)(resent >> 8); q[23] = (u8)(resent >> 16); q[24] = (u8)(resent >> 24);
    q[25] = (u8)on;
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    return 1;
}
#else
int bk_cmd(void) { return 0; }                             /* (no bulk mode in this build: the dispatcher's call answers "not mine") */
#endif
