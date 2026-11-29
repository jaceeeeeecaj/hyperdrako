/* bootrec.c -- the boot recorder (plan/32, fw/motion/bootrec.h): C wrappers on the calls that decide priorities, threads and the link's set-up
   (src/mouse_build.py: wraps, every reference to the stock function, pointer words included), the trace points (fw/motion/trace.h TR) while it
   runs, and snapshots of the interrupt levels, the timers and the DPPI links at its milestones. No stock code is changed.
   Each wrapper passes all four argument registers on and returns r0:r1; none of the wrapped functions takes arguments on the stack except the
   thread create, whose prototype is Zephyr's. In flash: one flash fetch per wrapped call, at boot. */
#include "../motion/trace.h"
#include "../motion/bootrec.h"
#if defined(MOD_TRACE) && defined(MOD_BOOTREC)
typedef u32 w;
#define LR() ((w)(uintptr_t)__builtin_return_address(0))

static u32 now(void) { R32(TR_TIMER + 0x40) = 1; return R32(TR_TIMER + 0x540); }

static u32 slot_of(u32 id) { return id < 0x40 ? (id & 31) : id < 0x50 ? 32 + (id - 0x40) : 48; }

static int put(u32 a, u32 b)                               /* (interrupts off around it) */
{
    u32 h = br_h->head;
    if (h >= BR_N) { br_h->n_drop++; return 0; }
    br_ring[2 * h] = a; br_ring[2 * h + 1] = b; br_h->head = h + 1;
    return 1;
}

static int rec_at(u32 t, u32 id, u32 arg, u32 cap_slot, u32 cap)
{
    if (!br_live) return 0;
    if (!br_h->t_motion) {                                 /* (before the first motion: each kind capped) */
        volatile u8 *c = &br_h->cap[cap_slot];
        if (*c >= cap) return 0;
        (*c)++;
    }
    return put(t, id | arg << 8);
}

static int rec(u32 id, u32 arg)
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    int r = rec_at(now(), id, arg, slot_of(id), 64);
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    return r;
}

/* ---- snapshots: the interrupts' levels and enables, BASEPRI, four timers' set-up, DPPIC020's channels; then every DPPI link of the timers,
   the radio and the SPI that is set (by address) */
static const u16 IRQS[] = { 37, 40, 44, 96, 105, 109, 134, 308, 386, 418, 420, 421, 434, 454 };
#define N_IRQ (sizeof IRQS / sizeof IRQS[0])
static const u32 TMRS[] = { 0x53028000u, 0x53029000u, 0x5F9A2000u, 0x5F9A3000u };   /* TIMER020 (slot), TIMER021, TIMER130 (read), TIMER131 */
static const u16 TREG[] = { 0x504, 0x508, 0x510, 0x200, 0x300, 0x540, 0x544, 0x548, 0x54C };   /* MODE, BITMODE, PRESCALER, SHORTS, INTEN, CC0..3 */
#define N_TREG (sizeof TREG / sizeof TREG[0])
#define N_ITEM (N_IRQ + 1 + 4 * N_TREG + 1)

static u32 item(u32 k)
{
    if (k < N_IRQ) {
        u32 q = IRQS[k];
        return R8(0xE000E400u + q) | (R32(0xE000E100u + 4 * (q >> 5)) >> (q & 31) & 1) << 8;
    }
    k -= N_IRQ;
    if (k == 0) { u32 b; __asm__ volatile("mrs %0, basepri" : "=r"(b)); return b; }
    k -= 1;
    if (k < 4 * N_TREG) return R32(TMRS[k / N_TREG] + TREG[k % N_TREG]);
    return R32(0x53022000u + 0x500);                       /* DPPIC020 CHEN */
}

static int is_global(u32 k) { return k >= N_IRQ + 1 + 2 * N_TREG && k < N_IRQ + 1 + 4 * N_TREG; }   /* (TIMER130, TIMER131) */

static const struct { u32 base; u16 sub, pub; } LINKS[] = {
    { 0x53028000u, 0x080, 0x180 }, { 0x53029000u, 0x080, 0x180 }, { 0x5F9A2000u, 0x080, 0x180 }, { 0x5F9A3000u, 0x080, 0x180 },
    { 0x5302C000u, 0x100, 0x300 }, { 0x5F9A5000u, 0x080, 0x180 },
};

static void snap(u32 moment)
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    if (br_live || moment == BR_S_ASK) {
        u32 full = br_h->n_snap == 0, n = 0, glob = moment >= BR_S_LINK;   /* (TIMER130 / 131 and the SPIM are the global domain's: read only once
                                                              stock has set the read path up; at reset they may not be powered, and a read could fault) */
        if (put(now(), BR_SNAP | moment << 8)) {
            for (u32 k = 0; k < N_ITEM && k < BR_NSNAP; k++) {
                if (!glob && is_global(k)) continue;
                u32 v = item(k);
                if (full || v != br_h->prev[k]) { put(v, BR_REG | k << 8); n++; }
                br_h->prev[k] = v;
            }
            for (u32 p = 0; p < sizeof LINKS / sizeof LINKS[0]; p++)
                if (glob || LINKS[p].base < 0x5F000000u) for (u32 o = 0; o < 0x80; o += 4) {
                    u32 s = R32(LINKS[p].base + LINKS[p].sub + o), q = R32(LINKS[p].base + LINKS[p].pub + o);
                    if (s) put(s, BR_REG | (0x8000u | p << 12 | (LINKS[p].sub + o)) << 8);
                    if (q) put(q, BR_REG | (0x8000u | p << 12 | (LINKS[p].pub + o)) << 8);
                }
            br_h->n_snap++;
        }
        (void)n;
    }
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
}

