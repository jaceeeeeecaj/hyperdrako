/* sbtn.c -- our own engine for the single-contact buttons: middle (P2.05) and the two side buttons (P1.07, P1.09). Module `sbtn` (on in every
   source build; KO1_MOUSE_SBTN=0 leaves them to stock's engine and its release net, as up to 0.5.2-beta.4).

   Why (2026-12-10, the user: random clicks back on beta.3; 0.4.6's notes, 2026-11-20): stock's engine takes these buttons from the port's
   SENSE / DETECT path (0x23001208), which does not read the pin: it flips SENSE and calls the edge handler with the level SENSE implies, and on
   a press edge it writes the radio's one-shot button byte (0x2300B20B, ORed into the next frame) itself. Its only gate is the engine's
   per-button lockout byte. Any DETECT that is not a real edge (bounce, an all-low port read at a power transition) is a one-frame press:
   phantom side / middle clicks, and storms over every button (click-core clears the lockout of left and right, whose set-B pins are SENSE
   pins too). The 0.4.x button service shut that path; the source builds (0.5.0 on) had given these buttons back to stock.

   Here, at stock's 1.024 ms tick (bn_tick): every tick
     * each button's pin read (its level: 0 = closed = pressed), timed by the button timing stock's engine uses (0x2300AA96 [1..4], loaded by
       fw/mouse/debounce.c from the profile or debounce-fixed; the 20 ms press wait while lifted too, which the liftoff thread puts there): a
       press is reported once the pin has read pressed for the press wait (0: the first tick), a release once released for the release wait,
       and after each the level is not looked at for that change's lockout (press / release). The same rules as stock's model
       (out/debounce_patch.py), from the pin's level each tick instead of edges. A change is reported through stock's click report function
       (the profile's binding: a mouse button, a key, DPI, a macro: as stock reports it) with the button queue checked first (full: tried
       again at the next tick, the state unchanged);
     * the pins kept inputs with pull-ups and SENSE off (stock's sleep / wake path rewrites them: healed within a tick), the set-B pins of left
       and right (P0.01, P2.11: stock's button thread uses set C) SENSE off too, and the engine's lockout held for 4..6: stock's engine gets no
       edge from any of them and reports none;
     * wireless: the mask the radio last took (0x2300B20A) corrected for these buttons when it differs (a dropped button message: the release
       is sent again until it goes), as click-core does for left and right;
     * nothing believed or reported while it cannot be right (2026-12-10: a storm of side clicks at every connect after a flash): a tick on
       which a pin's config had to be put back, and the one after it (stock's init, sleep and link code rewrite the pins: an input switched
       off or without its pull-up reads "pressed"); the first SB_WARM ticks after boot; and, wireless, while the link is down (the reports
       queued and all went out at the connect): the state follows the pin, and once linked the resend puts the radio's mask right.
   Nothing at start-up: the first tick runs after stock's init. */
#include "../motion/m33.h"

#define P1 0x5F938200u
#define P2 0x5F938400u
#define IN(p) R32((p) + 0x00Cu)
#define CNF(p, n) ((p) + 0x80u + 4u * (n))
#define PIN_MASK 0x3000Fu                                  /* DIR, INPUT, PULL, SENSE */
#define PIN_WANT 0x0000Cu                                  /* input, buffer connected, pull-up, SENSE off */
#define BSTATE 0x2300A977u                                 /* stock's per-button engine state, 12 bytes from index 0: +0xA the lockout */
#define PROFILE 0x2300AE77u
#define PROFTAB 0x2300AA21u
#define MSGQ 0x230083E4u                                   /* the button queue (k_msgq): +0xC max_msgs, +0x20 used */
#define SENT 0x2300B20Au                                   /* the button mask the radio last took */
#define TRANSPORT 0x2300AE83u                              /* 1: wireless */
#define TIMING 0x2300AA96u                                 /* stock's button timing, ms: [1] press wait, [2] release wait, [3] press lockout, [4] release lockout */

#define CLICK_REPORT EXT(0x230016AC, void (*)(u32, u32, u32, u32))
#define SEND EXT(0x230028BC, u32 (*)(u32, const u8 *))      /* radio_send (fw/motion): type 7, the mask remembered when it goes */

static u8 sb_st[3], sb_n[3], sb_lk[3], sb_ok[3], sb_qfull, sb_resent, sb_glitch;
static u16 sb_warm;
#define SB_WARM 100u                                       /* ticks after boot: the level taken as it is, nothing reported (stock's init sets the pins up) */
#define LINKED R8(0x2300B20Fu)                             /* the radio link is up */
#define SB_MINPRESS 2u                                     /* ticks a press must hold at least, whatever the press wait (0 included): one sample is never a press */
#define R_NC 10u                                           /* right's contacts on P2 (as middle): both read closed at once = a bad read of the port */
#define R_NO 9u

static inline u32 port_of(u32 k) { return k == 0 ? P2 : P1; }
static inline u32 pin_of(u32 k) { return k == 0 ? 5u : k == 1 ? 7u : 9u; }   /* middle P2.05 (index 4), P1.07 (5), P1.09 (6) */

static inline u32 heal(u32 a)                              /* 1: it had to be put back (its level this tick is not to be believed) */
{
    u32 v = R32(a);
    if ((v & PIN_MASK) == PIN_WANT)
        return 0;
    R32(a) = (v & ~PIN_MASK) | PIN_WANT;
    return 1;
}

static inline uintptr_t binding(u32 idx)                   /* the active profile's entry for button idx (as click-core reads it) */
{
    return PROFTAB + 7u * R8(PROFILE) + 16u * idx;
}

