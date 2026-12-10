/* store.c -- plan/54: our settings kept across restarts and power cycles. One engine for the mouse and the receiver (each its own MRAM region,
   ST_BASE), also built natively for the power-cut fuzz test (tests/test_store.py, ST_HOST).

   API
     st_load()                 once, after start-up (not before USB: CLAUDE.md): the RAM table from MRAM
     st_get(key, buf, n)       -> the value's length (copied, at most n), or -1: from RAM, any context
     st_set(key, buf, len)     1..ST_VMAX bytes -> 0, or -1 (no room in the table, bad length): RAM at once, queued for MRAM; never waits
     st_del(key)               -> 0 / -1: gone at once, a delete record queued
     st_work()                 the writer's step: at most one MRAM word written (16 bytes), -> 1 more to do, 0 idle. Called by a thread of
                               the lowest priority (it never needs an interrupt off while writing MRAM)
   Invariants (plan/53 R1)
     * the RAM table holds every key's current value; `dirty` = not yet in MRAM as its newest record (st_set / st_del set it, the writer
       clears it under the lock when it takes the value, so a set during a write leaves it set and the key is written again)
     * the active area's records, read in order, give every key's last value written whole; nothing is overwritten in place
   MRAM layout: two areas of ST_AREA bytes from ST_BASE, 16-byte words (one MRAM word each).
     area header (its first word): "KST1", generation u32, crc32 of the 8 bytes before, 0xFFFFFFFF
     record: word 0 [0] 0xA5, [1..2] key, [3] len (0 = deleted), [4..7] seq, [8..11] crc32 (bytes 0..7 and the whole value), [12..15] value
             0..3; then words of 16 value bytes. Its other words are written first and word 0 last: a record is whole or it is not there.
     The scan of an area stops at the first word that does not start a valid record: the write position. Appending writes over whatever
     is there (MRAM needs no erase), so a record cut short by power loss is simply written over.
     Compaction (the active area full): the other area erased (its header first), every live key's record copied into it, its header
     (generation + 1) written last; then the old area erased, its header first (a half-erased area is never valid). */
#ifdef ST_HOST
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
#else
#include "../motion/m33.h"
#endif

#ifndef ST_AREA
#define ST_AREA 4096u
#endif
#ifndef ST_KEYS
#define ST_KEYS 48u
#endif
#define ST_VMAX 32u
#define ST_WORDS (ST_AREA / 16u)
#define ST_MAGIC 0x3154534Bu                               /* "KST1" */

