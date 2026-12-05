/* Dock display engine with the host API and scenes (`display` feature, AGENT_TASK_dongle_display.md stages C and D): the face, host pixels, or a scene
 * program (a small bytecode VM) that the host uploads and can save into MRAM so it runs from power-up without a host. Same hooks and entry table as
 * engine.c; runs only in the Cpuapp's lcd_app thread. Nothing here touches the radio core: messages arrive through the mailbox (relay.c).
 *
 * Every POLL_CALLS lcd_app passes (~5 ms) it takes the mailbox's new messages; every lcd_app pass it writes at most one 16-byte MRAM unit of a pending
 * save; every FRAME_CALLS passes (~20 fps) it draws the current mode and publishes its telemetry.
 *
 * Messages (slot byte 0 = type; little-endian):
 *   0x01 FB_WRITE  off16 n8 data[n<=53]        host framebuffer (8 pages x 128 columns, byte = page * 128 + x, bit 0 = top row of the page)
 *   0x02 SHOW      mode8 keepalive16           mode 0 face, 1 host framebuffer, 2 scene; keepalive (frames, mode 1 only; 0 = none) -> back to the face
 *   0x03 FILL      byte8                        the host framebuffer
 *   0x04 SCENE_WRITE off16 n8 data[n<=53]      into the staging buffer (the running scene is not touched)
 *   0x05 SCENE_COMMIT len16 crc32              staging -> active if the CRC-32 matches and the program validates; then mode 2
 *   0x06 VARS      n8 (idx8 val32) * n (n<=10)  host variables 16..47
 *   0x07 CLOCK     seconds32                    local time in seconds (any epoch; time of day = seconds mod 86400)
 *   0x08 SAVE                                   the active scene into the MRAM store (the other slot), 16 bytes per lcd pass, header last
 *   0x09 MRAM_TEST                              one 16-byte write to the store's test unit, read back (telemetry byte 19)
 *   0x0A FORGET                                 both stored headers zeroed: power-up shows the face again
 *
 * Scene (staging / active buffers, at most SCENE_MAX bytes): code_len16, code[code_len], then assets (referred to by offset from the scene start).
 * Ops (all coordinates u8; drawing outside the screen is clipped; every jump is forward, so each op runs at most once per frame):
 *   00 END | 01 CLEAR v | 02 RECT x y w h mode | 03 LINE x0 y0 x1 y1 mode | 04 BLIT off16 x y mode | 05 ANIM off16 x y period16
 *   06 NUM var x y scale minw flags | 07 TEXT x y scale n chars[n] | 08 BAR var min16 max16 x y w h | 09 CLOCK x y scale fmt
 *   0A IF var op k32 skip16 | 0B SET var k32 | 0C ADD var k32 | 0D FACE | 0E JMP skip16
 *   RECT mode: bit 0 fill, bit 1 clear instead of set; LINE / BLIT mode: bit 0 clear instead of set; NUM flags: bit 0 x is the right edge, bit 1 clear;
 *   IF ops: 0 <, 1 <=, 2 ==, 3 !=, 4 >=, 5 > (signed): when false, skip16 bytes after the IF; CLOCK fmt: 0 HH:MM, 1 HH:MM:SS, 2 MM:SS.
 *   NUM / TEXT / CLOCK scale byte: bits 0..6 the scale, bit 7 the font (0 the small 3x5, 1 the dock's own 7 px proportional font, font57.h).
 *   Asset: w8 h8 then ((h + 7) / 8) * w bytes (byte = (row / 8) * w + column, bit = row % 8); ANIM asset: w8 h8 n8 then n frames.
 * Variables: 0 battery, 1 DPI, 2 polling Hz, 3 link quality, 4 lock lead us, 5 radio channel, 6 DPI stage (1..), 7 profile, 8 hour, 9 minute,
 *   10 second, 11 frame number, 12 status flag (status byte 2 bit 7, meaning unknown), 13 host active (a message in the last 2 s), 14 clock set,
 *   15 status present, 16..47 host / SET / ADD, 48 CE, 49 motion sync, 50 speed click, 51 status nibble, 52 DPI stages, 53 uptime s, 54 mouse connected,
 *   64..111 the mouse's settings (ko1_scene.CFG_VARS), pushed by a host feeder (the dongle cannot read them: that would be radio traffic to the mouse).
 * A scene is validated once at commit / load (every op inside the code, every asset inside the scene, every jump forward and inside, every var known):
 * the per-frame run trusts it. A scene that fails is not run (telemetry byte 5).
 *
 * MRAM store (the Cpuapp's own image area, behind this engine), from STORE: the two slots' 32-byte headers {magic, seq, len, crc32, 16 zero bytes} side by
 * side (A, then B), then their bodies of BODY_MAX (the scene, padded with 0xFF to 16 bytes). Headers first, so `ko1 install --scene` writes slot A and an
 * invalid header B without 64 KiB of padding in between. The header is written last, so a power cut mid-save leaves the other slot (the previous save) as the newest valid one. At power-up the
 * newest valid slot is loaded and run. A write is a plain store of a 16-byte unit (the mouse firmware's Zephyr mram driver does the same: memcpy + dmb),
 * cleaned and read back.
 *
 * Telemetry (mailbox line 1 bytes 8..31): [0..3] version 3 (2: scenes up to 12000 bytes, slots with their headers inline), [4] mode, [5] last scene error, [6..7] frames since the last message, [8..9] messages,
 * [10..11] unknown messages, [12..15] frames drawn, [16..17] active scene length, [18] store: bits 0-1 slot loaded / saved last (0 none, 1 A, 2 B),
 * bit 2 saving, bit 3 last save verified, bit 4 last save failed, [19] MRAM test (0 not run, 1 ok, 2 read back wrong), [20..23] active scene CRC-32.
 * RAM (the unused malloc arena, gate A2): HFB, HS, the 112 variables (448 B), the two scene buffers.
 */
