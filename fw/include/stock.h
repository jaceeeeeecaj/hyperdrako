/* stock.h -- stock firmware symbols (mouse image 54H_mouse_Cpurad_App_v01.09.02.05), given to the linker as absolute addresses by out/cbuild.py.
   Each entry names where it was read (out/analysis or a patch module). Functions carry the Thumb bit in the linker symbol, not here. */
#ifndef STOCK_H
#define STOCK_H
#include <stdint.h>

/* GET 0x96 (vendor command group 1): the stock reply for a request nobody handles = call this, then the SQUAL byte in reply byte 6, length 1
   (out/stats_patch.py SQUAL_POST / SQUAL_BYTE; the site 0x0E06F66C: `bl SQUAL_POST; ldr r3, =SQUAL_BYTE`). */
extern void stock_squal_post(void);
extern volatile uint8_t stock_squal_byte;

#endif
