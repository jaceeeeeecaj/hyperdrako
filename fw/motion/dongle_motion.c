/* dongle_motion.c -- the dongle's motion path, stock v01.09.02.05 behaviour in our C (plan/24 step 0, read 2026-11-24): frame dispatcher,
   message to the protocol thread, report builder, HID report rings, submit / IN-complete, SOF callback, ACK payload. See mouse_motion.c. */
#include "m33.h"
#include "trace.h"                                          /* (plan/27: the dongle's points; ids: 1 ADDRESS, 2 END (arg: link state), 3 frame (arg: its header:
                                                               type | fin << 3 | seq << 4), 4 slot miss, 5 slot boundary, 6 report submitted, 7 IN complete, 8 SOF, 9 ACK payload) */
#ifdef MOD_GRID125                                         /* plan/29: every rate below 4 kHz on 4 kHz's radio (the 125 us grid; the reads, the host's rate: the mouse's own, the code kept in 0x2300841D).
                                                              In flash (far_: the connect path, not hot; the RAM code is full with the trace) */
__attribute__((used, noinline)) void far_rate(u32 a) { EXT(0x23001700, void (*)(u32))(a == 0x20 || a == 0x10 || a == 0x08 || a == 0x04 || a == 0x02 || a == 0x01 ? 0x40u : a); }   /* (every rate below 4 kHz: 2 k, 1 k (0x10 and 0x01), 500, 250, 125 Hz) */
#define RATE_SET(a) far_rate(a)
#else
#define RATE_SET(a) EXT(0x23001700, void (*)(u32))(a)
#endif
#ifdef MOD_USBDIRECT
int ud_is_on(void);
void ud_put(const u8 *r);
#endif
#ifdef MOD_PLL
int pl_on(void);
int pl_frame(u32 arg);
void pl_apply(void);
u32 pl_code(void);
void pl_taken(void);
void pl_cap(u32 v);
#endif
/* modules (fw/dongle) */
#ifdef MOD_CHANSET
extern int chanset_single(void);
#endif

/* off the hot path: stock's memcpy (in flash), as stock */
#define copy_cold(d, s, n) EXT(0x0E0C3076, void (*)(volatile void *, const volatile void *, u32))((d), (s), (n))

#ifdef MOTION_IMAGE
#define RING_PUT EXT(0x23000B74, int (*)(u32, const u8 *, u32))
#else
#define RING_PUT ring_put
#endif
/* ---- rings: 0x280 bytes each from 0x23005DDC: full, empty, head, tail, capacity, slot size, then 25-byte slots at +12 (length, -, data) */
#define RING(i) ((volatile u8 *)(uintptr_t)(0x23005DDCu + 0x280u * (i)))
/* the radio's queues (received frames, downlink): the same layout, data at slot + 1 */
#define RQ(i) ((volatile u8 *)(uintptr_t)(0x23006FC4u + 0x280u * (i)))
#define BUSY 0x23006D4Cu

INL void adv(volatile u8 *q, u32 from, u32 other, u32 set, u32 clr)
{
    u8 n = (u8)(q[from] + 1);
    if (q[4] <= n)
        n = 0;
    q[from] = n;
    if (q[other] == n)
        q[set] = 1;
    q[clr] = 0;
}

/* 0x23000B74. Deviation: stock returns with basepri still raised when the entry does not fit its slot (n >= ring[5]); this unlocks. */
__attribute__((used, noinline)) int ring_put(u32 i, const u8 *d, u32 n)
{
    if (!d || !n)
        return 0;
    volatile u8 *q = RING(i);
    u32 k = irq_lock();
    int ok = 0;
    if (!q[0] && q[5] > n) {
        volatile u8 *s = q + 12 + 25u * q[2];
        copy(s + 2, d, n);
        s[0] = (u8)n;
        PUBLISH();
        adv(q, 2, 3, 0, 1);
        ok = 1;
    }
    irq_unlock(k);
    return ok;
}

/* 0x23000C04 (no lock, as stock) */
__attribute__((used, noinline)) int ring_peek(u32 i, u8 *d)
{
    if (!d)
        return 0;
    volatile u8 *q = RING(i);
    if (q[1])
        return 0;
    volatile u8 *s = q + 12 + 25u * q[3];
    d[0] = s[0];
    copy(d + 2, s + 2, s[0]);
    return 1;
}

/* 0x23000C4C (no lock, as stock) */
__attribute__((used)) int ring_pop(u32 i)
{
    volatile u8 *q = RING(i);
    if (q[1])
        return 0;
    adv(q, 3, 2, 1, 0);
    return 1;
}

/* 0x0E0B4D50: the next entry's data (at slot + 1) and length, removed */
__attribute__((used)) int ring_take(u32 i, u8 *d, u8 *len)
{
    if (!d || !len)
        return 0;
    volatile u8 *q = RQ(i);
    u32 k = irq_lock();
    int ok = 0;
    if (!q[1]) {
        volatile u8 *s = q + 12 + 25u * q[3];
        *len = s[0];
        copy(d, s + 1, s[0]);
        PUBLISH();
        adv(q, 3, 2, 1, 0);
        ok = 1;
    }
    irq_unlock(k);
    return ok;
}

/* 0x230007A0 */
__attribute__((used, noinline)) int push_msg(u32 type, const u8 *d, u32 n)
{
    if (!d || !n)
        return 0;
    u8 *m = EXT(0x0E0BCFE8, u8 *(*)(u32))(0x18);
    if (!m)
        return 0;
    clear(m + 6, 0x12);
    m[4] = (u8)n;
    m[5] = (u8)type;
    copy(m + 6, d, n >= 16 ? 16 : n);
    EXT(0x0E0C29CE, void (*)(u32, u8 *))(0x23004124, m);
    return 1;
}

