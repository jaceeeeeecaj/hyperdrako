/* Dock display host relay (radio core): linked at 0 and position independent; out/display_patch.py places it behind whichever radio build it is given
   and patches the far branch. The blob starts with relay_entries[2] = {shim (Thumb), relay_far (Thumb)}, i.e. their offsets + 1. */
MEMORY { BLOB (rx) : ORIGIN = 0, LENGTH = 1024 }

SECTIONS {
    .text : { KEEP(*(.entries)) KEEP(*(.text.shim)) *(.text*) *(.rodata*) } > BLOB
    .data : { *(.data*) *(.bss*) *(COMMON) } > BLOB
    /DISCARD/ : { *(.ARM.*) *(.comment) *(.note*) }
}
ASSERT(SIZEOF(.data) == 0, "the relay must not have .data/.bss")
