#!/bin/bash
# zref_setup.sh: the reference tree of zref_README.md (run as root, in an empty /root/zref)
cd /root/zref
set -ex
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends git python3 python3-venv python3-pip device-tree-compiler xz-utils ca-certificates gcc libc6-dev >/dev/null
[ -d venv ] || python3 -m venv venv
venv/bin/pip -q install 'cmake<4' ninja pyelftools pyyaml jsonschema packaging pykwalify anytree intelhex natsort ply west capstone unicorn
[ -d zephyr ] || git clone -q --depth 1 --branch ncs-v3.1.0 https://github.com/nrfconnect/sdk-zephyr.git zephyr
[ -d nrf ] || git clone -q --depth 1 --branch v3.1.0 https://github.com/nrfconnect/sdk-nrf.git nrf
git -C zephyr rev-parse HEAD; git -C nrf rev-parse HEAD
grep -n -A12 -E 'name: (hal_nordic|cmsis_6)$' zephyr/west.yml
fetch(){ mkdir -p $1; git -C $1 init -q; git -C $1 fetch -q --depth 1 $2 $3; git -C $1 checkout -q FETCH_HEAD; }
[ -d modules/hal/nordic/.git ] || fetch modules/hal/nordic https://github.com/nrfconnect/sdk-hal_nordic.git 2f5d4e5868ab573eac932fa4bc142565073c3c04 || fetch modules/hal/nordic https://github.com/zephyrproject-rtos/hal_nordic.git 2f5d4e5868ab573eac932fa4bc142565073c3c04
[ -d modules/lib/cmsis_6/.git ] || fetch modules/lib/cmsis_6 https://github.com/ARM-software/CMSIS_6.git 6dd50439a9b83398ff2ae1376eef0a2a0b95913b
if [ ! -d sdk ]; then
B=https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v0.17.1
curl -sSLO $B/toolchain_linux-x86_64_arm-zephyr-eabi.tar.xz; curl -sSL $B/sha256.sum | grep toolchain_linux-x86_64_arm-zephyr-eabi | sha256sum -c
mkdir sdk; tar xf toolchain_linux-x86_64_arm-zephyr-eabi.tar.xz -C sdk; rm *.tar.xz
fi
ls sdk; sdk/arm-zephyr-eabi/bin/arm-zephyr-eabi-gcc --version | head -1
