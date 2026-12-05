/* Dock display engine with the host API (host.c): placed at 0x0E046000, past the stock image's page (gate A1 met on the dongle 2026-11-14) (out/display_patch.py). Stock symbols carry the Thumb bit. The blob starts with
   engine_entries[2] = {engine_idle, engine_redraw} (Thumb addresses). */
MEMORY { TAIL (rx) : ORIGIN = 0x0E046000, LENGTH = 0x2000 }        /* to 0x0E048000, where the scene store begins */

PROVIDE(stock_k_sleep = 0x0E0409A5);
PROVIDE(stock_blit = 0x0E03B645);
PROVIDE(stock_dcache_invalidate = 0x0E03DBD1);
PROVIDE(stock_dcache_clean = 0x0E03DBC1);
PROVIDE(stock_uptime_ticks = 0x0E040F31);
PROVIDE(stock_k_timer_start = 0x0E041041);   /* k_timer_start (out/rx_screen_patch.py K_TIMER_START) */
PROVIDE(stock_display_on = 0x0E041681);      /* display_on: 0xAF (out/rx_screen_patch.py DISPLAY_ON) */
PROVIDE(memset = 0x0E043469);
PROVIDE(memcpy = 0x0E04344F);

ENTRY(engine_idle)
SECTIONS {
    .text : { KEEP(*(.entries)) KEEP(*(.text.engine_idle)) KEEP(*(.text.engine_redraw)) *(.text*) *(.rodata*) } > TAIL
    .data : { *(.data*) *(.bss*) *(COMMON) } > TAIL
    /DISCARD/ : { *(.ARM.*) *(.comment) *(.note*) }
}
ASSERT(SIZEOF(.data) == 0, "the engine must not have .data/.bss: its RAM is fixed addresses only")
