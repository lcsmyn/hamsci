"""Self-test of the fieldtest counters on a bare RP2350-Zero (MicroPython).

    python run.py "bare_selftest.run()"

ONLY for a board with nothing connected to GP4, GP6 and GP7: it drives those
pins. It refuses to run if an Si5351 answers on I2C1, which means this is the
transmit board.

The board makes its own test signals from the system clock: 10 MHz on GP6 and
12.5 MHz on GP4 by PWM, and a "PPS" on GP7 from a PIO program, one pulse every
250 000 000 system clocks. Counted between those pulses the answers are known
exactly, so this checks the PPS-gated counters to the count; the timer-gated
ones are checked to their 10 ppm.
"""

import machine
import rp2
from machine import PWM, Pin

import fieldtest as ft

_SM_GEN = 8  # on PIO2, away from the counters
SIGNALS = {6: 10_000_000, 4: 12_500_000}  # GPIO: Hz, both exact divisions of 250 MHz


@rp2.asm_pio(set_init=rp2.PIO.OUT_LOW)
def _pps_gen():
    # High for N + 3 clocks and low for N + 3, N from the TX FIFO.
    pull()
    wrap_target()
    mov(x, osr)
    set(pins, 1)
    label("high")
    jmp(x_dec, "high")
    mov(x, osr)
    set(pins, 0)
    label("low")
    jmp(x_dec, "low")
    wrap()


def run():
    i2c, pins = ft.find_si5351(quiet=True)
    if i2c is not None:
        print("an Si5351 answers on I2C1: this is the transmit board, not running")
        return False
    ft.set_sysclk()
    hz = machine.freq()

    gen = rp2.StateMachine(_SM_GEN, _pps_gen, set_base=Pin(ft.PPS_PIN))
    gen.put(hz // 2 - 3)  # one rising edge every hz system clocks
    gen.active(1)
    pwms = [PWM(Pin(p), freq=f, duty_u16=32768) for p, f in SIGNALS.items()]
    ft._keep.update(list(SIGNALS) + [ft.PPS_PIN])

    failed = []

    def check(ok, text):
        print("  %s %s" % ("ok  " if ok else "FAIL", text))
        if not ok:
            failed.append(text)

    try:
        got = ft.measure_sysclk()
        check(abs(got - hz) < hz // 50_000, "system clock by the timer: %d Hz" % got)

        counts = ft.sysclk_pps(3)
        check(counts is not None and all(abs(c - hz) <= 6 for c in counts),
              "system clock per test PPS: %s (exact is %d, less 4)" % (counts, hz))

        pins = sorted(SIGNALS)
        counts = ft.pps_counts(pins, 4)
        for i, p in enumerate(pins):
            want = SIGNALS[p]
            check(counts is not None and all(abs(c - want) <= 1 for c in counts[i]),
                  "GP%d edges per test PPS: %s (exact is %d)" % (p, counts and counts[i], want))
            got = ft.count_pps(p)
            check(got is not None and abs(got - want) <= 1, "GP%d count_pps: %s Hz" % (p, got))
            got = ft.count_timed(p)
            check(abs(got - want) < want // 50_000, "GP%d by the timer: %d Hz" % (p, got))
            pct = ft.duty(p) * 100
            # 10 MHz is 25 system clocks a period, so its PWM is high for 12 or 13
            check(47 < pct < 53, "GP%d duty cycle: %.1f %%" % (p, pct))

        for p in pwms:
            p.deinit()
        Pin(6, Pin.IN, Pin.PULL_DOWN)
        check(ft.pps_counts([6]) is None, "no clock on GP6: pps_counts gives None")
        got = ft.count_timed(6)
        check(got == 0, "no clock on GP6: %d edges by the timer" % got)
        gen.active(0)
        Pin(ft.PPS_PIN, Pin.IN, Pin.PULL_DOWN)
        check(ft.sysclk_pps() is None, "no PPS: sysclk_pps gives None")
    finally:
        gen.active(0)
        for p in pwms:
            p.deinit()
        for p in list(SIGNALS) + [ft.PPS_PIN]:
            Pin(p, Pin.IN)
        ft._keep.clear()
    print("bare self-test: %s" % ("%d FAILED" % len(failed) if failed else "all passed"))
    return not failed
