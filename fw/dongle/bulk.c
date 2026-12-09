/* bulk.c -- plan/47 step 2: the receiver's half of the mouse's update in bulk mode (module ota, `ko1 install dongle --ota`; the packets:
   fw/motion/ota_bulk.h, the mouse's half: fw/mouse/ota.c). Nothing here runs until the host starts it; then the link's radio and slot-timer
   interrupts are this file's (one flag checked at their top, fw/motion/dongle_motion.c) until the host's EXIT resets the radio core.

   The host fills a ring of packets over USB (group 6 cmd 0x7F, the protocol thread); the radio interrupt sends the oldest, listens for its
   ACK, and sends the next one when it has it. A packet without its ACK after BK_TMO us is sent again (the slot timer's interrupt, which keeps
   ticking with its DPPI to the radio cut, and every host request, check it). USB, the report path and everything else run on.

   Group 6 cmd 0x7F: [6] op
     1 START   [7] the channel (2400 + n MHz): the radio is bulk mode's from now on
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
volatile u8 bk_on;
static u8 bk_ring[BK_N][64] __attribute__((aligned(4)));
static u8 bk_ackb[16] __attribute__((aligned(4)));
static volatile u32 bk_head, bk_tail, bk_step, bk_t, bk_acked, bk_resent, bk_seqn;
static volatile u8 bk_last[8];

static void bk_send(void)                                  /* the oldest packet out (the radio is disabled) */
{
    if (bk_head == bk_tail) {
        bk_step = 0;
        return;
    }
    BK_RAD(0xED0) = (u32)(uintptr_t)bk_ring[bk_tail % BK_N];
    bk_step = 1;
    bk_t = R32(BK_GRTC);
    BK_RAD(0x000) = 1;                                      /* TXEN */
}

__attribute__((used)) void bk_radio(void)                 /* the radio interrupt in bulk mode */
{
    if (!BK_RAD(0x220))
        return;
    BK_RAD(0x220) = 0;
    if (bk_step == 1) {                                     /* sent: listen for the ACK */
        BK_RAD(0xED0) = (u32)(uintptr_t)bk_ackb;
        bk_step = 2;
        BK_RAD(0x004) = 1;                                  /* RXEN */
        return;
    }
    if (bk_step == 3) {                                     /* (disabled for a resend) */
        bk_resent++;
        bk_send();
        return;
    }
    if (bk_step != 2)
        return;
    volatile u8 *a = bk_ackb, *p = bk_ring[bk_tail % BK_N];
    if (BK_RAD(0xE0C) == 1 && a[0] >= 8 && a[1] == BK_ACK && a[2] == p[2]) {
        for (u32 k = 0; k < 8; k++)
            bk_last[k] = a[1 + k];
        bk_tail++;
        bk_acked++;
        bk_send();
        return;
    }
    BK_RAD(0x004) = 1;                                      /* something else, or a CRC error: listen on until the time-out */
}

static void bk_check(void)                                 /* the time-out (interrupts off or in an interrupt) */
{
    if (bk_step == 2 && (u32)(R32(BK_GRTC) - bk_t) > BK_TMO) {
        bk_step = 3;
        BK_RAD(0x010) = 1;                                  /* DISABLE: its DISABLED event sends it again */
    } else if (bk_step == 0 && bk_head != bk_tail) {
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
        if (!bk_on) {
            bk_head = bk_tail = bk_acked = bk_resent = 0;
            bk_seqn = 0;
            bk_step = 0;
            for (u32 k = 0; k < 8; k++) bk_last[k] = 0;
            bk_radio_take(q[7] > 100 ? 78 : q[7]);
            R32(0x53028000u) = 1;                           /* the slot timer runs: the time-out's clock */
            bk_on = 1;
        }
    } else if (op == 2) {
        u32 type = q[7], n = type == BK_DATA ? 51 : type == BK_BEGIN ? 8 : type == BK_INSTALL ? 4 : (type == BK_VERIFY || type == BK_PING) ? 0 : 99;
        if (!bk_on) r = 2;
        else if (n == 99) r = 0xEE;
        else if (bk_head - bk_tail >= BK_N) r = 1;
        else {
            volatile u8 *p = bk_ring[bk_head % BK_N];
            p[0] = (u8)(2 + n); p[1] = (u8)type; p[2] = (u8)bk_seqn++;
            for (u32 k = 0; k < n; k++)
                p[3 + k] = q[8 + k];
            __asm__ volatile("dsb sy" ::: "memory");
            bk_head++;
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
    if (bk_on)
        bk_check();
    u32 acked = bk_acked, resent = bk_resent;
    q[6] = 0x4B; q[7] = (u8)r; q[8] = (u8)(BK_N - (bk_head - bk_tail));
    q[9] = (u8)acked; q[10] = (u8)(acked >> 8); q[11] = (u8)(acked >> 16); q[12] = (u8)(acked >> 24);
    q[13] = bk_last[2]; q[14] = bk_last[3];
    for (u32 k = 0; k < 4; k++) q[15 + k] = bk_last[4 + k];
    q[19] = (u8)bk_step; q[20] = bk_last[1];
    q[21] = (u8)resent; q[22] = (u8)(resent >> 8); q[23] = (u8)(resent >> 16); q[24] = (u8)(resent >> 24);
    q[25] = bk_on;
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    return 1;
}
#endif