static int report(u32 idx, u32 v)                          /* 0: the queue is full (not taken: tried again) */
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    u32 mx = R32(MSGQ + 0xC);
    if (mx && R32(MSGQ + 0x20) >= mx) {
        if (sb_qfull != 0xFF) sb_qfull++;
        __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
        return 0;
    }
    uintptr_t e = binding(idx);
    CLICK_REPORT(R8(e + 2), v, idx, e + 4);
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    return 1;
}

static void resend(void)                                   /* wireless: our bits of the mask the radio took, corrected */
{
    if (R8(TRANSPORT) != 1)
        return;
    u32 own = 0, mine = 0;
    for (u32 k = 0; k < 3; k++) {
        uintptr_t e = binding(4 + k);
        u32 fn = R8(e + 4);
        if (R8(e + 2) != 1 || fn == 0 || fn > 8)           /* not a mouse button (a key, DPI, a macro): its reports are its own */
            continue;
        own |= 1u << (fn - 1);
        if (sb_st[k])
            mine |= 1u << (fn - 1);
    }
    u8 sent = R8(SENT), want = (u8)((sent & ~own) | mine);
    if (want == sent)
        return;
    u8 m[4] = {0, 0, want, 0};
    SEND(7, m);
    if (sb_resent != 0xFF) sb_resent++;
}

__attribute__((used)) void sb_tick(void)
{
    heal(CNF(0x5F938000u, 1));                             /* left's and right's set-B pins (P0.01, P2.11): SENSE off */
    heal(CNF(P2, 11));
    u32 quiet = sb_warm < SB_WARM || (R8(TRANSPORT) == 1 && !LINKED);   /* booting, or wireless without a link: followed, not reported */
    if (sb_warm < SB_WARM)
        sb_warm++;
    /* One read of each port for the tick. A port read that comes back all low (seen at power transitions: 0.4.6's notes; 2026-12-10, middle +
       both sides in one report at a relink) looks like every button pressed: thrown away when it is impossible (right's NC and NO both
       closed on P2), or when all three buttons go down on the same tick from up. */
    u32 i1 = IN(P1), i2 = IN(P2), bad2 = !((i2 >> R_NC) & 1u) && !((i2 >> R_NO) & 1u);
    u32 lv[3] = { (i2 >> 5) & 1u, (i1 >> 7) & 1u, (i1 >> 9) & 1u };
    if (!sb_st[0] && !sb_st[1] && !sb_st[2] && !lv[0] && !lv[1] && !lv[2])
        bad2 = 2;
    if (bad2 && sb_glitch != 0xFF)
        sb_glitch++;
    for (u32 k = 0; k < 3; k++) {
        u32 p = port_of(k), n = pin_of(k);
        R8(BSTATE + 0xA + 12u * (4 + k)) = 1;              /* stock's engine locked out of this button */
        if ((bad2 == 2) || (bad2 && k == 0)) {             /* (this tick's read is not believed: the count starts again) */
            sb_n[k] = 0;
            continue;
        }
        if (heal(CNF(p, n))) {                             /* (stock's init / sleep / link code rewrote the pin: input off or no pull-up reads "pressed") */
            sb_ok[k] = 0;
            sb_n[k] = 0;
            continue;
        }
        if (!sb_ok[k]) {                                   /* (one tick for the pull-up to bring the line back) */
            sb_ok[k] = 1;
            sb_n[k] = 0;
            continue;
        }
        if (quiet) {                                       /* the state follows the pin; once linked, resend() puts the radio's mask right */
            sb_st[k] = (u8)!lv[k];
            sb_n[k] = 0;
            sb_lk[k] = 0;
            continue;
        }
        if (sb_lk[k]) {                                    /* a lockout after a reported change: the level not looked at */
            sb_lk[k]--;
            sb_n[k] = 0;
            continue;
        }
        u32 v = !lv[k];
        if (v == sb_st[k]) {
            sb_n[k] = 0;
            continue;
        }
        u32 wait = R8(TIMING + (v ? 1u : 2u));             /* ms the new level must hold (press / release wait) */
        if (v && wait < SB_MINPRESS)
            wait = SB_MINPRESS;
        if (!wait)
            wait = 1;
        if (++sb_n[k] < wait)
            continue;
        if (report(4 + k, v)) {
            sb_st[k] = (u8)v;
            sb_n[k] = 0;
            sb_lk[k] = R8(TIMING + (v ? 3u : 4u));         /* then that change's lockout */
        } else {
            sb_n[k] = (u8)wait;                            /* (held: reported at the next tick the queue has room) */
        }
    }
    if (sb_warm >= SB_WARM && !(R8(TRANSPORT) == 1 && !LINKED))   /* (no link: nothing to send yet; once linked, the mask once) */
        resend();
}

/* read-out for ko1 (fw/mouse/settings_cmd.c, GET 0x96 'S'): [7] states (bit k), [8] queue-full waits, [9] re-sends, [10..12] the pins now,
   [13] bad port reads thrown away (saturating) */
void sb_stat(volatile u8 *p)
{
    p[6] = 0x53;
    p[7] = (u8)(sb_st[0] | sb_st[1] << 1 | sb_st[2] << 2);
    p[8] = sb_qfull;
    p[9] = sb_resent;
    for (u32 k = 0; k < 3; k++)
        p[10 + k] = (u8)((IN(port_of(k)) >> pin_of(k)) & 1u);
    p[13] = sb_glitch;
}
