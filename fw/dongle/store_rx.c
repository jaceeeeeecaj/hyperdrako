/* store_rx.c -- plan/54: the store (fw/common/store.c) on the receiver's radio core. In every source build.

   Region: the last 8 KB of partition 14 (0x0E159000 + 0xA4000: 0x0E1FB000..0x0E1FCFFF), two areas of 4 KB. Stock's code addresses
   partition 14 from its start (data it downloads, H: dock images); the store takes its far end, and writes nothing unless the region is
   erased or already a store (store.c: `foreign`).
   The writer: the "Keep CPU alive" thread (priority 14, the lowest but idle; its loop is `wait_us(10)` forever, 0x0E0B42BE) calls st_idle in
   place of that wait: one MRAM word written per pass when there is work, else the wait as before. Every interrupt and every other thread
   preempts it. Its first pass loads the store (reads only) and hands the values to their owners.

   Group 6 cmd 0x7A: [6] op
     0 stats                  -> [8..51] the 11 stats words (store.c st_stats)
     1 get     [7..8] key     -> [8] length (0xFF none), [9..] the value
     2 set     [7..8] key, [9] length 1..32, [10..] the value   -> [8] 0 ok / 0xFF refused
     3 del     [7..8] key     -> [8] 0 / 0xFF
     4 list    [7] from       -> [8] count (up to 8), [9..] key u16 + length per entry, [57] next index (0xFF the end)
     5 busy                   -> [8] 1 while anything is still to be written (the host polls it to flush; the writer runs in the keep-alive
                                 thread only, never in this one: st_work is not re-entrant)
   reply [6] 'S' (0x53), [7] the op. Keys the firmware owns (store_keys.h) go through their owner's command instead (`ko1 cfg pll`), so
   the owner applies them; set / del here are for the host's own keys and for tests. */
#include "dongle.h"
#define ST_BASE 0x0E1FB000u
#define ST_AREA 4096u
#define ST_KEYS 32u
#include "../common/store.c"
#include "../common/store_keys.h"

void pl_store_apply(void);                                 /* (fw/dongle/pll.c: its keys to the lock) */
static u8 st_started;
static volatile u8 st_up;                                  /* (1 once loaded and handed over: commands wait for it) */

__attribute__((used)) void st_idle(u32 us)                 /* the keep-alive thread's wait, replaced */
{
    if (!st_started) {
        st_started = 1;
        st_load();
#ifdef MOD_PLL
        pl_store_apply();
#endif
        st_up = 1;
    }
    if (st_work())
        return;
    EXT(0x0E0C2692, void (*)(u32))(us);                    /* (stock's wait: the thread as it was) */
}

int st_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x7A)
        return 0;
    u32 op = q[6], key = q[7] | (u32)q[8] << 8, from = q[7];
    q[6] = 0x53; q[7] = (u8)op;
    if (!st_up) { q[8] = 0xFE; return 1; }                 /* (not loaded yet: the receiver just started) */
    if (op == 0) {
        u32 o[11];
        st_stats(o);
        for (u32 k = 0; k < 11; k++) { q[8 + 4 * k] = (u8)o[k]; q[9 + 4 * k] = (u8)(o[k] >> 8); q[10 + 4 * k] = (u8)(o[k] >> 16); q[11 + 4 * k] = (u8)(o[k] >> 24); }
    } else if (op == 1) {
        u8 v[ST_VMAX];
        int n = st_get((u16)key, v, ST_VMAX);
        q[8] = n < 0 ? 0xFF : (u8)n;
        for (int k = 0; k < n; k++) q[9 + k] = v[k];
    } else if (op == 2) {
        u32 n = q[9];
        u8 v[ST_VMAX];
        for (u32 k = 0; k < n && k < ST_VMAX; k++) v[k] = q[10 + k];
        q[8] = st_set((u16)key, v, n) ? 0xFF : 0;
    } else if (op == 3) {
        q[8] = st_del((u16)key) ? 0xFF : 0;
    } else if (op == 4) {
        u32 i = from, c = 0;
        for (; i < ST_KEYS && c < 8; i++)
            if (st_t[i].state == 1) { q[9 + 3 * c] = (u8)st_t[i].key; q[10 + 3 * c] = (u8)(st_t[i].key >> 8); q[11 + 3 * c] = st_t[i].len; c++; }
        q[8] = (u8)c; q[57] = i < ST_KEYS ? (u8)i : 0xFF;
    } else if (op == 5) {                                  /* (busy?: the writer runs in one thread only, the keep-alive one: the host polls this) */
        q[8] = (u8)st_busy();
    } else {
        q[8] = 0xEE;
    }
    return 1;
}
