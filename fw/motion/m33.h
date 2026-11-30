/* m33.h -- registers, atomics and the basepri lock as the stock code uses them (Zephyr irq_lock: basepri_max = 0x60) */
#ifndef M33_H
#define M33_H
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int8_t s8; typedef int16_t s16; typedef int32_t s32; typedef int64_t s64; typedef uint64_t u64;
/* image builds: code that is not time-critical and runs from flash though its caller runs from RAM (a pointer call); elsewhere an ordinary function */
#if defined(MOTION_IMAGE) && defined(__GNUC__) && !defined(__clang__)
#define FAR __attribute__((noinline, noclone, long_call))
#else
#define FAR __attribute__((noinline))
#endif
#ifdef AI
#define INL static inline __attribute__((always_inline))
#else
#define INL static inline
#endif
#define R32(a) (*(volatile u32 *)(uintptr_t)(a))
#define R16(a) (*(volatile u16 *)(uintptr_t)(a))
#define R8(a)  (*(volatile u8 *)(uintptr_t)(a))
#ifdef SRC_TREE                                            /* plan/26: built with the stock sources: a function by its symbol, wherever the linker puts it */
extern char r_data[], r_bss[], r_noinit[];                /* where the linker put stock's RAM */
#define RAMA(s, o) ((u32)(uintptr_t)(r_##s + (o)))
#define EXT(a, t) ({ extern void S_##a(void); (t)S_##a; })
extern const char d_rodata[];                              /* stock's constants (from flash 0x0E084EB0), wherever the linker put them */
#define RODATA(a) ((const volatile u8 *)(d_rodata + ((a) - 0x0E084EB0u)))
#else
#define RODATA(a) ((const volatile u8 *)(uintptr_t)(a))
#define EXT(a, t) ((t)(uintptr_t)((a) | 1u))               /* a stock function, by address */
#endif
INL u32 a_load(u32 a) { return __atomic_load_n((u32 *)(uintptr_t)a, __ATOMIC_ACQUIRE); }
INL void a_set(u32 a, u32 v) { (void)__atomic_exchange_n((u32 *)(uintptr_t)a, v, __ATOMIC_ACQ_REL); }
INL void a_and(u32 a, u32 v) { (void)__atomic_fetch_and((u32 *)(uintptr_t)a, v, __ATOMIC_ACQ_REL); }
INL u32 irq_lock(void)
{
    u32 k, l = 0x60;
    __asm__ volatile("mrs %0, basepri\n msr basepri_max, %1\n isb" : "=&r"(k) : "r"(l) : "memory");
    return k;
}
INL void irq_unlock(u32 k) { __asm__ volatile("msr basepri, %0\n isb" : : "r"(k) : "memory"); }
/* words, then bytes; unaligned halfword / word access is on in both images (stock's own code does it: dongle 0x23000D44) */
struct __attribute__((packed)) un32 { u32 v; };
struct __attribute__((packed)) un16 { u16 v; };
INL void copy(volatile void *dv, const volatile void *sv, u32 n)
{
    u8 *d = (u8 *)dv;
    const u8 *s = (const u8 *)sv;
    while (n >= 4) {
        ((struct un32 *)d)->v = ((const struct un32 *)s)->v;
        d += 4;
        s += 4;
        n -= 4;
    }
    while (n) {
        *d++ = *s++;
        n--;
    }
}
INL void clear(volatile void *dv, u32 n)
{
    u8 *d = (u8 *)dv;
    while (n >= 4) {
        ((struct un32 *)d)->v = 0;
        __asm__ volatile("");                              /* (keep the loop: no memset call) */
        d += 4;
        n -= 4;
    }
    while (n) {
        *d++ = 0;
        __asm__ volatile("");
        n--;
    }
}
/* the data is in its slot before the queue's indices say so (the reader can be an interrupt the lock does not mask): the compiler keeps the order */
#define PUBLISH() __asm__ volatile("" : : : "memory")
#define BASE(p) __asm__("" : "+r"(p))                      /* an address in a register, the accesses relative to it */
#endif
