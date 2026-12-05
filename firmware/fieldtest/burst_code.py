"""The beacons' once-a-minute burst as numbers (MicroPython; also runs on a PC).

See docs/plans/reference_link.md: 127 chips of a maximal-length sequence at
128 chips/s, rectangular, the carrier inverted where a chip is -1.

The chips are timed by counting the carrier's own cycles. One chip is
f / 128 cycles, which is not a whole number (79101.5625 at 10.125 MHz,
141601.5625 at 18.125 MHz), so chip j starts at carrier cycle
round(j f / 128): each chip is one of two lengths a cycle apart, and no
chip edge is more than half a cycle from where it should be.
"""

from array import array

CHIP_RATE = 128
TAPS = {"30m": (7, 3), "17m": (7, 3, 2, 1)}  # x^7 + x^3 + 1 and x^7 + x^3 + x^2 + x + 1


def mls(taps):
    """One period of the sequence, a list of 0 and 1: 1 where the carrier is inverted.

    The same sequence as wwvdsp.dsp.code.mls (its chip is -1 where this is 1).
    """
    n = max(taps)
    length = (1 << n) - 1
    a = [1] * (length + n)
    inner = [t for t in taps if t < n]
    for k in range(length):
        v = a[k]
        for t in inner:
            v ^= a[k + t]
        a[k + n] = v
    return a[:length]


def chip_starts(carrier_hz, chips, chip_rate=CHIP_RATE):
    """Carrier cycle at which each chip starts, and the cycle the last one ends: chips + 1 ints."""
    return [(2 * j * carrier_hz + chip_rate) // (2 * chip_rate) for j in range(chips + 1)]


def chip_cycles(carrier_hz, chips, chip_rate=CHIP_RATE):
    """Length of each chip in carrier cycles."""
    s = chip_starts(carrier_hz, chips, chip_rate)
    return [b - a for a, b in zip(s, s[1:])]


def burst_words(bits, cycles, normal, inverted):
    """The words the PIO chip engine takes (beacon.py), one per chip and one to finish.

    Each word is the two XOR B levels in its low two bits and, above them, the
    chip's length in carrier cycles less 2 (the engine's own two cycles). The
    last word puts the levels back to normal with a length field of 0, which
    ends the burst.
    """
    if len(bits) != len(cycles) or min(cycles) < 3:
        raise ValueError("one length of 3 cycles or more per chip")
    words = array("I", [((n - 2) << 2) | (inverted if b else normal) for b, n in zip(bits, cycles)])
    words.append(normal)
    return words


def rising_edges(bits, cycles, normal, inverted, bit):
    """Carrier cycles between successive rising edges of one XOR B pin during a burst.

    bit: 0 or 1, the pin's place in the two-bit levels. For checking the
    engine with an edge counter gated by that pin.
    """
    level = (normal >> bit) & 1
    at, edges = 0, []
    for b, n in zip(list(bits) + [0], list(cycles) + [0]):
        new = ((inverted if b else normal) >> bit) & 1
        if new and not level:
            edges.append(at)
        level = new
        at += n
    return [b - a for a, b in zip(edges, edges[1:])]


def rmc_time(line):
    """(hour, minute, second) of UTC from an NMEA RMC sentence (bytes), or None.

    None unless the checksum is right, the receiver marks the fix valid (A)
    and the time is a whole second.
    """
    line = line.strip()
    if line[:1] != b"$" or line[3:6] != b"RMC" or line[-3:-2] != b"*":
        return None
    check = 0
    for c in line[1:-3]:
        check ^= c
    try:
        if check != int(line[-2:], 16):
            return None
        fields = line[1:-3].split(b",")
        t = fields[1]
        if fields[2] != b"A" or len(t) < 6 or t[6:].strip(b".0"):
            return None
        return int(t[0:2]), int(t[2:4]), int(t[4:6])
    except (ValueError, IndexError):
        return None