#include <stdint.h>
#include "face.h"
#include "font35.h"
#include "font57.h"

#define SCREEN_OFF  (*(volatile uint8_t *)0x2F003D05)
#define FRAME_CALLS 50u
#define POLL_CALLS  5u
#define TICKS_PER_S 31250u

#define HFB         ((uint8_t *)0x2F010000)            /* 1 KiB host framebuffer */
#define HS          ((volatile uint32_t *)0x2F010400)  /* engine state, see HS_* */
#define VARS        ((volatile int32_t *)0x2F010480)   /* NVARS variables: 0..15 and 48..63 this engine's, 16..47 host, 64..111 cfg (host feeder) */
#define NVARS       112
#define STAGE       ((uint8_t *)0x2F020000)            /* staging scene buffer (64 KiB) */
#define ACTIVE      ((uint8_t *)0x2F030000)            /* active scene buffer (64 KiB) */
#define SCENE_MAX   65535u                             /* the scene format's 16-bit offsets and lengths */
enum { HS_MAGIC_W, HS_CALLS, HS_MODE, HS_KEEP, HS_IDLE, HS_MSGS, HS_UNKNOWN, HS_FRAMES, HS_ERR, HS_LEN, HS_CRC, HS_STORE, HS_TEST,
       HS_SAVE_POS, HS_SAVE_SLOT, HS_SAVE_SEQ, HS_SEC_BASE, HS_CLOCK_SET, HS_TICK_BASE, HS_TICK_BASE_HI, HS_SEQ,
       HS_ACT_SEEN, HS_ACT_LO, HS_ACT_HI, HS_ACT_WAKE, HS_ACT_OFFP };
#define HS_MAGIC    0x32534F48u                        /* "HOS2" */
#define VERSION     3u                             /* 3: 64 KiB scenes, the store with its headers first */

#define MB          0x2F0BFE00u
#define L0          ((volatile uint32_t *)MB)
#define L1          ((volatile uint32_t *)(MB + 0x20))
#define SLOT(i)     ((volatile uint8_t *)(MB + 0x40 + 64 * (i)))
#define NSLOT       7u
#define RAD_MAGIC   0x31444148u
#define APP_MAGIC   0x31505041u

#define STORE       0x0E048000u
#define BODY_MAX    0x10000u
#define HDR(s)      (STORE + 32u * ((s) - 1u))         /* slot 1 (A) / 2 (B): the two 32-byte headers side by side */
#define BODY(s)     (STORE + 64u + BODY_MAX * ((s) - 1u))
#define STORE_TEST  (STORE + 64u + 2u * BODY_MAX)      /* one 16-byte unit for MRAM_TEST */
#define STORE_MAGIC 0x314E4353u                        /* "SCN1" */

extern int32_t stock_k_sleep(uint32_t lo, uint32_t hi);
extern void stock_blit(uint32_t x, uint32_t y, const uint8_t *bm, uint32_t w, uint32_t h, uint32_t color);
extern void stock_dcache_invalidate(volatile void *p, uint32_t n);
extern void stock_dcache_clean(volatile void *p, uint32_t n);
extern uint64_t stock_uptime_ticks(void);
extern void stock_k_timer_start(volatile void *timer, uint64_t duration, uint64_t period);
extern void stock_display_on(void);