/* 0x230016C8 */
__attribute__((used)) u32 frame_get(u8 **to)
{
    if (!a_load(0x23006E18))
        return 3;
    if (!to)
        return 5;
    if (!R8(0x23006E1C))
        return 7;
    #ifdef MOTION_IMAGE
    return EXT(0x0E0B4D50, int (*)(u32, u8 *, u8 *))(0, *to + 1, *to) ? 1 : 6;
#else
    return ring_take(0, *to + 1, *to) ? 1 : 6;
#endif
}

#define MOV4(d, s) (((struct un32 *)(uintptr_t)(d))->v = ((const struct un32 *)(uintptr_t)(s))->v)
#define LINKED R8(0x23008152)
/* 0x230007EC: a whole long message */
#define LONG_MSG EXT(0x230007EC, void (*)(u32, const u8 *, u32))

static FAR u32 far_gather(u32 type, u32 cnt, u8 *dst, const u8 *b, u32 n, u32 fin, u32 seq)
{
    if (!fin) {
        if (seq == 1)
            R8(cnt) = 0;
        u32 c = R8(cnt);
        copy_cold(dst + 1 + c, b + 2, n);
        R8(cnt) = (u8)(c + n);
        return 1;
    }
    u32 c = R8(cnt);
    copy_cold(dst + 1 + c, b + 2, n);
    R8(cnt) = 0;
    if (!LINKED)
        return 2;
    u32 t = (u8)(c + n);
    if (t)
        LONG_MSG(type, dst + 1, t);
    return 1;
}

static FAR void far_case5(const u8 *b, u32 n, u32 fin, u32 seq)
{
    u8 *dst = (u8 *)0x23008361;
    if (!fin && seq == 1)
        R8(0x2300835E) = 0;
    u32 c = R8(0x2300835E);
    copy_cold(dst + c, b + 2, n);
    R8(0x2300835E) = (u8)(c + n);
    if (fin) {
        EXT(0x0E0B22FC, void (*)(u8 *, u32))(dst, (u8)(c + n));
        clear(dst, R8(0x2300835E));
    }
}

static inline __attribute__((always_inline)) void motion_report(const u8 *b, u32 n, u8 *out)   /* a motion frame ([n, header, payload]) -> the HID report */
{
    union { u8 b[8]; u16 h[4]; u32 w[2]; } e;
    e.w[0] = e.w[1] = 0;
    u32 v = b[2];
    e.b[0] = v & 0x1F;
    if (n != 1) {
        u32 w = v >> 6, dir = v >> 5 & 1;
        if (w == 1)
            e.b[1] = dir ? 1 : 0xFF;
        else if (w == 2)
            e.b[1] = dir ? 2 : 0xFE;
        e.h[1] = ((const struct un16 *)(b + 3))->v;
        e.h[2] = ((const struct un16 *)(b + 5))->v;
    }
    ((struct un32 *)out)->v = e.w[0];
    ((struct un32 *)(out + 4))->v = e.w[1];
}

#ifdef MOD_ABS
/* --abs (2026-12-05, with --pll; the mouse built with --abs too): a motion frame with header bit 3 carries the mouse's running totals
   (16-bit, wrapping); the report gets total - baseline and the baseline moves. The baseline is 0 at each connect (the mouse starts its
   totals at 0 when it takes the 0xAE this receiver sends, fw/dongle/pll.c); a duplicate gives 0; a step of 16384 or more is a resync
   (0 reported). Relative frames (bit 3 clear) pass as before. */
static volatile u16 ab_bx, ab_by;
#define AB_RESET() (ab_bx = ab_by = 0)
static inline __attribute__((always_inline)) void ab_delta(u8 *e)
{
    u16 tx = (u16)(e[2] | e[3] << 8), ty = (u16)(e[4] | e[5] << 8);
    s32 dx = (s16)(u16)(tx - ab_bx), dy = (s16)(u16)(ty - ab_by);
    ab_bx = tx;
    ab_by = ty;
    if (dx >= 16384 || dx <= -16384 || dy >= 16384 || dy <= -16384)
        dx = dy = 0;
    e[2] = (u8)dx; e[3] = (u8)(dx >> 8); e[4] = (u8)dy; e[5] = (u8)(dy >> 8);
}
#else
#define AB_RESET() ((void)0)
#endif
#ifdef MOD_DISPLAY                                         /* the dock screen's inactivity timeout (out/display/host.c act_check): the mouse's input reports with content
                                                              (buttons held, wheel or motion) counted in rx_dispatch, published to the screen core's mailbox line 0 from hid_sof */
volatile u32 act_n, act_k, act_last;                     /* (not static: work/dongle_native_check.py masks them by name) */
#define ACT_MAGIC 0x31544341u                              /* "ACT1": mailbox line 0 word 5; word 6 the count */
#define ACT_EVERY 1024u                                    /* SOFs between two looks (~128 ms at high speed) */
static void act_pub(void)                                  /* (the usbd thread, not an interrupt: three global-RAM accesses ~8 times a second, only while the count moves) */
{
    if (++act_k < ACT_EVERY)
        return;
    act_k = 0;
    u32 n = act_n;
    if (n == act_last)
        return;
    act_last = n;
    volatile u32 *l0 = (volatile u32 *)0x2F0BFE00u;
    l0[6] = n;
    l0[5] = ACT_MAGIC;
    EXT(0x0E0B87DC, void (*)(volatile void *, u32))(l0, 32);   /* (the cache clean the relay and the stock status write use) */
}
#endif
/* 0x23000CD4: one received frame, in the EGU interrupt */
#ifdef MOD_PLL
extern volatile u32 pl_due;
static __attribute__((noinline)) u32 rx_dispatch_b(void);
#ifdef MOD_TRACE
/* plan/48 step 1, trace builds only: how late this dispatch starts after the frame's CRCOK (TIMER021 CAPTURE[3], 16 ticks per us, pll.c),
   every frame as event 25 (arg: ticks); past LATE_T the context it interrupted: the thread's stacked PC (23) and LR (24) from PSP, the
   interrupts active (26: NVIC IABR half-word index << 16 | its bits, per half-word with any; this one's EGU included), then the slip trigger (reason 4).
   A thread that held the interrupts off (BASEPRI) shows as the PC just after its unlock. Addresses as 24 bits: flash - 0x0E000000, RAM code
   0x800000 | low 20 bits, anything else 0xFFFFFF. */