/* ---- the platform: the region, one MRAM word written, the lock */
#ifdef ST_HOST
u8 *st_region;                                             /* (the test's model of MRAM: 2 * ST_AREA bytes) */
int (*st_hook)(u32 off, const u8 *w);                      /* (the test: 0 = written, 1 = the power is gone: not written, and nothing after) */
static int st_dead;
static u32 rd32(u32 off) { u32 v; memcpy(&v, st_region + off, 4); return v; }
static const u8 *rdp(u32 off) { return st_region + off; }
static int wr16(u32 off, const u32 *w)
{
    if (st_dead || (st_hook && st_hook(off, (const u8 *)w))) { st_dead = 1; return -1; }
    memcpy(st_region + off, w, 16);
    return 0;
}
static u32 lock(void) { return 0; }
static void unlock(u32 k) { (void)k; }
#else
#ifndef ST_BASE
#error "ST_BASE: the store's MRAM region (two areas of ST_AREA bytes)"
#endif
static u32 rd32(u32 off) { return R32(ST_BASE + off); }
static const u8 *rdp(u32 off) { return (const u8 *)(uintptr_t)(ST_BASE + off); }
static int wr16(u32 off, const u32 *w)
{
    for (u32 k = 0; k < 4; k++)
        R32(ST_BASE + off + 4 * k) = w[k];
    __asm__ volatile("dsb sy" ::: "memory");
    return 0;
}
static u32 lock(void) { u32 pm; __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory"); return pm; }
static void unlock(u32 pm) { __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory"); }
#endif

static u32 crc32(u32 c, const u8 *p, u32 n)
{
    c = ~c;
    for (u32 k = 0; k < n; k++) {
        c ^= p[k];
        for (u32 b = 0; b < 8; b++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return ~c;
}

/* ---- the RAM table */
typedef struct { u16 key; u8 len; u8 state; u8 v[ST_VMAX]; } ent;   /* state: 0 free, 1 present, 2 deleted (a record still to write) */
static ent st_t[ST_KEYS];
static u8 st_dirty[ST_KEYS];
static struct {
    u32 loaded, act, gen, wpos, seq;                       /* the active area (0 / 1), its generation, the next record's offset in it, the next seq */
    u32 phase, step, cur, n, retry;                        /* the writer: phase, its step, the entry being written, its words, retries */
    u32 rec[3 * 4];                                        /* the record being written (up to 3 words) */
    u32 errors, skipped, compactions, writes;              /* stats */
    u32 foreign;                                           /* 1: no valid store header and the region not erased: something else's data. Nothing is
                                                              written (the values work from RAM until a restart); stats report it */
} S;
enum { PH_IDLE, PH_REC, PH_ERASE_DST, PH_COPY, PH_HDR, PH_ERASE_OLD, PH_FORMAT };

static int find(u16 key)
{
    for (u32 i = 0; i < ST_KEYS; i++)
        if (st_t[i].state && st_t[i].key == key)
            return (int)i;
    return -1;
}

static u32 rec_words(u32 len) { return len <= 4 ? 1u : 1u + (len - 4 + 15) / 16; }

static void build(u32 *w, u16 key, u32 len, const u8 *v, u32 seq)   /* the record's words (w[0..3] the header word) */
{
    u8 *b = (u8 *)w;
    u32 n = rec_words(len);
    for (u32 k = 0; k < 16 * n; k++) b[k] = 0xFF;
    b[0] = 0xA5; b[1] = (u8)key; b[2] = (u8)(key >> 8); b[3] = (u8)len;
    b[4] = (u8)seq; b[5] = (u8)(seq >> 8); b[6] = (u8)(seq >> 16); b[7] = (u8)(seq >> 24);
    for (u32 k = 0; k < len; k++)
        b[k < 4 ? 12 + k : 16 + (k - 4)] = v[k];
    u8 tmp[8 + ST_VMAX];
    for (u32 k = 0; k < 8; k++) tmp[k] = b[k];
    for (u32 k = 0; k < len; k++) tmp[8 + k] = v[k];
    u32 c = crc32(0, tmp, 8 + len);
    b[8] = (u8)c; b[9] = (u8)(c >> 8); b[10] = (u8)(c >> 16); b[11] = (u8)(c >> 24);
}

/* a record at `off` of an area: its words, or 0 (not a valid record) */
static u32 parse(u32 off, u32 end, u16 *key, u32 *len, u8 *v, u32 *seq)
{
    const u8 *b = rdp(off);
    if (b[0] != 0xA5 || b[3] > ST_VMAX)
        return 0;
    u32 l = b[3], n = rec_words(l);
    if (off + 16 * n > end)
        return 0;
    u8 tmp[8 + ST_VMAX];
    for (u32 k = 0; k < 8; k++) tmp[k] = b[k];
    for (u32 k = 0; k < l; k++) tmp[8 + k] = b[k < 4 ? 12 + k : 16 + (k - 4)];
    u32 c = (u32)b[8] | (u32)b[9] << 8 | (u32)b[10] << 16 | (u32)b[11] << 24;
    if (crc32(0, tmp, 8 + l) != c)
        return 0;
    *key = (u16)(b[1] | b[2] << 8); *len = l; *seq = (u32)b[4] | (u32)b[5] << 8 | (u32)b[6] << 16 | (u32)b[7] << 24;
    for (u32 k = 0; k < l; k++) v[k] = tmp[8 + k];
    return n;
}

static int hdr_ok(u32 area, u32 *gen)
{
    u32 o = area * ST_AREA;
    if (rd32(o) != ST_MAGIC)
        return 0;
    u8 h[8];
    for (u32 k = 0; k < 8; k++) h[k] = rdp(o)[k];
    if (crc32(0, h, 8) != rd32(o + 8))
        return 0;
    *gen = rd32(o + 4);
    return 1;
}

void st_load(void)
{
    u32 g0 = 0, g1 = 0, v0 = hdr_ok(0, &g0), v1 = hdr_ok(1, &g1);
    for (u32 i = 0; i < ST_KEYS; i++) { st_t[i].state = 0; st_dirty[i] = 0; }
    S.errors = S.skipped = S.compactions = S.writes = 0;
    S.retry = 0;
    S.phase = PH_IDLE; S.step = 0; S.seq = 1;
    if (!v0 && !v1) {                                      /* nothing valid: the writer formats area 0 (nothing written here), but only an erased region */
        S.act = 0; S.gen = 0; S.wpos = 16; S.phase = PH_FORMAT; S.foreign = 0;
        for (u32 o = 0; o < 2 * ST_AREA; o += 4)
            if (rd32(o) != 0xFFFFFFFFu) { S.foreign = 1; S.phase = PH_IDLE; break; }
        S.loaded = 1;
        return;
    }
    S.foreign = 0;
    S.act = (v0 && (!v1 || g0 > g1)) ? 0 : 1;
    S.gen = S.act ? g1 : g0;
    u32 base = S.act * ST_AREA, end = base + ST_AREA, off = base + 16;
    while (off < end) {
        u16 key; u32 len, seq; u8 v[ST_VMAX];
        u32 n = parse(off, end, &key, &len, v, &seq);
        if (!n) {                                          /* (the write position: appends go here, over whatever is left) */
            if (rd32(off) != 0xFFFFFFFFu || rd32(off + 4) != 0xFFFFFFFFu) S.skipped++;   /* (a record cut short, or something else: written over) */
            break;
        }
        if (seq >= S.seq) S.seq = seq + 1;
        int i = find(key);
        if (len == 0) {
            if (i >= 0) st_t[i].state = 0;
        } else {
            if (i < 0)
                for (u32 j = 0; j < ST_KEYS; j++) if (!st_t[j].state) { i = (int)j; break; }
            if (i >= 0) {
                st_t[i].key = key; st_t[i].len = (u8)len; st_t[i].state = 1;
                for (u32 k = 0; k < len; k++) st_t[i].v[k] = v[k];
            } else {
                S.errors++;                                /* (more keys in MRAM than the table holds: counted) */
            }
        }
        off += 16 * n;
    }
    S.wpos = off - base;
    S.loaded = 1;
}

int st_get(u16 key, void *buf, u32 n)
{
    u32 k = lock();
    int i = find(key), r = -1;
    if (i >= 0 && st_t[i].state == 1) {
        r = st_t[i].len;
        for (u32 j = 0; j < (u32)r && j < n; j++) ((u8 *)buf)[j] = st_t[i].v[j];
    }
    unlock(k);
    return r;
}

int st_set(u16 key, const void *buf, u32 len)
{
    if (!len || len > ST_VMAX)
        return -1;
    u32 k = lock();
    int i = find(key);
    if (i >= 0 && st_t[i].state == 1 && st_t[i].len == len) {
        u32 same = 1;
        for (u32 j = 0; j < len; j++) if (st_t[i].v[j] != ((const u8 *)buf)[j]) same = 0;
        if (same) { unlock(k); return 0; }                 /* (unchanged: nothing to write) */
    }
    if (i < 0)
        for (u32 j = 0; j < ST_KEYS; j++) if (!st_t[j].state) { i = (int)j; break; }
    if (i < 0) { unlock(k); return -1; }
    st_t[i].key = key; st_t[i].len = (u8)len; st_t[i].state = 1;
    for (u32 j = 0; j < len; j++) st_t[i].v[j] = ((const u8 *)buf)[j];
    st_dirty[i] = 1;
    unlock(k);
    return 0;
}

int st_del(u16 key)
{
    u32 k = lock();
    int i = find(key);
    if (i < 0 || st_t[i].state != 1) { unlock(k); return -1; }
    st_t[i].state = 2;                                     /* (gone for st_get; the delete record still to write, then the entry is free) */
    st_dirty[i] = 1;
    unlock(k);
    return 0;
}

/* ---- the writer */
static int put(u32 off, const u32 *w)                      /* one word written and read back (retried twice) -> 0, or -1 (the power is gone) */
{
    for (;;) {
        if (wr16(off, w))
            return -1;
        S.writes++;
        u32 ok = 1;
        for (u32 k = 0; k < 4; k++) if (rd32(off + 4 * k) != w[k]) ok = 0;
        if (ok) { S.retry = 0; return 0; }
        if (++S.retry > 2) { S.errors++; S.retry = 0; return 0; }   /* (counted; the RAM value stays as set) */
    }
}
static const u32 ERASED[4] = {0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu};

static void hdr_words(u32 *w, u32 gen)
{
    w[0] = ST_MAGIC; w[1] = gen;
    u8 h[8]; for (u32 k = 0; k < 4; k++) { h[k] = (u8)(ST_MAGIC >> 8 * k); h[4 + k] = (u8)(gen >> 8 * k); }
    w[2] = crc32(0, h, 8); w[3] = 0xFFFFFFFFu;
}

static int next_dirty(void)
{
    for (u32 i = 0; i < ST_KEYS; i++)
        if (st_dirty[i]) return (int)i;
    return -1;
}

static int take(int i)                                     /* the entry's newest value into S.rec (under the lock), its dirty flag cleared -> 0, or -1 (gone meanwhile) */
{
    u32 k = lock();
    if (!st_dirty[i]) { unlock(k); return -1; }
    st_dirty[i] = 0;
    u32 len = st_t[i].state == 1 ? st_t[i].len : 0;
    build(S.rec, st_t[i].key, len, st_t[i].v, S.seq++);
    if (st_t[i].state == 2) st_t[i].state = 0;             /* (deleted: the record carries it now) */
    unlock(k);
    S.cur = (u32)i; S.n = rec_words(len);
    return 0;
}

int st_work(void)
{
    if (!S.loaded || S.foreign)
        return 0;
    u32 dst = (S.act ^ 1) * ST_AREA, src = S.act * ST_AREA;
    switch (S.phase) {
    case PH_FORMAT: {                                      /* (first use: area 0 erased from its header on, then its header) */
        if (S.step < ST_WORDS) {
            if (put(S.step * 16, ERASED)) return 1;
            S.step++;
            return 1;
        }
        u32 w[4]; hdr_words(w, 1);
        if (put(0, w)) return 1;
        S.gen = 1; S.act = 0; S.wpos = 16; S.phase = PH_IDLE; S.step = 0;
        return 1;
    }
    case PH_IDLE: {
        int i = next_dirty();
        if (i < 0) return 0;
        if (S.wpos + 16 * rec_words(ST_VMAX) > ST_AREA) { S.phase = PH_ERASE_DST; S.step = 0; return 1; }   /* (the largest record: the value may grow
                                                              before it is taken) */
        if (take(i)) return 1;
        S.phase = PH_REC; S.step = 1;
        return 1;
    }
    case PH_REC: {                                         /* words 1..n-1 first, word 0 (the header) last */
        u32 base = src + S.wpos;
        if (S.step < S.n) {
            if (put(base + 16 * S.step, S.rec + 4 * S.step)) return 1;
            S.step++;
            return 1;
        }
        if (put(base, S.rec)) return 1;
        S.wpos += 16 * S.n; S.phase = PH_IDLE; S.step = 0;
        return 1;
    }
    case PH_ERASE_DST:                                     /* the other area erased, its header word first */
        if (S.step < ST_WORDS) {
            if (put(dst + S.step * 16, ERASED)) return 1;
            S.step++;
            return 1;
        }
        S.phase = PH_COPY; S.step = 0; S.cur = 0; S.wpos = 16;   /* (S.wpos: now the position in the other area) */
        return 1;
    case PH_COPY: {                                        /* every present key's value, one word at a time (its words, then its header word) */
        if (S.step == 0)                                   /* (between records: the next present key; deleted ones are not copied, their delete
                                                              record stays queued and is appended to the new area) */
            while (S.cur < ST_KEYS && st_t[S.cur].state != 1)
                S.cur++;
        if (S.cur >= ST_KEYS) { S.phase = PH_HDR; return 1; }
        if (S.step == 0) {
            u32 k = lock();
            st_dirty[S.cur] = 0;                           /* (its newest value goes into the copy: a set after this marks it again) */
            build(S.rec, st_t[S.cur].key, st_t[S.cur].len, st_t[S.cur].v, S.seq++);
            S.n = rec_words(st_t[S.cur].len);
            unlock(k);
            S.step = 1;
        }
        u32 base = dst + S.wpos;
        if (S.step < S.n) {
            if (put(base + 16 * S.step, S.rec + 4 * S.step)) return 1;
            S.step++;
            return 1;
        }
        if (put(base, S.rec)) return 1;
        S.wpos += 16 * S.n; S.step = 0; S.cur++;
        return 1;
    }
    case PH_HDR: {                                         /* the switch: the other area's header, generation + 1 */
        u32 w[4]; hdr_words(w, S.gen + 1);
        if (put(dst, w)) return 1;
        S.gen++; S.act ^= 1; S.compactions++;
        S.phase = PH_ERASE_OLD; S.step = 0;
        return 1;
    }
    case PH_ERASE_OLD:                                     /* the old area erased, its header first */
        if (S.step < ST_WORDS) {
            if (put(dst + S.step * 16, ERASED)) return 1;   /* (after the switch `dst` is the old area) */
            S.step++;
            return 1;
        }
        S.phase = PH_IDLE; S.step = 0;
        return 1;
    }
    return 0;
}

int st_busy(void)                                          /* 1: something still to write (a dirty key, or a compaction / erase under way) */
{
    if (!S.loaded || S.foreign)
        return 0;
    if (S.phase != PH_IDLE)
        return 1;
    for (u32 i = 0; i < ST_KEYS; i++)
        if (st_dirty[i]) return 1;
    return 0;
}

/* stats for the host: [0] errors, [1] invalid records skipped, [2] compactions, [3] words written, [4] the active area, [5] its generation,
   [6] the write position, [7] keys present, [8] keys waiting for MRAM, [9] the region holds something else's data (nothing written),
   [10] loaded */
void st_stats(u32 *o)
{
    u32 present = 0, waiting = 0;
    for (u32 i = 0; i < ST_KEYS; i++) { present += st_t[i].state == 1; waiting += st_dirty[i]; }
    o[0] = S.errors; o[1] = S.skipped; o[2] = S.compactions; o[3] = S.writes; o[4] = S.act; o[5] = S.gen; o[6] = S.wpos; o[7] = present; o[8] = waiting;
    o[9] = S.foreign; o[10] = S.loaded;
}

#ifdef ST_HOST
void st_reset_ram(void)                                    /* (the test: a power cycle: RAM gone, MRAM kept) */
{
    memset(&S, 0, sizeof S);
    memset(st_t, 0, sizeof st_t);
    memset(st_dirty, 0, sizeof st_dirty);
    st_dead = 0;
}
#endif
