/* ota.c -- plan/47: the mouse updated over the air (or the cable) without a new bootloader. Module `ota` (KO1_MOUSE_OTA=1 / ko1 --ota).

   The transport is the settings channel the receiver already relays (group 1, GET 0x96, [7] 'O'): the host's 64-byte request goes to the
   receiver, the receiver hands it to the mouse in 5-byte ACK payloads, the mouse's long-message thread gathers it into the settings buffer and
   the protocol thread runs it (fw/mouse/settings_cmd.c). The same request works on the cable. Nothing changes on the receiver.

   The image is staged in the vendor bootloader's second slot (SEC, 0x0E106000, the slot `ko1 fw flash` fills with the same image as the
   running one, plan/47 phase 1): the running application (PRI, 0x0E067000) is not touched until the staged image has been checked whole.
   Then a copier that runs from RAM, interrupts off, copies SEC -> PRI and resets the radio core. A transfer cut anywhere leaves the running
   application as it was; a copy cut (power lost) leaves a broken application with a complete SEC: the boot selector's bootloader (wheel +
   both side buttons at power-up) and a cable flash, or SWD (`bl yes`), bring it back.

   Requests ([3] request length, [6] 1, [7] 'O', [8] op), replies ([3] 16, [6] 'O', [7] status (0 ok), [8] op, [9..] by op):
     0 STATUS   -> [9] state (0 idle, 1 begun, 2 verified), [10..13] size, [14..17] the expected CRC, [18] protocol version
     1 BEGIN    [9..12] size (a multiple of 32, <= the slot), [13..16] the CRC-32 (zlib's) of the padded image   (status 1: bad size)
     2 DATA     [9..12] offset (a multiple of 32, < size), [13..44] 32 bytes; request length 40. Written to SEC + offset when they differ,
                read back.  -> [9..12] the offset, [13] 1 written / 0 already equal   (status 1: not begun, 2: bad offset, 3: read back wrong)
     3 CRC      [9] slot (0 SEC, 1 PRI), [10..13] offset, [14..17] length (inside the slot)  -> [9..12] the CRC-32  (status 2: outside)
     4 VERIFY   SEC[0..size) against the CRC and the vector table (stack in the core's RAM, reset vector inside PRI)
                -> [9..12] the CRC found   (status 1: not begun, 4: CRC wrong, 5: vectors wrong); state 2 when it passes; any DATA undoes it
     5 INSTALL  [9..12] the expected CRC again: state 2, the CRC checked once more, then the copy and the reset. No reply when it goes
                (status 1: not verified, 4: CRC wrong, 5: vectors wrong, 6: the CRC given is not the one begun)
   Only on request, in the protocol thread: nothing of it runs at start-up or on the hot path. */
#include "../motion/m33.h"
#include "../motion/ota_bulk.h"

#define PRI      0x0E067000u
#define SEC      0x0E106000u
#define SLOT     0x9F000u                                   /* the vendor bootloader's partitions 6 / 7 (its table at 0x0E060A00, plan/47) */
#define RAM_LO   0x23000000u
#define RAM_HI   0x23080000u
#define WDT      0x53013000u                                /* WDT010, the radio core's watchdog: reloaded by the copier, its NMI off before the reset */
#define OTA_VER  1

static u32 ota_size, ota_crc, ota_state;
static u32 ota_ram[40];                                     /* the copier's code, put here when it runs (SRAM: XN under Zephyr's MPU; the MPU is off then) */

