/* onset.c -- the MOTION pin's channel and its handler (fw/motion/onset.h; plan/29). In the RAM code (fw/motion/), like the read path it feeds.

   on_gpiote: vector 105 (GPIOTE130), wrapped in front of stock's handler (0x0E078C58): our channel's event is cleared before stock's handler looks,
   then stock's handler runs as before. The edge: recorded (TR_ONSET, bit 0 armed, bit 7 the trace's trigger), and when armed, the edge action (TR_ONWHY after it):
     the read timer's count captured (CC3): a read in flight (its tick op called, its motion_cb not yet: why 3, deferred to that motion_cb: an extra read if it had no motion) or too close to the next (< ON_GUARD: why 2) -> nothing
     (that read takes the motion); a timer that does not count (the mouse asleep: stock stops it and powers the read path down, a read pended then
     stalls the bus: eager-wake's request mode, 2026-11-19) -> nothing (why 4); else on_req = 1 and vector 418 pended (why 1): read_isr
     (fw/motion/mouse_motion.c) runs one extra read, the divider, the wheel and the phase lock untouched; while the phase lock runs (and no
     frame lock) the read grid restarts at it (on_regrid, 2026-12-17: the next read one read period after this one's slot, so no two
     reports share a poll).
   The channel stays on while the trace records (every edge recorded), else only while armed. */
#include "onset.h"
#include "timeunit.h"
#include "trace.h"

u8 on_ch;                                                  /* (.bss: the trace RAM survives a reset, the allocator's state does not) */
volatile u8 on_req, on_armed, on_idle, on_defer, on_busy;
__attribute__((used)) volatile u8 on_xr, on_off;
__attribute__((used)) volatile u32 on_xn, on_why[5];
__attribute__((used)) volatile u32 on_lg[16][3], on_li, on_elast;   /* (plan/76 diagnosis: every first edge after >= 20 ms without one: why (0 = not armed)
                                                              | on_busy << 3 | burst flag << 4 | on_idle << 8 | the read timer's count << 16; its period, CC0
                                                              | 1 << 30 deferred and that read had motion | 1 << 31 deferred, none (an extra read pended); GRTC us) */

static u32 chan(void)                                      /* -> channel + 1, or 0 */
{
    u32 c = on_ch;
    if (c == 0xFF)
        return 0;
    if (!c) {
        u8 got[8];
        if (EXT(0x0E078B30, u32 (*)(const void *, u8 *))((const void *)0x23003B44, got) & 0xFFFF) {   /* nrfx: the GPIOTE130 instance; 0x0BAD0000 = ok */
            on_ch = 0xFF;
            return 0;
        }
        c = (u32)got[0] + 1;
        on_ch = (u8)c;
        R32(ON_GPIOTE + 0x510 + 4 * (c - 1)) = ON_CONFIG;
    }
    return c;
}

void on_enable(u32 on)
{
    u32 c = on ? chan() : on_ch;
    if (!c || c == 0xFF)
        return;
    u32 bit = 1u << (c - 1);
    if (!on) {
        R32(ON_GPIOTE + 0x358) = bit;
        return;
    }
    R32(ON_GPIOTE + 0x100 + 4 * (c - 1)) = 0;
    (void)R32(ON_GPIOTE + 0x100 + 4 * (c - 1));
    R32(ON_GPIOTE + 0x354) = bit;
}

#ifdef MOD_ONSET
void on_arm(void)
{
    on_armed = 1;
    on_enable(1);
}

static u32 on_cnt, on_per;
static u32 edge(void)
{
    u32 k = irq_lock(), why;
    R32(ON_RT + 0x4C) = 1;
    u32 cnt = R32(ON_RT + 0x54C), per = R32(ON_RT + 0x540);
    on_cnt = cnt; on_per = per;
    if (on_busy && cnt < SU(ON_BUSY_MAX)) {
        why = 3;
    } else if (cnt + SU(ON_GUARD) >= per) {
        why = 2;
    } else {
        why = 4;
        for (u32 i = 0; i < 48; i++) {                     /* running: a later capture differs (1 MHz; 48 captures span more than a microsecond) */
            R32(ON_RT + 0x4C) = 1;
            if (R32(ON_RT + 0x54C) != cnt) {
                why = 1;
                break;
            }
        }
    }
    if (why == 1) {
        on_req = 1;
        R32(ON_ISPR) = ON_ISPR_BIT;
    } else if (why == 3) {
        on_defer = 1;                                      /* (the read just started: its motion_cb decides, fw/motion/onset.h on_count) */
    }
    irq_unlock(k);
    return why;
}
#endif

