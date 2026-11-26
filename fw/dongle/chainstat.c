/* chainstat.c -- module chainstat (was out/rx_chainstat_patch.py): the report chain's statistics on TIMER021 (16 ticks a microsecond), one capture
   register per context (radio interrupt CC0, USB interrupt CC1, the threads CC2). Block at 0x23028300 (magic "CHN1"): +4 version, +5 ticks per us,
   +8 SOFs, +16.. the last times (RX, SOF, SUB, ARM, COL, the RX of the report in flight), +44.. their flags, +56 eight stats of 32
   (n, min, max, sum, hist u16[8]). Group 6 cmd 0x76: 0 page read, 1 start, 2 stop. */
#include "dongle.h"
#define BLOCK 0x23028300u
#define MAGIC 0x314E4843u
#define B8(o)  R8(BLOCK + (o))
#define B32(o) R32(BLOCK + (o))
enum { TRX = 16, TSOF = 20, TSUB = 24, TARM = 28, TCOL = 32, INFL = 36, FRX = 44, FSUB, FARM, FINFL, FCOL, FSOF };
static const u8 shift[8] = { 10, 7, 7, 9, 8, 10, 10, 9 };

static u32 now(u32 n)
{
    R32(T021 + 0x40 + 4 * n) = 1;
    return R32(T021 + 0x540 + 4 * n);
}

static void stat(u32 k, u32 d)
{
    u32 s = BLOCK + 56 + 32 * k;
    R32(s) = R32(s) + 1;
    if (d < R32(s + 4)) R32(s + 4) = d;
    if (d > R32(s + 8)) R32(s + 8) = d;
    R32(s + 12) = R32(s + 12) + d;
    u32 b = d >> shift[k];
    if (b > 7) b = 7;
    R16(s + 16 + 2 * b) = (u16)(R16(s + 16 + 2 * b) + 1);
}

static void since(u32 k, u32 t, u32 from, u32 flag)
{
    if (B8(flag))
        stat(k, t - B32(from));
}

void cs_rx(void)                                           /* a frame (radio interrupt), after the EGU write */
{
    if (B32(0) != MAGIC) return;
    u32 t = now(0);
    since(0, t, TRX, FRX);
    B32(TRX) = t;
    B8(FRX) = 1;
}

void cs_sub(void)                                          /* the report to USB (thread) */
{
    if (B32(0) != MAGIC) return;
    u32 t = now(2);
    since(1, t, TRX, FRX);
    B32(TSUB) = t;
    B8(FSUB) = 1;
    if (B8(FRX)) {
        B32(INFL) = B32(TRX);
        B8(FINFL) = 1;
    }
}

void cs_arm(u32 ep)                                        /* an IN endpoint armed (dwc2 thread); ep = its config */
{
    if (B32(0) != MAGIC || R8(ep + 0x18) != 0x81) return;
    u32 t = now(2);
    since(2, t, TSUB, FSUB);
    B8(FSUB) = 0;
    B32(TARM) = t;
    B8(FARM) = 1;
}

void cs_col(void)                                          /* the host took it (USB interrupt, IN endpoint 1 XferCompl) */
{
    if (B32(0) != MAGIC || !(R32(0x2F700928) & 1)) return;
    u32 t = now(1);
    since(3, t, TARM, FARM);
    since(4, t, TSOF, FSOF);
    since(5, t, TCOL, FCOL);
    since(6, t, INFL, FINFL);
    B8(FARM) = 0;
    B8(FINFL) = 0;
    B32(TCOL) = t;
    B8(FCOL) = 1;
}

void cs_sof(void)                                          /* USB interrupt, SOF */
{
    if (B32(0) != MAGIC) return;
    u32 t = now(1);
    since(7, t, TSOF, FSOF);
    B32(TSOF) = t;
    B8(FSOF) = 1;
    B32(8) = B32(8) + 1;
}

int cs_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x76)
        return 0;
    u32 op = q[6], page = q[7];
    q[6] = 0x54;
    if (op == 0) {
        if (page >= 10) { q[7] = 0xEE; return 1; }
        q[7] = (u8)page;
        for (u32 k = 0; k < 32; k++)
            q[8 + k] = B8(32 * page + k);
        return 1;
    }
    if (op == 1) {
        B32(0) = 0;
        R32(T021 + 4) = 1;                                 /* stop, prescaler 2, 32 bit, clear, start */
        R32(T021 + 0x510) = 1;
        R32(T021 + 0x508) = 3;
        R32(T021 + 0xC) = 1;
        R32(T021) = 1;
        for (u32 k = 4; k < 312; k += 4)
            B32(k) = 0;
        for (u32 k = 0; k < 8; k++)
            B32(56 + 32 * k + 4) = 0xFFFFFFFF;
        B8(4) = 1;
        B8(5) = 16;
        __asm__ volatile("dmb" ::: "memory");
        B32(0) = MAGIC;
    } else if (op == 2) {
        B32(0) = 0;
    } else {
        q[7] = 0xEE;
        return 1;
    }
    q[7] = 0;
    return 1;
}
