# Dock screen: PHASE LOCK + signal bars (status protocol v2)

`ABLODLOCKDB` -> `ABLODLOCKDBRX` (mouse) and `RXSCREEN_APP` -> `RXLAYOUT_APP` (dock app core; the Cpurad stays stock).
Status: built, checked in emulation (`ko1 patch` runs the checks), **not flashed**. Protocol and addresses:
`out/analysis/status_packet.md`.

Screen: DPI, BATTERY, POLLING RATE, **PHASE LOCK** `OFF` or the lock lead in us (e.g. `80`), SPEED CLICK, **SIGNAL** + link quality 0..100 as a number (blank at 0). No top line.

```
.\ko1 patch ABLODLOCKDBRX 54H_mouse_Cpurad_App_v01.09.02.05.hex
.\ko1 patch RXLAYOUT 54H_dongle_Cpuapp_App_v01.09.02.05.hex 54H_dongle_Cpurad_App_v01.09.02.05.hex
.\ko1 rxpair 54H_mouse_Cpurad_App_v01.09.02.05.hex patched_ABLODLOCKDBRX.hex 54H_dongle_Cpurad_App_v01.09.02.05.hex 54H_dongle_Cpuapp_App_v01.09.02.05.hex patched_RXLAYOUT_APP.hex
```

| Mouse | Dock | PHASE LOCK shows | SIGNAL | CE / motion sync |
|---|---|---|---|---|
| stock / ABLODLOCKDB | stock | -- (MOTION SYNC) | bars, updated only on changes (stock) | stock |
| ABLODLOCKDBRX | stock | -- (MOTION SYNC, unchanged bytes) | bars, refreshed periodically | stock |
| stock / ABLODLOCKDB | RXLAYOUT | OFF (no lock extension) | number (updated only on stock's changes) | not shown |
| ABLODLOCKDBRX | RXLAYOUT | OFF or the real lead in us | live number | not shown |

Every row is truthful; flash order does not matter. Each side has its own fallback (stock or previous hex).

Checks (all in `ko1 patch`, plus `ko1 rxpair`): mouse `verify_patch`, `stats_patch check`, `rx_link_patch check`;
dock `rx_verify_patch`, `rx_layout_patch check` (drawing code in Unicorn); both `rx_e2e check`: random mouse state ->
mouse builder -> mouse fragmenter -> dock Cpurad parser -> dock thread -> dock unpack -> screen, for every
stock/patched combination.

Flash: `ko1 fw flash patched_ABLODLOCKDBRX.hex`; dock `ko1 fw --device receiver flash patched_RXLAYOUT_APP.hex <stock Cpurad>`
after the backup in `README_ko1_flash.md`. Check: no top line; `ko1 cfg lock-off` / `lock-on` changes PHASE LOCK (OFF / 80) and `lock-lead US` changes the number, within
a few seconds; the SIGNAL number follows the link. U until tried: that the quality figure really spans 0..100, and the refresh
period in ms.

Not done: the radio channel number; it is already carried in the extension (byte 10). A third number field is the same
recipe as the two added here (`out/rx_layout_patch.py`).

## Screen sleep (RXSCREEN_APP, part of RXLAYOUT_APP)

The dock screen sleeps 300 s after the last dock button press (display off, 0xAE) and also runs that timer while the mouse is connected. A dock button press wakes it; the CE button (button 2) puts it to sleep at once.
**Changing the time:** `ko1 install dongle --screen-timeout off|90|10m|2h` (`out/screen_patch.py`). The stock firmware starts the sleep timer in three places with 300 s hard-coded (boot, the radio core's "mouse gone" message, and the button wrapper), and the tool changes all of them; `off` turns the three timer starts into stops, so the screen only sleeps when the CE button is pressed (an OLED left on shows its static layout the whole time: burn-in is possible). The dongle has no settings store and no command path for this, so it is part of the image, not a run-time setting.
**Inactivity mode (2026-12-05):** `ko1 install dongle --from-source --screen-timeout 10m --screen-timeout-mode inactivity` makes the time count from the mouse's last input too (buttons held, wheel, motion): the radio core counts the input reports and publishes the count to the screen core's mailbox (`fw/motion/dongle_motion.c` act_pub, ~8 times a second while it moves); the display engine (`out/display/host.c` act_check) restarts the sleep timer on each change and wakes a screen that the timer put to sleep. One put to sleep with the CE button stays dark until a dock button. `fixed` (the default) is the behaviour below. Needs the display engine and the source-built radio core.

**Since 2026-10-28 nothing else wakes it.** Stock turned a sleeping screen back on in the handler of the two connection messages the radio core sends (0x08 mouse gone, 0x09 mouse connected; `0x0E03C474` is the only caller of `display_on` besides the button wrapper), so every link drop, reconnect or mouse sleep/wake lit the screen again and restarted the 300 s. The two `cbz r3` guards (`0x0E03C49A`, `0x0E03C4EA`) are now unconditional branches; the timer handling is unchanged. Checked in Unicorn (stock wakes it for both messages, patched never calls `display_on` and keeps the flag; the other calls are identical). Not yet seen on a dock. Side effect: after a long sleep the screen stays dark when the mouse comes back until a dock button is pressed.

## Mouse build with idle tracking and the dock feed: `ABLODLOCKDBTRACKRX`

`ABLODLOCKDBRX` is `ABLODLOCKDB` plus the status feed. `ABLODLOCKDBTRACKRX` is `ABLODLOCKDBTRACK` (idle tracking, off after
every power-up) plus the same feed. The two feed functions sit behind the track code in the copy3 tail
(`0x0E084C34..0x0E084C78`, free in that build). The dock side is unchanged (`RXLAYOUT`).

```
./ko1 patch ABLODLOCKDBTRACKRX official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex
./ko1 patch RXLAYOUT official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
./ko1 fw flash patched_ABLODLOCKDBTRACKRX.hex
./ko1 fw --device receiver flash patched_RXLAYOUT_APP.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
./ko1 cfg lock-track on        # idle tracking is live only
```

## The one mouse firmware: `ABLODLOCKDBTRACKCLICKRX`

Idle tracking, the two-contact click modes (`README_click.md`) and the dock status feed. Tracking and the click modes are saved mouse
settings (a fresh image: tracking on, stock clicks). The two feed functions sit behind the GET wrapper in the copy1 body. The dock side
is the same `RXLAYOUT`; its PHASE LOCK number is the saved lead.

```
./ko1 patch ABLODLOCKDBTRACKCLICKRX official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex
./ko1 patch RXLAYOUT official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
./ko1 fw flash patched_ABLODLOCKDBTRACKCLICKRX.hex
./ko1 fw --device receiver flash patched_RXLAYOUT_APP.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
```
