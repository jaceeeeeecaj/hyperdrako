/* paw_main.c -- 0x0E07CEAC: the sensor driver's thread ("PAW3950 Main Thread"). It takes commands from its queue (0x2300A86C: {command, a, b}), waits until no
   burst read is under way (0x2300A8F8; three tries of 4 ticks, then the read is aborted), and works on the sensor with interrupts locked (basepri). */
#include "../motion/m33.h"
typedef long long s64;
struct msg { u32 cmd, a, b; };
enum { CHECK = 1, DPI, MODE, REG48, LOD, REG56, REG4F, REG77, REG40, RESTART, READ7 };
extern void S_0x0E06BDB8(u32 reg, u32 val);                /* register write */
extern void S_0x0E06BE28(u32 reg, volatile u8 *val);       /* register read */
extern void S_0x0E082800(u32 us);
extern int S_0x0E07B0B4(u32 q, struct msg *m, s64 ticks);  /* k_msgq_get */
extern int S_0x0E07C7D8(struct msg *m, s64 ticks);         /* put into our own queue */
extern void S_0x0E07C7CC(void);                            /* purge it */
extern int S_0x0E07BEE0(s64 ticks);                        /* k_sleep */
extern void S_0x0E07CE1C(void);                            /* start the sensor again */
extern void sensor_mode_b(void), sensor_mode_c(void), sensor_mode_d(void), sensor_copy1(void), sensor_copy2(void), sensor_copy3(void);
#define wr S_0x0E06BDB8
#define rd S_0x0E06BE28
#define CPI_X R16(0x2300A96E)
#define CPI_Y R16(0x2300A96C)

static void page0(u32 reg, u32 val)                        /* the register, then back to page 0 */
{
    wr(reg, val);
    wr(0x7F, 0);
}

static void set_dpi(u32 x, u32 y)
{
    CPI_X = (u16)x;
    CPI_Y = (u16)y;
    u32 rx = (x & 0xFFFF) / 50 - 1, ry = (y & 0xFFFF) / 50 - 1;
    wr(0x48, rx & 0xFF);
    wr(0x49, (rx & 0xFFFF) >> 8);
    wr(0x4A, ry & 0xFF);
    wr(0x4B, (ry & 0xFFFF) >> 8);
    wr(0x47, 1);
    if (R8(0x2300BD2B) != 4)
        return;
    struct msg m = { MODE, 4, 2 };                         /* profile 4: the script follows the CPI (7000) */
    u32 now = R8(0x2300BD2A);
    if (CPI_X > 0x1B57 || CPI_Y > 0x1B57)
        m.b = 1;
    if (now == (m.b == 1 ? 2u : 1u))
        return;
    while (S_0x0E07C7D8(&m, 0))
        S_0x0E07C7CC();
}

/* (plan/75, review 5, 2026-12-17: every script set_mode runs writes 0x07:42 (fw/sensor/scripts.h: mode_b/c/d P = the build's FL_PB, copy1..3
   0x28) behind the frame lock's back. At its end: fl_preq tells the motion side P is unknown (fl_cur 0xFF: the next fresh edge writes it), and a
   restart's pending recalibration (pm_recal_pend, init_retry) goes out now, with the mode's registers live. Weak: builds without the lock) */
static u8 pm_recal_pend;
static void set_mode_end(void)
{
    extern volatile u32 fl_preq __attribute__((weak)), fl_rreq __attribute__((weak));
    if (&fl_preq) fl_preq++;
    if (pm_recal_pend) { pm_recal_pend = 0; if (&fl_rreq) fl_rreq++; }
}
static void set_mode(u32 mode, u32 b)
{
    switch (mode) {
    case 1: sensor_copy3(); break;
    case 2: sensor_copy2(); break;
    case 3: sensor_copy1(); break;
    case 4:
        if (b == 1)
            sensor_mode_b();
        else if (b == 2)
            sensor_mode_c();
        else
            break;
        R8(0x2300BD2A) = (u8)b;
        break;
    case 5: {
        sensor_mode_d();
        R8(0x2300BD2A) = 3;
        S_0x0E082800(20000);
        void (*f)(u32, u32) = (void (*)(u32, u32))(uintptr_t)R32(R32(0x23009D28) + 0x10);      /* the CPI again */
        if (f)
            f(CPI_X, CPI_Y);
        break;
    }
    }
    set_mode_end();
}