/* the dock screen's inactivity timeout (`ko1 install dongle --screen-timeout T --screen-timeout-mode inactivity`): the entry table's fourth word, the timeout in
   kernel ticks (0: off, the stock timer alone: T after boot, the last dock button press or the mouse leaving). On: the radio core counts the mouse's input reports
   with content (buttons held, wheel, motion: fw/motion/dongle_motion.c act_pub) into mailbox line 0 (word 5 ACT_MAGIC, word 6 the count, ~8 looks a second);
   each change restarts the stock sleep timer with T, and wakes the screen when the timer had put it to sleep (no input for the whole T). A screen put to sleep
   with the CE button stays dark until a dock button wakes it, as before. */
#define SLEEP_TIMER ((volatile void *)0x2F000F48)
#define ACT_MAGIC   0x31544341u
extern const uint32_t engine_entries[];
#define ACT_TICKS   (((const volatile uint32_t *)engine_entries)[3])

/* ---------------------------------------------------------------------------------------------- drawing */
static void dot(int x, int y, int on)
{
    if ((unsigned)x < 128 && (unsigned)y < 64) {
        uint8_t *b = &FB[(y >> 3) * 128 + x], m = (uint8_t)(1u << (y & 7));
        *b = on ? (uint8_t)(*b | m) : (uint8_t)(*b & ~m);
    }
}

static void box(int x, int y, int w, int h, int on)
{
    for (int yy = y; yy < y + h; yy++)
        for (int xx = x; xx < x + w; xx++)
            dot(xx, yy, on);
}

static void chr35(int c, int x, int y, int s, int on)
{
    if (c >= 'a' && c <= 'z')
        c -= 32;
    if (c < 0x20 || c > 0x5F)
        c = '?';
    const uint8_t *g = FONT35[c - 0x20];
    for (int col = 0; col < 3; col++)
        for (int r = 0; r < 5; r++)
            if (g[col] >> r & 1)
                box(x + col * s, y + r * s, s, s, on);
}

/* the stock font's glyph of c (a..y drawn as capitals, z as the stock "Hz" z, anything else outside 0x20..0x5F as '?'); *w = its width */
static const uint8_t *glyph57(int c, int *w)
{
    if (c == 'z') {
        *w = (int)sizeof FONT57_Z;
        return FONT57_Z;
    }
    if (c >= 'a' && c <= 'y')
        c -= 32;
    if (c < 0x20 || c > 0x5F)
        c = '?';
    *w = FONT57_W[c - 0x20];
    return FONT57[c - 0x20];
}

static int advance(int c, int s, int font)
{
    int w = 3;
    if (font)
        glyph57(c, &w);
    return (w + 1) * s;
}

/* one character in the small (3x5) or the stock (7 px, proportional) font; returns the advance (width + 1 px gap, times s) */
static int glyphf(int c, int x, int y, int s, int on, int font)
{
    if (!font) {
        chr35(c, x, y, s, on);
        return 4 * s;
    }
    int w;
    const uint8_t *g = glyph57(c, &w);
    for (int col = 0; col < w; col++)
        for (int r = 0; r < 7; r++)
            if (g[col] >> r & 1)
                box(x + col * s, y + r * s, s, s, on);
    return (w + 1) * s;
}

/* v with at least minw digits (zero padded), '-' first when negative; right-aligned at x when right; returns the x after it */
static int num(int32_t v, int x, int y, int s, int minw, int right, int on, int font)
{
    char d[12];
    int n = 0, neg = v < 0;
    uint32_t u = neg ? 0u - (uint32_t)v : (uint32_t)v;
    do {
        d[n++] = (char)('0' + u % 10);
        u /= 10;
    } while (u && n < 11);
    while (n < minw && n < 11)
        d[n++] = '0';
    int w = neg ? advance('-', s, font) : 0;
    for (int i = 0; i < n; i++)
        w += advance(d[i], s, font);
    w -= s;
    if (right)
        x -= w;
    if (neg)
        x += glyphf('-', x, y, s, on, font);
    while (n) {
        n--;
        x += glyphf(d[n], x, y, s, on, font);
    }
    return x;
}

static void line(int x0, int y0, int x1, int y1, int on)
{
    int dx = x1 > x0 ? x1 - x0 : x0 - x1, sx = x0 < x1 ? 1 : -1;
    int dy = y1 > y0 ? y0 - y1 : y1 - y0, sy = y0 < y1 ? 1 : -1, err = dx + dy;
    for (int k = 0; k < 512; k++) {
        dot(x0, y0, on);
        if (x0 == x1 && y0 == y1)
            break;
        int e2 = 2 * err;
        if (e2 >= dy) {
            err += dy;
            x0 += sx;
        }
        if (e2 <= dx) {
            err += dx;
            y0 += sy;
        }
    }
}

static void bitmap(const uint8_t *bm, int w, int h, int x, int y, int on)
{
    for (int r = 0; r < h; r++)
        for (int c = 0; c < w; c++)
            if (bm[(r >> 3) * w + c] >> (r & 7) & 1)
                dot(x + c, y + r, on);
}

