# SPDX-License-Identifier: Apache-2.0

cmake_minimum_required(VERSION 3.20.0)
find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(hid-mouse)

include(${ZEPHYR_BASE}/samples/subsys/usb/common/common.cmake)
FILE(GLOB app_sources src/*.c)
target_sources(app PRIVATE ${app_sources})
target_include_directories(app PRIVATE /root/zref/nrf/include)
target_compile_definitions(app PRIVATE CONFIG_RADIO_TEST_RX_TIMEOUT=100 CONFIG_RADIO_TEST_POWER_CONTROL_AUTOMATIC=0)
target_link_options(app PRIVATE -Wl,--unresolved-symbols=ignore-all)
zephyr_ld_options(-Wl,--unresolved-symbols=ignore-all)
