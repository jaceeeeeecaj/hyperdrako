/* bt_stats.c -- buttons.stats=on: the hang readout, a C client of S-CMD (GET 0x96, request length 14, [7] = 8; reply length 16, [6] = 'B').
   Answers while the rest of the mouse is stuck, as long as the command path runs (over the cable, or the receiver if the link is up).
     [8]  SPI-end interrupts since the last readout (u8, saturating; the button service counts them at the SPI end's exit): 0 = no reads finish
     [9]  button GPIOTE interrupts since the last readout (u8, saturating): 255 with no clicking = an interrupt that never stops
     [10] the sensor driver's reads enabled (0x2300BD2D)   [11] its request pending (0x2300BD2C)   [12] a read in flight (0x2300A8F4)
     [13] the sensor's OBS copy (0x2300BD22; healthy when & 0xF7 == 0xB7)
     [14] anti-slam: window | real lift << 1   [15] left | right state << 1 | the service armed << 2 | a channel lost << 3
     [16] the contacts now (bit 0 L NC, 1 L NO, 2 R NC, 3 R NO; 1 = open)
     [17] the mask the radio last accepted (0x2300B20A: what the receiver, so the PC, has)
     [18] the button GPIOTE interrupt enabled in the NVIC (IRQ 105) | pending << 1 | wireless (0x2300AE83 == 1) << 2
     [19] stock's pressed mask (0x23009D40: what the PC should see); [17] != [19] while wireless = a button message the radio dropped
   Both counters are cleared by the readout. Anything else: -1 (not ours). Command path only. */
#include <stdint.h>

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))

#define R16(a) (*(volatile uint16_t *)(uintptr_t)(a))

/* page 9: the motion side, to tell "the sensor reports nothing" from "the motion does not leave the mouse":
     [8..9]   reads since the last readout (u16)            [10..11] of those, reads whose sample had the motion bit (u16)
     [12]     link ready (0x2300B20E)   [13] link state - 7 (0x2300B20F: 0 searching, 1 linked; stock's getter adds 7)
     [14]     the last sample's flags (0x2300A966, bit 7 motion)   [15] its next byte (bit 3 lift)
     [16..17] stock's x accumulator (0x2300A94E)   [18..19] y (0x2300A94C): cleared when a motion send goes through, so growing = sends failing
   Both counters are cleared by the readout. */
static int page9(uint8_t *pkt)
{
    uint8_t *d = pkt + 8;
    uint16_t n = R16(BTS_DIAG2), m = R16(BTS_DIAG2 + 2);
    R16(BTS_DIAG2) = 0;
    R16(BTS_DIAG2 + 2) = 0;
    d[0] = (uint8_t)n;
    d[1] = (uint8_t)(n >> 8);
    d[2] = (uint8_t)m;
    d[3] = (uint8_t)(m >> 8);
    d[4] = R8(0x2300B20E);
    d[5] = R8(0x2300B20F);
    d[6] = R8(0x2300A966);
    d[7] = R8(0x2300A967);
    d[8] = R8(0x2300A94E);
    d[9] = R8(0x2300A94F);
    d[10] = R8(0x2300A94C);
    d[11] = R8(0x2300A94D);
    pkt[6] = 'B';
    return 16;
}

/* page 10: the radio side of the button bits (a stuck click while the mouse knows the button is up):
     [8..11]  the button queue (radio queue 0, 0x2300B4E9): full, empty, head, tail      [12] its capacity
     [13..16] the motion queue (queue 2, +0x254): full, empty, head, tail
     [17] 0x2300B20D: the button bits every frame carries (set when the frame builder pops queue 0)
     [18] 0x2300B20B: the one-shot bits ORed into the next frame      [19] 0x2300B1F4: a frame pending (the builder waits for it)
   Read only. */
static int page10(uint8_t *pkt)
{
    uint8_t *d = pkt + 8;
    for (int i = 0; i < 5; i++)
        d[i] = R8(0x2300B4E9 + i);
    for (int i = 0; i < 4; i++)
        d[5 + i] = R8(0x2300B4E9 + 2 * 0x12A + i);
    d[9] = R8(0x2300B20D);
    d[10] = R8(0x2300B20B);
    d[11] = R8(0x2300B1F4);
    pkt[6] = 'B';
    return 16;
}

__attribute__((used)) int bt_stats_get(uint8_t *pkt)
{
    if (pkt[3] == 14 && pkt[7] == 10)
        return page10(pkt);
    if (pkt[3] == 14 && pkt[7] == 9)
        return page9(pkt);
    if (pkt[3] != 14 || pkt[7] != 8)
        return -1;
    uint8_t *d = pkt + 8;
    d[0] = R8(BTS_DIAG);
    d[1] = R8(BTS_DIAG + 1);
    R8(BTS_DIAG) = 0;
    R8(BTS_DIAG + 1) = 0;
    d[2] = R8(0x2300BD2D);
    d[3] = R8(0x2300BD2C);
    d[4] = R8(0x2300A8F4);
    d[5] = R8(0x2300BD22);
    d[6] = (uint8_t)((R8(BTS_ASH) & 1) | (R8(BTS_ASR) & 1) << 1);
    uint32_t f = R8(BTS_BT + 3);
    d[7] = (uint8_t)((R8(BTS_BT) & 1) | (R8(BTS_BT + 1) & 1) << 1 | (f & 1) << 2 | ((f >> 6) & 1) << 3);
    uint32_t p0 = R32(BTS_P0IN), p2 = R32(BTS_P2IN);
    d[8] = (uint8_t)(((p0 >> BTS_NC0) & 1) | ((p0 >> BTS_NO0) & 1) << 1 | ((p2 >> BTS_NC1) & 1) << 2 | ((p2 >> BTS_NO1) & 1) << 3);
    d[9] = R8(0x2300B20A);                              /* the mask the radio last accepted (what the receiver, so the PC, has) */
    d[10] = (uint8_t)(((R32(0xE000E100 + 4 * (105 / 32)) >> (105 % 32)) & 1) | ((R32(0xE000E200 + 4 * (105 / 32)) >> (105 % 32)) & 1) << 1
                      | (R8(0x2300AE83) == 1) << 2);
    d[11] = (uint8_t)(R32(0x23009D40) & 0x1F);           /* stock's pressed mask (what the PC should see) */
    pkt[6] = 'B';
    return 16;
}