#ifdef MOD_SREG                                            /* (the sensor's registers: every source build, plan/38) */
volatile u8 paw_peek[4];                                   /* the last read of any register: [0] 1 = done, [1] the value, [2] page, [3] reg (fw/mouse/settings_cmd.c) */
/* plan/57 (2026-12-10): one register read N times back to back, each read's start stamped with the read timer (its count, the period
   in the upper half): a counter steps at its own rate, a statistic wanders, a constant stays (work/sensor_sample.py, by the ELF's addresses) */
__attribute__((used)) volatile u8 paw_fs_v[64], paw_fs_n;   /* (values; the count done: 0 while sampling) */
__attribute__((used)) volatile u32 paw_fs_t[64];
#endif

static void set_lod(u32 a)
{
#ifdef MOD_SREG                                            /* any register: page << 16 | reg << 8 | value = write it; 1 << 24 | page << 16 | reg << 8 = read it (every source build) */
    if (a >> 24 == 2) {                                    /* (2 << 24 | page << 16 | reg << 8 | n: the fast sample) */
        u32 n = a & 0xFF;
        if (n > 64) n = 64;
        wr(0x7F, a >> 16 & 0xFF);
        for (u32 k = 0; k < n; k++) {                      /* (the stamp: the read timer TIMER130 captured into CC1 (16 MHz, cleared at each read's compare; CC1
                                                              unused): the host unwraps it with the period. DWT CYCCNT read 0 here) */
            volatile u8 v = 0;
            R32(0x5F9A2044u) = 1;
            paw_fs_t[k] = R32(0x5F9A2544u) | R32(0x5F9A2540u) << 16;   /* (count | the period in the upper half) */
            rd(a >> 8 & 0xFF, &v);
            paw_fs_v[k] = v;
        }
        wr(0x7F, 0);
        paw_fs_n = (u8)n;
        return;
    }
    if (a >> 24 == 1) {
        volatile u8 v = 0;
        wr(0x7F, a >> 16 & 0xFF);
        rd(a >> 8 & 0xFF, &v);
        wr(0x7F, 0);
        paw_peek[1] = v;
        paw_peek[2] = (u8)(a >> 16);
        paw_peek[3] = (u8)(a >> 8);
        paw_peek[0] = 1;
        return;
    }
    if (a > 0xFF) {
        wr(0x7F, a >> 16 & 0xFF);
        page0(a >> 8 & 0xFF, a & 0xFF);
        return;
    }
#endif
#ifdef MOD_LOD                                             /* module lod: raw codes as they are */
    R8(0x2300BD28) = (u8)a;
    wr(0x7F, 0x18);
    u32 c = R8(0x2300BD28);
    page0(0x7A, c == 1 ? 0x85 : c == 2 ? 0x8F : c == 0x87 ? 0 : c);
#else
    R8(0x2300BD28) = (u8)a;
    u32 m = a & 0x7F;
    if (!(a & 0x80))
        m = m == 2 ? 0x8F : 0x85;
    else if (m == 7)
        m = 0;
    else
        return;
    wr(0x7F, 0x18);
    page0(0x7A, m);
#endif
}

static void reg40(u32 on)
{
    volatile u8 v = 0;
    R8(0x2300BD24) = on != 0;
    rd(0x40, &v);
    if (on) {
        v &= 0x7F;
        wr(0x77, 0x14);
        wr(0x78, 0x01);
        wr(0x79, 0x0F);
        wr(0x7A, 0x19);
        wr(0x7B, 0x54);
        wr(0x7C, 0x3F);
    } else {
        v |= 0x80;
    }
    wr(0x40, v);
}

