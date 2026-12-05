#!/usr/bin/env python3
"""Make MicroPython's Pico 2 firmware start on a Waveshare RP2350-Zero.

    python make_firmware.py RPI_PICO2-20260824-v1.29.0.uf2 out.uf2

The official RPI_PICO2 build (micropython.org/download/RPI_PICO2) reads the
flash at half the system clock, 75 MHz. On the RP2350-Zero the flash fails
at 75 MHz and above and works at 67 MHz and below (measured), so that build
never starts, and a build limited only at 150 MHz hangs on a flash write at
250 MHz. This changes three constants, nine bytes, and nothing else:

  - MicroPython's flash clock limit, 75 MHz -> 50 MHz (two constants, in
    rp2_flash_set_timing_internal). The divider follows the system clock.
  - The SDK's start-up flash timing, system clock / 2 -> / 5, which is also
    in force briefly after every flash write: 50 MHz at 250 MHz.

A build from source with these settings (PICO_FLASH_SPI_CLKDIV, and
MICROPY_HW_FLASH_MAX_FREQ) would be the same thing done properly.
"""

import struct
import sys

UF2_MAGIC = (0x0A324655, 0x9E5D5157)
OLD_LIMIT, NEW_LIMIT = 75_000_000, 50_000_000
DIRECT_CSR_INIT = 0x07800041  # the word before the start-up timing in the SDK's boot2
OLD_TIMING, NEW_TIMING = 0x40000202, 0x40000205  # cooldown 1, RX delay 2, divider 2 -> 5


def patch(uf2):
    """Return the patched copy of an official RPI_PICO2 UF2 (bytes)."""
    out = bytearray(uf2)
    words = {}  # flash address -> file offset, for every 4-byte word
    for i in range(0, len(uf2), 512):
        m0, m1, _, addr, size = struct.unpack_from("<5I", uf2, i)
        if (m0, m1) != UF2_MAGIC:
            raise ValueError("not a UF2 file")
        for k in range(0, size, 4):
            words[addr + k] = i + 32 + k

    def word(addr):
        return struct.unpack_from("<I", uf2, words[addr])[0] if addr in words else None

    limits = [a for a in words if word(a) == OLD_LIMIT - 1 and word(a + 4) == OLD_LIMIT]
    timings = [a for a in words if word(a) == OLD_TIMING and word(a - 4) == DIRECT_CSR_INIT]
    if len(limits) != 1 or len(timings) != 1:
        raise ValueError(
            "expected one flash limit and one start-up timing, found %d and %d: "
            "not the firmware this was written for" % (len(limits), len(timings))
        )
    struct.pack_into("<I", out, words[limits[0]], NEW_LIMIT - 1)
    struct.pack_into("<I", out, words[limits[0] + 4], NEW_LIMIT)
    struct.pack_into("<I", out, words[timings[0]], NEW_TIMING)
    return bytes(out)


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src = open(sys.argv[1], "rb").read()
    out = patch(src)
    open(sys.argv[2], "wb").write(out)
    print("%s: %d bytes changed" % (sys.argv[2], sum(a != b for a, b in zip(src, out))))


if __name__ == "__main__":
    main()