/* ---------------------------------------------------------------------------------------------- variables */
static uint32_t polling_hz(uint32_t code)
{
    return code == 0 ? 0 : code <= 15 ? 1000 / code : (code >> 4) * 1000;
}

/* the clock: seconds = SEC_BASE + (now - TICK_BASE) / TICKS_PER_S. Re-based every frame (whole seconds move from the tick count into SEC_BASE), so the
 * tick difference stays far below 2^32 and only 32-bit division is needed */
static uint32_t clock_seconds(void)
{
    uint64_t base = (uint64_t)HS[HS_TICK_BASE_HI] << 32 | HS[HS_TICK_BASE], now = stock_uptime_ticks();
    uint32_t dt = (uint32_t)(now - base), s = dt / TICKS_PER_S;
    base += (uint64_t)s * TICKS_PER_S;
    HS[HS_TICK_BASE] = (uint32_t)base;
    HS[HS_TICK_BASE_HI] = (uint32_t)(base >> 32);
    HS[HS_SEC_BASE] += s;
    return HS[HS_SEC_BASE];
}

static void refresh_vars(uint32_t frame)
{
    volatile uint8_t *b = (volatile uint8_t *)0x2F0BFC00;   /* the radio core's status block; bytes 1..11 stay valid (the unpack clears only [0]) */
    stock_dcache_invalidate(b, 12);
    /* present only once the stock unpack has taken a real status since power-up: its state struct is .bss (zero at boot) and gets a DPI only
       from a tagged block. The block itself holds leftover RAM until the radio core's first write, which showed as random values after boot. */
    int present = DPI != 0;
    VARS[0] = present ? b[2] & 0x7F : 0;
    VARS[1] = present ? (b[3] << 8 | b[4]) : 0;
    VARS[2] = present ? (int32_t)polling_hz(b[5]) : 0;
    VARS[3] = present ? b[6] : 0;
    VARS[4] = present && b[8] == 0xC5 ? b[9] : 0;
    VARS[5] = present && b[8] == 0xC5 ? b[10] : 0;
    VARS[6] = present ? (b[1] & 7) + 1 : 0;
    VARS[7] = present ? (b[1] >> 6) + 1 : 0;
    uint32_t t = clock_seconds() % 86400u;
    VARS[8] = (int32_t)(t / 3600);
    VARS[9] = (int32_t)(t / 60 % 60);
    VARS[10] = (int32_t)(t % 60);
    VARS[11] = (int32_t)frame;
    VARS[12] = present ? b[2] >> 7 : 0;
    VARS[13] = HS[HS_IDLE] < 40;
    VARS[14] = HS[HS_CLOCK_SET] != 0;
    VARS[15] = present;
    VARS[48] = present ? b[7] & 1 : 0;                 /* CE */
    VARS[49] = present ? b[7] >> 1 & 1 : 0;            /* motion sync */
    VARS[50] = present ? b[7] >> 2 & 3 : 0;            /* speed click */
    VARS[51] = present ? b[7] >> 4 : 0;                /* the status byte's upper nibble */
    VARS[52] = present ? b[1] >> 3 & 7 : 0;            /* DPI stages */
    VARS[53] = (int32_t)((uint32_t)(stock_uptime_ticks() >> 1) / (TICKS_PER_S / 2));   /* seconds since power-up (32-bit: wraps after ~76 h) */
    VARS[54] = !*(volatile uint8_t *)0x2F000E92;       /* mouse connected: the stock no-mouse flag, cleared by the radio core's IPC 0x09 */
}

/* ---------------------------------------------------------------------------------------------- scene VM */
static uint32_t u16(const uint8_t *p) { return p[0] | (uint32_t)p[1] << 8; }
static int32_t i32(const uint8_t *p) { return (int32_t)(p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24); }

static const uint8_t OPLEN[15] = {1, 2, 6, 6, 6, 7, 7, 5, 10, 5, 9, 6, 6, 1, 3};    /* TEXT: 5 + n */

static int asset_ok(const uint8_t *s, uint32_t len, uint32_t off, uint32_t anim)
{
    if (off < 2 || off + 2 + anim > len)
        return 0;
    uint32_t w = s[off], h = s[off + 1], n = anim ? s[off + 2] : 1;
    return n > 0 && off + 2 + anim + n * ((h + 7) / 8) * w <= len;
}

