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

## The one mouse firmware: `ABLODLOCKDBTRACKAUTORX`

Idle tracking, the dynamic lead and the dock status feed. Tracking and the dynamic lead are saved mouse settings (on in a fresh image). The two
feed functions are split between the two spare code areas (`XS` after the copy1 body, `PD` after the copy3 body). The dock
side is the same `RXLAYOUT`. The dock screen shows the saved lead, not the auto lead in use (`ko1 cfg get lock-auto`).

```
./ko1 patch ABLODLOCKDBTRACKAUTORX official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex
./ko1 patch RXLAYOUT official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
./ko1 fw flash patched_ABLODLOCKDBTRACKAUTORX.hex
./ko1 fw --device receiver flash patched_RXLAYOUT_APP.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
```
