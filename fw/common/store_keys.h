/* store_keys.h -- plan/54: every key of the store, one registry for both devices (fw/common/store.c). A key is a u16 that is never reused for
   another meaning; its owner reads it (st_get) and is the only code that sets it (plan/53 R1). Values: little endian.
     key     device    owner                         value
     0x0101  receiver  fw/dongle/pll.c (pl_store_*)  u8: 1 the lock's target derived from the host's polling, 0 static (`ko1 cfg pll --auto`)
     0x0102  receiver  fw/dongle/pll.c               u8: the static target, us after the SOF (0: the build's PL_TARGET) (`ko1 cfg pll --target`) */
#ifndef STORE_KEYS_H
#define STORE_KEYS_H
#define SK_PLL_AUTO   0x0101u
#define SK_PLL_TARGET 0x0102u
#endif
