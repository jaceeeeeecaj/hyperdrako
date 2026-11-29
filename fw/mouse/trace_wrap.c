/* trace_wrap.c -- the trace points around the hot-path functions that stay stock's (plan/27): each wrapper takes every reference to the stock function
   (src/mouse_build.py: wraps) and records what our C records inline (fw/motion/mouse_motion.c, TR), so stock's and our code are measured alike.
   Every wrapper passes all four argument registers on (stock's spi_burst takes its fill byte in r2, beyond what its callers' C would declare).
   TRW_<name> selects a wrapper; orig_<address> is the stock function. In flash (not the RAM code): stock's RAM layout stays as it is; the cost is one
   flash fetch per wrapped call, on the stock side only. */
#include "../motion/trace.h"
typedef u32 w;
#define WRAP_V(n, a, id) extern void orig_##a(void); __attribute__((used)) void trw_##n(void) { TR(id, 0); orig_##a(); }
#if TRW_read_isr
WRAP_V(read_isr, 0e06c0a8, TR_READ)
#endif
#if TRW_spi_end_isr
WRAP_V(spi_end_isr, 0e06ba8c, TR_SPIEND)
#endif
#if TRW_slot_timer
extern void orig_23003230(void);
__attribute__((used)) void trw_slot_timer(void)
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    TRX(TR_SLOT, (t[0x14C / 4] ? 1 : 0) | (t[0x150 / 4] ? 2 : 0) | (t[0x154 / 4] ? 4 : 0) | (t[0x158 / 4] ? 8 : 0));
    orig_23003230();
}
#endif
#if TRW_radio_irq
WRAP_V(radio_irq, 23001e58, TR_RADIO)
#endif
#if TRW_spi_burst
extern int orig_0e06bf3c(w, w, w, w);
__attribute__((used)) int trw_spi_burst(w reg, w n, w c, w d) { int r = orig_0e06bf3c(reg, n, c, d); if (r) TR(TR_BURST, n); return r; }
#endif
#if TRW_paw_decode
extern w orig_0e07ca04(const volatile u8 *, w, w, w);
__attribute__((used)) w trw_paw_decode(const volatile u8 *b, w n, w c, w d)
{
    if (b && n) {
        TR(TR_DECODE, b[0]);
        int cx = *(const volatile short *)(b + 2), cy = *(const volatile short *)(b + 4), cm = (cx < 0 ? -cx : cx) + (cy < 0 ? -cy : cy);
        TR(TR_CNT, cm > 255 ? 255 : cm);                   /* (the read's counts, as fw/motion/mouse_motion.c paw_decode records them) */
    }
    return orig_0e07ca04(b, n, c, d);
}
#endif
#if TRW_motion_cb
extern void orig_0e0705f8(const volatile u8 *, w, w, w);
__attribute__((used)) void trw_motion_cb(const volatile u8 *s, w b, w c, w d) { TR(TR_MCB_IN, (s[0] ? 1 : 0) | (s[1] ? 2 : 0)); orig_0e0705f8(s, b, c, d); TR(TR_MCB_OUT, 0); }
#endif
#if TRW_q_put
extern int orig_23003458(w, const u8 *, w, w);
__attribute__((used)) int trw_q_put(w i, const u8 *d, w n, w x) { int r = orig_23003458(i, d, n, x); TR(TR_QPUT, i | (r ? 0x10 : 0)); return r; }
#endif
#if TRW_q_get
extern int orig_230034cc(w, u8 *, w, w);
__attribute__((used)) int trw_q_get(w i, u8 *d, w n, w x) { int r = orig_230034cc(i, d, n, x); TR(TR_QGET, i | (r ? 0x10 : 0)); return r; }
#endif
#if TRW_frame_build
extern int orig_23002bc4(u8 *, w, w, w);
__attribute__((used)) int trw_frame_build(u8 *o, w b, w c, w d) { int r = orig_23002bc4(o, b, c, d); TR(TR_FRAME, r); return r; }
#endif