/* 0 = ok, else an error code (1 bad length, 2 bad op, 3 op past the code, 4 bad asset, 5 bad jump, 6 bad variable) */
static uint32_t validate(const uint8_t *s, uint32_t len)
{
    if (len < 3 || len > SCENE_MAX)
        return 1;
    uint32_t end = 2 + u16(s), pc = 2;
    if (end > len)
        return 1;
    while (pc < end) {
        uint32_t op = s[pc];
        if (op > 0x0E)
            return 2;
        if (op == 0x00)
            break;
        if (op == 0x07 && pc + 5 > end)
            return 3;
        uint32_t n = op == 0x07 ? 5u + s[pc + 4] : OPLEN[op];
        if (pc + n > end)
            return 3;
        const uint8_t *a = s + pc + 1;
        if ((op == 0x04 && !asset_ok(s, len, u16(a), 0)) || (op == 0x05 && !asset_ok(s, len, u16(a), 1)))
            return 4;
        if ((op == 0x06 || op == 0x08 || op == 0x0A || op == 0x0B || op == 0x0C) && a[0] >= NVARS)
            return 6;
        if ((op == 0x0A && pc + n + u16(a + 6) > end) || (op == 0x0E && pc + n + u16(a) > end))
            return 5;
        pc += n;
    }
    return 0;
}

static void run_scene(const uint8_t *s, uint32_t frame)
{
    uint32_t pc = 2, end = 2 + u16(s);
    while (pc < end) {
        const uint8_t *a = s + pc + 1;
        uint32_t op = s[pc];
        if (op == 0x00)
            return;
        uint32_t n = op == 0x07 ? 5u + a[3] : OPLEN[op];
        switch (op) {
        case 0x01:
            for (int i = 0; i < 1024; i++)
                FB[i] = a[0] ? 0xFF : 0;
            break;
        case 0x02:
            if (a[4] & 1)
                box(a[0], a[1], a[2], a[3], !(a[4] & 2));
            else if (a[2] && a[3]) {
                box(a[0], a[1], a[2], 1, !(a[4] & 2));
                box(a[0], a[1] + a[3] - 1, a[2], 1, !(a[4] & 2));
                box(a[0], a[1], 1, a[3], !(a[4] & 2));
                box(a[0] + a[2] - 1, a[1], 1, a[3], !(a[4] & 2));
            }
            break;
        case 0x03:
            line(a[0], a[1], a[2], a[3], !(a[4] & 1));
            break;
        case 0x04: {
            const uint8_t *as = s + u16(a);
            bitmap(as + 2, as[0], as[1], a[2], a[3], !(a[4] & 1));
            break;
        }
        case 0x05: {
            const uint8_t *as = s + u16(a);
            uint32_t per = u16(a + 4), k = (frame / (per ? per : 1)) % as[2];
            bitmap(as + 3 + k * ((as[1] + 7u) / 8) * as[0], as[0], as[1], a[2], a[3], 1);
            break;
        }
        case 0x06:                                     /* scale byte: bits 0..6 the scale, bit 7 the stock font */
            num(VARS[a[0]], a[1], a[2], (a[3] & 0x7F) ? (a[3] & 0x7F) : 1, a[4], a[5] & 1, !(a[5] & 2), a[3] >> 7);
            break;
        case 0x07: {
            int sc = (a[2] & 0x7F) ? (a[2] & 0x7F) : 1, font = a[2] >> 7, x = a[0];
            for (uint32_t i = 0; i < a[3]; i++)
                x += glyphf(a[4 + i], x, a[1], sc, 1, font);
            break;
        }
        case 0x08: {
            int32_t lo = (int16_t)u16(a + 1), hi = (int16_t)u16(a + 3), v = VARS[a[0]];
            int x = a[5], y = a[6], w = a[7], h = a[8];
            if (w < 3 || h < 3)
                break;
            box(x, y, w, 1, 1);
            box(x, y + h - 1, w, 1, 1);
            box(x, y, 1, h, 1);
            box(x + w - 1, y, 1, h, 1);
            if (hi > lo) {
                if (v < lo)
                    v = lo;
                if (v > hi)
                    v = hi;
                box(x + 2, y + 2, (int)((v - lo) * (w - 4) / (hi - lo)), h - 4, 1);
            }
            break;
        }
        case 0x09: {
            int sc = (a[2] & 0x7F) ? (a[2] & 0x7F) : 1, font = a[2] >> 7, x = a[0];
            int32_t f[3] = {VARS[8], VARS[9], VARS[10]};
            int first = a[3] == 2 ? 1 : 0, last = a[3] == 0 ? 1 : 2;
            for (int i = first; i <= last; i++) {
                x = num(f[i], x, a[1], sc, 2, 0, 1, font);
                if (i < last)
                    x += glyphf(':', x, a[1], sc, 1, font);
            }
            break;
        }
        case 0x0A: {
            int32_t v = VARS[a[0]], k = i32(a + 2);
            int c = a[1] == 0 ? v < k : a[1] == 1 ? v <= k : a[1] == 2 ? v == k : a[1] == 3 ? v != k : a[1] == 4 ? v >= k : v > k;
            if (!c)
                pc += u16(a + 6);
            break;
        }
        case 0x0B:
            VARS[a[0]] = i32(a + 1);
            break;
        case 0x0C:
            VARS[a[0]] += i32(a + 1);
            break;
        case 0x0D:
            render_face(frame);
            break;
        case 0x0E:
            pc += u16(a);
            break;
        }
        pc += n;
    }
}

