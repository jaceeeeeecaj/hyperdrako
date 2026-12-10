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

static void command(const struct msg *m)
{
    u32 a = m->a;
    switch (m->cmd) {
    case CHECK:
        if (R8(0x2300BD23) != 1 && (R8(0x2300BD22) & 0xF7) == 0xB7)
            break;
        R8(0x2300BD2D) = 0;
        /* fall through */
    case RESTART:
        S_0x0E07CE1C();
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
        u32 k = irq_lock();
        command(&m);
        a_set(0x2300A8F4, 0);
        irq_unlock(k);
    }
}
