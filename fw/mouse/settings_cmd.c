/* settings_cmd.c -- 0x0E06EE3C: vendor command group 1, the mouse's settings (protocol thread). The packet (0x23009CE4): +0 status, +3 length, +5 command (bit 7: read),
   +6 profile 1.., +7.. data. A profile is 0xD6 bytes from 0x230064F0; byte 4 of the first is the active one's index. Field offsets as stock uses them:
   35/37 CPI now, 39/3B second pair, 3D stage count, 3E stage, 3F.. five stages (x, y), 53 rate, 54 LED / angle .. 5C flags. */
#include "../motion/m33.h"
typedef volatile u8 *bytes;
#define PKT   ((bytes)0x23009CE4)
#define BLOCK ((bytes)0x230064F0)
#define ACTIVE (BLOCK[4])
#define PROF(i) (BLOCK + 0xD6u * (i))
#define SENSOR R8(0x23009D24)                              /* 2 or 3: which sensor */
#define DRV    R32(0x23009D28)                             /* the sensor driver's functions */
extern void S_0x0E0711A4(u32, u32);                        /* save the settings later */
extern void S_0x0E06E410(u32);
extern u32 S_0x0E06E428(u32 rate);
extern u32 S_0x0E06E448(void);                             /* transport: 1 wireless */
extern void S_0x0E06E608(u32);
extern void S_0x0E07CD4C(void);                            /* read the surface quality (register 7) */
extern void S_0x0E07C8D4(u32);                             /* LOD command to the sensor thread */
extern const char d_rodata[];                              /* stock's constants */
#define HOLD_2 (*(const u16 *)(d_rodata + (0x0E0864A4 - 0x0E084EB0)))      /* 0x0E0864A4 */

#ifdef MOD_MANIFEST
extern const u8 manifest[];
extern const u32 manifest_len;
#endif

/* ---- the debug peek (plan/34): GET 0x96, request length 13, [7] 'D', [8] words 1..3, [9..12] the address (little endian).
   Reply (16): [6] 'D', [7] bit k: word k was a bus error, 0x80: refused (outside the allowed windows), [8..19] the words,
   [20..21] the address's low half (a late reply over the radio is told from this one). Only in the protocol thread, on request:
   nothing of it runs at start-up. Each word is read with bus faults ignored (FAULTMASK + CCR.BFHFNMIGN, the probe idiom) and the
   bus-fault status checked after, so an unmapped address answers an error instead of faulting. Refused: the secure firmware's
   MRAM (0x0E000000..0x0E02FFFF) and anything outside code, RAM, peripherals and the core's own registers. A read can still have
   a read side effect on a peripheral that pops a FIFO on read: the host's presets avoid those. */
static int peek_ok(u32 a)
{
    return (a >= 0x0E030000u && a < 0x0E200000u) || (a >= 0x20000000u && a < 0x30000000u) ||
           (a >= 0x50000000u && a < 0x60000000u) || (a >= 0xE0000000u && a < 0xE0100000u);
}
static u32 peek_word(u32 a, u32 *err)
{
    u32 fm, ccr, v;
    __asm__ volatile("mrs %0, faultmask\n cpsid f" : "=r"(fm) : : "memory");
    ccr = R32(0xE000ED14u);
    R32(0xE000ED14u) = ccr | (1u << 8);                   /* CCR.BFHFNMIGN: precise bus faults ignored at FAULTMASK */
    R32(0xE000ED28u) = 0xFF00u;                            /* BFSR cleared */
    __asm__ volatile("dsb\n isb" : : : "memory");
    v = R32(a);
    __asm__ volatile("dsb\n isb" : : : "memory");
    *err = (R32(0xE000ED28u) & 0xFF00u) != 0;
    R32(0xE000ED28u) = 0xFF00u;
    R32(0xE000ED14u) = ccr;
    __asm__ volatile("dsb\n isb\n msr faultmask, %0" : : "r"(fm) : "memory");
    return v;
}
static void dbg_peek(void)
{
    u32 a = (PKT[9] | (u32)PKT[10] << 8 | (u32)PKT[11] << 16 | (u32)PKT[12] << 24) & ~3u, n = PKT[8], st = 0;
    if (n < 1 || n > 3) n = 3;
    for (u32 k = 0; k < 3; k++) {
        u32 v = 0, e = 0;
        if (k < n) {
            if (peek_ok(a + 4 * k)) v = peek_word(a + 4 * k, &e);
            else st |= 0x80;
        }
        st |= e << k;
        PKT[8 + 4 * k] = (u8)v; PKT[9 + 4 * k] = (u8)(v >> 8); PKT[10 + 4 * k] = (u8)(v >> 16); PKT[11 + 4 * k] = (u8)(v >> 24);
    }
    PKT[6] = 0x44; PKT[7] = (u8)st; PKT[20] = (u8)a; PKT[21] = (u8)(a >> 8);
}
/* ---- 2026-12-17: the chip's boot configuration, read only (the panel's Device tab: has the UICR / its PERIPHCONF table been changed).
   GET 0x96, length 13, [7] 'U'. Reply (16): [6] 'U', [7] the state: 0 as shipped (UICR's PERIPHCONF pointer the known one, the vendor's
   174 entries as dumped from a factory mouse, nothing after them), 1 ours added (entry 174 = the DPPIC133 channel-0 grant of plan/58 / 65,
   nothing else), 2 other entries after the vendor's, 3 UICR's PERIPHCONF pointer is not the known one, 4 the vendor's entries differ,
   5 unreadable (a bus error); [8] entries in use after the vendor's (to 255), [9] flags: bit 0 entry 174 is ours, bit 1 IronSide is the
   release the grant was proven on, bit 2 its boot report present; [10..13] IronSide's version word, [14..17] the FNV-1a of the vendor's
   entries, [18..21] UICR's PERIPHCONF address word. Reads only: no DPPI test write (hs_grant_live's would disturb a running hardware read
   start), every word through the peek's bus-fault-safe read. ~1000 reads in the protocol thread, on request only; nothing at start-up.
   Older builds answer it as stock does (one byte, the surface quality): the host tells them apart by the length. */