/* ---------------------------------------------------------------------------------------------- CRC-32, MRAM store */
/* CRC-32 (zlib's), a nibble at a time: a 64 KiB scene is a few hundred thousand instructions at commit / power-up, not millions */
static const uint32_t CRC_NIB[16] = {
    0x00000000u, 0x1DB71064u, 0x3B6E20C8u, 0x26D930ACu, 0x76DC4190u, 0x6B6B51F4u, 0x4DB26158u, 0x5005713Cu,
    0xEDB88320u, 0xF00F9344u, 0xD6D6A3E8u, 0xCB61B38Cu, 0x9B64C2B0u, 0x86D3D2D4u, 0xA00AE278u, 0xBDBDF21Cu};

static uint32_t crc32(const volatile uint8_t *p, uint32_t n)
{
    uint32_t c = 0xFFFFFFFFu;
    while (n--) {
        c ^= *p++;
        c = c >> 4 ^ CRC_NIB[c & 15];
        c = c >> 4 ^ CRC_NIB[c & 15];
    }
    return ~c;
}

static void mram_write16(uint32_t addr, const uint32_t w[4])
{
    volatile uint32_t *m = (volatile uint32_t *)addr;
    m[0] = w[0];
    m[1] = w[1];
    m[2] = w[2];
    m[3] = w[3];
    __asm__ volatile("dmb" ::: "memory");
    stock_dcache_clean(m, 16);
    stock_dcache_invalidate(m, 16);
}

/* seq + 1 if slot (1 A, 2 B) holds a valid scene, else 0 */
static uint32_t slot_valid(uint32_t slot)
{
    const volatile uint32_t *h = (const volatile uint32_t *)HDR(slot);
    stock_dcache_invalidate((volatile void *)HDR(slot), 32);
    if (h[0] != STORE_MAGIC || h[2] < 3 || h[2] > SCENE_MAX)
        return 0;
    stock_dcache_invalidate((volatile void *)BODY(slot), h[2]);
    if (crc32((const volatile uint8_t *)BODY(slot), h[2]) != h[3])
        return 0;
    return h[1] + 1;
}

static void activate(const volatile uint8_t *src, uint32_t len, uint32_t crc)
{
    for (uint32_t i = 0; i < len; i++)
        ACTIVE[i] = src[i];
    HS[HS_LEN] = len;
    HS[HS_CRC] = crc;
    HS[HS_MODE] = 2;
}

static void load_store(void)
{
    uint32_t a = slot_valid(1), b = slot_valid(2);
    if (!a && !b)
        return;
    uint32_t slot = (a && (!b || (int32_t)(a - b) > 0)) ? 1u : 2u;
    const volatile uint32_t *h = (const volatile uint32_t *)HDR(slot);
    uint32_t len = h[2], crc = h[3], seq = h[1];
    for (uint32_t i = 0; i < len; i++)
        STAGE[i] = ((const volatile uint8_t *)BODY(slot))[i];
    if (validate(STAGE, len) == 0) {
        activate(STAGE, len, crc);
        HS[HS_SEQ] = seq;
        HS[HS_STORE] = slot;
    }
}

/* one 16-byte unit of a pending save per call: the scene units first, then the header's second unit, then its first (magic last) */
static void save_step(void)
{
    uint32_t pos = HS[HS_SAVE_POS], len = HS[HS_LEN], slot = HS[HS_SAVE_SLOT];
    uint32_t units = (len + 15) / 16, w[4];
    if (pos < units) {
        for (int k = 0; k < 4; k++) {
            uint32_t v = 0;
            for (int j = 0; j < 4; j++) {
                uint32_t i = pos * 16 + (uint32_t)k * 4 + (uint32_t)j;
                v |= (uint32_t)(i < len ? ACTIVE[i] : 0xFF) << (8 * j);
            }
            w[k] = v;
        }
        mram_write16(BODY(slot) + pos * 16, w);
    } else if (pos == units) {
        w[0] = w[1] = w[2] = w[3] = 0;
        mram_write16(HDR(slot) + 16, w);
    } else {
        w[0] = STORE_MAGIC;
        w[1] = HS[HS_SAVE_SEQ];
        w[2] = len;
        w[3] = HS[HS_CRC];
        mram_write16(HDR(slot), w);
        uint32_t ok = slot_valid(slot) == HS[HS_SAVE_SEQ] + 1;
        for (uint32_t i = 0; ok && i < len; i++)
            ok = ((const volatile uint8_t *)BODY(slot))[i] == ACTIVE[i];
        HS[HS_STORE] = slot | (ok ? 8u : 16u);
        if (ok)
            HS[HS_SEQ] = HS[HS_SAVE_SEQ];
        return;
    }
    HS[HS_SAVE_POS] = pos + 1;
}