/* ---- the trace points while recording (fw/motion/trace.h): before the first motion the first BR_CAP of each; the first read with counts
   starts the window; in the window the points that set the phase (not the per-read internals) */
#define WIN_MASK ((1u << TR_READ) | (1u << TR_SPIEND) | (1u << TR_QPUT) | (1u << TR_SLOT) | (1u << TR_RADIO) | (1u << TR_PLOCK) | (1u << TR_PLWHY) | \
                  (1u << TR_PLPH) | (1u << TR_PLP) | (1u << TR_PLFB) | (1u << TR_PLCC) | (1u << TR_CNT))
__attribute__((used, noinline)) void br_tr(u32 id, u32 arg)
{
    u32 pm, motion = 0, end = 0;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    u32 t = now(), tm = br_h->t_motion;
    if (br_live) {
        if (!tm) {
            if (id == TR_CNT && arg) { br_h->t_motion = t ? t : 1; put(t, BR_MOTION | arg << 8); motion = 1; }   /* (0 means none yet) */
            rec_at(t, id, arg, slot_of(id), BR_CAP);
        } else if (t - tm > BR_WIN) {
            end = 1;
        } else if (WIN_MASK >> (id & 31) & 1) {
            put(t, id | arg << 8);
        }
    }
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    if (motion) snap(BR_S_MOTION);
    if (end) { snap(BR_S_END); rec(BR_END, br_h->head); br_h->state = BR_DONE; }
}

/* ---- start: soc_early_init_hook (0x0E073F94), the first C the image runs after reset that we can wrap */
extern void orig_0e073f94(void);
__attribute__((used)) void brw_early(void)
{
    tr_state = 0;                                          /* (the trace's RAM is not cleared at start-up either: no stale recording) */
    R32(TR_TIMER + 0x004) = 1;                             /* TIMER022 as the trace arms it: stop, clear, timer mode, 32 bit, no prescaler */
    R32(TR_TIMER + 0x00C) = 1;
    R32(TR_TIMER + 0x504) = 0;
    R32(TR_TIMER + 0x508) = 3;
    R32(TR_TIMER + 0x510) = 0;
    R32(TR_TIMER + 0x200) = 0;
    R32(TR_TIMER + 0x308) = 0xFFFFFFFF;
    R32(TR_TIMER + 0x000) = 1;
    volatile u32 *z = (volatile u32 *)(uintptr_t)BR_BASE;
    for (u32 k = 0; k < sizeof(struct br_hdr) / 4; k++) z[k] = 0;
    br_h->version = 1;
    br_h->state = BR_ON;
    br_h->boot_t = now();
    rec(BR_BOOT, 0);
    snap(BR_S_BOOT);
    orig_0e073f94();
}

/* ---- interrupts: priority, enable, disable (Zephyr's arch calls; the vendor's direct NVIC writes show in the snapshots) */
extern void orig_0e073814(w, w, w, w);
__attribute__((used)) void brw_prio(w irq, w prio, w flags, w d)
{
    if (rec(BR_PRIO, (irq & 0x1FF) | (prio & 0xFF) << 9 | (flags & 0x7F) << 17)) rec(BR_LR, LR() & 0xFFFFFF);
    orig_0e073814(irq, prio, flags, d);
}
extern void orig_0e0737d0(w, w, w, w);
__attribute__((used)) void brw_en(w irq, w b, w c, w d) { if (rec(BR_EN, irq & 0x1FF)) rec(BR_LR, LR() & 0xFFFFFF); orig_0e0737d0(irq, b, c, d); }
extern void orig_0e0737ec(w, w, w, w);
__attribute__((used)) void brw_dis(w irq, w b, w c, w d) { if (rec(BR_DIS, irq & 0x1FF)) rec(BR_LR, LR() & 0xFFFFFF); orig_0e0737ec(irq, b, c, d); }