#define UI_PC     0x0E1FE000u                              /* (plan/65: UICR 0x0FFF8068 / 6C / 70 = {~0, this, 0x200}) */
#define UI_PC_N   174u
#define UI_PC_MAX 0x200u
#define UI_PC_FNV 0x1745A771u                              /* (FNV-1a over the vendor's 348 words: out/analysis/factory, plan/64 s2) */
static void uicr_stat(void)
{
    u32 e = 0, bad = 0, n = 0, ours = 0, h = 0x811C9DC5u, st;
    u32 rep = peek_word(0x2F88F980u, &e); bad |= e;
    u32 isv = peek_word(0x2F88F984u, &e); bad |= e;
    u32 en = peek_word(0x0FFF8068u, &e); bad |= e;
    u32 pa = peek_word(0x0FFF806Cu, &e); bad |= e;
    u32 mx = peek_word(0x0FFF8070u, &e); bad |= e;
    if (!bad && en == 0xFFFFFFFFu && pa == UI_PC && mx == UI_PC_MAX) {
        for (u32 i = 0; i < 2u * UI_PC_N; i++) { h ^= peek_word(UI_PC + 4u * i, &e); bad |= e; h *= 0x01000193u; }
        for (u32 k = UI_PC_N; k < UI_PC_MAX; k++) {
            u32 a = peek_word(UI_PC + 8u * k, &e); bad |= e;
            u32 b = peek_word(UI_PC + 8u * k + 4u, &e); bad |= e;
            if (a == 0xFFFFFFFFu && b == 0xFFFFFFFFu) continue;
            n++;
            if (k == UI_PC_N && a == 0x5F9A0680u && b == 0x00030100u) ours = 1;
        }
        st = bad ? 5u : h != UI_PC_FNV ? 4u : !n ? 0u : (n == 1u && ours) ? 1u : 2u;
    } else {
        st = bad ? 5u : 3u;
        h = 0;
    }
    u32 rp = rep == 0x4D69546Fu;
    PKT[6] = 0x55; PKT[7] = (u8)st; PKT[8] = (u8)(n > 255u ? 255u : n);
    PKT[9] = (u8)(ours | (rp && isv == 0x1602000Eu) << 1 | rp << 2);
    for (u32 i = 0; i < 4; i++) { PKT[10 + i] = (u8)(isv >> 8 * i); PKT[14 + i] = (u8)(h >> 8 * i); PKT[18 + i] = (u8)(pa >> 8 * i); }
}
#ifdef MOD_OTAPROBE
/* ---- plan/47 P1 / P3 (diagnostic builds only, KO1_MOUSE_OTAPROBE=1): can the running radio core write its own application region, and how
   fast. GET 0x96, length 13, [7] 'W', [8..11] the address: refused unless it is in OP_LO..OP_HI and 16-byte aligned (one MRAM word):
   behind any image of ours (they end before ~0x0E08C200; stale bytes of older, larger images reach ~0x0E09xxxx, erased MRAM from
   0x0E0A0000) and well below stock's settings page (0x0E1A7000) and whatever factory data sits up there; or a line wholly inside the build
   manifest (data in the image itself: is the image's own region writable too). The 16 bytes there are read, a pattern
   (their complement) written, read back, then the original written back and read again; every access with bus faults ignored (the
   peek's idiom), the store's bus-fault state checked after a DSB (a pending imprecise one cleared too), so a protected region answers
   an error instead of faulting. Reply (16): [6] 'W', [7] status: bit 0 the read faulted, 1 the write faulted (or left a pending /
   imprecise fault), 2 the pattern read back, 3 the restore read back, 0x80 refused; [8..11] DWT cycles of the four stores + DSB,
   [12..15] the first word after the write, [16..19] the first word before, [20..21] the address's low half. Nothing at start-up. */
#define OP_LO 0x0E08D000u
#define OP_HI 0x0E100000u
static u32 op_store(u32 a, const u32 *w, u32 *cyc)
{
    u32 fm, ccr, e;
    __asm__ volatile("mrs %0, faultmask\n cpsid f" : "=r"(fm) : : "memory");
    ccr = R32(0xE000ED14u);
    R32(0xE000ED14u) = ccr | (1u << 8);
    R32(0xE000ED28u) = 0xFF00u;
    R32(0xE000EDFCu) |= 1u << 24;                          /* DEMCR.TRCENA */
    R32(0xE0001000u) |= 1u;                                /* DWT CYCCNT on */
    __asm__ volatile("dsb\n isb" : : : "memory");
    u32 t0 = R32(0xE0001004u);
    for (u32 k = 0; k < 4; k++)
        R32(a + 4 * k) = w[k];
    __asm__ volatile("dsb\n isb" : : : "memory");
    *cyc = R32(0xE0001004u) - t0;
    e = (R32(0xE000ED28u) & 0xFF00u) != 0 || (R32(0xE000ED24u) & (1u << 13)) != 0;   /* BFSR, or SHCSR.BUSFAULTPENDED */
    R32(0xE000ED24u) &= ~(1u << 13);
    R32(0xE000ED28u) = 0xFF00u;
    R32(0xE000ED14u) = ccr;
    __asm__ volatile("dsb\n isb\n msr faultmask, %0" : : "r"(fm) : "memory");
    return e;
}
static void ota_probe(void)
{
    u32 a = PKT[8] | (u32)PKT[9] << 8 | (u32)PKT[10] << 16 | (u32)PKT[11] << 24, st = 0, cyc = 0, orig[4], pat[4], back = 0, e = 0;
    u32 in_mf = 0;
#ifdef MOD_MANIFEST
    in_mf = a >= (u32)(uintptr_t)manifest && a + 16 <= (u32)(uintptr_t)manifest + manifest_len;   /* (a line of the image itself that is data, not code: P1 for
                                                              the image's own region, which the final copy has to write) */
    {                                                      /* (or the same line in the vendor bootloader's second slot, 0x9F000 above: the copy it
                                                              installs from, found 2026-12-09) */
        u32 b = (u32)(uintptr_t)manifest + 0x9F000u;
        if (a >= b && a + 16 <= b + manifest_len) in_mf = 1;
    }
#endif
    if ((!in_mf && (a < OP_LO || a + 16 > OP_HI)) || (a & 15)) {
        st = 0x80;
    } else {
        for (u32 k = 0; k < 4; k++) { orig[k] = peek_word(a + 4 * k, &e); st |= e; pat[k] = ~orig[k]; }
        if (!(st & 1)) {
            if (op_store(a, pat, &cyc)) st |= 2;
            u32 ok = 1;
            for (u32 k = 0; k < 4; k++) { u32 v = peek_word(a + 4 * k, &e); if (k == 0) back = v; if (v != pat[k] || e) ok = 0; }
            if (ok) st |= 4;
            if (!(PKT[12] == 0x4C && in_mf)) {                 /* ([12] 'L', a manifest line only: left complemented, for P4: does the bootloader
                                                              check the image before it starts it. A second 'L' probe of the same line puts it back) */
                u32 c2;
                if (op_store(a, orig, &c2)) st |= 2;
                ok = 1;
                for (u32 k = 0; k < 4; k++) { u32 v = peek_word(a + 4 * k, &e); if (v != orig[k] || e) ok = 0; }
                if (ok) st |= 8;
            } else {
                st |= 0x10;                                 /* (left changed) */
            }
        }
    }
    PKT[6] = 0x57; PKT[7] = (u8)st;
    for (u32 j = 0; j < 4; j++) { PKT[8 + j] = (u8)(cyc >> 8 * j); PKT[12 + j] = (u8)(back >> 8 * j); PKT[16 + j] = (u8)((st & 0x80 ? 0 : orig[0]) >> 8 * j); }
    PKT[20] = (u8)a; PKT[21] = (u8)(a >> 8);
}
#endif
static u16 get16(bytes p) { return ((volatile struct un16 *)(uintptr_t)p)->v; }
static void put16(bytes p, u32 v) { ((volatile struct un16 *)(uintptr_t)p)->v = (u16)v; }
static u32 drv(u32 off) { u32 d = DRV; return d ? R32(d + off) : 0; }
static void call1(u32 off, u32 arg)                        /* a driver function, if there is one */
{
    u32 f = drv(off);
    if (f)
        ((void (*)(u32))(uintptr_t)f)(arg);
}
static void fail(u32 code) { PKT[0] = (u8)code; }
static void reply(u32 len) { PKT[3] = (u8)len; }
static void save(void) { S_0x0E0711A4(8, 0); }
static void saved(void) { save(); reply(2); }
static void woke(u32 hold) { R8(0x2300AACE) = 1; R16(0x2300A940) = (u16)hold; }