static void forget(void)
{
    uint32_t z[4] = {0, 0, 0, 0};
    mram_write16(HDR(1), z);
    mram_write16(HDR(2), z);
    HS[HS_STORE] &= ~3u;
}

static void mram_test(void)
{
    uint32_t w[4] = {0x54534554u, HS[HS_FRAMES], ~HS[HS_FRAMES], 0x5A5AA5A5u};
    mram_write16(STORE_TEST, w);
    const volatile uint32_t *m = (const volatile uint32_t *)STORE_TEST;
    HS[HS_TEST] = (m[0] == w[0] && m[1] == w[1] && m[2] == w[2] && m[3] == w[3]) ? 1 : 2;
}

/* ---------------------------------------------------------------------------------------------- messages */
static void handle(volatile uint8_t *s)
{
    uint8_t m[57];
    for (int i = 0; i < 57; i++)
        m[i] = s[i];
    switch (m[0]) {
    case 0x01:
    case 0x04: {
        uint32_t off = u16(m + 1), n = m[3], lim = m[0] == 0x01 ? 1024u : SCENE_MAX;
        uint8_t *dst = m[0] == 0x01 ? HFB : STAGE;
        if (n <= 53 && off + n <= lim)
            for (uint32_t i = 0; i < n; i++)
                dst[off + i] = m[4 + i];
        break;
    }
    case 0x02:
        if (m[1] == 2 && !HS[HS_LEN])
            break;                                     /* no scene: stay */
        HS[HS_MODE] = m[1] <= 2 ? m[1] : 0;
        HS[HS_KEEP] = u16(m + 2);
        break;
    case 0x03:
        for (int i = 0; i < 1024; i++)
            HFB[i] = m[1];
        break;
    case 0x05: {
        uint32_t len = u16(m + 1), err = len > SCENE_MAX ? 1 : crc32(STAGE, len) != (uint32_t)i32(m + 3) ? 7 : validate(STAGE, len);
        if (!err && (HS[HS_STORE] & 4))
            err = 8;                                   /* not while a save reads the active buffer */
        HS[HS_ERR] = err;
        if (!err)
            activate(STAGE, len, (uint32_t)i32(m + 3));
        break;
    }
    case 0x06:
        for (uint32_t i = 0; i < m[1] && i < 10; i++)
            if ((m[2 + 5 * i] >= 16 && m[2 + 5 * i] < 48) || (m[2 + 5 * i] >= 64 && m[2 + 5 * i] < NVARS))    /* host and cfg variables */
                VARS[m[2 + 5 * i]] = i32(m + 3 + 5 * i);
        break;
    case 0x07: {
        uint64_t t = stock_uptime_ticks();
        HS[HS_TICK_BASE] = (uint32_t)t;
        HS[HS_TICK_BASE_HI] = (uint32_t)(t >> 32);
        HS[HS_SEC_BASE] = (uint32_t)i32(m + 1);
        HS[HS_CLOCK_SET] = 1;
        break;
    }
    case 0x08:
        if (HS[HS_LEN] && !(HS[HS_STORE] & 4)) {
            HS[HS_SAVE_SLOT] = (HS[HS_STORE] & 3) == 1 ? 2 : 1;
            HS[HS_SAVE_SEQ] = HS[HS_SEQ] + 1;
            HS[HS_SAVE_POS] = 0;
            HS[HS_STORE] = (HS[HS_STORE] & 3) | 4;
        }
        break;
    case 0x09:
        mram_test();
        break;
    case 0x0A:
        if (!(HS[HS_STORE] & 4))
            forget();
        break;
    default:
        HS[HS_UNKNOWN]++;
        return;
    }
    HS[HS_MSGS]++;
    HS[HS_IDLE] = 0;
}

static void publish(uint32_t tail)
{
    L1[1] = tail;
    L1[2] = VERSION;
    L1[3] = HS[HS_MODE] | (HS[HS_ERR] & 0xFF) << 8 | (HS[HS_IDLE] > 0xFFFF ? 0xFFFFu : HS[HS_IDLE]) << 16;
    L1[4] = (HS[HS_MSGS] & 0xFFFF) | HS[HS_UNKNOWN] << 16;
    L1[5] = HS[HS_FRAMES];
    L1[6] = (HS[HS_LEN] & 0xFFFF) | (HS[HS_STORE] & 0xFF) << 16 | (HS[HS_TEST] & 0xFF) << 24;
    L1[7] = HS[HS_CRC];
    L1[0] = APP_MAGIC;
    stock_dcache_clean(L1, 32);
}