#ifdef MOD_FLOCK
/* on_vec (plan/61 s12, 2026-12-13): vector 105 (GPIOTE130: MOTION and stock's button edges) in place of _isr_wrapper. Its first act is
   TIMER130's TASKS_CAPTURE[2]: the read timer's count at the interrupt's entry, before the wrapper's dispatch and stock's handler run in
   front of fl_edge (which takes CC2 from here when fl_vcap is set). Then _isr_wrapper unchanged (it dispatches by IPSR: the vector number is
   kept). Naked: nothing pushed, LR is still EXC_RETURN; r0, r1 are in the exception frame already. Every GPIOTE130 interrupt (buttons too)
   captures; only MOTION's reads it. */
extern void S_0x0E073960(void);
__attribute__((naked, used)) void on_vec(void)
{
    __asm__ volatile(
        "ldr r0, =0x5F9A2048\n"
        "movs r1, #1\n"
        "str r1, [r0]\n"
        "b.w S_0x0E073960\n"
        ".ltorg\n");
}
#endif

extern void orig_0e078c58(void);
__attribute__((used)) void on_gpiote(void)
{
    u32 c = on_ch;
    if (c && c != 0xFF) {
        volatile u32 *ev = (volatile u32 *)(uintptr_t)(ON_GPIOTE + 0x100 + 4 * (c - 1));
        if (*ev) {
            *ev = 0;
            (void)*ev;
            u32 arg = 0;                                   /* TR_ONSET first (the extra read preempts this handler at once: recorded after it, the edge's time
                                                              would be its whole read path late): bit 0 armed, bit 7 the trigger; then TR_ONWHY, the action */
#ifdef MOD_ONSET
            arg = on_armed;
#endif
#ifdef MOD_TRACE
            u32 s = tr_state;
            if (s == TR_WAIT) {                            /* the trigger: the first edge after TR_GAP without one, the stop half a ring later */
                u32 t = tr_now();
                if (!tr_trig && !tr_stop && t - tr_last >= TR_GAP) {
                    tr_stop = tr_head + 1 + (tr_after ? tr_after * (TR_N / 8) : TR_N / 2);
                    arg |= 0x80;
                }
                tr_last = t;
            }
            TR(TR_ONSET, arg);
#endif
#ifdef MOD_ONSET
            u32 now = R32(0x5F99C770u), quiet = now - on_elast > 20000u, w0 = (u32)on_busy << 3 | (u32)R8(0x2300AAC7) << 4 | (u32)on_idle << 8;
            on_elast = now;
            u32 why = 0;
            if (on_armed) {
                on_armed = 0;
                on_idle = 0;
                why = edge();
                on_why[why]++;
                TR(TR_ONWHY, why);
            } else if (quiet) {
                R32(ON_RT + 0x4C) = 1;
                on_cnt = R32(ON_RT + 0x54C); on_per = R32(ON_RT + 0x540);
            }
            if (quiet) {
                u32 i = on_li++ & 15;
                on_lg[i][0] = why | w0 | (on_cnt & 0xFFFF) << 16;
                on_lg[i][1] = on_per;
                on_lg[i][2] = now;
            }
#endif
            (void)arg;
#ifdef MOD_FLOCK
            {
                extern void fl_edge(void);                 /* (plan/57: the frame lock's phase; the channel stays on) */
                fl_edge();
            }
#else
#ifdef MOD_TRACE
            if (!TR_REC(s))
#endif
                R32(ON_GPIOTE + 0x358) = 1u << (c - 1);    /* one shot (re-armed by the idle count), unless the trace records every edge */
#endif
        }
    }
    orig_0e078c58();
}
