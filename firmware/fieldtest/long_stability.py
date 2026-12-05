"""Five-hour frequency stability test of the two carriers (MicroPython, transmit board).

    python run.py "long_stability.run()"     # from the PC; Ctrl-C stops it
    python run.py "long_stability.run(hours=0.5, report_s=300, drive_ma=2, xa=True)"

or, at the board's REPL: import long_stability; long_stability.run()

Programs the Si5351 once (10.125 MHz on CLK0, 18.125 MHz on CLK2), then
counts both carriers and the system clock between GPS PPS edges, every
second. Every 10 minutes it prints one line and appends it to
stability_log.txt on the board, so the record survives a lost USB link:

    mean, lowest and highest frequency of each carrier in those 10 minutes
    jumps      seconds in which a carrier moved more than 3 Hz from the second before
    ratio      seconds in which the two carriers disagree with each other
               (they should be exactly 145 : 81): one PLL slipped
    pps        seconds in which the PPS itself moved (seen on the system clock)
    lock lost  seconds in which the Si5351 flagged a loss of lock or reference
    no count   times no count came for 3 s: no PPS, or a carrier stopped

A jump with "pps" is the GPS; with "ratio" it is one PLL; with neither it is
common to both carriers: the 10 MHz reference. An oscillator still warming
up after power-on drifts, and shows as jumps at first.

With xa=True, CLK1 (GP5, no XOR gate on it) carries the chip's own
oscillator buffer, the 10 MHz reference as the chip sees it, and is counted
and reported too ("ref jumps": seconds in which it moved more than 3 Hz).
drive_ma sets every output's drive strength.

The XOR B inputs are held low, so nothing is transmitted. Ctrl-C stops the
test at any time: it then prints the part block and the totals, and switches
the Si5351 outputs off, as it does after the five hours.
"""

import time

import fieldtest as ft
from si5351 import Si5351

HOURS = 5
REPORT_S = 600
# name, GPIO, nominal Hz. The carriers are always first and last.
CARRIERS = (("CLK0", 6, 10_125_000), ("CLK2", 4, 18_125_000))
XA = ("XA", 5, 10_000_000)
_SM_XA = 2  # PIO0, with the carriers' counters
JUMP_HZ = 3
PPS_JUMP_CLOCKS = 50  # 0.2 us in a second
LOG = "stability_log.txt"


def _new(k=2):
    return {"n": 0, "sum": [0] * k, "min": [None] * k, "max": [None] * k,
            "jumps": 0, "ref": 0, "ratio": 0, "pps": 0, "unlock": 0, "gaps": 0, "i2c": 0}