#define LATE_T (16u * 22u)
void dtr_trigger(u32 why);
static u32 pc24(u32 a)
{
    return a >= 0x0E000000u && a < 0x0E100000u ? a - 0x0E000000u : a >= 0x23000000u && a < 0x23100000u ? 0x800000u | (a & 0xFFFFFu) : 0xFFFFFFu;
}
static void late_probe(void)
{
    if (!TR_REC(tr_state))
        return;
    R32(0x53029000u + 0x048) = 1;                          /* TIMER021 CAPTURE[2]: now (pl_frame takes its own again) */
    u32 d = R32(0x53029000u + 0x548) - R32(0x53029000u + 0x54C);
    if (d > 16u * 400u)
        return;                                            /* (no fresh CRCOK) */
    TR(25, d);
    if (d < LATE_T)
        return;
    u32 psp;
    __asm__ volatile("mrs %0, psp" : "=r"(psp));
    u32 pc = 0, lr = 0;
    if (!(psp & 3) && psp >= 0x23000000u && psp + 32 <= 0x23040000u) {
        pc = ((volatile u32 *)(uintptr_t)psp)[6];
        lr = ((volatile u32 *)(uintptr_t)psp)[5];
    }
    TR(23, pc24(pc));
    TR(24, pc24(lr));
    for (u32 k = 0; k < 16; k++) {                         /* (half-words of NVIC IABR: arg = half-word index << 16 | its bits; IRQ = index * 16 + bit) */
        u32 v = R32(0xE000E300u + 4 * k);
        if (v & 0xFFFFu)
            TR(26, (2 * k) << 16 | (v & 0xFFFFu));
        if (v >> 16)
            TR(26, (2 * k + 1) << 16 | v >> 16);
    }
    dtr_trigger(4);
}
#endif
__attribute__((used)) u32 rx_dispatch(void)               /* plan/38: the frame first (the report armed), then the PLL's measure of it (pl_frame), off the report's path */
{
#ifdef MOD_TRACE
    late_probe();
#endif
    u32 r = rx_dispatch_b(), a = pl_due;
    if (a) {
        pl_due = 0;
        pl_frame(a & 0xFF);
    }
    return r;
}
static __attribute__((noinline)) u32 rx_dispatch_b(void)
#else
__attribute__((used)) u32 rx_dispatch(void)
#endif
{
    u8 b[28], *p = b;
    if (frame_get(&p) != 1)
        return 1;
    u32 h = b[1], n = (u8)(b[0] - 1), fin = h >> 3 & 1, seq = h >> 4;
    TR(3, h);
    switch (h & 7) {
    case 2: {                                              /* motion: buttons | wheel direction, count | dx dy */
        union { u8 b[8]; u32 w[2]; } e;
        motion_report(b, n, e.b);
#ifdef MOD_ABS
        if (h & 8)
            ab_delta(e.b);                                 /* (totals -> the delta since the last frame) */
#endif
#ifdef MOD_DISPLAY
        if (e.w[0] | e.w[1])
            act_n++;                                       /* (the dock screen's inactivity timeout: act_pub; after ab_delta: a delta, not the totals) */
#endif
        if (!LINKED)
            return 2;
#ifdef MOD_USBDIRECT                                       /* plan/30: into the state, armed on the USB clock (fw/dongle/usbdirect.c) */
        if (ud_is_on()) {
            ud_put(e.b);
            return 1;
        }
#endif
        push_msg(2, e.b, 8);
        return 1;
    }
    case 3:
        return far_gather(3, 0x2300835F, (u8 *)0x230083B1, b, n, fin, seq);
    case 4:
        return far_gather(4, 0x23008360, (u8 *)0x230083A5, b, n, fin, seq);
    case 5:
        far_case5(b, n, fin, seq);
        return 1;
    case 6:
        if (!LINKED)
            return 2;
        if (n)
            LONG_MSG(6, b + 2, n);
        return 1;
    default:
        return 1;
    }
}

/* the messages other than motion, in chunks to ring 4 */
static FAR int far_chunks(u32 type, const u8 *d, u32 len)
{
    u8 r[16] __attribute__((aligned(4)));
    u32 size = type == 5 || type == 7 ? 12 : 8, id = type == 5 ? 1 : type == 3 ? 5 : type;
    u32 last = (u16)((len + size - 1) / size - 1), i = 0;
    do {
        u32 n = size;
        clear(r, 16);
        r[0] = (u8)id;
        if ((u16)i == last) {
            n = len;
            r[0] = (u8)(id | 0x80);
        }
        copy_cold(r + 2, d, n);
        r[14] = (u8)(n + 2);
        if (!RING_PUT(4, r, 16))
            return 0;
        i++;
        d += n;
        len = (u16)(len - n);
    } while ((u16)i <= last);
    return 1;
}

/* 0x23000898: a message to a HID report ring (2 motion; the others ring 4) */
__attribute__((used)) int report_build(u32 type, const u8 *d, u32 len)
{
    if (!d || type - 2 > 5)
        return 0;
    if (type == 2) {
        u8 r[16] __attribute__((aligned(4)));
        clear(r, 16);
        r[0] = 3;
        copy(r + 2, d, 8);
        r[14] = 10;
        if (!RING_PUT(2, r, 16))
            return 0;
    } else {
        if (!far_chunks(type, d, len))
            return 0;
        if (type == 4)
            return 1;
    }
    EXT(0x0E0B1DCC, void (*)(void))();
    return 1;
}

