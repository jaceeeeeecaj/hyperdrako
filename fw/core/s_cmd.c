/* s_cmd.c -- S-CMD, the one owner of the GET 0x96 reply site (plan/21 section 4.1).

   The site 0x0E06F66C becomes `mov r0, r4; b.w s_cmd_site` (r4 = the request packet); the reply length goes on to the stock reply code in r3.
   Clients are the readers of the selected modules (crash record, contact log, lock commands, ...), written to the same convention: entered by
   `bl` with r4 = the packet, reply length in r3; a request that is not theirs ends in their `nxt`, which here is SCMD_NOTMINE (r3 = -1).
   The composer lists the clients in S_CMD_CLIENTS, in priority order (an X-macro of linker symbols); the first one that answers wins, nobody
   answering gives the stock reply. C clients (S_CMD_C_CLIENTS) are plain C functions, tried after those. Command path only (the protocol thread): no hot-path cost. */
#include <stdint.h>
#include "stock.h"

#ifndef S_CMD_CLIENTS
#error "S_CMD_CLIENTS (the client list) comes from the composer"
#endif

#ifndef S_CMD_C_CLIENTS
#define S_CMD_C_CLIENTS
#endif

#define X(c) extern char c[];
S_CMD_CLIENTS
#undef X
/* C clients (S_CMD_C_CLIENTS, Y(f)): plain C functions, int f(uint8_t *pkt) -> the reply length, -1 = not mine; tried after the others */
#define Y(f) int f(uint8_t *pkt);
S_CMD_C_CLIENTS
#undef Y

int s_cmd_get96(uint8_t *pkt);
extern void stock_reply_done(uint8_t *pkt, uint32_t b, uint32_t c, uint32_t len);

/* The site: `mov r0, r4; b.w s_cmd_site` (r4 = the packet, kept by everything here as AAPCS requires). The reply length goes to the stock reply
   code in r3, which is all it reads besides r4 (0x0E06F070: strb r3, [r4, #3]; stock reaches it with r0..r2 left over from a call): the tail
   call's fourth argument. */
__attribute__((used)) void s_cmd_site(uint8_t *pkt, uint32_t b, uint32_t c, uint32_t d)
{
    (void)d;
    uint32_t n = (uint32_t)s_cmd_get96(pkt);
    [[clang::musttail]] return stock_reply_done(pkt, b, c, n);
}

#if S_CMD_ASM
/* A client in assembly, in its own convention: r4 = packet, result in r3 (r4..r11 kept by the client) */
__attribute__((naked, noinline, used)) int s_cmd_call(void *client, uint8_t *pkt)
{
    __asm__ volatile("push {r4, lr}\n\t"
                     "mov r4, r1\n\t"
                     "blx r0\n\t"
                     "mov r0, r3\n\t"
                     "pop {r4, pc}\n");
}
#endif

__attribute__((used)) int s_cmd_get96(uint8_t *pkt)
{
    int n;
#ifndef MUT_NOCLIENTS
#define X(c) if ((n = s_cmd_call((void *)c, pkt)) >= 0) return n;
    S_CMD_CLIENTS
#undef X
#define Y(f) if ((n = f(pkt)) >= 0) return n;
    S_CMD_C_CLIENTS
#undef Y
#else
    (void)n;
#endif
#ifndef MUT_NOSTOCK
    stock_squal_post();
#endif
    pkt[6] = stock_squal_byte;
    return 1;
}
