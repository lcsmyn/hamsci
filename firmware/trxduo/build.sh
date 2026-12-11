#!/bin/sh
# Cross-compile trxrec for the TRX-Duo (ARM Cortex-A9, static, musl).
# Needs only uv: the zig compiler comes from the "ziglang" package.
set -e
cd "$(dirname "$0")"
uv run -q --with ziglang python -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a9 -mfpu=neon \
    -O3 -static -s -pthread -Wall -Wextra -o trxrec trxrec.c -lm
ls -l trxrec