static void poll(void)
{
    stock_dcache_invalidate(L0, 32);
    if (L0[0] != RAD_MAGIC)
        return;
    uint32_t head = L0[1], tail = L1[1];
    if (L1[0] != APP_MAGIC || head - tail > NSLOT)
        tail = head;                                   /* first look, or out of step (a radio-core restart): start from what is there now, and say so */
    else if (tail == head)
        return;
    while (tail != head) {
        volatile uint8_t *s = SLOT(tail % NSLOT);
        stock_dcache_invalidate(s, 64);
        handle(s);
        tail++;
    }
    publish(tail);
}

static void act_check(void)
{
    uint32_t t = ACT_TICKS;
    if (!t)
        return;
    uint64_t now = stock_uptime_ticks(), last = (uint64_t)HS[HS_ACT_HI] << 32 | HS[HS_ACT_LO];
    uint32_t off = SCREEN_OFF;
    if (off && !HS[HS_ACT_OFFP])                       /* it just went dark: the timer (no input for T; 2 s slack: the count is looked at ~8 times a second), or the CE button */
        HS[HS_ACT_WAKE] = now - last + 2u * TICKS_PER_S >= t;
    HS[HS_ACT_OFFP] = off;
    stock_dcache_invalidate(L0, 32);
    if (L0[5] != ACT_MAGIC || L0[6] == HS[HS_ACT_SEEN])
        return;
    HS[HS_ACT_SEEN] = L0[6];
    HS[HS_ACT_LO] = (uint32_t)now;
    HS[HS_ACT_HI] = (uint32_t)(now >> 32);
    if (off) {
        if (!HS[HS_ACT_WAKE])
            return;
        stock_display_on();
        SCREEN_OFF = 0;
        HS[HS_ACT_WAKE] = 0;
        HS[HS_ACT_OFFP] = 0;
    }
    stock_k_timer_start(SLEEP_TIMER, t, 0);
}

static void start(void)
{
    for (int i = 1; i < 32; i++)
        HS[i] = 0;
    for (int i = 0; i < NVARS; i++)
        VARS[i] = 0;
    HS[HS_MAGIC_W] = HS_MAGIC;
    load_store();
}

static void draw(uint32_t frame)
{
    if (HS[HS_MODE] == 1) {
        for (int i = 0; i < 1024; i++)
            FB[i] = HFB[i];
    } else if (HS[HS_MODE] == 2) {
        for (int i = 0; i < 1024; i++)
            FB[i] = 0;
        refresh_vars(frame);
        run_scene(ACTIVE, frame);
    } else
        render_face(frame);
    stock_blit(0, 0, FB, 0, 0, 0);
    HS[HS_FRAMES]++;
}

int32_t engine_idle(uint32_t lo, uint32_t hi)
{
    if (HS[HS_MAGIC_W] != HS_MAGIC)
        start();
    uint32_t n = HS[HS_CALLS] + 1;
    HS[HS_CALLS] = n;
    if (HS[HS_STORE] & 4)
        save_step();
    if (n % POLL_CALLS == 0)
        poll();
    if (n % FRAME_CALLS == 0) {
        uint32_t frame = n / FRAME_CALLS;
        clock_seconds();                               /* keep the clock's tick base fresh even while the screen is off */
        act_check();
        if (L1[0] == APP_MAGIC)
            publish(L1[1]);
        HS[HS_IDLE]++;
        if (HS[HS_MODE] == 1 && HS[HS_KEEP] && HS[HS_IDLE] > HS[HS_KEEP])
            HS[HS_MODE] = 0;                           /* keepalive ran out: back to the face */
        if (!SCREEN_OFF)
            draw(frame);
    }
    return stock_k_sleep(lo, hi);
}

void engine_redraw(uint32_t mode, uint32_t a, uint32_t b, uint32_t c)
{
    (void)mode; (void)a; (void)b; (void)c;
}

/* lcd_app's setup (0x0E03BE5C, once per boot, right after the OLED init) draws the stock CRDRAKO logo with a direct redraw (0x0E03BF16); that call comes
   here instead: a fresh start (the saved scene loaded) and its first frame at once, so the logo never shows */
void engine_boot(uint32_t mode, uint32_t a, uint32_t b, uint32_t c)
{
    (void)mode; (void)a; (void)b; (void)c;
    start();
    draw(0);
}

__attribute__((section(".entries"), used)) const uint32_t engine_entries[4] = {(uint32_t)engine_idle, (uint32_t)engine_redraw, (uint32_t)engine_boot,
                                                                              0};   /* [3]: ACT_TICKS, written by out/display_patch.py */