/* 0x23000C88 */
__attribute__((used)) u32 report_submit(const u8 *r, u32 n)
{
    TR(6, n);
    if (!r)
        return 0xFF;
    if (a_load(BUSY) == 1)
        return 0xFE;
    a_set(BUSY, 1);
    u32 e = EXT(0x0E0BFF3C, u32 (*)(u32, u32, const u8 *))(R32(0x2300296C), (u16)n, r);
    if (e)
        a_set(BUSY, 0);
    return e;
}

/* 0x23000838: the previous report left the bus: the next one */
__attribute__((used)) u32 hid_in_complete(void)
{
    TR(7, 0);
    if (a_load(BUSY) != 1)
        return 0;
    ring_pop(2);
    if (!ring_peek(2, (u8 *)0x23008037)) {
        a_set(BUSY, 0);
        return 0;
    }
    u8 *r = (u8 *)0x23005DC8;
    u32 w0 = ((struct un32 *)0x2300803B)->v, w1 = ((struct un32 *)0x2300803F)->v;
    ((u32 *)r)[0] = w0;
    ((u32 *)r)[1] = w1;
    a_set(BUSY, 0);
    if (report_submit(r, 8))
        return 1;
    R8(0x230080B4) = r[0];
    return 0;
}

/* 0x23001908: start of frame (usbd thread): the SOF-sync timer's capture and its start-up states 1, 2, 3 */
__attribute__((used)) void hid_sof(void)
{
    TR(8, (R32(0x2F700808u) >> 8) & 0x3FFFu);              /* (the SOF's microframe number, DSTS.SOFFN: the mouse traces the same numbers, plan/37) */
#ifdef MOD_DISPLAY
    act_pub();
#endif
    volatile u32 *t = (volatile u32 *)0x5F9A3000;
    if (!R8(0x230083C5))
        return;
    if (R8(0x230083C2) == 3) {
#ifdef MOD_SOF                                             /* module sof: the SOF interrupt captured them (fw/dongle/servo.c) */
        R8(0x230083C0) = (u8)t[0x548 / 4];
        R8(0x230083C1) = (u8)t[0x544 / 4];
#else
        t[0x40 / 4] = 1;
        R8(0x230083C0) = R8(0x230083C1);
        R8(0x230083C1) = (u8)t[0x540 / 4];
#endif
    }
    if (!R8(0x230083C4))
        return;
    u16 c = (u16)(R16(0x23008004) + 1);
    R16(0x23008004) = c;
    if (c <= 0x40)
        return;
    u32 s = R8(0x230083C2);
    if (s == 1) {
        t[0xC / 4] = s;
        R8(0x230083C2) = 2;
        return;
    }
    if (R8(0x230083C2) != 2)
        return;
    t[0x40 / 4] = 1;
    u32 p;
    if (t[0x540 / 4] > 0x7A && t[0x540 / 4] <= 0x7F) {
        p = 0xFA;                                          /* high speed: 125 us between SOFs, a 250 us period */
    } else if (t[0x540 / 4] > 0x3E5 && t[0x540 / 4] <= 0x3EA) {
        p = 0x3E8;                                         /* full speed */
    } else {
        R8(0x230083C2) = 1;
        return;
    }
    t[0xC / 4] = 1;
    t[0x54C / 4] = p;
    t[0x200 / 4] = 8;
    R8(0x230083C2) = 3;
    R8(0x230083C4) = 0;
    R8(0x230083C3) = 1;
}

/* 0x230015C4: the ACK's payload: a grid correction, a downlink message, or the plain 0xA8 */
__attribute__((used)) void ack_payload(u8 *o)
{
    TR(9, 0);
    volatile u8 *q = RQ(1);
    u32 n = 0;
    o[0] = 1;
    if (R8(0x2300841C)) {
#ifdef MOD_PLL
        o[2] = (u8)pl_code();                              /* (0xAB: the loop's signed fine step; 0xAA: stock's) */
#else
        o[2] = 0xAA;
#endif
        o[3] = R8(0x2300841B);
        o[0] = 3;
        return;
    }
    if (q[0]) {
        n = (u8)(q[4] - 1);
    } else if (!q[1]) {
        int c = q[4];
        n = (u8)((c + q[2] - q[3]) % c);
    }
    if (n) {
        copy_cold(o + 2, q + 12 + 25u * q[3], 5);
        o[0] = (u8)(o[0] + 5);
    } else {
        o[2] = 0xA8;
        o[0] = (u8)(o[0] + 1);
    }
}

/* ======== the radio: interrupt (vector 44), slot timer (vector 40) */
#define RAD(o) R32(0x5302C000 + (o))
#define TMR(o) R32(0x53028000 + (o))
#define DPPI_SET R32(0x53022504)
#define DPPI_CLR R32(0x53022508)
#define HB 0x23006E18u                                     /* link state block: +4 up, +5, +8 pairing, +189 state; +109 the received frame, +149 the ACK */
#define PERIOD R16(0x2300801A)                             /* the mouse's slot period */
#define WINDOW R16(0x23008018)                             /* the receive slot */
#define SLOTCNT R32(0x23006FA8)
#define SLOTLIM R32(0x23006FA4)

static __attribute__((noinline)) void set_channel(u32 ch)  /* 0x23000FD0 */
{
    volatile u32 *r = (volatile u32 *)0x5302C000;
    BASE(r);
    r[0x70C / 4] &= ~0x80000000u;
    r[0x708 / 4] = ch;
    r[0x7C / 4] = 1;
}

static __attribute__((noinline)) void set_slot(u32 p)      /* CC3 = the slot's end, CC2 20 us before it */
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    t[0x54C / 4] = p;
    t[0x548 / 4] = t[0x54C / 4] - 0x14;
}

static __attribute__((noinline)) u32 timer_now(void)
{
    TMR(0x54) = 1;
    return TMR(0x554);
}

