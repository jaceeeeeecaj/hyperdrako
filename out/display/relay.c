/* Dock display host relay on the dongle's radio core (Cpurad). AGENT_TASK_dongle_display.md stage C; out/display_patch.py builds it in.
 *
 * Runs ONLY in the protocol thread (0x0E0B2D94, preemptible priority 10): the group-6 call at 0x0E0B2E2A goes to `shim`, which takes cmds 0x70 / 0x71
 * and passes every other command on to the previous group-6 handler with all registers as on entry. Nothing here runs in an interrupt, masks interrupts,
 * takes a lock, waits, or sends an IPC message: a request is copied into the mailbox and the screen core polls it.
 *
 * Request (the 64-byte buffer at REQ, as the thread copied it): [4] group 6, [5] cmd, [6..62] message (57 bytes), [63] tag.
 *   0x70 PUT     the message goes into the next free slot (when the screen core's engine is there and a slot is free).
 *   0x71 STATUS  nothing is written.
 * Reply, in place (the thread answers 0xA1 because [0] stays 0xA0): [6] 0x51, [7] result (0 ok, 1 full, 2 no engine on the screen core, 3 the
 * request's tag is missing: a shortened request), [8] tag, [9..12] head, [13..16] tail, [17] slots, [18..28] the mouse status bytes 1..11 (as the dock
 * received them), [29..52] the screen engine's 24 telemetry bytes.
 *
 * Mailbox, 0x2F0BFE00..0x2F0BFFFF (the rad->app icbmsg blocks 20..31: same region and direction as the vendor's status block at 0x2F0BFC00):
 *   line 0  (this core writes) [0] RAD_MAGIC, [1] head (messages written), [2] dropped (PUT while full)
 *   line 1  (the screen core writes) [0] APP_MAGIC, [1] tail (messages consumed), [2..7] telemetry
 *   0x40 + 64 * i, i < 7: slots; a slot holds the 57 message bytes.
 * Position independent: stock functions are called through constant pointers, nothing refers to this blob's own address.
 */
#include <stdint.h>

#define REQ        ((volatile uint8_t *)0x23006D08)
#define MB         0x2F0BFE00u
#define L0         ((volatile uint32_t *)MB)
#define L1         ((volatile uint32_t *)(MB + 0x20))
#define SLOT(i)    ((volatile uint8_t *)(MB + 0x40 + 64 * (i)))
#define NSLOT      7u
#define STATUS     ((volatile uint8_t *)0x2F0BFC00)
#define RAD_MAGIC  0x31444148u                         /* "HAD1" */
#define APP_MAGIC  0x31505041u                         /* "APP1" */
#define MSG_LEN    57

typedef void (*cache_fn)(volatile void *addr, uint32_t len);
#define CACHE_CLEAN ((cache_fn)0x0E0B87DDu)            /* the call the stock status write uses (via 0x0E0C63BC) */
#define CACHE_INVAL ((cache_fn)0x0E0B87EDu)

static void put32(int at, uint32_t v)
{
    for (int i = 0; i < 4; i++)
        REQ[at + i] = (uint8_t)(v >> (8 * i));
}

int relay(void)
{
    uint8_t cmd = REQ[5];
    if (cmd != 0x70 && cmd != 0x71)
        return 0;
    uint8_t tag = REQ[63], result = 0;

    CACHE_INVAL(L1, 32);
    int engine = L1[0] == APP_MAGIC;
    if (L0[0] != RAD_MAGIC) {
        L0[1] = 0;
        L0[2] = 0;
        L0[0] = RAD_MAGIC;
        CACHE_CLEAN(L0, 32);
    }
    uint32_t head = L0[1], tail = L1[1];

    if (tag == 0)
        result = 3;
    else if (cmd == 0x70) {
        if (!engine)
            result = 2;
        else if (head - tail >= NSLOT) {
            result = 1;
            L0[2]++;
            CACHE_CLEAN(L0, 32);
        } else {
            volatile uint8_t *s = SLOT(head % NSLOT);
            for (int i = 0; i < MSG_LEN; i++)
                s[i] = REQ[6 + i];
            CACHE_CLEAN(s, 64);
            __asm__ volatile("dsb" ::: "memory");      /* the slot is out before head says so */
            L0[1] = ++head;
            CACHE_CLEAN(L0, 32);
        }
    }

    REQ[6] = 0x51;
    REQ[7] = result;
    REQ[8] = tag;
    put32(9, head);
    put32(13, tail);
    REQ[17] = NSLOT;
    for (int i = 0; i < 11; i++)
        REQ[18 + i] = STATUS[1 + i];
    for (int i = 0; i < 24; i++)
        REQ[29 + i] = engine ? ((volatile uint8_t *)L1)[8 + i] : 0;
    return 1;
}

/* shim: the group-6 entry. relay() returns 1 when it answered; otherwise the previous handler runs as if called directly (its `b.w` is patched in at
 * build time over `relay_far`). */
__asm__(
    "  .section .text.shim, \"ax\", %progbits\n"
    "  .global shim\n"
    "  .thumb_func\n"
    "shim:\n"
    "  push {r0, r1, r2, r3, r4, lr}\n"
    "  bl relay\n"
    "  cmp r0, #0\n"
    "  pop {r0, r1, r2, r3, r4, lr}\n"
    "  bne 1f\n"
    "  .global relay_far\n"
    "relay_far:\n"
    "  b.w relay_far\n"
    "1:\n"
    "  bx lr\n");

extern void shim(void);
extern void relay_far(void);
__attribute__((section(".entries"), used)) void *const relay_entries[2] = {(void *)shim, (void *)relay_far};