/* (plan/73 B1, 2026-12-17: the boot's sensor sequence again, at runtime (the lab's 'Z' 10, fw/mouse/settings_cmd.c). Stock's RESTART (0x0E07CE1C,
   the init core 0x0E07CB1C) failed on the rig every time it ran outside the boot (0x6C never 0x80: the failure branch, the driver down until a
   reboot) -- in the slow-clock state 9 / 9, after a P2.08 pulse from the debugger 1 / 1, once on a healthy sensor. The boot runs the same init
   core, but right after sensor_init's P2.08 pulse (0x48: high, 1.5 ms low, high, 1.5 ms). [a] bit 0: that pulse first, bit 1: 50 ms after it,
   bit 2: the driver's flag 0x2300BD2D cleared first (no reads of a half-set-up sensor while it runs), bit 3 / 4: 5 / 50 ms after it,
   before the settings it queued (DPI, LOD, the mode script) run. pm_hr: [0] runs, [1] the driver's flag
   after (1 = the init core succeeded), [2] the GRTC's us the run took, [3] [a]) */
__attribute__((used)) volatile u32 pm_hr[6];                /* ([4] the 0x6C polls my_init made, [5] its poll period, us) */
extern void sensor_startup(void);
/* (bit 5: stock's init core 0x0E07CB1C in C (disassembly, plan/72 s2), the one change: the 0x6C poll every pp us, start to start. On the rig
   (2026-12-17, the Teensy's chip selects) the boot polled every 1.000 ms (24 polls), stock's runtime RESTART every ~1.13 ms (29: each read under
   this thread's lock ~190 us, not ~60) -- and only the boot's init leaves the sensor's frame clock right. H: the sensor times its oscillator's
   calibration by the host's polls) */
static u32 my_init(u32 pp)
{
    u8 v = 0;
    wr(0x3A, 0x5A);
    S_0x0E07BEE0(313);
    sensor_startup();
    u32 t = R32(0x5F99C770u), i;
    for (i = 0; i < 60u; i++) {
        t += pp;
        while ((s32)(R32(0x5F99C770u) - t) < 0) { }
        rd(0x6C, &v);
        if (v == 0x80) break;
    }
    pm_hr[4] = i + 1u; pm_hr[5] = pp;
    if (v != 0x80) { wr(0x7F, 0x14); wr(0x6C, 0); wr(0x7F, 0); return 0; }
    wr(0x22, 0); wr(0x55, 0); wr(0x7F, 7); wr(0x40, 0x40); wr(0x7F, 0); wr(0x68, 1);
    for (u32 r = 2; r <= 6u; r++) rd(r, &v);
    wr(0x5B, 0x40);
    rd(0x15, &R8(0x2300BD22));                             /* (into the observation byte paw_tick's check reads, as stock's does: a stale bad one
                                                              restarted the driver again at once -- 86 restarts in 2 s on the rig) */
    return 1;
}
static void restart_tail(void)                             /* (0x0E07CE1C after its init core succeeded: the driver on, the settings again) */
{
    R8(0x2300BD2D) = 1;
    EXT(0x0E07C934, void (*)(u32, u32))(R16(0x2300A96E), R16(0x2300A96C));
    EXT(0x0E07C904, void (*)(u32))(R8(0x2300BD29));
    EXT(0x0E07C8D4, void (*)(u32))(R8(0x2300BD28));
    EXT(0x0E07C874, void (*)(u32))(R8(0x2300BD26));
    EXT(0x0E07C844, void (*)(u32))(R8(0x2300BD25));
    EXT(0x0E07C8A4, void (*)(u32))(R8(0x2300BD27));
    EXT(0x0E07C814, void (*)(u32))(R8(0x2300BD24));
    EXT(0x0E07C970, void (*)(u32))(R8(0x2300BD2B));
    R8(0x2300BD2C) = 0;
    R8(0x2300BD23) = 0;
}
/* ---- plan/73 B1 (2026-12-17, V): the sensor's runtime restart with the boot's 0x6C timing. The PAW3950's start-up calibration (0x22 = 1 ..
   0x6C == 0x80) times its frame clock by the host's polls of 0x6C: on the rig, the same C init core polling every 900 / 1000 / 1130 us left the
   frame at 75.9 / 83.3 / 95.5 us (the lock running, P 65..69). The boot polls every 1.000 ms (stock's busy 940 us + a ~60 us read: 24 polls);
   stock's runtime RESTART (0x0E07CE1C, from this thread under its lock: each read ~190 us) every ~1.13 ms (29 polls) -- the "long-frame state"
   (plan/71 s1, plan/72 s3: frame ~17 % long at the same P) is that restart: a frame stop -> the sensor's own reset -> zeros -> stock's
   four-bad-reads check (paw_tick) -> RESTART here -> the clock mis-trimmed until the next boot. RESTART and CHECK now run the init core with the
   poll start-to-start at exactly pm_pp us (0 = 1000, the boot's), then RESTART's own tail. pm_stock 1 = stock's 0x0E07CE1C (SWD A/B)) */