/* state 1: a search / pairing request from a mouse */
static void rx_search(volatile u8 *h)
{
    if (RAD(0xE0C) != 1 || RAD(0xE10) != R8(0x23008417)) {
        RAD(0xC) = 1;
        DPPI_SET = 4;
        return;
    }
    copy_cold(h + 0x49, h + 0x89, h[0x89] + 1u);
    u32 id = R32(HB + 0x48) & 0xFFFF00;
    if (h[8]) {
        if (id != 0xDA0A00)
            return;
        R8(0x23008415) = 0;
        u32 a = h[0x4B];
        R8(0x23008414) = 0;
        u32 v = __builtin_bswap16(*(volatile u16 *)(h + 0x50));
        R8(0x2300841D) = (u8)a;
        RATE_SET(a);
        u8 sub = h[0x52];
        MOV4(0x23008410, h + 0x4C);
        R16(0x23008014) = (u16)v;
        R8(0x23008420) = sub;
#ifdef MOD_PLL
        pl_cap(h[0x53]);                                   /* (the full connect's spare byte: the mouse's plan/31 capability) */
        AB_RESET();
#endif
        u32 n = EXT(0x0E0BD63C, u32 (*)(u32))(0x23008410); /* CRC of the mouse's address: where in the 39-channel table to start */
        const volatile u8 *tab = (const volatile u8 *)0x23002E80;
        volatile u8 *c = (volatile u8 *)0x23002EA7;
        BASE(tab);
        BASE(c);
        u32 m = R8(0x23006DE6);
        if (m == 0) {
            c[0] = tab[n % 39];
            c[1] = tab[(n + 20) % 39];
        } else if (m == 1) {
            c[2] = tab[(n + 10) % 39];
            c[3] = tab[(n + 30) % 39];
        }
        EXT(0x23000E90, void (*)(void))();                 /* a new hop list */
        h[0xA] = 0xAD;
        h[0xB] = R8(0x23006DE6);
        MOV4(h + 0xC, 0x230083C6);
        h[0x10] = R8(0x230083CA);
        h[9] = 0xB;
        MOV4(h + 0x89, h + 9);
        MOV4(h + 0x8D, h + 0xD);
        MOV4(h + 0x91, h + 0x11);
        h[0x189] = 3;
        RAD(0x710) = 0x1C;
        RAD(0x400) |= 1;
        RAD(0xED0) = HB + 0x89;
        RAD(0) = 1;
        R8(0x2300800A) = 0;
        R8(0x23008423) = R8(0x230083C6);
    } else {
        if (id != 0xDA0300)
            return;
        RAD(0x710) = 0x1C;
        h[0xA] = 0xAD;
        MOV4(h + 0xB, 0x230083C6);
        h[0xF] = R8(0x230083CA);
        h[9] = 0xA;
        MOV4(h + 0x89, h + 9);
        MOV4(h + 0x8D, h + 0xD);
        *(u16 *)(h + 0x91) = *(volatile u16 *)(h + 0x11);
        h[0x93] = h[0x13];
        RAD(0) = 1;
        RAD(0x400) |= 1;
        RAD(0xED0) = HB + 0x89;
        h[0x189] = 3;
        R8(0x2300800A) = 0;
        u32 a = h[0x4B];
        R8(0x23008423) = R8(0x230083C6);
        R8(0x2300840D) = 1;
#ifdef MOD_PLL
        pl_cap(h[0x4C]);                                   /* (the short connect's third byte: the mouse's plan/31 capability) */
        AB_RESET();
#endif
        R8(0x2300841D) = (u8)a;
        RATE_SET(a);
    }
}

static __attribute__((noinline)) int servo_step(void)      /* two in a row, then the correction counts */
{
    u32 n = (u8)(R8(0x2300841A) + 1);
    R8(0x2300841A) = (u8)n;
    return n > 1;
}

/* the SOF servo: the frame's arrival against the last SOF captures (both mod 256); sets the 0xAA byte of the next ACKs */
static void servo(u32 pend)
{
    volatile u8 *c = (volatile u8 *)0x230083BF;            /* +0 arrival, +1 previous SOF, +2 last SOF */
    BASE(c);
    if (c[2] == 0xFF) {
        R8(0x2300841B) = 0x32;
        R8(0x2300841C) = 1;
        return;
    }
    u32 a = c[2], b = c[1];
    u32 x = c[2], y = c[1];
    if (a < b)
        x -= 6;
    u32 d = (u8)(x - y);
    if (d - 0x78 <= 0xA) {
        a = c[0];
        b = c[2];
        x = c[0];
        y = c[2];
        if (a < b)
            x -= 6;
        u32 f = (u8)(x - y);
        if (f <= 0x7C) {
            if (f > 0x5E) {
                if (servo_step()) {
                    R8(0x2300841B) = 0x28;
                    R8(0x2300841C) = 1;
                    R8(0x2300841A) = 0;
                }
            } else if (f > 0x4A) {
                if (servo_step()) {
                    R8(0x2300841B) = (u8)(0xC8 - f);
                    R8(0x2300841C) = 1;
                    R8(0x2300841A) = 0;
                }
            } else {
                if (pend)
                    R8(0x2300841C) = 0;
                R8(0x2300841A) = 0;
            }
        }
    }
    c[2] = 0xFF;
}

#ifdef MOD_SERVO
extern void servo_gate(void);
#endif
static FAR void far_link_up(volatile u8 *h)
{
    if (!h[4]) {                                           /* the link is up */
        h[4] = 1;
        h[5] = 1;
        h[7] = 0;
        a_set(0x23006DC0, 0);
        a_set(0x23006DC4, 1);
        a_set(0x23006DD4, 0);
#ifdef MOD_SERVO                                           /* module servo: also at 4 kHz, by its setting */
        servo_gate();
#else
        if (R8(0x2300841D) == 0x80)
            EXT(0x0E0B4A74, void (*)(void))();
#endif
    }
    if (h[8]) {                                            /* a pairing finished */
        R32(0x23006DE8) = R32(0x23008410);
        R16(0x23006DE2) = R16(0x23008014);
        R8(0x23006DE7) = R8(0x23008420);
        h[8] = 0;
        R32(0x23006FC0) = 0;
        R8(0x23008421) = 9;
        a_set(0x23006DB8, 1);
        a_set(0x23006DC8, 0);
    }
}

