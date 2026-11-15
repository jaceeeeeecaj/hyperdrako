/* Dock display engine: placed in the Cpuapp's page tail behind the stock image (out/display_patch.py). Stock symbols carry the Thumb bit. The blob starts with
   engine_entries[2] = {engine_idle, engine_redraw} (Thumb addresses). */
MEMORY { TAIL (rx) : ORIGIN = 0x0E045C48, LENGTH = 0x0E046000 - 0x0E045C48 }

PROVIDE(stock_k_sleep = 0x0E0409A5);
PROVIDE(stock_blit = 0x0E03B645);
PROVIDE(stock_dcache_invalidate = 0x0E03DBD1);
PROVIDE(memset = 0x0E043469);
PROVIDE(memcpy = 0x0E04344F);

ENTRY(engine_idle)
SECTIONS {
    .text : { KEEP(*(.entries)) KEEP(*(.text.engine_idle)) KEEP(*(.text.engine_redraw)) *(.text*) *(.rodata*) } > TAIL
    .data : { *(.data*) *(.bss*) *(COMMON) } > TAIL
    /DISCARD/ : { *(.ARM.*) *(.comment) *(.note*) }
}
ASSERT(SIZEOF(.data) == 0, "the engine must not have .data/.bss: its RAM is fixed addresses only")