/* the active profile's stage table into the working copy, its CPI to the sensor; `beep`: after a driver call */
static void use_stages(u32 beep)
{
    bytes src = PROF(ACTIVE) + 0x3D, w = (bytes)0x2300AE46;
    for (u32 k = 0; k < 0x20; k += 4)
        ((volatile struct un32 *)(uintptr_t)(w + k))->v = ((volatile struct un32 *)(uintptr_t)(src + k))->v;
    bytes s = w + 4u * w[1], p = PROF(ACTIVE);
    u32 x = get16(s + 2), y = get16(s + 4);
    put16(p + 0x35, x);
    R16(0x2300AE42) = (u16)x;
    put16(p + 0x37, y);
    R16(0x2300AE44) = (u16)y;
    u32 f = drv(0x10);
    if (f) {
        ((void (*)(u32, u32))(uintptr_t)f)(x, y);
        if (beep)
            S_0x0E06E608(1);
    }
    p = PROF(ACTIVE);
    if (p[0x5C])
        p[0x5C] = 0;
}

static void set_rate(void)
{
    if (!PKT[6] || !PKT[7])
        return fail(0xA2);
    if (R8(0x2300AE84) || S_0x0E06E448() == 1) {
        PROF(PKT[6] - 1u)[0x53] = PKT[7];
        for (u32 k = 0; k < 3; k++)
            R8(0x2300AE74 + k) = (u8)S_0x0E06E428(PROF(k)[0x53]);
        save();
        S_0x0E06E410(5);
        reply(2);
    }
    woke(0);
}

static void set_stages(u32 i)
{
    bytes p = PROF(i);
    woke(0x32);
    u32 n = PKT[7];
    p[0x3D] = (u8)(n >= 5 ? 5 : n);
    for (u32 k = 0; k < n; k++) {                          /* (stock does not bound it either) */
        bytes e = PKT + 8 + 4 * k;
        u32 x = (u32)e[0] << 8 | e[1];
        put16(p + 0x3F + 4 * k, x);
        x = (u32)e[2] << 8 | e[3];
        put16(p + 0x41 + 4 * k, x);
    }
    if (i == ACTIVE) {
        use_stages(0);
        save();
    }
}

static void get_stages(u32 i)
{
    PKT[7] = PROF(i)[0x3D];
    u32 k = 0;
    for (; PKT[7] > (u8)k; k++) {
        bytes e = PKT + 8 + 4u * (u8)k;
        e[0] = (u8)(get16(PROF(PKT[6] - 1u) + 0x3F + 4u * (u8)k) >> 8);
        e[1] = (u8)get16(PROF(PKT[6] - 1u) + 0x3F + 4u * (u8)k);
        e[2] = (u8)(get16(PROF(PKT[6] - 1u) + 0x41 + 4u * (u8)k) >> 8);
        e[3] = (u8)get16(PROF(PKT[6] - 1u) + 0x41 + 4u * (u8)k);
    }
    reply(PKT[7] * 4u + 2);
}

static void set_cpi(u32 i)
{
    bytes p = PROF(i);
    woke(0x32);
    u32 x = __builtin_bswap16(get16(PKT + 7)), y = __builtin_bswap16(get16(PKT + 9));
    put16(p + 0x35, x);
    put16(p + 0x37, y);
    u32 s = SENSOR, lim = s == 2 ? 26000 : s == 3 ? 30000 : 0;
    if (lim) {
        put16(p + 0x35, x >= lim ? lim : x);
        if (y > lim)
            put16(p + 0x37, lim);
    }
    if (i == ACTIVE) {
        x = get16(p + 0x35);
        R16(0x2300AE42) = (u16)x;
        y = get16(p + 0x37);
        R16(0x2300AE44) = (u16)y;
        u32 f = R32(DRV + 0x10);
        if (f)
            ((void (*)(u32, u32))(uintptr_t)f)(x, y);
    }
    save();
}

