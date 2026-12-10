/* trace.h -- the mouse's hot-path timestamp trace (plan/27): TR(id, arg) records TIMER022's count with an event id into a RAM ring, one shot, at TR_BASE (armed by
   GET 0x96 'T', fw/mouse/trace.c; read back the same way, work/mouse_trace.py). TIMER022 runs through sleep (the core's cycle counter does not).
   Off (MOD_TRACE undefined): nothing. Not recording, a point costs a load, a compare and a branch; recording, a call of ~15 instructions with interrupts off. */
#ifndef TRACE_H
#define TRACE_H
#include "m33.h"
#ifdef MOD_TRACE
#define TR_TIMER 0x5302A000u                               /* TIMER022: free in the selections traced (crashlog's hang catcher uses it) */
#define TR_N 1024                                          /* events: {count, id | arg << 8} */
#ifndef TR_BASE
#define TR_BASE 0x2302A000u                                /* above everything stock uses (its RAM ends at 0x230239A8, + what RAM moves by): high, so RAM may move */
#endif
#define tr_state (*(volatile u32 *)(uintptr_t)TR_BASE)    /* TR_ON recording, TR_FULL full, anything else off (the RAM is not cleared at start-up) */
#define tr_head  (*(volatile u32 *)(uintptr_t)(TR_BASE + 4))
#define tr_ring  ((volatile u32 *)(uintptr_t)(TR_BASE + 16))
#define TR_ON   0x54520001u
#define TR_FULL 0x54520002u
#define TR_WAIT 0x54520003u                                /* recording into a ring that wraps until an onset (fw/motion/onset.c) stops it half a ring later */
#define TR_SAMP 0x54520004u                                /* the sampler (TR_SAMPLER builds, fw/motion/trace_rec.c): no events, one 16-byte record per TR_SW reads in the ring */
#define tr_stop  (*(volatile u32 *)(uintptr_t)(TR_BASE + 8))      /* TR_WAIT: the head at which it stops, 0 not triggered */
#define tr_last  (*(volatile u32 *)(uintptr_t)(TR_BASE + 12))     /* TR_WAIT: the last MOTION edge's time */
#define TR_GAP 96000u                                      /* the trigger: an edge after 3 ms (TIMER022 ticks at 32 MHz) without one */
#if TR_SAMPLER
#define TR_REC(s) (((s) | 2u) == TR_WAIT || (s) == TR_SAMP) /* recording: TR_ON, TR_WAIT or the sampler */
#else
#define TR_REC(s) (((s) | 2u) == TR_WAIT)                  /* recording: TR_ON or TR_WAIT */
#endif
enum { TR_READ = 1, TR_BURST, TR_SPIEND, TR_DECODE, TR_MCB_IN, TR_MCB_OUT, TR_QPUT, TR_QGET, TR_SLOT, TR_FRAME, TR_RADIO, TR_PLOCK, TR_CAL, TR_PLWHY, TR_PLPH, TR_PLP, TR_PLFB, TR_PLCC, TR_ONSET, TR_ONWHY, TR_CNT, TR_USOF, TR_PULSE, TR_GRID, TR_TX, TR_STEP, TR_IRQIN, TR_IRQOUT };   /* TR_IRQIN / TR_IRQOUT (plan/56 irqscope v2, fw/mouse/irqscope.c): an interrupt's handler entered / left, arg its exception number (IRQ + 16) */   /* TR_STEP (plan/39): a point inside the read's path, arg 1 paw_tick entry, 2 spi_burst entry, 3 its chip select down, 5 its TX buffer filled, 6 its SPI pointers set, 4 its SPI started */   /* TR_TX: a frame sent (plan/38): kind << 16 (1 connect, 2 resend, 3 empty (link not up), 4 keep-alive, 5 new) | the channel << 8 | its type byte; TR_GRID: a grid correction (plan/38): 0x100 | us the dongle's 0xAA shift, the PLL's 0xAB step (s8), 0x200 the period put back; TR_USOF: a USB SOF, arg its microframe number (DSTS.SOFFN; plan/37); TR_PULSE: a synthetic pulse read, arg its number */   /* TR_CNT: a read's |dx| + |dy| (saturated at 255), right after TR_DECODE */
#ifndef ON_WRAP
#define ON_WRAP 0                                          /* (src/mouse_build.py: 1 when vector 105 is ours, fw/motion/onset.c: the onset probe) */
#endif
#ifndef TR_SAMPLER
#define TR_SAMPLER 0                                       /* (src/mouse_build.py: 1 in the mouse's trace builds) */
#endif
#if TR_SAMPLER
/* the sampler: per TR_SW reads one record in the ring (two of its 8-byte slots), from the same trace points as the events (our C and stock's wrapped
   functions alike): the motion entries' queue wait (q_put of queue 2 -> its q_get), read -> q_put, the read's phase after the slot boundary, the counts */
#define TR_SW 64
struct tr_srec { u16 per_range, puts, wait_mean, wait_max, r2p_mean, ph_mean, counts, t_ms; };   /* (times in 1/4 us; per_range: 0x8000 | the window's longest read
                                                              interval minus its shortest (the reads all TR_SW apart: a phase lock's correction is a read period off); t_ms: its end) */
struct tr_sacc { u32 t_read, t_slot, fifo[4]; u8 fn, fh, have_r, have_s; u32 reads, puts, gets, w_sum, w_max, r2p_sum, ph_sum, ph_n, counts, iv_min, iv_max; };
#define tr_sacc_p ((volatile struct tr_sacc *)(uintptr_t)(TR_BASE + 16 + 8 * TR_N))   /* (behind the ring) */
#endif
void tr_rec(u32 id, u32 arg);                              /* (fw/motion/trace_rec.c, in the RAM code: one copy, so the points stay small) */
u32 tr_now(void);                                          /* TIMER022's count (a capture, interrupts off) */
extern u32 tr_mask;                                        /* (the mouse: ids not recorded, bit per id; set at arm) */
extern u8 tr_after;                                        /* (the mouse: the onset trigger's events after it, in eighths of the ring; 0 = half) */
extern u8 tr_trig;
extern u32 tr_rrun, tr_tlast;                               /* (the stall trigger's state, fw/motion/trace_rec.c) */                                         /* (the mouse: 1 = the wrap mode waits for a resend (TR_TX kind 2), not for an onset; set at arm) */
extern u32 tr_r6;                                         /* (the SPI-end-late trigger: the last read's time, fw/motion/trace_rec.c) */
extern u32 tr_rlast, tr_rdt;                               /* (the mouse: the late-read trigger's last read time and normal interval, fw/motion/trace_rec.c) */
#ifdef MOD_BOOTREC                                         /* (plan/32: while the boot recorder runs and the trace does not, the point goes to it, fw/mouse/bootrec.c) */
#include "bootrec.h"
#define TR(id, arg) do { u32 s_ = tr_state; if (TR_REC(s_)) tr_rec((id), (arg)); else if (br_live) br_tr((id), (arg)); } while (0)
#else
#define TR(id, arg) do { if (TR_REC(tr_state)) tr_rec((id), (arg)); } while (0)
#endif
#define TRX(id, expr) TR((id), (expr))                     /* (the argument is only evaluated while recording) */
#else
#define TR(id, arg) ((void)0)
#define TRX(id, expr) ((void)0)
#endif
#endif
