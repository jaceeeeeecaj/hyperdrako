/* linkstat.c -- module linkstat (was out/rx_linkstat_patch.py): link counters per channel bucket and per slot phase; group 6 cmd 0x75 reads them.
   The block at 0x23028080 (256 bytes, magic "LINK"): +4 version, +5 last frequency, +6 a frame seen in this slot, +8 slots, +12 hops, +16 run of
   empty slots, +18 its longest; +32 six buckets of 16 (good u32, crc u16, addr u16, RSSI sum of good u32, best u8, worst u8, RSSI sum of bad u16);
   +128 sixteen phases of 8 (good, bad, empty u16). */
#include "dongle.h"
#define BLOCK 0x23028080u
#define MAGIC 0x4B4E494Cu
#define B8(o)  R8(BLOCK + (o))
#define B16(o) R16(BLOCK + (o))
#define B32(o) R32(BLOCK + (o))
#define RAD(o) R32(RADIO_ + (o))
extern void radio_irq(void), slot_irq(void);

void ls_radio(void)                                        /* vector 44 */
{
    u32 f = 0, rssi = 0, crc = 0, match = 0;
    if (RAD(0x218) == 1 && R8(0x23006E18 + 0x189) == 6) {  /* a frame, in the frame-side slot state: the snapshot before stock answers it */
        f = (RAD(0x708) & 0x7F) | 0x100 | (u32)R8(0x2300800A) << 16;
        rssi = RAD(0x718);
        crc = RAD(0xE0C);
        match = RAD(0xE10);
    }
    radio_irq();
    RAD(0x400) |= 0x10;                                    /* ADDRESS -> RSSISTART */
    if (!f)
        return;
    if (B32(0) != MAGIC) {
        for (u32 k = 0; k < 256; k += 4)
            B32(k) = 0;
        B32(0) = MAGIC;
        B8(4) = 1;
    }
    u32 ch = f & 0x7F;
    if (B8(5) != ch) {
        B8(5) = (u8)ch;
        B32(12) = B32(12) + 1;
    }
    u32 i = f >> 16;
    if (i >= 5 || R8(HOP_TAB + i) != ch)
        i = 5;
    u32 b = 32 + 16 * i, p = 128 + 8 * (B32(8) & 15);
    rssi &= 0x7F;
    if (crc == 1 && match == R8(0x23008417)) {
        B32(b) = B32(b) + 1;
        B16(p) = (u16)(B16(p) + 1);
        B32(b + 8) = B32(b + 8) + rssi;
        if (!B8(b + 12) || rssi < B8(b + 12))
            B8(b + 12) = (u8)rssi;
        if (rssi > B8(b + 13))
            B8(b + 13) = (u8)rssi;
    } else {
        if (crc != 1)
            B16(b + 4) = (u16)(B16(b + 4) + 1);
        else
            B16(b + 6) = (u16)(B16(b + 6) + 1);
        B16(p + 2) = (u16)(B16(p + 2) + 1);
        B16(b + 14) = (u16)(B16(b + 14) + rssi);
    }
    B8(6) = 1;
}

void ls_slot(void)                                         /* vector 40 */
{
    if (R32(T020 + 0x148) == 1 && B32(0) == MAGIC) {      /* CC2: a slot ends */
        u32 n = B32(8);
        B32(8) = n + 1;
        u32 p = 128 + 8 * (n & 15);
        if (B8(6)) {
            B16(16) = 0;
            B8(6) = 0;
        } else {
            B16(p + 4) = (u16)(B16(p + 4) + 1);
            u32 r = (u16)(B16(16) + 1);
            B16(16) = (u16)r;
            if (r > B16(18))
                B16(18) = (u16)r;
        }
    }
    slot_irq();
}

int ls_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x75)
        return 0;
    u32 page = q[6];
    q[6] = 0x4C;
    if (page >= 10) {
        q[7] = 0xEE;
        return 1;
    }
    q[7] = (u8)page;
    u32 src = page == 8 ? HOP_TAB : page == 9 ? 0x23008000u : BLOCK + 32 * page;
    for (u32 k = 0; k < 32; k++)
        q[8 + k] = R8(src + k);
    return 1;
}