static void set_lod(u32 i)
{
    u32 s = SENSOR;
#ifdef MOD_SREG                                            /* the sensor's registers (every source build, plan/38; was module lod's): length 4 = write (page, reg, value),
                                                              5 = read (page, reg), 3 = choose the page-0 register GET 0x96 reports. Through the sensor thread's queue */
    if (s == 3 && PKT[3] == 4) {
        S_0x0E07C8D4((u32)PKT[7] << 16 | (u32)PKT[8] << 8 | PKT[9]);
        return reply(2);
    }
    if (s == 3 && PKT[3] == 5) {                           /* read any register (page [7], reg [8]): the sensor thread reads it; GET 0x96 length 10 'P' the result */
        extern volatile u8 paw_peek[4];
        paw_peek[0] = 0;
        S_0x0E07C8D4(1u << 24 | (u32)PKT[7] << 16 | (u32)PKT[8] << 8);
        return reply(2);
    }
    if (s == 3 && PKT[3] == 6) {                           /* plan/57: one register read [9] times back to back (page [7], reg [8]), stamped: the sensor thread; paw_fs_* the result */
        extern volatile u8 paw_fs_n;
        paw_fs_n = 0;
        S_0x0E07C8D4(2u << 24 | (u32)PKT[7] << 16 | (u32)PKT[8] << 8 | PKT[9]);
        return reply(2);
    }
    if (s == 3 && PKT[3] == 3) {
        R8(0x2300BD2E) = (u8)(PKT[7] - 7);
        return reply(2);
    }
#endif
#ifdef MOD_LOD                                             /* module lod: the raw code */
    if (s == 3) {
        u32 v = PKT[7];
#else
    if (s == 2) {
        u32 v = PKT[7];
        if (v != 1 && v != 2)
            return fail(0xA2);
        PROF(i)[0x59] = (u8)v;
        if (i == ACTIVE)
            call1(0x18, PROF(i)[0x59]);
    } else if (s == 3) {
        u32 v = PKT[7], m = v & 0x7F;
        if (m != 1 && m != 2 && m != 7)
            return fail(0xA2);
#endif
        PROF(i)[0x59] = (u8)v;
        if (i == ACTIVE)
            call1(0x18, v);
    }
    saved();
}

static void drv_mode(u32 want)                             /* driver: mode now? (+8); another one wanted: set it (+0xC) */
{
    u32 f = drv(8);
    if (!f || ((u32 (*)(void))(uintptr_t)f)() == want)
        return;
    f = R32(DRV + 0xC);
    if (f)
        ((void (*)(u32))(uintptr_t)f)(want);
}

static void set_57(u32 i)
{
    bytes p = PROF(i);
    u32 on = PKT[7] != 0;
    p[0x57] = (u8)on;
    if ((on || p[0x53] <= 0x1F) && i == ACTIVE && DRV && R32(DRV + 0xC)) {
        if (!p[0x5B])
            ((void (*)(u32))(uintptr_t)R32(DRV + 0xC))(4);
        else if (((u32 (*)(void))(uintptr_t)R32(DRV + 8))() != 5)
            ((void (*)(u32))(uintptr_t)R32(DRV + 0xC))(5);
    }
    saved();
}

static void set_5b(u32 i)
{
    u32 v = PKT[7];
    if (v == 1 && SENSOR == 2)
        return fail(0xA3);
    PROF(i)[0x5B] = v != 0;
    woke(0);
    S_0x0E06E608(0xD);
    i = PKT[6] - 1u;
    if (i == ACTIVE)
        drv_mode(PROF(i)[0x5B] ? 5 : PROF(i)[0x53] <= 0x10 ? 2 : 4);
    saved();
}

static void set_flag(u32 i, u32 off, u32 fn)
{
    u32 v = PKT[7] != 0;
    PROF(i)[off] = (u8)v;
    if (fn && i == ACTIVE)
        call1(fn, v);
    saved();
}

__attribute__((used)) void settings_command(void)
{
    u32 cmd = PKT[5], i = PKT[6] - 1u;
    switch (cmd) {                                         /* these take no profile, or look at it themselves */
    case 0x00: return set_rate();
    case 0x82:
        if (PKT[6]) {
            PKT[7] = (u8)(PROF(i)[0x3E] + 1);
            reply(2);
        }
        return;
    case 0x8F:
        if (SENSOR == 2 || SENSOR == 3)
            PKT[6] = SENSOR == 2 ? 1 : 2;
        return;
    case 0x96:
#ifdef MOD_MANIFEST                                        /* the build manifest (fw/manifest.c): request length 9, [7] 'M', [8] page -> 14 bytes */
        if (PKT[3] == 9 && PKT[7] == 0x4D) {
            u32 page = PKT[8];
            PKT[6] = 0x4D;
            if (page >= (manifest_len + 13) / 14) {
                PKT[7] = 0xEE;
            } else {
                PKT[7] = (u8)page;
                for (u32 k = 0; k < 14; k++)
                    PKT[8 + k] = manifest[14 * page + k];
            }
            return reply(16);
        }
#endif
#ifdef MOD_SREG                                            /* the register read (set_lod length 5): request length 10, [7] 'P' -> [7] done, [8] value, [9] page, [10] reg */
        if (PKT[3] == 10 && PKT[7] == 0x50) {
            extern volatile u8 paw_peek[4];
            PKT[6] = 0x50;
            PKT[7] = paw_peek[0];
            PKT[8] = paw_peek[1];
            PKT[9] = paw_peek[2];
            PKT[10] = paw_peek[3];
            return reply(16);
        }
#endif
#ifdef MOD_TRACE                                           /* the hot-path trace (plan/27, fw/mouse/trace.c): request length 11, [7] 'T' */
        if (PKT[3] == 11 && PKT[7] == 0x54) {
            extern void tr_cmd(volatile u8 *p);
            tr_cmd(PKT);
            return reply(16);
        }
#endif
#if defined(MOD_TRACE) && defined(MOD_BOOTREC)             /* the boot recorder (plan/32, fw/mouse/bootrec.c): request length 11, [7] 'B' */
        if (PKT[3] == 11 && PKT[7] == 0x42) {
            extern void br_cmd(volatile u8 *p);
            br_cmd(PKT);
            return reply(16);
        }
#endif
        if (PKT[3] == 13 && PKT[7] == 0x59) {                /* synthetic motion (plan/34, fw/motion/mouse_motion.c): [8] amplitude (0 stops),
                                                              [9..10] reads / 64 (it ends by itself), [11] pulse period in reads (0: the octagon; plan/37);
                                                              reply [6] 'Y', [7..10] reads left */
            extern volatile u32 syn_left __attribute__((weak));
            extern volatile u8 syn_amp __attribute__((weak));
            if (!&syn_left || !&syn_amp) { PKT[6] = 0x59; PKT[7] = 0xEE; return reply(16); }   /* (stock's sensor decode in this build: none) */
            u32 amp = PKT[8], reads = ((u32)PKT[9] | (u32)PKT[10] << 8) * 64u;
            extern volatile u8 syn_period __attribute__((weak));
            syn_left = 0;
            if (&syn_period) syn_period = PKT[11];
            syn_amp = (u8)(amp > 16 ? 16 : amp);
            syn_left = amp ? reads : 0;
            u32 left = syn_left;
            PKT[6] = 0x59; PKT[7] = (u8)left; PKT[8] = (u8)(left >> 8); PKT[9] = (u8)(left >> 16); PKT[10] = (u8)(left >> 24);
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x4C) {                /* link mode (plan/34, fw/mouse/linkmode.c): [8] 1 radio while plugged in, 0 auto */
            extern void lm_cmd(volatile u8 *p) __attribute__((weak));
            if (!lm_cmd) { PKT[6] = 0x4C; PKT[7] = 0xEE; return reply(16); }
            lm_cmd(PKT);
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x46) {                /* the crash log (plan/34, fw/mouse/fault.c): [8] 1 clear, 2..5 a deliberate fault */
            extern void fl_cmd(volatile u8 *p) __attribute__((weak));
            if (!fl_cmd) { PKT[6] = 0x46; PKT[7] = 0xEE; return reply(16); }
            fl_cmd(PKT);
            return reply(16);
        }
#ifdef MOD_CLOG
        if (PKT[3] == 13 && PKT[7] == 0x43) {                /* the contact log (plan/42, fw/features/click_core.c, click-core.log=on): [8] the host's
                                                              read index -> [6] 'C', [7] the write index, [8..19] up to 3 entries from the read index,
                                                              [20] how many, [21] 0 (a build without it: the stock reply) */
            extern volatile u32 ck_log_ring[64];
            extern volatile u8 ck_log_w;
            PKT[6] = 0x43;
            u32 w = ck_log_w, r = PKT[8], n = (u8)(w - r);
            if (n > 3) n = 3;
            for (u32 k = 0; k < n; k++) {
                u32 v = ck_log_ring[(u8)(r + k) % 64u];
                PKT[8 + 4 * k] = (u8)v; PKT[9 + 4 * k] = (u8)(v >> 8); PKT[10 + 4 * k] = (u8)(v >> 16); PKT[11 + 4 * k] = (u8)(v >> 24);
            }
            PKT[7] = (u8)w; PKT[20] = (u8)n; PKT[21] = 0;
            return reply(16);
        }
#endif
#ifdef MOD_OTAPROBE
        if (PKT[3] == 13 && PKT[7] == 0x57) {                /* plan/47's write probe (diagnostic builds) */
            ota_probe();
            return reply(16);
        }
#endif
#ifdef MOD_SBTN
        if (PKT[3] == 13 && PKT[7] == 0x53) {                /* our middle / side button engine's state (fw/mouse/sbtn.c) */
            extern void sb_stat(volatile u8 *p);
            sb_stat(PKT);
            return reply(16);
        }
#endif
#ifdef MOD_OTA
        if ((PKT[3] == 13 || PKT[3] == 40) && PKT[7] == 0x4F) {   /* plan/47: the update over the air (fw/mouse/ota.c) */
            extern void ota_cmd(volatile u8 *p);
            ota_cmd(PKT);
            return reply(16);
        }
#endif
        if (PKT[3] == 13 && PKT[7] == 0x49) {                /* plan/56: idle straight to WFI (KO1_MOUSE_IDLEWFI builds): [8] 1 on, 0 off (stock's policy), 2 ask; reply [6] 'I', [7] 1 on / 0 off / 0xEE not built */
#ifdef MOD_IDLEWFI
            extern volatile u8 iw_off;
            if (PKT[8] < 2) iw_off = PKT[8] ? 0 : 1;
            PKT[6] = 0x49; PKT[7] = iw_off ? 0 : 1;
#else
            PKT[6] = 0x49; PKT[7] = 0xEE;
#endif
            return reply(16);
        }
#if defined(FL_AUTO) && defined(FL_PB)
#define FL_PB_Q FL_PB
#elif defined(FL_AUTO)
#define FL_PB_Q 67                                         /* (the build's P in the reply while the lock never wrote: --frame-lock 67, else 16k-b's 50) */
#else
#define FL_PB_Q 50
#endif
#ifdef MOD_FLOCK
        if (PKT[3] == 13 && PKT[7] == 0x41) {                /* plan/61 s11: the frame lock's write guard (fw/motion/mouse_motion.c fl_apply): [8] us before the
                                                              edge, [9] us after (both 0: off), [10] 1 every write / 0 shortening only, [11] the 0x42 write's offset in us,
                                                              [12] 1 set / 0 ask / 2 the far step's cap from [8]; reply [6] 'A', [7..10] as set, [11..14] writes deferred, [15..18] checked */
            extern volatile u8 fl_glo, fl_ghi, fl_gall, fl_goff; extern volatile u32 fl_gdef, fl_gchk;
            if (PKT[12] == 1) { fl_glo = PKT[8]; fl_ghi = PKT[9]; fl_gall = PKT[10]; fl_goff = PKT[11]; }
            { extern volatile u8 fl_vcap; if (PKT[12] == 4) fl_vcap = PKT[8] <= 3u ? PKT[8] : 0u; PKT[21] = fl_vcap; }   /* ([12] 4: MOTION's time from the vector's entry capture, [8] 1 on; reply [21]) */   /* ([12] 3: the learned rate's margin around the nominal from [8], 1/64 step, 0 off; reply [20]) */   /* ([12] 2: the far step's cap from [8] (0 = the build's 4); reply [19]) */
            u32 g = fl_gdef, c = fl_gchk;
            PKT[6] = 0x41; PKT[7] = fl_glo; PKT[8] = fl_ghi; PKT[9] = fl_gall; PKT[10] = fl_goff;
            PKT[11] = (u8)g; PKT[12] = (u8)(g >> 8); PKT[13] = (u8)(g >> 16); PKT[14] = (u8)(g >> 24);
            PKT[15] = (u8)c; PKT[16] = (u8)(c >> 8); PKT[17] = (u8)(c >> 16); PKT[18] = (u8)(c >> 24);
            return reply(16);
        }
#endif
        if (PKT[3] == 13 && PKT[7] == 0x51) {                /* plan/57: the frame lock (KO1_MOUSE_FLOCK builds): [8] 1 on, 0 off, 2 ask; [9] the target in us after the read
                                                              (0: keep); [10] v3 mode + 1 (0 keep; bit 0 the learned rate, bit 1 proportional steps); [11] frames a read (3, 4; 0 keep); reply [6] 'Q', [7] on (0xEE not built), [8] P now, [9..10] target ticks, [11..14] edges, [15..18] steers, [19..20] last error (s16 ticks) */
#ifdef MOD_FLOCK
            extern volatile u8 fl_on, fl_cur; extern volatile u16 fl_target; extern volatile u32 fl_seq, fl_steer; extern volatile s32 fl_e;
            extern void on_enable(u32 on);
            if (PKT[8] < 2) { fl_on = PKT[8]; if (fl_on) on_enable(1); }
            { extern volatile u32 fl_oi, fl_ok; if (PKT[8] == 1) { fl_oi = 0; fl_ok = 64; } }   /* (on: the onset recorder starts over) */
            if (PKT[9]) fl_target = (u16)(PKT[9] * 16u);
            { extern volatile u8 fl_moff; if (PKT[10]) fl_moff = (u8)((3u ^ ((PKT[10] - 1u) & 3u)) | ((PKT[10] - 1u) & 4u) | (8u ^ ((PKT[10] - 1u) & 8u)) | ((PKT[10] - 1u) & 240u)); }   /* (bit 4: option B, the pause probe; bit 5: no tail writes; bit 6: no SPI watchdog; bit 7: decoy writes, P unchanged (2026-12-12)) */   /* (+ bit 2: observe only; bit 3: the edge's IRQ high (fl_moff bit 3 set: stock's level)) */
            { extern void fl_prio(void); extern volatile u8 fl_init; if (PKT[8] < 2) fl_init = 1; fl_prio(); }   /* (the edge's level (fw/motion/mouse_motion.c); an on / off before the first read: the build's auto start skipped) */
            { extern volatile s32 fl_r, fl_acc; if (PKT[12]) { fl_r = (s32)(s8)PKT[12] * 512; fl_acc = 0; } }   /* ([12] the rate's seed, s8 in 1/128 step a read; 0 keep) */
            extern volatile u8 fl_nf, fl_nfc; extern volatile u32 fl_tgc;
            if (PKT[11] >= 1 && PKT[11] <= 4) fl_nf = PKT[11]; else if (PKT[11] == 0xFF) fl_nf = 0;   /* ([11] frames a read 1..4, 0xFF automatic (the read period / the build's P), 0 keep) */
            u32 q = fl_seq, st = fl_steer, tg = fl_tgc; s32 e = fl_e;
            PKT[6] = 0x51; PKT[7] = fl_on; PKT[8] = fl_cur ? fl_cur : FL_PB_Q; PKT[9] = (u8)tg; PKT[10] = (u8)(tg >> 8);
            PKT[11] = (u8)q; PKT[12] = (u8)(q >> 8); PKT[13] = (u8)(q >> 16); PKT[14] = (u8)(q >> 24);
            PKT[15] = (u8)st; PKT[16] = (u8)(st >> 8); PKT[17] = (u8)(st >> 16); PKT[18] = (u8)(st >> 24);
            PKT[19] = (u8)e; PKT[20] = (u8)((u32)e >> 8);
            { extern volatile u8 fl_moff; PKT[21] = (u8)((3u ^ (fl_moff & 3u)) | (fl_moff & 4u) | (8u ^ (fl_moff & 8u)) | (fl_nfc & 15u) << 4); }   /* ([21] the v3 mode now | frames a read in use << 4) */
#else
            PKT[6] = 0x51; PKT[7] = 0xEE;
#endif
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x4A) {                /* plan/57: the phase lock's 2..8 us zone (MOD_PHASELOCK builds): [8] 1 halved (an experiment), 0 a tick a read (the default), 2 ask; reply [6] 'J', [7] 1 / 0 / 0xEE */
#ifdef MOD_PHASELOCK
            extern volatile u8 pl_half;
            if (PKT[8] < 2) pl_half = PKT[8] ? 1 : 0;
            PKT[6] = 0x4A; PKT[7] = pl_half;
#else
            PKT[6] = 0x4A; PKT[7] = 0xEE;
#endif
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x52) {                /* plan/57: the read interrupt's tail at a lower level (KO1_MOUSE_RTAIL builds): [8] 1 on, 0 off, 2 ask; reply [6] 'R', [7] 1 / 0 / 0xEE */
#ifdef MOD_RTAIL
            extern volatile u8 rt_off;
            if (PKT[8] < 2) rt_off = PKT[8] ? 0 : 1;
            PKT[6] = 0x52; PKT[7] = rt_off ? 0 : 1;
#else
            PKT[6] = 0x52; PKT[7] = 0xEE;
#endif
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x45) {                /* plan/57: the early SPI start (KO1_MOUSE_EARLYSPI builds): [8] 1 on, 0 off, 2 ask; reply [6] 'E', [7] 1 on / 0 off / 0xEE */
#ifdef MOD_EARLYSPI
            extern volatile u8 es_off;
            if (PKT[8] < 2) es_off = PKT[8] ? 0 : 1;
            PKT[6] = 0x45; PKT[7] = es_off ? 0 : 1;
#else
            PKT[6] = 0x45; PKT[7] = 0xEE;
#endif
            return reply(16);
        }
#ifdef MOD_HWSTART
        if (PKT[3] == 13 && PKT[7] == 0x48) {                /* plan/63: the hardware read start (KO1_MOUSE_HWSTART builds): [8] 1 on, 0 off, 2 ask; reply [6] 'H', [7] 1 on / 0 off,
                                                              [8] the state, [9..14] hs_n[0..2] (arms, re-arms, bursts the compare started) low 16 bits each, [15] hs_n[3] (late starts) low 8 */
            extern volatile u8 hs_on, hs_state, hs_init;
            extern volatile u32 hs_n[8], hs_isver;
            if (PKT[8] == 3) {                               /* (plan/65: [7] the grant's status, [8..11] the IronSide version word seen) */
                PKT[6] = 0x48; PKT[7] = hs_init; u32 v = hs_isver;
                PKT[8] = (u8)v; PKT[9] = (u8)(v >> 8); PKT[10] = (u8)(v >> 16); PKT[11] = (u8)(v >> 24);
                return reply(16);
            }
            if (PKT[8] < 2) { extern volatile u8 hs_host; hs_on = PKT[8]; hs_host = 1; }
            PKT[6] = 0x48; PKT[7] = hs_on; PKT[8] = hs_state;
            for (int i = 0; i < 3; i++) { PKT[9 + 2 * i] = (u8)hs_n[i]; PKT[10 + 2 * i] = (u8)(hs_n[i] >> 8); }
            PKT[15] = (u8)hs_n[3];
            return reply(16);
        }
#endif                                                     /* (only in KO1_MOUSE_HWSTART builds: the others keep plan/55 T6, byte for byte) */
#if defined(MOD_FLOCK) && defined(MOD_SPIOWN)
        if (PKT[3] == 13 && PKT[7] == 0x5A) {                /* plan/66 the sensor lab (frame-lock builds with the one SPI claim): [8] 0 lab off / 1 lab on (the lock hands
                                                              off P), 2 write: [9] bank, [10] reg, [11] value; 3 read: [9] bank, [10] reg. Reply [6] 'Z', [7] 1 ok / 0 failed
                                                              (the bus stayed busy) / 0xEE not in this build, [8] the lab flag, [9] the value read. Each access: bank 0x7F
                                                              set, the register, bank 0 again, each retried while a read's burst holds the bus */
            extern volatile u8 fl_lab;
            extern u32 paw_wr(u32, u32);
            extern u32 paw_rd(u32, u8 *);
            u32 sub = PKT[8], ok = 0; u8 v = 0;
            #define ZTRY(x) ({ u32 r_ = 0; for (u32 k_ = 0; k_ < 2000u && !(r_ = (x)); k_++) { u32 g_ = R32(0x5F99C770u); while (R32(0x5F99C770u) - g_ < 2u) { } } r_; })
            /* (plan/66, V 2026-12-14: the bank sequences below run with paw_main's "command running" flag 0x2300A8F4 held, as stock's own register
               commands do. Without it paw_tick kept trying its burst while this thread held the bus: two refused starts in a row call spi_abort
               (0x2300A864), whose STOP takes the END of this thread's blocking transfer -- its semaphore never given, the settings thread blocked for
               good (caught twice: zs_n stuck at 14 and 50, the bus flag free, the core idle). And every burst in between read bank N, not bank 0
               (four bad bursts restart the driver). Taken 0 -> 1 (paw_main's own command: waited for, bounded), re-set if paw_main clears it under
               us, cleared only if ours) */
            u32 zcmd = 0;
            if (sub >= 2 && sub <= 4) {                    /* (the SPI subs only) */
                u32 g0 = R32(0x5F99C770u);
                for (;;) {
                    u32 z0 = 0;
                    if (__atomic_compare_exchange_n((u32 *)(uintptr_t)0x2300A8F4u, &z0, 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) { zcmd = 1; break; }
                    if (R32(0x5F99C770u) - g0 > 20000u) break;
                }
                if (zcmd) { u32 g_ = R32(0x5F99C770u); while (R32(0x5F99C770u) - g_ < 300u) { } }   /* (a burst already started: its END done) */
            }
            #define ZHOLD() do { if (a_load(0x2300A8F4u) != 1u) a_set(0x2300A8F4u, 1u); } while (0)
#ifdef MOD_PURESYNC
            if (sub >= 5 && sub <= 9) {                      /* (PureSync, plan/68: 5 = the register: [9] bank, [10] register, [11] value; 6 = [9] every N
                                                              reads (0 off), [10] the offset after the read in us. Reply [9] writes made (low byte),
                                                              [10] late, [11] refused (low bytes); no SPI here, the flag not taken) */
                extern volatile u8 ps_bank, ps_reg, ps_val, ps_every, ps_off, ps_val2;
                extern volatile u32 ps_n, ps_late, ps_skip;
                if (sub == 5) { ps_every = 0; ps_bank = PKT[9]; ps_reg = PKT[10] & 0x7Fu; ps_val = PKT[11]; ps_val2 = 0; }
                else if (sub == 7) ps_val2 = PKT[9];               /* (7: [9] the second value, 0 none) */
#ifdef MOD_SPILOG
                else if (sub == 8) { extern volatile u8 ps_test; ps_test = PKT[9] ? 1 : 0; }   /* (8: the idle trick's one-shot test armed; [9] 0 disarms) */
                else if (sub == 9) {                         /* (9: its results over this link (no SWD needed): [9] index -> [8] value, [9..11] ticks after the
                                                              read; index 0xFF -> [8] ps_test, [9] count, [10..11] the write's ticks after the read) */
                    extern volatile u8 ps_test; extern volatile u32 ps_tb[64], ps_tn, ps_t;
                    u32 i = PKT[9];
                    PKT[6] = 0x5A; PKT[7] = 1;
                    if (i == 0xFFu) { PKT[8] = ps_test; PKT[9] = (u8)ps_tn; PKT[10] = (u8)ps_t; PKT[11] = (u8)(ps_t >> 8); }
                    else { u32 w = i < 64u ? ps_tb[i] : 0u; PKT[8] = (u8)(w >> 24); PKT[9] = (u8)w; PKT[10] = (u8)(w >> 8); PKT[11] = (u8)(w >> 16); }
                    return reply(16);
                }
#endif
                else { ps_off = PKT[10]; ps_every = PKT[9]; }
                PKT[6] = 0x5A; PKT[7] = 1; PKT[8] = fl_lab; PKT[9] = (u8)ps_n; PKT[10] = (u8)ps_late; PKT[11] = (u8)ps_skip;
                return reply(16);
            }
#endif
            if (sub >= 2 && sub <= 4 && !zcmd) ok = 0;
            else if (sub < 2) { fl_lab = (u8)sub; ok = 1; }
            else if (sub == 10) {                            /* (plan/73 B1: the boot's sensor sequence again, in the sensor thread: [9] its flags (fw/sensor/paw_main.c
                                                              hard_restart); the result in pm_hr (SWD), [9] its run count before this one) */
                extern volatile u32 pm_hr[6];
                extern int S_0x0E07C7D8(volatile u32 *m, long long ticks);
                volatile u32 m[3] = { 12u, PKT[9], PKT[10] };   /* ([10]: bit 5's poll period, 10 us units; 0 = 1000 us) */
                v = (u8)pm_hr[0];
                ok = S_0x0E07C7D8(m, 0) == 0;
            }
            else if (sub == 4) {                             /* (plan/66: [9] bank, [10] reg, [11] n / 4: that register read n times back to back (paw_rd: one chip
                                                              select each, the bus claimed each time), each value with the GRTC's us in zs_buf (value << 24 | us),
                                                              zs_n the count: read over SWD, lined up with the Teensy's chip-select falls) */
                extern volatile u32 zs_buf[512], zs_n;
                u32 n = (u32)PKT[11] * 4u, bank = PKT[9], reg = PKT[10] & 0x7Fu;
                if (n > 512u) n = 512u;
                zs_n = 0;
                ok = ZTRY(paw_wr(0x7F, bank));
                extern volatile u8 paw_bank;
                for (u32 i = 0; ok && i < n; i++) {
                    u8 x = 0;
                    ZHOLD();
                    if (paw_bank != (u8)bank || !ZTRY(paw_rd(reg, &x))) { ok = 0; break; }
                    zs_buf[i] = (u32)x << 24 | (R32(0x5F99C770u) & 0xFFFFFFu);
                    zs_n = i + 1;
                }
                if (!ZTRY(paw_wr(0x7F, 0))) ok = 0;
            }
            else if (sub == 2 || sub == 3) {
                u32 bank = PKT[9], reg = PKT[10] & 0x7Fu, val = PKT[11];
                ok = ZTRY(paw_wr(0x7F, bank));
                if (ok) ok = sub == 2 ? ZTRY(paw_wr(reg, val)) : ZTRY(paw_rd(reg, &v));
                if (!ZTRY(paw_wr(0x7F, 0))) ok = 0;
            }
            if (zcmd) a_set(0x2300A8F4u, 0u);
            #undef ZHOLD
            #undef ZTRY
            PKT[6] = 0x5A; PKT[7] = (u8)ok; PKT[8] = fl_lab; PKT[9] = v;
            return reply(16);
        }
#endif                                                     /* (only in frame-lock builds: the others keep plan/55 T6) */
        if (PKT[3] == 13 && PKT[7] == 0x47) {                /* plan/57: the phase lock's lead (MOD_PHASELOCK builds): [8] 0xFF ask, else the lead in us (0 = the build's); reply [6] 'G', [7] the override (0: the build's) */
#ifdef MOD_PHASELOCK
            extern volatile u32 pl_lead_us;
            if (PKT[8] != 0xFF && PKT[8] < 100) pl_lead_us = PKT[8];
            PKT[6] = 0x47; PKT[7] = (u8)pl_lead_us;
#else
            PKT[6] = 0x47; PKT[7] = 0xEE;
#endif
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x4B) {                /* plan/56: the radio's keep-alive spin (KO1_MOUSE_IDLEWFI builds): [8] 1 = no spin (WFI), 0 = stock's spin, 2 ask; reply [6] 'K', [7] 1 / 0 / 0xEE */
#ifdef MOD_IDLEWFI
            extern volatile u8 ka_nospin;
            if (PKT[8] == 1 && !ka_nospin) { ka_nospin = 1; EXT(0x0E06ACB4, u32 (*)(void))(); }   /* (a spin running now stopped: stock's keep-off) */
            else if (PKT[8] == 0) ka_nospin = 0;           /* (the next request spins again) */
            PKT[6] = 0x4B; PKT[7] = ka_nospin;
#else
            PKT[6] = 0x4B; PKT[7] = 0xEE;
#endif
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x44) {                /* the debug peek (plan/34) */
            dbg_peek();
            return reply(16);
        }
        if (PKT[3] == 13 && PKT[7] == 0x55) {                /* the chip's boot configuration, read only (2026-12-17, below) */
            uicr_stat();
            return reply(16);
        }
        S_0x0E07CD4C();
        PKT[6] = R8(0x2300BD21);
        return reply(1);
    case 0x01: case 0x02: case 0x03: case 0x04: case 0x08: case 0x09: case 0x0A: case 0x0B: case 0x0D: case 0x13: case 0x14:
    case 0x80: case 0x81: case 0x83: case 0x84: case 0x88: case 0x89: case 0x8A: case 0x8B: case 0x8D: case 0x93: case 0x94: case 0x97:
        break;
    default:
        return fail(0xA3);
    }
    if (!PKT[6])
        return fail(0xA2);
    bytes p = PROF(i);
    switch (cmd) {
    case 0x01: return set_stages(i);
    case 0x02: {
        woke(HOLD_2 - 5u);
        u32 v = PKT[7];
        p[0x3E] = (u8)((v >= 5 ? 5 : v) - 1);
        if (i == ACTIVE)
            use_stages(1);
        return save();
    }
    case 0x03: return set_cpi(i);
    case 0x04:
        p[0x55] = PKT[7] != 0;
        if (i == ACTIVE)
            call1(0x1C, p[0x55]);
        return save();
    case 0x08: return set_lod(i);
    case 0x09: woke(0); return set_flag(i, 0x54, 0x14);
    case 0x0A: return set_flag(i, 0x56, 0x20);
    case 0x0B: return set_57(i);
    case 0x0D: return set_flag(i, 0x58, 0);
    case 0x13: return set_5b(i);
    case 0x14:
        p[0x5A] = PKT[7];
        if (i == ACTIVE)
            call1(0x24, p[0x5A]);
        return saved();
    case 0x81: return get_stages(i);
    case 0x83:
        PKT[7] = (u8)(get16(p + 0x35) >> 8);
        PKT[8] = (u8)get16(p + 0x35);
        PKT[9] = (u8)(get16(p + 0x37) >> 8);
        PKT[10] = (u8)get16(p + 0x37);
        return reply(5);
    case 0x97:
        PKT[7] = (u8)(get16(p + 0x39) >> 8);
        PKT[8] = (u8)get16(p + 0x39);
        PKT[9] = (u8)(get16(p + 0x3B) >> 8);
        PKT[10] = (u8)get16(p + 0x3B);
        PKT[11] = p[0x5C];
        return reply(6);
    case 0x80: PKT[7] = p[0x53]; break;
    case 0x84: PKT[7] = p[0x55]; break;
    case 0x88: PKT[7] = p[0x59]; break;
    case 0x89: PKT[7] = p[0x54]; break;
    case 0x8A: PKT[7] = p[0x56]; break;
    case 0x8B: PKT[7] = p[0x57]; break;
    case 0x8D: PKT[7] = p[0x58]; break;
    case 0x93: PKT[7] = p[0x5B]; break;
    case 0x94: PKT[7] = p[0x5A]; break;
    }
    reply(2);
}
