#!/bin/sh
# Cross-compile plutoddc for the PlutoSky (ARM Cortex-A9, static, musl).
# Needs only uv: the zig compiler comes from the "ziglang" package.
set -e
cd "$(dirname "$0")"
uv run -q --with ziglang python -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a9 -mfpu=neon \
    -O3 -ffast-math -static -s -pthread -Wall -Wextra -o plutoddc plutoddc.c -lm
ls -l plutoddc