static u32 crc32(u32 c, u32 a, u32 n)                       /* zlib's CRC-32, bit by bit (no table: no data in our C), over memory */
{
    c = ~c;
    for (u32 k = 0; k < n; k++) {
        c ^= R8(a + k);
        for (u32 b = 0; b < 8; b++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return ~c;
}

static u32 get32(volatile u8 *p) { return p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
static void put32(volatile u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }

static int vectors_ok(u32 base)
{
    u32 sp = R32(base), rv = R32(base + 4);
    return sp > RAM_LO && sp <= RAM_HI && (sp & 7u) == 0 && (rv & 1u) && (rv & ~1u) >= PRI + 0x40u && (rv & ~1u) < PRI + SLOT;
}

/* The copier: r0 = destination, r1 = source, r2 = bytes (a multiple of 16, > 0). 16 bytes at a time, the watchdog's reload requests every
   1 KB, then SYSRESETREQ. Position independent (its constants in its own literal pool): copied to RAM as a whole and run there. */
extern const u8 ota_cp[], ota_cp_end[];
__asm__(
    "  .section .text.mod.ota_cp,\"ax\",%progbits\n"
    "  .balign 4\n"
    "  .global ota_cp\n"
    "  .global ota_cp_end\n"
    "  .thumb\n"
    "  .syntax unified\n"
    "  .type ota_cp, %object\n"                             /* (not %function: a Thumb function's address carries bit 0, and it is copied as bytes) */
    "ota_cp:\n"
    "  cpsid i\n"
    "  movs r12, #0\n"
    "1:ldmia r1!, {r3, r4, r5, r6}\n"
    "  stmia r0!, {r3, r4, r5, r6}\n"
    "  dsb sy\n"
    "  adds r12, r12, #1\n"
    "  tst r12, #63\n"
    "  bne 3f\n"
    "  ldr r3, 8f\n"                                       /* WDT RR[0..7] = the reload value: a disabled one ignores it */
    "  ldr r4, 9f\n"
    "  movs r5, #8\n"
    "2:str r4, [r3], #4\n"
    "  subs r5, r5, #1\n"
    "  bne 2b\n"
    "3:subs r2, r2, #16\n"
    "  bhi 1b\n"
    "  dsb sy\n"
    "  ldr r3, 7f\n"
    "  ldr r4, 6f\n"
    "  str r4, [r3]\n"                                     /* AIRCR = VECTKEY | SYSRESETREQ */
    "  dsb sy\n"
    "4:b 4b\n"
    "  .balign 4\n"
    "6:.word 0x05FA0004\n"
    "7:.word 0xE000ED0C\n"
    "8:.word 0x53013600\n"
    "9:.word 0x6E524635\n"
    "ota_cp_end:\n"
    "  .size ota_cp, ota_cp_end - ota_cp\n"
    "  .text\n");

static __attribute__((noreturn)) void install(u32 n)
{
    const u8 *src = (const u8 *)((u32)(uintptr_t)ota_cp & ~1u);
    u32 len = ((u32)(uintptr_t)ota_cp_end & ~1u) - (u32)(uintptr_t)src;
    __asm__ volatile("cpsid i" ::: "memory");
    ota_state = 0;                                          /* (a request resent after the reset finds nothing to install) */
    R32(WDT + 0x328) = 1;                                   /* the watchdog's NMI off (fw/mouse/fault.c's FL_PRE_RESET) */
    R32(0xE000ED94u) = 0;                                   /* MPU off: the default map runs code from SRAM */
    __asm__ volatile("dsb sy\n isb" ::: "memory");
    for (u32 k = 0; k < len; k++)
        ((volatile u8 *)ota_ram)[k] = src[k];
    __asm__ volatile("dsb sy\n isb" ::: "memory");
    void (*cp)(u32, u32, u32) = (void (*)(u32, u32, u32))((u32)(uintptr_t)ota_ram | 1u);
    cp(PRI, SEC, n);
    for (;;)
        ;
}

static u32 write32(u32 off, volatile u8 *src)               /* 32 bytes at SEC + off (two MRAM words): 0 equal already, 1 written, 3 read back wrong */
{
    u32 a = SEC + off, w[8], same = 1;
    for (u32 k = 0; k < 8; k++) {
        w[k] = get32(src + 4 * k);
        if (R32(a + 4 * k) != w[k]) same = 0;
    }
    if (same)
        return 0;
    for (u32 k = 0; k < 8; k++)
        R32(a + 4 * k) = w[k];
    __asm__ volatile("dsb sy\n isb" ::: "memory");
    for (u32 k = 0; k < 8; k++)
        if (R32(a + 4 * k) != w[k]) return 3;
    return 1;
}

/* ---- bulk mode (plan/47 step 2, fw/motion/ota_bulk.h): op 9 arms it (the link runs on: the reply goes out); the receiver's first bulk packet
   heard in the link's receive window, or 60 ms without one, and the radio is ours:
   the receiver's packets are done in the radio interrupt (the 48 bytes written into SEC there: MRAM takes ~30..200 us for them, nothing else
   runs on the link now), each answered. The slot timer keeps ticking with its DPPI to the radio cut: its interrupt only clears its events,
   keeps the idle counter at 0 and gives up after BK_GIVEUP us without a packet (a reset: the link as before). The install resets too. */
#define BK_ARM_US  60000u
#define BK_GIVEUP  15000000u
volatile u8 bk_on;                                          /* 0 off, 2 arming (the link still runs), 1 bulk (fw/motion/mouse_motion.c: slot_timer, radio_irq) */
static u8 bk_rx[64] __attribute__((aligned(4))), bk_ack[12] __attribute__((aligned(4)));
static u32 bk_seq, bk_tx, bk_t0, bk_ch, bk_inst;

static __attribute__((noreturn)) void bk_reset(void)
{
    __asm__ volatile("cpsid i" ::: "memory");
    R32(WDT + 0x328) = 1;
    __asm__ volatile("dsb sy" ::: "memory");
    R32(0xE000ED0Cu) = 0x05FA0004u;
    __asm__ volatile("dsb sy" ::: "memory");
    for (;;)
        ;
}

static u32 write_lines(u32 a, const volatile u8 *src, u32 n)   /* n bytes (a multiple of 16) at a: only the 16-byte MRAM words that differ; 3: read back wrong */
{
    u32 r = 0;
    for (u32 l = 0; l < n; l += 16) {
        u32 w[4], same = 1;
        for (u32 k = 0; k < 4; k++) {
            w[k] = get32((volatile u8 *)(src + l + 4 * k));
            if (R32(a + l + 4 * k) != w[k]) same = 0;
        }
        if (same)
            continue;
        for (u32 k = 0; k < 4; k++)
            R32(a + l + 4 * k) = w[k];
        __asm__ volatile("dsb sy" ::: "memory");
        for (u32 k = 0; k < 4; k++)
            if (R32(a + l + 4 * k) != w[k]) r = 3;
    }
    return r;
}

static void bk_rx_start(void)
{
    BK_RAD(0xED0) = (u32)(uintptr_t)bk_rx;
    bk_tx = 0;
    BK_RAD(0x004) = 1;                                      /* RXEN (READY -> START by the short) */
}

static void bk_enter(void)
{
    bk_radio_take(bk_ch);
    bk_seq = 0x100;
    bk_inst = 0;
    bk_t0 = R32(BK_GRTC);
    bk_on = 1;
    R32(0x53028000u) = 1;                                   /* the slot timer runs (START): the give-up clock */
    bk_rx_start();
}

static void bk_do(void)
{
    volatile u8 *b = bk_rx;
    u32 type = b[1], n = b[0], st = 0, info = 0;
    switch (type) {
    case BK_BEGIN: {
        u32 sz = get32(b + 3), c = get32(b + 7);
        if (n < 10 || !sz || sz > SLOT || (sz & 15u)) { st = 1; break; }
        ota_size = sz; ota_crc = c; ota_state = 1;
        break;
    }
    case BK_DATA: {
        u32 off = b[3] | (u32)b[4] << 8 | (u32)b[5] << 16;
        info = off;
        if (n < 6 + BK_CHUNK - 1) { st = 0xE1; break; }
        if (!ota_state) { st = 1; break; }
        if ((off & 15u) || off >= ota_size || off + BK_CHUNK > SLOT) { st = 2; break; }
        ota_state = 1;
        st = write_lines(SEC + off, b + 6, BK_CHUNK);
        break;
    }
    case BK_VERIFY: case BK_INSTALL: {
        if (type == BK_INSTALL && (n < 6 || get32(b + 3) != ota_crc)) { st = 6; break; }
        if (!ota_state || (type == BK_INSTALL && ota_state != 2)) { st = 1; break; }
        u32 c = crc32(0, SEC, ota_size);
        info = c;
        if (c != ota_crc) { st = 4; ota_state = 1; break; }
        if (!vectors_ok(SEC)) { st = 5; ota_state = 1; break; }
        ota_state = 2;
        if (type == BK_INSTALL) { st = 0x80; bk_inst = 1; }  /* (the ACK goes out first, then the copy: bk_radio) */
        break;
    }
    case BK_PING:
        break;
    default:
        st = 0xEE;
    }
    bk_ack[0] = 8; bk_ack[1] = BK_ACK; bk_ack[2] = b[2]; bk_ack[3] = (u8)st; bk_ack[4] = (u8)ota_state;
    put32(bk_ack + 5, info);
}

__attribute__((used)) void bk_radio(void)                 /* the radio interrupt in bulk mode */
{
    if (!BK_RAD(0x220))
        return;
    BK_RAD(0x220) = 0;                                      /* EVENTS_DISABLED */
    if (bk_tx) {                                            /* our ACK is out */
        if (bk_inst)
            install(ota_size);
        bk_rx_start();
        return;
    }
    volatile u8 *b = bk_rx;
    if (BK_RAD(0xE0C) == 1 && b[0] >= 2 && b[0] <= 63 && (b[1] & 0xF0u) == 0xB0u && b[1] != BK_ACK) {
        u32 t0 = R32(BK_GRTC);
        bk_t0 = t0;
        R16(0x2300A940) = 0;                                /* the idle counter */
        if (b[2] != bk_seq) {                               /* (the seq of the one before: its ACK again, not done twice) */
            bk_seq = b[2];
            bk_do();
        }
        while ((u32)(R32(BK_GRTC) - t0) < 30u) { }          /* the receiver is back in RX by then (its own ramp ~40 us from the same end) */
        BK_RAD(0xED0) = (u32)(uintptr_t)bk_ack;
        bk_tx = 1;
        BK_RAD(0x000) = 1;                                  /* TXEN */
        return;
    }
    bk_rx_start();
}

__attribute__((used)) int bk_peek(void)                    /* the radio interrupt while armed (the link still runs): the receiver's first bulk packet heard in the link's
                                                              receive window (its first byte 0xB0..0xB6: an ACK's is its sequence bits, 0..3) -> bulk mode now; 1: taken */
{
    if (!BK_RAD(0x21C))                                     /* (PHYEND: the link's own first test) */
        return 0;
    volatile u8 *b = (volatile u8 *)0x2300B354;             /* the link's receive buffer */
    if (BK_RAD(0xE0C) != 1 || b[0] < 2 || b[0] > 63 || (b[1] & 0xF0u) != 0xB0u || b[1] == BK_ACK)
        return 0;
    bk_enter();                                             /* (the receiver sends it again after its time-out: answered then) */
    return 1;
}

__attribute__((used)) int bk_slot(void)                    /* the slot timer's interrupt while bk_on: 1 = handled (the link's code skipped) */
{
    if (bk_on == 2) {                                       /* armed: bulk mode at the receiver's first packet (bk_peek), before the link would time out (the
                                                              receiver has switched: it answers no frame now), or after BK_ARM_US */
        if ((u32)(R32(BK_GRTC) - bk_t0) >= BK_ARM_US || (R8(0x2300B20F) && R16(0x2300A958) + 2u >= R16(0x2300A956)))
            bk_enter();
        return bk_on == 1;
    }
    volatile u32 *t = (volatile u32 *)0x53028000u;
    for (u32 o = 0x140; o <= 0x158; o += 4)
        t[o / 4] = 0;                                       /* EVENTS_COMPARE[0..6] */
    R16(0x2300A940) = 0;
    if ((u32)(R32(BK_GRTC) - bk_t0) > BK_GIVEUP)
        bk_reset();
    return 1;
}

void ota_cmd(volatile u8 *p)
{
    u32 op = p[8], st = 0;
    R16(0x2300A940) = 0;                                    /* the idle counter, as motion resets it: a transfer keeps the radio link awake */
    p[6] = 0x4F;                                            /* (each op reads its request bytes before it writes its reply over them) */
    switch (op) {
    case 0:
        p[9] = (u8)ota_state; put32(p + 10, ota_size); put32(p + 14, ota_crc); p[18] = OTA_VER;
        break;
    case 1: {
        u32 n = get32(p + 9), c = get32(p + 13);
        if (!n || n > SLOT || (n & 31u)) { st = 1; break; }
        ota_size = n; ota_crc = c; ota_state = 1;
        break;
    }
    case 2: {
        u32 off = get32(p + 9);
        if (!ota_state) { st = 1; break; }
        if ((off & 31u) || off >= ota_size) { st = 2; break; }
        u32 r = write32(off, p + 13);
        ota_state = 1;
        if (r == 3) { st = 3; break; }
        put32(p + 9, off); p[13] = (u8)r;
        break;
    }
    case 3: {
        u32 slot = p[9] ? PRI : SEC, off = get32(p + 10), n = get32(p + 14);
        if (off > SLOT || n > SLOT - off) { st = 2; break; }
        put32(p + 9, crc32(0, slot + off, n));
        break;
    }
    case 4: case 5: {
        if (op == 5 && get32(p + 9) != ota_crc) { st = 6; break; }
        if (!ota_state || (op == 5 && ota_state != 2)) { st = 1; break; }
        u32 c = crc32(0, SEC, ota_size);
        put32(p + 9, c);
        if (c != ota_crc) { st = 4; ota_state = 1; break; }
        if (!vectors_ok(SEC)) { st = 5; ota_state = 1; break; }
        ota_state = 2;
        if (op == 5)
            install(ota_size);
        break;
    }
    case 8: {                                               /* timing (plan/47 bulk mode): [9..10] bytes (16..4096, a multiple of 16) of a pattern into SEC + 0x98000
                                                              (inside the slot, past any image) -> [9..12] GRTC us for the stores + DSB, [13..16] for a read-back */
        u32 n = p[9] | (u32)p[10] << 8, a = SEC + 0x98000u;
        if (n < 16 || n > 4096 || (n & 15u)) { st = 2; break; }
        volatile u32 *g = (volatile u32 *)0x5F99C770u;
        u32 t0 = *g;
        for (u32 k = 0; k < n; k += 4)
            R32(a + k) = 0xA5000000u ^ k ^ t0;
        __asm__ volatile("dsb sy" ::: "memory");
        u32 t1 = *g, bad = 0;
        for (u32 k = 0; k < n; k += 4)
            bad |= R32(a + k) ^ (0xA5000000u ^ k ^ t0);
        u32 t2 = *g;
        put32(p + 9, t1 - t0); put32(p + 13, t2 - t1); p[17] = bad != 0;
        break;
    }
    case 9: {                                               /* bulk mode (plan/47 step 2): [9] the channel (FREQUENCY, 2400 + n MHz) -> armed: the radio is bulk mode's
                                                              ~60 ms after this reply; the receiver must start its half (group 6 cmd 0x7F op 1) on the same channel */
        u32 ch = p[9];
        if (ch > 100) { st = 2; break; }
        bk_ch = ch;
        bk_t0 = R32(BK_GRTC);
        bk_on = 2;
        break;
    }
    default:
        st = 0xEE;
    }
    p[7] = (u8)st;
    p[8] = (u8)op;
}