__attribute__((used)) volatile u16 pm_pp;
__attribute__((used)) volatile u8 pm_stock;
__attribute__((used)) volatile u32 pm_rs[5];               /* ([0] runtime restarts, [1] of them failed (no 0x80 after all attempts), [2] the last
                                                              one's polls, [3] attempts that failed (retried or not), [4] the last one's attempts) */
/* (plan/75, 2026-12-17: a bounded retry. The init core can fail (0x6C never 0x80: seen right after a P2.08 pulse and after an SPI glitch), and
   the driver then stayed down until a reboot. Attempt 1: the core again after 20 ms; attempt 2: the boot's own P2.08 pulse (sensor_init:
   high, 1.5 ms low, high -- never longer: held low over SWD for tens of ms it reset the SoC), 50 ms for the sensor's power-up, the core again.
   Then it stops (pm_rs[1]). On success the motion side recalibrates its rate (fl_rreq, weak: the clock may be on another trim level, plan/73)) */
static u32 init_retry(u32 pp)
{
    void (*on)(u32) = EXT(0x0E0705E4, void (*)(u32)), (*off)(u32) = EXT(0x0E0707F4, void (*)(u32)), (*wait)(u32) = EXT(0x0E07D92E, void (*)(u32));
    u32 k;
    for (k = 0; k < 3u; k++) {
        if (k == 1u) S_0x0E07BEE0(655);                    /* (20 ms at 32768 ticks a second) */
        if (k == 2u) { on(0x48); wait(1500); off(0x48); wait(1500); on(0x48); wait(1500); S_0x0E07BEE0(1638); }   /* (as hard_restart bit 0; 50 ms) */
        if (my_init(pp)) break;
        pm_rs[3]++;
    }
    pm_rs[4] = k + 1u;
    if (k == 3u) return 0;
    pm_recal_pend = 1;                                     /* (plan/75 review 5: the request goes out from set_mode, after the MODE message
                                                              restart_tail queues last -- until then the sensor runs script_startup's P 0x28 and 06:53 = 3) */
    return 1;
}
static void restart_fixed(void)
{
    pm_rs[0]++;
    if (pm_stock) { S_0x0E07CE1C(); return; }
    if (init_retry(pm_pp ? pm_pp : 1000u)) restart_tail();
    else pm_rs[1]++;
    pm_rs[2] = pm_hr[4];
}
static void hard_restart(u32 a, u32 b)
{
    void (*on)(u32) = EXT(0x0E0705E4, void (*)(u32)), (*off)(u32) = EXT(0x0E0707F4, void (*)(u32)), (*wait)(u32) = EXT(0x0E07D92E, void (*)(u32));
    u32 g = R32(0x5F99C770u);
    pm_hr[0]++; pm_hr[3] = a;
    if (a & 4u) R8(0x2300BD2D) = 0;
    if (a & 1u) { on(0x48); wait(1500); off(0x48); wait(1500); on(0x48); wait(1500); }
    if (a & 2u) S_0x0E07BEE0(1638);                        /* (50 ms at 32768 ticks a second) */
    if (a & 32u) { if (init_retry(b ? b * 10u : 1000u)) restart_tail(); }   /* (plan/75: with the retry) */
    else S_0x0E07CE1C();
    R16(0x2300A940) = 0;
    pm_hr[1] = R8(0x2300BD2D); pm_hr[2] = R32(0x5F99C770u) - g;
    if (a & 8u) S_0x0E07BEE0(164);                         /* (bit 3: 5 ms before the settings RESTART queued run: the boot has ~1.2 ms there) */
    if (a & 16u) S_0x0E07BEE0(1638);                       /* (bit 4: 50 ms) */
}