#ifdef MOD_PLL
__attribute__((used, noinline)) u32 far_pll(volatile u8 *h, u32 *arg)   /* -> 1: the loop handles the frame (fw/dongle/pll.c), 0: stock's servo. plan/38: pl_frame no
                                                              longer runs here, in the receive path before the frame's dispatch (its 5..12 us there made the first report after a
                                                              pause miss its poll): *arg for it; rx_frame runs it after the dispatch, or at once for a frame not dispatched */
{
    if (!pl_on())
        return 0;
    u32 pend = R8(0x2300841C);
    if (pend && !(((R8(0x23008414) + 1) ^ h[0x10A] >> 1) & 1)) {
        R8(0x2300841C) = 0;                                /* the mouse took the correction */
        R8(0x2300841A) = 0;
        pl_taken();
        pend = 0;
    }
    volatile u8 *q = RQ(1);                                /* a message for the mouse queued (ack_payload's own test): no step now, the message goes first; the vendor
                                                              channel's requests wait on these (2026-11-28: steps every second frame starved it) */
    u32 n = 0;
    if (q[0])
        n = (u8)(q[4] - 1);
    else if (!q[1]) {
        int c = q[4];
        n = (u8)((c + q[2] - q[3]) % c);
    }
    if (!pend && !n)
        pl_apply();                                        /* (after the taken check, which is about the step before; with no message queued, which goes first: a step
                                                              the last frame's pl_frame parked, out with this frame's ACK) */
    u32 meas = h[0x109] == 7 && ((h[0x10B] & 7) == 2 || h[0x10B] == 0xA8);   /* (plan/40: the frames the loop measures: motion, and keep-alives, which the mouse sends on the
                                                              same slot with the same length (7) while idle: the phase stays locked through pauses, so a movement starts in phase) */
    *arg = (pend || n || R8(0x2300841C)) | (meas ? 2u : 0u);   /* (bit 0: a correction pending (pl_apply's included) or a message queued; bit 1: a frame to measure) */
    return 1;
}
volatile u32 pl_due;                                       /* (plan/38: pl_frame's argument | 0x100 for after the frame's dispatch, rx_dispatch below) */
#endif

#if defined(MOD_USBDIRECT) && defined(MOD_HRT)
void ud_hrt_frame(const u8 *r, u32 plarg);
static FAR void far_hrt_motion(volatile u8 *h, u32 n, u32 plarg)   /* (in flash: the RAM code is full; the radio interrupt, a few us) */
{
    u8 b[12];
    union { u8 b[8]; u32 w[2]; } e;
    b[0] = (u8)n;
    copy(b + 1, h + 0x10B, n > 11 ? 11 : n);
    u32 hd = b[1];
    (void)hd;
    TR(3, hd);
    motion_report(b, (u8)(n - 1), e.b);
#ifdef MOD_ABS
    if (hd & 8)
        ab_delta(e.b);                                     /* (totals -> the delta since the last frame) */
#endif
#ifdef MOD_DISPLAY
    if (e.w[0] | e.w[1])
        act_n++;                                           /* (the dock screen's inactivity count, as rx_dispatch's) */
#endif
    ud_hrt_frame(e.b, plarg);
}
#endif

/* a good frame: the ACK, the sequence bits, the frame to the dispatcher (EGU), the link's first frame */
static void rx_frame(volatile u8 *h, u32 again)
{
    copy((void *)(HB + 0x109), (void *)(HB + 0x149), h[0x149] + 1u);
    R8(0x23008418) = 0;
    u32 done = 0;
#ifdef MOD_PLL
    u32 plarg = 0, pldis = 0;
    if (!again)
        done = far_pll(h, &plarg);                         /* plan/31: the slot phase-locked to the SOF instead of stock's servo (in flash: the RAM code is full) */
#endif
    if (!done && R8(0x230083C2) == 3 && !again) {
        u32 pend = R8(0x2300841C);
        if (pend && !(((R8(0x23008414) + 1) ^ h[0x10A] >> 1) & 1)) {
            R8(0x2300841C) = 0;                            /* the mouse took the correction */
            R8(0x2300841A) = 0;
        } else {
            servo(pend);
        }
    }
    ack_payload((u8 *)(HB + 0x149));
    u32 hd = h[0x10A], s = R8(0x23008415);
    u32 fresh = !((hd ^ s) & 1);
    if (fresh)
        R8(0x23008415) = (u8)(s ^ 1);
    u32 m = R8(0x23008414);
    if (!(((m + 1) ^ hd >> 1) & 1)) {
        R8(0x23008414) = (u8)(m ^ 1);
        volatile u8 *q = RQ(1);
        if (!q[1])
            adv(q, 3, 2, 1, 0);
    }
    if (!again) {
        h[0x14A] = (u8)(R8(0x23008415) | R8(0x23008414) << 1);
        h[0x189] = 4;
    }
    SLOTCNT = h[0x10A] >> 2;
    if (fresh) {
        if ((u8)(h[0x10B] + 0x58) > 1 && !R8(0x23006FC4) && h[0x109] > 2) {
            u32 n = (u8)(h[0x109] - 1);
#if defined(MOD_USBDIRECT) && defined(MOD_HRT)
            if ((h[0x10B] & 7) == 2 && LINKED && ud_is_on()) {   /* plan/49: a motion frame straight into usbdirect's state, armed in IRQ 41 (the HRT context, above
                                                              the kernel's lock), not through the EGU, the stock queue and rx_dispatch (behind irq_lock: k_sleep's
                                                              timer reprogramming held it ~13 us, plan/48). The same decode as rx_dispatch's case 2 */
#ifdef MOD_PLL
                far_hrt_motion(h, n, done ? 0x100u | plarg : 0u);
                pldis = done;                              /* (pl_frame: in IRQ 41 after the arm) */
#else
                far_hrt_motion(h, n, 0);
#endif
                goto dispatched;
            }
#endif
            R8(0x230083CD) = (u8)n;
            copy((void *)0x230083CE, h + 0x10B, n);
            PUBLISH();
#ifdef MOD_PLL
            if (done) { pl_due = 0x100 | plarg; pldis = 1; }    /* (before the EGU: its interrupt runs pl_frame after the dispatch) */
#endif
            R32(0x53025000) = 1;
#if defined(MOD_USBDIRECT) && defined(MOD_HRT)
dispatched: __attribute__((unused));
#endif
        }
        if (!R8(0x230083CC))
            R16(0x23008012) = 0;
    }
    if (h[0x10B] == 0xA9 && R8(0x230083CC) != 1)
        R8(0x230083CC) = 1;
#ifdef MOD_PLL
    if (done && !pldis)
        pl_frame(plarg);                                   /* (a frame not dispatched: no report waits for it; the loop's measure at once, as before) */
#endif
    if (!h[4] || h[8])
        far_link_up(h);
}

