/* mouse_motion.c -- the mouse's motion path, stock v01.09.02.05 behaviour in our C (plan/24 step 0, read 2026-11-24).
   SPI end -> decode -> motion callback -> radio queues -> frame builder -> slot-timer interrupt. Each entry equals the stock function at the
   address in its comment; tests/test_motion_c.py runs both on random states (RAM, register accesses in order, stock calls, basepri).
   Not wired into any image. */
#include "m33.h"
#include "trace.h"
#include "onset.h"
#ifdef MOD_TRACE                                           /* (plan/27: functions with several returns are traced around their body, as trace_wrap.c traces stock's) */
#define TRB(ret, n) static inline __attribute__((always_inline)) ret n##_b
int q_put(u32 i, const u8 *d, u32 n);
int q_get(u32 i, u8 *d, u32 n);
int frame_build(u8 *out);
int spi_burst(u32 reg, u32 n);
#else
#define TRB(ret, n) __attribute__((used)) ret n
#endif

/* off the hot path: stock's memcpy (in flash), as stock */
#define copy_cold(d, s, n) EXT(0x0E084CA4, void (*)(volatile void *, const volatile void *, u32))((d), (s), (n))
#define copy_set(d, n) EXT(0x0E084CF2, void (*)(volatile void *, u32, u32))((d), 0, (n))   /* (stock's memset) */

/* ---- radio queues: 0x12A bytes each from 0x2300B4E9: full, empty, head, tail, capacity, then 12-byte slots at +10 */
#define Q(i) ((volatile u8 *)(uintptr_t)(0x2300B4E9u + 0x12Au * (i)))
#include "timeunit.h"                                      /* (--slot16: the slot and read timers at 16 MHz; SU(us) -> ticks) */
#ifndef SY_MAX
#define SY_MAX 16                                          /* (status yield: the most slots a chunk waits, 2 ms on the 125 us grid) */
#endif

INL void q_adv(volatile u8 *q, u32 from, u32 other, u32 set, u32 clr)
{
    u8 n = (u8)(q[from] + 1);
    if (q[4] <= n)
        n = 0;
    q[from] = n;
    if (q[other] == n)
        q[set] = 1;
    q[clr] = 0;
}

/* 0x23003458 */
TRB(int, q_put)(u32 i, const u8 *d, u32 n)
{
    volatile u8 *q = Q(i);
    if (q[0] || !d || !n)
        return 0;
    u32 k = irq_lock();
    copy(q + 10 + 12u * q[2], d, n);
    PUBLISH();
    q_adv(q, 2, 3, 0, 1);
    irq_unlock(k);
    return 1;
}

/* 0x230034CC (runs in the slot interrupt, no lock) */
TRB(int, q_get)(u32 i, u8 *d, u32 n)
{
    volatile u8 *q = Q(i);
    if (q[1])
        return 0;
    copy(d, q + 10 + 12u * q[3], n);
    PUBLISH();
    q_adv(q, 3, 2, 1, 0);
    return 1;
}

/* 0x23003520: an entry that carries its length in the first byte */
__attribute__((used)) int q_get_len(u32 i, u8 *d, u8 *len)
{
    volatile u8 *q = Q(i);
    if (q[1])
        return 0;
    volatile u8 *s = q + 10 + 12u * q[3];
    *len = s[0];
    copy_cold(d, s + 1, s[0]);
    PUBLISH();
    q_adv(q, 3, 2, 1, 0);
    return 1;
}

/* 0x2300358C: entries waiting (stock: a full queue reports capacity - 1) */
__attribute__((used)) u32 q_count(u32 i)
{
    volatile u8 *q = Q(i);
    if (q[0])
        return (u8)(q[4] - 1);
    if (q[1])
        return 0;
    int c = q[4];
    return (u8)((c + q[2] - q[3]) % c);
}

#ifdef MOD_HWSTART
/* plan/63: the motion burst started by the read timer in hardware (below, after es_try). Every other user of the sensor's SPI calls hs_disarm()
   first; the SPI end calls hs_after_end() last; fl_apply / sl_probe (in the SPI end, the bus free) hs_release() before their transfers */
extern volatile u8 hs_state, hs_go;
static void hs_disarm(void);
static void hs_disarm_wait(void);
static void hs_release(void);
static void hs_after_end(void);
static void hs_init_tick(void);                            /* (plan/65: the grant checked, and written once on the proven IronSide; bn_tick) */
#define HS_DISARM() hs_disarm()
#else
#define HS_DISARM() ((void)0)
#endif
#ifdef MOD_SPIOWN
/* ---- plan/59 R1: the sensor SPI's one claim. Every user (the read start, the early start, the frame lock, stock's register read / write:
   replaced below) takes the bus with one compare-and-swap on the free flag 0x230084CC (1 free): load-acquire exclusive, give up if taken,
   store-release exclusive 0; an interrupt between the two clears the monitor and the store fails, so a claimant that preempts always wins
   cleanly and the preempted one sees the bus taken. Was: a check, then a separate claim, in every user (stock's too): two owners when a
   higher level ran in between (H1). Released by the owner with a store-release 1. */
static inline __attribute__((always_inline)) u32 spi_take(void)
{
    volatile u32 *f = (volatile u32 *)0x230084CCu;
    u32 v, x;
    do {
        __asm volatile ("ldaex %0, [%1]" : "=r"(v) : "r"(f) : "memory");
        if (!v) { __asm volatile ("clrex" ::: "memory"); return 0; }
        __asm volatile ("stlex %0, %2, [%1]" : "=&r"(x) : "r"(f), "r"(0u) : "memory");
    } while (x);
    return 1;
}
static inline __attribute__((always_inline)) void spi_give(void) { a_set(0x230084CC, 1); }
/* plan/59 R2: the sensor's register bank as the last write to 0x7F left it (every register write goes through paw_wr). The frame lock writes
   only while it is 0, so never inside a thread's bank sequence (a script's, a register command's) */
__attribute__((used)) volatile u8 paw_bank;
/* stock's register write 0x0E06BDB8 / read 0x0E06BE28 (wrapped: every caller, stock's 836 and ours), as stock does them (V, disassembly
   2026-12-10: the SPI up (0x2300AAC8), the bus claimed, chip select P2.07 down, the bytes through the blocking transfer 0x0E06BD78 (a
   semaphore given by the SPI end), chip select up, released; 1 ok, 0 not) with the claim atomic */
__attribute__((used)) u32 paw_wr(u32 reg, u32 val)
{
    HS_DISARM();                                           /* (plan/63: the bus back from the hardware start, or busy if its burst runs) */
    if (!R8(0x2300AAC8) || !spi_take()) return 0;
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
    R32(0x5F938408) = 0x80;                                /* chip select down */
    tx[0] = (u8)(reg | 0x80); tx[1] = (u8)val;
    u32 ok = EXT(0x0E06BD78, u32 (*)(u32, u32, u32, u32))((u32)(uintptr_t)tx, 2, rx, 2) ? 1u : 0u;
    R32(0x5F938404) = 0x80;                                /* chip select up */
    if ((reg & 0x7F) == 0x7F && ok) paw_bank = (u8)val;
    spi_give();
    return ok;
}
__attribute__((used)) u32 paw_rd(u32 reg, u8 *out)
{
    HS_DISARM();
    if (!R8(0x2300AAC8) || !spi_take()) return 0;
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
    u32 (*xfer)(u32, u32, u32, u32) = EXT(0x0E06BD78, u32 (*)(u32, u32, u32, u32));
    R32(0x5F938408) = 0x80;
    tx[0] = (u8)(reg & 0x7F);
    u32 ok = xfer((u32)(uintptr_t)tx, 1, rx, 1) ? 1u : 0u;
    if (ok) {
        tx[0] = 0;
        ok = xfer((u32)(uintptr_t)tx, 1, rx, 1) ? 1u : 0u;
        if (ok) *out = R8(rx);
    }
    R32(0x5F938404) = 0x80;
    spi_give();
    return ok;
}
#define SPI_TAKE() spi_take()
#else
#define SPI_TAKE() (a_load(0x230084CC) ? (a_set(0x230084CC, 0), 1u) : 0u)
#endif
#ifdef MOD_LATREC
/* ---- plan/59 the lateness / freeze recorder (KO1_MOUSE_LATREC=1; work/latrec.py). The GRTC (1 us, ~1 us a read from here): per read the gap
   since the last read, the read tail's start after its read (16 us bins), the read and SPI-end handlers' run times, the bursts refused for a
   busy SPI. Each worst with its GRTC time, to line up with what the user saw */
__attribute__((used)) volatile u32 lr_ent_max, lr_ent_t, lr_ent_n64, lr_rd_g, lr_prev, lr_gap_max, lr_gap_t, lr_gap_n, lr_tail_h[17], lr_tail_max, lr_tail_t,
    lr_rd_dur, lr_rd_dur_t, lr_se_dur, lr_se_dur_t, lr_skip, lr_skip_run, lr_skip_runmax, lr_ev[16][4], lr_evn, lr_fw0;
#ifdef MOD_FLOCK
extern volatile u32 fl_writes;
#define LR_FW fl_writes
#else
#define LR_FW 0u
#endif
static inline __attribute__((always_inline)) u32 lr_now(void) { return R32(0x5F99C770u); }
static inline __attribute__((always_inline)) void lr_se_end(u32 *g0) { u32 d = lr_now() - *g0; if (d > lr_se_dur) { lr_se_dur = d; lr_se_dur_t = *g0; } }
static inline __attribute__((always_inline)) void lr_rd_end(u32 *g0) { u32 d = lr_now() - *g0; if (d > lr_rd_dur) { lr_rd_dur = d; lr_rd_dur_t = *g0; } }
#endif
/* ---- 0x0E06BA8C: SPI end (vector 421) */
#ifdef MOD_RDLAT
__attribute__((used)) volatile u32 rl_s[66];               /* (plan/57: the SPI end's time since the read event (the read timer's count, captured here): [0..63] 1 us bins,
                                                              [64] beyond, [65] the longest in ticks; work/rdlat.py --spi) */
#endif
#ifdef MOD_FLOCK
#ifdef MOD_SPILOG
/* ---- plan/61 (2026-12-11, diagnostic builds only: KO1_MOUSE_SPILOG=1): every exchange with the sensor in a RAM ring, GRTC-stamped, to match
   against the freezes timestamp by timestamp. Armed only by the debugger (SWD writes SL_ARMED into the header's magic): until then each hook
   is one load, a compare and a branch. The block 0x23028000..0x2302FA00: above stock's RAM in these builds (its noinit ends at 0x23027A3C in
   the flC build: check with work/stockaddr.py for another build), where the trace's ring and the boot recorder would be (neither in a
   SPILOG build), below the fault stack (0x2302FE00). Entries: {GRTC us, kind << 28 | data}:
     1 a motion burst   status byte << 20 | byte 1 (the observation byte: stock's tick re-initialises the sensor after 4 reads whose
                        byte & 0xF7 != 0xB7, plan/12; until 2026-12-12 byte 6, always 0xFF in the 6-byte burst) << 12 | dx (s6, clamped) << 6 | dy (s6)
     2 the frame lock's P write   old P << 8 | new P
     3 a stock transfer  tx length << 24 | tx[0] << 16 | tx[1] << 8 | rx[1] (the byte a register read returns)
     4 flat bursts not logged   their count (a burst without motion whose status and observation bytes equal the previous burst's is only counted; the
                                count goes in before the next logged burst)
     8 bank 7 read back (flags bit 3)  tag (1 normal, 2 the frame register stuck 8 reads) << 20 | 7 << 16 | reg << 8 | value
     7 the frame register (flags bit 2)   its read's time after the read in us << 16 | in a stop 0x8000 | 0x53 << 8 | the value
     6 a MOTION edge (flags bit 0)   its time after the read, ticks (1/16 us); 2's bits 16..27 then the write's time after the read, us
     5 dither P writes not logged   their count (a P write one step back to where the previous write came from: the lock's 67 <-> 68)
   The trigger (2026-12-12, for the servo rig of plan/61 s9, whose turnarounds stop the motion for up to ~0.3 s): after SL_RUN bursts with
   motion, no motion for SL_STILL_US of GRTC time marks a long stop (pad[3]); the first motion after it is the trigger -> SL_AFTER more
   entries, then the ring stops (frozen) until the debugger re-arms it (work/spilog.py). The onset (the first flat burst: its GRTC us | 1, its
   ring index) goes into pad[0] / pad[1], the motion's return (GRTC us | 1) into pad[2]. Flat bursts and the dither are counted, not logged,
   so the ring holds the lead-up, the whole stop and the recovery (v2, 2026-12-12; v1 triggered 0.4 s in and lost the stop's end). */
#define SL_BASE   0x23028000u
#define SL_END    0x2302FA00u
#define SL_ARMED  0x474F4C53u                              /* "SLOG" */
#define SL_RUN       200u
#define SL_STILL_US  400000u
#define SL_AFTER     400u                                  /* (header pad[4], the flags (set by the arm): bit 0 every P write + MOTION edges with
                                                              their times; bit 1 the trigger 0.4 s into the stop, not at its end) */
struct sl_hdr { volatile u32 magic, head, frozen, trig, run, still, left, ntrig; volatile u32 pad[8]; };
#define SLH ((struct sl_hdr *)(uintptr_t)SL_BASE)
#define SL_E ((volatile u32 *)(uintptr_t)(SL_BASE + 64u))
#define SL_N ((SL_END - SL_BASE - 64u) / 8u)
static u32 sl_zskip, sl_last1, sl_dith, sl_pold, sl_pnew;   /* (flat bursts / dither writes counted since the last entry; the previous burst's status
                                                              | observation << 8, + 1 (0: none); the previous P write) */
static __attribute__((noinline)) void sl_raw(u32 d)
{
    u32 h = SLH->head, i = 2u * (h % SL_N);
    SL_E[i] = R32(0x5F99C770); SL_E[i + 1] = d;
    SLH->head = h + 1;
    if (SLH->left && !--SLH->left) SLH->frozen = 1;
}
static __attribute__((noinline)) void sl_put(u32 d)        /* (the counts pending go in first, so an entry's position keeps the order) */
{
    if (SLH->frozen) return;
    if (sl_zskip) { sl_raw(4u << 28 | (sl_zskip > 0x0FFFFFFFu ? 0x0FFFFFFFu : sl_zskip)); sl_zskip = 0; }
    if (sl_dith && !SLH->frozen) { sl_raw(5u << 28 | (sl_dith > 0x0FFFFFFFu ? 0x0FFFFFFFu : sl_dith)); sl_dith = 0; }
    if (!SLH->frozen) sl_raw(d);
}
static __attribute__((noinline)) void sl_p(u32 old, u32 w)  /* (a P write: the dither (one step back to where the previous write came from) counted) */
{
    if (SLH->frozen) return;
    u32 dif = old > w ? old - w : w - old;
    if (SLH->pad[4] & 1u) {                                /* (flags bit 0, 2026-12-13: every write, the read timer's time since the read in us (taken
                                                              after the three writes) in bits 16..27: each write's place in the sensor's frame) */
        R32(0x5F9A2044u) = 1;                              /* TIMER130 TASKS_CAPTURE[1] (fl_now's) */
        u32 us = R32(0x5F9A2544u) / 16u;
        sl_put(2u << 28 | (us > 0xFFFu ? 0xFFFu : us) << 16 | old << 8 | w);
    } else
    if (dif == 1u && w == sl_pold && old == sl_pnew) sl_dith++;
    else sl_put(2u << 28 | old << 8 | w);
    sl_pold = old; sl_pnew = w;
}
static inline s32 sl_c6(s32 v) { return v > 31 ? 31 : v < -31 ? -31 : v; }
static __attribute__((noinline)) void sl_burst(const volatile u8 *b, u32 n)
{
    if (SLH->frozen) return;
    if (!b || n < 6) { sl_put(1u << 28 | 0xFFu << 20); return; }
    s32 dx = *(const volatile s16 *)(b + 2), dy = *(const volatile s16 *)(b + 4);
    u32 st = b[0], key = (st | (u32)b[1] << 8) + 1u, now = R32(0x5F99C770);   /* (key: status and observation byte; 0: none) */
    if ((dx || dy) && SLH->pad[3] && !SLH->left) {         /* (motion back after a long stop: the trigger; this burst is its entry) */
        SLH->pad[2] = now | 1u; SLH->pad[3] = 0; SLH->ntrig++; SLH->left = SL_AFTER; SLH->trig = SLH->head + (sl_zskip ? 1u : 0u) + (sl_dith ? 1u : 0u);
    }
    if (dx || dy || key != sl_last1) sl_put(1u << 28 | st << 20 | (u32)b[1] << 12 | ((u32)sl_c6(dx) & 0x3Fu) << 6 | ((u32)sl_c6(dy) & 0x3Fu));
    else sl_zskip++;
    sl_last1 = key;
    if (SLH->frozen) return;                               /* (this burst's entry stopped the ring: the onset words stay the stop's, 2026-12-12) */
    if (dx || dy) {
        if (SLH->run < 0xFFFFu) SLH->run++;
        SLH->still = 0;
    } else if (SLH->run >= SL_RUN && !SLH->left && !SLH->pad[3]) {
        if (!SLH->still++) { SLH->pad[0] = now | 1u; SLH->pad[1] = SLH->head; }
        else if (now - SLH->pad[0] >= SL_STILL_US) {
            SLH->pad[3] = 1u;                              /* (a long stop: the trigger waits for the motion back) */
            if (SLH->pad[4] & 2u) { SLH->pad[3] = 0; SLH->ntrig++; SLH->left = SL_AFTER; SLH->trig = SLH->head; }   /* (flags bit 1: the trigger
                                                              here, 0.4 s into the stop: the ring keeps the lead-up at full detail, not the end) */
        }
    }
}
#define SL_ON (SLH->magic == SL_ARMED)
#endif
void fl_apply(u32 spim);                                   /* (plan/57 frame lock: the sensor's period register written after the burst; below) */
#endif
#ifdef MOD_PHASELOCK
static volatile u8 pl_due;                                 /* (plan/59 R4: the phase lock's step, due after this read's burst; below) */
static inline __attribute__((always_inline)) void pl_step(void);
#endif
__attribute__((used)) void spi_end_isr(void)
{
#ifdef MOD_LATREC
    u32 lr_g0 __attribute__((cleanup(lr_se_end))) = lr_now();   /* (the run time on every return path; the body untouched) */
#endif
#ifdef MOD_RDLAT
    {
        R32(0x5F9A204Cu) = 1;
        u32 t = R32(0x5F9A254Cu);
#ifdef MOD_SLOT16
        u32 b = t >> 4;
#else
        u32 b = t;
#endif
        rl_s[b < 64 ? b : 64]++;
        if (t > rl_s[65]) rl_s[65] = t;
    }
#endif
    TR(TR_SPIEND, 0);
    u32 spim = R32(0x23003B4C);
#ifdef MOD_RXFAST                                          /* plan/39's diet on the RX side (out/analysis/sensor_read_audit_20261205.md 3.2): the burst's RX buffer is in
                                                              the global domain's RAM, ~1 us an access from this core, and a read waits for the posted writes before it.
                                                              Stock: END clear, STOP, CS high (posted), then the decode's ~6 byte reads. Here: the 7 bytes as two aligned
                                                              words first, the decode (and the motion callback in it) from the copy, the three writes after. NCS low a few
                                                              us longer is within the datasheet (tBEXIT is a minimum); the next read is >= 125 us away */
    if (R8(0x2300AAC7) && R8(0x2300B20E) && R8(0x2300B20F) && R32(spim + 0x108)) {   /* (only with the radio link up: never on the start-up path
                                                              (brick rule), and the cable's path stays stock's) */
        u32 rx = R32(0x230084C4), w[2];
        if (!(rx & 3) && R8(0x2300AAC6) <= 7) {
            w[0] = R32(rx);
            w[1] = R32(rx + 4);
#ifdef MOD_FLOCK
            {   /* (2026-12-10, the glitch recorder: a delta no hand makes (> 1000 counts in one read) logged with its context: the raw burst, the
                   read number, the watchdog's last firing and the tail's last SPI use (their read numbers), fl_cur. work/flock_glitch.py) */
                extern volatile u32 fl_gl[8][4], fl_gln, fl_wdt, fl_tbus, rt_n;
                const u8 *b = (const u8 *)w + 1;
                s32 dx = (s16)(b[2] | b[3] << 8), dy = (s16)(b[4] | b[5] << 8);
                if ((b[0] & 0x80) && (dx > 1000 || dx < -1000 || dy > 1000 || dy < -1000)) {
                    u32 i = fl_gln++ & 7;
                    fl_gl[i][0] = rt_n; fl_gl[i][1] = w[0]; fl_gl[i][2] = w[1];
                    fl_gl[i][3] = (fl_wdt & 0xFFFF) << 16 | (fl_tbus & 0xFFFF);
                }
            }
#endif
            u32 op = R32(R32(0x23009D28) + 0x44);
            if (op)
                ((void (*)(u8 *, u32))(uintptr_t)op)((u8 *)w + 1, R8(0x2300AAC6));
            R32(spim + 0x108) = 0;
            R32(spim + 4) = 1;
            R32(0x5F938404) = 0x80;
            R8(0x2300AAC7) = 0;
            a_set(0x230084CC, 1);
#ifdef MOD_PHASELOCK
            if (pl_due) { pl_due = 0; pl_step(); }         /* (plan/59 R4: this read's step, the next period set now) */
#endif
#ifdef MOD_FLOCK
            fl_apply(spim);                                /* (the burst done, the SPI free, the next read ~230 us away) */
#endif
#ifdef MOD_HWSTART
            hs_after_end();                                /* (plan/63: the next read's burst armed in hardware, or released) */
#endif
            EXT(0x0E073844, void (*)(void))();
            EXT(0x0E073384, void (*)(void))();
            return;
        }
    }
#endif
    if (R32(spim + 0x108)) {
        R32(spim + 0x108) = 0;
        if (R8(0x2300AAC7)) {                              /* a burst read of ours: stop, release the chip select (P2.07), decode */
            R32(spim + 4) = 1;
            R32(0x5F938404) = 0x80;
            u32 op = R32(R32(0x23009D28) + 0x44);
            if (op)
                ((void (*)(u8 *, u32))(uintptr_t)op)((u8 *)(uintptr_t)(R32(0x230084C4) + 1), R8(0x2300AAC6));
            R8(0x2300AAC7) = 0;
            a_set(0x230084CC, 1);
#ifdef MOD_PHASELOCK
            if (pl_due) { pl_due = 0; pl_step(); }         /* (plan/59 R4: this read's step, the next period set now) */
#endif
#ifdef MOD_FLOCK
            fl_apply(spim);                                /* (plan/59 rule 2: the lock's writes in the read chain's own slot, every read, not the tail) */
#endif
#ifdef MOD_HWSTART
            hs_after_end();
#endif
        } else {
            EXT(0x0E07B370, void (*)(u32))(0x23005C74);    /* k_sem_give: a blocking transfer's caller */
        }
    }
    EXT(0x0E073844, void (*)(void))();                     /* _arch_isr_direct_pm */
    EXT(0x0E073384, void (*)(void))();                     /* z_arm_exc_exit */
}

#ifdef MOD_PATH
extern __attribute__((long_call)) uintptr_t path_wpth(void *sem);
#endif
/* synthetic motion (plan/34, the debug channel's 'Y', fw/mouse/settings_cmd.c): while syn_left > 0 each decoded read's counts are
   replaced by an octagon (8 directions x 16 reads, amplitude syn_amp: sums to zero, the cursor circles in place) and the motion flag
   set, so everything after the decode (callback, queue, radio, receiver, host) runs as with a moving mouse. Armed only by the command,
   it ends by itself after syn_left reads; zero at start-up (.bss, cleared by stock's start-up over our C's too). */
#if !defined(MOTION_IMAGE) || defined(SRC_TREE)              /* (source builds and the comparison; the patched image has no room: settings_cmd.c finds none) */
#define SYN_C 1
volatile u32 syn_left;
volatile u8 syn_amp;
/* pulse mode (plan/37, the e2e age): syn_period > 0: every syn_period-th read carries +-syn_amp in x (alternating, so the cursor stays), traced as
   TR_PULSE with its number; every other read no motion. One sample alone in a still stream, so its arrival at the host is unambiguous. */
volatile u8 syn_period;
static u32 syn_k, syn_n;
static const s8 SYN_DX[8] = { 1, 1, 0, -1, -1, -1, 0, 1 }, SYN_DY[8] = { 0, 1, 1, 1, 0, -1, -1, -1 };
#endif

/* 0x0E07CA04: decode the 6-byte burst into the motion sample, wake the sensor thread */
__attribute__((used)) void paw_decode(const volatile u8 *b, u32 n)
{
#ifdef MOD_SPILOG
    if (SL_ON) sl_burst(b, n);
#endif
    if (b && n) {
        TR(TR_DECODE, b[0]);
#ifdef MOD_TRACE
        s32 cx = *(const volatile s16 *)(b + 2), cy = *(const volatile s16 *)(b + 4), cm = (cx < 0 ? -cx : cx) + (cy < 0 ? -cy : cy);
        TR(TR_CNT, cm > 255 ? 255 : cm);                   /* (the read's counts: how evenly they come, read by read) */
#endif
    }
    if (!R8(0x2300BD2D) || !b || !n)
        return;
    a_set(0x2300A8F8, 0);
    R8(0x2300BD22) = b[1];
    u32 m = b[0];
    R8(0x2300BD23) = (u8)(~(m >> 5) & 1);
    volatile u8 *s = (volatile u8 *)0x2300A966;
    __asm__("" : "+r"(s));
    s[0] = (u8)(m >> 7);
    s[1] = (u8)(b[0] >> 3 & 1);
    *(volatile u16 *)(s + 2) = *(const volatile u16 *)(b + 2);
    *(volatile u16 *)(s + 4) = *(const volatile u16 *)(b + 4);
#if SYN_C
    if (syn_left) {                                        /* (synthetic motion: above) */
        syn_left--;
        u32 d = (syn_k++ >> 4) & 7, amp = syn_amp, p = syn_period;
        s[1] = 0;
        if (p) {
            u32 on = syn_k % p == 0;
            s[0] = (u8)on;
            *(volatile s16 *)(s + 2) = (s16)(on ? ((syn_n & 1) ? -(s32)amp : (s32)amp) : 0);
            *(volatile s16 *)(s + 4) = 0;
            if (on) { TR(TR_PULSE, syn_n & 0xFFFFFFu); syn_n++; }
        } else {
            s[0] = 1;
            *(volatile s16 *)(s + 2) = (s16)(SYN_DX[d] * (s32)amp);
            *(volatile s16 *)(s + 4) = (s16)(SYN_DY[d] * (s32)amp);
        }
    }
#endif
    if (R32(0x2300A868))
#ifdef MOD_PATH                                            /* module path: the callback at once when wireless */
        path_wpth((void *)(uintptr_t)0x23005C34);
#else
        EXT(0x0E07B370, void (*)(u32))(0x23005C34);
#endif
}

/* ---- 0x23002834: 3 = radio off, else 7 + link state */
__attribute__((used)) u32 radio_state(void)
{
    volatile u8 *r = (volatile u8 *)0x2300B20E;
    if (!r[0])
        return 3;
    return (u8)(r[1] + 7);
}

#ifdef MOD_ABS
/* --abs (2026-12-05, with --pll; the receiver built with --abs too): motion as running totals, sent one way.
   * Handshake: the connect message's capability byte carries 0x08 (0xC7 -> 0xCF); a receiver that decodes totals answers once with the
     downlink item 0xAE (the PLL's coded items and their sequence-bit handshake). Until then, and after every (re)connect, frames are stock's
     relative ones: an abs mouse with a stock receiver stays relative.
   * frame_build: each frame's deltas added to the totals (16-bit, wrapping), the totals in the frame, header 0x0A (bit 3: totals). Button
     and wheel frames carry the totals too. The receiver reports total - its baseline: a lost frame is covered by the next one.
   * slot_start: a totals frame without its ACK is resent as stock resends (the same sequence bit and radio set-up), its totals refreshed with
     the motion since (merge on resend): a lost frame's resend carries everything up to now, the next read is not a slot late behind it; a
     lost ACK makes the receiver drop the resend as a duplicate, and the next frame's totals cover it. (Not resending at all, one way, needs
     the sequence bit and the duplicate rule changed on both ends and the radio's after-a-miss set-up: with gated listening, next. Skipping
     the resend alone left the mouse's sequence bit and radio as after a miss: no ACK was taken again, the simulator lost the link.)
   The mouse still listens every slot (retimes, link state, downlink as before). */
static volatile u8 ab_on;
static volatile u16 ab_x, ab_y;
#define AB_CAP 0x08
#else
#define AB_CAP 0
#endif
/* 0x230028BC: hand a message to the radio: 7 buttons, 8 wheel, 9 motion, else a long message in chunks */
__attribute__((used)) u32 radio_send(u32 type, const u8 *m)
{
    volatile u8 *r = (volatile u8 *)0x2300B20E;
    if (!r[0])
        return 3;
    if (type != 5) {
        if (!r[1])
            return 7;
        if (type == 7) {
            u8 b = m[2];
            if (b == R8(0x2300B20A))
                return 1;
            if (!q_put(0, m + 2, 1))
                return 6;
            R8(0x2300B20A) = m[2];
            return 1;
        }
        if (type == 8)
            return q_put(1, m + 3, 1) ? 1 : 6;
        if (type == 9)
            return q_put(2, m + 4, 4) ? 1 : 6;
    }
    return EXT(0x2300284C, int (*)(u32, const u8 *, u32))(type, m + 2, m[0]) ? 1 : 6;
}

/* ---- 0x0E0705F8: the motion callback */
#define X R16(0x2300A94E)
#define Y R16(0x2300A94C)
#define EV 0x23009D44u
#define EV2 0x23009C74u
#define WH1 R8(0x2300AE88)
#define WH2 R8(0x2300AB84)
#if defined(MOTION_IMAGE) && (MCB_VARIANT & 2)            /* (bisect variant: through stock's own veneers in flash, as stock calls them) */
#define SEND(t, m) EXT(0x0E084EA0, u32 (*)(u32, const u8 *))((t), (m))
#define RSTATE() EXT(0x0E084E98, u32 (*)(void))()
#elif defined(MOTION_IMAGE)                                 /* flash to RAM: through the entries' addresses, as stock's veneers */
#define SEND(t, m) EXT(0x230028BC, u32 (*)(u32, const u8 *))((t), (m))
#define RSTATE() EXT(0x23002834, u32 (*)(void))()
#else
#define SEND(t, m) radio_send((t), (m))
#define RSTATE() radio_state()
#endif
#ifndef MCB_VARIANT
#define MCB_VARIANT 0                                       /* bisect variants (ko1 install --motion-variant): 1 stock's 0x48-byte frame, the frame at sp + 4; 2 stock's veneers */
#endif
static __attribute__((noinline)) void f_and(u32 a, u32 v) { a_and(a, v); }
static inline u32 transport(void) { return EXT(0x0E06E448, u32 (*)(void))(); }

#ifdef MOD_TRACE
static void motion_cb_b(const volatile u8 *s);
__attribute__((used)) void motion_cb(const volatile u8 *s) { TR(TR_MCB_IN, (s[0] ? 1 : 0) | (s[1] ? 2 : 0)); motion_cb_b(s); TR(TR_MCB_OUT, 0); }
static void motion_cb_b(const volatile u8 *s)
#else
__attribute__((used)) void motion_cb(const volatile u8 *s)
#endif
{
#ifdef MOD_ONSET
    on_count(s[0]);
#endif
    if (s[0]) {
        X = (u16)(X + *(const volatile u16 *)(s + 2));
        Y = (u16)(Y + *(const volatile u16 *)(s + 4));
    }
#if MCB_VARIANT & 1
    u8 frame_[0x48] __attribute__((aligned(8)));            /* (stock: sub sp, #0x48; the message at sp + 4) */
    __asm__ volatile("" : : "r"(frame_) : "memory");
    u8 *f = frame_ + 4;
#else
    u8 f[8] __attribute__((aligned(4)));
#endif
    if (transport() == 1) {
        if (RSTATE() == 7) {                          /* not linked: drop what is pending */
            Y = 0;
            X = 0;
            if ((a_load(EV) & 2) || (a_load(EV2) & 0x10)) {
                WH1 = 0;
                f_and(EV, ~2u);
                f_and(EV2, ~0x10u);
            }
        } else {
            u32 any = 0;
            if ((u16)(X | Y)) {
                if (a_load(EV2) & 0x20) {
                    f_and(EV2, ~0x20u);
                    X = (u16)(X + R16(0x2300A946));
                    Y = (u16)(Y + R16(0x2300A944));
                }
                *(u16 *)(f + 4) = X;
                *(u16 *)(f + 6) = Y;
                if (SEND(9, f) == 1) {
                    Y = 0;
                    X = 0;
                }
                any = 1;
            }
            if ((a_load(EV) & 2) || (a_load(EV2) & 0x10)) {
                f[3] = (u8)(WH1 + WH2);
                if (SEND(8, f) == 1) {
                    WH1 = 0;
                    WH2 = 0;
                    f_and(EV, ~2u);
                    f_and(EV2, ~0x10u);
                    any = 1;
                }
            }
            if (any)
                EXT(0x0E06B964, void (*)(void))();
        }
    } else if (transport() == 0) {                         /* wired: the 8-byte report */
        volatile u8 *p = (volatile u8 *)0x2300AE68;
        BASE(p);
        clear(p, 8);
        u32 wheel = 1;
        if (!(a_load(EV) & 2) && !(a_load(EV2) & 0x10)) {
            wheel = 0;
            p[1] = 0;
            if (!X && !Y)
                goto out;
        } else {
            p[1] = (u8)(WH1 + WH2);
        }
        *(volatile u16 *)(p + 2) = X;
        *(volatile u16 *)(p + 4) = Y;
        p[0] = (u8)a_load(0x23009D40);
        if (EXT(0x0E06C2F8, int (*)(u32, volatile u8 *, u32))(3, p, 8)) {
            Y = 0;
            X = 0;
            if (wheel) {
                WH1 = 0;
                f_and(EV, ~2u);
                WH2 = 0;
                f_and(EV2, ~0x10u);
            }
        }
    }
out:
    if (s[1])
        EXT(0x0E068B64, void (*)(void))();                 /* lifted */
    else
        EXT(0x0E068B9C, void (*)(void))();
}

/* ---- 0x23002BC4: build the next radio frame at out (length, -, header, buttons, dx, dy); 0 = nothing to send */
TRB(int, frame_build)(u8 *out)
{
    u8 b;
    s16 d[2];
    if (!out)
        return 0;
    u32 lq = R8(0x2300B1F8);
#ifdef MOD_YIELD                                           /* status yield (plan/38): a long message's chunk (the link-quality report every 2.048 s, id 25, two
                                                              chunks) waits while motion or buttons are queued, at most SY_MAX slots in a row (with motion every other slot: one); stock sends it first,
                                                              which held one or two motion reports back a slot each time (measured 2026-12-02) */
    static u8 sy_n;
    if (lq && !R8(0x2300B1FA) && sy_n < SY_MAX && !(Q(2)[1] && Q(0)[1] && Q(1)[1])) {   /* (not-empty flags: q_count reads a full depth-1 queue as 0) */
        sy_n++;
        lq = 0;
    }
    if (lq && !R8(0x2300B1FA)) sy_n = 0;
#endif
    if (lq && !R8(0x2300B1FA)) {                           /* a long message's chunk */
        q_get_len(lq, out + 2, out);
        out[0] = (u8)(out[0] + 1);
        u8 k = R8(0x2300B1F8);
        R8(0x2300B1F8) = 0;
        R8(0x2300B1FB) = k;
        R8(0x2300B1FA) = k;
        R8(0x2300B1F9) = 1;
        return 1;
    }
    if (R8(0x2300B1F7) && !R8(0x2300B1FB)) {
        out[0] = 2;
        out[2] = 0xA9;
        return 1;
    }
    int btn = q_get(0, &b, 1);
    if (btn)
        R8(0x2300B20D) = b & 0x1F;
    int any = q_get(1, &b, 1);
    if (any) {
        R8(0x2300B20C) = b;
    } else {
        R8(0x2300B20C) = 0;
        any = btn;
    }
    if (!q_get(2, (u8 *)d, 4)) {
        d[0] = d[1] = 0;
        if (!any && !R8(0x2300B20B))
            return 0;
    }
    u32 bb = R8(0x2300B20D) | R8(0x2300B20B);
    if (R8(0x2300B20B)) {                                  /* the one-shot button byte */
        R8(0x2300B1F5) = 1;
        R8(0x2300B20B) = 0;
    }
    u32 w = R8(0x2300B20C), dir = 0, cnt = 0;
    if (w) {
        dir = (u32)(R8(0x2300B20C) >> 7) ^ 1;
        u32 t = R8(0x2300B20C);
        cnt = R8(0x2300B20C);
        if (t & 0x80)
            cnt = -cnt;
        cnt &= 3;
    }
    out[3] = (u8)((bb & 0x1F) | dir << 5 | cnt << 6);
    out[0] = 7;
    R8(0x2300B1FA) = 2;
    out[2] = 2;
    *(s16 *)(out + 4) = d[0];
    *(s16 *)(out + 6) = d[1];
#ifdef MOD_ABS
    if (ab_on) {                                           /* the totals, header 0x0A */
        ab_x = (u16)(ab_x + (u16)d[0]);
        ab_y = (u16)(ab_y + (u16)d[1]);
        out[2] = 0x0A;
        *(u16 *)(out + 4) = ab_x;
        *(u16 *)(out + 6) = ab_y;
    }
#endif
    R8(0x2300B1F9) = 1;
    return 1;
}

/* ---- 0x23003230: the slot timer's interrupt (vector 40's body) */
#ifdef MOD_OTA
extern volatile u8 bk_on;                                  /* plan/47 bulk mode (fw/mouse/ota.c): the radio and the slot timer are its while it runs */
extern int bk_slot(void) __attribute__((long_call));
extern void bk_radio(void) __attribute__((long_call));
extern int bk_peek(void) __attribute__((long_call));
#endif
__attribute__((used)) void slot_timer(void)
{
#ifdef MOD_OTA
    if (bk_on && bk_slot())
        return;
#endif
    volatile u32 *t = (volatile u32 *)0x53028000;
    TRX(TR_SLOT, (t[0x14C / 4] ? 1 : 0) | (t[0x150 / 4] ? 2 : 0) | (t[0x154 / 4] ? 4 : 0) | (t[0x158 / 4] ? 8 : 0));   /* (which compares: 1 the slot boundary, 8 the frame) */
    volatile u8 *g = (volatile u8 *)0x2300B1FE;            /* the radio state bytes: +0, +1, +2, +4 (B202), +0x12 (B210) */
    BASE(t);
#define T(o) t[(o) / 4]
    if (T(0x158)) {                                        /* CC6: build and send this slot's frame */
        T(0x158) = 0;
        EXT(0x23002D10, void (*)(void))();
    }
    if (T(0x14C)) {                                        /* CC3: the slot boundary */
        T(0x14C) = 0;
        EXT(0x23002954, void (*)(void))();
        if (R8(0x2300B210)) {
            u32 cb = R32(0x23009E6C);
            if (cb)
                ((void (*)(void))(uintptr_t)cb)();
        }
        T(0x144) = 0;
        T(0x148) = 0;
    }
    if (T(0x150)) {                                        /* CC4: the receive window's end */
        T(0x150) = 0;
        BASE(g);
        if (g[0x12] && g[4]) {
            u32 st = R8(0x2300B399);
            volatile u32 *rd = (volatile u32 *)0x5302C400;
            if (st == 2) {
                BASE(rd);
                rd[0] |= 4;
                R32(0x53022504) = 8;
                if (!g[0]) {
                    u32 old = g[1];
                    g[1] = 0;
                    if (old != 0xFF) {
                        R8(0x2300B396) = (u8)(R8(0x2300B396) + 1);
                        g[2] = 1;
                        R8(0x2300B172) = 0;
                    }
                }
            } else if (st == 1) {
                BASE(rd);
                if (!rd[0x120 / 4]) {
                    rd[0] |= 4;
                    R32(0x53022504) = 8;
                }
            }
        }
    }
    if (T(0x154)) {                                        /* CC5 */
        T(0x154) = 0;
        if (R8(0x2300B210)) {
            u32 cb = R32(0x23009E68);
            if (cb)
                ((void (*)(void))(uintptr_t)cb)();
        }
    }
}

/* ---- 0x23002D10: the frame-build compare of every slot: resend, send the next frame, keep-alive, idle, hop; pairing search when the link is off.
   States (0x2300B394): 1 / 3 search, 4 sent (waiting for the ACK), 6 no ACK (resend), 8 acked. */
#define TXB 0x2300B2D4u                                    /* the frame as built; its DMA copy is TXB + 0x80 */
#define DPPI_SET R32(0x53022504)
#define DPPI_CLR R32(0x53022508)
#define RADIO(o) R32(0x5302C000 + (o))
#define HOPCNT R32(0x23009E90)
#define STATE R8(0x2300B394)

#if !defined(MOTION_IMAGE) || defined(SRC_TREE)              /* the link's control as ours (plan/26 step 5): the source build (relink) and stockdiff's comparison;
                                                                 the patched image's C (out/motion_patch.py) keeps stock's: in its holes they do not fit */
#define LINK_C 1
#endif
#if LINK_C
__attribute__((used, noinline)) void set_channel(u32 ch)   /* 0x23001CA8: the radio's channel (FREQUENCY), its task */
#else
static __attribute__((noinline)) void set_channel(u32 ch)
#endif
{
    volatile u32 *r = (volatile u32 *)0x5302C000;
    BASE(r);
    r[0x70C / 4] &= ~0x80000000u;
    r[0x708 / 4] = ch;
    r[0x7C / 4] = 1;
}

static __attribute__((noinline)) void hop_step(void)
{
    volatile u32 *h = (volatile u32 *)0x23009E8C;          /* +0 slots per hop, +4 the count */
    BASE(h);
    h[1] = h[1] + 1;
    if (h[1] < h[0])
        return;
    h[1] = 0;
    u32 i = (R8(0x2300A95C) + 1u) % 5;
    R8(0x2300A95C) = (u8)i;
    set_channel(R8(0x2300B3A0 + i));
}

static inline void tx_dma(void)
{
    DPPI_SET = 2;
    DPPI_SET = 0x10;
    RADIO(0xED0) = TXB + 0x80;
}

#define TXT(k) TR(TR_TX, (u32)(k) << 16 | (*(volatile u32 *)0x5302C708u & 0xFF) << 8 | *(volatile u8 *)(TXB + 2))   /* (plan/38: what each slot sent) */
static __attribute__((noinline)) void tx_frame(u32 cnt)    /* header byte, DMA copy */
{
    volatile u8 *b = (volatile u8 *)TXB;
    BASE(b);
    b[1] = (u8)(R8(0x2300B204) | R8(0x2300B203) << 1 | cnt << 2);
    copy(b + 0x80, b, (u8)(b[0]) + 1u);
}

static inline void keepalive(void)                         /* 0x23002D04 */
{
    volatile u8 *b = (volatile u8 *)TXB;
    b[2] = 0xA8;
    b[0] = 7;
}

#if LINK_C
/* ---- the link's control (plan/26 step 5, 2026-11-28): stock's small RAM-code functions around the radio interrupt and the slot timer */
#define LINK_OPS 0x23009E20u                               /* the link's ops table: +0x0E search limit, +0x10 the dongle's id, +0x18 the address, +0x38.. hooks */
typedef void (*vfn)(void);

__attribute__((used)) int link_hook38(void)              /* 0x23001C5C */
{
    vfn f = (vfn)(uintptr_t)R32(LINK_OPS + 0x38);
    if (f) f();
    return 1;
}

__attribute__((used)) int link_hook3c(void)              /* 0x23001C70 */
{
    vfn f = (vfn)(uintptr_t)R32(LINK_OPS + 0x3C);
    if (f) f();
    return 1;
}

__attribute__((used)) int link_hook40(void)              /* 0x23001C84: the long message at 0x2300B1B4 (length, bytes) to stock's 0x230035C0, then the hook */
{
    EXT(0x230035C0, void (*)(u32, const volatile u8 *, u32))(0, (const volatile u8 *)0x2300B1B5, R8(0x2300B1B4));
    vfn f = (vfn)(uintptr_t)R32(LINK_OPS + 0x40);
    if (f) f();
    return 1;
}

__attribute__((used)) void radio_stop(void)              /* 0x23001CC4: both radio interrupts off and not pending, the slot timer stopped and cleared, the radio
                                                              disabled, the radio's DPPI channels off (stock 0x0E0720A8, tail) */
{
    EXT(0x0E0737EC, void (*)(u32))(40);                    /* arm_irq_disable */
    R32(0xE000E284) = 0x100;                               /* NVIC ICPR1: IRQ 40 */
    EXT(0x0E0737EC, void (*)(u32))(44);
    R32(0xE000E284) = 0x1000;                              /* IRQ 44 */
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    t[0x004 / 4] = 1;                                      /* STOP */
    t[0x00C / 4] = 1;                                      /* CLEAR */
    t[0x14C / 4] = 0; t[0x140 / 4] = 0; t[0x148 / 4] = 0; t[0x144 / 4] = 0; t[0x150 / 4] = 0; t[0x154 / 4] = 0; t[0x158 / 4] = 0;
    t[0x54C / 4] = 0; t[0x548 / 4] = 0; t[0x544 / 4] = 0; t[0x540 / 4] = 0; t[0x550 / 4] = 0; t[0x554 / 4] = 0; t[0x558 / 4] = 0;
    R32(0x5302C010) = 1;                                   /* RADIO DISABLE */
    EXT(0x0E0720A8, void (*)(void))();
}

__attribute__((used)) void radio_off_ch3(void)           /* 0x23001D3C: the radio disabled, DPPI channel 3 off */
{
    R32(0x5302C010) = 1;
    DPPI_CLR = 8;
}

__attribute__((used)) void link_set_up(void)             /* 0x23001D54 */
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    g[2] = 1;
    g[4] = 0;
}

__attribute__((used)) int link_lost(void)               /* 0x23001D64: linked -> everything stopped, the link state back to "searching"; 3 when not linked */
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    BASE(g);
    if (!g[0])
        return 3;
    radio_stop();
    R8(0x2300B204) = 0;
    g[2] = 0;
    R8(0x2300B203) = 0;
    g[3] = 1;
    g[4] = 0;
    g[0x186] = 0;
    g[1] = 0;
    EXT(0x0E07DA5E, void (*)(u32, u32))(0x23009E18, 0);    /* atomic_set */
    EXT(0x0E07DA5E, void (*)(u32, u32))(0x23009E04, 1);
    return 1;                                              /* (stock returns r1 as atomic_set leaves it: the value, 1) */
}

__attribute__((used)) void connect_msg(u32 full, volatile u8 *m)   /* 0x23001DB4: the connect request (0xDA), with the address and the dongle's id when full */
{
#ifdef MOD_ABS
    ab_on = 0;                                             /* (relative until the receiver's 0xAE for this connect) */
#endif
    m[0] = 1;
    m[1] = 0xDA;
    m[2] = R8(0x2300B39B);
    if (full) {
        ((volatile struct un32 *)(m + 3))->v = R32(LINK_OPS + 0x18);
        m[7] = (u8)(R16(LINK_OPS + 0x10) >> 8);
        m[8] = (u8)R16(LINK_OPS + 0x10);
        m[9] = 0xFF;
#ifdef MOD_PLL
        m[10] = (SLOT_TPU > 1 ? 0xC7 : 0xC5) | AB_CAP;    /* (0xC6: --slot16, the fine step 0xAC in ticks; | 0x08: --abs) */                                      /* plan/31: we take the dongle's fine step (0xAB): the spare byte, 0xFF in stock */
#else
        m[10] = 0xFF;
#endif
        m[0] = 0xA;
    } else {
#ifdef MOD_PLL
        m[3] = (SLOT_TPU > 1 ? 0xC7 : 0xC5) | AB_CAP;                            /* (plan/31: the short connect's third byte; stock leaves it as it was) */
#endif
        m[7] = 0xFF;
        m[0] = 3;
    }
}

__attribute__((used)) void search_tick(void)            /* 0x23001DFC: searching with a limit: past twice the limit, the link down (stock 0x0E0724DC(0)), state 12 */
{
    if (!R8(0x2300B20E + 5))
        return;
    u32 n = R16(LINK_OPS + 0xE);
    if (!n)
        return;
    u32 c = R32(0x23009E94) + 1;
    R32(0x23009E94) = c;
    if (c < 2 * n)
        return;
    EXT(0x0E0724DC, void (*)(u32))(0);
    R8(0x23004767) = 0xC;
}

__attribute__((used)) void search_reset(void)           /* 0x23001E38 */
{
    R8(0x2300B20E + 5) = 0;
    R32(0x23009E94) = 0;
    R8(0x23004767) = 9;
}

__attribute__((used)) void long_pick(void)              /* 0x23002930: no long message in progress: the first of queues 3..6 with an entry */
{
    if (R8(0x2300B1F8))
        return;
    for (u32 i = 3; i < 7; i++)
        if (q_count(i)) {
            R8(0x2300B1F8) = (u8)i;
            return;
        }
}

__attribute__((used)) int ka_frame(volatile u8 *b)     /* 0x23002D04: the keep-alive frame */
{
    b[2] = 0xA8;
    b[0] = 7;
    return 1;
}


/* 0x230023D0: the rate's radio set-up from the rate code (0x2300B39A). Two code sets: 0x80 / 0x40 / 0x20 / 0x10 and 0x08 / 0x04 / 0x02 / 0x01 (= 0x10).
   MOD_GRID125 (plan/29): every rate below 4 kHz on 4 kHz's values (the 125 us grid); the code the dongle is told (0x2300B39B) stays the true one. */
__attribute__((used)) void rate_set(void)
{
    u32 c = R8(0x2300B39A), r = c;
    u32 slot, hop, b398, b399, b39d, b397, lim, lim2;
#ifdef MOD_GRID125
    if (c == 0x20 || c == 0x10 || c == 0x08 || c == 0x04 || c == 0x02 || c == 0x01)
        r = 0x40;
#endif
    switch (r) {
    case 0x80: slot = 125;  hop = 4;  b398 = 3; b399 = 1; b39d = 1; b397 = 0x40; lim = 96;  lim2 = 72; break;
    case 0x40: slot = 125;  hop = 4;  b398 = 3; b399 = 1; b39d = 2; b397 = 0x40; lim = 96;  lim2 = 72; break;
    case 0x20: slot = 250;  hop = 4;  b398 = 2; b399 = 2; b39d = 2; b397 = 0x20; lim = 60;  lim2 = 48; break;
    case 0x10: case 0x01:
               slot = 500;  hop = 4;  b398 = 2; b399 = 2; b39d = 2; b397 = 0x10; lim = 30;  lim2 = 10; break;
    case 0x02: slot = 1000; hop = 6;  b398 = 4; b399 = 2; b39d = 2; b397 = 8;    lim = 30;  lim2 = 20; break;
    case 0x04: slot = 1000; hop = 8;  b398 = 2; b399 = 2; b39d = 4; b397 = 8;    lim = 50;  lim2 = 40; break;
    case 0x08: slot = 1000; hop = 12; b398 = 2; b399 = 2; b39d = 8; b397 = 8;    lim = 100; lim2 = 90; break;
    default: return;
    }
    R16(0x2300A962) = (u16)slot;
    R32(0x23009E8C) = hop;
    R8(0x2300B39D) = (u8)b39d;
    R8(0x2300B398) = (u8)b398;
    R8(0x2300B397) = (u8)b397;
    R8(0x2300B399) = (u8)b399;
    R16(0x2300A956) = (u16)lim;
    R16(0x2300A954) = (u16)lim2;
    R8(0x2300B39B) = (u8)c;
    R16(0x2300A960) = 250;
}

/* 0x2300284C: a message of `len` bytes as 5-byte chunks into the radio's queue `type` (stock 0x0E072608), each with its header (type | last << 3 |
   number << 4); stops at the first the queue refuses -> 0, else the last put's result */
__attribute__((used)) u32 send_chunks(u32 type, const u8 *d, u32 len)
{
    u32 n = (u16)((len + 4) / 5 - 1), i = 0, rem = len, r = 0;
    for (;;) {
        u32 last = i == n, k = last ? rem : 5;
        u8 b[16] __attribute__((aligned(4)));
        for (u32 j = 1; j < 16; j++) b[j] = 0;
        b[0] = (u8)(type | last << 3 | (i + 1) << 4);
        copy(b + 1, d, k);
        r = EXT(0x0E072608, u32 (*)(u32, const u8 *, u32))(type, b, (u8)(k + 1));
        if (!r)
            return 0;
        i = (u8)(i + 1);
        d += k;
        rem = (u16)(rem - k);
        if (i > n)
            return r;
    }
}

/* 0x23002508: the link's start (searching or linked, by g[5]): the radio disabled, the link's bookkeeping cleared, the rate, the connect message,
   the radio and the slot timer programmed, both interrupts on; then the ops table's +0x2C hook when linked */
__attribute__((used)) void link_start(void)
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(g);
    if (!g[0] || !g[3])
        return;
    RADIO(0x220) = 0;
    RADIO(0x10) = 1;
    while (!RADIO(0x220))
        ;
    g[3] = 0;
    R8(0x2300B1FF) = 0; R8(0x2300B200) = 0; g[4] = 1; R8(0x2300B396) = 0; R8(0x2300B1FE) = 0; R8(0x2300B3A6) = 0; R8(0x2300B1FA) = 0;
    R8(0x2300B1F9) = 0; R8(0x2300B39C) = 0; R8(0x2300B1F5) = 0; R8(0x2300B1F7) = 0; R8(0x2300B1F6) = 0; R8(0x2300B1F4) = 0; R8(0x2300B39E) = 0;
    RADIO(0xED0) = 0x2300B294;
    rate_set();
    connect_msg(g[5], (volatile u8 *)0x2300B214);
    copy((void *)0x2300B294, (void *)0x2300B214, g[6] + 1u);
    BASE(t);
    if (g[5]) {
        R8(0x2300B207) = 0;
        RADIO(0xE3C) = 0;
        RADIO(0xE40) = 1;
        RADIO(0x710) = 3;
        RADIO(0x708) = R8(0x2300476C + R8(0x2300B3A6));
        t[0x54C / 4] = SU(500);
    } else {
        R8(0x2300B207) = 1;
        RADIO(0xE3C) = 1;
        RADIO(0xE40) = 2;
        RADIO(0x710) = 0x1C;
        RADIO(0x708) = R8(0x23004768 + 2u * R8(0x2300B206) + R8(0x2300B3A6));
        t[0x54C / 4] = SU(R16(0x2300A960));
    }
    t[0x540 / 4] = t[0x54C / 4] - SU(0x64);
    t[0x548 / 4] = t[0x54C / 4] - SU(0x11);
    t[0x544 / 4] = 0;
    t[0x550 / 4] = 0;
    t[0x554 / 4] = t[0x54C / 4] - SU(0x2F);
    t[0x558 / 4] = t[0x54C / 4] - SU(0xA);
    DPPI_SET = 2;
    DPPI_CLR = 1;
    DPPI_SET = 8;
    DPPI_SET = 0x10;
    RADIO(0x400) |= 4;
    RADIO(0x400) |= 0x40000;
    EXT(0x0E0737D0, void (*)(u32))(44);                    /* arm_irq_enable */
    RADIO(0) = 1;                                          /* TXEN */
    g[0x186] = 1;
    t[0x308 / 4] = 0x100000;
    t[0x304 / 4] = 0x200000;
    t[0x00C / 4] = 1;
    t[0x000 / 4] = 1;
    EXT(0x0E0737D0, void (*)(u32))(40);
    if (g[5]) {
        vfn f = (vfn)(uintptr_t)R32(LINK_OPS + 0x2C);
        if (f) f();
    }
}

/* ---- the receive side (2026-11-28): the rings of what the dongle sends (blocks of 0x142 at 0x2300B3A7: [0] full, [1] empty, [2] head, [3] tail,
   [4] size; entries of 13 bytes from the block: +0xA length, +0xB data), the hand-over to the settings command and the message queue */
#define RRING(i) ((volatile u8 *)(uintptr_t)(0x2300B3A7u + 0x142u * (i)))

__attribute__((used)) u32 rring_put(u32 i, const u8 *src, u32 len)   /* 0x230035C0 */
{
    volatile u8 *b = RRING(i);
    BASE(b);
    if (b[0] || !src || !len)
        return 0;
    u32 e = 13u * b[2];
    b[e + 0xA] = (u8)len;
    copy(b + e + 0xB, src, len);
    u32 n = b[2] + 1u, s = b[4];
    n = (u8)(s ? n % s : n);                               /* (stock's udiv by 0 is 0: the head goes on) */
    b[2] = (u8)n;
    if (b[3] == n)
        b[0] = 1;
    b[1] = 0;
    return 1;
}

__attribute__((used)) u32 rring_get(u32 i, u8 *dst, u8 *lenp)   /* 0x23003628 */
{
    volatile u8 *b = RRING(i);
    BASE(b);
    if (b[1] || !dst || !lenp)
        return 0;
    u32 e = 13u * b[3];
    *lenp = b[e + 0xA];
    e = 13u * b[3];
    copy(dst, b + e + 0xB, b[e + 0xA]);
    u32 n = (u8)(b[3] + 1u);
    if (b[4] <= n)
        n = 0;
    b[3] = (u8)n;
    if (b[2] == n)
        b[1] = 1;
    b[0] = 0;
    return 1;
}

__attribute__((used)) u32 msg_take(volatile u32 *p)   /* 0x2300239C: the next message from the dongle into *p (its length byte, then the data) */
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    if (!g[0])
        return 3;
    if (!g[1])
        return 7;
    if (!p)
        return 5;
    u8 *d = (u8 *)(uintptr_t)*p;
    if (!d)
        return 6;
    return rring_get(0, d + 1, d) ? 1 : 6;
}

__attribute__((used)) void long_done(const u8 *src, u32 len)   /* 0x230018D8: a whole long message to the settings command's buffer, its thread woken */
{
    if (R8(0x2300AE67))
        return;
    volatile u8 *p = (volatile u8 *)0x23009CE4;
    for (u32 k = 0; k < 0x40; k++) p[k] = 0;
    copy(p, src, len);
    R8(0x2300AE67) = 1;
    EXT(0x0E07B370, void (*)(u32))(0x23005C44);            /* k_sem_give */
}

__attribute__((used)) u32 msg_post(const volatile u8 *m)   /* 0x2300188C: one byte to the message queue 0x230084D4 (full: purged, then again) */
{
    if (!__atomic_load_n((u32 *)0x2300855C, __ATOMIC_ACQUIRE))
        return 0;
    u32 k = irq_lock();
    u32 v = *m;
    irq_unlock(k);
    while (EXT(0x0E07B000, int (*)(u32, u32 *, u32, u32))(0x230084D4, &v, 0, 0))   /* k_msgq_put, no wait */
        EXT(0x0E082A86, void (*)(u32))(0x230084D4);       /* k_msgq_purge */
    return 1;
}

/* 0x23001918: the long-message thread. Each message from the dongle ([0] length, [1] header: type & 7 | last << 3 | number << 4, then data) of type 5
   (to the settings command: long_done) or 4 (to the message queue when its +1 byte is 1: msg_post) is gathered into its buffer; number 1 starts over */
typedef struct { u32 cnt, len, buf, lim; } lm_t;            /* (addresses: the bytes gathered, the bytes counted, the buffer (its [0] the total), the limit byte) */
static __attribute__((noinline)) void lm_part(u32 cnt, u32 len, u32 buf, const u8 *src, u32 n, u32 num, u32 last, u32 type)
{
    if (num == 1) {
        R8(cnt) = 0;
        R8(len) = 0;
        R8(buf) = 0;
    }
    u32 c = R8(cnt), l = R8(len);
    u8 *dst = (u8 *)(uintptr_t)(buf + c + 1);
    if (!last) {
        copy(dst, src, n);
        R8(buf) = (u8)(R8(buf) + n);
        R8(cnt) = (u8)(c + n);
        R8(len) = (u8)(l + n);
        return;
    }
    u32 room = (u8)(R8(0x23009D9D) - l), tot;
    if (room && n > room) {
        copy(dst, src, room);
        tot = R8(buf) + room;
    } else {
        copy(dst, src, n);
        tot = R8(buf) + n;
    }
    if (type == 5) {
        R8(buf) = (u8)tot;
        R8(cnt) = 0;
        R8(len) = 0;
        long_done((const u8 *)(uintptr_t)(buf + 1), (u8)tot);
    } else {
        R8(cnt) = 0;
        R8(len) = 0;
        R8(buf) = (u8)tot;
        if (R8(buf + 1) == 1)
            msg_post((const volatile u8 *)(uintptr_t)(buf + 2));
    }
}

__attribute__((used, noreturn)) void long_thread(void)
{
    u8 m[0x4C] __attribute__((aligned(4)));
    volatile u32 p = 0;
    for (;;) {
        EXT(0x0E07B3D8, int (*)(u32, s64))(0x23005C64, -1);         /* k_sem_take, forever */
        p = (u32)(uintptr_t)m;
        EXT(0x0E07B17C, int (*)(u32, s64))(0x23009D5C, -1);         /* k_mutex_lock */
        u32 r = msg_take(&p);
        EXT(0x0E07B26C, int (*)(u32))(0x23009D5C);                  /* k_mutex_unlock */
        if (r != 1)
            continue;
        u32 h = m[1], n = (u8)(m[0] - 1), type = h & 7, last = h >> 3 & 1, num = h >> 4;
        if (type == 4)
            lm_part(0x2300B0E5, 0x2300B0E4, 0x2300B0E8, m + 2, n, num, last, 4);
        else if (type == 5)
            lm_part(0x2300B0E7, 0x2300B0E6, 0x2300B12D, m + 2, n, num, last, 5);
    }
}

/* 0x23002714: the link's thread: a requested (re)start (twice in a row), then the ops table's events by their counters; a pass every 32 ticks */
__attribute__((used, noreturn)) void link_thread(void)
{
    vfn f;
    for (;;) {
        u32 s = a_load(0x23009E04);
        if (s) {
            __atomic_fetch_add((u32 *)0x23009E18, 1, __ATOMIC_ACQ_REL);
            if ((int)a_load(0x23009E18) > 1) {
                link_start();
                a_set(0x23009E04, 0);
                a_set(0x23009E18, 0);
            }
        } else if (a_load(0x23009E0C)) {
            R16(0x2300A940) = 0;
            R8(0x2300AACE) = 1;
            if ((f = (vfn)(uintptr_t)R32(LINK_OPS + 0x24))) f();
            a_set(0x23009E0C, 0);
        } else if (a_load(0x23009E08)) {
            __atomic_fetch_add((u32 *)0x23009E1C, 1, __ATOMIC_ACQ_REL);
            if ((int)a_load(0x23009E1C) > 0x63) {
                if ((f = (vfn)(uintptr_t)R32(LINK_OPS + 0x28))) {
                    f();
                    a_set(0x23009E08, 0);
                    a_set(0x23009E1C, 0);
                }
                R8(0x2300B20D) = 0;
            }
        } else if (a_load(0x23009E00)) {
            __atomic_fetch_add((u32 *)0x23009E14, 1, __ATOMIC_ACQ_REL);
            if ((int)a_load(0x23009E14) > 9) {
                if ((f = (vfn)(uintptr_t)R32(LINK_OPS + 0x30))) f();
                a_set(0x23009E00, 0);
                a_set(0x23009E14, 0);
            }
        } else if (a_load(0x23009DFC)) {
            __atomic_fetch_add((u32 *)0x23009E10, 1, __ATOMIC_ACQ_REL);
            if ((int)a_load(0x23009E10) > 9) {
                if ((f = (vfn)(uintptr_t)R32(LINK_OPS + 0x34))) f();
                a_set(0x23009DFC, 0);
                a_set(0x23009E10, 0);
            }
        }
        EXT(0x0E07BEE0, s32 (*)(s64))(32);                 /* k_sleep */
    }
}

/* 0x23003344: a frame now, mid-slot (stock's fast path from the button interrupt, 0x230014C8): the byte v, when the radio is idle and the slot has
   more than 0x55 + 10 us left; the radio straight to TXEN, the frame [3, header, 2, (v | 0x2300B20D) & 0x1F] -> 1 */
__attribute__((used)) int send_now(u32 v)
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    R8(0x2300B20B) = (u8)v;
    t[0x5C / 4] = 1;                                       /* CAPTURE[7] */
    if (RADIO(0x520) != 0)
        return 1;
    if ((u32)(SU(R16(0x2300A962)) - t[0x55C / 4] - SU(10)) <= SU(0x55))
        return 1;
    RADIO(0) = 1;
    RADIO(0x400) |= 0x20000;
    RADIO(0x400) &= ~4u;
    DPPI_CLR = 8;
    t[0x308 / 4] = 0x100000;
    RADIO(0xED0) = 0x2300B354;
    volatile u8 *b = (volatile u8 *)TXB;
    BASE(b);
    b[0] = 2;
    b[2] = 2;
    b[3] = (u8)((R8(0x2300B20D) | R8(0x2300B20B)) & 0x1F);
    b[0] = (u8)(b[0] + 1);
    if (HOPCNT && !R8(0x2300B39F) && !(R8(0x2300B39A) & 0x80))
        HOPCNT = HOPCNT - 1;
    R8(0x2300B39F) = 0;
    TXT(1);
    tx_frame(HOPCNT);
    R8(0x2300B20E + 0x186) = 4;
    R8(0x2300B208) = 1;
    return 1;
}
#endif

static __attribute__((noinline)) void listen_mode1(void)
{
    DPPI_SET = 1;
    DPPI_SET = 4;
    RADIO(0x400) &= ~4u;
    DPPI_CLR = 8;
    R32(0x53028308) = 0x100000;
}

static void search(void)
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    if (!g[4])
        return;
    if (STATE != 3 && STATE != 1)
        return;
    DPPI_SET = 0x10;
    RADIO(0xED0) = 0x2300B294;
    u32 c = (u8)(R8(0x2300B39E) + 1), set = g[5], lim = set ? 1 : 2;
    if (c >= lim) {
        R8(0x2300B39E) = 0;
        u32 i = (R8(0x2300B3A5) + 1) & 1;
        R8(0x2300B3A5) = (u8)i;
        set_channel(set ? R8(0x2300476C + i) : R8(0x23004768 + 2u * R8(0x2300B206) + i));
    } else {
        R8(0x2300B39E) = (u8)c;
    }
    copy_cold((void *)0x2300B294, (void *)0x2300B214, R8(0x2300B214) + 1u);
    STATE = 1;
}

__attribute__((used)) void slot_start(void)
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    BASE(g);
    if (!g[2]) {
        search();
        return;
    }
    u32 st = g[0x186];
    if (st == 4 || st == 6) {                              /* not acked: the same frame again, with the resend marks */
        if (!g[1]) {
            u32 c = (u8)(R8(0x2300B201) + 1);
            if (c > 3) {
                R8(0x2300B201) = 0;
                EXT(0x23001D64, void (*)(void))();
                return;
            }
            R8(0x2300B201) = (u8)c;
        }
        DPPI_SET = 2;
        DPPI_SET = 0x10;
        RADIO(0x710) = 0x1C;
        if (g[1]) {
            hop_step();
            R8(0x2300B39F) = 1;
        }
#ifdef MOD_ABS
        {
            volatile u8 *b = (volatile u8 *)TXB;
            if (ab_on && b[0] == 7 && b[2] == 0x0A) {      /* a totals frame resent: the motion since into its totals (merge on resend) */
                s16 d[2];
                if (q_get(2, (u8 *)d, 4)) {
                    ab_x = (u16)(ab_x + (u16)d[0]);
                    ab_y = (u16)(ab_y + (u16)d[1]);
                }
                b[4] = (u8)ab_x; b[5] = (u8)(ab_x >> 8); b[6] = (u8)ab_y; b[7] = (u8)(ab_y >> 8);
            }
        }
#endif
        TXT(2);
        tx_frame(HOPCNT);
        g[0x186] = 4;
        R8(0x2300B172) = 0;
        return;
    }
    if (st != 8)
        return;
    volatile u8 *f = (volatile u8 *)0x2300B1F4;            /* +0 frame ready, +1 send at once, +6 B1FA, +8 .. */
    BASE(f);
    R8(0x2300B39C) = (u8)(R8(0x2300B39C) + 1);
    if (!g[1]) {                                           /* link not up: an empty frame every slot */
        DPPI_SET = 1;
        DPPI_SET = 4;
        tx_dma();
        keepalive();
        TXT(3);
        tx_frame(0);
        g[0x186] = 4;
        f[0xE] = 0;
        goto out;
    }
    if (!f[0] && frame_build((u8 *)0x2300B174)) {
        f[0] = 1;
        if (!(q_count(0) && q_count(1) && q_count(2)))
            f[1] = 1;
    }
    if (R8(0x2300B173))
        f[0xC] = 1;
    if (R8(0x2300B39C) < R8(0x2300B39D) && !f[1] && !f[0xC])
        goto idle;
    if (!f[0]) {
        if (!f[0xC]) {
            R8(0x2300B39C) = 0;
            goto idle;
        }
        tx_dma();
        keepalive();
        TXT(4);
        tx_frame(HOPCNT);
        f[0xE] = 0;
        g[0x186] = 4;
        f[0xC] = 0;
        if (R8(0x2300B399) == 1)
            listen_mode1();
        R8(0x2300B39C) = 0;
        goto out;
    }
    tx_dma();
    copy((void *)TXB, (void *)0x2300B174, R8(0x2300B174) + 1u);
    if (HOPCNT && !R8(0x2300B39F) && !(R8(0x2300B39A) & 0x80))
        HOPCNT = HOPCNT - 1;
    R8(0x2300B39F) = 0;
    TXT(5);
    tx_frame(HOPCNT);
    f[0xE] = 0;
    f[9] = f[6];
    f[6] = 0;
    g[0x186] = 4;
    f[8] = f[5];
    f[5] = 0;
    if (R8(0x2300B399) == 1)
        listen_mode1();
    f[0xC] = 0;
    f[0xB] = 0;
    f[0] = 0;
    f[0xA] = 1;
    R8(0x2300B39C) = 0;
    R8(0x2300B396) = 0;
    f[1] = 0;
    goto out;
idle:
    hop_step();
    {
        u32 m = R8(0x2300B399);
        if (m == 1) {
            DPPI_CLR = 4;
            DPPI_CLR = 1;
            RADIO(0x400) &= ~4u;
            RADIO(0x10) = 1;
            DPPI_CLR = 8;
            R32(0x53028304) = 0x100000;
            u32 v = SU(R16(0x2300A962));
            R32(0x53028540) = v - SU(0x29);
            R32(0x53028550) = v - SU(0x3F);
        } else if (m == 2) {
            RADIO(0x400) &= ~4u;
            RADIO(0x10) = 1;
            DPPI_CLR = 8;
        }
    }
out:
    R8(0x2300B172) = 1;
}

/* ---- 0x23002954: the slot boundary: apply a moved grid, count the idle listening, the link time-out, the link quality figure */
#define TMR(o) R32(0x53028000 + (o))
typedef u32 (*f2_t)(u32, u32);
typedef u32 (*f1_t)(u32);
#define FADD EXT(0x0E0677AC, f2_t)                         /* libgcc soft float, as bit patterns */
#define FSUB EXT(0x0E0677A8, f2_t)
#define FMUL EXT(0x0E0679BC, f2_t)
#define FDIV EXT(0x0E067B24, f2_t)
#define FGE  EXT(0x0E067D20, f2_t)
#define FUI  EXT(0x0E06790C, f1_t)
#define FFIX EXT(0x0E067D48, f1_t)

#if SLOT_TPU > 1
static volatile s8 rate_v;                                 /* plan/40 A: the slot clock's trim from the dongle (0xAD), 1/4 ppm of the slot: +1 tick on a slot each time rate_acc
                                                              passes 2000 (rate_v / 2000 ticks a slot), so the grid keeps its phase to the host's SOF through pauses */
static s32 rate_acc;
#endif
static __attribute__((noinline)) void grid_tail(u32 cc1, u32 cc0, u32 cc4)
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    t[0x544 / 4] = cc1;
    t[0x540 / 4] = cc0;
    t[0x550 / 4] = cc4;
    t[0x554 / 4] = t[0x54C / 4] - SU(0x2F);
    t[0x558 / 4] = t[0x54C / 4] - SU(0xA);
}

__attribute__((used)) void slot_boundary(void)
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    volatile u32 *t = (volatile u32 *)0x53028000;
    volatile u8 *f = (volatile u8 *)0x2300B1F4;            /* +2 B1F6, +3 B1F7, +A B1FE, +B B1FF, +C B200 */
    BASE(g);
    if (!g[0])
        return;
    u32 st = g[0x186];
    if (st == 4) {
        u32 m = R8(0x2300B399);
        if (m == 1 || m == 2) {
            BASE(t);
            u32 now = t[0x54C / 4], p = SU(R16(0x2300A962));
#if SLOT_TPU > 1
            rate_acc += rate_v;                            /* (plan/40 A: this slot's tick of the trim) */
            if (rate_acc >= 2000) { rate_acc -= 2000; p++; }
            else if (rate_acc <= -2000) { rate_acc += 2000; p--; }
#endif
            if (now != p) {                                /* the period changed: back to it (with the trim's tick, plan/40 A) */
                TR(TR_GRID, 0x200);
                t[0x54C / 4] = p;
                t[0x548 / 4] = t[0x54C / 4] - SU(0x11);
                if (m == 1) {
                    grid_tail(t[0x54C / 4] - SU(0x10), 0, 0);
                } else {
                    t[0x544 / 4] = 0;
                    t[0x540 / 4] = t[0x54C / 4] - SU(0x29);
                    t[0x550 / 4] = t[0x54C / 4] - SU(0x3F);
                    t[0x554 / 4] = t[0x54C / 4] - SU(0x2F);
                    t[0x558 / 4] = t[0x54C / 4] - SU(0xA);
                }
            }
        }
    } else if (st == 8 && R8(0x2300B172) && g[1]) {
        BASE(f);
        volatile u8 *c = (volatile u8 *)0x2300B396;        /* +0 misses, +1, +2 limits, +3 mode, +7 listen every */
        BASE(c);
        if (!f[0xA]) {
            u32 m = c[3];
            if (m == 1) {
                u32 n = (u8)(f[0xB] + 1);
                int lim = (int)c[7] - 1;
                f[0xB] = (u8)n;
                if ((int)n >= lim) {
                    f[0xB] = 0;
                    u32 k = (u8)(c[0] + 1);
                    u32 l = c[2];
                    c[0] = (u8)k;
                    if (l > k) {
                        f[0xC] = 1;
                    } else {
                        c[0] = 0;
                        f[0xA] = 1;
                    }
                    R8(0x2300B172) = 0;
                }
            } else if (m == 2 && c[0] >= c[2]) {
                c[0] = 0;
                f[0xA] = 1;
            }
        } else {
            u32 n = (u8)(f[0xB] + 1);
            u32 l = c[1];
            f[0xB] = (u8)n;
            if (l <= n) {
                f[0xB] = 0;
                f[0xC] = 1;
                R8(0x2300B172) = 0;
            }
        }
    }
    if (!g[2]) {
        EXT(0x23001DFC, void (*)(void))();
        return;
    }
    if (R8(0x2300B1F7) && !R8(0x2300B1F6)) {
        R8(0x2300B1F6) = 1;
        R16(0x2300A958) = R16(0x2300A954);
    }
    if (g[1]) {
        u32 n = (u16)(R16(0x2300A958) + 1);
        u32 lim = R16(0x2300A956);
        R16(0x2300A958) = (u16)n;
        if (lim <= n) {                                    /* link lost */
            R16(0x2300A958) = 0;
            EXT(0x23001D64, void (*)(void))();
            a_set(0x23009E08, 1);
            a_set(0x23009E1C, 0);
        }
        u32 q = R8(0x2300B1F7) ? 0 : FUI(R16(0x2300A958));
        u32 x = FADD(R32(0x23009E84), 0x3F800000);
        R32(0x23009E88) = q;
        R32(0x23009E84) = x;
        if (FGE(x, 0x43C80000)) {                          /* every 400 slots: (400 - lost) / n x 100 */
            u32 v = (u8)FFIX(FMUL(FDIV(FSUB(0x43C80000, q), x), 0x42C80000));
            u32 old = R8(0x2300B395);
            int d = v >= old ? (int)(v - old) : (int)(old - v);
            if (d > 0x19)
                R8(0x2300AACE) = 1;
            R8(0x2300B395) = (u8)v;
            R32(0x23009E84) = 0;
        }
    }
    EXT(0x23002930, void (*)(void))();
}

/* ---- 0x23001E58: the radio's interrupt (vector 44's body): packet done (21C), CRC ok / address events (208, 20C); the ACK */
static inline void ack_found(u32 off, u32 prof)            /* the dongle answered: its hop list and address, the link's first slot */
{
    (void)off;
    u32 p = R8(0x23004770 + prof);
    R8(0x2300B207) = (u8)p;
    RADIO(0xE3C) = p;
    RADIO(0xE40) = 1u << p;
    set_channel(R8(0x2300B3A0));
    RADIO(0xED0) = 0x2300B354;
    RADIO(0x710) = 0x18;
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    BASE(g);
    g[2] = 1;
    g[4] = 0;
    HOPCNT = 0;
}

static void ack_search(void)
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    BASE(g);
    if (RADIO(0xE0C) != 1 || RADIO(0xE10) != R8(0x2300B207)) {
        RADIO(0x10) = 1;
        return;
    }
    copy_cold(g + 0x46, g + 0x86, g[0x86] + 1u);
    u32 pair = g[5];
    if (g[0x46] != (pair ? 0xB : 0xA) || g[0x47] != 0xAD)
        return;
    RADIO(0x10) = 1;
    DPPI_CLR = 8;
    DPPI_SET = 8;
    TMR(0x548) = TMR(0x54C) - SU(0x11);
    TMR(0x544) = 0;
    TMR(0x550) = 0;
    g[0x186] = 8;
    R8(0x2300B202) = 1;
    const u8 *h = (const u8 *)g + 0x48;
    u32 prof;
    if (pair) {
        R8(0x2300B204) = 0;
        R8(0x2300B203) = 0;
        prof = *h++;
        R8(0x2300B205) = (u8)prof;
    } else {
        prof = R8(0x2300B206);
    }
    R32(0x2300B3A0) = ((const struct un32 *)h)->v;
    R8(0x2300B3A4) = h[4];
    R8(0x2300A95C) = 0;
    ack_found(0, prof);
}

static __attribute__((noinline)) void grid_shift(void)     /* 0xAA: the dongle moves our slot grid */
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    TR(TR_GRID, 0x100 | R8(0x2300B357));
    t[0x54C / 4] = SU(R16(0x2300A962) + R8(0x2300B357));
    t[0x548 / 4] = t[0x54C / 4] - SU(0x11);
    grid_tail(t[0x54C / 4] - SU(0x10), 0, 0);
}

#ifdef MOD_PLL
#if SLOT_TPU > 1
static __attribute__((noinline)) void grid_fine16(void)    /* 0xAC (--slot16, plan/38): the dongle's step in slot-timer ticks (1/16 us, signed byte) */
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    s32 d = (s8)R8(0x2300B357);
    TR(TR_GRID, 0x300 | (u8)d);
    t[0x54C / 4] = (u32)((s32)SU(R16(0x2300A962)) + d);
    t[0x548 / 4] = t[0x54C / 4] - SU(0x11);
    grid_tail(t[0x54C / 4] - SU(0x10), 0, 0);
}
#endif
static __attribute__((noinline)) void grid_fine(void)      /* 0xAB (plan/31): the dongle's phase-locked loop moves our grid by a signed step (-8..8 us), as 0xAA does */
{
    volatile u32 *t = (volatile u32 *)0x53028000;
    BASE(t);
    s32 d = (s8)R8(0x2300B357);
    if (d < -8 || d > 8)
        return;
    TR(TR_GRID, (u8)d);
    t[0x54C / 4] = (u32)SU((s32)R16(0x2300A962) + d);
    t[0x548 / 4] = t[0x54C / 4] - SU(0x11);
    grid_tail(t[0x54C / 4] - SU(0x10), 0, 0);
}
#endif

static void ack_linked(void)
{
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    volatile u8 *f = (volatile u8 *)0x2300B1F4;
    BASE(g);
    if (RADIO(0xE0C) != 1 || RADIO(0xE10) != R8(0x2300B207))
        return;
    u32 m = R8(0x2300B399);
    BASE(f);
    if (m == 1) {
        if (g[0x148] != 0xA8) {
            if (f[0xA] == 1)
                listen_mode1();
            f[0xA] = 0;
            f[0xB] = 0;
            R8(0x2300B396) = 0;
        }
        DPPI_CLR = 2;
    } else if (m == 2) {
        RADIO(0x400) &= ~4u;
        RADIO(0x10) = 1;
        DPPI_CLR = 8;
        DPPI_CLR = 2;
        if (g[0x148] != 0xA8) {
            f[0xA] = 0;
            f[0xB] = 0;
            R8(0x2300B396) = 0;
        }
    }
    RADIO(0x710) = 0x18;
    f[0xE] = 1;
    u32 v = R8(0x2300B204);
    g[0x186] = 8;
    if (!(((v + 1) ^ g[0x147]) & 1)) {                     /* our frame was received */
        R8(0x2300B204) = (u8)(v ^ 1);
        u32 k = f[9];
        if (k && f[8]) {
            if (k > 2)
                f[7] = 0;
            f[9] = 0;
            f[8] = 0;
        }
        R8(0x2300B173) = 0;
    }
    u32 t = R8(0x2300B203);
#ifdef MOD_OTA                                             /* plan/47: a coded item (0xAA..0xAE) is a 2-byte payload (length 3); a relayed message's 5-byte piece
                                                              (length 6) whose header happens to be 0xAA..0xAE (type 2..6 | last | piece 10) is the message's */
#define PL_CODE (g[0x146] == 6 ? 0u : (u32)g[0x148])
#else
#define PL_CODE g[0x148]
#endif
    if (!((t ^ g[0x147] >> 1) & 1)) {                      /* a new payload from the dongle */
        if (PL_CODE == 0xAA) {
            R8(0x2300B203) = (u8)(t ^ 1);
            grid_shift();
            R8(0x2300B173) = 1;
#ifdef MOD_PLL
        } else if (PL_CODE == 0xAB) {
            R8(0x2300B203) = (u8)(t ^ 1);
            grid_fine();
            R8(0x2300B173) = 1;
#if SLOT_TPU > 1
        } else if (PL_CODE == 0xAC) {
            R8(0x2300B203) = (u8)(t ^ 1);
            grid_fine16();
            R8(0x2300B173) = 1;
        } else if (PL_CODE == 0xAD) {                     /* plan/40 A: the slot clock's trim (capability 0xC7) */
            R8(0x2300B203) = (u8)(t ^ 1);
            rate_v = (s8)R8(0x2300B357);
            TR(TR_GRID, 0x400 | (u8)rate_v);
            R8(0x2300B173) = 1;
#endif
#ifdef MOD_ABS
        } else if (PL_CODE == 0xAE) {                     /* --abs: the receiver decodes totals: from the next frame on, from 0 */
            R8(0x2300B203) = (u8)(t ^ 1);
            ab_x = ab_y = 0;
            ab_on = 1;
            TR(TR_GRID, 0x800);
            R8(0x2300B173) = 1;
#endif
#endif
        } else if (g[0x148] != 0xA8 && !R8(0x2300B3A7)) {
            R8(0x2300B203) = (u8)(R8(0x2300B203) ^ 1);
            copy_cold((void *)0x2300B1B5, g + 0x148, 5);
            R8(0x2300B1B4) = 5;
#ifdef MOD_OTA
            R8(0x2300B173) = 1;                            /* plan/47: answer in the next slot (a keep-alive carries the toggle), as for the coded items:
                                                              a relayed request's next 5 bytes come one slot later instead of at the idle keep-alive */
#endif
            u32 cb = R32(0x23009E64);
            if (cb)
                ((void (*)(void))(uintptr_t)cb)();
        }
    }
    if (!R8(0x2300B1F7))
        R16(0x2300A958) = 0;
    if (g[1])
        return;
    g[1] = 1;                                              /* the link is up */
    RADIO(0x710) = 0x18;
    g[2] = 1;
    g[4] = 0;
    m = R8(0x2300B399);
    if (m == 1) {
        DPPI_SET = 1;
        DPPI_SET = 4;
        RADIO(0x400) &= ~4u;
        DPPI_CLR = 8;
        TMR(0x550) = 0;
    } else if (m == 2) {
        DPPI_CLR = 4;
        DPPI_CLR = 1;
        TMR(0x304) = 0x100000;
        u32 p = SU(R16(0x2300A962));
        TMR(0x540) = p - SU(0x29);
        TMR(0x550) = p - SU(0x3F);
        TMR(0x544) = 0;
    }
    f[0xA] = 1;
    f[0xB] = 0;
    R8(0x2300B396) = 0;
    if (a_load(0x23009E08))
        a_set(0x23009E08, 0);
    a_set(0x23009E0C, 1);
    if (g[5]) {                                            /* a pairing finished */
        u8 p = R8(0x2300B205);
        R8(0x2300B206) = p;
        R8(0x23009E2B) = p;
        g[5] = 0;
        R32(0x23009E94) = 0;
        R8(0x23004767) = 9;
        a_set(0x23009E00, 1);
        a_set(0x23009E14, 0);
    }
}

__attribute__((used)) void radio_irq(void)
{
#ifdef MOD_OTA
    if (bk_on) {
        if (bk_on == 1) {
            bk_radio();
            return;
        }
        if (bk_peek())
            return;
    }
#endif
    volatile u8 *g = (volatile u8 *)0x2300B20E;
    volatile u32 *r = (volatile u32 *)0x5302C000;
    TRX(TR_RADIO, (r[0x21C / 4] & 1) | (r[0x208 / 4] & 1) << 1 | (r[0x20C / 4] & 1) << 2 | (u32)g[0x186] << 8);   /* (the events pending: bit 0 21C,
                                                              1 208, 2 20C; the link state; 2026-12-04, which of the five interrupts per exchange is which) */
    BASE(r);
    if (r[0x21C / 4] == 1) {
        r[0x21C / 4] = 0;
        BASE(g);
        u32 st = g[0x186];
        if (st == 6) {
            ack_linked();
        } else if (st == 4) {                              /* sent: acked or not */
            if (R8(0x2300B208)) {
                r[0x400 / 4] &= ~0x20000u;
                g[0x186] = 8;
                R8(0x2300B208) = 0;
            } else {
                g[0x186] = 6;
                if (R8(0x2300B399) == 2)
                    DPPI_SET = 8;
            }
        } else if (st == 1) {
            g[0x186] = 3;
        } else if (st == 3) {
            ack_search();
        }
    }
    if (r[0x208 / 4] == 1) {
        r[0x208 / 4] = 0;
        DPPI_CLR = 0x10;
    }
    if (r[0x20C / 4] == 1) {
        if (STATE == 6 && R8(0x2300B399) == 1 && (TMR(0x300) & 0x100000)) {
            r[0x400 / 4] &= ~4u;
            DPPI_CLR = 8;
            DPPI_SET = 1;
            DPPI_SET = 4;
        }
        r[0x20C / 4] = 0;
    }
}

#if LINK_C
/* ---- 0x23001058 / 0x23001130: a button's GPIOTE edge interrupt (vector 105's channels: falling / rising). ctx: the GPIOTE instance (its first word
   the peripheral's base), rec: the input record ([5] channel, [6] button). The channel's polarity cleared; a lockout running (state +0xA): the
   event acknowledged, nothing else; else the edge handler (0x23000E10: the click module's when on) with the level the edge means (P: the
   polarity that is the press), and by its answer the opposite polarity armed and the channel's interrupt enabled again (or neither). */
static inline __attribute__((always_inline)) void bt_edge(volatile u32 *ctx, const volatile u8 *rec, u32 P)
{
    u32 ch = rec[5], btn = rec[6], Q = 3 - P;
    volatile u32 *cfg = (volatile u32 *)(uintptr_t)(ctx[0] + 4 * ch + 0x510);
    u32 pol = *cfg;
    *cfg = *cfg & ~0x30000u;
    volatile u8 *st = (volatile u8 *)0x2300A977;
    BASE(st);
    u32 lock = st[12 * btn + 0xA];
    u32 base = ctx[0];
    u32 bit = 1u << rec[5];
    if (lock) {
        R32(base + 0x358) = bit;
        return;
    }
    pol = pol >> 16 & 3;
    R32(base + 0x358) = bit;
    u32 arm;
    if (pol == P) {
        u32 r = EXT(0x23000E10, u32 (*)(u32, u32))(btn, 0);
        if (r == 1) return;
        if (r == 5) arm = P; else if (r == 0) arm = Q; else return;
    } else if (pol == Q) {
        u32 r = EXT(0x23000E10, u32 (*)(u32, u32))(btn, 1);
        if (r == 2) return;
        if (r == 4) arm = Q; else if (r == 0) arm = P; else return;
    } else {
        return;
    }
    cfg = (volatile u32 *)(uintptr_t)(ctx[0] + 4 * ch + 0x510);
    *cfg = *cfg | arm << 16;
    R32(ctx[0] + 0x354) = 1u << ch;
}
/* ---- 0x23000F3C: a button's debounce timer (r0: the button, bit 7 a flag kept for the timer start; r1: the pin level, 0 pressed). State at
   0x2300A977 + 12 * button: [0] armed, [1] reported down, [0xA] lockout running. A lockout running: ended, the pending item cancelled
   (0x23003738: 0x230083E0 atomically set to 0), answered 3 (still down) / 4. Else a press (level 0) not yet reported and armed: reported through the dispatch
   (0x230016AC: the click module's when on) with the binding's byte (0x2300AA21 + 7 * set + 16 * button), the press lockout started (0x23000C60
   with 0x230036C0's time), 1; a release while down: the same with 0, the release lockout (0x23003730), 2; else 0 / 5 / 6. */
__attribute__((used)) u32 btn_timer(u32 a, u32 level)
{
    u32 b = (a & 0x80) ? (a & 0x7F) : a;
    volatile u8 *st = (volatile u8 *)0x2300A977;
    BASE(st);
    volatile u8 *s = st + 12 * b;
    if (s[0xA]) {
        s[0xA] = 0;
        EXT(0x23003738, void (*)(u32, u32))(0x230083E0, 0);   /* (atomic set: the middle hand-off flag cleared; r1 = 0 as stock, 2026-12-04: without it r1 was left over, the flag stayed set and middle locked out) */
        if (s[1])
            return 3;
        if (!s[1])
            return 4;
    }
    volatile u8 *t = (volatile u8 *)0x2300AA21;
    if (!level) {
        if (s[1])
            return s[1] ? 5 : 0;
        if (s[0])
            return s[0] ? 0 : 0;
        BASE(t);
        u32 k = R8(0x2300AE77);
        EXT(0x230016AC, void (*)(u32, u32, u32, volatile u8 *))(t[7 * k + 16 * b + 2], 1, b, t + 7 * k + 4 + 16 * b);
        s[1] = 1;
        s[0xA] = 1;
        u32 ms = EXT(0x230036C0, u32 (*)(void))();
        EXT(0x23000C60, void (*)(u32, u32))(a, ms);
        return 1;
    }
    if (!s[1])
        return s[1] ? 0 : 6;
    u32 v = s[0];
    if (v != 1)
        return s[0] ? 0 : 0;
    BASE(t);
    u32 k = R8(0x2300AE77);
    EXT(0x230016AC, void (*)(u32, u32, u32, volatile u8 *))(t[7 * k + 16 * b + 2], 0, b, t + 7 * k + 4 + 16 * b);
    s[1] = 0;
    s[0xA] = (u8)v;
    u32 ms = EXT(0x23003730, u32 (*)(void))();
    EXT(0x23000C60, void (*)(u32, u32))(a, ms);
    return 2;
}

/* ---- 0x23000C60: start a button's lockout (r0: the button as the timer has it, r1: ms). Two fast paths first (each: a record pointer, taken from
   0x23008394 / 0x23008390 while the atomic flag 0x230083C8 / 0x230083C4 is 1, else from 0x230083BC / 0x230083B8 if set): the record's button
   (byte 6) equal -> its callback (0x230083D0 / 0x230083CC) with the ms, if any. Else the five debounce work items (records at 0x230083AC,
   0x230083A8, 0x23008384, 0x2300837C, 0x23008378; items 0x230069C0, 0x230069F0, 0x23006AE0, 0x23006B10, 0x23006B40): the matching one scheduled
   on the work queue 0x23006880 (0x230037E0) in ticks: 0 for 0 ms, else (u32)(ms * 31250 + 999) / 1000 (the 64-bit divide 0x23003718; stock
   drops the product's high word). The click module wraps this (ck_tstart): callers go through S_0x23000C60. */
static inline __attribute__((always_inline)) u32 ts_sched(u32 item, u32 ms)
{
    unsigned long long t = 0;
    if (ms)
        t = EXT(0x23003718, unsigned long long (*)(unsigned long long, unsigned long long))((unsigned long long)(u32)(ms * 31250u + 999u), 1000u);
    return EXT(0x230037E0, u32 (*)(u32, u32, unsigned long long))(0x23006880, item, t);
}
__attribute__((used)) u32 btn_tstart(u32 a, u32 ms)
{
    u32 (*aget)(u32) = EXT(0x230036D8, u32 (*)(u32));
    u32 r, f;
    if (aget(0x230083C8) == 1) r = R32(0x23008394);
    else if (!(r = R32(0x230083BC))) goto second;
    if (R8(r + 6) == a) { f = R32(0x230083D0); goto call; }
second:
    if (aget(0x230083C4) == 1) r = R32(0x23008390);
    else if (!(r = R32(0x230083B8))) goto items;
    if (R8(r + 6) == a) { f = R32(0x230083CC); goto call; }
items:
    if (R8(R32(0x230083AC) + 6) == a) return ts_sched(0x230069C0, ms);
    if (R8(R32(0x230083A8) + 6) == a) return ts_sched(0x230069F0, ms);
    if (R8(R32(0x23008384) + 6) == a) return ts_sched(0x23006AE0, ms);
    if (R8(R32(0x2300837C) + 6) == a) return ts_sched(0x23006B10, ms);
    if (R8(R32(0x23008378) + 6) == a) return ts_sched(0x23006B40, ms);
    return 0;
call:
    if (!f) return 0;
    return ((u32 (*)(u32))(uintptr_t)f)(ms);
}

/* ---- 0x23000E10: a button's edge (r0: the button, bit 7 a flag kept for the timer start; r1: the level, 0 pressed). A pending item on
   0x230084A8 (atomic 1) cancelled first (0x23003738 on 0x230084B8, r1 = 1). State at 0x2300A977 + 12 * button as the debounce timer's. A
   lockout running: 3. A press (level 0): reported already -> 0; armed and not held off (0x230036B8 answers 0) -> disarmed, sent through the
   dispatch (0x230016AC) with the binding's byte, reported, lockout started (0x230036C0's time), 1; else the lockout with 0x230036B8's time, 5.
   A release: not reported -> 0; not armed and 0x23003800 answers 0 -> armed, sent with 0, unreported, lockout (0x23003730's time), 2; else the
   lockout with 0x23003800's time, 4. The click module wraps this (ck_edge); the dispatch and the timer start through their S_ names (wrapped too). */
__attribute__((used)) u32 btn_edge(u32 a, u32 level)
{
    if (EXT(0x230036D8, u32 (*)(u32))(0x230084A8) == 1)
        EXT(0x23003738, void (*)(u32, u32))(0x230084B8, 1);
    u32 b = (a & 0x80) ? (a & 0x7F) : a;
    volatile u8 *st = (volatile u8 *)0x2300A977, *t = (volatile u8 *)0x2300AA21;
    volatile u8 *s = st + 12 * b;
    void (*disp)(u32, u32, u32, volatile u8 *) = EXT(0x230016AC, void (*)(u32, u32, u32, volatile u8 *));
    void (*tstart)(u32, u32) = EXT(0x23000C60, void (*)(u32, u32));
    if (s[0xA])
        return 3;
    u32 v = s[1];
    if (!level) {
        if (v)
            return 0;
        if (s[0] == 1) {
            s[0] = 0;
            if (!EXT(0x230036B8, u32 (*)(void))()) {
                u32 k = R8(0x2300AE77);
                disp(t[7 * k + 16 * b + 2], 1, b, t + 7 * k + 4 + 16 * b);
                s[1] = 1; s[0xA] = 1;
                tstart(a, EXT(0x230036C0, u32 (*)(void))());
                return 1;
            }
        }
        tstart(a, EXT(0x230036B8, u32 (*)(void))());
        return 5;
    }
    if (!v)
        return 0;
    if (!s[0]) {
        s[0] = 1;
        if (!EXT(0x23003800, u32 (*)(void))()) {
            u32 k = R8(0x2300AE77);
            disp(t[7 * k + 16 * b + 2], 0, b, t + 7 * k + 4 + 16 * b);
            s[1] = 0; s[0xA] = 1;
            tstart(a, EXT(0x23003730, u32 (*)(void))());
            return 2;
        }
    }
    tstart(a, EXT(0x23003800, u32 (*)(void))());
    return 4;
}

/* ---- 0x230016AC: dispatch a button event (r0: the binding's code, r1: 1 press / 0 release, r2: the button, r3: the binding's 5 bytes).
   A release: the button's bit out of the pressed mask (0x2300A91E). A press of a binding other than 0x10 / 0x11: code 1 -> the bit
   (byte 0 - 1) set in the atomic word 0x23009D40, then with the link up (0x23003748 answers 1) and its state not 7 (0x23002834) the radio's
   button message (0x230028BC, type 7, byte 2 = 0x23009D40 | 0x23009C70); wired (0x23003748 answers 0, asked again) the same mask either as
   a report (0x23003750 with the code answers 0: 8 bytes to 0x230037C0, then 0x230036D0) or through 0x23003778 (2, the mask, the code);
   then the bit into the pressed mask. Then the event (press, code, button, the 5 bytes) into the button queue 0x230083E4 with no wait
   (0x230037F0); full: stock purges the queue (0x23003780) and puts it again, with the click module the event is dropped and the function
   returns at once (CLICK: the drop, its value edit 0x0E08762A in a patch build). Last, 0x23003758 with the pressed mask and r1. */
__attribute__((used)) void btn_dispatch(u32 code, u32 press, u32 btn, const volatile u8 *bind)
{
    u32 v = bind[0];
    if (press != 1) {
        R16(0x2300A91E) = (u16)(R16(0x2300A91E) & ~(1u << btn));
        goto msg;
    }
    if (v - 0x10u <= 1u)
        goto msg;
    if (code == 1) {
        __atomic_fetch_or((volatile u32 *)0x23009D40, code << (v - 1), __ATOMIC_SEQ_CST);
        if (EXT(0x23003748, u32 (*)(void))() == 1) {
            if (EXT(0x23002834, u32 (*)(void))() != 7) {
                u8 p[4] = { 0, 0, 0, 0 };
                p[2] = (u8)(EXT(0x23003700, u32 (*)(u32))(0x23009D40) | EXT(0x23003700, u32 (*)(u32))(0x23009C70));
                EXT(0x230028BC, void (*)(u32, u8 *))(7, p);
            }
        } else if (!EXT(0x23003748, u32 (*)(void))()) {
            u8 m = (u8)(EXT(0x23003700, u32 (*)(u32))(0x23009D40) | EXT(0x23003700, u32 (*)(u32))(0x23009C70));
            if (!EXT(0x23003750, u32 (*)(u32))(code)) {
                u8 rep[8] = { m, 0, 0, 0, 0, 0, 0, 0 };
                EXT(0x230037C0, void (*)(u8 *, u32))(rep, 8);
                EXT(0x230036D0, void (*)(u32))(m);
            } else {
                EXT(0x23003778, void (*)(u32, u8 *, u32))(2, &m, code);
            }
        }
    }
    R16(0x2300A91E) = (u16)(R16(0x2300A91E) | 1u << btn);
msg:;
    u8 e[12] = { (u8)press, (u8)code, (u8)btn, (u8)(btn >> 8), bind[0], bind[1], bind[2], bind[3], bind[4], 0, 0, 0 };
    while (EXT(0x230037F0, u32 (*)(u32, u8 *, u32, u32))(0x230083E4, e, 0, 0)) {
#ifdef MOD_CLICK
        return;                                            /* (the click module: the new event dropped, the pending ones kept) */
#else
        EXT(0x23003780, void (*)(u32))(0x230083E4);
#endif
    }
    EXT(0x23003758, void (*)(u32, u32))(R16(0x2300A91E), press);
}

/* ---- 0x0E06A604: send a button event from a thread (r0: the binding's code, r1: 1 press / 0 release, r2: the binding's 5 bytes; the macro engine's and
   button_main's producer, the flash twin of the dispatch without a button number). A code-1 press of a binding other than 0x10 / 0x11: the bit
   (byte 0 - 1) set in 0x23009D40, then with the link up (0x0E06E448 answers 1) and its state not 7 (0x0E084E98) the radio's button message
   (0x0E084EA0, the send veneer: type 7, byte 2 = 0x23009D40 | 0x23009C70); wired (asked again, 0) the mask to 0x0E06C2F8 (2, it, r1). Then the
   event (press, code, 0, the 5 bytes) into the button queue 0x230083E4 with no wait (0x0E07B000); full: stock purges the queue (0x0E082A86) and puts
   it again, with the click module the event is dropped (its value edit 0x0E06A6CA). Stock's atomic_get (0x0E07D772) keeps r1..r3, as the dispatch's. */
__attribute__((used)) void btn_send(u32 code, u32 press, const volatile u8 *bind)
{
    u32 v = bind[0];
    if (code == 1 && press == 1 && v - 0x10u > 1u) {
        __atomic_fetch_or((volatile u32 *)0x23009D40, press << (v - 1), __ATOMIC_SEQ_CST);
        u32 (*aget)(u32) = EXT(0x0E07D772, u32 (*)(u32));
        if (EXT(0x0E06E448, u32 (*)(void))() == 1) {
            if (EXT(0x0E084E98, u32 (*)(void))() != 7) {
                u8 p[4] = { 0, 0, 0, 0 };
                p[2] = (u8)(aget(0x23009D40) | aget(0x23009C70));
                EXT(0x0E084EA0, void (*)(u32, u8 *))(7, p);
            }
        } else if (!EXT(0x0E06E448, u32 (*)(void))()) {
            u8 m = (u8)(aget(0x23009D40) | aget(0x23009C70));
            EXT(0x0E06C2F8, void (*)(u32, u8 *, u32))(2, &m, press);
        }
    }
    u8 e[12] = { (u8)press, (u8)code, 0, 0, bind[0], bind[1], bind[2], bind[3], bind[4], 0, 0, 0 };
    while (EXT(0x0E07B000, u32 (*)(u32, u8 *, u32, u32))(0x230083E4, e, 0, 0)) {
#ifdef MOD_CLICK
        return;                                            /* (the click module: the new event dropped, the pending ones kept) */
#else
        EXT(0x0E082A86, void (*)(u32))(0x230083E4);
#endif
    }
}

/* ---- 0x0E068A00: the button lift-off thread ("Button liftoff Thread", priority 5). Each wake (semaphore 0x23005BD4, no timeout):
   * the lift-off flag (atomic 0x230083C0) 1: the active profile's lift byte (0x230064F0 + 0xD6 * profile + 0x19) to 0x0E06A8A8; back to wait.
   * else the 12 binding records (0x2300452D, 7 bytes each): a binding (byte 0) other than 0 / 0x10 / 0x11 whose button is armed for it gets its
     lockout flag set and the lockout timer started (the timer start, 0x23000C60, with 28 ms); a binding 3 also sets the hand-off pair at
     0x230083D4 (the slot 1 - the atomic 0x230083DC gets the lockout flag, then 0x230083DC = 1 - it, 0x230083E0 = 1, both atomic sets).
     Bindings 1 / 2 are armed when the mode (atomic 0x2300836C) and the record match: mode 2 the records 0x230083AC / 0x230083A8; mode 1
     0x230083BC / 0x230083B8; mode 3 the fast records 0x23008394 / 0x23008390 with their flag (0x230083C8 / 0x230083C4) at 1, or 0x230083BC /
     0x230083B8 with it not 1. Other bindings always. Then the landing handler 0x0E06A86C; back to wait.
   With anti-slam the two handlers are its own (as_wlft / as_wlnd: the module's call redirects at 0x0E068A30 / 0x0E068AD2 in stock's code). */
#ifdef MOD_ANTISLAM
extern void as_wlft(u32), as_wlnd(void);
#define LO_LIFT(x) as_wlft(x)
#define LO_LAND() as_wlnd()
#else
#define LO_LIFT(x) EXT(0x0E06A8A8, void (*)(u32))(x)
#define LO_LAND() EXT(0x0E06A86C, void (*)(void))()
#endif
static inline __attribute__((always_inline)) u32 lo_armed(u32 rec, u32 v)
{
    u32 (*aget)(u32) = EXT(0x0E07D6E2, u32 (*)(u32));
    if (v - 1u > 1u)
        return 1;
    u32 m = aget(0x2300836C);
    if (m == 2) return R32(0x230083AC) == rec || R32(0x230083A8) == rec;
    if (m == 1) return R32(0x230083BC) == rec || R32(0x230083B8) == rec;
    if (m != 3) return 0;
    if (R32(0x23008394) == rec) return aget(0x230083C8) == 1;
    if (R32(0x23008390) == rec) return aget(0x230083C4) == 1;
    if (R32(0x230083BC) == rec) return aget(0x230083C8) != 1;
    if (R32(0x230083B8) == rec) return aget(0x230083C4) != 1;
    return 0;
}
__attribute__((used, noreturn)) void btn_liftoff(void)
{
    u32 (*aget)(u32) = EXT(0x0E07D6E2, u32 (*)(u32));
    for (;;) {
        EXT(0x0E07B3D8, u32 (*)(u32, u32, u32, u32))(0x23005BD4, 0, 0xFFFFFFFFu, 0xFFFFFFFFu);
        if (aget(0x230083C0) == 1) {
            u32 p = R8(0x230064F4);
            LO_LIFT(R8(0x230064F0 + 0xD6 * p + 0x19));
            continue;
        }
        for (u32 k = 0; k < 12; k++) {
            u32 rec = 0x2300452D + 7 * k, v = R8(rec);
            if (!v || v - 0x10u <= 1u || !lo_armed(rec, v))
                continue;
            u32 b = R8(rec + 6);
            volatile u8 *st = (volatile u8 *)(0x2300A977 + 12 * (b & 0x7F));
            st[0xA] = 1;
            EXT(0x23000C60, void (*)(u32, u32))(b, 0x1C);
            if (R8(rec) == 3) {
                u32 x = aget(0x230083DC);
                R32(0x230083D4 + 4 * (1 - x)) = st[0xA];
                EXT(0x0E07D73E, u32 (*)(u32, u32))(0x230083DC, 1 - x);
                EXT(0x0E07D73E, u32 (*)(u32, u32))(0x230083E0, 1);
            }
        }
        LO_LAND();
    }
}

/* ---- 0x0E069F78: the button event thread ("Button event Main Thread", priority 2): takes each event off the button queue (0x230083E4,
   12 bytes: [0] 1 press / 0 release, [1] the binding's type, [2..3] the button, [4..8] the binding's bytes) and acts on it after the click
   was already sent by the edge path. Per type:
   1 mouse button: a release clears the bit (byte 0 - 1) in 0x23009D40 and sends the mask (radio: 0x0E084EA0 type 7 with 0x23009D40 alone; wired:
     0x0E06C2F8 (2, mask, 1) with 0x23009C70 ored in); presses of bindings 0x10 / 0x11 count 0x2300AE88 up / down and set bit 1 of 0x23009D44.
   2 the wheel / scroll hold records at 0x2300A9CD (12 bytes per button, 7 of them): a press fills it (and the first one starts the timer
     0x23005A50 at 32 ticks), a release with byte 2 0xFF clears it.
   4 keyboard keys: the modifier byte and the six key slots at 0x2300AE8C, then the report (wired 0x0E06C2F8 6; radio type 3).
   5 consumer keys, 6 system keys: the report (wired 0x0E06C2F8 9; radio type 6).
   7 DPI: the stage table at 0x2300AE46 (count, current, then x / y per stage): up, down, set, cycle, back; the profile's copy, the driver's
     set (0x23009D24's device + 0x10), the settings save (0x0E0711A4 8, 0xFF) and the screen (0x0E06E608 1); every DPI event re-arms the idle wake.
   8, 13, 15: with the link up the post-send hook 0x0E06B964.   16, 17, 18: macros (0x0E06D3FC / 0x0E07D8CA / 0x0E06D430 / 0x0E06D520).
   After a radio send, and for 8 / 13 / 15 with the link up, 0x0E06B964. Stock's atomic_get keeps r1..r3 (the dispatch's). */
#define BM_LINK() EXT(0x0E06E448, u32 (*)(void))()
#define BM_STATE() EXT(0x0E084E98, u32 (*)(void))()
#define BM_WIRED(t, p, n) EXT(0x0E06C2F8, void (*)(u32, volatile u8 *, u32))((t), (p), (n))
#define BM_RADIO(t, p) EXT(0x0E084EA0, void (*)(u32, volatile u8 *))((t), (p))
#define BM_POST() EXT(0x0E06B964, void (*)(void))()
static inline __attribute__((always_inline)) void bm_dpi_set(u32 st, u32 store)
{
    volatile u8 *P = (volatile u8 *)0x2300AE46;
    if (store) P[1] = (u8)st;
    u16 x = *(volatile u16 *)(P + 4 * st + 2), y = *(volatile u16 *)(P + 4 * st + 4);
    R16(0x2300AE42) = x; R16(0x2300AE44) = y;
    volatile u8 *pr = (volatile u8 *)(0x230064F0 + 0xD6 * R8(0x230064F4));
    pr[0x3E] = (u8)st;
    pr[0x35] = (u8)x; pr[0x36] = (u8)(x >> 8); pr[0x37] = (u8)y; pr[0x38] = (u8)(y >> 8);
    u32 q = R32(0x23009D28), f;
    if (q && (f = R32(q + 0x10))) ((void (*)(u32, u32))(uintptr_t)f)(x, y);
    pr = (volatile u8 *)(0x230064F0 + 0xD6 * R8(0x230064F4));
    if (pr[0x5C]) pr[0x5C] = 0;
    EXT(0x0E0711A4, void (*)(u32, u32))(8, 0xFF);
    EXT(0x0E06E608, void (*)(u32))(1);
}
static inline __attribute__((always_inline)) void bm_macro(volatile u8 *S, volatile u8 *out, const volatile u8 *m, u32 kind)
{
    const volatile u8 *b = m + 4;
    S[0] = 1; S[1] = m[2]; S[2] = (u8)kind; S[3] = b[2];
    u32 x = (u32)b[0] << 8 | b[1];
    S[4] = (u8)x; S[5] = (u8)(x >> 8);
    for (u32 k = 6; k < 14; k++) S[k] = 0;
    if (!EXT(0x0E07D8CA, u32 (*)(u32, volatile u8 *))(x, out))
        return;
    for (u32 k = 0; k < 4; k++) S[0x16 + k] = out[2 + k];
    u32 w = (u32)out[0x3E] | (u32)out[0x3F] << 8 | (u32)out[0x40] << 16 | (u32)out[0x41] << 24;
    w += 6;
    S[0x12] = (u8)w; S[0x13] = (u8)(w >> 8); S[0x14] = (u8)(w >> 16); S[0x15] = (u8)(w >> 24);
    EXT(0x0E06D430, void (*)(volatile u8 *))(S);
}
__attribute__((used, noreturn)) void btn_main(void)
{
    u32 (*aget)(u32) = EXT(0x0E07D772, u32 (*)(u32));
    volatile u8 msg[12], buf[0x44], S[0x1C], out[0x44];       /* (buf as stock's frame: its report helpers may write past 8 bytes) */
    volatile u8 *A = (volatile u8 *)0x2300AE8C, *P = (volatile u8 *)0x2300AE46;
    for (;;) {
        EXT(0x0E07B0B4, u32 (*)(u32, volatile u8 *, u32, u32))(0x230083E4, msg, 0xFFFFFFFFu, 0xFFFFFFFFu);
        u32 press = msg[0], t = msg[1];
        const volatile u8 *b = msg + 4;
        switch (t) {
        case 1: {
            u32 v = b[0];
            if (press == 1) {
                /* (2026-12-10, plan/53 finding: stock's `AE88 = AE88 + 1` here, in this thread, against the motion callback's read-and-clear of it in
                   the SPI-end interrupt: an interrupt between the load and the store sent the steps and cleared them, and the store brought them back
                   (a double scroll step). An atomic add: the interrupt's clear is never undone) */
                if (v == 0x10) { __atomic_fetch_add((volatile u8 *)0x2300AE88, 1, __ATOMIC_SEQ_CST); __atomic_fetch_or((volatile u32 *)0x23009D44, 2u, __ATOMIC_SEQ_CST); }
                else if (v == 0x11) { __atomic_fetch_sub((volatile u8 *)0x2300AE88, 1, __ATOMIC_SEQ_CST); __atomic_fetch_or((volatile u32 *)0x23009D44, 2u, __ATOMIC_SEQ_CST); }
                break;
            }
            if (v - 0x10u <= 1u) break;
            __atomic_fetch_and((volatile u32 *)0x23009D40, ~(1u << (v - 1)), __ATOMIC_SEQ_CST);
            if (BM_LINK() == 1) {
                if (BM_STATE() != 7) { buf[2] = (u8)aget(0x23009D40); BM_RADIO(7, buf); }
                BM_POST();
            } else if (!BM_LINK()) {
                buf[0] = (u8)(aget(0x23009D40) | aget(0x23009C70));
                BM_WIRED(2, buf, 1);
            }
            break;
        }
        case 2: {
            volatile u8 *rec = (volatile u8 *)0x2300A9CD, *sr = rec + 12 * (msg[2] | (u32)msg[3] << 8);
            if (press == 1) {
                sr[0] = 1; sr[2] = b[2];
                u32 v = b[0], x = (u32)b[3] << 8 | b[4];
                sr[5] = (u8)x; sr[6] = (u8)(x >> 8); sr[1] = (u8)v;
                sr[3] = (u8)(x - 2); sr[4] = (u8)((x - 2) >> 8);
                if (v == 1 || v == 4) sr[7] = b[1];
                u32 n = 0;
                for (u32 k = 0; k < 7; k++) if (rec[12 * k]) n = (n + 1) & 0xFF;
                if (n == 1)
                    EXT(0x0E07C580, void (*)(u32, unsigned long long, unsigned long long))(0x23005A50, 0x20, 0);
            } else if (sr[2] == 0xFF) {
                for (u32 k = 0; k < 12; k++) sr[k] = 0;
            }
            if (BM_LINK() == 1) BM_POST();
            break;
        }
        case 4: {
            u32 mask = b[0], cur = A[0], ch = 0;
            if (press == 1) {
                for (u32 i = 0; i < 8; i++) if (mask >> i & 1) { cur = (cur | 1u << i) & 0xFF; ch = 1; }
                if (ch) A[0] = (u8)cur;
                for (u32 j = 2; j < 8; j++) if (!A[j]) { A[j] = b[1]; R32(0x23009D44) |= 8; break; }
            } else {
                for (u32 i = 0; i < 8; i++) if (mask >> i & 1) { cur &= ~(1u << i); ch = 1; }
                if (ch) A[0] = (u8)cur;
                for (u32 j = 2; j < 8; j++) if (A[j] == b[1]) { A[j] = 0; R32(0x23009D44) |= 8; break; }
            }
            if (!BM_LINK()) {
                EXT(0x0E06EA40, void (*)(volatile u8 *, u32))(buf + 1, 3);
                buf[0] = 3;
                BM_WIRED(6, buf + 1, 8);
            } else if (BM_LINK() == 1) {
                if (BM_STATE() != 7) {
                    EXT(0x0E06EA40, void (*)(volatile u8 *, u32))(buf + 2, 3);
                    buf[0] = 8;
                    BM_RADIO(3, buf);
                }
                BM_POST();
            }
            break;
        }
        case 5:
        case 6: {
            u32 l = BM_LINK();
            if (!l) {
                if (t == 5) { buf[0] = press == 1 ? 1 : 1; buf[1] = press == 1 ? b[1] : 0; if (press == 1) buf[2] = b[0]; else buf[2] = 0; BM_WIRED(9, buf, 3); }
                else { buf[0] = 2; buf[1] = press == 1 ? b[0] : 0; BM_WIRED(9, buf, 2); }
            } else if (BM_LINK() == 1) {
                if (BM_STATE() != 7) {
                    if (t == 5) { buf[2] = 1; buf[3] = press == 1 ? b[1] : 0; buf[4] = press == 1 ? b[0] : 0; buf[0] = 3; }
                    else { buf[2] = 2; buf[3] = press == 1 ? b[0] : 0; buf[0] = 2; }
                    BM_RADIO(6, buf);
                }
                BM_POST();
            }
            break;
        }
        case 7: {
            u32 c = b[0];
            if (c - 1u <= 6u && c != 4) {
                if (c == 5) {
                    u32 q = R32(0x23009D28), f;
                    if (press == 1) {
                        u32 x = (u32)b[1] << 8 | b[2], y = (u32)b[3] << 8 | b[4];
                        if (q && (f = R32(q + 0x10))) ((void (*)(u32, u32))(uintptr_t)f)(x, y);
                    } else if (q && (f = R32(q + 0x10))) {
                        ((void (*)(u32, u32))(uintptr_t)f)(R16(0x2300AE42), R16(0x2300AE44));
                    }
                } else if (press == 1) {
                    u32 n = P[0], cur = P[1];
                    if (c == 1) {
                        if (cur != n - 1) { u32 st = cur + 1; if ((s32)st >= (s32)(n - 1)) st = n - 1; bm_dpi_set(st & 0xFF, 1); }
                    } else if (c == 2) {
                        if (cur) bm_dpi_set(cur - 1, 1);
                    } else if (c == 3) {
                        u32 st = (b[2] - 1) & 0xFF;
                        P[1] = (u8)st;
                        if (n > st) bm_dpi_set(st, 0);
                    } else if (c == 6) {
                        u32 st = cur + 1;
                        st = (s32)st >= (s32)n ? 0 : st & 0xFF;
                        P[1] = (u8)st; bm_dpi_set(st, 0);
                    } else {                               /* 7: back, wrapping to the last */
                        u32 st = ((cur ? cur : n) - 1) & 0xFF;
                        P[1] = (u8)st; bm_dpi_set(st, 0);
                    }
                }
            }
            R8(0x2300AACE) = 1;
            R16(0x2300A940) = (u16)(*(const volatile u16 *)RODATA(0x0E0864A4u) - 5);
            break;
        }
        case 8: case 13: case 15:
            if (BM_LINK() == 1) BM_POST();
            break;
        case 16:
            if (press != 1 || EXT(0x0E06D3FC, u32 (*)(u32, u32))(msg[2], 1)) break;
            bm_macro(S, out, msg, 1);
            break;
        case 17:
            if (press == 1) bm_macro(S, out, msg, 2);
            else if (press == 0) EXT(0x0E06D520, void (*)(u32, u32))(msg[2], 2);
            break;
        case 18:
            if (press != 1) break;
            if (EXT(0x0E06D3FC, u32 (*)(u32, u32))(msg[2], 3)) { EXT(0x0E06D520, void (*)(u32, u32))(msg[2], 3); break; }
            bm_macro(S, out, msg, 3);
            break;
        default:
            break;
        }
    }
}

/* ---- 0x0E06E608: queue a status message (r0: its id 1..35; the button thread's DPI events send 1). An 8-entry ring at 0x2300AE9C (the head
   0x2300AE41): the entry zeroed, byte 0 = the id, bytes 1..7 by id: the DPI stage and size (1), the profile (2), 0x2300473C / AE81 / AE80 (3),
   link state 8 (6), 0x2300B395 when linked (25), one of the active profile's bytes (7, 8, 13, 15, 16, 17, 33, 34, 35), the packed status (9).
   Sent wired (0x2300AE84 set: 0x0E06C2F8 7, the entry, 8) or over the radio (0x2300AE83 1 and link state 8: the send veneer 0x0E084EA0, type 4,
   [0] = 8, [2..9] the entry). Ids 1..3, 5..8 and 25 move the head on (wrapping after 7); 9, 13, 15..17 and 33..35 send without moving it;
   the rest only clear the entry. */
#define SM_PROF() ((volatile u8 *)(0x230064F0 + 0xD6 * R8(0x230064F4)))
__attribute__((used)) void status_msg(u32 id)
{
    volatile u8 *A = (volatile u8 *)0x2300AE8C, *H = (volatile u8 *)0x2300AE41;
    u32 i = *H;
    volatile u8 *e = A + 8 * (i + 2);
    *(volatile u32 *)e = 0; *(volatile u32 *)(e + 4) = 0;
    e[0] = (u8)id;
    u32 adv = 1;                                           /* (1: wired / radio, then the head on; 2: wired / radio, the head stays; 0: nothing) */
    switch (id) {
    case 1: {
        e[1] = (u8)(R8(0x2300AE47) + 1);
        u32 x = R16(0x2300AE42), y = R16(0x2300AE44);
        e[3] = (u8)x; e[2] = (u8)(x >> 8); e[4] = (u8)(y >> 8); e[5] = (u8)y;
        break;
    }
    case 5: break;
    case 2: e[1] = (u8)(R8(0x230064F4) + 1); break;
    case 3: e[1] = R8(0x2300473C); e[2] = R8(0x2300AE81); e[3] = R8(0x2300AE80); break;
    case 6: case 25: {
        u32 st = EXT(0x0E084E98, u32 (*)(void))();
        e = A + 8 * (*H + 2);
        e[1] = id == 6 ? (u8)(st == 8) : st == 8 ? R8(0x2300B395) : 0;
        break;
    }
    case 7: e[1] = SM_PROF()[0x59]; break;
    case 8: e[1] = SM_PROF()[0x53]; break;
    case 9: {
        u32 p = R8(0x230064F4);
        volatile u8 *pr = (volatile u8 *)(0x230064F0 + 0xD6 * p);
        e[1] = (u8)(p << 6 | (u32)pr[0x3D] << 3 | pr[0x3E]);
        u32 hi = R8(0x23006780 + 0x19) == 2 ? 0x80u : 0u;
        e[2] = (u8)(hi | (R8(0x2300A974) == 1 ? (R8(0x2300473C) & 0x7Fu) : 0u));
        u32 x = pr[0x35] | (u32)pr[0x36] << 8;
        e[4] = (u8)x; e[3] = (u8)(x >> 8); e[5] = pr[0x53]; e[6] = R8(0x2300B395);
        e[7] = (u8)((u32)pr[0x13] << 3 | (u32)pr[7] << 4 | pr[0x5B] | (u32)pr[0x12] << 2 | (u32)pr[0x54] << 1);
        adv = 3;                                           /* (radio only, the head stays) */
        break;
    }
    case 33: {
        volatile u8 *pr = SM_PROF();
        u32 x = pr[0x39] | (u32)pr[0x3A] << 8, y = pr[0x3B] | (u32)pr[0x3C] << 8;
        e[2] = (u8)x; e[1] = (u8)(x >> 8); e[3] = (u8)(y >> 8); e[4] = (u8)y;
        adv = 2; break;
    }
    case 13: { volatile u8 *pr = SM_PROF(); e[1] = pr[0x57]; e[2] = pr[0x5B]; adv = 2; break; }
    case 15: e[1] = SM_PROF()[0x54]; adv = 2; break;
    case 16: e[1] = SM_PROF()[0x56]; adv = 2; break;
    case 17: e[1] = SM_PROF()[0x55]; adv = 2; break;
    case 34: e[1] = SM_PROF()[0x0F]; adv = 2; break;
    case 35: e[1] = SM_PROF()[0x58]; adv = 2; break;
    default: adv = 0; break;
    }
    if (adv && adv != 3 && R8(0x2300AE84)) {
        EXT(0x0E06C2F8, void (*)(u32, volatile u8 *, u32))(7, e, 8);
    } else if (adv && R8(0x2300AE83) == 1) {
        u32 st = EXT(0x0E084E98, u32 (*)(void))();
        if (st == 8) {
            volatile u8 *f = A + 8 * (*H + 2);
            u8 b[12];
            b[0] = (u8)st; b[1] = 0;
            for (u32 k = 0; k < 8; k++) b[2 + k] = f[k];
            EXT(0x0E084EA0, void (*)(u32, u8 *))(4, b);
        }
    }
    if (adv == 1) *H = (u8)(*H + 1);
    if (*H > 7) *H = 0;
}

/* ---- 0x230014C8: the two-pin button sample (from IRQ 434's handler 0x0E0693C0; RAM code). Only in mode 2 (atomic 0x2300836C): both records' pins
   read (0x230037D8: records 0x230083AC, 0x230083A8 -> port byte 1, pin byte 2); the edge channel re-armed through the vendor's descriptor
   (0x2300839C: the pin in bytes 3..4, the channel in byte 5) on the GPIOTE whose base 0x23008398 points at: CONFIG = 0x20003 | pin << 4, its
   task, CONFIG = 0x10003 | pin << 4; the event at 0x5F9B2148 cleared. Then, with 0x23008368 set, each button against its cached level
   (0x2300452C, 0x2300452B): a press (level 0 after 1) with no lockout, not held off (0x230036B8), a binding of type 1 and the link up
   (0x23003748) sends the mask (0x23003344: 0x23009C70 | the binding's bit); the first button then 0x230037A8, the second ends in 0x230036B0
   (a release only stores the level, and runs the same follow-up). */
static inline __attribute__((always_inline)) u32 s2_bit(u32 x)        /* 1 << (x - 1) as the core shifts: by the low byte, 0 from 32 on */
{
    u32 sh = (x - 1) & 0xFF;
    return sh < 32 ? 1u << sh : 0;
}
static inline __attribute__((always_inline)) void s2_press(u32 recp)
{
    volatile u8 *rec = (volatile u8 *)(uintptr_t)R32(recp);
    u32 b = rec[6];
    if ((s8)rec[6] < 0) b &= 0x7F;
    if (R8(0x2300A977 + 12 * b + 0xA)) return;
    if (EXT(0x230036B8, u32 (*)(void))()) return;
    volatile u8 *t = (volatile u8 *)0x2300AA21;
    if (t[7 * R8(0x2300AE77) + 16 * b + 2] != 1) return;
    if (EXT(0x23003748, u32 (*)(void))() != 1) return;
    u32 bit = s2_bit(t[7 * R8(0x2300AE77) + 16 * b + 4]);
    EXT(0x23003344, void (*)(u32))((u8)(EXT(0x230036D8, u32 (*)(u32))(0x23009C70) | bit));
}
__attribute__((used)) void btn_sample2(void)
{
    u32 (*aget)(u32) = EXT(0x230036D8, u32 (*)(u32));
    u32 (*pin)(u32, u32) = EXT(0x230037D8, u32 (*)(u32, u32));
    if (aget(0x2300836C) != 2) return;
    volatile u8 *ra = (volatile u8 *)(uintptr_t)R32(0x230083AC);
    u8 l0 = (u8)pin(ra[1], ra[2]);
    volatile u8 *rb = (volatile u8 *)(uintptr_t)R32(0x230083A8);
    u8 l1 = (u8)pin(rb[1], rb[2]);
    volatile u8 *c = (volatile u8 *)(uintptr_t)R32(0x2300839C);
    u32 g = R32(0x23008398);
    R32(R32(g) + 4 * (c[5] + 0x144)) = 0x20003u | (u32)(c[3] | c[4] << 8) << 4;
    R32(R32(g) + 4 * c[5]) = 1;
    c = (volatile u8 *)(uintptr_t)R32(0x2300839C); g = R32(0x23008398);
    R32(R32(g) + 4 * (c[5] + 0x144)) = 0x10003u | (u32)(c[3] | c[4] << 8) << 4;
    R32(0x5F9B2148) = 0;
    if (aget(0x23008368) != 1) return;
    if (!l0) {
        if (R8(0x2300452C)) {
            R8(0x2300452C) = 0;
            s2_press(0x230083AC);
            EXT(0x230037A8, void (*)(void))();
        }
    } else if (!R8(0x2300452C)) {
        R8(0x2300452C) = 1;
        EXT(0x230037A8, void (*)(void))();
    }
    if (!l1) {
        if (!R8(0x2300452B)) return;
        R8(0x2300452B) = 0;
        s2_press(0x230083A8);
    } else {
        if (R8(0x2300452B)) return;
        R8(0x2300452B) = 1;
    }
    EXT(0x230036B0, void (*)(void))();
}

/* ---- 0x0E06DB14: the macro engine's tick (the macro thread's work). 20 macro slots (0x2300AC39, 26 bytes: [0] active, [1] id, [2] mode, [3] repeats,
   [6..9] delay, [0xA..0xD] position, [0xE..0x11] the next instruction's address, [0x12..0x15] the start, [0x16..0x19] the end) and per slot the
   keys and buttons it holds (0x2300AB85, 9 bytes: [0] modifiers, [2..7] keys, [8] mouse buttons). An active slot counts its delay down; at 0 it
   takes the next step (the delay reloaded from 0x23005E88): at the end by mode (1: repeat [3] times then stop, 2 / 3: from the start again,
   4: stop), mode 4 counting [3] down per step; else the instruction (0x0E06D5BC fetches it) by opcode: 1 mouse buttons (0x23009C70, held counts
   0x2300AB7F), 2 / 3 key down / up (0x2300AE96.., counts 0x2300AB11 by key), 9 / 10 modifiers down / up (0x2300AE94, counts 0x2300AB09 /
   0x2300AB7F), 4 / 5 / 6 / 7 / 16 consumer / system codes (0x23009C60, 0x2300AB84; flags in 0x23009C74), 8 a cursor move (0x2300A946 / A944),
   32..35 delays of 1..4 bytes; anything else stops the slot (0x0E06D4AC). A stopped slot gives back what it held (the counts reaching 0 release
   them). Then the mouse buttons' report (wired 0x0E06C2F8 2, radio type 7) and the keyboard's (wired 6, radio 3) if anything changed. Stock's
   atomic_or (0x0E07D8BA) keeps r0 and r1. */
struct __attribute__((packed)) mc_u32 { u32 v; };
struct __attribute__((packed)) mc_u16 { u16 v; };          /* (the slots' words are unaligned, as stock reads them: one ldr / str each on the M33) */
static inline __attribute__((always_inline)) u32 mc_rd(volatile u8 *p) { return ((volatile struct mc_u32 *)p)->v; }
static inline __attribute__((always_inline)) void mc_wr(volatile u8 *p, u32 v) { ((volatile struct mc_u32 *)p)->v = v; }
#define MC_OR(a, v) EXT(0x0E07D8BA, void (*)(u32, u32))((a), (v))
#define MC_ADV(S, n) do { mc_wr((S) + 0xA, mc_rd((S) + 0xA) + (n)); mc_wr((S) + 0xE, mc_rd((S) + 0xE) + (n)); } while (0)
__attribute__((used)) void macro_step(void)
{
    volatile u8 *A = (volatile u8 *)0x2300AE8C;
    u32 done = 0, kb = 0, mb = 0, last = 0, seen = 0;
    u8 buf[16], rep[0x48];
    for (u32 k = 0; k < 20; k++) {
        volatile u8 *S = (volatile u8 *)(0x2300AC39 + 0x1A * k), *Q = (volatile u8 *)(0x2300AB85 + 9 * k);
        if (!S[0]) continue;
        u32 d = mc_rd(S + 6);
        if (d) { d--; mc_wr(S + 6, d); if (d) continue; }
        u32 pos = mc_rd(S + 0xA);
        mc_wr(S + 6, R8(0x23005E70 + 0x18));
        u32 end = mc_rd(S + 0x16), mode = S[2];
        if (pos >= end) {
            if (mode == 1) {
                u32 r = S[3];
                if (r) { r = (r - 1) & 0xFF; S[3] = (u8)r; if (r) goto restart; }
            } else if (mode == 2 || mode == 3) {
                goto restart;
            } else if (mode != 4) {
                continue;
            }
            EXT(0x0E06D4AC, void (*)(u32))(S[1]);
            last = k & 0xFF; done = 1;
            continue;
        restart:
            S[0xA] = S[0xB] = S[0xC] = S[0xD] = 0;
            mc_wr(S + 0xE, mc_rd(S + 0x12));
            continue;
        }
        if (mode == 4) {
            if (!S[3]) continue;
            S[3] = (u8)(S[3] - 1);
        }
        EXT(0x0E06D5BC, void (*)(u32, u8 *))(mc_rd(S + 0xE), buf);
        u32 op = buf[0];
        switch (op) {
        case 1:
            for (u32 f = 0; f < 5; f++) {
                u32 bit = 1u << f;
                volatile u8 *cnt = (volatile u8 *)(0x2300AB7F + f);
                if (buf[1] >> f & 1) {
                    MC_OR(0x23009C70, bit);
                    if (!(Q[8] >> f & 1)) { Q[8] = (u8)(Q[8] | bit); if (*cnt != 0xFF) *cnt = (u8)(*cnt + 1); }
                } else {
                    __atomic_fetch_and((volatile u32 *)0x23009C70, ~bit, __ATOMIC_SEQ_CST);
                    if (Q[8] >> f & 1) { Q[8] = (u8)(Q[8] & ~bit); if (*cnt) *cnt = (u8)(*cnt - 1); }
                }
            }
            MC_ADV(S, 2); mb = 1;
            break;
        case 2: {
            u32 key = buf[1], j;
            for (j = 2; j < 8; j++) if (A[8 + j] == key) break;
            if (j < 8) { seen = 1; MC_ADV(S, 2); break; }
            if (!seen) {
                for (j = 2; j < 8; j++) {
                    if (A[8 + j]) continue;
                    A[8 + j] = (u8)key;
                    if (!Q[j]) {
                        Q[j] = (u8)key;
                        volatile u8 *cnt = (volatile u8 *)(0x2300AB11 + key);
                        if (*cnt != 0xFF) *cnt = (u8)(*cnt + 1);
                    }
                    seen = 0; kb = 1;
                    break;
                }
            }
            MC_ADV(S, 2);
            break;
        }
        case 3: {
            u32 key = buf[1];
            for (u32 j = 2; j < 8; j++) {
                if (A[8 + j] != key) continue;
                A[8 + j] = 0;
                if (Q[j]) {
                    Q[j] = 0;
                    volatile u8 *cnt = (volatile u8 *)(0x2300AB11 + key);
                    if (*cnt) *cnt = (u8)(*cnt - 1);
                }
                kb = 1;
                break;
            }
            MC_ADV(S, 2);
            break;
        }
        case 9: {
            u32 m = A[8], any = 0;
            for (u32 i = 0; i < 8; i++) {
                if (!(buf[1] >> i & 1)) continue;
                u32 bit = (1u << i) & 0xFF;
                if (!(Q[0] >> i & 1)) {
                    Q[0] = (u8)(Q[0] | bit);
                    volatile u8 *cnt = (volatile u8 *)(0x2300AB09 + i);
                    if (*cnt != 0xFF) *cnt = (u8)(*cnt + 1);
                }
                m |= bit; any = 1; kb = 1;
            }
            if (any) A[8] = (u8)m;
            MC_ADV(S, 2);
            break;
        }
        case 10: {
            u32 m = A[8], any = 0;
            for (u32 i = 0; i < 8; i++) {
                if (!(buf[1] >> i & 1)) continue;
                u32 nb = ~(1u << i) & 0xFF;
                if (Q[0] >> i & 1) {
                    Q[0] = (u8)(Q[0] & nb);
                    volatile u8 *cnt = (volatile u8 *)(0x2300AB7F + i);
                    if (*cnt) *cnt = (u8)(*cnt - 1);
                }
                m &= nb; any = 1; kb = 1;
            }
            if (any) A[8] = (u8)m;
            MC_ADV(S, 2);
            break;
        }
        case 4: case 5:
            R8(0x23009C61) = buf[1]; R8(0x23009C60) = 2;
            MC_OR(0x23009C74, 2);
            MC_ADV(S, 2);
            break;
        case 6:
            R8(0x23009C60) = 1; R8(0x23009C61) = buf[1]; R8(0x23009C62) = buf[2];
            MC_OR(0x23009C74, 4);
            MC_ADV(S, 3);
            break;
        case 7:
            R8(0x23009C60) = 1; R8(0x23009C61) = buf[1]; R8(0x23009C62) = buf[2];
            MC_ADV(S, 3);
            break;
        case 16:
            R8(0x2300AB84) = buf[1];
            MC_OR(0x23009C74, 0x10);
            MC_ADV(S, 2);
            break;
        case 8:
            R16(0x2300A946) = (u16)(R16(0x2300A946) + buf[2] + ((u32)buf[1] << 8));
            R16(0x2300A944) = (u16)(R16(0x2300A944) + buf[4] + ((u32)buf[3] << 8));
            MC_OR(0x23009C74, 0x20);
            MC_ADV(S, 5);
            break;
        case 32: mc_wr(S + 6, mc_rd(S + 6) + buf[1]); MC_ADV(S, 2); break;
        case 33: mc_wr(S + 6, mc_rd(S + 6) + ((u32)buf[1] << 8 | buf[2])); MC_ADV(S, 3); break;
        case 34: mc_wr(S + 6, mc_rd(S + 6) + ((u32)buf[1] << 16 | (u32)buf[2] << 8 | buf[3])); MC_ADV(S, 4); break;
        case 35: mc_wr(S + 6, mc_rd(S + 6) + (((u32)buf[2] << 8 | buf[3]) | (u32)buf[1] * 257u << 16)); MC_ADV(S, 5); break;
        default:
            EXT(0x0E06D4AC, void (*)(u32))(S[1]);
            break;
        }
    }
    if (done) {
        volatile u8 *Q = (volatile u8 *)(0x2300AB85 + 9 * last);
        if (Q[8]) {
            for (u32 f = 0; f < 5; f++) {
                if (!(Q[8] >> f & 1)) continue;
                u32 nb = ~(1u << f);
                volatile u8 *cnt = (volatile u8 *)(0x2300AB7F + f);
                u32 c = *cnt;
                if (c) { c = (c - 1) & 0xFF; *cnt = (u8)c; }
                if (!c) { __atomic_fetch_and((volatile u32 *)0x23009C70, nb, __ATOMIC_SEQ_CST); mb = 1; }
                Q[8] = (u8)(Q[8] & nb);
            }
        }
        if (Q[0]) {
            u32 m = A[8], ch = 0;
            for (u32 i = 0; i < 8; i++) {
                if (!(m >> i & 1) || !(Q[0] >> i & 1)) continue;
                u32 q0 = Q[0], nb = ~(1u << i) & 0xFF;
                volatile u8 *cnt = (volatile u8 *)(0x2300AB09 + i);
                u32 c = *cnt;
                if (c) { c = (c - 1) & 0xFF; *cnt = (u8)c; }
                if (!c) { ch = 1; kb = 1; m &= nb; }
                Q[0] = (u8)(q0 & nb);
            }
            if (ch) A[8] = (u8)m;
        }
        for (u32 j = 0; j < 6; j++) {
            volatile u8 *ks = A + 10 + j, *cnt = (volatile u8 *)(0x2300AB13 + j);
            if (!*ks) continue;
            for (u32 n = 0; n < 6; n++) {
                volatile u8 *qs = Q + 2 + n;
                if (*qs != *ks) continue;
                u32 c = *cnt;
                if (c) { c = (c - 1) & 0xFF; *cnt = (u8)c; }
                if (!c) { kb = 1; *ks = 0; }
                *qs = 0;
            }
        }
    }
    if (mb) {
        u16 m = (u16)(__atomic_load_n((volatile u32 *)0x23009D40, __ATOMIC_SEQ_CST) | __atomic_load_n((volatile u32 *)0x23009C70, __ATOMIC_SEQ_CST));
        if (EXT(0x0E06E448, u32 (*)(void))() == 1) {
            if (EXT(0x0E084E98, u32 (*)(void))() != 7) {
                rep[2] = (u8)m;
                EXT(0x0E084EA0, void (*)(u32, u8 *))(7, rep);
                EXT(0x0E06B964, void (*)(void))();
            }
        } else if (!EXT(0x0E06E448, u32 (*)(void))()) {
            u8 mm[2] = { (u8)m, (u8)(m >> 8) };
            EXT(0x0E06C2F8, void (*)(u32, u8 *, u32))(2, mm, 1);
        }
    }
    if (kb) {
        if (EXT(0x0E06E448, u32 (*)(void))() == 1) {
            if (EXT(0x0E084E98, u32 (*)(void))() != 7) {
                EXT(0x0E06EA40, void (*)(u8 *, u32))(rep + 2, 3);
                rep[0] = 8;
                EXT(0x0E084EA0, void (*)(u32, u8 *))(3, rep);
                EXT(0x0E06B964, void (*)(void))();
            }
        } else if (!EXT(0x0E06E448, u32 (*)(void))()) {
            EXT(0x0E06EA40, void (*)(u8 *, u32))(rep + 1, 3);
            rep[0] = 3;
            EXT(0x0E06C2F8, void (*)(u32, u8 *, u32))(6, rep + 1, 8);
        }
    }
}

/* ---- 0x0E06FC50: the vendor's protocol command (the protocol thread's work): the request in the shared packet 0x23009CE4 ([3] length, [5] command,
   [6..] arguments), answered in place ([3] the reply's length; [0] 0xA3 an unknown command or a missing profile number, 0xA2 a refused value,
   0xA0 not available). Commands 0x00..0x1D write, 0x7F..0x9D read (0x80 + the same number), 0xFF = 0x7F. The profile commands take the
   profile number 1..n in [6] (the record at 0x230064F0 + 0xD6 * (n - 1)): DPI stage table offset 0x10, lift 0x07, LED 0x14..0x16, the fast
   paths 0x12 / 0x13 (also the atomics 0x230083C8 / C4 and, in mode 3, the edge channels: 0x0E069AAC / 0x0E06996C), 0x17 / 0x18, 0x19.
   0x00: [6] 0xB0 the bootloader (the selector's magic, 100 ms, interrupts off, reset 0x0E06EDB4), 0xA0 the stored macro read (0x0E06FB98),
   0xC0 [7] 0 reset, 1 factory profiles (0x0E085890 -> 0x230064F0, 0x290 bytes), 2 0x0E071144. Writes are saved through 0x0E0711A4. */
#define PC_P ((volatile u8 *)0x23009CE4)
#define PC_PROF(v) ((volatile u8 *)(0x230064F0 + 0xD6 * ((v) - 1)))
#define PC_SAVE(a, b) EXT(0x0E0711A4, void (*)(u32, u32))((a), (b))
#define PC_CPY(d, s_, n) EXT(0x0E084CA4, void (*)(u32, u32, u32))((d), (s_), (n))
static inline __attribute__((always_inline)) void pc_wake(u32 hold) { R8(0x2300AACE) = 1; R16(0x2300A940) = (u16)hold; }
__attribute__((used)) void proto_cmd(void)
{
    volatile u8 *P = PC_P;
    u32 c = P[5], v;
    volatile u8 *pr;
    switch (c) {
    case 0x00:
        v = P[6];
        R8(0x2300AE78) = (u8)v;
        if (v == 0xB0) {
            R32(0x2FC0FFFC) = 0xA55AA55Au;
            EXT(0x0E082800, void (*)(u32))(100);
            __asm__ volatile("cpsid i" ::: "memory");
            EXT(0x0E06EDB4, void (*)(void))();
            return;
        }
        if (v == 0xA0) { EXT(0x0E06FB98, void (*)(u32))(0x23009CEB); return; }
        if (v != 0xC0) return;
        v = P[7];
        if (v == 0) { EXT(0x0E06EDB4, void (*)(void))(); return; }
        if (v == 1) { PC_CPY(0x230064F0, (u32)(uintptr_t)RODATA(0x0E085890), 0x290); R8(0x2300AE7A) = 1; PC_SAVE(8, 0); return; }
        if (v == 2) EXT(0x0E071144, void (*)(void))();
        return;
    case 0x02: PC_CPY(0x23006782, 0x23009CEA, P[3]); PC_SAVE(4, 0); return;
    case 0x15: PC_CPY(0x23006798, 0x23009CEA, P[3]); PC_SAVE(4, 0); return;
    case 0x1D: PC_CPY(0x230067A4, 0x23009CEA, P[3]); PC_SAVE(4, 0); return;
    case 0x05: {
        v = P[6];
        volatile u8 *pa = (volatile u8 *)0x230064F0;
        if (pa[4] == v - 1) return;
        R8(0x2300AACE) = 1;
        if (v >= 3) v = 3;
        R16(0x2300A940) = 0;
        pa[4] = (u8)(v - 1);
        PC_SAVE(8, 0);
        EXT(0x0E06ED4C, void (*)(u32))(3);
        return;
    }
    case 0x0D:
        v = P[6];
        if (!v) break;
        PC_CPY(0x230064F0 + 0xD6 * (v - 1) + 6, (u32)(uintptr_t)RODATA(0x0E085890 + 0xD6 * (v - 1) + 6), 0xD6);
        EXT(0x0E06EC8C, void (*)(u32, u32, u32))((v - 1) & 0xFFFF, 0x230046CF + 0x12 * (v - 1), 0x12);
        PC_SAVE(8, 0);
        EXT(0x0E06ED4C, void (*)(u32))(3);
        return;
    case 0x0E:
        v = P[6];
        if (!v) break;
        if (!EXT(0x0E06EC8C, u32 (*)(u32, u32, u32))(v, 0x23009CEC, P[7])) P[0] = 0xA2;
        if (EXT(0x0E06E448, u32 (*)(void))() == 1) EXT(0x0E06B964, void (*)(void))();
        return;
    case 0x8E:
        v = P[6];
        if (!v) break;
        if (!EXT(0x0E06ECEC, u32 (*)(u32, u32, u32))(v, 0x23009CEC, 0x23009CEB)) P[0] = 0xA2;
        P[3] = (u8)(P[7] + 2);
        return;
    case 0x06:
        v = P[6];
        if (!v) { P[0] = 0xA2; return; }
        if (v >= 3) v = 3;
        ((volatile u8 *)0x230064F0)[5] = (u8)v;
        PC_SAVE(8, 0);
        return;
    case 0x86: P[6] = ((volatile u8 *)0x230064F0)[5]; P[3] = 1; return;
    case 0x80: P[6] = R8(0x2300AE78); P[3] = 1; return;
    case 0x85: P[6] = (u8)(((volatile u8 *)0x230064F0)[4] + 1); P[3] = 1; return;
    case 0x7F: case 0xFF:
        if (P[6]) pc_wake(0x32);
        return;
    case 0x81: P[6] = 0x01; P[7] = 0x09; P[8] = 0x02; P[9] = 0x05; P[10] = 0x00; P[11] = 0x6A; P[3] = 6; return;
    case 0x82:
        for (u32 k = 0; k < 0x14; k += 4) mc_wr(P + 6 + k, mc_rd((volatile u8 *)0x23006782 + k));
        ((volatile struct mc_u16 *)(P + 0x1A))->v = ((volatile struct mc_u16 *)(0x23006782 + 0x14))->v;
        P[3] = 0x16;
        return;
    case 0x9D:
        for (u32 k = 0; k < 0x20; k += 4) mc_wr(P + 6 + k, mc_rd((volatile u8 *)0x230067A4 + k));
        P[3] = 0x20;
        return;
    case 0x95: PC_CPY(0x23009CEA, 0x23006798, P[3]); P[3] = 8; return;
    case 0x83:
        if (R8(0x2300A974) != 1) { P[0] = 0xA0; return; }
        P[6] = R8(0x2300AE81); P[7] = R8(0x2300473C); P[3] = 2;
        return;
    case 0x07:
        v = P[6];
        if (!v) { P[0] = 0xA2; return; }
        pr = PC_PROF(v);
        *(volatile u16 *)(pr + 0x10) = (u16)((u32)P[7] << 8 | P[8]);
        PC_SAVE(8, 0);
        if (EXT(0x0E06E448, u32 (*)(void))() != 1) return;
        if (*(volatile u16 *)((volatile u8 *)(0x230064F0 + 0xD6 * R8(0x230064F4)) + 0x10) == 0xFFFF) EXT(0x0E06B85C, void (*)(void))();
        return;
    case 0x87:
        v = P[6];
        if (!v) { P[0] = 0xA2; return; }
        pr = PC_PROF(v); v = *(volatile u16 *)(pr + 0x10);
        P[7] = (u8)(v >> 8); P[8] = (u8)v; P[3] = 3;
        return;
    case 0x08:
        v = P[6];
        if (!v) break;
        pc_wake(0x32);
        PC_PROF(v)[7] = P[7];
        PC_SAVE(8, 0);
        EXT(0x0E06A86C, void (*)(void))();
        return;
    case 0x88:
        v = P[6];
        if (!v) break;
        P[7] = PC_PROF(v)[7]; P[3] = 2;
        return;
    case 0x8A: {
        volatile u32 *id = (volatile u32 *)0x0FFFE010;
        P[6] = (u8)*id; P[7] = (u8)(*id >> 8); P[8] = (u8)(*id >> 16); P[9] = (u8)(*id >> 24); P[3] = 4;
        return;
    }
    case 0x19:
        v = P[6];
        if (v) {
            pr = PC_PROF(v);
            pr[0x14] = P[7]; pr[0x15] = P[9]; pr[0x16] = P[8];
            PC_SAVE(8, 0);
        }
        P[3] = 4;
        return;
    case 0x99:
        pr = PC_PROF(P[6]);
        P[7] = pr[0x14]; v = pr[0x15] | (u32)pr[0x16] << 8;
        P[8] = (u8)(v >> 8); P[9] = (u8)v; P[3] = 4;
        return;
    case 0x1A: {
        v = P[6];
        if (!v) { P[3] = 3; return; }
        pr = PC_PROF(v);
        u32 a = P[7];
        pr[0x12] = a != 0; pr[0x13] = P[8] != 0;
        __atomic_exchange_n((volatile u32 *)0x230083C8, a, __ATOMIC_SEQ_CST);
        __atomic_exchange_n((volatile u32 *)0x230083C4, (u32)P[8], __ATOMIC_SEQ_CST);
        if (__atomic_load_n((volatile u32 *)0x2300836C, __ATOMIC_SEQ_CST) == 3) {
            void (*on)(u32, u32) = EXT(0x0E069AAC, void (*)(u32, u32)), (*off)(u32, u32) = EXT(0x0E06996C, void (*)(u32, u32));
            if (__atomic_load_n((volatile u32 *)0x230083C8, __ATOMIC_SEQ_CST) == 1) { on(0, 1); off(1, 1); } else { off(0, 1); on(1, 1); }
            if (__atomic_load_n((volatile u32 *)0x230083C4, __ATOMIC_SEQ_CST) == 1) { on(0, 2); off(1, 2); } else { off(0, 2); on(1, 2); }
        }
        PC_SAVE(8, 0);
        pc_wake(0);
        P[3] = 3;
        return;
    }
    case 0x9A: pr = PC_PROF(P[6]); P[7] = pr[0x12]; P[8] = pr[0x13]; P[3] = 3; return;
    case 0x1B: v = P[6]; if (!v) break; PC_PROF(v)[0x19] = P[7]; PC_SAVE(8, 0); return;
    case 0x9B: v = P[6]; if (!v) break; P[7] = PC_PROF(v)[0x19]; P[3] = 2; return;
    case 0x1C: v = P[6]; if (!v) break; pr = PC_PROF(v); pr[0x17] = P[7]; pr[0x18] = P[8]; PC_SAVE(8, 0); return;
    case 0x9C: v = P[6]; if (!v) break; pr = PC_PROF(v); P[7] = pr[0x17]; P[8] = pr[0x18]; P[3] = 3; return;
    default: break;
    }
    P[0] = 0xA3;
}

/* 0x0E068664: a pin's level (port, pin) from the port table (stock's constants at 0x0E085B8C); a port above 9: stock faults (a null read, udf) */
__attribute__((used)) u32 pin_level(u32 port, u32 pin)
{
    if (port > 9)
        __builtin_trap();
    u32 base = *(const volatile u32 *)RODATA(0x0E085B8Cu + 4 * port);
    return R32(base + 0xC) >> pin & 1;
}

/* the debounce work items (0x0E068D8C / 0x0E068DD8: the level cached in a byte; 0x0E068FE4 / 0x0E06903C / 0x0E069094: the pin read): the timer with
   the level; at 3 (lockout over, still down) a release seen now, at 4 (over, up) a press seen now goes to the edge handler (0x23000E10) */
static inline __attribute__((always_inline)) void wk_cached(u32 recp, u32 lvlp)
{
    volatile u8 *rec = (volatile u8 *)(uintptr_t)R32(recp);
    u32 lv = R8(lvlp);
    u32 r = EXT(0x23000F3C, u32 (*)(u32, u32))(rec[6], lv);
    if (r == 3 && lv)
        EXT(0x23000E10, void (*)(u32, u32))(rec[6], 1);
    else if (r == 4 && !lv)
        EXT(0x23000E10, void (*)(u32, u32))(rec[6], lv);
}
static inline __attribute__((always_inline)) void wk_pin(u32 recp)
{
    volatile u8 *rec = (volatile u8 *)(uintptr_t)R32(recp);
    u32 (*pin)(u32, u32) = EXT(0x0E068664, u32 (*)(u32, u32));
    u32 r = EXT(0x23000F3C, u32 (*)(u32, u32))(rec[6], pin(rec[1], rec[2]));
    if (r == 3) {
        if (pin(rec[1], rec[2]))
            EXT(0x23000E10, void (*)(u32, u32))(rec[6], 1);
    } else if (r == 4) {
        u32 lv = pin(rec[1], rec[2]);
        if (!lv)
            EXT(0x23000E10, void (*)(u32, u32))(rec[6], lv);
    }
}
__attribute__((used)) void btn_wk_d8c(void) { wk_cached(0x230083AC, 0x2300452C); }
__attribute__((used)) void btn_wk_dd8(void) { wk_cached(0x230083A8, 0x2300452B); }
__attribute__((used)) void btn_wk_fe4(void) { wk_pin(0x23008384); }
__attribute__((used)) void btn_wk_903c(void) { wk_pin(0x2300837C); }
__attribute__((used)) void btn_wk_9094(void) { wk_pin(0x23008378); }

#if defined(MOD_BTNNET) || defined(MOD_BOOTLOG) || defined(MOD_SBTN)
static u8 bn_up;                                           /* (the first tick seen: the boot log's start. From the first tick on: RAM is zeroed before it, so a button
                                                              stock has not set up yet reads up and nothing is done) */
#endif
#ifdef MOD_BOOTLOG
/* ---- 2026-12-08: the boot log (retained RAM 0x2FC0FF00, 28 words; free: the crash log has 0x2FC0FE00..FEFF, the boot selector 0x2FC0FFF0..FFFF).
   Retained RAM survives every reset of the radio core, not a power cut. At the first tick after boot: the magic intact -> a warm
   start: the uptime word still holds the last session's ticks (1.024 ms), pushed into an 8-entry ring with this start's number; the magic gone
   -> a cold start (power lost: off / on, an empty battery, a brown-out deep enough), the log begun again. Then the uptime word every tick.
   +0 magic "BLOG", +4 warm starts since the log began, +8 uptime of this session (ticks), +12 this session's number, +16 ring index,
   +20 the ring: 8 x {start number, the session's uptime before it (ticks)}, +84 RESETREAS LOCAL as read at the first tick,
   +88 the same for the start before. work/mouse_bootlog.py reads it. */
#define BLG 0x2FC0FF00u
#define BLG_MAGIC 0x474F4C42u
static inline __attribute__((always_inline)) void blg_start(void)
{
    u32 rr = R32(0x5301E4A4u);
    if (R32(BLG) != BLG_MAGIC) {
        for (u32 k = 4; k < 0x7C; k += 4)                  /* (with MOD_RESETINFO's snapshot words, +92..+123) */
            R32(BLG + k) = 0;
        R32(BLG) = BLG_MAGIC;
    } else {
#ifdef MOD_RESETINFO
        for (u32 k = 0; k < 16; k += 4)                    /* the last snapshot of the session that just ended: the conditions before this reset */
            R32(BLG + 108 + k) = R32(BLG + 92 + k);
#endif
        u32 n = R32(BLG + 4) + 1, i = R32(BLG + 16) & 7;
        R32(BLG + 4) = n;
        R32(BLG + 20 + 8 * i) = n;
        R32(BLG + 24 + 8 * i) = R32(BLG + 8);
        R32(BLG + 16) = (i + 1) & 7;
        R32(BLG + 88) = R32(BLG + 84);
    }
    R32(BLG + 12) = R32(BLG + 4);
    R32(BLG + 84) = rr;
    R32(BLG + 8) = 1;
}
#endif
#ifdef MOD_RESETINFO
/* ---- 2026-12-09: why the mouse reset (user: "more info"). Retained RAM, all of it free on the mouse (random contents read over the debug peek):
   * the conditions snapshot, every 100 ticks into the boot log's +92: [0] the uptime (ticks), [1] battery % | charging << 8 | link up << 16 |
     USB present << 24 | the 100 % latch << 25, [2] the battery ADC's average (16 raw samples), [3] the battery thread's state; at a warm start
     copied to +108 (blg_start): the conditions just before the reset. Stock's addresses: out/analysis/battery_path.md (% 0x2300473C, charger
     0x2300AE81, samples 0x23004348, latch 0x2300A971, state 0x2300A972); link up 0x2300B210; USB present: link mode's last real post (0x2302FF08)
   * the reboot log (0x2FC0FC00): stock's own resets (its four NVIC_SystemReset functions; the system-mode thread's inlined one at 0x0E06E376,
     the wired / wireless switch, cannot be wrapped: a warm start with no entry here, no crash and no hang record is that one) -> which, the
     caller (LR), the uptime, the snapshot word; [0] 'KRB2' [1] count [2] next slot, [3..18] 4 x {which, LR, ticks, snapshot}
   * the watchdog's hang record (0x2FC0FCE0, as the receiver's: 'K_D1', the hung PC, LR, the GRTC's low word): WDT010's NMI, armed once stock's
     main thread has started the watchdog. Every reset of ours clears that NMI enable first (here, fw/mouse/fault.c's FL_PRE_RESET): an enable left
     on fired again at the next boot and parked the receiver's bootloader once (plan/50). ko1's flash path resets through 0x0E06EDB4: wrapped. */
#define RL_REC 0x2FC0FC00u
#define RL_MAGIC 0x3242524Bu
#define WD_REC 0x2FC0FCE0u
#define WDT 0x53013000u
static u8 ri_armed, ri_div;
static inline __attribute__((always_inline)) u32 ri_word(void)
{
    return (u32)R8(0x2300473C) | (u32)(R8(0x2300AE81) & 1) << 8 | (u32)(R8(0x2300B210) & 1) << 16 | (R32(0x2302FF08u) & 1) << 24 | (u32)(R8(0x2300A971) & 1) << 25;
}
static inline __attribute__((always_inline)) void ri_snapshot(void)
{
    u32 sum = 0;
    for (u32 k = 0; k < 16; k++)
        sum += R16(0x23004348 + 2 * k);
    R32(BLG + 92) = R32(BLG + 8);
    R32(BLG + 96) = ri_word();
    R32(BLG + 100) = sum >> 4;
    R32(BLG + 104) = R8(0x2300A972);
}
static void rl_note(u32 which, u32 lr)
{
    volatile u32 *r = (volatile u32 *)(uintptr_t)RL_REC;
    if (r[0] != RL_MAGIC) {
        for (u32 k = 1; k < 19; k++)
            r[k] = 0;
        r[0] = RL_MAGIC;
    }
    u32 i = r[2] & 3;
    r[1] = r[1] + 1;
    r[2] = (i + 1) & 3;
    r[3 + 4 * i] = which; r[4 + 4 * i] = lr; r[5 + 4 * i] = R32(BLG + 8); r[6 + 4 * i] = ri_word();
    R32(WDT + 0x328) = 1;                                  /* NMIENCLR */
    __asm__ volatile("dsb sy" ::: "memory");
}
extern void orig_0e06b664(void), orig_0e06edb4(void), orig_0e070f34(void), orig_0e074370(void);
#define RL_WRAP(name, which, orig) \
    __attribute__((used, noinline)) void name(void) { u32 lr; __asm__ volatile("mov %0, lr" : "=r"(lr)); rl_note(which, lr); orig(); }
RL_WRAP(rl_reset_1, 1, orig_0e06b664)
RL_WRAP(rl_reset_2, 2, orig_0e06edb4)                      /* (the bootloader entry, ko1's flash path, resets through this one) */
RL_WRAP(rl_reset_3, 3, orig_0e070f34)
RL_WRAP(rl_reset_4, 4, orig_0e074370)                      /* (Zephyr's sys_reboot) */

__attribute__((naked, noreturn, used)) void rl_wdt(void)    /* vector 2, the NMI: WDT010's timeout, ~61 us before its reset */
{
    __asm__ volatile(
        "tst lr, #4\n\t" "ite eq\n\t" "mrseq r0, msp\n\t" "mrsne r0, psp\n\t"
        "ldr r1, =0x2FC0FCE0\n\t"
        "ldr r2, =0x31445F4B\n\t" "str r2, [r1]\n\t"          /* 'K_D1' */
        "ldr r2, [r0, #24]\n\t" "str r2, [r1, #4]\n\t"         /* the hung PC */
        "ldr r2, [r0, #20]\n\t" "str r2, [r1, #8]\n\t"         /* its LR */
        "ldr r2, =0x5F99C770\n\t" "ldr r2, [r2]\n\t" "str r2, [r1, #12]\n\t"   /* the GRTC: the uptime (us) */
        "ldr r1, =0x53013328\n\t" "movs r2, #1\n\t" "str r2, [r1]\n\t"    /* NMIENCLR */
        "dsb sy\n\t"
        "1: b 1b\n\t"
        ".ltorg");
}
#endif
#ifdef MOD_BTNNET
/* ---- 2026-12-08: the safety net for the buttons stock's engine keeps (middle / the wheel click and the side buttons: the pin-read records
   0x23008384, 0x2300837C, 0x23008378; left and right are click-core's, which re-samples them every read). Stock watches each with ONE GPIOTE
   channel whose polarity alternates press / release: an edge during the lockout is acknowledged and dropped with the channel's polarity
   cleared (bt_edge), and the lockout's end (wk_pin) reports a release it finds but re-arms no channel, so a release can be lost and the
   button stays down on the host until the next click (reported: the wheel click, now and then). Here, from stock's 1.024 ms tick (vector
   level 4, as the GPIOTE interrupt: the two never interleave), from the first tick after boot: a button reported down, no lockout running, its
   pin read released for BN_MS ticks in a row -> the release as the lockout's end reports it (0x23000E10 with level 1) and its channel re-armed for the press
   (falling edge, interrupt on), only if the channel still names the button's pin (click-core's own_edge rule). */
#ifndef BN_MS
#define BN_MS 2u                                           /* (ms the pin reads released: a lost release only; the edge reports a real one at once) */
#endif
#define BN_GPIOTE 0x5F934000u
static u8 bn_cnt[3];
__attribute__((used)) volatile u32 bn_n;                    /* (releases restored: work/ko1_dbg.py peek) */
static inline __attribute__((always_inline)) void bn_one(u32 k, u32 recp)
{
    u32 rp = R32(recp);
    if (!rp) return;
    volatile u8 *rec = (volatile u8 *)(uintptr_t)rp;
    u32 b = rec[6];
    if (b >= 7) return;
    volatile u8 *s = (volatile u8 *)(0x2300A977u + 12u * b);
    if (!s[1] || s[0xA] || !EXT(0x0E068664, u32 (*)(u32, u32))(rec[1], rec[2])) {   /* (up, a lockout running, or the pin pressed: nothing) */
        bn_cnt[k] = 0;
        return;
    }
    if (++bn_cnt[k] < BN_MS) return;
    bn_cnt[k] = 0;
    EXT(0x23000E10, u32 (*)(u32, u32))(b, 1);             /* (the release, as wk_pin reports one found at the lockout's end) */
    bn_n++;
    u32 ch = rec[5];
    if (ch >= 8) return;
    volatile u32 *cfg = (volatile u32 *)(uintptr_t)(BN_GPIOTE + 0x510 + 4u * ch);
    u32 c = *cfg;
    if (((c >> 4) & 0x1FF) != (u32)rec[1] * 32u + rec[2]) return;
    *cfg = (c & ~0x30000u) | 0x20000u;                     /* (falling: the press) */
    R32(BN_GPIOTE + 0x354) = 1u << ch;                     /* (its interrupt on) */
}
#endif
#if defined(MOD_BTNNET) || defined(MOD_BOOTLOG) || defined(MOD_SBTN)
extern void orig_0e06bffc(void);
__attribute__((used)) void bn_tick(void)                   /* stock's 1.024 ms tick (0x0E06BFFC), wrapped: the button net, the boot log */
{
    orig_0e06bffc();
#ifdef MOD_HWSTART
    hs_init_tick();
#endif
#ifdef MOD_BOOTLOG
    if (!bn_up) {
        bn_up = 1;
        blg_start();
    } else
        R32(BLG + 8) = R32(BLG + 8) + 1;
#else
    bn_up = 1;
#endif
#ifdef MOD_RESETINFO
    if (++ri_div >= 100) {
        ri_div = 0;
        ri_snapshot();
    }
    if (!ri_armed && !ri_div && R32(BLG + 8) < 100)       /* (the first ticks: an NMI enable left on by an unwrapped reset, the system-mode thread's, cleared) */
        R32(WDT + 0x328) = 1;
    if (!ri_armed && R32(BLG + 8) >= 2048 && (R32(WDT + 0x400) & 1)) {   /* (RUNSTATUS, and 2 s up: stock's main thread is reloading it by then) */
        ri_armed = 1;
        R32(WDT + 0x100) = 0;                              /* EVENTS_TIMEOUT */
        R32(WDT + 0x324) = 1;                              /* NMIENSET */
    }
#endif
#ifdef MOD_BTNNET
    bn_one(0, 0x23008384u);
    bn_one(1, 0x2300837Cu);
    bn_one(2, 0x23008378u);
#endif
#ifdef MOD_SBTN
    {
        extern void sb_tick(void);                         /* our own engine for middle and the side buttons (fw/mouse/sbtn.c): stock's is shut out of them */
        sb_tick();
    }
#endif
}
#endif

__attribute__((used)) void btn_fall(volatile u32 *ctx, const volatile u8 *rec) { bt_edge(ctx, rec, 2); }
__attribute__((used)) void btn_rise(volatile u32 *ctx, const volatile u8 *rec) { bt_edge(ctx, rec, 1); }

/* ---- 0x0E06A9C4: the wheel (from the read interrupt, every read the divider lets through). The encoder's two pins (GPIO P2 IN 0x5F93820C,
   bits 3 and 2) as a 2-bit state; a 6-bit history of states (0x2300AE85) is matched against one detent's sequences: 0x07 / 0x38 a step up
   (the profile's button +0x53), 0x34 / 0x0B a step down (+0x4C), each sent as its button code to the dispatcher (0x230016AC, click-core's
   wrap when in), from the profile's button table 0x2300AA21 (7 bytes per button, 16 per profile slot).
   The mode is the profile's +0x14: 0 every edge at once; 1..3 and others a change held for 4 reads, taken at a detent (both pins equal):
   1 up and down through the "recent" flag (0x2300A9CB, the first after its timeout, the profile's +0x15, only arms it; 0x2300A920 counts
   elsewhere), 2 down through it, up at once, 3 up through it, down at once, others both at once. After a held change the history restarts
   from the state. */
static inline __attribute__((always_inline)) void wheel_send(u32 off)   /* the up (+0x53) or down (+0x4C) button of the profile slot (0x2300AE77) */
{
    u32 b = R8(0x2300452D + off), k = R8(0x2300AE77);
    volatile u8 *t = (volatile u8 *)(0x2300AA21 + 7 * k + 16 * b);
    EXT(0x230016AC, void (*)(u32, u32, u32, volatile u8 *))(t[2], 1, b, t + 4);
}

__attribute__((used)) void wheel(u32 unused)
{
    (void)unused;
    volatile u8 *P = (volatile u8 *)0x230064F0;
    BASE(P);
    volatile u8 *prof = P + 0xD6u * P[4];
    u32 mode = prof[0x14], last = R8(0x2300AE87);
    u32 g0 = R32(0x5F93820C), g1 = R32(0x5F93820C);        /* (two reads, as stock: bit 3 from the first, bit 2 from the second) */
    u32 s = (g0 >> 2 & 2) | (g1 >> 2 & 1);
    R8(0x2300AE86) = (u8)s;
    if (!mode) {
        if (s == last)
            return;
        R8(0x2300AE87) = (u8)s;
        u32 h = (u8)(s | R8(0x2300AE85) << 2);
        R8(0x2300AE85) = (u8)h;
        h &= 0x3F;
        if (h == 0x34 || h == 0x0B)
            wheel_send(0x4C);
        else if (h == 0x07 || h == 0x38)
            wheel_send(0x53);
        return;
    }
    if (s != last) {                                       /* a change: held from here */
        R8(0x2300AE87) = (u8)s;
        R16(0x2300A922) = 0;
        R8(0x2300A9CC) = 0;
        if ((R8(0x2300AE85) & 3) != s)
            R16(0x2300A922) = 1;
        return;
    }
    if (R8(0x2300A9CB) && *(const volatile u16 *)(prof + 0x15) <= R16(0x2300A920)) {   /* (the "recent" flag's timeout) */
        R8(0x2300A9CB) = 0;
        R16(0x2300A920) = 0;
    }
    if (!R16(0x2300A922))
        return;
    u32 n = (u8)(R8(0x2300A9CC) + 1);
    R8(0x2300A9CC) = (u8)n;
    if (n <= 3)
        return;
    R8(0x2300A9CC) = 0;
    R16(0x2300A922) = 0;
    u32 h = (u8)(last | R8(0x2300AE85) << 2);
    R8(0x2300AE85) = (u8)h;
    if (!(9u >> last & 1))                                 /* (not at a detent: 00 or 11) */
        return;
    h &= 0x3F;
    u32 up = h == 0x07 || h == 0x38, down = h == 0x34 || h == 0x0B;
    u32 up_flag = mode == 1 || mode == 3, down_flag = mode == 1 || mode == 2;
    u32 off = up ? 0x53 : down ? 0x4C : 0;
    if (off) {
        if (up ? up_flag : down_flag) {
            if (!R8(0x2300A9CB)) {                         /* (the first after the timeout: arms the flag only) */
                R16(0x2300A920) = 0;
                R8(0x2300A9CB) = 1;
                return;
            }
            R16(0x2300A920) = 0;
        }
        wheel_send(off);
    }
    R8(0x2300AE85) = R8(0x2300AE86);                       /* (the history restarts from the state) */
}
#endif

#if LINK_C
/* ---- small vendor functions on the paths our C calls (2026-11-29, each equal to stock in out/stockdiff.py) */
__attribute__((used)) u32 flag_ae83(void) { return R8(0x2300AE83); }   /* 0x0E06E448 */

__attribute__((used)) void dppi_off04(void)                 /* 0x0E0720A8: DPPIC020 channels 0..4 off, one CHENCLR write each, in order */
{
    R32(0x53022508) = 1;                                   /* (written out: the loop cost 24 instructions for stock's 12) */
    R32(0x53022508) = 2;
    R32(0x53022508) = 4;
    R32(0x53022508) = 8;
    R32(0x53022508) = 0x10;
}

__attribute__((used)) void paw_kick(void)                   /* 0x0E07CC54: the sensor thread's message {10, 0, 0}, not waiting; the queue full: purged, again */
{
    if (!R8(0x2300BD2D))
        return;
    u32 m[3] = { 10, 0, 0 };
    while (EXT(0x0E07C7D8, int (*)(void *, u64))(m, 0))
        EXT(0x0E07C7CC, void (*)(void))();
}

__attribute__((used)) u32 evt_post(u32 type, const u8 *d, u32 n)   /* 0x0E06C2F8: a block (type, up to 16 bytes) onto the queue 0x23005CC4, when on */
{
    if (!R8(0x2300AE84) || !d || !n)
        return 0;
    u8 *b = EXT(0x0E07C688, u8 *(*)(u32))(0x18);
    if (!b)
        return 0;
    u32 k = n < 0x10 ? n : 0x10;
    b[4] = (u8)k;
    b[5] = (u8)type;
    EXT(0x0E084CA4, void *(*)(void *, const void *, u32))(b + 6, d, k);
    EXT(0x0E082C3C, void (*)(u32, void *))(0x23005CC4, b);
    return 1;
}

__attribute__((used)) u32 boot_mode(void)                 /* 0x0E06B964: the device ready -> the retained magic (0x2FC0FFF4 = 0x13572468) starts mode 1;
                                                              else the reset cause 8 -> the profile's +0x10 (0xFFFF: none), any other -> mode 30 */
{
    u32 r = EXT(0x0E07D826, u32 (*)(u32))(0x230084BC);
    if (r)
        return r;
    if (R32(0x2FC0FFF4) == 0x13572468u)
        return EXT(0x0E06B688, u32 (*)(u32))(1);
    if (EXT(0x0E084E98, u32 (*)(void))() != 8)
        return EXT(0x0E06B688, u32 (*)(u32))(0x1E);
    volatile u8 *P = (volatile u8 *)0x230064F0;
    BASE(P);
    u32 v = *(const volatile u16 *)(P + 0xD6u * P[4] + 0x10);
    if (v == 0xFFFF)
        return v;
    return EXT(0x0E06B810, u32 (*)(u32))(v);
}

__attribute__((used)) u32 link_mode(u32 m)                 /* 0x0E0724DC: 1 -> on (0x0E072360); 0 -> off: the link's state cleared, link_lost, the two events */
{
    if (m == 1)
        return EXT(0x0E072360, u32 (*)(u32))(1);
    if (m)
        return m;
    R32(0x23009E94) = 0;
    R8(0x2300B20E + 5) = 0;
    R8(0x23004767) = 11;
    EXT(0x23001D64, void (*)(void))();
    EXT(0x0E07DA5E, void (*)(u32, u32))(0x23009DFC, 1);
    return EXT(0x0E07DA5E, u32 (*)(u32, u32))(0x23009E10, 0);
}

__attribute__((used)) void q_reset(u32 i)                  /* 0x0E072688: the radio's queue i (0x2300B3A7, 0x142 each) empty: 24 entries of 12 bytes. Only reached by a tail branch,
                                                              so the relinker counts it in bring_put's unit: converted with it (2026-11-29: bring_put alone left it undefined) */
{
    volatile u8 *q = (volatile u8 *)(0x2300B3A7 + 0x142u * i);
    q[1] = 1;
    q[0] = 0;
    q[3] = 0;
    q[2] = 0;
    q[4] = 0x18;
    q[5] = 0x0C;
}

__attribute__((used)) u32 bring_put(u32 i, const u8 *src, u32 n)   /* 0x0E072608: one entry (n bytes, its length stored) into ring i of 0x2300B4E9 (0x12A each:
                                                              +0 full, +1 cleared on a put, +2 write, +3 read, +4 count; 12-byte entries from +0xA) under irq_lock */
{
    volatile u8 *r = (volatile u8 *)(0x2300B4E9 + 0x12Au * i);
    if (r[0])
        return 0;
    if (!src || !n)
        return 0;
    u32 k = irq_lock(), w = r[2];
    r[0xA + 12 * w] = (u8)n;
    EXT(0x0E084CA4, void *(*)(void *, const void *, u32))((void *)(r + 0xB + 12 * w), src, n);
    u32 w2 = (u8)(r[2] + 1);
    if (r[4] <= w2)
        w2 = 0;
    r[2] = (u8)w2;
    if (r[3] == w2)
        r[0] = 1;
    r[1] = 0;
    irq_unlock(k);
    return 1;
}
#endif

#if LINK_C
/* ---- 0x0E0709B4: the read dispatcher (from the read interrupt). Every 0x2300AE8A-th read: the sensor's tick op if there is one; without it
   (mode 0, 0x2300AE83 = 0) the buttons / wheel state as an 8-byte event (type 3: [1] the button byte 0x2300AE88 + 0x2300AB84, [2..3] 0x2300A94E,
   [4..5] 0x2300A94C) to evt_post, then the counts cleared (and the button events with the bits that sent it); mode 1 the same through the other
   channel (0x0E084EA0: type 8 the button byte, type 9 the counts), then boot_mode. Its stack message has bytes stock never writes (out/stockdiff.py
   compares the ones it does). */
#define EV_PEEK(a) a_load(a)                               /* (0x0E07D932 atomic_get, 0x0E07D938 atomic_and: inline, as their callers' register use assumes) */
#define EV_CLR(a, m) a_and(a, m)
#define CH_SEND EXT(0x0E084EA0, u32 (*)(u32, volatile u8 *))
__attribute__((used)) void read_disp(void)
{
    u32 c = (u8)(R8(0x2300AE8B) + 1), d = R8(0x2300AE8A);
    R8(0x2300AE8B) = (u8)c;
    if (c < d || !d)
        return;
    R8(0x2300AE8B) = 0;
    u32 q = R32(0x23009D28), f = q ? R32(q + 0x40) : 0;
    if (f) {
        ((void (*)(void))(uintptr_t)f)();
        return;
    }
    if (!EXT(0x0E06E448, u32 (*)(void))()) {
        volatile u8 *b = (volatile u8 *)0x2300AE68;
        BASE(b);
        *(volatile u32 *)b = 0;                            /* (stock's eight byte stores as two words: RAM only, 0x2300AE68 word aligned) */
        *(volatile u32 *)(b + 4) = 0;
        u32 bits;
        if (EV_PEEK(0x23009D44) & 2)
            bits = 1;
        else
            bits = EV_PEEK(0x23009C74) & 0x10;
        if (bits) {
            b[1] = (u8)(R8(0x2300AE88) + R8(0x2300AB84));
        } else {
            b[1] = 0;
            if (!*(volatile s16 *)0x2300A94E && !*(volatile s16 *)0x2300A94C)
                return;
        }
        *(volatile u16 *)(b + 2) = (u16)*(volatile s16 *)0x2300A94E;
        *(volatile u16 *)(b + 4) = R16(0x2300A94C);
        if (!EXT(0x0E06C2F8, u32 (*)(u32, const volatile u8 *, u32))(3, b, 8))
            return;
        R16(0x2300A94C) = 0;
        R16(0x2300A94E) = 0;
        if (!bits)
            return;
        R8(0x2300AE88) = 0;
        EV_CLR(0x23009D44, ~2u);
        EV_CLR(0x23009C74, ~0x10u);
        R8(0x2300AB84) = 0;
        return;
    }
    if (EXT(0x0E06E448, u32 (*)(void))() != 1)
        return;
    if (EXT(0x0E084E98, u32 (*)(void))() == 7) {
        R16(0x2300A94C) = 0;
        R16(0x2300A94E) = 0;
        if (!(EV_PEEK(0x23009D44) & 2) && !(EV_PEEK(0x23009C74) & 0x10))
            return;
        R8(0x2300AE88) = 0;
        R8(0x2300AB84) = 0;
        EV_CLR(0x23009C74, ~0x10u);
        EV_CLR(0x23009D44, ~2u);
        return;
    }
    volatile u8 m[8];                                      /* (stock's message on its stack: [3] the button byte, [4..5] 0x2300A94E, [6..7] 0x2300A94C) */
    if ((EV_PEEK(0x23009D44) & 2) || (EV_PEEK(0x23009C74) & 0x10)) {
        m[3] = (u8)(R8(0x2300AE88) + R8(0x2300AB84));
        if (CH_SEND(8, m) == 1) {
            R8(0x2300AE88) = 0;
            EV_CLR(0x23009D44, ~2u);
            R8(0x2300AB84) = 0;
            EV_CLR(0x23009C74, ~0x10u);
            if (!*(volatile s16 *)0x2300A94E && !*(volatile s16 *)0x2300A94C) {
                EXT(0x0E06B964, u32 (*)(void))();
                return;
            }
        }
    }
    if (!*(volatile s16 *)0x2300A94E && !*(volatile s16 *)0x2300A94C)
        return;
    *(volatile u16 *)(m + 4) = (u16)*(volatile s16 *)0x2300A94E;
    *(volatile u16 *)(m + 6) = R16(0x2300A94C);
    if (CH_SEND(9, m) == 1) {
        R16(0x2300A94C) = 0;
        R16(0x2300A94E) = 0;
    }
    EXT(0x0E06B964, u32 (*)(void))();
}

/* ---- 0x0E06F810: the protocol's LED command (proto group 4), on the settings packet 0x23009CE4: [5] the op, [6] the profile (1-based;
   0 -> error 0xA2, as stock unchecked above), [7] the slot. 0: an effect record: [8], [9], [10] (a halfword, its high byte 0) at profile
   + 0x1B + 0x1A * slot (slot 0xFF = 0) and the 21 bytes from [0x0B] at + 0x20; 1: the 15 bytes from [7] at profile + 0x5D; 2: [8] at profile
   + 0x0D; 3: the override colour 0x2300AAB0..B2 = [6] [7] [8] and its flag 0x2300AABE. Ops 0 and 2 re-arm the wake hold (0x2300473D and
   0x2300AE81: 0x2300AABD, 0x2300A936) and apply the active profile's effect (0x0E06B038); 0..2 save (0x0E0711A4 8, 0). 0x80 / 0x81 / 0x82
   read them back ([3] = 3 for 0x82); another op: [0] = 0xA3. */
#define LC_P ((volatile u8 *)0x23009CE4)
#define LC_PROF(n) ((volatile u8 *)(0x230064F0 + 0xD6 * (n)))
static inline __attribute__((always_inline)) void lc_copy(volatile u8 *d, const volatile u8 *s_, u32 n) { for (u32 k = 0; k < n; k++) d[k] = s_[k]; }
static inline __attribute__((always_inline)) void lc_wake(void)
{
    if (R8(0x2300473D) && R8(0x2300AE81)) { R8(0x2300AABD) = 1; R16(0x2300A936) = 0; }
}
static inline __attribute__((always_inline)) void lc_apply(void)
{
    EXT(0x0E06B038, void (*)(u32))(0x230064F0 + 0xD6 * R8(0x230064F4) + 0x1B);
}
__attribute__((used)) void led_cmd(void)
{
    volatile u8 *P = LC_P;
    u32 op = P[5];
    if (op == 3) {
        R8(0x2300AABE) = 1; R8(0x2300AAB1) = P[7]; R8(0x2300AAB0) = P[6]; R8(0x2300AAB2) = P[8];
        return;
    }
    if (op > 2 && op - 0x80 > 2) { P[0] = 0xA3; return; }
    if (!P[6]) { P[0] = 0xA2; return; }
    volatile u8 *pr = LC_PROF(P[6] - 1u);
    switch (op) {
    case 0: {
        u32 sl = P[7], wake = R8(0x2300473D) && R8(0x2300AE81);   /* (read before the stores, as stock) */
        volatile u8 *e = pr + (sl == 0xFF ? 0 : 0x1A * sl);
        e[0x1B] = P[8]; e[0x1C] = P[9]; e[0x1D] = P[10]; e[0x1E] = 0;
        lc_copy(e + 0x20, P + 0x0B, 21);
        if (wake) { R8(0x2300AABD) = 1; R16(0x2300A936) = 0; }
        lc_apply();
        break;
    }
    case 1:
        lc_copy(pr + 0x5D, P + 7, 15);
        break;
    case 2:
        pr[0x0D] = P[8];
        lc_wake();
        lc_apply();
        break;
    case 0x80: {
        volatile u8 *e = pr + 0x1A * P[7];
        P[8] = e[0x1B]; P[9] = e[0x1C]; P[10] = e[0x1D];
        lc_copy(P + 0x0B, e + 0x20, 21);
        return;
    }
    case 0x81:
        lc_copy(P + 7, pr + 0x5D, 15);
        return;
    default:
        P[8] = pr[0x0D]; P[3] = 3;
        return;
    }
    EXT(0x0E0711A4, void (*)(u32, u32))(8, 0);
}

/* ---- 0x0E06F690: the protocol's key-record command, on the settings packet 0x23009CE4: [5] the op, [6] the profile (1-based). The profile
   holds 7 records of 16 bytes from + 0x6D: [0] the key, then 7-byte entries from + 0x6E. 0: for each record whose key is [7], entry [8] = the
   7 bytes from [9] (the active profile: its 0x70 bytes from + 0x6C copied to 0x2300AA21 again), then saved (0x0E0711A4 8, 0); 0x80: each
   matching record's entry [8] to [9] (its length byte + 2 bytes, stock's memcpy). 1 / 0x81: profile + 0x0F as a flag, [3] = 2 on the read;
   3 / 0x83: profile + 0x12, + 0x13 as flags, [3] = 3. Profile 0: 0 and 0x80 nothing, 1 / 0x81 [0] = 0xA2, 3 / 0x83 [0] = 0xA3; another op 0xA3. */
__attribute__((used)) void key_cmd(void)
{
    volatile u8 *P = LC_P;
    u32 op = P[5], pn = P[6];
    if (op == 0 || op == 0x80) {
        if (!pn)
            return;
        volatile u8 *pr = LC_PROF(pn - 1u);
        for (u32 k = 0; k < 7; k++) {
            volatile u8 *rec = pr + 0x6D + 16 * k;
            if (rec[0] != P[7])
                continue;
            volatile u8 *e = rec + 1 + 7 * P[8];
            if (op == 0x80) {
                copy_cold(P + 9, e, e[1] + 2u);
                continue;
            }
            for (u32 j = 0; j < 7; j++) e[j] = P[9 + j];
            if (pn - 1u == R8(0x230064F4))
                copy_cold((volatile u8 *)0x2300AA21, pr + 0x6C, 0x70);
        }
        if (op == 0)
            EXT(0x0E0711A4, void (*)(u32, u32))(8, 0);
        return;
    }
    if (op == 1 || op == 0x81) {
        if (!pn) { P[0] = 0xA2; return; }
        volatile u8 *pr = LC_PROF(pn - 1u);
        if (op == 1) { pr[0x0F] = P[7] != 0; EXT(0x0E0711A4, void (*)(u32, u32))(8, 0); }
        else { P[7] = pr[0x0F]; P[3] = 2; }
        return;
    }
    if ((op == 3 || op == 0x83) && pn) {
        volatile u8 *pr = LC_PROF(pn - 1u);
        if (op == 3) { pr[0x12] = P[7] != 0; pr[0x13] = P[8] != 0; EXT(0x0E0711A4, void (*)(u32, u32))(8, 0); }
        else { P[7] = pr[0x12]; P[8] = pr[0x13]; P[3] = 3; }
        return;
    }
    P[0] = 0xA3;
}

/* ---- 0x0E06FA38: the protocol's macro-store command, on the settings packet 0x23009CE4 ([5] the op; ids and lengths big-endian: [6..7] the
   macro id, [8..11] a 32-bit value). Through stock's store helpers (0x0E06D3C8 exists, 0x0E06D5F8 delete, 0x0E06D7BC create, 0x0E06D8C4 write,
   0x0E06D9D8 read, 0x0E07D8D4 size, 0x0E06DAD8 info, 0x0E06DAA4 free, 0x0E06DA38 list, 0x0E06D6AC / 0x0E06D718). A helper's refusal: [0] = 0xA2;
   an op outside 1..3, 6, 0x80, 0x81, 0x83..0x86: 0xA3. The write (3) first ends a radio send (0x0E06B964) when the link is up. */
#define MS_ID() ((u32)LC_P[6] << 8 | LC_P[7])
#define MS_V() ((u32)LC_P[8] << 24 | (u32)LC_P[9] << 16 | (u32)LC_P[10] << 8 | LC_P[11])
__attribute__((used)) void macro_store_cmd(void)
{
    volatile u8 *P = LC_P;
    u32 op = P[5], ok = 1;
    switch (op) {
    case 1: {
        u32 id = MS_ID(), v = MS_V();
        if (EXT(0x0E06D3C8, u32 (*)(u32))(id) && !EXT(0x0E06D5F8, u32 (*)(u32))(id)) ok = 0;
        else ok = EXT(0x0E06D7BC, u32 (*)(u32, u32))(id, v) != 0;
        break;
    }
    case 2:
        ok = EXT(0x0E06D5F8, u32 (*)(u32))(MS_ID()) != 0;
        break;
    case 3: {
        u32 id = MS_ID(), v = MS_V();
        if (BM_LINK() == 1) BM_POST();
        ok = EXT(0x0E06D8C4, u32 (*)(u32, u32, volatile u8 *, u32))(id, v + 6, P + 13, P[12]) != 0;
        break;
    }
    case 6:
        EXT(0x0E06D6AC, void (*)(u32, volatile u8 *, u32))(P[6], P + 8, P[7]);
        return;
    case 0x80: {
        u32 t;
        EXT(0x0E06DAD8, void (*)(u32 *))(&t);
        P[6] = 0x00; P[7] = 0x03; P[8] = 0x20; P[9] = 0;
        P[10] = (u8)(t >> 24); P[11] = (u8)(t >> 16); P[12] = (u8)(t >> 8); P[13] = (u8)t;
        P[3] = 0x0E;
        return;
    }
    case 0x81: {
        u32 id = MS_ID();
        if (!EXT(0x0E06D3C8, u32 (*)(u32))(id)) { ok = 0; break; }
        u32 r = EXT(0x0E07D8D4, u32 (*)(u32))(id);
        P[8] = (u8)(r >> 24); P[9] = (u8)(r >> 16); P[10] = (u8)(r >> 8); P[11] = (u8)r;
        P[3] = 6;
        return;
    }
    case 0x83: {
        u32 id = MS_ID(), v = MS_V(), n = P[12];
        if (!EXT(0x0E06D9D8, u32 (*)(u32, u32, volatile u8 *, u32 *))(id, v + 6, P + 13, &n)) { ok = 0; break; }
        P[12] = (u8)n; P[3] = (u8)((u8)n + 7);
        return;
    }
    case 0x84: {
        u32 r = EXT(0x0E06DAA4, u32 (*)(void))();
        P[6] = (u8)(r >> 8); P[7] = (u8)r; P[3] = 2;
        return;
    }
    case 0x85: {
        u32 r = EXT(0x0E06DA38, u32 (*)(u32, volatile u8 *, u32))(P[9], P + 10, 0x1A);
        P[6] = (u8)(r >> 8); P[7] = (u8)r; P[3] = (u8)((r + 2) << 1);
        return;
    }
    case 0x86:
        EXT(0x0E06D718, void (*)(u32, volatile u8 *, volatile u8 *))(P[6], P + 8, P + 7);
        P[3] = (u8)(P[7] + 1);
        return;
    default:
        P[0] = 0xA3;
        return;
    }
    if (!ok)
        P[0] = 0xA2;
}

/* ---- 0x0E069DE4: the key-action work item (its k_work at 0x0E06A7A0): a pending action (0x2300AA91, the action in 0x2300AA92).
   4: with the link up, the request cleared ([1], [3], [4]), link_mode(1), then 0x0E06D568 with its answer. 3: the next DPI stage (0x2300AE46:
   count, current, x / y per stage), the active profile's copy (+0x3E, +0x35, +0x37), the driver's set (0x23009D28 + 0x10), saved (8, 0xFF),
   status 1. 2 (wired, or wireless with the link up): the profile's rate index 0x2300AE74[p] on 0..6, its code from stock's table (0x0E086707)
   into profile + 0x53, 0x0E06E410(5), saved (8, 0). 1: profile + 0x59 to the next of stock's three codes (0x0E086704; the step depends on the
   sensor, 0x23009D24: 2 or 3; one case reads the table's 4th byte, the next table's first, as stock), the driver's hook (+0x18, with the code
   and the profile), saved (8, 0xFF), status 7. */
__attribute__((used)) void key_action_work(void)
{
    volatile u8 *A = (volatile u8 *)0x2300AA91;
    if (!A[0])
        return;
    u32 act = A[1];
    volatile u8 *pr = (volatile u8 *)(0x230064F0 + 0xD6 * R8(0x230064F4));
    if (act == 4) {
        if (BM_LINK() != 1) return;
        A[1] = 0; A[3] = 0; A[4] = 0;
        u32 r = EXT(0x0E0724DC, u32 (*)(u32))(1);
        EXT(0x0E06D568, void (*)(u32))(r);
        return;
    }
    if (act == 3) {
        volatile u8 *D = (volatile u8 *)0x2300AE46;
        u32 st = (u32)D[1] + 1;
        st = (int)st >= (int)D[0] ? 0 : (u8)st;
        D[1] = (u8)st;
        u32 x = *(volatile u16 *)(D + 2 + 4 * st), y = *(volatile u16 *)(D + 4 + 4 * st);
        R16(0x2300AE42) = (u16)x; R16(0x2300AE44) = (u16)y;
        pr = (volatile u8 *)(0x230064F0 + 0xD6 * R8(0x230064F4));
        pr[0x3E] = (u8)st;
        pr[0x35] = (u8)x; pr[0x36] = (u8)(x >> 8); pr[0x37] = (u8)y; pr[0x38] = (u8)(y >> 8);
        u32 q = R32(0x23009D28), f;
        if (q && (f = R32(q + 0x10))) ((void (*)(u32, u32))(uintptr_t)f)(x, y);
        EXT(0x0E0711A4, void (*)(u32, u32))(8, 0xFF);
        EXT(0x0E06E608, void (*)(u32))(1);
        return;
    }
    if (act == 2) {
        if (!R8(0x2300AE84) && BM_LINK() != 1) return;
        u32 pi = R8(0x230064F4);
        volatile u8 *ri = (volatile u8 *)0x2300AE74 + pi;
        u32 v = *ri > 5 ? 0 : (u8)(*ri + 1);
        *ri = (u8)v;
        ((volatile u8 *)(0x230064F0 + 0xD6 * pi))[0x53] = RODATA(0x0E086707)[v];
        EXT(0x0E06E410, void (*)(u32))(5);
        EXT(0x0E0711A4, void (*)(u32, u32))(8, 0);
        return;
    }
    if (act != 1)
        return;
    u32 q = R32(0x23009D28);
    if (!q)
        return;
    const volatile u8 *T = RODATA(0x0E086704);
    u32 pi = R8(0x230064F4), cur = ((volatile u8 *)(0x230064F0 + 0xD6 * pi))[0x59], sn = R8(0x23009D24), idx;
    if (cur != T[0] && cur == T[1])
        idx = sn == 2 ? 0 : sn == 3 ? 2 : 1;
    else if (cur != T[0] && cur == T[2])
        idx = sn == 2 ? 3 : sn == 3 ? 0 : 2;
    else
        idx = sn == 2 || sn == 3 ? 1 : 0;
    u32 code = T[idx];
    volatile u8 *pp = (volatile u8 *)(0x230064F0 + 0xD6 * pi);
    pp[0x59] = (u8)code;
    u32 f = R32(q + 0x18);
    if (f) ((void (*)(u32, volatile u8 *))(uintptr_t)f)(code, pp);
    EXT(0x0E0711A4, void (*)(u32, u32))(8, 0xFF);
    EXT(0x0E06E608, void (*)(u32))(7);
}

/* ---- 0x0E06EA9C: the profile-apply work item (its k_work at 0x23007490): 0x0E06D568 (the work), 0x0E07D8F0; the active profile's 32 DPI
   bytes (+0x3D) to 0x2300AE46 and the current stage's x / y to 0x2300AE42 and the profile (+0x35, +0x37); the driver (0x23009D28, not checked,
   as stock): +0x10 the DPI (the profile's own x / y at +0x39 / +0x3B when +0x5C is set), then +0x14 / +0x18 / +0x20 / +0x24 / +0x1C with
   the profile's bytes 0x54 / 0x59 / 0x56 / 0x5A / 0x55; each profile's rate index 0x2300AE74[k] = 0x0E06E428(its + 0x53); 0x0E06E410(3); the
   key records' copy (0x2300AA21 <- + 0x6C, 0x70 bytes); status 2. */
#define PA_PR() ((volatile u8 *)(0x230064F0 + 0xD6 * R8(0x230064F4)))
#define PA_DRV(o) R32(R32(0x23009D28) + (o))
static inline __attribute__((always_inline)) void pa_hook(u32 o, u32 b)
{
    u32 f = PA_DRV(o);
    if (f) ((void (*)(u32))(uintptr_t)f)(PA_PR()[b]);
}
__attribute__((used)) void prof_apply_work(u32 w)
{
    EXT(0x0E06D568, void (*)(u32))(w);
    EXT(0x0E07D8F0, void (*)(void))();
    volatile u8 *pr = PA_PR(), *D = (volatile u8 *)0x2300AE46;
    for (u32 k = 0; k < 32; k++) D[k] = pr[0x3D + k];
    u32 st = D[1];
    u32 x = *(volatile u16 *)(D + 2 + 4 * st), y = *(volatile u16 *)(D + 4 + 4 * st);
    pr[0x35] = (u8)x; pr[0x36] = (u8)(x >> 8); R16(0x2300AE42) = (u16)x;
    R16(0x2300AE44) = (u16)y; pr[0x37] = (u8)y; pr[0x38] = (u8)(y >> 8);
    u32 f = PA_DRV(0x10);
    if (f) {
        if (pr[0x5C]) ((void (*)(u32, u32))(uintptr_t)f)((u32)pr[0x39] | (u32)pr[0x3A] << 8, (u32)pr[0x3B] | (u32)pr[0x3C] << 8);
        else ((void (*)(u32, u32))(uintptr_t)f)(x, y);
    }
    pa_hook(0x14, 0x54); pa_hook(0x18, 0x59); pa_hook(0x20, 0x56); pa_hook(0x24, 0x5A); pa_hook(0x1C, 0x55);
    for (u32 k = 0; k < 3; k++)
        R8(0x2300AE74 + k) = (u8)EXT(0x0E06E428, u32 (*)(u32))(((volatile u8 *)(0x230064F0 + 0xD6 * k))[0x53]);
    EXT(0x0E06E410, void (*)(u32))(3);
    copy_cold((volatile u8 *)0x2300AA21, PA_PR() + 0x6C, 0x70);
    EXT(0x0E06E608, void (*)(u32))(2);
}

/* ---- 0x0E070D90: the USB status callback (its pointer at 0x0E070D60), the event at [r1]: the link mode 0x2300AE73 (0 none, 1 wired,
   2 wireless, 3 suspended; the mode before a suspend in 0x2300AE71), USB on in 0x2300AE72. 0: USB on (0x0E07EBAA with 0x23009D34's device;
   -EALREADY (-116) as on), then wired; 1: USB off (0x0E07EC06), then none; 2: out of a suspend back to the mode before it; 3: into a suspend
   (0x0E06B9E4 when a HID report is busy); 4: the mode as 0 / 1; 5: wireless. A change from a suspend, or with a HID report busy (0x23003BDC
   + 0x5A / 0xB6 / 0x112), calls 0x0E06BA20 and only records the mode; otherwise the mode's own call: none 0x0E06E518(0, 0), wired 0x0E06E454(1),
   wireless 0x0E06E4C0(1) and the two link words (0x23009D30, 0x23009D2C) cleared. */
#define US_BUSY() (R8(0x23003BDC + 0x5A) || R8(0x23003BDC + 0xB6) || R8(0x23003BDC + 0x112))
static inline __attribute__((always_inline)) void us_wireless(void)
{
    EXT(0x0E06E4C0, void (*)(u32))(1);
    a_set(0x23009D30, 0);
    a_set(0x23009D2C, 0);
}
__attribute__((used)) void usb_status_cb(u32 a0, const volatile u8 *ev)
{
    (void)a0;
    volatile u8 *M = (volatile u8 *)0x2300AE73;
    u32 e = ev[0], m = *M, nm;
    switch (e) {
    case 0:
        if (!R8(0x2300AE72)) {
            int r = EXT(0x0E07EBAA, int (*)(u32))(R32(0x23009D34));
            if (r != -116) {
                if (r) return;
                R8(0x2300AE72) = 1;
            }
            m = *M;
        }
        if (m == 1) return;
        nm = 1;
        if (m != 3) { EXT(0x0E06E454, void (*)(u32))(1); goto set; }
        goto check;
    case 1:
        if (R8(0x2300AE72)) {
            if (EXT(0x0E07EC06, int (*)(u32))(R32(0x23009D34))) return;
            m = *M;
            R8(0x2300AE72) = 0;
        }
        if (!m) return;
        nm = 0;
        if (m != 3) { EXT(0x0E06E518, void (*)(u32, u32))(0, 0); goto set; }
        goto check;
    case 2:
        if (m != 3) return;
        nm = R8(0x2300AE71);
        if (nm == 3) return;
        goto check;
    case 3:
        R8(0x2300AE71) = (u8)m;
        if (m == 3) return;
        if (US_BUSY()) EXT(0x0E06B9E4, void (*)(void))();
        nm = 3;
        goto set;
    case 4:
        nm = m != 0;
        if (m == nm) return;
        if (m == 3) goto check;
        goto mode;
    case 5:
        if (m == 2) return;
        nm = 2;
        if (m != 3) { us_wireless(); goto set; }
        goto check;
    default:
        return;
    }
check:
    if (US_BUSY()) { EXT(0x0E06BA20, void (*)(void))(); goto set; }
mode:
    if (nm == 0) EXT(0x0E06E518, void (*)(u32, u32))(0, 0);
    else if (nm == 1) EXT(0x0E06E454, void (*)(u32))(1);
    else if (nm == 2) us_wireless();
set:
    *M = (u8)nm;
}

/* ---- 0x0E070808: the sensor's start-up (from the vendor's init, its type in r0): the read divider and its count cleared (0x2300AE8A / B),
   the sensor's supply pin 0x48 set / cleared / set with 1.5 ms between (0x0E0705E4 / 0x0E0707F4, 0x0E07D92E); type 2: 0x2300AE70 = 2; type 3
   (the PAW3950): 0x2300AE70 = 3, the driver = stock's ops in ROM (0x0E086454) at 0x23009D28, its init (+4) with three callbacks (the motion
   callback 0x0E0705F8, 0x0E06BC70, 0x0E06CC88; the context's first word left as stock leaves it), and on success the sensor type 0x23009D24
   = 3 and the active profile's settings through the driver: the DPI (+0x10, the profile's own x / y at +0x39 when + 0x5C, else +0x35),
   +0x14 / +0x18 / +0x20 / +0x24 / +0x1C with bytes 0x54 / 0x59 / 0x56 / 0x5A / 0x55, then +0x28 (0). No init: the driver cleared, 0. */
__attribute__((used)) u32 sensor_init(u32 type)
{
    R8(0x2300AE8A) = 0; R8(0x2300AE8B) = 0;
    void (*on)(u32) = EXT(0x0E0705E4, void (*)(u32)), (*off)(u32) = EXT(0x0E0707F4, void (*)(u32)), (*wait)(u32) = EXT(0x0E07D92E, void (*)(u32));
    on(0x48); wait(1500); off(0x48); wait(1500); on(0x48); wait(1500);
    if (type == 2) { R8(0x2300AE70) = 2; return 1; }
    if (type != 3) return 1;
    R8(0x2300AE70) = 3;
    const volatile u32 *ops = (const volatile u32 *)RODATA(0x0E086454);
    R32(0x23009D28) = (u32)(uintptr_t)ops;
    u32 init = ops[1];
    if (!init) { R32(0x23009D28) = 0; return 0; }
    volatile u32 ctx[4];
    ctx[1] = (u32)(uintptr_t)EXT(0x0E0705F8, void (*)(void));
#ifdef MOD_HWSTART
    { extern u32 hs_w_abort(void); ctx[2] = (u32)(uintptr_t)hs_w_abort; }   /* (plan/63: stock's SPI abort 0x0E06BC70 frees the bus: disarm first) */
#else
    ctx[2] = (u32)(uintptr_t)EXT(0x0E06BC70, void (*)(void));
#endif
    ctx[3] = (u32)(uintptr_t)EXT(0x0E06CC88, void (*)(void));
    if (((u32 (*)(volatile u32 *))(uintptr_t)init)(ctx) != 1)
        return 1;
    R8(0x23009D24) = 3;
    volatile u8 *pr = PA_PR();
    u32 f = PA_DRV(0x10);
    if (f) {
        if (pr[0x5C]) ((void (*)(u32, u32))(uintptr_t)f)((u32)pr[0x39] | (u32)pr[0x3A] << 8, (u32)pr[0x3B] | (u32)pr[0x3C] << 8);
        else ((void (*)(u32, u32))(uintptr_t)f)((u32)pr[0x35] | (u32)pr[0x36] << 8, (u32)pr[0x37] | (u32)pr[0x38] << 8);
    }
    pa_hook(0x14, 0x54); pa_hook(0x18, 0x59); pa_hook(0x20, 0x56); pa_hook(0x24, 0x5A); pa_hook(0x1C, 0x55);
    f = PA_DRV(0x28);
    if (f) ((void (*)(u32))(uintptr_t)f)(0);
    return 1;
}

/* ---- 0x0E06BB0C: the sensor SPI's set-up (from the vendor's init): the DMA buffers in retained RAM (0x2FC0E800, + 0x14 at 0x230084C8 / C4),
   refused (0) when they are not where this instance (0x23003B4C: [0] its registers, [2] 0x8E or not) can reach; the pins (0x0E06BA58: 7 in,
   2 / 10 out with their levels, 0x47 out low; 0x0E07D83A / 0x0E07D852 / 0x0E07D86A), the SPIM's registers in stock's order (its frequency
   0x28 on the two fast instances 0x5F8E6000 / 0x5F8E7000, else 2), its interrupt (421) at priority 4 once (0x230084C0), on, the ready flags
   0x2300AAC8 and 0x230084CC; 1. */
#ifdef MOD_SPIFAST
static volatile u32 spi_fast;                              /* (spi_burst's, below: cleared here) */
#endif
__attribute__((used)) u32 spi_init(void)
{
    HS_DISARM();                                           /* (plan/63: a no-op at boot; a re-init never runs under the hardware start) */
    const u32 buf = 0x2FC0E800u, b2 = buf + 0x14;
#ifdef MOD_SPIFAST
    spi_fast = 0;
#endif
    R32(0x230084C8) = buf; R32(0x230084C4) = b2;
    int ok;
    if (R8(0x23003B4C + 2) == 0x8E)
        ok = ((buf & 0xEFF00000u) == 0x2F000000u || (buf & 0xEFF80000u) == 0x2F880000u) &&
             ((b2 & 0xEFF00000u) == 0x2F000000u || (b2 & 0xEFF80000u) == 0x2F880000u);
    else
        ok = (buf & 0xEFFE0000u) == 0x2FC00000u && (b2 & 0xEFFE0000u) == 0x2FC00000u;
    if (!ok)
        return 0;
    void (*cfg)(u32, u32, u32, u32) = EXT(0x0E06BA58, void (*)(u32, u32, u32, u32));
    cfg(7, 0, 0, 5);
    EXT(0x0E07D83A, void (*)(u32))(2);
    cfg(2, 1, 1, 5);
    EXT(0x0E07D852, void (*)(u32))(10);
    cfg(10, 1, 1, 5);
    EXT(0x0E07D86A, void (*)(u32, u32))(2, 1);
    EXT(0x0E07D86A, void (*)(u32, u32))(10, 1);
    cfg(0x47, 1, 1, 0);
    EXT(0x0E07D83A, void (*)(u32))(0x47);
    volatile u32 *S = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
    u32 sb = (u32)(uintptr_t)S;
    S[0x610 / 4] = 0xFFFFFFFFu; S[0x554 / 4] = 6; S[0x5C0 / 4] = 0xFF; S[0x608 / 4] = 7; S[0x604 / 4] = 10; S[0x600 / 4] = 2;
    S[0x52C / 4] = sb == 0x5F8E6000u || sb == 0x5F8E7000u ? 0x28 : 2;
    S[0x5AC / 4] = 1; S[0x5B0 / 4] = 2; S[0x304 / 4] = 4; S[0x500 / 4] = 7;
    if (!a_load(0x230084C0)) {
        EXT(0x0E073814, void (*)(u32, u32, u32))(0x1A5, 4, 0);
        EXT(0x0E07D89A, void (*)(u32, u32))(0x230084C0, 1);
    }
    EXT(0x0E0737D0, void (*)(u32))(0x1A5);
    R8(0x2300AAC8) = 1;
    EXT(0x0E07D89A, void (*)(u32, u32))(0x230084CC, 1);
    return 1;
}

/* ---- 0x23001208: stock's GPIO edge handler for a button (RAM code): the record at r0 ([0] its type, [1] port, [2] pin, [6] the button). The
   pin's SENSE before the edge (its PIN_CNF through stock's port table 0x0E085B8C), then SENSE flipped for the next edge (ports 0 / 1 / 2 / 6 /
   7 / 9). Type 3: the button's mirrored state from the link words (0x230083E0 set: 0x230083D4[0x230083DC] != 0, then 0x230083E0 cleared). A held
   button state (+0xA) ends it. SENSE low (pressed): with 0x230036B8 clear and the key record (0x2300AA21 + 7 * 0x2300AE77 + 16 * button) asking
   for it, and the radio in state 1 (0x23003748), the one-shot button byte 0x23003344(the mask | 1 << (record [4] - 1)); then btn_edge(button, 0).
   SENSE high: btn_edge(button, 1). A port above 9 traps, as stock (its table has 10 entries). */
__attribute__((used)) void btn_sense(const volatile u8 *rec)
{
    u32 port = rec[1], pin = rec[2];
    if (port > 9)
        __builtin_trap();
    u32 base = ((const volatile u32 *)RODATA(0x0E085B8C))[port];
    u32 sense = R32(base + 4 * (pin + 0x20)) >> 16 & 3;
    static const u8 FLIP[10] = { 1, 1, 1, 0, 0, 0, 1, 1, 0, 1 };
    if (FLIP[port]) {
        volatile u32 *cnf = (volatile u32 *)(uintptr_t)(base + 4 * pin + 0x80);
        *cnf ^= 0x10000;
    }
    u32 (*aget)(u32) = EXT(0x230036D8, u32 (*)(u32));
    volatile u8 *st0 = (volatile u8 *)0x2300A977;
    if (rec[0] == 3 && aget(0x230083E0)) {
        u32 x = aget(0x230083DC);
        st0[12 * rec[6] + 0xA] = R32(0x230083D4 + 4 * x) != 0;
        EXT(0x23003738, void (*)(u32, u32))(0x230083E0, 0);
    }
    u32 b = rec[6];
    if (st0[12 * b + 0xA])
        return;
    void (*edge)(u32, u32) = EXT(0x23000E10, void (*)(u32, u32));
    if (sense == 3) {
        if (!EXT(0x230036B8, u32 (*)(void))()) {
            const volatile u8 *kr = (const volatile u8 *)0x2300AA21 + 7 * R8(0x2300AE77) + 16 * rec[6];
            if (kr[2] == 1 && EXT(0x23003748, u32 (*)(void))() == 1) {
                const volatile u8 *kr2 = (const volatile u8 *)0x2300AA21 + 7 * R8(0x2300AE77) + 16 * rec[6];
                u32 sh = (u32)(kr2[4] - 1) & 0xFF, m = sh < 32 ? 1u << sh : 0;
                EXT(0x23003344, void (*)(u32))((u8)(aget(0x23009C70) | (u32)(s32)(s8)m));
            }
        }
        edge(rec[6], 0);
    } else if (sense == 2) {
        edge(rec[6], 1);
    }
}

/* ---- 0x23001348: the port interrupt's pin dispatch (RAM code): the pin key (port << 8 | pin, at a record's +3) to the records that use it.
   The two two-pin records (0x230083BC with 0x230083B4, 0x230083B8 with 0x230083B0): the two-pin sampler 0x23001058 when the link mode
   (0x2300836C) is 1, or 3 with their mirror flag (0x230083C8 / 0x230083C4) not 1; otherwise the dispatch ends. The mirrored records
   (0x23008394 with 0x2300838C, 0x23008390 with 0x23008388): btn_rise only in mode 3 with the flag, else the dispatch ends. The single-pin
   records 0x23008384, 0x2300837C, 0x23008378 (not checked for null, as stock): btn_sense. Stock reads the mode a second time in the fallbacks. */
#define GD_KEY(p) ((u32)((const volatile u8 *)(uintptr_t)(p))[3] | (u32)((const volatile u8 *)(uintptr_t)(p))[4] << 8)
__attribute__((used)) void gpio_dispatch(u32 key)
{
    u32 (*aget)(u32) = EXT(0x230036D8, u32 (*)(u32));
    void (*two)(u32, u32) = EXT(0x23001058, void (*)(u32, u32)), (*rise)(u32, u32) = EXT(0x23001130, void (*)(u32, u32));
    static const u32 TP[2] = { 0x230083BC, 0x230083B8 }, TA[2] = { 0x230083B4, 0x230083B0 }, TF[2] = { 0x230083C8, 0x230083C4 };
    for (u32 k = 0; k < 2; k++) {
        u32 r = R32(TP[k]);
        if (!r || GD_KEY(r) != key) continue;
        if (aget(0x2300836C) != 1 && (aget(0x2300836C) != 3 || aget(TF[k]) == 1)) return;
        two(R32(TA[k]), R32(TP[k]));
    }
    static const u32 MP[2] = { 0x23008394, 0x23008390 }, MA[2] = { 0x2300838C, 0x23008388 };
    for (u32 k = 0; k < 2; k++) {
        u32 r = R32(MP[k]);
        if (!r || GD_KEY(r) != key) continue;
        if (aget(0x2300836C) != 3 || aget(TF[k]) != 1) return;
        rise(R32(MA[k]), R32(MP[k]));
    }
    void (*sense)(u32) = EXT(0x23001208, void (*)(u32));
    if (GD_KEY(R32(0x23008384)) == key) sense(R32(0x23008384));
    if (GD_KEY(R32(0x2300837C)) == key) sense(R32(0x2300837C));
    if (GD_KEY(R32(0x23008378)) == key) sense(R32(0x23008378));
}

#if SLOT_TPU > 1
static void rd_period(u32 us)                              /* stock 0x0E06C240 in the read timer's ticks (--slot16: 16 MHz, prescaler 0, src/mouse_build.py): CC0 the period,
                                                              0x2300AACB the reads per ms. 125 us at 8 kHz, not stock's 115 (2026-12-04): on the radio the phase lock
                                                              sets every read's period anyway; on the cable nothing does, and 115 us reads (8696/s) against 8000
                                                              polls/s put two reads in one report 696 times a second (4.6 % of the wired 8 kHz reports, the wired
                                                              jank; plan/25's unexplained 696 Hz) */
{
    if (!us) return;
    volatile u32 *t = (volatile u32 *)0x5F9A2000;
    t[0xC / 4] = 1;
    t[0x540 / 4] = SU(us);
    R8(0x2300AACB) = (u8)(us == 0x7D ? 8 : 1000 / us);
}
#define RD_PERIOD(us) rd_period(us)
#else
#define RD_PERIOD(us) EXT(0x0E06C240, void (*)(u32))(us)
#endif
/* ---- 0x0E06E920: the report-rate apply (a work item, its pointer at 0x0E06E3D4): the active profile's rate code (+0x53) to 0x2300AE89
   (wired: 0x0E07D74C(4) first; radio mode 1 (0x2300AE83): the link's rate 0x0E07254C(code)); both then status 8. The driver's rate hook
   (0x23009D28 + 0x38). Then by the code: up to 0x10 the read divider 0x2300AE8A = the code (0x10 -> 1), the read period 0x0E06C240(1000 us),
   0x0E07D74C(1); 0x20: divider 1, 500 us, (2); 0x40 / 0x80: divider 1, 250 / 125 us, (3); another code: nothing more. Last the sensor's mode
   through the driver (+8 now, +0xC set): 5 when profile + 0x5B asks (unless it is 5 already), else 2 (codes up to 0x10) or 4. */
__attribute__((used)) void rate_apply(void)
{
    void (*sig)(u32) = EXT(0x0E07D74C, void (*)(u32));
    volatile u8 *pr = PA_PR();
    if (R8(0x2300AE84)) {
        sig(4);
        R8(0x2300AE89) = PA_PR()[0x53];
        EXT(0x0E06E608, void (*)(u32))(8);
    } else if (R8(0x2300AE83) == 1) {
        u32 code = pr[0x53];
        R8(0x2300AE89) = (u8)code;
        EXT(0x0E07254C, void (*)(u32))(code);
        EXT(0x0E06E608, void (*)(u32))(8);
    }
    u32 q = R32(0x23009D28), f;
    if (q && (f = R32(q + 0x38))) ((void (*)(u32))(uintptr_t)f)(R8(0x2300AE89));
    u32 c = R8(0x2300AE89), slow;
    if (c <= 0x10) {
        R8(0x2300AE8A) = (u8)(c == 0x10 ? 1 : c);
        RD_PERIOD(1000);
        sig(1);
        slow = 1;
    } else if (c == 0x20 || c == 0x40 || c == 0x80) {
        R8(0x2300AE8A) = 1;
        RD_PERIOD(c == 0x20 ? 500 : c == 0x40 ? 250 : 125);
        sig(c == 0x20 ? 2 : 3);
        slow = 0;
    } else {
        return;
    }
    q = R32(0x23009D28);
    if (PA_PR()[0x5B]) {
        if (!q || !R32(q + 0xC)) return;
        if (((u32 (*)(void))(uintptr_t)R32(q + 8))() == 5) return;
        ((void (*)(u32))(uintptr_t)R32(R32(0x23009D28) + 0xC))(5);
    } else {
        if (!q || !(f = R32(q + 0xC))) return;
        ((void (*)(u32))(uintptr_t)f)(slow ? 2 : 4);
    }
}

/* ---- 0x0E06834C: the battery thread. Off when 0x0E0681A0 says so; else the ADC's timer (0x23005A18, 0x16E36 ticks once), then a loop:
   the charger's state (0x0E068144 = 0: on the charger -> 0x2300473B; a change restarts the 0xFF run counter 0x2300A970, a settled one sets
   0x2300AE81 and starts the level over at 100 %), the next of 16 ADC samples (0x23003AA8 + 8 = the slot in 0x2300A8FE) while 0x2300A972 is
   0 (or 2: slot 15), the ADC's semaphore (0x23005BC4); 16 samples: the first level (0x0E0682C0 -> 0x2300473C, 0x2300AE82); state 3: the
   update (0x0E0681F8 -> 0x2300AE82) and its effects: the level kept / taken, 0x23004520 = the level on 0..255 (0xFF when full), the low
   flags 0x2300AE7D..AE7F (0x0E06B9C0 at 0 %), status 3 when 0x2300A974 asks. Then 1 s (state set) or 50 ms (0x61B ticks) asleep. */
#define BT_CHG() (EXT(0x0E068144, u32 (*)(void))() == 0)
__attribute__((used)) void batt_thread(void)
{
    if (EXT(0x0E0681A0, u32 (*)(void))())
        return;
    EXT(0x0E0831B4, void (*)(u32))(0x23005A18);
    EXT(0x0E07C580, void (*)(u32, unsigned long long, unsigned long long))(0x23005A18, 0x16E36, 0);
    R8(0x2300A973) = 0;
    for (;;) {
        u32 was = R8(0x2300473B), x = BT_CHG();
        if (x != was) {
            R8(0x2300473B) = (u8)BT_CHG();
            R8(0x2300A970) = 0;
        } else {
            u32 t = R8(0x2300A970);
            R8(0x2300A970) = 0;
            if (t != 0xFF && R8(0x2300AE81) != x) {
                R8(0x2300AE81) = (u8)x;
                R8(0x2300473C) = 100; R8(0x2300AE82) = 100;
                R8(0x2300AE80) = 0; R8(0x2300AE7F) = 0;
                R8(0x2300A971) = 0;
            }
        }
        u32 s = R8(0x2300A972), go = 0;
        if (!s) go = R8(0x2300A973) <= 0xF;
        else if (s == 2) { R8(0x2300A973) = 0xF; go = 1; }
        if (go) {
            R32(0x23003AA8 + 8) = 0x2300A8FE + 2 * R8(0x2300A973);
            EXT(0x0E06818C, void (*)(void))();
        }
        EXT(0x0E07B3D8, u32 (*)(u32, unsigned long long))(0x23005BC4, ~0ull);
        if (!R8(0x2300A972) && R8(0x2300A973) > 0xF)
            R8(0x2300A972) = 1;
        s = R8(0x2300A972);
        if (s == 1) {
            EXT(0x0E0682C0, void (*)(u32, u32, u32, u32))(0x2300A8FE, 0x2300473C, 0x23008310, 0x2300A8FC);
            R8(0x2300AE82) = R8(0x2300473C);
            R8(0x2300A972) = 2;
            EXT(0x0E07BEE0, s32 (*)(unsigned long long))(0x7A12);
            continue;
        }
        if (s == 3) {
            u32 sb = R8(0x2300AE81), flag;
            EXT(0x0E0681F8, void (*)(u32, u32, u32, u32))(0x2300A8FE, 0x2300AE82, 0x23008310, sb);
            R8(0x2300A972) = 2;
            u32 nw = R8(0x2300AE82), old = R8(0x2300473C);
            if (old == nw) {
                flag = 0;
                if (old > 0x63) { R8(0x23004520) = 0xFF; if (sb) goto settle; goto low_off; }
                goto scale;
            }
            if (!sb) {
                R8(0x2300473C) = (u8)nw;
                flag = 1;
                if (nw > 0x63) { R8(0x23004520) = 0xFF; goto low_off; }
                goto scale;
            }
            if (nw == 100 || R8(0x2300A971)) {                  /* charging and full (or full once): held at 100 % */
                if (nw == 100) R8(0x2300A971) = 1;
                R8(0x2300473C) = 100; R8(0x23004520) = 0xFF;
                flag = 1;
                goto settle;
            }
            R8(0x2300473C) = (u8)nw;
            flag = 1;
            if (nw <= 0x63) goto scale;
            R8(0x23004520) = 0xFF;
            if (R8(0x2300AE80) != R8(0x2300AE7F)) R8(0x2300AE80) = R8(0x2300AE7F);
            goto report;
        low_off:
            if (!R8(0x2300473D)) { R8(0x2300AE7E) = 0; R8(0x2300AE7F) = 0; R8(0x2300AE7D) = 0; }
            goto settle;
        scale:
            R8(0x23004520) = (u8)((nw >> 1) + (nw << 1) + (nw >> 4));   /* (the level on 0..255) */
            if (sb || R8(0x2300473D)) goto settle;
            if (nw == 0) { R8(0x2300AE7D) = 0; R8(0x2300AE7E) = 1; R8(0x2300AE7F) = 1; EXT(0x0E06B9C0, void (*)(void))(); }
            else if (nw == 1) { R8(0x2300AE7D) = 1; R8(0x2300AE7F) = 1; }
            else if (nw - 2 > 0xD) { R8(0x2300AE7E) = 0; R8(0x2300AE7F) = 0; R8(0x2300AE7D) = 0; }
            else { R8(0x2300AE7F) = 1; R8(0x2300AE7D) = 0; }
        settle:
            {
                u32 f7 = R8(0x2300AE7F);
                if (R8(0x2300AE80) == f7) { if (!flag) goto done; }
                else R8(0x2300AE80) = (u8)f7;
            }
        report:
            if (R8(0x2300A974) == 1) {
                EXT(0x0E06E608, void (*)(u32))(3);
                R8(0x2300AACE) = 1;
                R16(0x2300A940) = 0;
            }
        }
    done:
        EXT(0x0E07BEE0, s32 (*)(unsigned long long))(R8(0x2300A972) ? 0x7A12 : 0x61B);
    }
}

/* ---- 0x0E069B04: the buttons' init (from the vendor's main, at start-up, under the lock): the mode (0x2300836C: 3 above sensor mode 2, else
   stock's table at 0x0E0864D9) and its flag 0x23008368, the 7 button state records at 0x2300A977 cleared (12 bytes: [0] 1, [9] 1, [10] 0),
   0x0E069798, the lift-off thread (0x23006B70: stack 0x23010940, 1 KB, priority 5, named, started), the 10 bindings' (0x2300452D, 7 bytes)
   pointer pairs with the timer 0x23003B44 (each armed with its byte 5 unless 0xFF), each binding's code from stock's table 0x0E085890
   (16-byte rows: [0x6D] the key, [0x6C] the code; | 0x80 when byte 6 was 0xFE), the profile's two flags, 0x230083E0 clear, 0x0E06A93C.
   Stock's atomic_set keeps r1 (its caller compares the value after the call). */
__attribute__((used)) void btn_init(void)
{
    void (*aset)(u32, u32) = EXT(0x0E07D73E, void (*)(u32, u32));
    u32 key = irq_lock(), t = R8(0x23006799), v;
    if (t > 2) { aset(0x2300836C, 3); v = 3; }
    else { v = RODATA(0x0E0864D9)[t]; aset(0x2300836C, v); }
    aset(0x23008368, v == 2);
    copy_set((volatile u8 *)0x2300A977, 0x54);
    for (u32 k = 0; k < 7; k++) {
        volatile u8 *r = (volatile u8 *)0x2300A977 + 12 * k;
        r[9] = 1; r[10] = 0; r[0] = 1;
    }
    EXT(0x0E069798, void (*)(void))();
    EXT(0x0E07B870, u32 (*)(u32, u32, u32, u32, u32, u32, u32, u32, u32, unsigned long long))(0x23006B70, 0x23010940, 0x400,
        (u32)(uintptr_t)EXT(0x0E068A00, void (*)(void)), 0, 0, 0, 5, 0, 0);   /* (the lift-off thread: our C's, wherever it is) */
    EXT(0x0E082E58, void (*)(u32, const volatile u8 *))(0x23006B70, RODATA(0x0E0864C3));
    EXT(0x0E07BF3C, void (*)(u32))(0x23006B70);
    static const u32 PA[10] = { 0x230083BC, 0x230083B8, 0x230083AC, 0x230083A8, 0x2300839C, 0x23008394, 0x23008390, 0x23008384, 0x2300837C, 0x23008378 },   /* (whole RAM */
                     PB[10] = { 0x230083B4, 0x230083B0, 0x230083A4, 0x230083A0, 0x23008398, 0x2300838C, 0x23008388, 0x23008380, 0x23008374, 0x23008370 };  /*  addresses: moved) */
    for (u32 k = 0; k < 10; k++) {
        if (k == 5) aset(0x23008368, EXT(0x0E07D6E2, u32 (*)(u32))(0x2300836C) == 2);
        u32 rec = 0x2300452D + 7 * k;
        R32(PA[k]) = rec; R32(PB[k]) = 0x23003B44;
        if (R8(rec + 5) != 0xFF) EXT(0x0E078B30, void (*)(u32, u32))(0x23003B44, rec + 5);
    }
    for (u32 k = 0; k < 12; k++) {
        volatile u8 *rec = (volatile u8 *)0x2300452D + 7 * k;
        u32 b = rec[0];
        if (!b) continue;
        for (u32 j = 0; j < 7; j++) {
            const volatile u8 *row = RODATA(0x0E085890) + 16 * j;
            if (row[0x6D] != b) continue;
            u32 c = row[0x6C];
            if (rec[6] == 0xFE) c |= 0x80;
            rec[6] = (u8)c;
            break;
        }
    }
    volatile u8 *P = (volatile u8 *)0x230064F0;
    aset(0x230083C8, P[0xD6 * P[4] + 0x12] != 0);
    aset(0x230083C4, P[0xD6 * P[4] + 0x13] != 0);
    aset(0x230083E0, 0);
    EXT(0x0E06A93C, void (*)(void))();
    irq_unlock(key);
}

/* ---- 0x0E06C348: the packet send to the sensor link's transport (0x0E06CF08, 16-byte frames: [0] type (| 0x80 on the last), [2..13] data,
   [14] its length + 2). op 6 / 7 / 9: 8-byte chunks, types 5 / 4 / 6; op 8 / 10: 12-byte chunks, types 1 / 7. op 2: the channel byte
   0x2300AACF set, then (with 0x0E06D06C(1)) a type-3 frame of it. op 3: a type-3 frame with 7 bytes of the data; when the transport refuses,
   into the frame queue at 0x23008560 (as stock's ring: full +0x280, empty +0x281, head +0x282, tail +0x283, capacity +0x284, 25-byte slots
   at +0x28C), or, the queue not empty and its newest frame a motion one (low 6 bits 3), added into it (x, y saturated). 1 sent / queued. */
#define SP_SEND(t, b) EXT(0x0E06CF08, u32 (*)(u32, volatile u8 *, u32))((t), (b), 16)
__attribute__((used)) u32 pkt_send(u32 op, const volatile u8 *src, u32 len)
{
    volatile u8 buf[16] __attribute__((aligned(4)));
    u32 ch, ty;
    switch (op) {
    case 2:
        R8(0x2300AACF) = src[0];
        if (!EXT(0x0E06D06C, u32 (*)(u32))(1))
            return 1;
        copy_set(buf + 1, 15);
        buf[0] = 3; buf[2] = R8(0x2300AACF); buf[14] = 10;
        return SP_SEND(1, buf);
    case 3: {
        copy_set(buf + 1, 15);
        buf[0] = 3;
        *(volatile u32 *)(buf + 3) = *(const volatile u32 *)(src + 1);      /* (unaligned words, as stock) */
        *(volatile u16 *)(buf + 7) = *(const volatile u16 *)(src + 5);
        buf[9] = src[7];
        buf[2] = R8(0x2300AACF); buf[14] = 10;
        if (SP_SEND(1, buf))
            return 1;
        volatile u8 *Q = (volatile u8 *)0x23008560;
        u32 key = irq_lock(), h = Q[0x282];
        if (Q[0x281]) {
            volatile u8 *sl = Q + 0x28C + 0x19 * h;
            for (u32 k = 0; k < 16; k += 4) *(volatile u32 *)(sl + 2 + k) = *(volatile u32 *)(buf + k);
            sl[0] = 0x10;
            h = (u8)(h + 1);
            if (Q[0x284] <= h) h = 0;
            Q[0x282] = (u8)h;
            if (Q[0x283] == h) Q[0x280] = 1;
            Q[0x281] = 0;
            irq_unlock(key);
            return 1;
        }
        if (!h) h = Q[0x284];
        volatile u8 *f = Q + 0x28E + 0x19 * (u8)(h - 1);
        if ((f[0] & 0x3F) != 3) { irq_unlock(key); return 0; }
        volatile s16 *fy = (volatile s16 *)(f + 6), *fx = (volatile s16 *)(f + 4);
        s32 y = *fy + *(volatile s16 *)(buf + 6), x = *fx + *(volatile s16 *)(buf + 4);
        y = y < -0x8000 ? -0x8000 : y > 0x7FFF ? 0x7FFF : y;
        x = x < -0x8000 ? -0x8000 : x > 0x7FFF ? 0x7FFF : x;
        *fy = (s16)y; *fx = (s16)x;
        f[2] = R8(0x2300AACF);
        irq_unlock(key);
        return 1;
    }
    case 6: ch = 8; ty = 5; break;
    case 7: ch = 8; ty = 4; break;
    case 8: ch = 12; ty = 1; break;
    case 9: ch = 8; ty = 6; break;
    case 10: ch = 12; ty = 7; break;
    default: return 0;
    }
    u32 n = (u16)((len + ch - 1) / ch - 1), i = 0, rem = len;
    for (;;) {
        copy_set(buf + 1, 15);
        u32 k;
        if (n != (u16)i) { buf[0] = (u8)ty; k = ch; }
        else { k = rem; buf[0] = (u8)(ty | 0x80); }
        copy_cold(buf + 2, src, k);
        buf[14] = (u8)(k + 2);
        if (!SP_SEND(5, buf))
            return 0;
        i++;
        rem = (u16)(rem - k);
        src += k;
        if (n < (u16)i)
            return 1;
    }
}

static inline __attribute__((always_inline)) void radio_trims(void)   /* the radio's trims from FICR (each word not erased) and its tuning words (rf_test, radio_init) */
{
    volatile u32 *R = (volatile u32 *)0x5302C000;
    const volatile u32 *F = (const volatile u32 *)0x0FFFE000;
    R[0x7E4 / 4] = (R[0x7E4 / 4] & ~0xFF0000u & ~0xF000u) | 0x12C000u;
    static const u16 TO[10] = { 0x734, 0x738, 0x73C, 0x740, 0x74C, 0x7D8, 0x840, 0x844, 0x848, 0x84C };
    for (u32 k = 0; k < 10; k++)
        if (F[0x458 / 4 + k] + 1u) R[TO[k] / 4] = F[0x458 / 4 + k];
    if (R[0x8A0 / 4] == 0x80000000u || R[0x8A0 / 4] == 0x58120Eu)
        R[0x8A0 / 4] = 0x58090E;
    R[0x8A4 / 4] = 0xF8AA5F; R[0x7AC / 4] = 0x8672827Au; R[0x7B0 / 4] = 0x7E768672u; R[0x7B4 / 4] = 0x0406007Eu;
}
/* ---- 0x0E071EA4: the radio's set-up at a link start (link_start): its interrupt (44) off, the radio's registers (MODE 9, the ramp,
   the base / prefix words (+0x18 of the link ops: the address), the packet layout from the mode, CRC 16 (0x11021, 0xFFFF), the events cleared
   with their read-backs, INTEN 0x8C), the interrupt's priority 1 and on, 0x0E071DD0, then the trims and tuning words as rf_test's. The
   accesses in stock's order (the comparison checks the order). */
__attribute__((used)) void radio_init(void)
{
    volatile u32 *R = (volatile u32 *)0x5302C000;
    EXT(0x0E0737EC, void (*)(u32))(0x2C);
    R[0x10 / 4] = 1; R[0x710 / 4] = 0x18; R[0x500 / 4] = 9; R[0x704 / 4] = 1;
    R[0xE34 / 4] = 0x23C343E7u; R[0xE38 / 4] = 0x13E363A3u; R[0xE2C / 4] = 0xB2B4B6B8u;
    R[0xE30 / 4] = R32(0x23009E20 + 0x18);
    R8(0x2300B207) = 2;
    R[0xE3C / 4] = 2; R[0xE40 / 4] = 4; R[0xED0 / 4] = 0;
    u32 m = R[0x500 / 4] & 0xF;
    R[0xE20 / 4] = (((u32)((s32)~0x610 >> m) & 1) ^ 1) << 24 | 6;
    R[0xE28 / 4] = 0x1040040; R[0xE4C / 4] = 0xFFFF; R[0xE44 / 4] = 2; R[0xE48 / 4] = 0x11021;
    R[0x200 / 4] = 0; (void)R[0x200 / 4];
    R[0x208 / 4] = 0; (void)R[0x208 / 4];
    R[0x204 / 4] = 0; (void)R[0x204 / 4];
    R[0x21C / 4] = 0; (void)R[0x21C / 4];
    R[0x220 / 4] = 0; (void)R[0x220 / 4];
    R[0x488 / 4] = 0x8C;
    EXT(0x0E073814, void (*)(u32, u32, u32))(0x2C, 1, 1);
    EXT(0x0E0737D0, void (*)(u32))(0x2C);
    EXT(0x0E071DD0, void (*)(void))();
    radio_trims();
}

/* ---- 0x0E0702C4: the radio test thread (the factory's RF test): the radio's trims from FICR (each word not erased: 0x0FFFE458.. -> RADIO
   +0x734..), the fixed tuning words, the test's init (0x0E071B28), then per command from its queue (0x23005CB4; [5] the mode, [6] channel,
   [7] power, [8], [9], [11], [12] the pattern) the test block at 0x23009CBC (20 bytes) for the test's start (0x0E07194C), a running test
   stopped first (0x2300AE66, 0x0E071ADC). Mode 2 without [9] and [11] starts it twice, as stock. */
#define RT_CH(x) EXT(0x0E0702B4, u32 (*)(u32))(x)
#define RT_PW(x) EXT(0x0E07D8F2, u32 (*)(u32))(x)
#define RT_GO(p) EXT(0x0E07194C, void (*)(volatile u8 *))(p)
static inline __attribute__((always_inline)) void rt_pat(volatile u8 *d, u32 v)
{
    if (v == 1) *d = 2;
    else if (v == 2) *d = 1;
    else if (v == 0xFF) *d = 0xFF;
}
__attribute__((used, noreturn)) void rf_test(void)
{
    radio_trims();
    volatile u8 *P = (volatile u8 *)0x23009CBC;
    EXT(0x0E071B28, void (*)(volatile u8 *))(P);
    for (;;) {
        const volatile u8 *m = EXT(0x0E07B30C, const volatile u8 *(*)(u32, unsigned long long))(0x23005CB4, ~0ull);   /* (k_fifo_get, K_FOREVER) */
        u32 t = m[5];
        if (R8(0x2300AE66)) { EXT(0x0E071ADC, void (*)(void))(); R8(0x2300AE66) = 0; }
        if (t > 4) continue;
        EXT(0x0E084CF2, void (*)(volatile u8 *, u32, u32))(P, 0, 0x14);
        switch (t) {
        case 0:
            P[1] = (u8)RT_CH(m[6]); P[4] = (u8)RT_PW(m[7]); P[5] = m[8];
            break;
        case 1:
            P[1] = (u8)RT_CH(m[6]); P[5] = m[8]; P[6] = m[9]; R32(0x23009CC4) = 10;
            P[4] = (u8)RT_PW(m[7]); P[0] = 3;
            break;
        case 2: {
            u32 ch = m[6], v8 = m[8], pat = m[12], v9 = m[9];
            if (!v9) {
                u32 pw = RT_PW(m[7]);
                P[1] = (u8)RT_CH(ch);
                u32 v11 = m[11];
                P[4] = (u8)pw; P[6] = (u8)v8;
                rt_pat(P + 5, pat);
                if (!v11) { P[0] = 1; RT_GO(P); R8(0x2300AE66) = 1; }
                else { R32(0x23009CC4) = v11; P[0] = 5; }
            } else {
                P[1] = (u8)RT_CH(ch); P[7] = (u8)v9; P[6] = (u8)v8;
                P[4] = (u8)RT_PW(m[7]);
                rt_pat(P + 5, pat);
                P[0] = 6;
            }
            break;
        }
        case 3: {
            P[0] = 2; P[1] = (u8)RT_CH(m[6]); P[5] = m[8];
            u32 v = m[12];
            if (v == 1) P[4] = 2;
            else if (v == 2) P[4] = 1;
            else if (v == 0xFF) P[4] = 0xFF;
            break;
        }
        default:
            P[0] = 4; P[1] = (u8)RT_CH(m[6]);
            *(volatile u16 *)(P + 4) = *(const volatile u16 *)(m + 8);
            R32(0x23009CC4) = 10;
            break;
        }
        RT_GO(P);
        R8(0x2300AE66) = 1;
    }
}

/* ---- 0x0E06B104: the LED effect thread ("LED effect process Thread"): with the LED driver up (0x0E06B654), a 32-tick loop; when the effect
   is on (0x2300AAC5): the profile's effect (0x0E06AFBC with the profile's byte 0x1B), the 3000-tick wake hold (0x2300AABD / 0x2300A936), then the
   colour at 0x2300AAB7 (r, g, b): the override colour (0x2300AABE: from 0x2300AAB0) or the state's colour: charging (0x23004581: pin P?.3 high,
   the 3000-tick blink count 0x2300AAC2), low battery (0x2300473D: breathing from 0x2300849C, or solid green), pairing blink (0x2300AE80), the link
   modes 1 / 2 / 3 (0x2300AAAA, from the link up 0x0E06E448) with their counters; every 40th pass (0x2300AAC4) the colour of slot 0x2300AA9F
   goes to the driver (green at 80 %, 0x0E06B5D8). The first update waits for slot <= 1. The flags read at 0x23008484.. +9 lead to the same place:
   left out. Stock's GPIO helpers keep r1: not relied on here. */
#define LD_LINK() EXT(0x0E06E448, u32 (*)(void))()
__attribute__((used)) void led_thread(void)
{
    if (!EXT(0x0E06B654, u32 (*)(void))())
        return;
    EXT(0x0E06B0CC, void (*)(void))();
    volatile u8 *C = (volatile u8 *)0x2300AAB7;
    u32 first = 0;
    for (;;) {
        u32 en = R8(0x2300AAC5);
        if (!en) goto sleep;
        EXT(0x0E06AFBC, void (*)(u32, u32, u32))(0x230064F0 + 0xD6 * R8(0x230064F4) + 0x1B, 0, 0);
        if (R8(0x2300AABD)) {
            if (!R8(0x230064F0 + 0xD6 * R8(0x230064F4) + 0x1B)) R8(0x2300AABD) = 0;
            else { u32 c = (u16)(R16(0x2300A936) + 1); R16(0x2300A936) = (u16)c; if (c > 0xBB7) R8(0x2300AABD) = 0; }
        }
        if (R8(0x2300AABE)) {
            C[0] = R8(0x2300AAB0); C[1] = R8(0x2300AAB1); C[2] = R8(0x2300AAB2);
            goto sleep;
        }
        if (R8(0x23004581)) {
            u32 c = (u16)(R16(0x2300A93C) + 1);
            R16(0x2300A93C) = (u16)c;
            if (c > 0xBB7) { R16(0x2300A93C) = 0; R8(0x2300AAC2) = (u8)(R8(0x2300AAC2) + 1); }
            EXT(0x0E06AF00, void (*)(u32))(0x123);
            u32 pin = 0x123;
            volatile u32 *port = EXT(0x0E06AE48, volatile u32 *(*)(u32 *))(&pin);
            port[1] = 1u << pin;
            if (R8(0x2300AAC2)) {
                R8(0x23004581) = 0; R8(0x2300AAC1) = 0; R8(0x2300AAC2) = 0;
                EXT(0x0E07D7EA, void (*)(u32))(0x123);
            }
            goto state;
        }
        if (R8(0x2300473D)) {
            if (R8(0x2300AE81)) {
                EXT(0x0E06AE68, void (*)(void))();
                C[2] = 0;
                s32 v = (s32)((R32(0x2300849C) >> 8 & 0xFFFF) + 1) * 255 >> 8;
                v = (v + 1) * 255;
                C[0] = (u8)(v >> 8); C[1] = (u8)(v >> 8);
            } else {
                C[0] = 0; C[1] = 0xFF; C[2] = 0;
                EXT(0x0E06B098, void (*)(void))();
            }
        } else if (R8(0x2300AE80)) {
            u32 t = R8(0x2300AABF), c = (u16)(R16(0x2300A938) + 1);
            if (c > (R8(0x2300AE7D) ? 0x63u : 0x3E7u)) { R16(0x2300A938) = 0; R8(0x2300AABF) = (u8)(t ^ 1); }
            else R16(0x2300A938) = (u16)c;
            C[0] = (u8)(t - 1); C[1] = 0; C[2] = 0;
        }
        if (LD_LINK() == 1 && R8(0x2300AAAA) == 1) {
            u32 t = R8(0x2300AAC1), c = (u16)(R16(0x2300A93A) + 1);
            C[0] = 0; C[1] = (u8)-t; C[2] = 0;
            if (c > 0xA6) { R16(0x2300A93A) = 0; R8(0x2300AAC1) = (u8)(t ^ 1); }
            else R16(0x2300A93A) = (u16)c;
        } else if (LD_LINK() == 1 && R8(0x2300AAAA) == 2) {
            if (!R8(0x2300AAC3)) {
                u32 t = R8(0x2300AAC1), c = (u16)(R16(0x2300A93A) + 1);
                C[0] = 0; C[1] = (u8)-t; C[2] = 0;
                if (c >= 0x3E8) { R8(0x2300AAC1) = (u8)(t ^ 1); R16(0x2300A93A) = 0; R8(0x2300AAC0) = (u8)(R8(0x2300AAC0) + 1); }
                else R16(0x2300A93A) = (u16)c;
            }
        } else {
            if (LD_LINK() == 1 && R8(0x2300AAAA) == 3 && R16(0x2300450A)) {
                u32 c = R16(0x23004508);
                if (c) {
                    c = (u16)(c + 1);
                    C[0] = 0; C[1] = 0xFF; C[2] = 0;
                    R16(0x23004508) = c < 0x3E8 ? (u16)c : 0;
                } else {
                    C[0] = 0; C[1] = 0; C[2] = 0;
                    R16(0x2300450A) = 0; R16(0x23004508) = 1;
                }
            }
            goto state;
        }
        R16(0x2300450A) = 1; R16(0x23004508) = 1;
    state:
        if (!R8(0x2300AE84) && LD_LINK() == 1 && R8(0x2300AAAA) != 1)
            (void)EXT(0x0E084E98, u32 (*)(void))();
        {
            u32 n = (u8)(R8(0x2300AAC4) + 1);
            if (n <= 0x27) { R8(0x2300AAC4) = (u8)n; goto sleep; }
            R8(0x2300AAC4) = 0;
            u32 s = R8(0x2300AA9F);
            if (s <= 1 || first) {
                volatile u8 *src = C + 3 * s, *dst = (volatile u8 *)0x2300AABA + 3 * s;
                dst[0] = src[0];
                u32 g = src[1], b = src[2];
                dst[2] = (u8)b; dst[1] = (u8)(g * 80 / 100);
                EXT(0x0E06B5D8, void (*)(void))();
                first = en;
            }
            R8(0x2300AA9F) = 0;
        }
    sleep:
        EXT(0x0E07BEE0, s32 (*)(u32, u32))(0x20, 0);
    }
}
#endif

/* ---- the read chain: 0x0E06C0A8 (vector 418), 0x0E07CC84 (the driver's tick op), 0x0E06BF3C (burst start). The dispatcher 0x0E0709B4 is part of the
   interrupt here; with no driver up its own fallback (stock) runs. */
#ifdef MOD_SPIFAST                                         /* plan/39: the SPIM and its DMA buffers are in the global domain, ~1 us an access from this core. A motion burst
                                                              repeats the last one's TX buffer and DMA pointers: those writes are skipped while nothing else used the SPIM
                                                              (every other transfer goes through stock's 0x0E06BD78, the SPIM's off switch is 0x0E06BCD4, its set-up our
                                                              spi_init: each clears spi_fast, src/mouse_build.py wraps the two stock ones) */
static volatile u32 spi_fast;                              /* (reg | n << 8 | 1 << 16 of the burst whose set-up stands; 0: none) */
extern u32 orig_0e06bd78(u32, u32, u32, u32);
#ifdef MOD_SPILOG
__attribute__((used)) u32 spiw_xfer(u32 a, u32 b, u32 c, u32 d)
{
    HS_DISARM();                                           /* (plan/63: defensive; its callers disarmed before taking the bus) */
    spi_fast = 0;
    u32 r = orig_0e06bd78(a, b, c, d);
    if (SL_ON) {                                           /* (a = tx, b = its length, c = rx, d = its length: stock's blocking transfer) */
        const volatile u8 *tx = (const volatile u8 *)(uintptr_t)a, *rx = (const volatile u8 *)(uintptr_t)c;
        sl_put(3u << 28 | (b & 0xFu) << 24 | (u32)(a && b ? tx[0] : 0) << 16 | (u32)(a && b > 1 ? tx[1] : 0) << 8 | (u32)(c && d > 1 ? rx[1] : 0));
    }
    return r;
}
#else
__attribute__((used)) u32 spiw_xfer(u32 a, u32 b, u32 c, u32 d) { HS_DISARM(); spi_fast = 0; return orig_0e06bd78(a, b, c, d); }
#endif
extern u32 orig_0e06bcd4(void);
#ifdef MOD_HWSTART
__attribute__((used)) u32 spiw_off(void) { hs_disarm_wait(); spi_fast = 0; return orig_0e06bcd4(); }   /* (plan/63: the SPI off: never armed under it) */
#else
__attribute__((used)) u32 spiw_off(void) { spi_fast = 0; return orig_0e06bcd4(); }
#endif
#endif
#if defined(MOD_EARLYSPI) && !defined(MOD_SPIFAST)
#error "MOD_EARLYSPI needs MOD_SPIFAST (the motion burst's set-up left standing)"
#endif
#ifdef MOD_EARLYSPI
static volatile u8 es_started;                             /* (read_isr's early start, below: this read's burst is running; spi_burst only reports it) */
#endif
TRB(int, spi_burst)(u32 reg, u32 n)
{
#ifdef MOD_HWSTART
    if (hs_go && reg == 0x16 && n == 6) {                  /* (plan/63: this read's motion burst started by the read timer's compare (or by hs_check when the
                                                              arming came late): nothing to do) */
        hs_go = 0;
        return 1;
    }
#endif
#ifdef MOD_EARLYSPI
    if (es_started && reg == 0x16 && n == 6) {             /* (the read tick's motion burst, started at the read interrupt's first instructions: nothing to do) */
        es_started = 0;
        return 1;
    }
#endif
    TR(TR_STEP, 2);
    if (!R8(0x2300AAC8) || R8(0x2300AAC7) || !n || !SPI_TAKE()) {
#ifdef MOD_LATREC
        if (reg == 0x16) { lr_skip++; if (++lr_skip_run > lr_skip_runmax) lr_skip_runmax = lr_skip_run; }
#endif
        return 0;
    }
#ifdef MOD_LATREC
    if (reg == 0x16) lr_skip_run = 0;
#endif
    R32(0x5F938408) = 0x80;                                /* chip select (P2.07) down */
    TR(TR_STEP, 3);
    u32 k = irq_lock();
    R8(0x2300AAC7) = 1;
    R8(0x2300AAC6) = (u8)n;
#ifdef MOD_SPIFAST
    if (spi_fast == ((reg & 0x7F) | n << 8 | 1u << 16)) {  /* the same burst again, the set-up untouched: only the end event cleared and the start */
        volatile u32 *s = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
        TR(TR_STEP, 6);
        s[0x108 / 4] = 0;                                  /* (kept with MOD_RXFAST too: after spi_abort a stale END would fire at the start and decode old bytes) */
        s[0] = 1;
        irq_unlock(k);
        TR(TR_STEP, 4);
        return 1;
    }
#endif
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    if (n == 6 && !((uintptr_t)tx & 3)) {                   /* plan/39: the buffer is in the global domain's RAM (0x2FC0E800, the SPIM's DMA), each access ~1 us
                                                              from here: the motion burst's command and its six zeros as a word, a halfword and a byte, not 7 bytes */
        ((volatile u32 *)tx)[0] = reg & 0x7F;
        ((volatile u16 *)tx)[2] = 0;
        tx[6] = 0;
    } else {
        tx[0] = (u8)(reg & 0x7F);
        clear(tx + 1, n);
    }
    TR(TR_STEP, 5);
    volatile u32 *s = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
    u32 rx = R32(0x230084C4);
    s[0x73C / 4] = (u32)(uintptr_t)tx;
    s[0x740 / 4] = n + 1;
    s[0x704 / 4] = rx;
    s[0x708 / 4] = n + 1;
#ifdef MOD_SPIFAST
    spi_fast = (reg & 0x7F) | n << 8 | 1u << 16;
#endif
    TR(TR_STEP, 6);
    s[0x108 / 4] = 0;
    s[0] = 1;
    irq_unlock(k);
    TR(TR_STEP, 4);
    return 1;
}

#ifdef MOD_CLICK
extern u32 ck_poll(u32 reg, u32 n, u32 c, u32 d);
#endif
__attribute__((used)) void paw_tick(void)
{
    TR(TR_STEP, 1);
    if (!R8(0x2300BD2D) || a_load(0x2300A8F4) == 1 || R8(0x2300BD2C))
        return;
    if (R8(0x2300BD23) == 1 || (R8(0x2300BD22) & 0xF7) != 0xB7) {          /* the last burst looked wrong: four in a row restart the driver */
        u32 c = (u16)(R16(0x2300A964) + 1);
        if (c <= 3) {
            R16(0x2300A964) = (u16)c;
            return;
        }
        R16(0x2300A964) = 0;
        u32 f = R32(0x2300A860);
        if (f)
            ((void (*)(void))(uintptr_t)f)();
        R8(0x2300BD2C) = 1;
        a_set(0x2300A8F8, 0);
        EXT(0x0E07CC54, void (*)(void))();
        R8(0x2300BD2D) = 0;
        return;
    }
    a_set(0x2300A8F8, 1);
#ifdef MOD_CLICK                                           /* module click-core: the buttons at every read tick, then the burst */
    if (ck_poll(0x16, 6, 0, 0)) {
#else
    if (spi_burst(0x16, 6)) {
#endif
        R8(0x2300BD1F) = 0;
        return;
    }
    u32 c = (u8)(R8(0x2300BD1F) + 1);
    if (c <= 1) {
        R8(0x2300BD1F) = (u8)c;
        return;
    }
    R8(0x2300BD1F) = 0;                                    /* two refused starts in a row: abort */
    ((void (*)(void))(uintptr_t)R32(0x2300A864))();
    a_set(0x2300A8F8, 0);
}

#ifdef MOD_PHASELOCK
/* the phase lock (plan/27, chain sync's first step): the read timer (TIMER130, its CC0 the read period in us, cleared on its compare) held at a fixed phase to
   the radio slot (TIMER020: counts 0..CC3 = the slot, CC6 = this slot's frame build), so each read's motion reaches the queue before a frame build (PL_LEAD: the read's phase is CC6 - PL_LEAD; 50 = the measured
   p99 read-to-queue 45 us + 5, 2026-11-27).
   Each read, right after the compare (the counter just cleared): the slot timer's count is captured into its CC7 (free), the error to the target phase
   (CC6 - PL_LEAD) wrapped into the slot, and the next read period is the nominal one minus the error, clamped to PL_STEP. The nominal period is stock's
   (its set-period writes CC0): any CC0 we did not write is taken as the new nominal. While the radio is on and its slot timer runs, linked or idle (the read is in phase when motion starts). The period it holds is a
   whole number of slots near stock's nominal (stock's 8 kHz is 115 us: ~8.7 kHz reads drifting against the slots; locked: 125). */
#ifndef PL_LEAD
#define PL_LEAD 45
#endif
#ifndef PL_SERVO
#define PL_SERVO 0                                         /* (1: the first lock's per-read servo; 0: the anchor, below) */
#endif
#ifndef PL_JUMP
#define PL_JUMP 8                                          /* (us: off by more: corrected in one read) */
#endif
#ifndef PL_DB
#define PL_DB 2                                            /* (us: the dead band: no correction) */
#endif
#ifndef PL_STEP
#define PL_STEP 30                                         /* (us per read: the slot grid jumps when the link re-syncs, ~40 us seen; one read period changes, right after its clear) */
#endif
#ifndef PL_FRUN
#define PL_FRUN 128                                        /* (plan/50) reads in a row corrected the same way (2..8 us off) before the period trim moves a tick: longer than any
                                                              pull-in (PL_JUMP - PL_DB at one tick a read: 96 with --slot16), so only a real clock offset moves it */
#endif
#ifndef PL_FMAX
#define PL_FMAX 8                                          /* (ticks of trim, either way: 8 = 4000 ppm with --slot16's 1/16 us) */
#endif
static u32 pl_nom, pl_set;
__attribute__((used)) volatile u32 pl_lead_us;             /* (plan/57: the debug channel's 'G', a lead in us for a sweep without a reflash; 0 = the build's PL_LEAD) */
__attribute__((used)) volatile u8 pl_half;                 /* (plan/57: the debug channel's 'J': 1 = the 2..8 us zone corrected by half the error a read (an experiment, worse: off)) */
#ifdef MOD_RDLAT
__attribute__((used)) volatile u32 rl_p[66];               /* (plan/57: the lock's error per read, us: [0..63] = -32..31, [64] beyond, [65] unused; work/rdlat.py --pl) */
#endif
static int pl_trim, pl_run;                                /* (plan/50) the read period's trim against the slot clock (ticks), and the current run of same-way corrections */
/* plan/59 R4 (2026-12-11): the phase lock's step runs at the end of the SPI-end handler that finishes the read's burst (level 3, ~12..15 us after
   the compare that started the read, after the decode: nothing on the motion path waits for it), measuring this read's phase (captured at the
   read interrupt's start) and setting the next period at once. History: in read_isr it delayed the SPI end when the read interrupt ran long;
   in the read tail (level 4) it could run late and write CC0 behind the count (no compare, no read for minutes, 2026-12-10); applied at the
   next read's start it needed a predictor and still missed once when the read interrupt itself started 255 us late (2026-12-11). pl_write
   sets, then verifies: the compare clears the count, so a count already past the new value means this read chain started that late; the next
   read is then due now (CC0 just ahead of the count). The one place CC0 is written by the lock */
__attribute__((used)) volatile u32 pl_lateapply;           /* (writes that found the count already past: the next read made now) */
#ifdef MOD_HWREAD
static void hw_on(u32 p, u32 n, u32 lead);                 /* (plan/60: below, after read_isr) */
static inline __attribute__((always_inline)) u32 hw_since_read(u32 *ok);   /* (plan/60: the frame lock's edge time on the radio clock; below) */
static void hw_off(void);
extern volatile u32 hw_reads, hw_sup_n, hw_slow_n;
#ifndef HW_SUP
#define HW_SUP 2000u                                       /* (us: the supervisor's period) */
#endif
static u32 hw_sup_last;
__attribute__((used)) volatile u8 hw_src;                  /* (plan/60: 0 the read timer TIMER130 (the lock servoes it), 1 the radio clock (TIMER021 in hardware)) */
static u8 hw_run;                                          /* (reads in a row inside the lock's dead band: the handover's condition) */
#ifndef HW_RUN
#define HW_RUN 64
#endif
#endif
static inline __attribute__((always_inline)) void pl_write(volatile u32 *rt, u32 v)
{
    rt[0x540 / 4] = v;
    rt[0x44 / 4] = 1;                                      /* TASKS_CAPTURE[1] (CC1: the read chain's clock; the sampler's in a register command) */
    u32 now = rt[0x544 / 4];
    if (now + SU(2) >= v) { v = now + SU(4); rt[0x540 / 4] = v; pl_lateapply++; }
    pl_set = v;
}
static inline __attribute__((always_inline)) void pl_step(void)
{
    volatile u32 *rt = (volatile u32 *)0x5F9A2000, *st = (volatile u32 *)0x53028000;
    u32 cc = rt[0x540 / 4];
    if (cc != pl_set) {                                    /* (someone else set the period (a report-rate change): the new nominal, no correction running) */
        pl_nom = cc;
    }
    if (!R8(0x2300B20E) || !pl_nom || !(R32(0x53028000 + 0x54C))) {   /* (the radio on and its slot timer set up: idle or not, so a read is in phase when motion starts) */
        if (cc != pl_nom) pl_write(rt, pl_nom);        /* (the link went: the nominal period back) */
        pl_set = rt[0x540 / 4];
        pl_trim = pl_run = 0;
        return;
    }
    u32 ph = st[0x55C / 4]                                /* (captured at the read interrupt's entry: the read's own phase) */, p = st[0x54C / 4], fb = st[0x558 / 4];
    if (!p || ph >= p || fb >= p) { pl_set = cc; return; }

    u32 lead = pl_lead_us;
    int e = (int)ph - ((int)fb - (int)SU(lead ? lead : PL_LEAD));
    if (e > (int)p / 2) e -= (int)p;
    if (e <= -(int)p / 2) e += (int)p;
    int e_meas = e;                                        /* (this read's error, for the histogram and the trace) */
    (void)e_meas;
    TR(TR_PLOCK, (u32)(e_meas / SLOT_TPU + 128) & 0xFF);   /* (the trace in us) */
#ifdef MOD_RDLAT
    {
        int eu = e_meas / SLOT_TPU + 32;
        rl_p[eu >= 0 && eu < 64 ? eu : 64]++;
    }
#endif
#ifdef MOD_HWREAD
    if (hw_src)                                            /* (plan/60 state 1: the read is the radio clock's; the lock measures it (the histogram above), writes nothing) */
        return;
    {
        int a = e < 0 ? -e : e;
        hw_run = a <= (int)SU(PL_DB) ? (hw_run < 255 ? (u8)(hw_run + 1) : 255) : 0;
        u32 n = (pl_nom + p / 2) / p;                      /* (slots a read: 2 at 4 kHz on 125 us slots) */
        if (hw_run >= HW_RUN && n >= 1 && n <= 8) {        /* (locked: the hardware takes over the read's timing at the same phase) */
            hw_run = 0;
            hw_on(p, n, SU(lead ? lead : PL_LEAD));
            return;
        }
    }
#endif
#if PL_SERVO                                               /* (the first lock: the next period corrected by the whole error each read, up to PL_STEP) */
    if (e > SU(PL_STEP)) e = SU(PL_STEP);
    if (e < -SU(PL_STEP)) e = -SU(PL_STEP);
#else                                                      /* the anchor (plan/34, 2026-11-30): a period changed each read moves counts per report
                                                              (the servo felt like acceleration); now: off by more than PL_JUMP (a re-sync, the start):
                                                              corrected at once, in one read; by more than PL_DB (the clocks' slow drift): 1 us per read;
                                                              else none, the read period exactly the slot's */
    {
        int a = e < 0 ? -e : e;
        if (a <= SU(PL_DB)) e = 0;
        else if (a <= SU(PL_JUMP)) {
            if (!pl_half)
                e = e > 0 ? 1 : -1;                        /* (one tick a read: 1 us, or 62.5 ns with --slot16) */
            else
                e = e / 2 ? e / 2 : (e > 0 ? 1 : -1);      /* (plan/57, 2026-12-10, an experiment, off: half the error a read. The +3..+11 us excursions it was meant for
                                                              were the trace builds' (their points stretch the read path); in a normal build the old law holds
                                                              all but 1 read in 335k within 3 us, and halving chased the measurement's noise: |e| > 2 us 111 -> 1071 of
                                                              335k reads. pl_half: the debug channel's 'J', 1 = halved) */
        }
        else pl_run = 0;                                   /* (a jump: a re-sync, not drift; the run starts again) */
        /* (plan/50) the frequency term: one tick a read is the anchor's most, 500 ppm with --slot16; a read timer further off than that (seen on
           one boot in ~20, 2026-12-05: reads ~500 ppm slow, a sawtooth of jumps) never settles. Corrections all one way for PL_FRUN reads in a
           row (a few-ppm crystal offset never does that: one tick puts it back in the dead band) move a persistent trim a tick that way, up to
           PL_FMAX: the period then matches the slot clock and the phase rests in the dead band, with no per-read wobble. */
        if (a > SU(PL_JUMP)) {
            /* (the jump itself: no run) */
        } else if (e && (e > 0) == (pl_run > 0)) {
            pl_run += e > 0 ? 1 : -1;
            if ((pl_run < 0 ? -pl_run : pl_run) >= PL_FRUN) {
                pl_trim += e > 0 ? 1 : -1;
                if (pl_trim > PL_FMAX) pl_trim = PL_FMAX;
                if (pl_trim < -PL_FMAX) pl_trim = -PL_FMAX;
                pl_run = 0;
            }
        } else {
            pl_run = e > 0 ? 1 : e < 0 ? -1 : 0;
        }
        e += pl_trim;
    }
#endif
    u32 base = (pl_nom + p / 2) / p * p;                   /* (a whole number of slots: stock's 8 kHz period is 115 us, a read every 115 drifts against the 125 us
                                                              slot; from it the lock settled 10 us off. 125, 250, 500, 1000 at 8, 4, 2, 1 kHz) */
    if (base < p) base = p;
    u32 v = (u32)((int)base - e);                          /* (late: a shorter next period; early: a longer one) */
    pl_write(rt, v);
}
__attribute__((used)) void pl_capture(void) { R32(0x5302805C) = 1; }   /* TIMER020 TASKS_CAPTURE[7], first thing in a read interrupt */
__attribute__((used)) void pl_step_ext(void) { pl_step(); }   /* (for a read interrupt that is not ours: eager-wake's S-READ, fw/core/s_read.c) */
#endif
#ifdef MOD_RDLAT
/* ---- plan/56 irqscope v1 (measurement builds only, KO1_MOUSE_RDLAT=1): how late the read interrupt runs. The read timer (TIMER130, 0x5F9A2000)
   clears itself at COMPARE0, so its count captured at the interrupt's start is the time since the event: the interrupt's latency, whatever
   held it (a handler at the same or a higher level, the kernel's lock, the idle loop's power policy under BASEPRI). CC3 is free (onset builds
   use it: not together). rl_h[0..RL_BINS-1]: reads by latency in 1/4 us bins; [RL_BINS] beyond; [RL_BINS + 1] the longest (timer ticks);
   [RL_BINS + 2] the ticks per us. Counts only grow: the host reads them twice (the debug peek, by the ELF's address) and takes the difference. */
#define RL_BINS 128u
__attribute__((used)) volatile u32 rl_h[RL_BINS + 3];
static inline __attribute__((always_inline)) void rl_take(void)
{
    R32(0x5F9A204Cu) = 1;                                  /* TASKS_CAPTURE[3] */
    u32 t = R32(0x5F9A254Cu);                              /* CC[3] */
#ifdef MOD_SLOT16
    u32 b = t >> 2, tpu = 16;                              /* (16 MHz: 1/16 us ticks) */
#else
    u32 b = t * 4, tpu = 1;                                /* (1 MHz) */
#endif
    rl_h[b < RL_BINS ? b : RL_BINS]++;
    if (t > rl_h[RL_BINS + 1]) rl_h[RL_BINS + 1] = t;
    rl_h[RL_BINS + 2] = tpu;
}
#endif
#ifdef MOD_IDLEWFI
/* ---- plan/56 (a hot-path change, plan/55 T3: on by default after its A / B (plan/56), `ko1 install --no-idle-wfi` leaves it out): Zephyr's idle loop (0x0E07AFC8) runs the
   power policy (pm_system_suspend 0x0E072D64) with BASEPRI 0x60 raised, so the read chain (level 3..7) waits behind it on every idle entry. With
   stock's 1.024 ms tick pending the policy can never choose a state (residencies 5 ms / 200 ms, the image's table 0x0E085E30): its answer is
   always "none, WFI". While the radio is on or the cable is in, the call is skipped (0 = no state entered: the loop goes straight to WFI);
   otherwise (asleep, on battery) stock's policy runs as before, so the long-idle states keep saving power. */
__attribute__((used)) volatile u8 iw_off;                  /* (the debug channel's 'I' (fw/mouse/settings_cmd.c): 1 = stock's policy always, for A / B without a reflash; zeroed at boot: on) */
__attribute__((used)) u32 idle_pm(u32 ticks)
{
    if (!iw_off && (R8(0x2300B20E) || (R32(0x2302FF08u) & 1)))   /* (the radio on; USB present: fw/mouse/linkmode.c's last real post) */
        return 0;
    return EXT(0x0E072D64, u32 (*)(u32))(ticks);
}
/* The vendor radio's "keep the CPU awake" request (its config block's callbacks, filled by 0x0E071C9C: keep-on 0x0E06AC88, keep-off
   0x0E06ACB4) makes the priority-14 thread spin on a RAM flag, so the idle loop never runs. Kept by default (the user, 2026-12-10: one
   46 us SPI-end delay seen without it in 214 reads, one 28 us with it; H: in WFI the domain may let a clock or MRAM drop and wake slower
   now and then; until measured over many reads the spin stays). ka_nospin (the debug channel's 'K'; zeroed at boot: stock's spin) answers
   the request as granted without the spin, for A / B. */
__attribute__((used)) volatile u8 ka_nospin;
__attribute__((used)) u32 ka_on(void)
{
    if (ka_nospin)
        return 1;                                          /* (stock's answer when the keep-alive is on) */
    return EXT(0x0E06AC88, u32 (*)(void))();
}
#endif
#ifdef MOD_EARLYSPI
/* ---- plan/57: the sensor's burst started at the read interrupt's first instructions. The read path started it ~8 us in (the event clear and
   the dispatcher first: global-domain accesses), and a radio / slot-timer interrupt (levels 0..1) taken in those first microseconds held the
   start back by its whole length (irqscope v2, 2026-12-10: SPI end 33 us after the read instead of 15.5, the start at 23.5 us). Here the same
   conditions the normal path checks (the divider, the sensor driver's gates in paw_tick, spi_burst's own, spi_fast's set-up standing) are read
   from local RAM; if all hold, chip select and START now, and spi_burst reports this burst as started when the normal path reaches it. The
   SPI-end interrupt has the read's level: it cannot run before read_isr has finished. es_off (the debug channel's 'E'): 1 = the normal path
   only, for A / B. Not with the onset read (its pended entries are not timer events). On by default after its A / B (2026-12-10, 270k SPI ends
   each, link mode: p50 13 -> 12, p99 17 -> 14, max 21 -> 17 us); `ko1 install --no-early-spi` leaves it out. */
__attribute__((used)) volatile u8 es_off;
__attribute__((used)) volatile u32 es_n;                   /* (bursts started early: the debug peek) */
static inline __attribute__((always_inline)) void es_try(void)
{
    if (es_off || !R8(0x2300AAC8) || R8(0x2300AAC7) || spi_fast != (0x16u | 6u << 8 | 1u << 16))
        return;                                            /* (spi_burst's gates, and the set-up of a motion burst standing) */
    u32 ops = R32(0x23009D28), op = ops ? R32(ops + 0x40) : 0;
    if ((op | 1u) != ((u32)(uintptr_t)paw_tick | 1u))
        return;                                            /* (the driver's tick op is ours) */
    u32 d = R8(0x2300AE8A);
    if (!d || (u8)(R8(0x2300AE8B) + 1) < d)
        return;                                            /* (this tick reads: the divider) */
    if (!R8(0x2300BD2D) || a_load(0x2300A8F4) == 1 || R8(0x2300BD2C) || R8(0x2300BD23) == 1 || (R8(0x2300BD22) & 0xF7) != 0xB7)
        return;                                            /* (paw_tick's gates: the driver up, no register command, the last burst sound) */
    if (!SPI_TAKE())
        return;                                            /* (the bus taken: the read tick's own spi_burst tries again, or skips) */
    volatile u32 *sp = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
    R32(0x5F938408) = 0x80;                                /* chip select (P2.07) down */
    u32 k = irq_lock();
    R8(0x2300AAC7) = 1;
    R8(0x2300AAC6) = 6;
    sp[0x108 / 4] = 0;
    sp[0] = 1;                                             /* START */
    irq_unlock(k);
    es_started = 1;
    es_n++;
}
#endif
#ifdef MOD_HWSTART
#if !defined(MOD_BTNNET) && !defined(MOD_BOOTLOG) && !defined(MOD_SBTN)
#error "MOD_HWSTART needs bn_tick (MOD_SBTN, the default): plan/65's check runs there"
#endif
#if !defined(MOD_EARLYSPI) || !defined(MOD_SPIFAST) || !defined(MOD_SPIOWN) || defined(MOD_ONSET) || defined(MOD_HWREAD)
#error "MOD_HWSTART needs MOD_EARLYSPI, MOD_SPIFAST and MOD_SPIOWN, and not MOD_ONSET or MOD_HWREAD (plan/63 s4)"
#endif
/* ---- plan/63: the motion burst started by the read timer in hardware. TIMER130's COMPARE0 (the read) is published on DPPIC133 channel 0 (the
   radio core's since PERIPHCONF entry 174, plan/58); SPIM130 subscribes its START to it while armed, with its own chip select on P2.07 (PSEL.CSN
   0x47, written only with the SPIM disabled: plan/63 s9): chip select down, CSNDUR, the 7 bytes, chip select up, END -- at the compare, ~+-30 ns
   (V on the wire). Nothing of the core runs between the compare and the burst.
   States (hs_state, one owner: these functions): 0 off (PSEL.CSN disconnected, no subscription: every transfer as before, GPIO chip select);
   1 armed (the subscription and PSEL.CSN on, the bus taken for the burst: 0x230084CC = 0, 0x2300AAC7 = 1, AAC6 = 6, EVENTS_STARTED cleared);
   2 a disarm asked while the hardware's burst ran (its SPI end releases).
   Invariants: armed => the subscription and PSEL.CSN on and the bus taken; off => neither; no other transaction with PSEL.CSN on (every other
   user: hs_disarm / hs_release first); the GPIO chip select (P2.07 OUT) stays high throughout (nothing here pulls it).
   Arming: the SPI end of a read (hs_after_end) or a read interrupt whose tick did not read (the divider), when the next tick reads and es_try's
   gates hold. Steady state: the SPI end only takes the bus again and clears STARTED (the subscription and PSEL.CSN stay). The read interrupt
   (hs_check) sees whether the compare started the burst; if the arming came after the compare, it starts it (TASKS_START, the chip select still
   the SPIM's); spi_burst then reports the burst started (hs_go). hs_on (the debug channel's 'H'): 0 (the boot's) = never arm (es_try as before), 1 = on. */
#define HS_SP   0x5F9A5000u                                /* SPIM130 */
#define HS_T    0x5F9A2000u                                /* TIMER130 */
#define HS_D    0x5F9A1000u                                /* DPPIC133 */
#define HS_CH   0u
#define HS_CSN  0x47u                                      /* P2.07 */
__attribute__((used)) volatile u8 hs_on, hs_state, hs_go;
__attribute__((used)) volatile u8 hs_host;                 /* (1: the debug channel's 'H' set hs_on this boot: the grant check leaves it alone) */
__attribute__((used)) volatile u8 hs_init;                 /* (plan/65: 0 not run yet, 1 the grant live (the hardware start may arm), 2 written (resetting), 3 another
                                                              IronSide, 4 UICR's PERIPHCONF elsewhere, 5 the vendor table differs, 6 the slot not empty, 7 the write failed
                                                              (the line erased again), 8 the entry in the table but not live, 9 not live (a build without the write)) */
__attribute__((used)) volatile u32 hs_isver;               /* (the IronSide version word the check saw) */   /* (hs_on: 0 at boot -- the first boot runs as the build without it; the debug channel's 'H' turns it on) */
static u8 hs_wired;
__attribute__((used)) volatile u32 hs_n[8];                /* [0] arms (from off), [1] re-arms (steady state), [2] bursts the compare started, [3] started late by
                                                              hs_check, [4] disarms that undid an arming, [5] disarms that waited for a running burst, [6] releases,
                                                              [7] forced stops (hs_disarm_wait's bounded wait expired) */
static inline __attribute__((always_inline)) void hs_csn(u32 v)   /* PSEL.CSN, the SPIM disabled around it; ENABLE as it was (0 stays 0: the SPI off) */
{
    u32 en = R32(HS_SP + 0x500);
    R32(HS_SP + 0x500) = 0;
    R32(HS_SP + 0x610) = v;
    if (en) R32(HS_SP + 0x500) = en;
}
static inline __attribute__((always_inline)) u32 hs_gates(void)   /* (the next read's tick will burst: es_try's conditions, from local RAM) */
{
    if (!hs_on || hs_init != 1u || es_off || !R8(0x2300AAC8) || R8(0x2300AAC7) || spi_fast != (0x16u | 6u << 8 | 1u << 16))
        return 0;
    u32 ops = R32(0x23009D28), op = ops ? R32(ops + 0x40) : 0;
    if ((op | 1u) != ((u32)(uintptr_t)paw_tick | 1u))
        return 0;
    u32 d = R8(0x2300AE8A);
    if (!d || (u8)(R8(0x2300AE8B) + 1) < d)
        return 0;
    if (!R8(0x2300BD2D) || a_load(0x2300A8F4) == 1 || R8(0x2300BD2C) || R8(0x2300BD23) == 1 || (R8(0x2300BD22) & 0xF7) != 0xB7)
        return 0;
    return 1;
}
static void hs_arm(void)                                   /* (level 3: the SPI end or the read interrupt; from state 0) */
{
    if (hs_state || !hs_gates() || !SPI_TAKE())
        return;
    R8(0x2300AAC7) = 1;
    R8(0x2300AAC6) = 6;
    if (!hs_wired) {                                       /* (once: the compare published, the channel on; neither does anything without the subscription) */
        R32(HS_T + 0x1C0) = 0x80000000u | HS_CH;
        R32(HS_D + 0x504) = 1u << HS_CH;
        hs_wired = 1;
    }
    R32(HS_SP + 0x100) = 0;                                /* EVENTS_STARTED: from here, set only by this arming's burst */
    R32(HS_SP + 0x108) = 0;
    hs_csn(HS_CSN);
    R32(HS_SP + 0x080) = 0x80000000u | HS_CH;              /* SUBSCRIBE_START */
    hs_go = 0;
    hs_state = 1;
    hs_n[0]++;
}
static void hs_release(void)                               /* (level 3, no burst running: the SPI end, fl_apply, sl_probe; the bus flags are the caller's) */
{
    if (!hs_state)
        return;
    R32(HS_SP + 0x080) = 0;
    hs_csn(0xFFFFFFFFu);
    hs_state = 0;
    hs_go = 0;
    hs_n[6]++;
}
static void hs_after_end(void)                             /* (the SPI end of a burst, its decode done, the bus given back, fl_apply run) */
{
    hs_go = 0;
    if (hs_state == 2) { hs_release(); return; }           /* (a disarm was asked while this burst ran) */
    if (hs_state == 1) {
        if (hs_gates() && SPI_TAKE()) {                    /* (steady state: the subscription and the chip select stand) */
            R8(0x2300AAC7) = 1;
            R8(0x2300AAC6) = 6;
            R32(HS_SP + 0x100) = 0;
            hs_n[1]++;
        } else
            hs_release();
        return;
    }
    hs_arm();
}
static inline __attribute__((always_inline)) void hs_check(void)   /* (the read interrupt's first instructions) */
{
    if (!hs_state || R32(HS_T + 0x140) != 1)               /* (armed, and this is the read compare) */
        return;
    if (hs_state == 1 && !R32(HS_SP + 0x100)) {            /* (armed after the compare: start it now, the chip select still the SPIM's) */
        R32(HS_SP) = 1;
        hs_n[3]++;
    } else
        hs_n[2]++;
    hs_go = 1;
}
static void hs_disarm(void)                                /* (any context below or at the read's level that wants the bus: the bus back if the hardware did not start;
                                                              else state 2: the caller finds the bus busy, as during any burst, and the burst's SPI end releases) */
{
    if (!hs_state)
        return;
    u32 k = irq_lock();
    if (hs_state == 1) {
        R32(HS_SP + 0x080) = 0;                            /* (no start from here on) */
        (void)R32(HS_SP + 0x080);                          /* (the write landed: reads wait for the posted writes before them) */
        u32 g = R32(0x5F99C770u);
        while (R32(0x5F99C770u) - g < 3u) { }              /* (a START the compare gave just before: its STARTED set by now) */
        if (!R32(HS_SP + 0x100)) {
            hs_csn(0xFFFFFFFFu);
            hs_state = 0;
            hs_go = 0;
            R8(0x2300AAC7) = 0;
            a_set(0x230084CC, 1);
            hs_n[4]++;
        } else {
            hs_state = 2;
            hs_n[5]++;
        }
    }
    irq_unlock(k);
}
static void hs_disarm_wait(void)                           /* (callers that must have the hardware start fully gone: the SPI off, stock's SPI abort) */
{
    hs_disarm();
    if (hs_state != 2)
        return;
    u32 g = R32(0x5F99C770u);
    while (hs_state == 2 && R32(0x5F99C770u) - g < 60u) { }   /* (the burst's SPI end releases, if it can preempt us) */
    if (hs_state == 2) {                                   /* (it cannot (same level) or the END was lost: stop it, release here) */
        u32 k = irq_lock();
        R32(HS_SP + 4) = 1;                                /* STOP, then STOPPED (bounded), then no END and no SPI-end pend left behind: a late one would */
        u32 g2 = R32(0x5F99C770u);                         /*  look like a blocking transfer's end (its semaphore given for nothing) */
        while (!R32(HS_SP + 0x104) && R32(0x5F99C770u) - g2 < 20u) { }
        R32(HS_SP + 0x108) = 0;
        R32(0xE000E280u + 4 * (421 / 32)) = 1u << (421 % 32);
        hs_release();
        R8(0x2300AAC7) = 0;
        a_set(0x230084CC, 1);
        hs_n[7]++;
        irq_unlock(k);
    }
}
/* ---- plan/65: the DPPIC133 channel-0 grant (PERIPHCONF entry 174, plan/58) checked ~3 s after boot and, only on the IronSide release it was
   proven on, with the vendor's table exactly as known and the slot after it empty, written once (one 16-byte MRAM word: the controller
   commits it whole -- V 2026-12-13, the line read back unchanged until its fourth word) and the core reset so IronSide applies it. Every
   other case: nothing written, the hardware start stays off. KO1_MOUSE_HSINIT=0 (HS_NOINIT): the check only. */
#define HS_BOOTREP  0x2F88F980u                            /* the radio core's IronSide boot report */
#define HS_IS_OK    0x1602000Eu                            /* 22.2.0+14: entry 174 accepted (V) */
#define HS_PC       0x0E1FE000u
#define HS_PC_N     174u
#define HS_PC_FNV   0x1745A771u                            /* (FNV-1a over the 348 words of the vendor's entries 0..173: out/analysis/factory, plan/64 s2) */
#define HS_SLOT     (HS_PC + 8u * HS_PC_N)
static u16 hs_itick;
static u32 hs_grant_live(void)                             /* (DPPIC133 CHENSET bit 0 sticks: the channel is the radio core's) */
{
    R32(HS_D + 0x504) = 1u << HS_CH;
    u32 v = R32(HS_D + 0x500) >> HS_CH & 1u;
    R32(HS_D + 0x508) = 1u << HS_CH;
    return v;
}
__attribute__((used, noinline)) u32 hs_init_run(void)   /* (its own function: tests/test_hwstart.py runs it) */
{
    if (hs_grant_live()) return 1;
    hs_isver = R32(HS_BOOTREP + 4);
    if (R32(HS_BOOTREP) != 0x4D69546Fu || hs_isver != HS_IS_OK) return 3;
    if (R32(0x0FFF8068u) != 0xFFFFFFFFu || R32(0x0FFF806Cu) != HS_PC || R32(0x0FFF8070u) != 0x200u) return 4;
    u32 h = 0x811C9DC5u;
    for (u32 i = 0; i < 2u * HS_PC_N; i++) { h ^= R32(HS_PC + 4u * i); h *= 0x01000193u; }
    if (h != HS_PC_FNV) return 5;
    static const u32 want[4] = { 0x5F9A0680u, 0x00030100u, 0xFFFFFFFFu, 0xFFFFFFFFu };
    u32 same = 1, erased = 1;
    for (u32 i = 0; i < 4; i++) {
        u32 v = R32(HS_SLOT + 4u * i);
        if (v != want[i]) same = 0;
        if (v != 0xFFFFFFFFu || R32(HS_SLOT + 16u + 4u * i) != 0xFFFFFFFFu) erased = 0;
    }
    if (same) return 8;                                    /* (in the table already, but not live: not written again, no reset loop) */
    if (!erased) return 6;
#ifdef HS_NOINIT
    return 9;
#else
    __asm__ volatile("cpsid i" ::: "memory");              /* (the four words of one MRAM word back to back) */
    for (u32 i = 0; i < 4; i++) R32(HS_SLOT + 4u * i) = want[i];
    __asm__ volatile("dsb sy\n isb" ::: "memory");
    u32 ok = 1;
    for (u32 i = 0; i < 4; i++) if (R32(HS_SLOT + 4u * i) != want[i]) ok = 0;
    if (!ok) {                                             /* (back to erased; checked) */
        for (u32 i = 0; i < 4; i++) R32(HS_SLOT + 4u * i) = 0xFFFFFFFFu;
        __asm__ volatile("dsb sy\n isb" ::: "memory");
        __asm__ volatile("cpsie i" ::: "memory");
        return 7;
    }
    hs_init = 2;
    R32(0x53013000u + 0x328) = 1;                          /* (the watchdog's NMI off, then the reset: as the OTA's; IronSide applies the table at this boot) */
    __asm__ volatile("dsb sy" ::: "memory");
    R32(0xE000ED0Cu) = 0x05FA0004u;
    __asm__ volatile("dsb sy" ::: "memory");
    for (;;) { }
#endif
}
__attribute__((noinline, used)) static void hs_init_tick(void)   /* (bn_tick, every 1.024 ms: one check ~3 s after boot, then nothing) */
{
    if (hs_init || ++hs_itick < 3000u)
        return;
    if (hs_wired) hs_init = 1;                             /* (armed already: the grant was live) */
    else hs_init = (u8)hs_init_run();
#ifndef HS_NOAUTO
    if (hs_init == 1u && !hs_host) hs_on = 1;              /* (plan/63 s14, 2026-12-14: on by itself once the grant is live -- measured better (s11..13), the
                                                              start-up path allowed by the user; unless the debug channel's 'H' set it this boot) */
#endif
}
extern u32 orig_0e06bc70(void);
extern u32 orig_0e06beb0(u32, u32, u32);
__attribute__((used)) u32 hs_w_abort(void) { hs_disarm_wait(); return orig_0e06bc70(); }   /* stock's SPI abort (the driver's callback, one direct call) */
__attribute__((used)) u32 hs_w_readn(u32 r, u32 out, u32 n) { hs_disarm(); return orig_0e06beb0(r, out, n); }   /* stock's n-byte register read (0x0E083344's) */
#endif
#if defined(MOD_RTAIL) && defined(MOD_PHASELOCK)
/* ---- plan/57: the read interrupt's tail at a lower level. irqscope v2 (2026-12-10) showed the SPI-end interrupt (the read's level) waiting for
   read_isr to finish when the radio's interrupts (levels 0..1) stretched it, although the early start had the data in long before. The phase
   lock's step is the biggest part of what read_isr does after the burst (its timer accesses, ~10 us measured 2026-11-27) and shares nothing
   with the SPI-end path: its inputs are the slot timer's capture taken at the read's first instruction and the timers' own registers; its output
   the read timer's next period, needed before the next compare (a read period away). It runs in rt_isr instead: IRQ 39 (no peripheral of
   this core's raises it; the stock vector table sends it to Zephyr's spurious path), pended by read_isr, at hardware level RT_LEVEL (the
   read's + 1), so the SPI end preempts it. The flag and the level are set at the first read with the tail on (never at start-up). rt_off (the
   debug channel's 'R'): 1 = pl_step inside read_isr as before. On by default (2026-12-10, after the A / B and the user's click / scroll
   test); `ko1 install --no-read-tail` leaves it out. The rest of read_isr stays: the driver's flags (0x2300A8F8, the divider, the
   error counts) must be set before the SPI end runs, and the wheel and the click core share state with the motion path (to analyse first). */
#define RT_IRQ 39u
__attribute__((used)) volatile u8 rt_off;
static volatile u8 rt_pl, rt_ready;
__attribute__((used)) volatile u8 rt_ck, rt_wh;           /* (click-core's steps (fw/features/click_glue.c ck_poll sets it) and the wheel, deferred to the tail too:
                                                              2026-12-10 analysis: neither shares state with the SPI-end path; the wheel's own state is its own, its steps
                                                              go out as click reports (atomic mask, the button queue); click-core's sends use their own locked queues) */
__attribute__((used)) volatile u32 rt_n;                   /* (tails run: the debug peek) */
#ifdef MOD_CLICK
extern void ck_tail(void);                                 /* (fw/features/click_glue.c) */
#endif
#ifdef MOD_FLOCK
/* ---- plan/57: the frame lock (a prototype; KO1_MOUSE_FLOCK=1, the debug channel's 'Q'). The sensor's frames run free (its own clock, ~0.3 %
   off): each read gets a frame 0..T old. Here they are held at a fixed phase to the reads (16k-b: T = 62.5 us, 4 frames a 250 us read; the
   frame = 1.25 us x P (bank 7 reg 0x42) at D 1, P 50). The phase: the sensor's MOTION pin falls when a frame's data is ready (frame-synchronous:
   the Teensy's frx, 2026-12-10); its GPIOTE interrupt (fw/motion/onset.c) captures the read timer (cleared at each read's compare: the edge's
   time after the read; CC2, onset's captures use CC3). Per read (the tail): phase = that time mod T; off the target by more than FL_DB -> P 49
   (frames earlier) or 51 (later) for one read (4 frames: 5 us), then 50 again. The write: three 2-byte transfers at the end of the burst's SPI
   end (the next read ~230 us away), polled, their END events and the NVIC pend cleared, the burst's TX bytes and DMA pointers put back after
   (spi_fast and the early start stay valid). Only with the link up, the SPI free, no sensor register command running; no edges (idle): no
   steering, P back to 50. */
/* (2026-12-10, the Teensy's frxe: at P 50 the sensor's frames are 64.6..67.5 us, not 62.5: its shortest frame with the exposure it runs (P 60 gives
   75.00 us exactly: its clock is right). 4 frames a read cannot be held at 16k-b there. fl_nf: frames a read, 0 = 4 (P 50, 62.5 us) or 3
   (12k: 83.33 us = 1.25 us x 66.67: P 67 as the base, 1.25 us a read too long, the learned rate's steers to 66 make up the third) */
#if defined(FL_AUTO) && !defined(FL_PB)
#define FL_PB 67                                           /* (the build's P: --fps 12k-lock (--frame-lock), 83.75 us at D 1; 8k-lock 100, 4k-lock 200 (src/mouse_build.py)) */
#elif !defined(FL_PB)
#define FL_PB 50                                           /* (the build's P: 16k-b; what the sensor runs with the lock off) */
#endif
#define FL_RD 4000                                         /* (read-timer ticks a read: 250 us at 16 MHz, --slot16) */
#ifndef FL_DB
#define FL_DB 40                                           /* (ticks: 2.5 us) */
#endif
#ifndef FL_MARGIN_US
#define FL_MARGIN_US 18                                    /* (us: the newest data ready this long before the next read; 6 crossed the read at 12k, 2026-12-10;
                                                              ko1 --frame-lock-margin) */
#endif
#define FL_MARGIN (FL_MARGIN_US * 16u)
__attribute__((used)) volatile u32 zs_buf[512], zs_n;    /* (plan/66 the lab's register sampler: settings_cmd.c 'Z' 4) */
__attribute__((used)) volatile u8 fl_lab;                  /* (plan/66 the sensor lab ('Z' op): 1 = the lock hands off -- no decision, no P write; the
                                                              host sets the sensor's registers itself) */
__attribute__((used)) volatile u8 fl_on, fl_cur, fl_want, fl_nf;   /* (fl_on: 'Q'; fl_cur the P written last (0: never, FL_PB); fl_nf: frames a read, 0 = 4) */
__attribute__((used)) volatile u16 fl_target;              /* (ticks after the read, within the frame; 0: the frame - FL_MARGIN) */
__attribute__((used)) volatile u32 fl_t, fl_seq, fl_seen, fl_steer, fl_writes, fl_skip;
__attribute__((used)) volatile s32 fl_e;                   /* (the last phase error, ticks: the debug peek) */
#define FL_NE 4                                            /* (edges a decision: their earliest is the phase) */
__attribute__((unused)) static s32 fl_min;
static u8 fl_n;
/* v3 (2026-12-10): (1) proportional: one steering read moves the phase nf frames x 1.25 us x m; m = the error in steps, 1..FL_MMAX
   (P0 -/+ m). (2) the rate: the base P0 is not the read's exact share (the sensor's frame, 12k's 66.67), so the phase drifts every read; fl_r, the
   steers a read the drift needs (Q16, signed: + = frames earlier), learned from the feedback's own steers (an integral: + FL_KI a steer earlier,
   - a steer later); every read without a feedback steer adds fl_r to fl_acc and steers one step when it reaches one (feed-forward): the phase held
   through pauses (no MOTION edges) by the learned rate. fl_moff bit 0 turns (2) off, bit 1 (1) (zero-init: both on; 'Q' [10]) */
#define FL_MMAX 1                                          /* (P0 -/+ 1 near the target: 2 crossed the read at 12k, 2026-12-10) */
#define FL_MFAR 4                                          /* (beyond FL_FAR: P 63..71 at 3 frames, 78.75..88.75 us, above the exposure's ~65 us floor) */
#define FL_FAR 240                                         /* (ticks: 15 us) */
__attribute__((used)) volatile u16 fl_kp, fl_ki;          /* (MOD_FLPLL's gains, Q16 per tick; 0: the defaults) */
__attribute__((used)) volatile u8 fl_vcap;                 /* (MOTION's time from on_vec's capture at the interrupt's entry; 'A' [12] = 4) */
__attribute__((used)) volatile u8 fl_rclamp;               /* (the learned rate's margin around the nominal, 1/64 step; 0: off; 'A' [12] = 3) */
__attribute__((used)) volatile u8 fl_mfar;                 /* (plan/61 s11, 2026-12-13: the far step's cap (1..4) at run time; 0: FL_MFAR. The killing writes
                                                              were often the return from a 4-step excursion (71 -> 67)) */
#define FL_KI 4096                                         /* (Q16: a feedback steer moves the rate 1/16 step a read; 1/64 had learned 0.22 of ~0.35 after a 7 s wave) */
#define FL_RMAX 62259                                      /* (Q16: 0.95 step a read. 2026-12-14 plan/66: the sensor's frame clock drifts a few 0.1 %
                                                              (12k: P 67's frame 83.5..84.0 us -> 0.13..0.53 a read); 0.5 was too low. Over hours it
                                                              moves ~3 %: the base follows it (fl_pbo, the calibration in fl_decide)) */
__attribute__((used)) volatile u8 fl_moff;
__attribute__((used)) volatile s32 fl_r, fl_acc;
__attribute__((used)) volatile s8 fl_pbo;                  /* (2026-12-14: the base P's offset from ceil(frame / 1.25 us), learned: fl_decide) */
__attribute__((used)) volatile u32 fl_pbm, fl_plk;         /* (its moves; decisions in lock in a row) */
#define FL_PBLK 64
#define FL_PBMAX 4
__attribute__((used)) volatile u32 fl_trn;                 /* (the read the last MOTION edge came after: rt_n) */
/* (the base's calibration, 2026-12-14: P held at the base, the edge's time after its read drifts by nf x frame - the read period every read
   (mod a frame: a frame without motion only skips one); FL_CALN reads of it give the sensor's frame at that P, the base P the read's share
   needs (its fraction seeds the rate); fl_cal 0 = to do (the first motion after boot, or the rate pinned FL_CPIN decisions in a row)) */
#ifndef FL_RAVG_N
#define FL_RAVG_N 512                                      /* (2026-12-14, V (plan/67, the LED_P tap): 4096 vs 512 -- the pause drift the same: not the average
                                                              but the sensor's clock wandering (+-20..40 us between 0.33 s windows, back and forth)) */
#endif
#define FL_CALN 96                                         /* (32 scattered 67.5..68.5 within a minute: the edges' latency) */
#define FL_CPIN 256                                        /* (the rate pinned) */
#define FL_CUNL 2048                                       /* (no lock: the servo's turnarounds re-acquire; 256 cascaded into 16 calibrations) */
#define FL_LLK 4
__attribute__((used)) volatile u8 fl_cal;
__attribute__((used)) volatile u32 fl_cals, fl_crn, fl_ct, fl_ck, fl_cpin, fl_cq6, fl_cunl;
__attribute__((used)) volatile s32 fl_csum;
__attribute__((used)) volatile s32 fl_cd[128];             /* (diagnostic: the calibration's samples, d << 8 | k (the drift over k reads, ticks)) */
static s16 fl_cs[FL_CALN];                                 /* (the calibration's per-read drifts, x 2: the median) */
static u8 fl_csn;
__attribute__((used)) volatile u32 fl_cdn;
static u8 fl_cn0;
__attribute__((used)) volatile s32 fl_ravg;                /* (2026-12-14 plan/66: the learned rate's long average (~512 decisions): the flywheel in a pause.
                                                              fl_r hovers +-FL_KI (1/16 step) around the true rate as it learns; held at a bad moment it
                                                              lost the phase within ~0.1 s of a pause; the sensor's clock moves ~0.003 us / min, so the
                                                              average is good for seconds) */
#define FL_PAVG 8u                                         /* (reads without a MOTION edge before the pause uses fl_ravg: 2 ms at 4 kHz) */
__attribute__((used)) volatile u32 fl_ff;
__attribute__((used)) volatile u32 fl_olog[8 * 64], fl_ogap[8], fl_oi, fl_ocur, fl_ok, fl_ord, fl_elast;
__attribute__((used)) volatile u32 fl_log[256], fl_li;   /* (2026-12-10: every edge, (rt_n & 0xFFFF) << 16 | its time after the read in ticks: the raw drift, work/flock.py) */
#ifdef MOD_HWCAP
/* ---- the MOTION edge's time in hardware (2026-12-14). GPIOTE130's MOTION channel publishes on DPPIC130 channel 3 (the radio core's, free); the
   vendor's bridge (PPIB 0x5F925000 SEND[27] -> 0x5F9BD000 RECEIVE[3]) carries it to DPPIC134 channel 3 (the radio core's, free), where TIMER132
   (stock's 1 MHz timer, cleared at CC2 = 100: P2.03's 5 kHz toggle; CC4 / CC5 unused) captures it in CC[4]. The handler captures CC[5] right
   after TIMER130's CC2; their difference (modulo stock's 100 us period) is the interrupt's latency in us, taken off the software time.
   hc_use: 0 log only, 1 the corrected time feeds the lock. hc_lat: the latencies (us; 255: no capture). */
__attribute__((used)) volatile u8 hc_use, hc_w, hc_lat[256];
__attribute__((used)) volatile u32 hc_n, hc_miss, hc_bc[32], hc_bs[32];
__attribute__((used)) volatile u8 hc_bm[32];
static void hc_wire(void)
{
    extern u8 on_ch;
    u32 c = on_ch;
    if (!c || c == 0xFF) return;
    R32(0x5F9B20D0u) = 0x80000003u;                        /* TIMER132 SUBSCRIBE_CAPTURE[4] = ch 3 */
    R32(0x5F9B1504u) = 8u;                                 /* DPPIC134 CHENSET ch 3 */
    R32(0x5F922504u) = 8u;                                 /* DPPIC130 CHENSET ch 3 */
    R32(0x5F934180u + 4u * (c - 1u)) = 0x80000003u;        /* GPIOTE130 PUBLISH_IN[ch] = ch 3 */
    R32(0x5F9B2550u) = 0xFFFFFFFFu;                        /* CC[4]: a value the timer never holds (< 100): "no capture yet" */
    hc_w = 1;
#ifdef MOD_FLPLL
    hc_use = 1;
#endif
}
static inline __attribute__((always_inline)) void hc_fix(u32 *t)
{
    if (!hc_w) { hc_wire(); return; }
    R32(0x5F9B2054u) = 1;                                  /* TIMER132 TASKS_CAPTURE[5]: now, right after TIMER130's */
    u32 now = R32(0x5F9B2554u), e = R32(0x5F9B2550u);
    R32(0x5F9B2550u) = 0xFFFFFFFFu;
    u32 i = hc_n++;
    if (e >= 101u) { hc_lat[i & 255] = 255; hc_miss++; return; }
    u32 l = now >= e ? now - e : now + 100u - e;
    hc_lat[i & 255] = (u8)l;
    u32 b = (*t >> 7) & 31u;                               /* (the latency by the edge's place after the read: 8 us bins, from the software time) */
    hc_bc[b]++; hc_bs[b] += l; if (l > hc_bm[b]) hc_bm[b] = (u8)l;
    if (hc_use) {
        extern volatile u32 fl_rdc;
        u32 d = l * 16u;
        *t = *t >= d ? *t - d : *t + fl_rdc - d;           /* (an edge before the read: its time after the one before) */
    }
}
#endif
__attribute__((used)) void fl_edge(void)                   /* (onset.c's GPIOTE handler, MOTION falling) */
{
    u32 t;
#ifdef MOD_HWREAD
    if (hw_src) {                                          /* (plan/60 state 1: the reads are the radio clock's; TIMER130 only supervises: the edge's
                                                              time since the read from TIMER021 and the slots counted since it) */
        u32 ok;
        t = hw_since_read(&ok);
        if (!ok) return;                                   /* (the handover's first slot: no read on the radio clock yet to time it from) */
    } else
#endif
    {
        if (fl_vcap != 1u) R32(0x5F9A2048) = 1;            /* TIMER130 TASKS_CAPTURE[2] (fl_vcap 1: on_vec captured it at the interrupt's entry, onset.c) */
        if (fl_vcap == 2u) (void)R32(0x5F9A2504);          /* (2, plan/61 s12 check: a read of the same peripheral first -- the posted capture write lands
                                                              before it -- so CC2 below is this capture, not the one before. Measured: no effect) */
        if (fl_vcap == 3u) { u32 g = R32(0x5F99C770u); while (R32(0x5F99C770u) - g < 3u) { } }   /* (3: ~3 us before the read: a capture write that
                                                              lands late, vs a capture that is itself late (the dispatch before fl_edge)) */
        t = R32(0x5F9A2548);
#ifdef MOD_HWCAP
        hc_fix(&t);
#endif
    }
    fl_t = t;
    fl_trn = rt_n;
    fl_seq++;
#ifdef MOD_SPILOG
    if (SL_ON && (SLH->pad[4] & 1u)) sl_put(6u << 28 | (t & 0x0FFFFFFFu));   /* (flags bit 0: the MOTION edge, its time after the read in ticks) */
#endif
    u32 i = fl_li;
    fl_log[i & 255] = rt_n << 16 | (t & 0xFFFF);
    fl_li = i + 1;
    /* (the onset recorder, 2026-12-10: edges again after >= 50 ms without (the GRTC): the next 64 edges of up to 8 onsets, each (reads since the
       onset) << 16 | its time after the read; fl_ogap the quiet before it in ms. The re-lock's speed: work/flock_onset.py) */
    u32 now = R32(0x5F99C770u), rd = rt_n;
    if (now - fl_elast > 50000u && fl_oi < 8) { fl_ogap[fl_oi] = (now - fl_elast) / 1000u; fl_ocur = fl_oi++; fl_ok = 0; fl_ord = rd; }
    fl_elast = now;
    if (fl_ok < 64 && fl_oi) fl_olog[fl_ocur * 64 + fl_ok++] = (rd - fl_ord) << 16 | (t & 0xFFFF);
}
extern volatile u32 fl_pn;
static inline __attribute__((always_inline)) s32 fl_rnow(void)   /* (the rate the flywheel uses: the learned one in motion, its long average in a pause) */
{
    extern volatile u32 fl_pref;
    return (fl_pn >= FL_PAVG && fl_ravg && !fl_pref) ? fl_ravg : fl_r;   /* (with the pause probe referenced (fl_pref, FL_TAILSPI): its corrected fl_r) */
}
static inline __attribute__((always_inline)) void fl_facc(void)   /* (2026-12-13 plan/61 s13: the rate's share of a read that does not use it
                                                              (the excursion's return, a proportional steer): accumulated all the same, so fl_r is a rate
                                                              per read -- the nominal 1/3 at 12k is then right. Before, fl_ffw ran on ~2 reads in 3: the
                                                              rate needed was 1/3 / (2/3) = 0.5, above the clamp (nominal + 1/8): fl_r pinned at the
                                                              clamp on every boot, the proportional steer made up the rest with a standing 5..17 us error) */
{
    if (fl_moff & 1) return;
    s32 a = fl_acc + fl_rnow();
    fl_acc = a > 3 * 65536 ? 3 * 65536 : a < -3 * 65536 ? -3 * 65536 : a;   /* (a surplus carried to the next read that can use it (fl_ffw takes one step
                                                              a read): capped at one step, it was lost and the rate still pinned at its clamp, 2026-12-13) */
}
#ifdef MOD_FLPLL
/* ---- the PI loop's modulator (2026-12-14, plan/69 review): one first-order sigma-delta for every source. Each read the accumulator takes the
   rate (fl_rnow: the learned one, or its average in a pause), the proportional share fl_up (the motion loop's, this read only) and the probe's
   phase steps (pp_body adds +-1 step); it emits P = base - 1 / base / base + 1 by rounding, the residue kept. No forced read at the base
   between excursions (the old loop's return read halved its slew). The residue clamped at +-1.5 steps (no windup). */
__attribute__((used)) volatile s32 fl_up;
__attribute__((used)) volatile u8 fl_mlk;
__attribute__((used)) volatile u32 fl_tr[256][3], fl_ti, fl_trend;   /* (rt_n << 16 | e; fl_r & ~0xFF | P now; base << 24 | p0 << 16 | acc >> 4) */
__attribute__((used)) volatile u8 fl_trs, fl_trl;         /* (0 recording, 1 a loss seen (64 more), 2 frozen; a held lock seen) */                 /* (a locked motion since the last pause: the probe re-references when the pause starts) */
static inline __attribute__((always_inline)) void fl_sd(u32 p0)
{
    s32 a = fl_acc + fl_up;
    fl_up = 0;
    if (!(fl_moff & 1)) a += fl_rnow();
    s32 dp = a >= 32768 ? 1 : a < -32768 ? -1 : 0;
    a -= dp * 65536;
    fl_acc = a > 98304 ? 98304 : a < -98304 ? -98304 : a;
    fl_want = (u8)((s32)p0 - dp);
    if (dp) fl_ff++;
}
#define fl_ffw(p0) fl_sd(p0)
#define fl_facc() fl_sd(p0)
#else
static inline __attribute__((always_inline)) void fl_ffw(u32 p0)   /* (the learned rate: one read's share) */
{
    if (fl_moff & 1) return;
    s32 a = fl_acc + fl_rnow();
    if (a >= 65536) { a -= 65536; fl_want = (u8)(p0 - 1); fl_ff++; }
    else if (a <= -65536) { a += 65536; fl_want = (u8)(p0 + 1); fl_ff++; }
    fl_acc = a;
}
#endif
__attribute__((used)) volatile u32 fl_last, fl_gaps, fl_rdc, fl_tgc;   /* (fl_rdc / fl_tgc: the read period and target in use, ticks: 'Q' reports them) */
__attribute__((used)) volatile u8 fl_nfc, fl_p0c;
/* ---- option B (2026-12-10): the phase held through pauses by sensor register 0x01:53, which takes a new value once a frame at a fixed point
   (Teensy fs_phase: ~23..27 us after the flash start at 12k, 82 % of windows; its outliers -> the median of FL_PM probes). In a pause (no
   MOTION edge for FL_PSETTLE reads), every second read the tail reads 0x01:53 back to back (polled, bank 1, ~10 us a read) around the change it
   expects, and its time after the read (the read timer, CC1: the sampler's, idle outside a sampling command) is that frame's phase. The first
   FL_PM probes of a pause, the lock still in phase from the motion before, are the reference; after that each FL_PM probes' median against it
   steers like MOTION's edges (one step, the learned rate). 'Q' mode bit 4; the burst's SPI-end interrupt masked while the probe's own
   transfers run (their END would look like a burst's) */
#define FL_PSETTLE 8                                       /* (reads without an edge before the first probe: the motion's last steering landed) */
#define FL_PM 3
#define FL_PWIN 320                                        /* (ticks: 20 us each side of the change expected) */
__attribute__((used)) volatile u32 fl_pn, fl_pref, fl_pk, fl_pnone, fl_probes, fl_psteer;
__attribute__((used)) volatile s32 fl_pe;                  /* (the last pause decision's error, ticks) */
__attribute__((used)) volatile u32 fl_pd[9];
#ifdef FL_TAILSPI
static u32 fl_pv[FL_PM];
static u32 fl_probe(u32 ft, u32 ws, u32 we, u32 rd);
static inline __attribute__((always_inline)) u32 fl_med3(u32 a, u32 b, u32 c) { return a > b ? (b > c ? b : (a > c ? c : a)) : (a > c ? a : (b > c ? c : b)); }
static inline __attribute__((always_inline)) u32 fl_pause(u32 ft, u32 nf, u32 p0, u32 rd)   /* -> 1: handled (a probe ran) */
{
    if (!fl_pref && (fl_pn & 1)) return 0;                 /* (searching (a whole frame): every second read; referenced (a short window): every read) */
    u32 ws, we;
    if (!fl_pref) { ws = 0; we = 0; }                      /* (no reference yet: the next change, wherever it is) */
    else {                                                 /* (the change expected: the reference's phase, the first instance after the tail's start) */
        u32 ph = fl_pref - 1;
        ws = ph; while (ws < 600u + FL_PWIN) ws += ft;     /* (>= ~37 us after the read: past the burst and the tail's start) */
        we = ws + FL_PWIN; ws -= FL_PWIN;
        if (we > rd - 700u) { ws -= ft; we -= ft; }        /* (and done ~44 us before the next read: the cleanup's ~20 us) */
    }
    u32 t = fl_probe(ft, ws, we, rd);
    if (!t) { fl_pnone++; if (fl_pnone > 8) { fl_pref = 0; fl_pk = 0; fl_pnone = 0; } return 1; }   /* (no change in the window 9 times running: lost; a new reference) */
    fl_pnone = 0; fl_probes++;
    u32 ph = ((t * nf) % rd) / nf;                         /* (the change's phase in the frame, ticks) */
    fl_pv[fl_pk++] = ph;
    if (fl_pk < FL_PM) return 1;
    fl_pk = 0;
    u32 m = fl_med3(fl_pv[0], fl_pv[1], fl_pv[2]);
    if (fl_pv[0] + ft / 2 < fl_pv[2] || fl_pv[2] + ft / 2 < fl_pv[0]) m = fl_pv[1];   /* (a wrap inside the three: the middle one) */
    if (!fl_pref) { fl_pref = m + 1; return 1; }
    s32 e = (s32)m - (s32)(fl_pref - 1);
    if (e > (s32)ft / 2) e -= (s32)ft;
    if (e < -(s32)ft / 2) e += (s32)ft;
    fl_pe = e;
    s32 sg = e > FL_DB ? 1 : e < -FL_DB ? -1 : 0;          /* (+1: the change later than the reference: frames earlier) */
    if (!(fl_moff & 1)) { s32 r = fl_r + sg * FL_KI; fl_r = r > FL_RMAX ? FL_RMAX : r < -FL_RMAX ? -FL_RMAX : r; }
    if (sg) {                                              /* (proportional: a step moves nf frames x 1.25 us = nf x 20 ticks) */
        u32 ae = (u32)(e < 0 ? -e : e), st = nf * 20u, m = (ae + st / 2) / st;
        m = m < 1 ? 1 : m > FL_MFAR ? FL_MFAR : m;
        fl_want = (u8)((s32)p0 - sg * (s32)m); fl_psteer++;
    }
    else fl_ffw(p0);
    return 1;
}
#endif
__attribute__((used)) volatile u8 fl_init, fl_ipr0;
void fl_prio(void)                                         /* (MOTION's IRQ 105 (shared with stock's button edges) at level 2 while the lock is on, unless 'Q' mode
                                                              bit 3 is off: the highest level the kernel's lock masks (0, 1: the radio's zero-latency ones); A/B
                                                              2026-12-10: within 10 us 79 -> 86 %, p90 +22.8 -> +10.9 us. Off: back to the level stock gave it) */
{
    if (!fl_ipr0) fl_ipr0 = R8(0xE000E400u + 105) | 1u;    /* (bit 0: saved; the priority is bits 7..5) */
    R8(0xE000E400u + 105) = (fl_on && !(fl_moff & 8u)) ? (u8)(2u << 5) : (u8)(fl_ipr0 & 0xE0u);
}
static inline __attribute__((always_inline)) void fl_decide(void)   /* (the read tail, once a read) */
{
#ifdef FL_AUTO
    if (!fl_init) {                                        /* (--frame-lock: on from the first radio read; 3 frames a read, the data ready 18 us before
                                                              the read (2026-12-10, 12k vs free 75 us: wait mean 22.4 vs 37.3, p90 29.2 vs 66.6, max 46 vs 75 us);
                                                              'Q' after this keeps the user's choice) */
        fl_init = 1;
#ifdef FL_NOAUTO
        if (1) return;                                     /* (isolation build, 2026-12-14: the lock never starts -- no P write, no probe) */
#endif
        extern void on_enable(u32 on);
        fl_nf = 0; fl_target = 0; fl_on = 1;               /* (frames a read and the target from the read period and the build's P) */
        fl_rclamp = 0u;                                    /* (2026-12-14 plan/66: off -- the sensor needs 0.13..0.53 at 12k as its clock drifts; the
                                                              runaway is prevented by learning only near the lock (fl_decide). Was 8:) */                                    /* (the learned rate within +-1/8 step of the nominal from the start, plan/61 s12: a wrong-signed
                                                              rate made the lock fight itself (more and larger P changes) and freeze; 'A' [12] = 3 changes it) */
        /* (MOTION's IRQ 105 at level 2 from the start (fl_moff bit 3 clear: fl_prio), 2026-12-13 plan/61 s12: on the servo rig, interleaved on
           one boot, the edge at stock's level froze the sensor 16 times in ~700 legs, at level 2 0 times; the read interrupt's latency the
           same, the data's age at the read slightly better. Until then (plan/59 R5) it started at stock's level because stock's button edges
           share the vector: those now run at level 2 too (to verify: work/clickwatch). 'Q' mode bit 3 (mode 3 instead of 11) lowers it again) */
#if defined(FL_PAUSE) && FL_PAUSE == 2
        fl_moff |= 16u;                                    /* (ko1 --frame-lock-pause probe: 0x01:53 holds the phase in pauses) */
#elif defined(FL_PAUSE) && FL_PAUSE == 0
        fl_moff |= 1u;                                     /* (--frame-lock-pause off: no learned rate; the phase drifts in a pause, MOTION re-locks it) */
#endif
        on_enable(1);
        fl_prio();
    }
#endif
#ifdef MOD_PURESYNC
    { extern volatile u8 ps_every; if (ps_every) { fl_want = 0; return; } }   /* (PureSync on: the lock hands off, P stays as it is) */
#endif
    if (fl_lab) { fl_want = 0; fl_cur = 0xFF; return; }    /* (plan/66: the lab owns P; fl_cur 0xFF (no P of ours): the lock writes its own P again when the lab
                                                              ends -- 0 would mean "at the build's P" and leave the lab's) */
    /* (2026-12-10: after a pause the link sleeps, the reads stop, and the wake re-initialises the sensor: its P back to the build's (the sampler
       read 0x32 while fl_cur said 67). Reads more than 2 ms apart (the GRTC, 1 us, ~1 us to read): the sensor's state unknown, written again) */
    u32 now = R32(0x5F99C770u);
    if (now - fl_last > 2000u) { fl_cur = 0; fl_n = 0; fl_acc = 0; fl_gaps++; }
    fl_last = now;
    u32 cur = fl_cur ? fl_cur : FL_PB;
    if (!fl_on) {
        if (cur != FL_PB) fl_want = FL_PB;
        return;
    }
    /* (2026-12-10: the read period from the phase lock's nominal (250 us at 4 kHz, 125 at 8 kHz), frames a read 'Q' [11] or the build's P's
       nearest whole number, the base P the read's share rounded up (the learned rate shortens it to the exact share)) */
    u32 rd = (pl_nom + 1000u) / 2000u * 2000u;
    if (rd < 2000u || rd > 16000u) rd = FL_RD;
    u32 nf = fl_nf ? fl_nf : (rd + FL_PB * 10u) / (FL_PB * 20u);
    if (nf < 1) nf = 1;
    u32 ft = rd / nf, p0 = (ft + 19u) / 20u;
    p0 = (u32)((s32)p0 + fl_pbo);                          /* (2026-12-14: the base follows the sensor's clock, below) */
    if (p0 > 250u) p0 = 250u;
    fl_rdc = rd; fl_nfc = (u8)nf; fl_p0c = (u8)p0; fl_tgc = fl_target ? fl_target : ft - FL_MARGIN;
    if (!fl_cal && !(fl_moff & 4) && !fl_lab) {           /* (the base's calibration: P held, no steering) */
        u32 q = fl_seq;
#ifdef MOD_PPROBE
        extern volatile u8 pp_every;
        if (q == fl_seen && pp_every != 255u) {                    /* (2026-12-14: no edge and the probe on: the idle lock -- the probe holds the phase and learns
                                                              the rate and the base without motion (pp_body); here the holdover as in a pause) */
            fl_pn = fl_pn < 0xFFFFu ? fl_pn + 1 : 0x8000u;
            { extern volatile u8 pp_acq; if (!pp_acq) { if (cur != p0) fl_want = (u8)p0; return; } }   /* (acquiring: P held still -- the scans measure its frame) */
            if (cur != p0) { fl_want = (u8)p0; fl_facc(); return; }
            fl_ffw(p0);
            return;
        }
#endif
        if (cur != p0) { fl_want = (u8)p0; return; }
        if (q == fl_seen) return;
        fl_seen = q;
        fl_pn = 0;                                         /* (motion: no probing meanwhile) */
        u32 t = fl_t, n = fl_trn, k = n - fl_crn;
        if (t < rd) {
            if (fl_cn0 && k >= 1u && k <= 2u) {
                s32 d = (s32)t - (s32)fl_ct;               /* (k reads' drift, mod a frame) */
                while (d > (s32)ft / 2) d -= (s32)ft;
                while (d <= -(s32)ft / 2) d += (s32)ft;
                fl_csum += d; fl_ck += k;
                fl_cd[fl_cdn++ & 127u] = d * 256 + (s32)k;
                if (fl_csn < FL_CALN) fl_cs[fl_csn++] = (s16)(d * 2 / (s32)k);   /* (2 x the drift a read: the median below) */
            }
            fl_cn0 = 1; fl_crn = n; fl_ct = t;
        }
        if (fl_csn >= FL_CALN) {
            /* (2026-12-14, V: the mean of the samples was ruled by their tails -- sd 40..170 ticks a sample (MOTION's latency, frames without
               motion), one wrap outlier ~600: 66.5 then 68.2 on one boot, the lock never acquired. The median of the per-read drift) */
            for (u32 i = 1; i < FL_CALN; i++) { s16 x = fl_cs[i]; u32 j = i; while (j && fl_cs[j - 1] > x) { fl_cs[j] = fl_cs[j - 1]; j--; } fl_cs[j] = x; }
            s32 med2 = ((s32)fl_cs[FL_CALN / 2 - 1] + (s32)fl_cs[FL_CALN / 2]) / 2;
            u32 f16 = (u32)(((s32)rd * 2 + med2) * 8 / (s32)nf);   /* (the frame at P p0, ticks x 16) */
            u32 q6 = f16 ? p0 * 64u * (rd * 16u / nf) / f16 : p0 * 64u;          /* (the P the read's share needs, x 64) */
            u32 pb = (q6 + 32u) >> 6;
            s32 o = (s32)pb - (s32)(p0 - (u32)(s32)fl_pbo);
            o = o > FL_PBMAX ? FL_PBMAX : o < -FL_PBMAX ? -FL_PBMAX : o;
            fl_pbo = (s8)o;
            fl_r = -((s32)q6 - (s32)pb * 64) * 1024;      /* (the fraction: + = frames earlier, so a P above the base is a negative rate) */
            fl_ravg = fl_r; fl_acc = 0; fl_n = 0; fl_plk = 0; fl_cpin = 0;
            fl_cq6 = q6; fl_cal = 1; fl_cals++;
            fl_cn0 = 0; fl_csum = 0; fl_ck = 0; fl_csn = 0;
        }
        return;
    }
#ifdef MOD_FLPLL
    /* ---- the PI loop (2026-12-14, plan/69 review). The phase: the newest MOTION edge's time (hardware-captured, hc_fix) folded into a frame,
       against the target. Each read with a new edge: the rate (the integrator, fl_r: + = frames earlier) += fl_ki x e, and the proportional
       share fl_kp x e goes into this read's modulator input; a read without one runs the rate alone. Normalised to the plant (a step a read
       moves the phase nf x 20 ticks): kp 273 = 0.25 of the error a read, ki 17 = kp^2 / 4 (damping ~1). No deadband, no bang-bang, no
       earliest-of-N (the capture's time is the edge's). fl_kp / fl_ki: 0 = these defaults (SWD-pokeable). */
    if (fl_moff & 4)
        return;
    {
        u32 q = fl_seq;
        if (q == fl_seen) {
            fl_pn = fl_pn < 0xFFFFu ? fl_pn + 1 : 0x8000u;
#ifdef FL_TAILSPI
            if ((fl_moff & 16u) && fl_pn >= FL_PSETTLE && fl_pause(ft, nf, p0, rd))
                return;
#endif
            fl_sd(p0);
            return;
        }
        fl_seen = q;
    }
    fl_pn = 0; fl_pref = 0; fl_pk = 0;
    {
        s32 e = (s32)(((fl_t % rd) * nf % rd) / nf) - (s32)fl_tgc;
        if (e > (s32)ft / 2) e -= (s32)ft;
        if (e < -(s32)ft / 2) e += (s32)ft;
        fl_e = e;
        fl_plk = (e < 0 ? -e : e) < (s32)ft / 8 ? (fl_plk < 0xFFFFu ? fl_plk + 1u : fl_plk) : 0u;
        u32 pin = fl_r >= FL_RMAX || fl_r <= -FL_RMAX;
        fl_cpin = pin ? fl_cpin + 1u : 0u;
        fl_cunl = !fl_plk ? fl_cunl + 1u : (fl_plk >= FL_LLK ? 0u : fl_cunl);
        if (fl_cpin >= FL_CPIN || fl_cunl >= FL_CUNL) { fl_cunl = 0; fl_cal = 0; fl_cpin = 0; fl_cn0 = 0; fl_csum = 0; fl_ck = 0; fl_csn = 0; }
        s32 kp = fl_kp ? (s32)fl_kp : 273, ki = fl_ki ? (s32)fl_ki : 17;
        s32 ec = e > (s32)ft / 3 ? (s32)ft / 3 : e < -(s32)ft / 3 ? -(s32)ft / 3 : e;   /* (a third of a frame: the far error saturates the step anyway) */
        if (!(fl_moff & 1)) {
            s32 r = fl_r + ki * ec;
            if (r <= -3 * 16384 && fl_pbo < FL_PBMAX) { fl_pbo++; r += 65536; fl_ravg += 65536; fl_pbm++; }   /* (the base follows the rate: the
                                                              modulator's range is +-1 step around it) */
            else if (r >= 3 * 16384 && fl_pbo > -FL_PBMAX) { fl_pbo--; r -= 65536; fl_ravg -= 65536; fl_pbm++; }
            fl_r = r > FL_RMAX ? FL_RMAX : r < -FL_RMAX ? -FL_RMAX : r;
            if ((e < 0 ? -e : e) < (s32)ft / 4 && fl_plk >= FL_LLK)
                fl_ravg = fl_ravg ? fl_ravg + (fl_r - fl_ravg) / FL_RAVG_N : fl_r;
        }
        fl_up = kp * ec;
        if (e > FL_DB || e < -FL_DB) fl_steer++;
        if (fl_plk >= 64u) { fl_mlk = 1; fl_trl = 1; }
        if (fl_trs < 2u) {                                 /* (the flight recorder: frozen 64 decisions after a held lock was lost for 32) */
            u32 i = fl_ti++;
            fl_tr[i & 255u][0] = rt_n << 16 | ((u32)e & 0xFFFFu);
            fl_tr[i & 255u][1] = ((u32)fl_r & 0xFFFFFF00u) | (u32)(u8)fl_cur;
            fl_tr[i & 255u][2] = (u32)(u8)fl_pbo << 24 | (u32)(u8)p0 << 16 | ((u32)(fl_acc >> 4) & 0xFFFFu);
            if (!fl_trs && fl_trl && fl_cunl >= 32u) { fl_trs = 1; fl_trend = i + 64u; }
            if (fl_trs == 1u && i == fl_trend) fl_trs = 2;
        }
    }
    fl_sd(p0);
}
#else
    if (cur != p0) {                                       /* (a steering read done, or the base just chosen: back to the base) */
        fl_want = (u8)p0;
        fl_facc();
        return;
    }
    if (fl_moff & 4)                                       /* (observe only: the base held, no steering; fl_log shows the raw drift) */
        return;
    u32 q = fl_seq;
    if (q == fl_seen) {                                    /* (no new edge: no motion; v3 holds the phase by the learned rate) */
        fl_pn = fl_pn < 0xFFFFu ? fl_pn + 1 : 0x8000u;     /* (no stop at 0xFFFF: odd, fl_pause's every-second-read test never passed again; 2026-12-10) */
#ifdef FL_TAILSPI
        if ((fl_moff & 16u) && fl_pn >= FL_PSETTLE && fl_pause(ft, nf, p0, rd)) /* (option B: 0x01:53's change as the reference; tail SPI work) */
            return;
#endif
        fl_ffw(p0);
        return;
    }
    fl_seen = q;
    fl_pn = 0; fl_pref = 0; fl_pk = 0;                     /* (motion: MOTION's edges again; the next pause takes a new reference) */
    s32 e = (s32)(((fl_t % rd) * nf % rd) / nf) - (s32)fl_tgc;
    if (e > (s32)ft / 2) e -= (s32)ft;
    if (e < -(s32)ft / 2) e += (s32)ft;
    /* (2026-12-10, first run: steering on every edge chased the edge interrupt's own latency (level 4: held behind the read, the SPI end, the
       tick, USB, up to ~20 us), 5190 steers in 8536 edges. A latency only makes an edge look later: the phase is the earliest of FL_NE
       edges; one decision a window; a step starts a new window (the next edges come after it landed)) */
    if (!fl_n || e < fl_min) fl_min = e;
    ++fl_n;
    /* (acquisition, 2026-12-10 onset recorder: 4 edges a decision and 2 steps at most re-locked at ~0.4 us a read with sparse edges (47 ms
       from 32 us off). A latency only makes an edge late: an early one beyond FL_FAR is real, acted on at once; a late one beyond it after 2) */
    if (!(fl_min < -FL_FAR || (fl_min > FL_FAR && fl_n >= 2) || fl_n >= FL_NE)) {
        fl_ffw(p0);                                        /* (2026-12-13: an edge read that does not decide yet still runs the rate -- most reads in motion;
                                                              they returned without it, and the rate only ran on decision and idle reads) */
        return;
    }
    e = fl_min;
    fl_n = 0;
    fl_e = e;
    fl_plk = (e < 0 ? -e : e) < (s32)ft / 8 ? (fl_plk < 0xFFFFu ? fl_plk + 1u : fl_plk) : 0u;   /* (decisions in lock in a row) */
    {                                                      /* (the rate pinned, or no lock: decisions in a row; a held lock with the rate free resets it) */
        u32 pin = fl_r >= FL_RMAX || fl_r <= -FL_RMAX;
        fl_cpin = pin ? fl_cpin + 1u : 0u;
        fl_cunl = !fl_plk ? fl_cunl + 1u : (fl_plk >= FL_LLK ? 0u : fl_cunl);
    }
    if (fl_cpin >= FL_CPIN || fl_cunl >= FL_CUNL) { fl_cunl = 0; fl_cal = 0; fl_cpin = 0; fl_cn0 = 0; fl_csum = 0; fl_ck = 0; fl_csn = 0; }   /* (pinned: the base is off again -- calibrate) */
    s32 sg = e > FL_DB ? 1 : e < -FL_DB ? -1 : 0;          /* (+1: the data ready later than wanted: frames earlier) */
    if (!(fl_moff & 1) && (e < 0 ? -e : e) < (s32)ft / 4 && fl_plk >= FL_LLK) {   /* (2026-12-14 tuning: and only from a held lock (FL_LLK decisions
                                                              in a row within 1/8 frame): off it the phase sweeps and the earliest of four reads early --
                                                              the rate ran to its cap and the lock never came back; off the lock the rate keeps its last
                                                              good value (the calibration's or the lock's) and the proportional step pulls in) */   /* (2026-12-14 plan/66: the rate learns only near the lock (|e| < a quarter frame).
                                                              Far off, the earliest edge can wrap around the frame while the phase sweeps and
                                                              read as the wrong sign -- the old runaway; the proportional step alone pulls in there.
                                                              This replaces the clamp around a fixed nominal: the nominal moves with the sensor's
                                                              clock, the clamp off by default) */
        s32 r = fl_r + sg * FL_KI;
        fl_r = r > FL_RMAX ? FL_RMAX : r < -FL_RMAX ? -FL_RMAX : r;
        if (fl_rclamp) {                                   /* (anti-windup, plan/61 s12, 2026-12-13: the rate the drift needs is known -- (P0 x 20 x nf - the
                                                              read) / (20 x nf) steps a read, +1/3 at 12k (both clocks crystals) -- so the learned rate
                                                              only trims within +-fl_rclamp / 64 step of it. Without it, a lock knocked out of phase
                                                              fell into a runaway: the earliest of FL_NE edges wraps to the frame's early end while the
                                                              phase sweeps, every decision says "early", the rate runs to -FL_RMAX (the wrong sign) and
                                                              the sweep never ends. 'A' [12] = 3, [8] the margin; 0: off) */
            s32 nom = (((s32)p0 * 20 * (s32)nf - (s32)rd) * 65536) / (20 * (s32)nf), d = (s32)fl_rclamp * 1024;
            fl_r = fl_r > nom + d ? nom + d : fl_r < nom - d ? nom - d : fl_r;
        }
        fl_ravg = fl_ravg ? fl_ravg + (fl_r - fl_ravg) / FL_RAVG_N : fl_r;  /* (plan/66: the long average, ~512 decisions (~0.2 s of motion), updated at each decision near
                                                              the lock: the phase held ~1 s in a pause needs the rate to a few 1/1000 step; 64 left ~1/100) */
        /* (2026-12-14, V: the base P was ceil(frame / 1.25 us); the sensor's step is 1.22..1.25 us with its clock (plan/66, ~3 % over hours),
           at 1.2189 the frame needs P ~68.4 against the base 67: the rate (one excursion a read at most) pinned at -FL_RMAX and the lock
           slipped (82.4 us frames). So when the rate passes 3/4 step one way, the base moves one step that way and the rate gives one step
           back: the rate trims within +-3/4 step around a base that follows the clock) */
        /* (v2, the same day: moved on fl_r it ran away -- the phase estimate (the earliest of FL_NE edges) reads early while the phase sweeps,
           the rate went negative, the base up, the frames longer, the sweep on: P 75, 88.9 us frames, the offset at its limit after 224 moves.
           Now only from a proven lock (FL_PBLK decisions in a row within an eighth of a frame) and on the long average; the count starts over
           after a move; +-FL_PBMAX steps (~4.5 % of the sensor's clock, plan/66 saw ~3 %)) */
#ifdef FL_PBMOVE                                          /* (2026-12-14 tuning: off -- with the calibration the base flipped 68 <-> 69 on the learned rate's noise) */
        if (fl_plk >= FL_PBLK) {
            if (fl_ravg <= -3 * 16384 && fl_pbo < FL_PBMAX) { fl_pbo++; fl_r += 65536; fl_ravg += 65536; fl_pbm++; fl_plk = 0; }
            else if (fl_ravg >= 3 * 16384 && fl_pbo > -FL_PBMAX) { fl_pbo--; fl_r -= 65536; fl_ravg -= 65536; fl_pbm++; fl_plk = 0; }
        }
#endif
    }
    if (!sg) {                                             /* (in lock: the learned rate still runs) */
        fl_ffw(p0);
        return;
    }
    u32 m = 1;
    if (!(fl_moff & 2)) {
        u32 step = nf * 20, ae = (u32)(e < 0 ? -e : e);    /* (a step: nf frames x 1.25 us = nf x 20 ticks) */
        m = (ae + step / 2) / step;
        u32 mx = ae > FL_FAR ? (fl_mfar ? fl_mfar : FL_MFAR) : FL_MMAX;   /* (fl_mfar: the far step's cap at run time, 'A' [12] = 2; 0 = FL_MFAR) */
        m = m < 1 ? 1 : m > mx ? mx : m;
    }
    fl_want = (u8)((s32)p0 - sg * (s32)m);
    fl_steer++;
    fl_facc();
}
#endif
static inline __attribute__((always_inline)) void fl_wr(volatile u32 *sp, volatile u8 *tx, u32 rx, u32 reg, u32 val)
{
    R32(0x5F938408) = 0x80;                                /* chip select down */
    tx[0] = (u8)(reg | 0x80); tx[1] = (u8)val;
    sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 2; sp[0x704 / 4] = rx; sp[0x708 / 4] = 2;
    sp[0x108 / 4] = 0;
    sp[0] = 1;                                             /* START */
    u32 i = 0;
    for (; i < 200 && !sp[0x108 / 4]; i++) { }             /* (END: 2 bytes at 8 MHz, ~2 us; each poll ~1 us, the global domain) */
#ifdef MOD_LATREC
    { extern volatile u32 fl_pmax, fl_to; if (i > fl_pmax) fl_pmax = i; if (i >= 200) fl_to++; }   /* (the END wait: worst polls, timeouts) */
#endif
    sp[0x108 / 4] = 0; (void)sp[0x108 / 4];
    sp[1] = 1;                                             /* STOP */
    R32(0x5F938404) = 0x80;                                /* chip select up */
    for (u32 i = 0; i < 5; i++) (void)sp[0x108 / 4];       /* (~5 us between writes: tSWW) */
}
static inline __attribute__((always_inline)) u32 fl_x1(volatile u32 *sp, volatile u8 *tx, u32 rx, u32 b)   /* (one polled byte; -> the byte read) */
{
    tx[0] = (u8)b;
    sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 1; sp[0x704 / 4] = rx; sp[0x708 / 4] = 1;
    sp[0x108 / 4] = 0;
    sp[0] = 1;                                             /* START */
    for (u32 i = 0; i < 200 && !sp[0x108 / 4]; i++) { }
    sp[0x108 / 4] = 0; (void)sp[0x108 / 4];
    sp[1] = 1;                                             /* STOP */
    return R8(rx);
}
static inline __attribute__((always_inline)) u32 fl_now(void) { R32(0x5F9A2044u) = 1; return R32(0x5F9A2544u); }   /* (the read timer, CC1) */
static inline __attribute__((always_inline)) void fl_us(u32 n) { u32 g = R32(0x5F99C770u); while (R32(0x5F99C770u) - g < n) { } }   /* (GRTC, 1 us) */
__attribute__((used)) volatile u32 fl_gl[8][4], fl_gln;   /* (the glitch recorder: spi_end_isr) */
__attribute__((used)) volatile u32 fl_late, fl_tbus;      /* (tail SPI work skipped as late; the read the tail last used the SPI in: FL_TAILSPI only) */
__attribute__((used)) volatile u32 fl_wd, fl_wdt;         /* (the SPI watchdog's recoveries; the read it last fired in: FL_TAILSPI only) */
#ifdef FL_TAILSPI
/* (the SPI from the tail (level 4): the burst's own transfer may still run (wait for it), its SPI-end interrupt (421, level 3) masked while ours
   run (their END would look like a burst's), the burst's TX bytes and DMA pointers put back after, 421's pend cleared, 421 back if it was on) */
static u32 fl_take(u32 need)                               /* -> 421's enable bit (+ 1: taken), 0: not now. need: ticks of SPI work it may still do */
{
    /* (2026-12-10, the user: "works for some time then just stops". The tail runs at level 4 and can start late (USB, the system clock at the
       same level); work running into the next read lets that read's burst start under it, its END pend masked and then cleared by fl_give:
       the read chain waits for it forever. The read timer says how long since the read: no SPI work that could reach the next one) */
    if (fl_now() + need + 480u > fl_rdc) { fl_late++; return 0; }
    HS_DISARM();                                           /* (plan/63: the bus back from the hardware start (or its burst finishing: waited for below)) */
    if (!a_load(0x230084CC)) {
        u32 t0 = fl_now();
        while (!a_load(0x230084CC) && fl_now() - t0 < 480u) { }
        if (!a_load(0x230084CC)) { fl_pd[1]++; return 0; }
    }
    if (R8(0x2300AAC7)) { fl_pd[2]++; return 0; }
    if (a_load(0x2300A8F4) == 1) { fl_pd[3]++; return 0; }
    if (!R8(0x2300AAC8)) { fl_pd[4]++; return 0; }
    u32 isr = 0xE000E100u + 4 * (421 / 32), bit = 1u << (421 % 32), was = R32(isr) & bit;
    R32(0xE000E180u + 4 * (421 / 32)) = bit;
    __asm volatile ("dsb; isb");
    a_set(0x230084CC, 0);
    return was | 1u;
}
static void fl_give(u32 h)
{
    if (R8(0x2300AAC7)) {                                  /* (a read started under us after all: its burst owns the SPI and its END pend; leave them) */
        if (h & (1u << (421 % 32))) R32(0xE000E100u + 4 * (421 / 32)) = 1u << (421 % 32);
        fl_late++;
        return;
    }
    volatile u32 *sp = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4), bit = 1u << (421 % 32);
    ((volatile u32 *)tx)[0] = 0x16; ((volatile u16 *)tx)[2] = 0; tx[6] = 0;
    sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 7; sp[0x704 / 4] = rx; sp[0x708 / 4] = 7;
    sp[0x108 / 4] = 0;
    R32(0xE000E280u + 4 * (421 / 32)) = bit;
    if (h & bit) R32(0xE000E100u + 4 * (421 / 32)) = bit;
    a_set(0x230084CC, 1);
}
__attribute__((used)) volatile u32 fl_twrites;
static u8 fl_wdn;
static void fl_wdog(void)                                  /* (2026-12-10, caught on the mouse: the SPI-free flag (0x230084CC) stuck at 0 and the read-in-flight byte
                                                              (0x2300AAC7) set, the reads firing on, no burst ever again: a burst whose END was lost. A burst takes
                                                              ~11 us; 16 tails (4 ms at 4 kHz) without the SPI free: the flags released, the reads resume) */
{
    /* (2026-12-10, v1 counted "busy when the tail looked": the tail normally runs while its read's burst is in flight (~78 % of tails), so 16
       in a row happened by chance, the watchdog stopped a live burst and the decode got half a burst: the user's teleports. Now: busy only if
       still busy after waiting for the burst (up to ~30 us), late enough in the read for any burst to be done) */
    if (fl_moff & 64u) return;                             /* ('Q' mode bit 6: the watchdog off) */
#ifdef MOD_HWSTART
    if (hs_state == 1 && !R32(0x5F9A5100u)) { fl_wdn = 0; return; }   /* (plan/63: armed, waiting for the compare: the bus is held by design) */
#endif
    if (a_load(0x230084CC)) { fl_wdn = 0; return; }
    u32 t0 = fl_now();
    while (!a_load(0x230084CC) && fl_now() - t0 < 480u) { }
    if (a_load(0x230084CC) || fl_now() < 960u) { fl_wdn = 0; return; }   /* (free after all, or too early in the read to judge) */
    if (++fl_wdn < 16) return;
    fl_wdn = 0;
    volatile u32 *sp = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
#ifdef MOD_HWSTART
    { u32 k = irq_lock(); sp[1] = 1; hs_release(); irq_unlock(k); }   /* (plan/63: no hardware start, chip select back to the GPIO) */
#endif
    sp[1] = 1;                                             /* (STOP whatever the SPIM holds) */
    sp[0x108 / 4] = 0;
    R32(0x5F938404) = 0x80;                                /* (chip select up) */
    R8(0x2300AAC7) = 0;
    a_set(0x230084CC, 1);
    fl_wd++;
    fl_wdt = rt_n;
}
static void fl_apply_tail(void)                            /* (2026-12-10: in a pause no burst ends in the fast SPI-end path (it runs only while reports carry
                                                              motion: 0x2300B20E / F), so fl_apply never ran and nothing the lock decided reached the sensor; the
                                                              tail writes P itself then) */
{
    u32 w = fl_want;
    if (!w || w == fl_cur || (!fl_cur && w == FL_PB)) { fl_want = 0; return; }
    u32 h = fl_take(400u);                                 /* (three 2-byte writes: ~25 us) */
    if (!h) return;                                        /* (kept for the next read) */
    volatile u32 *sp = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
    fl_wr(sp, tx, rx, 0x7F, 0x07);
    fl_wr(sp, tx, rx, 0x42, w);
    fl_wr(sp, tx, rx, 0x7F, 0x00);
    fl_give(h);
    fl_cur = (u8)w; fl_want = 0; fl_writes++; fl_twrites++; fl_tbus = rt_n;
}
static u32 fl_probe(u32 ft, u32 ws, u32 we, u32 rd)        /* -> the change's time after the read in ticks (+ 0: none), or 0 */
{
    fl_pd[0]++;                                            /* (diagnostics, 2026-12-10: [0] calls, [1..4] the guard's refusals (SPI busy, a read on, a command, no link),
                                                              [5] probes run, [6] samples in the last window, [7] the last value | the first << 8, [8] the window's start | end << 16) */
    u32 h = fl_take((we > ws ? we - ws : ft) + 400u);      /* (the window and the bank writes) */
    if (!h) return 0;
    fl_pd[5]++;
    volatile u32 *sp = (volatile u32 *)(uintptr_t)R32(0x23003B4C);
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
    fl_wr(sp, tx, rx, 0x7F, 0x01);
    if (!we) { ws = fl_now(); we = ws + ft + 160u; if (we > rd - 700u) we = rd - 700u; }   /* (no reference: a frame and 10 us from now, or to the read's end) */
    u32 t = fl_now(), got = 0;
    while (t + 40u < ws && t < we) t = fl_now();           /* (wait for the window: ~2.5 us early, one read's length) */
    R32(0x5F938408) = 0x80; (void)fl_x1(sp, tx, rx, 0x53); fl_us(2); u32 v0 = fl_x1(sp, tx, rx, 0); R32(0x5F938404) = 0x80;
    u32 tp = fl_now(), ns = 1, vl = v0;
    fl_pd[8] = (ws & 0xFFFF) | we << 16;
    if (we > fl_rdc - 700u) we = fl_rdc - 700u;
    while (tp < we) {
        fl_us(1);
        u32 tc = fl_now();
        R32(0x5F938408) = 0x80; (void)fl_x1(sp, tx, rx, 0x53); fl_us(2); u32 v = fl_x1(sp, tx, rx, 0); R32(0x5F938404) = 0x80;
        ns++; vl = v;
        if (v != v0) { got = (tp + tc) / 2u; break; }      /* (changed between the two reads' starts) */
        tp = tc;
    }
    fl_pd[6] = ns; fl_pd[7] = vl | v0 << 8;
    fl_wr(sp, tx, rx, 0x7F, 0x00);
    fl_give(h);
    fl_tbus = rt_n;
    return got ? got : 0;
}
#endif
#ifdef MOD_LATREC
__attribute__((used)) volatile u32 fl_pmax, fl_to, fl_adur, fl_adur_t, fl_adur_sum, fl_adur_n;   /* (fl_apply's writes: the END wait's worst
                                                              polls and timeouts; the run time's worst (us, GRTC) with its time, sum and count) */
#endif
__attribute__((used)) volatile u32 fl_decoys;              /* (decoy writes made: fl_moff bit 7) */
/* (the write guard, plan/61 s11, 2026-12-13: the sensor stalls for ~2.5 s on a P change; the captures (spilog --flags 3) put the last writes
   before each stall within ~10 us of a frame edge (MOTION). A write predicted to land within [-fl_glo, +fl_ghi] us of the edge's phase (the last
   MOTION edge, fl_t, modulo the frame; + fl_goff us for the 0x42 write's own place in fl_apply) waits for the next read. Shortening writes
   only, or every write (fl_gall). 'A' op (fw/mouse/settings_cmd.c); 0 / 0 = off (zero-init)) */
__attribute__((used)) volatile u8 fl_glo, fl_ghi, fl_gall, fl_goff;
__attribute__((used)) volatile u32 fl_gdef, fl_gchk;
static u8 fl_dpend;
/* (plan/67, 2026-12-14: the probe's transfers made cheaper, flags bit 4. The slow ones (fl_wr / fl_x1) cost 12.8 us a bank write and ~19 us
   a read, mostly reads of the global domain (~1 us each: the END polls, a read-back of the END clear, STOP, fl_wr's tSWW spun as 5 register
   reads). Here: no STOP after END (the SPIM is idle after END), no read-back, the waits the sensor needs (tSWW 5 us after a write, tSRAD
   2 us address -> data, tSRR/tSRW 2 us after a read) counted in core cycles (a subs/bne loop, calibrated on the rig: ~6 cycles an iteration
   at 320 MHz, sized 20 % long). Measured by the chip-select falls; the values checked against the slow path's) */
static inline __attribute__((always_inline)) void fx_wait(u32 us)
{
    u32 n = us * 64u;                                      /* (V 2026-12-14: 160 an us gave ~3x the wait: ~6 cycles an iteration;
                                                              64 an us: ~1.2x, never short) */
    __asm volatile ("1: subs %0, %0, #1\n\t" "bne 1b" : "+r"(n) :: "cc");
}
static inline __attribute__((always_inline)) void fx_xfer(volatile u32 *sp, volatile u8 *p, u32 n, u32 rx)
{
    sp[0x73C / 4] = (u32)(uintptr_t)p; sp[0x740 / 4] = n; sp[0x704 / 4] = rx; sp[0x708 / 4] = n;
    sp[0] = 1;                                             /* START (END cleared by the last transfer) */
    for (u32 i = 0; i < 200 && !sp[0x108 / 4]; i++) { }
    sp[0x108 / 4] = 0;
}
static inline __attribute__((always_inline)) void fx_wr(volatile u32 *sp, volatile u8 *tx, u32 rx, u32 reg, u32 val)
{
    tx[0] = (u8)(reg | 0x80); tx[1] = (u8)val;
    R32(0x5F938408) = 0x80;
    fx_xfer(sp, tx, 2, rx);
    R32(0x5F938404) = 0x80;
    fx_wait(5);                                            /* (tSWW / tSWR) */
}
static inline __attribute__((always_inline)) u32 fx_rd(volatile u32 *sp, volatile u8 *tx, u32 rx, u32 reg)
{
    tx[0] = (u8)(reg & 0x7F); tx[1] = 0;
    R32(0x5F938408) = 0x80;
    fx_xfer(sp, tx, 1, rx);
    fx_wait(2);                                            /* (tSRAD) */
    fx_xfer(sp, tx + 1, 1, rx);
    u32 v = R8(rx);
    R32(0x5F938404) = 0x80;
    fx_wait(2);                                            /* (tSRR / tSRW) */
    return v;
}
#ifdef MOD_SPILOG
/* (plan/61 s11, 2026-12-13, SPILOG flags bit 2: the frame register 0x01:53 -- it takes a new value once a frame (plan/57 option B) -- read in the
   lock's own SPI slot after the burst: every read while the motion has stopped (SLH->still), every 32nd otherwise; logged (kind 7) when it
   changes and every 64th sample. In a stall: still changing = the frames run, the motion engine is stuck; constant = the frame timer stopped) */
static u32 sl_pk, sl_pv1, sl_same;
static void sl_dump7(volatile u32 *sp, volatile u8 *tx, u32 rx, u32 tag)   /* (flags bit 3: bank 7's 0x40..0x53 read back, kind 8: the frame
                                                              timing block stock's init writes (0x42 = P); tag 1 normal motion, 2 in a stall) */
{
    fl_wr(sp, tx, rx, 0x7F, 0x07);
    for (u32 r = 0x40u; r <= 0x53u; r++) {
        R32(0x5F938408) = 0x80; (void)fl_x1(sp, tx, rx, r); fl_us(2); u32 v = fl_x1(sp, tx, rx, 0); R32(0x5F938404) = 0x80;
        fl_us(1);
        sl_put(8u << 28 | tag << 20 | 7u << 16 | r << 8 | v);
    }
    fl_wr(sp, tx, rx, 0x7F, 0x00);
}
static void sl_probe(u32 spim)
{
    if (!SL_ON || !(SLH->pad[4] & 4u) || SLH->frozen) return;
    u32 k = ++sl_pk;
    if ((SLH->pad[4] & 16u) ? (k & 7u) != 0u : (!SLH->still && (k & 31u))) return;   /* (fast mode (plan/67): every 8th read, still or not: every read
                                                              -- the still flag stuck on in link mode -- broke the lock (45..130 us each, before fl_apply's writes)) */
    if (R8(0x2300AAC7) || a_load(0x2300A8F4) == 1 || !R8(0x2300AAC8)) return;
#ifdef MOD_SPIOWN
    if (paw_bank) return;
#endif
#ifdef MOD_HWSTART
    hs_release();
#endif
    if (!SPI_TAKE()) return;
    volatile u32 *sp = (volatile u32 *)(uintptr_t)spim;
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
    u32 t, v, v2 = 0x100u, fast = SLH->pad[4] & 16u;
    if (fast) {                                            /* (flags bit 4: the cheap transfers, two reads back to back: their falls time one read) */
        fx_wr(sp, tx, rx, 0x7F, 0x01);
        {                                                  /* (plan/67, 2026-12-14: the start stepped through a frame, 7 us more each probe (0..84 us
                                                              late), so with the phase locked the two reads' "changed between" against the start time
                                                              places the change; bounded well before the next read) */
            u32 t0 = fl_now(), off = (sl_pk % 13u) * 112u;
            if (t0 + off + 1600u < fl_rdc) { while (fl_now() - t0 < off) { } }
        }
        t = fl_now();
        v = fx_rd(sp, tx, rx, 0x53);
        v2 = fx_rd(sp, tx, rx, 0x53);
        fx_wr(sp, tx, rx, 0x7F, 0x00);
    } else {
        fl_wr(sp, tx, rx, 0x7F, 0x01);
        t = fl_now();
        R32(0x5F938408) = 0x80; (void)fl_x1(sp, tx, rx, 0x53); fl_us(2); v = fl_x1(sp, tx, rx, 0); R32(0x5F938404) = 0x80;
        fl_wr(sp, tx, rx, 0x7F, 0x00);
    }
    sl_same = (v + 1u == sl_pv1 && SLH->still) ? sl_same + 1u : 0u;
    if (SLH->pad[4] & 8u) {
        if (!(SLH->pad[5] & 1u) && !SLH->still && k > 4096u) { SLH->pad[5] |= 1u; sl_dump7(sp, tx, rx, 1u); }   /* (the baseline, once) */
        else if (!(SLH->pad[5] & 2u) && sl_same == 8u) { SLH->pad[5] |= 2u; sl_dump7(sp, tx, rx, 2u); }        /* (in the stall, once) */
    }
    ((volatile u32 *)tx)[0] = 0x16; ((volatile u16 *)tx)[2] = 0; tx[6] = 0;   /* (the burst's TX bytes and pointers as fl_apply leaves them) */
    sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 7; sp[0x704 / 4] = rx; sp[0x708 / 4] = 7;
    sp[0x108 / 4] = 0;
    R32(0xE000E280u + 4 * (421 / 32)) = 1u << (421 % 32);
    a_set(0x230084CC, 1);
    if (fast || v + 1u != sl_pv1 || !(k & 63u)) {
        u32 us = t / 16u;
        sl_put(7u << 28 | (us > 0xFFFu ? 0xFFFu : us) << 16 | (SLH->still ? 0x8000u : 0u) | 0x53u << 8 | v);
        if (fast) sl_put(7u << 28 | (us > 0xFFFu ? 0xFFFu : us) << 16 | (SLH->still ? 0x8000u : 0u) | 0x54u << 8 | (v2 & 0xFFu));   /* (the second read) */
    }
    sl_pv1 = v + 1u;
}
#endif
#ifdef MOD_PURESYNC
/* ---- PureSync (2026-12-14, KO1_MOUSE_PURESYNC=1; after the Beast X V2 firmware's "PureSync": out/analysis notes in plan/68). Instead of steering
   the frame's length (the frame lock), one sensor register is written at a set time after the read, in the read chain's own slot (the SPI end:
   the burst done, the bus taken, polled transfers, 421's END pend cleared before the bus goes back: sl_probe's pattern). If that write
   restarts the sensor's frame, the frames then end at a fixed time before the next read. ps_every 0 = off (the boot's); while on, the lock
   hands off (fl_decide). Set by the debug channel's 'Z' 5 (bank, register, value) and 6 (every N reads, the offset after the read in us). */
__attribute__((used)) volatile u8 ps_bank, ps_reg, ps_val, ps_every, ps_off, ps_val2;   /* (ps_val2: a second value written right after (0: none):
                                                              a mode change, e.g. 0:40 0x03 -> 0x83, rest allowed then off) */   /* (zero-init (plan/42: no .cdata): register 0 (the product ID, read only)
                                                              = the default bank 0, 0x40 = 0x83; offset 0 = 40 us) */
__attribute__((used)) volatile u32 ps_n, ps_late, ps_skip, ps_t;  /* (writes made; late (the slot started after the offset: skipped); refused (the bus,
                                                              a command, a bank sequence open); the last write's time after the read, ticks) */
static u8 ps_k;
#ifdef MOD_SPILOG
/* (plan/68 the idle trick's test, 'Z' 8: armed (ps_test 1), the next read's slot writes the register (0:40 = 0x83 by default: out of rest)
   at ps_off us, then reads 0x01:53 back to back to ~200 us after the read: ps_tb[] = value << 24 | ticks after the read (the write's own
   time in ps_t); ps_test 2 = done. A restart puts the first change at a fixed time after the write, trial after trial) */
__attribute__((used)) volatile u8 ps_test;
__attribute__((used)) volatile u32 ps_tb[64], ps_tn;   /* (value << 24 | ticks after the wake's read, the later reads' samples at + k x the read period) */
static u8 ps_tk;
#endif
static void ps_slot(u32 spim)
{
#ifdef MOD_SPILOG
    if (ps_test == 1 || ps_test == 3) {                    /* (1: the wake and its read's samples; 3: the next reads' samples, to ~2 ms after) */
        if (R8(0x2300AAC7) || a_load(0x2300A8F4) == 1 || !R8(0x2300AAC8) || paw_bank) return;
#ifdef MOD_HWSTART
        hs_release();
#endif
        if (!SPI_TAKE()) return;
        volatile u32 *sp = (volatile u32 *)(uintptr_t)spim;
        volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
        u32 rx = R32(0x230084C4), reg = ps_reg & 0x7Fu, val = ps_val, bank = ps_bank, tgt = (u32)(ps_off ? ps_off : 40u) * 16u;
        if (!reg) { bank = 0; reg = 0x40; val = 0x83; }
        u32 n = ps_tn, base;
        if (ps_test == 1) {
            if (bank) fx_wr(sp, tx, rx, 0x7F, bank);
            while (fl_now() < tgt) { }
            ps_t = fl_now();
            fx_wr(sp, tx, rx, reg, val);
            n = 0; ps_tk = 0;
        }
        base = (u32)ps_tk * fl_rdc;
        fx_wr(sp, tx, rx, 0x7F, 0x01);
        while (n < 64u && fl_now() + 700u < fl_rdc) { u32 t = fl_now(); u32 v = fx_rd(sp, tx, rx, 0x53); ps_tb[n++] = v << 24 | ((t + base) & 0xFFFFFFu); }
        ps_tn = n;
        fx_wr(sp, tx, rx, 0x7F, 0x00);
        ((volatile u32 *)tx)[0] = 0x16; ((volatile u16 *)tx)[2] = 0; tx[6] = 0;
        sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 7; sp[0x704 / 4] = rx; sp[0x708 / 4] = 7;
        sp[0x108 / 4] = 0;
        R32(0xE000E280u + 4 * (421 / 32)) = 1u << (421 % 32);
        a_set(0x230084CC, 1);
        ps_test = ++ps_tk >= 8u || n >= 64u ? 2 : 3;
        return;
    }
#endif
    u32 every = ps_every;
    if (!every || ++ps_k < every) return;
    ps_k = 0;
    if (R8(0x2300AAC7) || a_load(0x2300A8F4) == 1 || !R8(0x2300AAC8)) { ps_skip++; return; }
#ifdef MOD_SPIOWN
    if (paw_bank) { ps_skip++; return; }
#endif
    u32 bank = ps_bank, reg = ps_reg & 0x7Fu, val = ps_val, tgt = (u32)(ps_off ? ps_off : 40u) * 16u;
    if (!reg) { bank = 0; reg = 0x40; val = 0x83; }
    if (tgt + 640u > fl_rdc) { ps_late++; return; }        /* (the write and the bank's return must end ~40 us before the next read) */
#ifdef MOD_HWSTART
    hs_release();
#endif
    if (!SPI_TAKE()) { ps_skip++; return; }
    volatile u32 *sp = (volatile u32 *)(uintptr_t)spim;
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
    if (bank) fl_wr(sp, tx, rx, 0x7F, bank);
    u32 t = fl_now();
    if (t > tgt) ps_late++;                                 /* (written at once: counted late) */
    else while ((t = fl_now()) < tgt) { }
    fl_wr(sp, tx, rx, reg, val);
    if (ps_val2) fl_wr(sp, tx, rx, reg, ps_val2);
    ps_t = t;
    if (bank) fl_wr(sp, tx, rx, 0x7F, 0x00);
    ((volatile u32 *)tx)[0] = 0x16; ((volatile u16 *)tx)[2] = 0; tx[6] = 0;   /* (the burst's TX bytes and pointers as fl_apply leaves them) */
    sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 7; sp[0x704 / 4] = rx; sp[0x708 / 4] = 7;
    sp[0x108 / 4] = 0;
    R32(0xE000E280u + 4 * (421 / 32)) = 1u << (421 % 32);
    a_set(0x230084CC, 1);
    ps_n++;
}
#endif
#ifdef MOD_PPROBE
/* ---- plan/67 the pause probe (2026-12-14, KO1_FL_PPROBE=1; off at run time until 'Z' 10). In a pause (no MOTION edge for FL_PSETTLE reads)
   the sensor's clock wanders +-20..40 us per 0.33 s (the LED_P tap): the flywheel holds ~0.2 s. Here, every pp_every reads, in the read
   chain's slot: 0x01:53 (a new value once a frame, ~47 us after the flash) read at ref - L and at ref (ref: where it changes while locked,
   ~115 us after the read, V); changed between = the frame early -> P + 1 for this read, else late -> P - 1 (one stable point: the change at
   ref), and the flywheel's rate average nudged the same way. Bank 1 and back, the burst's TX bytes / pointers / END pend restored */
__attribute__((used)) volatile u8 pp_every, pp_ref, pp_l;   /* (every N reads: 0 = 4 (on from boot), 255 = off; ref and L in us, 0 = 128 / 20) */
__attribute__((used)) volatile u32 pp_n, pp_early, pp_late, pp_skip;
__attribute__((used)) volatile u32 pp_log[16][2];          /* (the last probes: v0 << 24 | v1 << 16 | t1; the two reads' start times after the read, ticks) */
static u8 pp_k;
/* (v5..v10 ran the probe in its own level-5 interrupt (IRQ 41) to keep the busy-wait off the tail; it broke the driver on some boots: v11 is
   back in the slot, see pp_due) */
static u32 pp_seq, pp_n0;
#define PP_KF 64                                           /* (the rate's step a probe: 1/1024 step; the phase's is one step: a type-2 bang-bang loop, the
                                                              frequency ~1/256 of the phase gain, settling in ~256 probes) */
#define PP_CALN 512                                        /* (probes without a base move before the idle lock counts as calibrated: ~2 s at every 4) */
static void pp_body(void);
__attribute__((used)) volatile u32 pp_hist[16], pp_hn;   /* (acquisitions (1 << 28 | P now << 16 | q6) and losses (2 << 28 | pin << 24 | slip << 25 | base << 16 | early count << 8 | probes)) */
#ifdef MOD_FLPLL
#define PP_W 28                                            /* (us each side of the reference: the scan's window) */
#define PP_MISS 8
#define PP_RN 4
#define PP_GOOD 64
extern volatile u8 pp_rn, pp_acq;
extern volatile u32 pp_good;
#endif
static void pp_due(void)
{
    u32 every = pp_every == 255u ? 0u : pp_every ? pp_every : 4u;   /* (on from boot in probe builds: 0 (zero-init) = every 4; 255 = off) */
#ifdef PP_BOOTOFF
    if (!pp_every) every = 0;                              /* (isolation build: off unless 'Z' 10 sets it) */
#endif
    if (!every || !fl_on || fl_lab || fl_pn < FL_PSETTLE) { pp_k = 0; return; }
    if (R8(R32(0x230084C4) + 1u) & 0x80u) { pp_k = 0; return; }   /* (2026-12-14: this read's burst has motion: no probe -- its level-5 work would
                                                              hold the thread that sends the first motion; the user: not at the cost of initial motion) */
#ifdef MOD_FLPLL
    if (fl_mlk && pp_acq) { fl_mlk = 0; pp_rn = 0; }        /* (a pause after a locked motion: where the change sits now is the reference) */
    if (pp_acq && pp_rn >= PP_RN && fl_cal && pp_good >= PP_GOOD && every < 16u && !pp_every) every = 16u;   /* (held: every 16 reads) */
#endif
    if (++pp_k < every) return;
    pp_k = 0;
    pp_seq = fl_seq;
    /* (v11, V 2026-12-14: the probe in its own level-5 interrupt (v5..v10) could be preempted mid-sequence (bank 1 held, the hardware start
       re-armed under it): bad bursts, stock's driver restart never completing -- the mouse dead on several boots. Back in the SPI-end slot (v4:
       never one failure), and the click delay solved here instead: on a probe read the slot runs the click core's step and the wheel first
       (they ran in read_isr at this level before the tail existed), so the tail finds them done and nothing waits behind the probe) */
#ifdef MOD_RTAIL
#ifdef MOD_CLICK
    if (rt_ck) { rt_ck = 0; ck_tail(); }
#endif
    if (rt_wh) { rt_wh = 0; EXT(0x0E06A9C4, void (*)(u32))(0); }
#endif
    pp_body();
}
/* (v8, 2026-12-14, V: the bang-bang probe alone can't acquire: its pull-in is ~0.25 unit (one 3.66 us step per probe), while at boot the base
   is ~1.4 units off -- the phase slipped, the early / late answers became a biased coin and the frequency integrator walked away (base +4,
   P 72, three boots). So a frequency detector first: ACQUIRE (P held, no flywheel steps): each probe scans a whole frame (0x01:53 read back
   to back, ~17 us apart, to ~190 us after the read) for its change; the change's move between scans k reads apart (mod a frame) / k = the
   drift a read = nf x frame - read; the median of PP_ACQN gives the frame, the base and the rate's fraction (+-0.1..0.15 unit, inside the
   tracking's pull-in). TRACK: the bang-bang probe (phase step + 1/1024 frequency nudges, the base at +-3/4); calibrated after PP_CALN
   probes. Back to ACQUIRE when the rate pins at its cap PP_LOSS probes in a row) */
#define PP_ACQN 32
#define PP_LOSS 64
__attribute__((used)) volatile u8 pp_acq;                 /* (0 acquire (boot), 1 track) */
__attribute__((used)) volatile u32 pp_scans, pp_acqs, pp_acq_q6, pp_lost, pp_rej;
static s16 pp_sd[PP_ACQN];
__attribute__((used)) volatile u8 pp_scanmode, pp_pass;
__attribute__((unused)) static u32 pp_q6p;  /* (1: the scan-meter tracking; the acquisition's pass) */
#ifdef MOD_FLPLL
__attribute__((used)) volatile u32 pp_rf, pp_rfs, pp_good;  /* (the reference (ticks after the read; 0: the build's), times re-referenced; scans in lock in a row) */
__attribute__((used)) volatile s32 pp_e;
static u32 pp_r0, pp_miss;
static s32 pp_rs;
__attribute__((used)) volatile u8 pp_rn;                  /* (PP_RN: referenced; below: re-referencing (the motion's end sets 0)) */
#endif
#endif
static u8 pp_sn, pp_sc_ok, pp_pin;
static s8 pp_pbo_acq;                                      /* (the base the acquisition set: tracking may move it +-1 only) */
static u16 pp_wn, pp_we;                                   /* (the slip window: probes, early ones) */
#define PP_WIN 256
static u32 pp_sc_prev, pp_sc_prd;
static inline __attribute__((always_inline)) void pp_bus_back(volatile u32 *sp, volatile u8 *tx, u32 rx)
{
    fx_wr(sp, tx, rx, 0x7F, 0x00);
    ((volatile u32 *)tx)[0] = 0x16; ((volatile u16 *)tx)[2] = 0; tx[6] = 0;
    sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 7; sp[0x704 / 4] = rx; sp[0x708 / 4] = 7;
    sp[0x108 / 4] = 0;
    R32(0xE000E280u + 4 * (421 / 32)) = 1u << (421 % 32);
    a_set(0x230084CC, 1);
}
#ifdef MOD_FLPLL
/* (one scan for 0x01:53's change: the bank write and the stale read, a dithered start (0..one read's spacing earlier), back-to-back reads from ts
   to te; -> the change's time + 1 (between the two reads' starts, confirmed by a third), 0: none in the window. The bus is the caller's to
   have checked; taken and given back here) */
static u32 pp_scan(volatile u32 *sp, volatile u8 *tx, u32 rx, u32 now, u32 ts, u32 te, u32 ft)
{
    (void)now; (void)ft;
    if (!SPI_TAKE()) { pp_skip++; return 0; }
#ifdef MOD_HWSTART
    hs_release();
#endif
    fx_wr(sp, tx, rx, 0x7F, 0x01);
    (void)fx_rd(sp, tx, rx, 0x53);
    u32 dz = ((pp_scans * 2654435761u) >> 23) * 272u >> 9;
    pp_scans++;
    u32 st = ts > dz ? ts - dz : 0u;
    while (fl_now() < st) { }
    u32 tp = fl_now(), vp = fx_rd(sp, tx, rx, 0x53), c = 0;
    while (fl_now() < te) {
        u32 tc = fl_now(), v = fx_rd(sp, tx, rx, 0x53);
        if (v != vp) {
            if (fx_rd(sp, tx, rx, 0x53) == v) c = (tp + tc) / 2u + 1u;
            break;
        }
        tp = tc; vp = v;
    }
    pp_bus_back(sp, tx, rx);
    return c;
}
static void pp_body(void)
{
    u32 spim = R32(0x23003B4C);
    if (fl_seq != pp_seq) { pp_skip++; return; }          /* (a MOTION edge since it was pended: motion starting -- out of its way) */
    if (fl_cal && !pp_acq) pp_acq = 1;                     /* (calibrated by the motion: track) */
    if (R8(0x2300AAC7) || a_load(0x2300A8F4) == 1 || !R8(0x2300AAC8) || paw_bank || !a_load(0x230084CC)) { pp_skip++; return; }
    u32 rd = fl_rdc, nf = fl_nfc ? fl_nfc : 3u, ft = rd / nf, now = fl_now();
    volatile u32 *sp = (volatile u32 *)(uintptr_t)spim;
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
    if (!pp_acq) {                                         /* ---- ACQUIRE: scan a frame for the change */
        u32 bound = rd - 700u - 240u;                      /* (the last read's start: its ~17 us, the bank's return, done ~44 us before the next read) */
        if (now + 240u + 300u + 640u > bound) { pp_skip++; return; }        /* (less than ~40 us left to scan: the next one (a scan that misses the change counts as none)) */
        /* (v10, V 2026-12-14: hs_release before SPI_TAKE disabled the SPIM (to rewire PSEL.CSN) while a preempted thread's blocking transfer could
           still be in flight -- at level 5 this interrupt can preempt one, unlike the SPI-end slot: its END lost, the sensor worker blocked for good
           with 0x2300A8F4 set, no bursts, the mouse dead on 2 of 3 boots. The bus first (plan/59: nobody touches the SPIM without it), then the
           release) */
        if (!SPI_TAKE()) { pp_skip++; return; }
#ifdef MOD_HWSTART
        hs_release();
#endif
        fx_wr(sp, tx, rx, 0x7F, 0x01);
        (void)fx_rd(sp, tx, rx, 0x53);                     /* (v9, V: the first read after the bank switch is stale -- every scan "found" its change at once,
                                                              the drift 0, P exactly the base: thrown away) */
        {   /* (v13, V 2026-12-14: the scans sample on a ~17 us grid from about the same point after each read: a small drift (a re-acquisition
               from a base already near: ~5 us between scans) snapped to the same grid point -- drift 0, "P 68.00" 70..84 times a boot, tracking
               slipping on it. Dithered: each scan starts 0..17 us later (pseudo-random), and the estimate is a trimmed mean below) */
            u32 dz = (pp_scans * 2654435761u) >> 23;      /* (0..511 ticks: Knuth's multiplicative hash of the count) */
            dz = dz * 272u >> 9;                           /* (0..271 ticks, one read's length) */
            u32 t0 = fl_now();
            while (fl_now() - t0 < dz) { }
        }
        u32 tp = fl_now(), vp = fx_rd(sp, tx, rx, 0x53), c = 0;
        while (fl_now() < bound) {
            u32 tc = fl_now(), v = fx_rd(sp, tx, rx, 0x53);
            if (v != vp) {
                if (fx_rd(sp, tx, rx, 0x53) == v) c = (tp + tc) / 2u + 1u;   /* (confirmed by the next read: the change between the two starts; + 1: 0 = none) */
                break;
            }
            tp = tc; vp = v;
        }
        pp_bus_back(sp, tx, rx);
        pp_scans++;
        u32 n = rt_n;
        if (!c) { pp_sc_ok = 0; return; }
        u32 cm = (c - 1u) % ft;
        if (pp_sc_ok && n - pp_sc_prd >= 1u && n - pp_sc_prd <= 4u) {   /* (v14, V: pairs up to 8 reads apart wrapped -- ~1.4 units off the drift is
                                                              ~5 us a read, 41 us over 8 = half a frame: P 63.9 / 65.2 / 70.5 acquired. Consecutive probes only) */
            s32 d = (s32)cm - (s32)pp_sc_prev;
            while (d > (s32)ft / 2) d -= (s32)ft;
            while (d <= -(s32)ft / 2) d += (s32)ft;
            pp_sd[pp_sn++] = (s16)(d * 16 / (s32)(n - pp_sc_prd));   /* (the drift a read, ticks x 16) */
        }
        pp_sc_ok = 1; pp_sc_prev = cm; pp_sc_prd = n;
        if (pp_sn >= PP_ACQN) {
            for (u32 i = 1; i < PP_ACQN; i++) { s16 x = pp_sd[i]; u32 j = i; while (j && pp_sd[j - 1] > x) { pp_sd[j] = pp_sd[j - 1]; j--; } pp_sd[j] = x; }
            s32 d16 = 0;                                   /* (the trimmed mean of the middle half: unbiased over the dither, outliers cut) */
            for (u32 i = PP_ACQN / 4; i < PP_ACQN - PP_ACQN / 4; i++) d16 += pp_sd[i];
            d16 /= (s32)(PP_ACQN / 2);
            u32 p0 = fl_p0c ? fl_p0c : FL_PB;
            u32 f16 = (u32)(((s32)rd * 16 + d16) / (s32)nf);            /* (the frame at P p0, ticks x 16) */
            u32 q6 = f16 ? p0 * 64u * (rd * 16u / nf) / f16 : p0 * 64u;  /* (the P the read's share needs, x 64) */
            u32 pb = (q6 + 32u) >> 6;
            s32 o = (s32)pb - ((s32)p0 - (s32)fl_pbo);
            pp_sn = 0; pp_sc_ok = 0;
            pp_hist[pp_hn++ & 15u] = 1u << 28 | (u32)(fl_cur & 0xFFu) << 16 | (q6 & 0xFFFFu);   /* (1: an acquisition's result, P at the time) */
#ifdef MOD_FLPLL
            /* (v6, V 2026-12-14: the sensor's clock differs by boot more than nominal +-2 allows -- one boot read 70.2 sixteen times (spread
               +-0.2), rejected for ever; another 69.48. Accepted instead: two acquisitions in a row within 0.3 unit (a bad one does not repeat),
               anywhere in the base's +-FL_PBMAX) */
            {
                u32 pv = pp_q6p, dq = q6 > pv ? q6 - pv : pv - q6;
                u32 ok = pv && dq <= 19u && o <= FL_PBMAX && o >= -FL_PBMAX;
                if (!ok) { pp_q6p = q6; pp_rej++; return; }
                pp_q6p = 0;
                q6 = (q6 + pv) / 2u;                       /* (the two's mean) */
                pb = (q6 + 32u) >> 6;
                o = (s32)pb - ((s32)p0 - (s32)fl_pbo);
            }
#else
            if (o > 2 || o < -2) { pp_rej++; return; }
#endif
            /* (v14: outside nominal +-2 units (65..69 at 12k, all the clocks seen): a bad measurement -- the
                                                              tracking would lock to a harmonic of it (a slip of one frame per probe looks in phase): again) */
            fl_pbo = (s8)o;
            fl_ravg = fl_r = -((s32)q6 - (s32)pb * 64) * 1024;
            fl_acc = 0; pp_acq_q6 = q6; pp_acqs++; pp_acq = 1; pp_n0 = pp_n; pp_pin = 0; pp_pbo_acq = fl_pbo; pp_wn = 0; pp_we = 0;
#ifdef MOD_FLPLL
            fl_cal = 1; fl_cals++; fl_cq6 = 0; fl_plk = 0; fl_cpin = 0; fl_cunl = 0; pp_good = 0; pp_miss = 0;   /* (the PI removes the rest: motion may come at once) */
#endif
            pp_sn = 0; pp_sc_ok = 0;
        }
        return;
    }
#ifdef MOD_FLPLL
    /* ---- TRACK (MOD_FLPLL, 2026-12-14): a phase meter feeding the motion loop's PI. A window of +-PP_W around where the change is expected
       (the reference: pp_rf, ticks after the read, mod a frame) is scanned (dithered start, as the acquisition); the change's time minus the
       reference is the phase error in ticks -- the same quantity as the motion loop's e (a later change = later frames = + = steer to
       shorter). The rate (fl_ravg in a pause, fl_r follows it) += ki x e, the proportional share into this read's modulator (fl_up).
       The acquisition's bias (its drift over-read by ~20 % of the distance from the base, V) is the integrator's to remove: no slip guards,
       no base walk -- the base moves only to keep the rate inside +-3/4 step (the modulator's range). Lost (acquire again): PP_MISS scans in a
       row without the change in the window, or the rate pinned. The reference: the build's default until a pause follows a locked motion,
       then the change's place in that pause's first PP_RN scans (where the motion loop held the frames) */
    if (pp_scanmode) {                                     /* (off by default, v4 V: the scanned change's time jumped ~30 us between scans that P could not
                                                              explain -- 0x01:53 may change more than once a frame; the bang-bang below for now) */
        u32 rf = pp_rf ? pp_rf : (u32)(pp_ref ? pp_ref : 128u) * 16u;
        if (pp_rn < PP_RN) {                               /* (re-referencing after a locked motion: wide scans, the phase not steered) */
            u32 c = pp_scan(sp, tx, rx, now, now + 240u + 300u + 160u, rd - 700u - 240u, ft);
            if (!c) return;
            u32 cm = (c - 1u) % ft;
            if (!pp_rn) pp_rs = 0;
            else { s32 d = (s32)cm - (s32)pp_r0; while (d > (s32)ft / 2) d -= (s32)ft; while (d <= -(s32)ft / 2) d += (s32)ft; pp_rs += d; }
            if (!pp_rn) pp_r0 = cm;
            if (++pp_rn == PP_RN) { s32 r = (s32)pp_r0 + pp_rs / (PP_RN - 1); pp_rf = (u32)((r % (s32)ft + (s32)ft) % (s32)ft); pp_rfs++; }
            return;
        }
        u32 W = PP_W * 16u;
        u32 t1 = rf % ft;
        while (t1 < now + 240u + 300u + 160u + W) t1 += ft;  /* (the first instance whose window the bank write and the throwaway read can still make) */
        if (t1 + W + 700u + 240u > rd) { pp_skip++; return; }
        u32 c = pp_scan(sp, tx, rx, now, t1 - W, t1 + W, ft);
        pp_n++;
        if (!c) {
            if (++pp_miss >= PP_MISS) { pp_acq = 0; pp_lost++; pp_miss = 0; pp_sn = 0; pp_sc_ok = 0; fl_cal = 0; pp_hist[pp_hn++ & 15u] = 2u << 28 | 0x3u << 24; }
            return;
        }
        pp_miss = 0;
        s32 e = (s32)(c - 1u) - (s32)t1;
        pp_e = e;
        { u32 i = pp_n & 15u; pp_log[i][0] = (u32)e; pp_log[i][1] = t1; }
        if (e < 0) pp_early++; else pp_late++;
        s32 kp = fl_kp ? (s32)fl_kp : 273, ki = fl_ki ? (s32)fl_ki : 17;
        /* (v3, V: the integrator per scan as per read ran away -- a scan comes every N reads but its rate acts on all N: 4..16 x the gain,
           ringing, the phase moving past the window between scans, aliased answers, the rate pinned at P ~72 on 4 boots of 4. Per scan the loop
           is a = 0.125 (kp / 2, one read's push), b = a^2 / 4: ki x N reads x 60 / 65536 = 0.0039 -> ki_scan = 17 / (4 N)) */
        u32 N = pp_every && pp_every != 255u ? pp_every : (pp_good >= PP_GOOD && pp_rn >= PP_RN ? 16u : 4u);
        s32 r = fl_ravg + ki * e / (s32)(4u * N);
        if (r <= -3 * 16384 && fl_pbo < FL_PBMAX) { fl_pbo++; r += 65536; }
        else if (r >= 3 * 16384 && fl_pbo > -FL_PBMAX) { fl_pbo--; r -= 65536; }
        if (fl_pbo > pp_pbo_acq + 1 || fl_pbo < pp_pbo_acq - 1) {   /* (more than a unit from what the acquisition measured: lost) */
            fl_pbo = pp_pbo_acq; fl_ravg = fl_r = 0; pp_acq = 0; pp_lost++; pp_pin = 0; pp_sn = 0; pp_sc_ok = 0; fl_cal = 0;
            pp_hist[pp_hn++ & 15u] = 2u << 28 | 2u << 24; return;
        }
        pp_pin = (r >= FL_RMAX || r <= -FL_RMAX) ? (u8)(pp_pin < 255u ? pp_pin + 1u : 255u) : 0u;
        fl_ravg = fl_r = r > FL_RMAX ? FL_RMAX : r < -FL_RMAX ? -FL_RMAX : r;
        fl_up = kp * e / 2;                                /* (half the motion loop's: a scan's ~17 us grid makes e noisier than a capture) */
        if (pp_pin >= PP_LOSS) { pp_acq = 0; pp_lost++; pp_pin = 0; pp_sn = 0; pp_sc_ok = 0; fl_cal = 0; pp_hist[pp_hn++ & 15u] = 2u << 28 | 1u << 24; return; }
        u32 ae = (u32)(e < 0 ? -e : e);
        pp_good = ae < ft / 8u ? (pp_good < 0xFFFFu ? pp_good + 1u : pp_good) : 0u;
        if (!fl_cal && pp_good >= PP_GOOD) { fl_cal = 1; fl_cals++; fl_cq6 = 0; fl_plk = 0; fl_cpin = 0; fl_cunl = 0; }
        return;
    }
#endif
    /* ---- TRACK: the change bracketed at ref - L .. ref */
    u32 L = (u32)(pp_l ? pp_l : 20u) * 16u;
    u32 t1 = (u32)(pp_ref ? pp_ref : 128u) * 16u % ft;    /* (128 us: the pause phase = the motion phase, V (LED tap); 115 held it ~11..18 us early) */
    while (t1 < now + 240u + 300u + L) t1 += ft;           /* (the first instance the bank write, the throwaway read and the first read can still make) */
    if (t1 + 560u + 700u > rd) { pp_skip++; return; }      /* (the second read, the bank's return: ~35 us; done ~44 us before the next read) */
    if (!SPI_TAKE()) { pp_skip++; return; }                /* (the bus first, then the hardware start's release: v10, see the scan) */
#ifdef MOD_HWSTART
    hs_release();
#endif
    fx_wr(sp, tx, rx, 0x7F, 0x01);
    (void)fx_rd(sp, tx, rx, 0x53);                         /* (the stale first read after the bank switch, thrown away) */
    while (fl_now() < t1 - L) { }
    u32 ta = fl_now();
    u32 v0 = fx_rd(sp, tx, rx, 0x53);
    while (fl_now() < t1) { }
    u32 tb = fl_now();
    u32 v1 = fx_rd(sp, tx, rx, 0x53);
    { u32 i = pp_n & 15u; pp_log[i][0] = v0 << 24 | (v1 & 0xFFu) << 16 | (t1 & 0xFFFFu); pp_log[i][1] = ta << 16 | (tb & 0xFFFFu); }
    pp_bus_back(sp, tx, rx);
    pp_n++;
    /* (the phase: one step into the flywheel's accumulator (v3: writing fl_want collided with the flywheel's own excursion); early (the change
       before ref): a longer frame (P + 1) = negative) */
    s32 a = fl_acc + (v0 != v1 ? -65536 : 65536);
    fl_acc = a > 3 * 65536 ? 3 * 65536 : a < -3 * 65536 ? -3 * 65536 : a;
    if (v0 != v1) pp_early++; else pp_late++;
    /* (the frequency: the rate's average 1/1024 step a probe (type-2: ~1/256 of the phase gain); the base at +-3/4 step) */
#ifdef MOD_FLPLL
    s32 kf = pp_n - pp_n0 < 64u ? PP_KF * 8 : pp_n - pp_n0 < 256u ? PP_KF * 2 : PP_KF;   /* (v6: gear-shifted -- the acquisition leaves up to ~0.3 unit) */
    s32 r = fl_ravg + (v0 != v1 ? -kf : kf);
#else
    s32 r = fl_ravg + (v0 != v1 ? -PP_KF : PP_KF);
#endif
    if (r <= -3 * 16384 && fl_pbo < FL_PBMAX) { fl_pbo++; r += 65536; pp_n0 = pp_n; }
    else if (r >= 3 * 16384 && fl_pbo > -FL_PBMAX) { fl_pbo--; r -= 65536; pp_n0 = pp_n; }
    pp_pin = (r >= FL_RMAX || r <= -FL_RMAX) ? (u8)(pp_pin < 255u ? pp_pin + 1u : 255u) : 0u;
    fl_ravg = r > FL_RMAX ? FL_RMAX : r < -FL_RMAX ? -FL_RMAX : r;
    /* (v12, V 2026-12-14: one boot of five the tracking walked the base from +1 to -3 after the acquisition had it right (68.39): a phase slip,
       the early / late answers a biased coin, the frequency integrator following it. Lost = the rate pinned, the base more than one unit off
       the acquired one, or the early share outside 35..65 % over PP_WIN probes: acquire again (~0.1 s) instead of walking on) */
    pp_wn++; if (v0 != v1) pp_we++;
    u32 slip = 0;
#ifdef MOD_FLPLL
    if (pp_wn >= PP_WIN) { slip = pp_we < PP_WIN / 4u || pp_we > PP_WIN * 3u / 4u; pp_wn = 0; pp_we = 0; }
#else
    if (pp_wn >= PP_WIN) { slip = pp_we < PP_WIN * 35u / 100u || pp_we > PP_WIN * 65u / 100u; pp_wn = 0; pp_we = 0; }
#endif
    if (pp_pin >= PP_LOSS || slip || fl_pbo > pp_pbo_acq + 1 || fl_pbo < pp_pbo_acq - 1) {
        pp_hist[pp_hn++ & 15u] = 2u << 28 | (u32)(pp_pin >= PP_LOSS) << 24 | (u32)slip << 25 | (u32)(u8)fl_pbo << 16 | (u32)pp_we << 8 | (pp_n - pp_n0 > 255u ? 255u : pp_n - pp_n0);
        if (fl_pbo > pp_pbo_acq + 1 || fl_pbo < pp_pbo_acq - 1) fl_pbo = pp_pbo_acq;   /* (back to the measured base) */
        pp_acq = 0; pp_lost++; pp_pin = 0; pp_sn = 0; pp_sc_ok = 0; fl_cal = 0; return;
    }
    if (!fl_cal && pp_n - pp_n0 >= PP_CALN) { fl_cal = 1; fl_cals++; fl_r = fl_ravg; fl_cq6 = 0; fl_plk = 0; fl_cpin = 0; fl_cunl = 0; }
}
#endif
void fl_apply(u32 spim)
{
#ifdef MOD_SPILOG
    sl_probe(spim);
#endif
#ifdef MOD_PPROBE
    pp_due();
#endif
#ifdef MOD_PURESYNC
    ps_slot(spim);
#endif
    u32 w = fl_want;
    if ((fl_moff & 128u) && fl_cur) {                      /* (decoy, plan/61 s10, 2026-12-12: every write the lock would make goes out with P unchanged:
                                                              0x7F = 7, 0x42 = fl_cur, 0x7F = 0 at the same moment; the excursion's return write
                                                              (the next read's, back to the base) mimicked by fl_dpend. Is it the write or the P change
                                                              that stalls the sensor? 'Q' mode bit 7; off by default) */
        if (w && w != fl_cur) fl_dpend = 1;
        else if (fl_dpend) fl_dpend = 0;
        else { fl_want = 0; return; }
        w = fl_cur; fl_decoys++;
    } else
    if (!w || w == fl_cur || (!fl_cur && w == FL_PB)) { fl_want = 0; return; }
    if ((fl_glo || fl_ghi) && fl_cur && fl_nfc && fl_rdc && (fl_gall || w < fl_cur) && !(fl_moff & 128u)) {
        u32 ft = fl_rdc / fl_nfc;
        u32 now = fl_now() + (u32)fl_goff * 16u;
        s32 d = (s32)((now + 8u * ft - (fl_t % ft)) % ft); /* (ticks after the edge's phase) */
        if (d > (s32)ft / 2) d -= (s32)ft;
        fl_gchk++;
        if (d >= -(s32)fl_glo * 16 && d <= (s32)fl_ghi * 16) { fl_gdef++; return; }   /* (fl_want kept: the next read) */
    }
    if (R8(0x2300AAC7) || a_load(0x2300A8F4) == 1 || !R8(0x2300AAC8)) { fl_skip++; return; }   /* (kept for the next SPI end) */
#ifdef MOD_SPIOWN
    if (paw_bank) { fl_skip++; return; }                   /* (plan/59 R2: a thread's bank sequence is open: not inside it) */
#endif
#ifdef MOD_HWSTART
    /* (plan/63 s12: the three writes are each one whole SPIM transaction (START .. END, 2 bytes): with the hardware chip select still
       connected the SPIM frames each one itself (fl_wr's GPIO chip-select writes do not reach the pin while PSEL.CSN holds it, and leave the
       GPIO high), so armed stays armed -- no release / re-arm (~8 global writes) on the ~60 % of reads the lock writes. Unless the writes
       (~25 us) could still run at the next compare: a hardware START must never land on one; then released as before) */
    if (hs_state && fl_now() + 640u > fl_rdc) hs_release();
#endif
    if (!SPI_TAKE()) { fl_skip++; return; }
#ifdef MOD_LATREC
    u32 fa_g0 = lr_now();
#endif
    volatile u32 *sp = (volatile u32 *)(uintptr_t)spim;
    volatile u8 *tx = (volatile u8 *)(uintptr_t)R32(0x230084C8);
    u32 rx = R32(0x230084C4);
                                                           /* (the SPI ours: the sensor thread's writes fail and retry) */
    fl_wr(sp, tx, rx, 0x7F, 0x07);
    fl_wr(sp, tx, rx, 0x42, w);
    fl_wr(sp, tx, rx, 0x7F, 0x00);
    ((volatile u32 *)tx)[0] = 0x16; ((volatile u16 *)tx)[2] = 0; tx[6] = 0;   /* (the motion burst's TX bytes and pointers as spi_burst leaves them: spi_fast holds) */
    sp[0x73C / 4] = (u32)(uintptr_t)tx; sp[0x740 / 4] = 7; sp[0x704 / 4] = rx; sp[0x708 / 4] = 7;
    sp[0x108 / 4] = 0;
    R32(0xE000E280u + 4 * (421 / 32)) = 1u << (421 % 32);  /* (our transfers' END: no SPI-end interrupt for them) */
    a_set(0x230084CC, 1);
#ifdef MOD_LATREC
    { u32 d = lr_now() - fa_g0; fl_adur_sum += d; fl_adur_n++; if (d > fl_adur) { fl_adur = d; fl_adur_t = fa_g0; } }
#endif
#ifdef MOD_SPILOG
    if (SL_ON) sl_p(fl_cur, w & 0xFFu);
#endif
    fl_cur = (u8)w;
    fl_want = 0;
    fl_writes++;
}
#endif
static inline __attribute__((always_inline)) void rt_work(void)   /* (the tail's work, in read_isr's old order: the click core, the wheel, the lock) */
{
#ifdef MOD_FLOCK
    fl_decide();
#ifdef FL_TAILSPI                                          /* (plan/59 rule 2: no SPI work in the tail; kept only as an experiment's switch) */
    if (fl_want && !(fl_moff & 32u) && !(R8(0x2300B20E) && R8(0x2300B20F)))
        fl_apply_tail();
    fl_wdog();
#endif
#endif
#ifdef MOD_CLICK
    if (rt_ck) { rt_ck = 0; ck_tail(); }
#endif
    if (rt_wh) { rt_wh = 0; EXT(0x0E06A9C4, void (*)(u32))(0); }
    rt_pl = 0;                                             /* (the phase lock's step is the SPI end's now: plan/59 R4) */
}
__attribute__((used)) void rt_isr(void)
{
#ifdef MOD_LATREC
    if (rt_pl) {
        u32 g = lr_now(), l = g - lr_rd_g;
        lr_tail_h[l / 16u < 16u ? l / 16u : 16u]++;
        if (l > lr_tail_max) { lr_tail_max = l; lr_tail_t = g; }
    }
#endif
    if (rt_pl) {
        rt_work();
        rt_n++;
    }
    EXT(0x0E073844, void (*)(void))();
    EXT(0x0E073384, void (*)(void))();
}
__attribute__((used)) volatile u32 rt_miss;                /* (a tail still pending at the next read: its step run inline then) */
static inline __attribute__((always_inline)) void rt_pend(void)
{
    if (!rt_ready) {
        R8(0xE000E400u + RT_IRQ) = (u8)(RT_LEVEL << 5);    /* NVIC_IPR: its level */
        R32(0xE000E280u + 4 * (RT_IRQ / 32)) = 1u << (RT_IRQ % 32);   /* ICPR first: nothing stale */
        rt_ready = 1;
    }
    if (rt_pl) {                                           /* (the last tail never ran: its click / wheel work inline, and one lock step, this read's: the missed read's
                                                              step is superseded by this read's capture; two in a row over-corrected (2026-12-10: the chain simulator,
                                                              which does not run IRQ 39, took this path every read: the age 125 -> 141 us; tests/test_setpoint.py)) */
        rt_miss++;
        rt_pl = 0;
        rt_work();
        return;
    }
    rt_pl = 1;
    R32(0xE000E100u + 4 * (RT_IRQ / 32)) = 1u << (RT_IRQ % 32);   /* ISER every time: stock's peripheral off-switch (0x0E0781C4, EGU021 = IRQ 39 when the
                                                              link starts) disables the line; its peripheral's own interrupts stay off (INTENCLR) */
    R32(0xE000E200u + 4 * (RT_IRQ / 32)) = 1u << (RT_IRQ % 32);   /* ISPR: pended; runs when read_isr (and anything at its level or above) is done */
}
#endif
/* the read prologue and tick, factored out of read_isr (plan/60: the radio-clocked read on IRQ 41 runs the same read) */
static inline __attribute__((always_inline)) void read_pro(void)
{
#ifdef MOD_PHASELOCK
    R32(0x5302805C) = 1;                                   /* the slot timer's count at the read's start (TIMER020 CC7); the lock reads it at the end */
#endif
#ifdef MOD_LATREC
    {
        R32(0x5F9A2044u) = 1;                              /* (the count at entry: how late this read interrupt started; CC1) */
        u32 l = R32(0x5F9A2544u), g = lr_now(), gap = g - lr_prev;
        if (l > lr_ent_max && l < 0x10000000u) { lr_ent_max = l; lr_ent_t = g; }
        if (l > SU(64) && l < 0x10000000u) lr_ent_n64++;
        if (lr_prev) {
            if (gap > lr_gap_max) { lr_gap_max = gap; lr_gap_t = g; }
            if (gap > 1000u) lr_gap_n++;
        }
        if (lr_prev && (gap > 1000u || (l > SU(64) && l < 0x10000000u))) {   /* (the event log: the last 16 stalls with their context) */
            u32 i = lr_evn++ & 15;
            lr_ev[i][0] = g; lr_ev[i][1] = gap | l << 16;
            lr_ev[i][2] = R32(0x5F9A2540u);                /* (the read period, CC0, as it stands) */
            lr_ev[i][3] = (u32)R8(0x2300B20E) | (u32)R8(0x2300B20F) << 8 | (lr_fw0 != LR_FW) << 16 | (u32)R8(0x2300AAC8) << 24;
        }
        lr_fw0 = LR_FW;
        lr_prev = g; lr_rd_g = g;
    }
#endif
#ifdef MOD_HWSTART
    hs_check();                                            /* (plan/63: the compare's burst, or its late start) */
#endif
#if defined(MOD_EARLYSPI) && !defined(MOD_ONSET)
    es_try();
#endif
#ifdef MOD_RDLAT
    rl_take();
#endif
    TR(TR_READ, 0);
}
static inline __attribute__((always_inline)) void read_tick(void)
{
    u32 ops = R32(0x23009D28), op = ops ? R32(ops + 0x40) : 0;
    if (op) {
        u32 c = (u8)(R8(0x2300AE8B) + 1), d = R8(0x2300AE8A);
        R8(0x2300AE8B) = (u8)c;
        if (c >= d && d) {
            R8(0x2300AE8B) = 0;
#ifdef MOD_ONSET
            on_busy = 1;
#endif
            ((void (*)(void))(uintptr_t)op)();
        }
    } else {
        EXT(0x0E0709B4, void (*)(void))();
    }
    u32 w = (u8)(R8(0x2300AACC) + 1), lim = R8(0x2300AACB), go = 1;
    R8(0x2300AACC) = (u8)w;
    volatile u8 *prof = (volatile u8 *)0x230064F0;
    BASE(prof);
    u32 sub = prof[0xD6u * prof[4] + 0x17];
    if (lim > w) {
        go = sub == 0;
    } else {
        R8(0x2300AACC) = 0;
        if (sub) {
            u32 v = (u8)(R8(0x2300AAC9) + 1);
            go = v >= sub;
            R8(0x2300AAC9) = go ? 0 : (u8)v;
        }
    }
    if (go)
#if defined(MOD_RTAIL) && defined(MOD_PHASELOCK)
    {
        if (!rt_off) rt_wh = 1;                        /* (the tail runs it: rt_pend below) */
        else EXT(0x0E06A9C4, void (*)(u32))(0);
    }
#else
        EXT(0x0E06A9C4, void (*)(u32))(0);             /* the wheel */
#endif
#if defined(MOD_RTAIL) && defined(MOD_PHASELOCK)
    if (!rt_off) rt_pend();
#endif
#ifdef MOD_PHASELOCK
    pl_due = 1;                                        /* (the step runs at the end of the SPI end that finishes this read's burst: plan/59 R4) */
#endif
#ifdef MOD_ONSET
    on_req = 0;                                        /* (an edge's request met a regular read: this read takes the motion) */
#endif
}
__attribute__((used)) void read_isr(void)
{
#ifdef MOD_LATREC
    u32 lr_g0 __attribute__((cleanup(lr_rd_end))) = lr_now();
#endif
#ifdef MOD_HWREAD
    if (hw_src) {                                          /* (plan/60 state 1: the radio clock reads; this timer only supervises it: no prologue (its early SPI start
                                                              started a stray burst every supervisor period, the real read 12 us later found the SPI busy: simulated
                                                              2026-12-11, one report in 13 a slot late)) */
        if (R32(0x5F9A2140) == 1) {
            R32(0x5F9A2140) = 0;
            u32 r = hw_reads;
            u32 want = pl_nom ? SU(HW_SUP) / pl_nom : 0;    /* (reads a supervisor period should hold: 8 at 4 kHz) */
            if (r - hw_sup_last < want - want / 4u) {      /* (2026-12-11, the user's 1 s stops: reads trickling (the compare reached in a few slots only:
                                                              the slot timer's period changed under it) passed "advanced"; now fewer than 3/4 of the nominal falls back) */
                if (r == hw_sup_last) hw_sup_n++; else hw_slow_n++;
                hw_off();
            }
            hw_sup_last = r;
        }
        EXT(0x0E073844, void (*)(void))();
        EXT(0x0E073384, void (*)(void))();
        return;
    }
#endif
    read_pro();
    if (R32(0x5F9A2140) == 1) {
        R32(0x5F9A2140) = 0;
        read_tick();
#ifdef MOD_HWSTART
        if (!hs_state) hs_arm();                           /* (plan/63: a tick that did not read (the divider): the next one's burst armed here; a reading tick's
                                                              burst is running (0x2300AAC7): no-op, its SPI end arms) */
#endif
    }
#ifdef MOD_ONSET
    else if (on_req) {                                     /* pended by the MOTION edge (fw/motion/onset.c): one extra read, the tick op only; the grid, the divider,
                                                              the wheel and the phase lock untouched; click-core's poll skips it (the mark) */
        on_req = 0;
        u32 ops = R32(0x23009D28), op = ops ? R32(ops + 0x40) : 0;
        if (op) {
            R8(ON_MARK) = 1;
            on_busy = 1;
            ((void (*)(void))(uintptr_t)op)();
            R8(ON_MARK) = 0;
        }
    }
#endif
    EXT(0x0E073844, void (*)(void))();
    EXT(0x0E073384, void (*)(void))();
}


#ifdef MOD_HWREAD
/* ---- plan/60: the read clocked by the radio's timer in hardware. TIMER020's frame-build compare (COMPARE6, CC6 = CC3 - 10) is published on
   DPPIC020 channel 5 and clears TIMER021 (the radio domain: one clock with TIMER020, chainprobe 2026-11); TIMER021's COMPARE0 = one slot - the
   lead - the interrupt's entry: IRQ 41 every slot, every nth one runs the read (read_pro / read_tick, as read_isr). COMPARE1 = two slots + 30 us:
   no frame build for that long (the slot timer stopped: teardown, idle, a link set-up that wiped the publish) -> back to TIMER130. One read
   source at a time; TIMER130 keeps running in both (only its compare interrupt switched): stock's read lifecycle untouched. */
#define HW_T21  0x53029000u
#define HW_T20  0x53028000u
#define HW_DPPI 0x53022000u
#define HW_CH   5u
#define HW_IRQ  41u
#ifndef HW_ENTRY
#define HW_ENTRY 2u                                        /* (us: IRQ 41's entry, so the read's start lands at the frame build - the lead, as the lock's target) */
#endif
__attribute__((used)) volatile u32 hw_on_n, hw_off_n, hw_watch_n, hw_link_n, hw_sup_n, hw_reads, hw_slow_n;
static u8 hw_div, hw_cnt;
__attribute__((used)) volatile u32 hw_cap_late, hw_cap_wmax;   /* (edges whose capture was not there at the first read; the longest wait, reads) */
static volatile u8 hw_live;                                /* (a compare has come since hw_on: TIMER021 runs on the frame builds' phase) */
static u32 hw_p;                                           /* (the slot, ticks) */
/* (plan/60 + plan/57: the frame lock's MOTION edge on the radio clock. TIMER021 counts from this slot's frame build; its COMPARE0 (CC0) is
   each slot's read point, every hw_div-th one a read; hw_cnt the compares since the last read. Captured with IRQ 41's level masked (BASEPRI:
   the radio's zero-latency levels stay open) so the count and the capture agree; a compare whose interrupt is still pending is counted here.
   -> ticks since the last read, as TIMER130's count would be in state 0 (it clears at each read)) */
static inline __attribute__((always_inline)) u32 hw_since_read(u32 *ok)
{
    volatile u32 *t = (volatile u32 *)HW_T21;
    u32 bp, m = (u32)HW_LEVEL << 5;
    __asm volatile ("mrs %0, basepri" : "=r"(bp));
    __asm volatile ("msr basepri_max, %0" :: "r"(m) : "memory");
    t[0x548 / 4] = 0xFFFFFFFFu;                            /* (CC[2] preset: the capture's own value replaces it) */
    (void)t[0x548 / 4];
    t[0x048 / 4] = 1;                                      /* CAPTURE[2] */
    u32 c = t[0x548 / 4], w = 0;
    while (c == 0xFFFFFFFFu && w < 64u) { c = t[0x548 / 4]; w++; }   /* (2026-12-11, bench: the value read right after the task was
                                                              the previous edge's (H: the task write still on its way); wait for this one) */
    u32 k = hw_cnt, pend = t[0x140 / 4], live = hw_live;
    __asm volatile ("msr basepri, %0" :: "r"(bp) : "memory");
    if (w) hw_cap_late++;
    if (w > hw_cap_wmax) hw_cap_wmax = w;
    u32 r = t[0x540 / 4], p = hw_p;
    *ok = (live || pend) && c != 0xFFFFFFFFu;
    if (pend && ++k >= hw_div) k = 0;                      /* (a compare not yet handled: counted; if it is a read, the time runs from it) */
    return c >= r ? k * p + (c - r) : (k + 1u) * p + c - r;
}
static void hw_off(void)
{
    volatile u32 *t = (volatile u32 *)HW_T21;
    t[0x308 / 4] = 0xFFFFFFFFu;                            /* INTENCLR */
    t[0x004 / 4] = 1;                                      /* STOP */
    t[0x08C / 4] = 0;                                      /* SUBSCRIBE_CLEAR off */
    R32(HW_T20 + 0x1D8) = 0;                               /* TIMER020 PUBLISH_COMPARE[6] off (its set-up writes 0 too) */
    R32(HW_DPPI + 0x508) = 1u << HW_CH;                    /* CHENCLR */
    R32(0xE000E180u + 4 * (HW_IRQ / 32)) = 1u << (HW_IRQ % 32);   /* ICER */
    R32(0xE000E280u + 4 * (HW_IRQ / 32)) = 1u << (HW_IRQ % 32);   /* ICPR */
    t[0x140 / 4] = 0; t[0x144 / 4] = 0;
    hw_src = 0; hw_run = 0;
    pl_write((volatile u32 *)0x5F9A2000u, pl_nom);         /* (TIMER130 back to the read period, set-then-verify: its next compare reads; the lock re-acquires) */
    hw_off_n++;
}
static void hw_on(u32 p, u32 n, u32 lead)
{
    volatile u32 *t = (volatile u32 *)HW_T21;
    t[0x004 / 4] = 1;                                      /* STOP */
    t[0x00C / 4] = 1;                                      /* CLEAR */
    t[0x504 / 4] = 0;                                      /* MODE timer */
    t[0x508 / 4] = 3;                                      /* BITMODE 32 */
    t[0x510 / 4] = R32(HW_T20 + 0x510);                    /* PRESCALER: TIMER020's (the same tick) */
    t[0x200 / 4] = 0;                                      /* SHORTS none (the frame build clears it) */
    t[0x540 / 4] = p - lead - SU(HW_ENTRY);                /* CC0: the read */
    t[0x544 / 4] = 2u * p + SU(30);                        /* CC1: the watchdog */
    t[0x140 / 4] = 0; t[0x144 / 4] = 0;
    t[0x08C / 4] = HW_CH | 0x80000000u;                    /* SUBSCRIBE_CLEAR <- channel 5 */
    R32(HW_T20 + 0x1D8) = HW_CH | 0x80000000u;             /* TIMER020 PUBLISH_COMPARE[6] -> channel 5 */
    R32(HW_DPPI + 0x504) = 1u << HW_CH;                    /* CHENSET */
    R8(0xE000E400u + HW_IRQ) = (u8)(HW_LEVEL << 5);        /* IRQ 41 at the read chain's level */
    R32(0xE000E280u + 4 * (HW_IRQ / 32)) = 1u << (HW_IRQ % 32);   /* ICPR */
    t[0x304 / 4] = 3u << 16;                               /* INTENSET COMPARE0, COMPARE1 */
    R32(0xE000E100u + 4 * (HW_IRQ / 32)) = 1u << (HW_IRQ % 32);   /* ISER */
    hw_div = (u8)n; hw_p = p; hw_live = 0;
    /* TIMER130 from read source to supervisor: its period HW_SUP us (its count ~15 us now: the step runs just after the read), its interrupt
       kept; read_isr in state 1 only checks that the radio clock's reads advanced (an independent clock: a silent IRQ 41 found within one
       period, 2026-12-11's first simulation: the handover, then no read and no IRQ-41 watchdog either) */
    R32(0x5F9A2140) = 0;                                   /* (its compare already pending: not a read at the handover) */
    R32(0xE000E280u + 4 * (418 / 32)) = 1u << (418 % 32);  /* ICPR 418 */
    R32(0x5F9A2540) = SU(HW_SUP); pl_set = SU(HW_SUP);     /* (pl_set: the lock does not take it as a new nominal) */
    hw_sup_last = hw_reads;
    hw_src = 1;
    /* (the read's slot parity, from the slot timer itself (2026-12-11, simulated: assuming this slot's frame build still ahead put the reads one
       slot off whenever the step ran late, every read on the wrong parity, the 2 ms cycle's unsendable slots one report in 13 late): this read
       was this slot's (frame build - lead); if that frame build has passed, the first compare is already the next read's slot) */
    R32(HW_T20 + 0x55C) = 0xFFFFFFFFu; (void)R32(HW_T20 + 0x55C);   /* (CC7 preset, then the capture: read until it is this one, as hw_since_read) */
    R32(HW_T20 + 0x05C) = 1;                               /* TIMER020 CAPTURE[7] (the lock has read this read's phase from it already) */
    u32 c7 = R32(HW_T20 + 0x55C);
    for (u32 w = 0; c7 == 0xFFFFFFFFu && w < 64u; w++) c7 = R32(HW_T20 + 0x55C);
    hw_cnt = c7 >= R32(HW_T20 + 0x558) ? (u8)(n - 1) : 0;   /* (the count past CC6: n - 1 compares counted) */
    t[0x000 / 4] = 1;                                      /* START (the next frame build clears it: from then on the radio's phase) */
    hw_on_n++;
}
__attribute__((used)) void hw_isr(void)                    /* IRQ 41, a direct vector */
{
    volatile u32 *t = (volatile u32 *)HW_T21;
    if (t[0x144 / 4]) {                                    /* COMPARE1: no frame build for two slots: the radio's clock stopped */
        t[0x144 / 4] = 0;
        if (hw_src) { hw_watch_n++; hw_off(); }
    } else if (t[0x140 / 4]) {
        t[0x140 / 4] = 0;
        hw_live = 1;
        if (hw_src) {
            if (!R8(0x2300B20E) || !R8(0x2300B20F)) {      /* (the link gone: the read timer's job again) */
                hw_link_n++; hw_off();
            } else if (++hw_cnt >= hw_div) {
                hw_cnt = 0;
#ifdef MOD_LATREC
                u32 lr_g0 __attribute__((cleanup(lr_rd_end))) = lr_now();
#endif
                read_pro();
                read_tick();
                hw_reads++;
            }
        }
    }
    EXT(0x0E073844, void (*)(void))();
    EXT(0x0E073384, void (*)(void))();
}
#endif

#ifdef MOD_TRACE                                           /* the traced entries of the functions above (plan/27) */
__attribute__((used)) int q_put(u32 i, const u8 *d, u32 n) { int r = q_put_b(i, d, n); TR(TR_QPUT, i | (r ? 0x10 : 0)); return r; }
__attribute__((used)) int q_get(u32 i, u8 *d, u32 n) { int r = q_get_b(i, d, n); TR(TR_QGET, i | (r ? 0x10 : 0)); return r; }
__attribute__((used)) int frame_build(u8 *out) { int r = frame_build_b(out); TR(TR_FRAME, r); return r; }
__attribute__((used)) int spi_burst(u32 reg, u32 n) { int r = spi_burst_b(reg, n); if (r) TR(TR_BURST, n); return r; }
#endif
