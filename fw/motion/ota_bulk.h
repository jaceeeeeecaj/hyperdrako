/* ota_bulk.h -- plan/47's bulk mode: the packets both ends use (fw/mouse/ota.c the mouse's half, fw/dongle/bulk.c the receiver's).

   Bulk mode replaces the link for one update and ends with a reset on both ends (the mouse's install resets it; the receiver resets on the
   host's EXIT): the normal link's code does not run in it (one flag checked at the top of the radio and slot-timer interrupts) and nothing of
   it runs outside it. The receiver sends, the mouse answers each packet; the same address, power and 4 Mbit/s as the link, one channel.

   On the air (the radio's buffer: [0] LENGTH, then the payload):
     receiver -> mouse  [1] type, [2] seq, then by type:
       BK_DATA    [3..5] offset (24 bits, a multiple of 16), [6..53] 48 bytes      LENGTH 53
       BK_BEGIN   [3..6] size, [7..10] CRC-32                                     LENGTH 10
       BK_VERIFY  -                                                               LENGTH 2
       BK_INSTALL [3..6] the CRC again                                            LENGTH 6
       BK_PING    -                                                               LENGTH 2
     mouse -> receiver  [1] BK_ACK, [2] the seq answered, [3] status (0 ok), [4] state (0 idle, 1 begun, 2 verified), [5..8] info   LENGTH 8
   A packet with the seq of the one before is answered with the same ACK and not done again (a lost ACK). */
#ifndef OTA_BULK_H
#define OTA_BULK_H
#define BK_DATA    0xB0
#define BK_ACK     0xB1
#define BK_VERIFY  0xB3
#define BK_INSTALL 0xB4
#define BK_PING    0xB5
#define BK_BEGIN   0xB6
#define BK_CHUNK   48
#define BK_RADIO   0x5302C000u
#define BK_SH_READY_START    (1u << 0)
#define BK_SH_PHYEND_DISABLE (1u << 19)
#define BK_INT_DISABLED      (1u << 8)
#define BK_GRTC    0x5F99C770u                             /* GRTC SYSCOUNTER low: us */
#define BK_RAD(o)  (*(volatile u32 *)(uintptr_t)(BK_RADIO + (o)))
static inline void bk_radio_take(u32 ch)                   /* the radio from the link: disabled, no DPPI task subscriptions, our shorts and interrupt, one channel */
{
    BK_RAD(0x010) = 1;                                     /* DISABLE */
    for (u32 k = 0; k < 2000 && BK_RAD(0x520); k++) { }   /* (STATE: DISABLED) */
    for (u32 o = 0x100; o < 0x200; o += 4)
        BK_RAD(o) = 0;                                     /* SUBSCRIBE_*: the link's DPPI channels start no radio task now */
    BK_RAD(0x490) = 0xFFFFFFFFu;                           /* INTENCLR00 */
    BK_RAD(0x4B0) = 0xFFFFFFFFu;                           /* INTENCLR10 */
    for (u32 o = 0x200; o < 0x240; o += 4)
        BK_RAD(o) = 0;                                     /* events */
    BK_RAD(0x400) = BK_SH_READY_START | BK_SH_PHYEND_DISABLE;
    BK_RAD(0x70C) &= ~0x80000000u;                         /* the channel as the link's set_channel writes it (both images): FREQUENCY 2400 + ch MHz */
    BK_RAD(0x708) = ch;
    BK_RAD(0x07C) = 1;
    BK_RAD(0x488) = BK_INT_DISABLED;                       /* INTENSET00: DISABLED (after each packet, sent or received) */
}
#endif
