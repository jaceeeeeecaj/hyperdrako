# Reference Zephyr build for naming the stock images' functions (plan/24 step 0a)

The vendor images are unmodified nRF Connect SDK v3.1.0 (`sdk-nrf` commit 6c6e5b32496e = the v3.1.0 tag) on Zephyr `ncs-v3.1.0`
(`sdk-zephyr` 1612683d4010), built with GCC 12.2.0 (Zephyr SDK 0.17.1): the boot banners in both images say so.

Setup (outside the repo, /root/zref; ~1 GB):
* `git clone --depth 1 --branch ncs-v3.1.0 https://github.com/nrfconnect/sdk-zephyr.git zephyr`
* `git clone --depth 1 --branch v3.1.0 https://github.com/nrfconnect/sdk-nrf.git nrf` (for its west.yml pins)
* modules at the revisions zephyr/west.yml pins: hal_nordic 2f5d4e5868ab -> modules/hal/nordic, cmsis_6 6dd50439a9b8 -> modules/lib/cmsis_6
* Zephyr SDK 0.17.1 `toolchain_linux-x86_64_arm-zephyr-eabi.tar.xz` -> sdk/; dtc (apt device-tree-compiler); a venv with cmake<4, ninja,
  pyelftools, pyyaml, jsonschema, packaging, pykwalify, anytree, intelhex, natsort, ply, west, capstone
* `work/zref_kbuild.sh APP BUILD [cmake args]` builds for nrf54h20dk/nrf54h20/cpurad; `work/zref_app` is the reference app (USB device_next
  HID on the radio core's usbhs, kernel objects, GPIO, SPI, ADC; logging off like the vendor images):
  `zref_kbuild.sh apps/kitchen build/kitchen -DDTC_OVERLAY_FILE=usbd_next.overlay "-DEXTRA_CONF_FILE=usbd_next_prj.conf;extra.conf"`

Matching: `work/zmatch.py STOCK.hex build/kitchen/zephyr/zephyr.elf build/kitchen/zephyr/zephyr.map --out names.csv` (in the venv).
First pass 2026-11-21: mouse 246 functions (109 exact), dongle 263 (116 exact), ~13 % of each image; check: usbd_thread lands on 0x0E075028,
the `usbd` thread entry mouse_flow.md found from the thread creation sites. More subsystems in the reference build name more of the image.

**2026-11-24:** `zref_setup.sh` (the tree), `zref_refs.sh` (all reference builds), `zref_remap.sh OUT kitchen kitchen_sof kitchen2 x_base x_nogc x_pmd x_pmr x_o2 x_rt x_rtt`
(match, merge, map) redo everything; copy `names_*` / `functions_*` to out/analysis/zmap/, then `zannotate.py`, `zpath.py --md`, `zres.py --out`.
