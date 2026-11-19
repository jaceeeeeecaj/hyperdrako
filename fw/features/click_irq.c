/* click_irq.c -- the click core from the button interrupt (module `click-irq`; assembly: out/click_irq_patch.py wciq / wcia / wctq).
   ci_wciq (software ISR entry 105, every GPIOTE interrupt): the NO contacts' own channels -> the core as an edge; a fast button's stock NC event
   with NC open -> a TIMER021 compare fast-us later (CI_FUSb), or the press at once with fast-us 0; then always the next GPIOTE client.
   ci_wcia arms once (channels from the stock allocator, the stock NC channels found, the timer set up); ci_wctq (the timer's entry) runs the
   core as the timed press when that press is still pending. */
#include <stdint.h>
#include "stock.h"

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define S8(o)  R8(CI_STATS + (o))
#define G(o)   R32(CI_GPIOTE + (o))
#define NO_ 86
#define NC_ 88
#define FLG 90
#define F_ARMED 1
#define F_TIMER 2
#define F_PEND 0x10
#define CKS 97
#define CKE 101

extern void ck_wckr(void);
extern void ci_next(void);
extern uint32_t stock_gpiote_alloc(const void *inst, uint8_t *ch);
#if CI_LOG
extern void ci_log(void);
#endif
void ci_wcia(void);

static inline __attribute__((unused)) int own_no(uint32_t b, uint32_t cfg)
{
    uint32_t ch = (uint32_t)S8(NO_ + b) - 1;
    if (ch >= 8)
        return 0;
#ifndef MUT_NOOWN
    if (G(0x510 + 4 * ch) != cfg) {                     /* the stock sleep / wake path re-allocated it: never touched again */
        S8(NO_ + b) = 0xFF;
        return 0;
    }
#endif
    if (G(0x100 + 4 * ch) == 0)
        return 0;
#ifndef MUT_NOCLR
    G(0x100 + 4 * ch) = 0;
    (void)G(0x100 + 4 * ch);
#endif
    return 1;
}

static inline __attribute__((unused)) void fast_nc(uint32_t b, uint32_t key, uintptr_t port, uint32_t pin, int fus)
{
    uint32_t ch = (uint32_t)S8(NC_ + b) - 1;
    if (ch >= 8)
        return;
#ifndef MUT_NOOWN
    if ((G(0x510 + 4 * ch) & 0x1FF3) != key) {          /* the stock NC channel moved: the tick filter decides */
        S8(NC_ + b) = 0xFF;
        return;
    }
#endif
    if (G(0x100 + 4 * ch) == 0)                         /* (the stock handler clears this one) */
        return;
    uint8_t f = S8(FLG);
    if (!(f & F_TIMER))
        return;
    uint32_t nc = (R32(port + 0xC) >> pin) & 1;
    if (S8(CKS + b) == 0 && nc == 1) {
        if (fus == 0) {                                 /* no filter: the press now */
            S8(CKE) = (uint8_t)(2 + b);
            ck_wckr();
            S8(CKE) = 0;
            return;
        }
#ifndef MUT_NOCAP
        R32(CI_T + 0x48) = 1;                           /* capture the count into CC2 */
#endif
        R32(CI_T + 0x540 + 4 * b) = R32(CI_T + 0x548) + (uint32_t)fus;
        R32(CI_T + 0x140 + 4 * b) = 0;
        S8(FLG) = (uint8_t)(f | (F_PEND << b));
        return;
    }
#ifndef MUT_NOCANCEL
    S8(FLG) = (uint8_t)(f & ~(F_PEND << b));
#endif
}

