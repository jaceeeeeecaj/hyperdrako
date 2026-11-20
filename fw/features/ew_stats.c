/* ew_stats.c -- eager-wake.stats=on: the per-stage counters' reader, a C client of S-CMD (plan/22 section 6, step 1).

   GET 0x96 with request length 14, [7] = page: reply length 16, [6] = 'E', [7] = the page, [8..19] = 12 bytes:
     page 0: idle count, channel + 1 (0 none yet, 0xFF none free), MOTION edges handled (u16), eager reads requested (u16), eager reads run (u16),
             bursts started by them (u16), their decodes (u16)
     page 1: those decodes with motion (u16), regular decodes (u16), requests merged into a regular read (u16), in-flight flag, armed (our
             INTEN bit), the saved period / request flag (u16), the eager mark, click reports that waited for the button queue (click-core)
     page 2 (with click-core): left presses / releases reported, right presses / releases (u8 each), presses held by the landing window,
             pair vetoes, the logical state of left / right (0 released, 1 pressed, 2 vetoed), the contacts now (bit 0 left NC, 1 left NO,
             2 right NC, 3 right NO; pressed = NC 1, NO 0), the release-fallback bytes, the edge flag | the core's lock << 4
     page 3 (with click-core): button reports re-sent, of those the radio queue still full, the mask wanted / last sent, the transport
             (1 wireless), the link's ready flags (0x2300B20E, +1), 0...
   Anything else: -1 (not ours). Command path only. */
#include <stdint.h>

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define S8(o)  R8(EW_STATS + (o))

static void put(uint8_t *d, uint32_t o, uint32_t n)
{
    for (uint32_t i = 0; i < n; i++)
        d[i] = S8(o + i);
}

#ifdef EW_CK
/* the mask the host should have, as click_glue.c report_retry works it out (the last mask sent, the owned buttons' bits from click-core's state) */
static uint8_t want_mask(void)
{
    uint32_t own = 0, mine = 0, prof = R8(EW_PROFILE);
    for (uint32_t b = 0; b < 2; b++) {
        if (!((EW_OWN >> b) & 1))
            continue;
        uintptr_t e = EW_PROFTAB + 7 * prof + 16 * (b + 2);
        uint32_t fn = R8(e + 4);
        if (R8(e + 2) != 1 || fn == 0 || fn > 8)
            continue;
        own |= 1u << (fn - 1);
        if (R8(EW_CKS + b) == 1)
            mine |= 1u << (fn - 1);
    }
    uint8_t sent = R8(EW_SENT);
    return (uint8_t)((sent & ~own) | mine);
}
#endif

__attribute__((used)) int ew_stats_get(uint8_t *pkt)
{
    if (pkt[3] != 14)
        return -1;
    uint32_t page = pkt[7];
    uint8_t *d = pkt + 8;
    if (page == 0) {
        d[0] = S8(EW_IDLE);
        d[1] = S8(EW_CH);
        put(d + 2, EW_NEDGE, 4);
        put(d + 6, EW_SC, 6);
    } else if (page == 1) {
        put(d, EW_SC + 6, 7);
        uint32_t ch = (uint32_t)S8(EW_CH) - 1;
        d[7] = ch < 8 ? (uint8_t)((R32(EW_GPIOTE + EW_INTENSET) >> ch) & 1) : 0;
        put(d + 8, EW_SAVED, 2);
        d[10] = S8(EW_EAGER_OFF);
#ifdef EW_QFULL
        d[11] = S8(EW_QFULL);                   /* click-core: click reports that waited for room in the button queue (u8, saturating) */
#else
        d[11] = 0;
#endif
#ifdef EW_CK
    } else if (page == 2) {                     /* click-core: its counters, its logical state per button, the contacts now */
        put(d, EW_CK - EW_STATS, 6);
        d[6] = R8(EW_CKS);
        d[7] = R8(EW_CKS + 1);
        uint32_t p0 = R32(EW_P0IN), p2 = R32(EW_P2IN);
        d[8] = (uint8_t)(((p0 >> EW_NC0) & 1) | ((p0 >> EW_NO0) & 1) << 1 | ((p2 >> EW_NC1) & 1) << 2 | ((p2 >> EW_NO1) & 1) << 3);
        d[9] = R8(EW_CKS - 4);                  /* left / right release-fallback byte (bit 7 NO reached, bit 6 hold-off, bits 0..5 count) */
        d[10] = R8(EW_CKS - 3);
        d[11] = (uint8_t)(R8(EW_CKS + 4) | R8(EW_CKS + 5) << 4);   /* the edge flag | the core's lock (1 = busy) << 4 */
    } else if (page == 3) {                     /* the button report's delivery: re-sends, of those still failing, the mask wanted / last sent,
                                                   the transport (1 wireless), the link's two ready flags */
        d[0] = R8(EW_CK + 6);
        d[1] = R8(EW_CK + 7);
        d[2] = want_mask();
        d[3] = R8(EW_SENT);
        d[4] = R8(EW_TRANSPORT);
        d[5] = R8(EW_LINK);
        d[6] = R8(EW_LINK + 1);
#ifdef EW_SPY
        d[7] = R8(EW_SPY);                      /* the send spy: OR of every button mask sent through the veneer, OR of the macro mask, */
        d[8] = R8(EW_SPY + 1);                  /* button sends with bits beyond left / right, button sends seen (u8, saturating) */
        d[9] = R8(EW_SPY + 2);
        d[10] = R8(EW_SPY + 3);
        d[11] = 0;
#else
        d[7] = d[8] = d[9] = d[10] = d[11] = 0;
#endif
#endif
#ifdef EW_BT
    } else if (page == 4) {                     /* buttons: its counters, its state per button, the slam window, the contacts now */
        put(d, EW_BTS - EW_STATS, 8);
        d[8] = R8(EW_BT);
        d[9] = R8(EW_BT + 1);
        uint32_t live = 0;
        for (uint32_t k = 0; k < 4; k++)
            live += (uint32_t)R8(EW_BT + 4 + k) - 1 < 8;
        d[10] = (uint8_t)(R8(EW_ASH) | R8(EW_ASR) << 1 | live << 4);   /* the window, a real lift, the contacts with an edge channel << 4 */
        uint32_t p0 = R32(EW_P0IN), p2 = R32(EW_P2IN);
        d[11] = (uint8_t)(((p0 >> EW_NC0) & 1) | ((p0 >> EW_NO0) & 1) << 1 | ((p2 >> EW_NC1) & 1) << 2 | ((p2 >> EW_NO1) & 1) << 3);
#endif
    } else {
        return -1;
    }
    pkt[6] = 'E';
    return 16;
}