static void command(const struct msg *m)
{
    u32 a = m->a;
    switch (m->cmd) {
    case 12: hard_restart(a, m->b); break;
    case CHECK:
        if (R8(0x2300BD23) != 1 && (R8(0x2300BD22) & 0xF7) == 0xB7)
            break;
        R8(0x2300BD2D) = 0;
        /* fall through */
    case RESTART:
        restart_fixed();                                   /* (plan/73 B1: was S_0x0E07CE1C, above) */
        R16(0x2300A940) = 0;
        break;
    case DPI: set_dpi(a, m->b); break;
    case MODE: set_mode(a, m->b); break;
    case REG48:
        R8(0x2300BD29) = a != 0;
        wr(0x7F, 0x0D);
        page0(0x48, a ? 0xFD : 0xFC);
        break;
    case LOD: set_lod(a); break;
    case REG56:
        R8(0x2300BD27) = a != 0;
        wr(0x56, a ? 0x0D : 0);
        break;
    case REG4F:
        R8(0x2300BD26) = a != 0;
        wr(0x7F, 0x0D);
        page0(0x4F, R8(0x2300BD26) ? 0x82 : 0x80);
        break;
    case REG77:
        R8(0x2300BD25) = (u8)a;
        wr(0x7F, 5);
        wr(0x78, 0x80);
        page0(0x77, R8(0x2300BD25));
        break;
    case REG40: reg40(a); break;
    case READ7:
#ifdef MOD_SREG
        rd(R8(0x2300BD2E) + 7u, &R8(0x2300BD21));          /* the register the host asked for */
#else
        rd(7, &R8(0x2300BD21));
#endif
        break;
    }
}

__attribute__((used)) void paw_main(void)
{
    for (;;) {
        struct msg m;
        S_0x0E07B0B4(0x2300A86C, &m, -1);
        a_set(0x2300A8F4, 1);
        while (a_load(0x2300A8F8) == 1) {
            S_0x0E07BEE0(4);
            if (R8(0x2300BD20) <= 1) {
                R8(0x2300BD20) = (u8)(R8(0x2300BD20) + 1);
                continue;
            }
            R8(0x2300BD20) = 0;
            ((void (*)(void))(uintptr_t)R32(0x2300A864))();
            a_set(0x2300A8F8, 0);
        }
        R8(0x2300BD20) = 0;
        { extern void hs_quiesce(void) __attribute__((weak)); if (hs_quiesce) hs_quiesce(); }   /* (plan/73 B1: no hardware-started burst left
                                                              running under the lock below: fw/motion/mouse_motion.c hs_quiesce; 0x2300A8F4 is 1, so nothing re-arms) */
        u32 k = irq_lock();
        command(&m);
        a_set(0x2300A8F4, 0);
        irq_unlock(k);
    }
}