__attribute__((used)) void ci_wciq(void)
{
    if (!(S8(FLG) & F_ARMED))
        ci_wcia();
#if CI_LOG
    ci_log();
#endif
    int any = 0;
#if CI_ACT0
    any |= own_no(0, CI_CFGNO0);
#endif
#if CI_ACT1
    any |= own_no(1, CI_CFGNO1);
#endif
#if CI_FAST0
    fast_nc(0, CI_NCKEY0, CI_PORT0, CI_NCPIN0, CI_FUS0);
#endif
#if CI_FAST1
    fast_nc(1, CI_NCKEY1, CI_PORT1, CI_NCPIN1, CI_FUS1);
#endif
    if (any) {
#ifndef MUT_NOEDGE
        S8(CKE) = 1;
#endif
        ck_wckr();
        S8(CKE) = 0;
    }
#ifdef MUT_NOSAVE
    __asm__ volatile("mov r8, %0" : : "r"(any));       /* (a register the caller keeps, clobbered) */
#endif
#ifdef MUT_NOCHAIN
    return;
#else
    [[clang::musttail]] return ci_next();
#endif
}

static inline __attribute__((unused)) void arm_no(uint32_t b, uint32_t cfg)
{
    uint8_t got[8];
    if ((stock_gpiote_alloc((const void *)CI_INST, got) & 0xFFFF) == 0 && got[0] < 8) {
        uint32_t ch = got[0];
        G(0x510 + 4 * ch) = cfg;
        G(0x100 + 4 * ch) = 0;
        (void)G(0x100 + 4 * ch);
        G(0x354) = 1u << ch;
        S8(NO_ + b) = (uint8_t)(ch + 1);
    } else {
        S8(NO_ + b) = 0xFF;
    }
}

static inline __attribute__((unused)) void find_nc(uint32_t b, uint32_t key)
{
    uint32_t ch;
    for (ch = 0; ch < 8; ch++)
        if ((G(0x510 + 4 * ch) & 0x1FF3) == key)
            break;
    S8(NC_ + b) = (uint8_t)(ch < 8 ? ch + 1 : 0xFF);
}

__attribute__((used)) void ci_wcia(void)
{
    S8(FLG) = (uint8_t)(S8(FLG) | F_ARMED);
#if CI_ACT0
    arm_no(0, CI_CFGNO0);
#endif
#if CI_ACT1
    arm_no(1, CI_CFGNO1);
#endif
#if CI_FAST0
    find_nc(0, CI_NCKEY0);
#endif
#if CI_FAST1
    find_nc(1, CI_NCKEY1);
#endif
#if CI_FAST0 || CI_FAST1 || CI_LOG
    R32(CI_T + 4) = 1;                                  /* stop, clear, timer mode, 32 bit, 1 MHz */
    R32(CI_T + 0xC) = 1;
    R32(CI_T + 0x504) = 0;
    R32(CI_T + 0x508) = 3;
    R32(CI_T + 0x510) = 5;
#endif
#if CI_FAST0 || CI_FAST1
    R32(CI_T + 0x140) = 0;
    R32(CI_T + 0x144) = 0;
    R32(CI_T + 0x304) = CI_INTEN;
    R8(0xE000E400 + CI_IRQ_T) = R8(0xE000E400 + 105);   /* the timer's interrupt at the GPIOTE interrupt's level */
    R32(0xE000E104) = 1u << (CI_IRQ_T - 32);
    R32(CI_T) = 1;
    S8(FLG) = (uint8_t)(S8(FLG) | F_TIMER);
#elif CI_LOG
    R32(CI_T) = 1;
#endif
}

#if CI_FAST0 || CI_FAST1
static inline void timed(uintptr_t t, uint32_t b)
{
    if (R32(t + 0x140 + 4 * b) == 0)
        return;
    R32(t + 0x140 + 4 * b) = 0;
    (void)R32(t + 0x140 + 4 * b);
    uint8_t f = S8(FLG);
#ifndef MUT_NOPEND
    if (!(f & (F_PEND << b)))
        return;
#endif
    S8(FLG) = (uint8_t)(f & ~(F_PEND << b));
    S8(CKE) = (uint8_t)(2 + b);
    ck_wckr();
    S8(CKE) = 0;
}

__attribute__((used)) void ci_wctq(uintptr_t t)
{
#if CI_FAST0
    timed(t, 0);
#endif
#if CI_FAST1
    timed(t, 1);
#endif
}
#endif
