/* dongle.h -- the dongle radio core's registers and stock variables the modules use (addresses as stock has them; a source build makes RAM ones symbolic). */
#include "../motion/m33.h"
#define REPLY   ((volatile u8 *)0x23006D08)                /* group 6: the request, answered in place */
#define T131    0x5F9A3000u                                /* the SOF-sync timer */
#define T021    0x53029000u
#define T020    0x53028000u
#define RADIO_  0x5302C000u
#define HOP_TAB 0x230083C6u
#define CUR_CH  0x23008423u
#define RATE    0x2300841Du
