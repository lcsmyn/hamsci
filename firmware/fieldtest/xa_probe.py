"""Watch the Si5351's reference input itself, next to the two carriers (MicroPython, transmit board).

    python run.py "xa_probe.run(540)"

CLK1 goes only to the Pico (GP5), with no XOR gate on it. Its source is set
to "XTAL", which by-passes the PLLs and dividers and puts the chip's own
oscillator buffer on the pin: the 10 MHz on XA as the chip sees it
(register 17, with the XO fan-out bit of register 187). CLK0 and CLK2 stay
the carriers. All three and the system clock are counted in every GPS second.

If the carriers jump because the reference has extra edges, the reference
count is high in the same seconds, by the same fraction. If the reference
count stays clean while the carriers jump, the fault is after the buffer.
"""

import gc
import time
from array import array

import rp2
from machine import Pin

import fieldtest as ft
from si5351 import Si5351

NAMES = ("CLK0", "XA", "CLK2")
PINS = (6, 5, 4)
NOMINAL = (10_125_000, 10_000_000, 18_125_000)
_SM_XA = 2  # PIO0, with the two carrier counters
STATUS = 0xE8  # sticky bits kept: SYS_INIT, LOL_B, LOL_A, LOS_XTAL


def run(seconds=540, show=60):
    """Count for `seconds`; print disturbed seconds as they come (the first `show`), then a summary.

    Per-second data is saved on the board as xa_probe.csv. The Si5351
    outputs are switched off at the end. Returns the number of disturbed seconds.
    """
    ft.set_sysclk()
    ft.xor_b_low()
    i2c, _ = ft.find_si5351(quiet=True)
    if i2c is None:
        print("Si5351 (0x60) not found")
        return None
    si = Si5351(i2c, ref=ft.REF_HZ, src="xtal")
    si.setup(ft.FREQS)
    si.w(187, si.r(187) | 0x40)  # XO fan-out to the output multiplexers
    si.w(17, 0x03)  # CLK1: powered, source XTAL, 8 mA
    si.enable([0, 1, 2])
    time.sleep(1)
    print("status 0x%02x, registers read back %s" % (si.r(0), "as written" if not si.verify() else si.verify()))

    sms = ft.start_pps_counters((PINS[0], PINS[2]), sysclk=True)
    xa = rp2.StateMachine(_SM_XA, ft._edges_pps, in_base=ft._input(PINS[1]), jmp_pin=ft._input(ft.PPS_PIN))
    xa.active(1)
    order = [sms[0], xa, sms[1], sms[2]]  # CLK0, XA, CLK2, system clock
    width = 5  # three counts, system clock, sticky status
    store = array("I", bytes(4 * width * seconds))
    n, shown, first = 0, 0, True
    base = None  # the first whole second's counts, for the live lines only
    last = time.ticks_ms()
    try:
        while n < seconds:
            if min([sm.rx_fifo() for sm in order]):
                c = [ft.pps_word(sm) for sm in order]
                c[3] *= 2
                last = time.ticks_ms()
                sticky = si.r(1) & STATUS
                if sticky:
                    si.clear_sticky()
                if first:
                    first = False
                    continue
                k = width * n
                for i in range(4):
                    store[k + i] = c[i]
                store[k + 4] = sticky
                if base is None and not sticky:
                    base = c
                elif base and (sticky or max([abs(c[i] - base[i]) for i in range(3)]) > 3) and shown < show:
                    shown += 1
                    print("  second %4d: %s%s" % (n, "  ".join(
                        ["%s %+d" % (NAMES[i], c[i] - base[i]) for i in range(3)]),
                        "  status 0x%02x" % sticky if sticky else ""))
                n += 1
            elif time.ticks_diff(time.ticks_ms(), last) > 3500:
                print("counts stopped after %d s: no PPS, or one of the three clocks is missing" % n)
                break
    finally:
        ft.stop_counters(sms)
        xa.active(0)
        si.off()
    if not n:
        return None

    gc.collect()
    with open("xa_probe.csv", "w") as f:
        f.write("CLK0,XA,CLK2,sysclk,sticky\n")
        for k in range(0, width * n, width):
            f.write("%d,%d,%d,%d,%d\n" % tuple(store[k:k + 5]))
    med = [sorted([store[width * j + i] for j in range(n)])[n // 2] for i in range(4)]
    print("\n%d seconds:" % n)
    for i in range(3):
        col = [store[width * j + i] - med[i] for j in range(n)]
        print("  %-4s median %d Hz (%+.3f ppm), range %+d/%+d, %d seconds more than 2 from the median" % (
            NAMES[i], med[i], (med[i] - NOMINAL[i]) * 1e6 / NOMINAL[i], min(col), max(col),
            len([v for v in col if abs(v) > 2])))
    both = carriers = ref = flagged = 0
    sxx = sxy = 0.0
    for j in range(n):
        d = [store[width * j + i] - med[i] for i in range(3)]
        car = abs(d[0]) > 2 or abs(d[2]) > 2
        r = abs(d[1]) > 2
        both += car and r
        carriers += car and not r
        ref += r and not car
        flagged += 1 if store[width * j + 4] else 0
        if car or r:
            x, y = d[1] * 1e6 / NOMINAL[1], d[0] * 1e6 / NOMINAL[0]  # ppm: reference, CLK0
            sxx += x * x
            sxy += x * y
    print("  disturbed seconds: carriers and reference together %d, carriers only %d, reference only %d" % (
        both, carriers, ref))
    if sxx:
        print("  in those seconds, CLK0's error is %.2f times the reference's (1.00 if the carrier only follows it)"
              % (sxy / sxx))
    print("  seconds with a status flag: %d" % flagged)
    print("outputs off; per-second data in xa_probe.csv on the board")
    return both + carriers + ref


def ab(phase_s=15, cycles=3, clk1=0x03):
    """Does the pass-through output itself disturb the carriers? Switch it off and on and compare.

    The carriers are programmed once and not touched again. Phases of
    `phase_s` seconds alternate between CLK1 powered down and CLK1 on with
    register 17 = clk1 (0x03: the XTAL pass-through at 8 mA; 0x00: at 2 mA).
    Prints each phase's carrier counts less the clean values. The second in
    which the switch is made is left out.
    """
    ft.set_sysclk()
    ft.xor_b_low()
    i2c, _ = ft.find_si5351(quiet=True)
    if i2c is None:
        print("Si5351 (0x60) not found")
        return None
    si = Si5351(i2c, ref=ft.REF_HZ, src="xtal")
    si.setup(ft.FREQS)
    si.w(187, si.r(187) | 0x40)
    time.sleep(1)
    clean = (10_124_997, 18_124_994)  # the carriers on this reference, from the clean runs
    sms = ft.start_pps_counters((PINS[0], PINS[2]), sysclk=True)
    out = []
    try:
        for phase in range(2 * cycles):
            on = phase % 2 == 1
            if on:
                si.w(17, clk1)
                si.enable([0, 1, 2])
            else:
                si.enable([0, 2])
                si.w(17, 0x80)
            si.clear_sticky()
            rows, skip, last = [], 2, time.ticks_ms()
            while len(rows) < phase_s and time.ticks_diff(time.ticks_ms(), last) < 3500:
                if min([sm.rx_fifo() for sm in sms]):
                    c = [ft.pps_word(sm) for sm in sms]
                    last = time.ticks_ms()
                    if skip:
                        skip -= 1
                    else:
                        rows.append((c[0] - clean[0], c[1] - clean[1]))
            sticky = si.r(1) & STATUS
            d0 = sorted([r[0] for r in rows])
            d2 = sorted([r[1] for r in rows])
            if not rows:
                print("no counts")
                break
            print("  CLK1 %s: CLK0 %+d to %+d Hz (median %+d)   CLK2 %+d to %+d Hz (median %+d)%s" % (
                "ON " if on else "off", d0[0], d0[-1], d0[len(d0) // 2], d2[0], d2[-1], d2[len(d2) // 2],
                "   status 0x%02x" % sticky if sticky else ""))
            out.append((on, d0[len(d0) // 2], d2[len(d2) // 2]))
    finally:
        ft.stop_counters(sms)
        si.off()
    print("outputs off")
    return out
