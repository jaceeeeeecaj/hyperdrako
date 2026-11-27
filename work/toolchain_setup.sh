#!/bin/sh
# toolchain_setup.sh -- the ARM toolchain the source build needs (ko1 install --from-source; src/mouse_build.py, src/dongle.py): Zephyr SDK 0.17.1's
# arm-zephyr-eabi (GCC 12.2 + binutils), checked against the release's sha256.sum, into hyperdrako/.tools/arm-zephyr-eabi. No root; about 100 MB.
set -e
cd "$(dirname "$0")/.."
case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) h=linux-x86_64 ;; Linux-aarch64) h=linux-aarch64 ;; Darwin-x86_64) h=macos-x86_64 ;; Darwin-arm64) h=macos-aarch64 ;;
  *) echo "no Zephyr SDK toolchain for $(uname -s)-$(uname -m)"; exit 1 ;;
esac
f=toolchain_${h}_arm-zephyr-eabi.tar.xz; B=https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v0.17.1
mkdir -p .tools; cd .tools
[ -x arm-zephyr-eabi/bin/arm-zephyr-eabi-gcc ] && { arm-zephyr-eabi/bin/arm-zephyr-eabi-gcc -dumpfullversion; exit 0; }
curl -fL -o "$f" "$B/$f"
curl -fsSL "$B/sha256.sum" | grep " $f\$" > "$f.sha256"
if command -v sha256sum >/dev/null; then sha256sum -c "$f.sha256"; else shasum -a 256 -c "$f.sha256"; fi
tar xf "$f"; rm -f "$f" "$f.sha256"
arm-zephyr-eabi/bin/arm-zephyr-eabi-gcc -dumpfullversion
