"""The beacons' once-a-minute burst as numbers (MicroPython; also runs on a PC).

See docs/plans/reference_link.md: 127 chips of a maximal-length sequence at
128 chips/s, rectangular, the carrier inverted where a chip is -1.

The chips are timed by counting the carrier's own cycles. One chip is
f / 128 cycles, which is not a whole number (79101.5625 at 10.125 MHz,
141369.05 at 380/21 MHz), so chip j starts at carrier cycle
round(j f / 128): each chip is one of two lengths a cycle apart, and no
chip edge is more than half a cycle from where it should be.

A carrier that is not a whole number of hertz is given as a fraction,
carrier_hz / den: 380_000_000 / 21 for 10 MHz * 76 / 42.
"""

from array import array

CHIP_RATE = 128
# x^7 + x^3 + 1 for the lower beacon and x^7 + x^3 + x^2 + x + 1 for the upper, whichever band it is on
TAPS = {"30m": (7, 3), "17m": (7, 3, 2, 1), "15m": (7, 3, 2, 1)}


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


def chip_starts(carrier_hz, chips, chip_rate=CHIP_RATE, den=1):
    """Carrier cycle at which each chip starts, and the cycle the last one ends: chips + 1 ints.

    The carrier is carrier_hz / den hertz.
    """
    return [(2 * j * carrier_hz + chip_rate * den) // (2 * chip_rate * den) for j in range(chips + 1)]


def chip_cycles(carrier_hz, chips, chip_rate=CHIP_RATE, den=1):
    """Length of each chip in carrier cycles. The carrier is carrier_hz / den hertz."""
    s = chip_starts(carrier_hz, chips, chip_rate, den)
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


def rmc_date(line):
    """(year, month, day) of UTC from an NMEA RMC sentence that rmc_time() accepts, or None."""
    if rmc_time(line) is None:
        return None
    try:
        d = line.strip()[1:-3].split(b",")[9]
        if len(d) != 6:
            return None
        return 2000 + int(d[4:6]), int(d[2:4]), int(d[0:2])
    except (ValueError, IndexError):
        return None


# -- the station identification in Morse code ---------------------------------

MORSE = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.", "H": "....",
    "I": "..", "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.", "O": "---", "P": ".--.",
    "Q": "--.-", "R": ".-.", "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-",
    "Y": "-.--", "Z": "--..", "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-",
    "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.", "/": "-..-.",
}


def morse_elements(text):
    """text as [(key down, length in dot units)]: dot 1, dash 3, 1 within a letter, 3 between letters, 7 for a space.

    Starts and ends with 7 units of key up, so that the first and last
    elements stand clear of the carrier before and after.
    """
    out = [(False, 7)]
    for word in text.upper().split():
        for ch in word:
            for mark in MORSE[ch]:  # KeyError for a character with no code here
                out.append((True, 1 if mark == "." else 3))
                out.append((False, 1))
            out[-1] = (False, 3)
        out[-1] = (False, 7)
    if len(out) == 1:
        raise ValueError("nothing to send")
    return out


def morse_words(text, carrier_hz, normal, wpm=15, den=1):
    """The chip engine's words (beacon.py) that key the carrier on and off with text in Morse code.

    Key up is both XOR B inputs low, which gives no output; key down is the
    normal carrier. A dot is 1.2 / wpm seconds; each element's edge is at the
    carrier cycle nearest to its time from the start, so the lengths do not
    drift. The last word leaves the carrier on. The carrier is
    carrier_hz / den hertz.
    """
    words, units = array("I"), 0
    at = 0
    for down, n in morse_elements(text):
        units += n
        end = (12 * units * carrier_hz + 5 * wpm * den) // (10 * wpm * den)  # round(units * 1.2 / wpm * f)
        words.append(((end - at - 2) << 2) | (normal if down else 0))
        at = end
    words.append(normal)
    return words


def morse_seconds(text, wpm=15):
    """How long morse_words() keys for, in seconds."""
    return sum([n for _, n in morse_elements(text)]) * 1.2 / wpm


# -- the station identification in PSK31 ---------------------------------------

# Varicode (G3PLX), as in fldigi's pskvaricode.cxx: the characters a call sign needs.
VARICODE = {
    " ": "1", "/": "110101111", "-": "110101", "0": "10110111", "1": "10111101", "2": "11101101",
    "3": "11111111", "4": "101110111", "5": "101011011", "6": "101101011", "7": "110101101", "8": "110101011",
    "9": "110110111", "A": "1111101", "B": "11101011", "C": "10101101", "D": "10110101", "E": "1110111",
    "F": "11011011", "G": "11111101", "H": "101010101", "I": "1111111", "J": "111111101", "K": "101111101",
    "L": "11010111", "M": "10111011", "N": "11011101", "O": "10101011", "P": "11010101", "Q": "111011101",
    "R": "10101111", "S": "1101111", "T": "1101101", "U": "101010111", "V": "110110101", "W": "101011101",
    "X": "101110101", "Y": "101111011", "Z": "1010101101",
}
PSK31_SYMBOL_S = 0.032  # 31.25 symbols a second


def psk31_bits(text, preamble=32):
    """text as PSK31 bits: 0 = the carrier's phase reverses for this symbol, 1 = it stays.

    `preamble` zeros first (a reversal every symbol, for the receiving
    program to find the signal), then each character's Varicode and the two
    zeros that end a character. One more zero if needed, so that the
    reversals are even in number and the carrier ends as it began.
    KeyError for a character not in VARICODE.
    """
    text = text.upper().strip()
    if not text:
        raise ValueError("nothing to send")
    bits = [0] * preamble
    for ch in text:
        bits += [int(c) for c in VARICODE[ch]] + [0, 0]
    if bits.count(0) % 2:
        bits.append(0)
    return bits


def psk31_runs(bits):
    """[(inverted, symbols)]: the stretches of one phase that the bits give, from a normal carrier."""
    runs, inverted = [], False
    for b in bits:
        if not b:
            inverted = not inverted
            runs.append([inverted, 0])
        elif not runs:
            runs.append([inverted, 0])
        runs[-1][1] += 1
    return [(r[0], r[1]) for r in runs]


def psk31_words(text, carrier_hz, normal, inverted, den=1, preamble=32):
    """The chip engine's words (beacon.py) that send text in PSK31 by reversing the carrier.

    Hard-keyed BPSK at 31.25 symbols/s through the XOR gates: the carrier is
    never off. Symbol k starts at the carrier cycle nearest to k * 32 ms from
    the start, so the symbols do not drift. One word for each stretch of one
    phase; the last word leaves the carrier normal. The carrier is
    carrier_hz / den hertz.
    """
    runs = psk31_runs(psk31_bits(text, preamble))
    while runs and not runs[-1][0]:
        runs.pop()  # a normal carrier at the end needs no word
    words, k, at = array("I"), 0, 0
    for inv, n in runs:
        k += n
        end = (8 * k * carrier_hz + 125 * den) // (250 * den)  # round(k * 0.032 * f)
        words.append(((end - at - 2) << 2) | (inverted if inv else normal))
        at = end
    words.append(normal)
    return words


def psk31_seconds(text, preamble=32):
    """How long psk31_words() takes, and its longest stretch of inverted carrier, in seconds."""
    bits = psk31_bits(text, preamble)
    longest = max([n for inv, n in psk31_runs(bits) if inv])
    return len(bits) * PSK31_SYMBOL_S, longest * PSK31_SYMBOL_S