static void resend_setup(volatile u8 *h)
{
    RAD(0x400) |= 1;
    RAD(0xED0) = HB + 0x149;
    RAD(0) = 1;
    rx_frame(h, 0);
}

/* state 6: something was received in the window: re-anchor the slot to it, accept it if address and CRC agree */
static void rx_window(volatile u8 *h)
{
    TMR(0x54) = 1;
    u32 at = R16(0x23008006);                              /* the slot count at the frame's ADDRESS event */
    u32 again = (R32(HB + 0x148) & 0xFF00FF00u) == 0x02000300u;
    if (again)
        R8(0x23008419) = 1;
    u32 t = TMR(0x554);
    u32 good = RAD(0xE0C);
    if (good == 1)
        good = RAD(0xE10) == R8(0x23008417);
    else
        good = 0;
    t = (u16)(t + at);
    if (PERIOD > t) {                                      /* inside the mouse's own slot */
        if (t <= 0x33) {
            if (R8(0x230083C2) == 3) {
                R32(0x5F9A3040) = 1;
                R8(0x230083BF) = (u8)R32(0x5F9A3540);
            }
            if (good)
                set_slot(PERIOD - 0x13u);
        } else if ((int)t < (int)PERIOD - 0x50) {
            if (good)
                set_slot(PERIOD - at);
        } else if ((int)t >= (int)PERIOD - 0x50) {
            if (again) {
                u32 a = PERIOD, b = PERIOD;
                set_slot(a - t + b);
            } else if (!R8(0x23008419)) {
                RAD(8) = 1;
                if (good)
                    return;
            }
        }
        if (!good) {
            u32 c = SLOTCNT;
            if (c + 1 >= SLOTLIM) {
                SLOTCNT = c - 1;
                R8(0x23008418) = (u8)(R8(0x23008418) + 1);
            }
            return;
        }
    } else {
        if ((int)t < (int)WINDOW - 0x50) {
            u32 v = TMR(0x54C);
            set_slot(v - PERIOD);
            R8(0x23008418) = 0;
        } else if (again) {
            u32 a = WINDOW, b = WINDOW;
            set_slot(a - t + b);
            R8(0x23008418) = 0;
        } else {
            R8(0x23008418) = 0;
            if (!R8(0x23008419))
                return;
        }
        if (!good)
            return;
    }
    if (again) {
        RAD(8) = 1;
        rx_frame(h, 1);
    } else {
        resend_setup(h);
    }
}

/* 0x230019D8: vector 44's body */
__attribute__((used)) void radio_irq(void)
{
    volatile u32 *r = (volatile u32 *)0x5302C000;
    volatile u8 *h = (volatile u8 *)HB;
    BASE(r);
    BASE(h);
    if (r[0x20C / 4] == 1) {                               /* ADDRESS */
        r[0x20C / 4] = 0;
        u32 st = h[0x189];
        TR(1, st);
        if (st == 1) {
            u32 pair = h[8];
            u32 v = timer_now();
            if (v <= (pair ? 0x1CCu : 0xD2u))
                set_slot(pair ? 0x1E1 : 0xE7);
            DPPI_CLR = 4;
        } else if (st == 6) {
            TMR(0x50) = 1;
            TMR(0xC) = 1;
            u32 a = (u16)TMR(0x550);
            R16(0x23008006) = (u16)a;
            if (a < PERIOD) {
                u32 p = a - 0x11 > 4 ? WINDOW : PERIOD;
                set_slot(p - 0x13);
            } else {
                u32 w = WINDOW;
                if ((int)(a + 9) >= (int)w - 0x14) {
                    TMR(0xC) = 1;
                    r[0x218 / 4] = 0;
                    r[0xC / 4] = 1;
                    EXT(0x0E0C2692, void (*)(u32))(2);
                    r[8 / 4] = 1;
                } else {
                    u32 v = timer_now();
                    if (v < WINDOW - a - 0x1Eu) {
                        set_slot(WINDOW - 0x13u);
                    } else {
                        TMR(0xC) = 1;
                        r[0x218 / 4] = 0;
                        r[0xC / 4] = 1;
                    }
                }
            }
        }
    }
    if (r[0x218 / 4] != 1)
        return;
    r[0x218 / 4] = 0;
    u32 st = h[0x189];
    TR(2, st);
    if (st == 6) {
        rx_window(h);
    } else if (st == 4) {                                  /* the ACK is out */
        DPPI_CLR = 1;
        r[0x400 / 4] &= ~1u;
        r[4 / 4] = 1;
        h[0x189] = 8;
    } else if (st == 1) {
        rx_search(h);
    } else if (st == 3) {                                  /* the search answer is out: listen on the link's address */
        r[4 / 4] = 1;
        r[0x400 / 4] &= ~1u;
        if (h[8])
            r[0xE30 / 4] = R32(0x23008410);
        R8(0x2300840F) = 0;
        u32 p = R8(0x23002EAF + R8(0x23006DE6));
        R8(0x23008417) = (u8)p;
        r[0xE3C / 4] = p;
        r[0xE40 / 4] = 1u << p;
        set_channel(R8(0x23008423));
        r[0xED0 / 4] = HB + 0x149;
        h[0x189] = 8;
        h[5] = 1;
        SLOTCNT = 0;
        R8(0x2300840E) = 0;
    }
}