def _line(label, s, chans=CARRIERS):
    """One report line from a block of statistics."""
    if not s["n"]:
        return "%s | no counts | no count %d" % (label, s["gaps"])
    parts = [label]
    for i, (name, _, nominal) in enumerate(chans):
        hundredths = s["sum"][i] * 100 // s["n"]  # mean in 0.01 Hz, in integers
        mean = (hundredths + 50) // 100
        ppb = (s["sum"][i] - s["n"] * nominal) * 1_000_000_000 // (s["n"] * nominal)
        parts.append("%s %d.%02d Hz (%+.3f ppm) %+d/%+d Hz" % (
            name, hundredths // 100, hundredths % 100, ppb / 1000, s["min"][i] - mean, s["max"][i] - mean))
    parts.append("jumps %d  %sratio %d  pps %d  lock lost %d s  no count %d%s" % (
        s["jumps"], "ref jumps %d  " % s["ref"] if len(chans) == 3 else "",
        s["ratio"], s["pps"], s["unlock"], s["gaps"],
        "  i2c errors %d" % s["i2c"] if s["i2c"] else ""))
    return " | ".join(parts)


def _say(text):
    print(text)
    try:
        with open(LOG, "a") as f:
            f.write(text + "\n")
    except OSError:
        pass


def _add(total, block):
    for key in ("n", "jumps", "ref", "ratio", "pps", "unlock", "gaps", "i2c"):
        total[key] += block[key]
    for i in range(len(block["sum"])):
        total["sum"][i] += block["sum"][i]
        for key, pick in (("min", min), ("max", max)):
            if block[key][i] is not None:
                total[key][i] = block[key][i] if total[key][i] is None else pick(total[key][i], block[key][i])


def run(hours=HOURS, report_s=REPORT_S, drive_ma=8, xa=False):
    chans = (CARRIERS[0], XA, CARRIERS[1]) if xa else CARRIERS
    k = len(chans)
    ft.set_sysclk()
    ft.xor_b_low()
    i2c, _ = ft.find_si5351(quiet=True)
    if i2c is None:
        print("Si5351 (0x60) not found")
        return
    si = Si5351(i2c, ref=ft.REF_HZ, src="xtal")
    si.setup(ft.FREQS, drive_ma)
    if xa:
        si.w(187, si.r(187) | 0x40)  # XO fan-out to the output multiplexers
        si.w(17, {2: 0, 4: 1, 6: 2, 8: 3}[drive_ma])  # CLK1: powered, source XTAL
        si.enable([0, 1, 2])
    time.sleep(1)
    mask = si._fault_mask()
    sms = ft.start_pps_counters((CARRIERS[0][1], CARRIERS[1][1]), sysclk=True)
    if xa:
        import rp2

        sm_xa = rp2.StateMachine(_SM_XA, ft._edges_pps, in_base=ft._input(XA[1]), jmp_pin=ft._input(ft.PPS_PIN))
        sm_xa.active(1)
        sms = [sms[0], sm_xa, sms[1], sms[2]]  # in the order of chans, the system clock last

    total, block = _new(k), _new(k)
    prev = None  # the second before: a count per channel and the system clock, or None after a gap
    skip = True  # the first count after starting, or after a gap, is not a whole second
    in_gap = False
    start = last = time.ticks_ms()
    next_report = report_s
    _say("stability test: %d min, a line every %d min, drive %d mA%s; status at the start 0x%02x" % (
        hours * 60, report_s // 60, drive_ma, ", reference on CLK1" if xa else "", si.r(0)))
    try:
        while time.ticks_diff(time.ticks_ms(), start) < int(hours * 3_600_000):
            now = time.ticks_ms()
            if min([sm.rx_fifo() for sm in sms]):
                c = [ft.pps_word(sm) for sm in sms]
                last, in_gap = now, False
                try:
                    if si.r(1) & mask:
                        si.clear_sticky()
                        if not skip:
                            block["unlock"] += 1
                except OSError:
                    block["i2c"] += 1
                if skip:
                    skip = False
                else:
                    block["n"] += 1
                    for i in range(k):
                        block["sum"][i] += c[i]
                        block["min"][i] = c[i] if block["min"][i] is None else min(block["min"][i], c[i])
                        block["max"][i] = c[i] if block["max"][i] is None else max(block["max"][i], c[i])
                    if abs(145 * c[0] - 81 * c[k - 1]) > 145 + 81:
                        block["ratio"] += 1
                    if prev is not None:
                        if max(abs(c[0] - prev[0]), abs(c[k - 1] - prev[k - 1])) > JUMP_HZ:
                            block["jumps"] += 1
                        if xa and abs(c[1] - prev[1]) > JUMP_HZ:
                            block["ref"] += 1
                        if abs(c[k] - prev[k]) > PPS_JUMP_CLOCKS // 2:  # two clocks a count
                            block["pps"] += 1
                    prev = c
            elif time.ticks_diff(now, last) > 3000:
                if not in_gap:
                    _say("%5d min: no count for 3 s (no PPS, or a carrier stopped)" % (
                        time.ticks_diff(now, start) // 60000))
                block["gaps"] += 1
                last, in_gap, skip, prev = now, True, True, None
            if time.ticks_diff(now, start) >= next_report * 1000:
                _say(_line("%5d min" % (next_report // 60), block, chans))
                _add(total, block)
                block = _new(k)
                next_report += report_s
    except KeyboardInterrupt:
        _say("stopped by Ctrl-C")
    finally:
        ft.stop_counters(sms)
        minutes = time.ticks_diff(time.ticks_ms(), start) // 60000
        if block["n"] or block["gaps"]:
            _say(_line("%5d min" % minutes, block, chans) + "  (part block)")
            _add(total, block)
        _say(_line("total %d min" % minutes, total, chans))
        try:
            si.off()
        except OSError:
            pass
        print("Si5351 outputs off; the lines are also in %s on the board" % LOG)