/* ---- threads: created (entry, priority, start delay), first run (z_thread_entry, every thread's trampoline), suspended, resumed */
extern w orig_0e07b870(w, w, w, w, w, w, w, int, w, u64);
__attribute__((used)) w brw_tnew(w t, w s, w n, w e, w p1, w p2, w p3, int prio, w opt, u64 delay)
{
    rec(BR_TNEW, e & 0xFFFFFF);
    rec(BR_TPRIO, ((u32)prio & 0xFF) | ((u32)delay & 0xFFFF) << 8);
    return orig_0e07b870(t, s, n, e, p1, p2, p3, prio, opt, delay);
}
extern void orig_0e072700(w, w, w, w) __attribute__((noreturn));
__attribute__((used, noreturn)) void brw_trun(w e, w a, w b, w c) { rec(BR_TRUN, e & 0xFFFFFF); orig_0e072700(e, a, b, c); }
extern void orig_0e07baa0(w, w, w, w);
__attribute__((used)) void brw_tsusp(w t, w b, w c, w d) { if (rec(BR_TSUSP, t & 0xFFFFFF)) rec(BR_LR, LR() & 0xFFFFFF); orig_0e07baa0(t, b, c, d); }
extern void orig_0e07bcdc(w, w, w, w);
__attribute__((used)) void brw_tres(w t, w b, w c, w d) { if (rec(BR_TRES, t & 0xFFFFFF)) rec(BR_LR, LR() & 0xFFFFFF); orig_0e07bcdc(t, b, c, d); }

/* ---- milestones: entry and return. 1 main, 2 the kernel clock's init, 3 USB enable, 4 the read timer's set-up, 5 the link's set-up (system mode
   thread), 6 the slot timer at level 0, 7 the radio interrupt's set-up, 8 the RF test's slot timer at level 7 */
#define STEP(n, a, k, s_in, s_out) extern u64 orig_##a(w, w, w, w); \
    __attribute__((used)) u64 brw_##n(w x, w y, w z, w v) { rec(BR_STEP, k); if (s_in >= 0) snap(s_in); \
        u64 r = orig_##a(x, y, z, v); rec(BR_STEP, k | 0x80); if (s_out >= 0) snap(s_out); return r; }
STEP(main, 0e06cddc, 1, BR_S_MAIN, -1)
STEP(clk, 0e078024, 2, -1, -1)
STEP(usb, 0e07ebaa, 3, -1, -1)
STEP(rdt, 0e06c138, 4, -1, -1)
STEP(link, 0e0723c4, 5, -1, BR_S_LINK)
STEP(slot0, 0e071e44, 6, -1, -1)
STEP(radio, 0e071ea4, 7, -1, -1)
STEP(rftest, 0e071b28, 8, -1, -1)

/* ---- the level-4 interrupts from Zephyr's table: their entries (before the first motion BR_CAP each; in the window all) */
#define ISR(n, a, k) extern void orig_##a(w, w, w, w); \
    __attribute__((used)) void brw_##n(w x, w y, w z, w v) { \
        if (br_live) { u32 pm; __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory"); \
            u32 t = now(); if (br_h->t_motion && t - br_h->t_motion > BR_WIN) {} else rec_at(t, BR_ISR, k, 48 + k, BR_CAP); \
            __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory"); } \
        orig_##a(x, y, z, v); }
ISR(grtc, 0e078e74, 1)
ISR(udc, 0e075fe4, 2)
ISR(ipc, 0e0778f0, 3)
ISR(saadc, 0e0799c0, 4)
ISR(pwm, 0e07919c, 5)

/* ---- the command: GET 0x96 request length 11, [7] 'B' (fw/mouse/settings_cmd.c). [8] op: 0 status, 2 page ([9..10] page, 14 bytes of the
   records; reply [7] 0x80 | page & 0x7F), 4 a snapshot now (BR_S_ASK, also after the window), 5 reset (no reply).
   Status reply: [6] 'B', [7] op, [8] state (0 off, 1 recording, 2 done), [9..10] records, [11..14] TIMER022 now, [15] BR_N / 64, [16] version,
   [17..19] the first motion's time / 256 (0: none yet). Records lost to a full ring: head == BR_N */
void br_cmd(volatile u8 *p)
{
    u32 op = p[8];
    if (op == 2) {
        u32 page = p[9] | (u32)p[10] << 8, off = 14 * page;
        for (u32 k = 0; k < 14; k++) {
            u32 o = off + k;
            p[8 + k] = o < 8 * BR_N ? (u8)(br_ring[o / 4] >> 8 * (o % 4)) : 0;
        }
        p[6] = 0x42; p[7] = (u8)(0x80 | (page & 0x7F));
        return;
    }
    if (op == 4) snap(BR_S_ASK);
    if (op == 5) { __asm__ volatile("dsb"); R32(0xE000ED0Cu) = 0x05FA0004u; for (;;) {} }
    u32 s = br_h->state, st = s == BR_ON ? 1 : s == BR_DONE ? 2 : 0, h = st ? br_h->head : 0, t = now(), tm = br_h->t_motion, d = br_h->n_drop;
    p[6] = 0x42; p[7] = (u8)op; p[8] = (u8)st; p[9] = (u8)h; p[10] = (u8)(h >> 8);
    p[11] = (u8)t; p[12] = (u8)(t >> 8); p[13] = (u8)(t >> 16); p[14] = (u8)(t >> 24); p[15] = BR_N / 64; p[16] = (u8)br_h->version;
    tm >>= 8; (void)d;
    p[17] = (u8)tm; p[18] = (u8)(tm >> 8); p[19] = (u8)(tm >> 16);
}
#endif