static __attribute__((noinline)) void hop(void)            /* the next of the five channels */
{
    u32 i = (R8(0x2300800A) + 1u) % 5;
    R8(0x2300800A) = (u8)i;
    R8(0x23008423) = R8(0x230083C6 + i);
    set_channel(R8(0x23008423));
}

/* 0x230010D8: CC2, 20 us before the slot's end: nothing received in it */
__attribute__((used)) void slot_miss(void)
{
    TR(4, 0);
    volatile u8 *h = (volatile u8 *)HB;
    BASE(h);
    u32 st = h[0x189];
    if (st == 4 || st == 6) {
        if (!h[4]) {
            u32 c = (u8)(R8(0x2300840E) + 1);
            if (c > 3) {
                R8(0x2300840E) = 0;
                EXT(0x23001098, void (*)(void))();
                return;
            }
            R8(0x2300840E) = (u8)c;
        }
        if (st == 4) {
            volatile u32 *r = (volatile u32 *)0x5302C000;
            BASE(r);
            r[0x400 / 4] &= ~1u;
            r[0xC / 4] = 1;
            r[4 / 4] = 1;
            r[0x218 / 4] = 0;
            r[0x20C / 4] = 0;
            h[0x189] = 6;
        }
#ifdef MOD_CHANSET                                         /* module chanset: one channel, the radio on it: no hop step */
        if (chanset_single())
            return;
#endif
        u32 n = SLOTCNT + 2;
        if (R8(0x23008418)) {
            n--;
            R8(0x23008418) = 0;
        }
        SLOTCNT = n;
        if (SLOTLIM <= n) {
            SLOTCNT = 0;
            hop();
            R8(0x23008418) = 0;
        }
    } else if (st == 8) {
#ifdef MOD_CHANSET
        if (chanset_single())
            return;
#endif
        u32 l = SLOTLIM, c = SLOTCNT;
        if (l - 1 <= c)
            SLOTCNT = c + 1;
        if (l <= SLOTCNT) {
            SLOTCNT = 0;
            hop();
        }
    } else if (st == 1 || st == 3) {
        u32 pair = h[8], c = 0;
        if (!pair) {
            c = (u8)(R8(0x2300841F) + 1);
            if (c <= 1) {
                R8(0x2300841F) = (u8)c;
                goto out;
            }
            R8(0x2300841F) = 0;
        }
        u32 i = (R8(0x23008422) + 1) & 1;
        R8(0x23008422) = (u8)i;
        set_channel(R8((pair ? 0x23002EABu : 0x23002EA7u + 2u * R8(0x23006DE6)) + i));
out:
        h[0x189] = 1;
    }
}

/* 0x23002220: CC3, the next slot begins */
__attribute__((used)) void slot_next(void)
{
    TR(5, 0);
    volatile u8 *h = (volatile u8 *)HB;
    BASE(h);
    if (!a_load(HB))
        return;
    RAD(0x218) = 0;
    RAD(0x20C) = 0;
    u32 st = h[0x189], act = h[5];
    if (st == 6 || (st == 8 && act)) {
        if (st == 8) {
            DPPI_SET = 1;
            h[0x189] = 6;
        }
        if (TMR(0x54C) != WINDOW) {
            u32 v = timer_now();
            if (v < WINDOW - 0xAu)
                set_slot(WINDOW);
        }
        R8(0x23008419) = 0;
    } else if (st == 1) {
        u32 pair = h[8], v = timer_now();
        if (v < (pair ? 0x7BCu : 0x3D4u)) {
            set_slot(pair ? 0x7D0 : 0x3E8);
            DPPI_SET = 4;
        }
    }
    if (!act) {
        EXT(0x23001570, void (*)(void))();
        return;
    }
    if (R8(0x230083CC) && !R8(0x230083CB)) {
        R8(0x230083CB) = 1;
        R16(0x23008012) = R16(0x2300800E);
    }
    if (!h[4])
        return;
    u32 n = (u16)(R16(0x23008012) + (WINDOW == PERIOD ? 1 : 2));   /* (plan/28: a one-slot window, 125 us, counts half as much per slot: the same link-loss time) */
    R16(0x23008012) = (u16)n;
    if (R16(0x23008010) > n)
        return;
    R16(0x23008012) = 0;                                   /* link lost */
    EXT(0x23001098, void (*)(void))();
    EXT(0x0E0B4ACC, void (*)(void))();                     /* the SOF timer off */
    a_set(0x23006DC0, 1);
    a_set(0x23006DD0, 0);
    a_set(0x23006DD8, 1);
}

/* 0x230023B4: vector 40's body */
__attribute__((used)) void slot_irq(void)
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    if (t[0x148 / 4]) {
        t[0x148 / 4] = 0;
        slot_miss();
    }
    if (t[0x14C / 4]) {
        t[0x14C / 4] = 0;
        slot_next();
        t[0x540 / 4] = 0;
    }
    if (t[0x144 / 4])
        t[0x144 / 4] = 0;
}
