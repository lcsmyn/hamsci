"""Is the Si5351 still alive? A check that needs no reference clock (MicroPython).

    python run.py --port /dev/cu.usbmodem1101 "si5351_alive.run()"

For a Pico wired to the Si5351 alone: I2C (SDA GP2, SCL GP3) and, if they are
still connected, CLK0 -> GP6, CLK1 -> GP5, CLK2 -> GP4. The Pico's pins are
inputs throughout; nothing is driven into the Si5351 but I2C.

What it can show without a reference:
  1. the chip answers on I2C and has finished its start-up;
  2. its registers hold what is written (35 registers, 5 patterns);
  3. its status flags, read and reported (with no reference it cannot lock);
  4. each output driver can pull its pin low, pull it high and let it go
     (the "disable state" of register 24), read on the Pico's pins;
  5. whether anything comes out when the outputs are enabled, counted
     against the Pico's own crystal (reported only: with no reference the
     frequency means nothing).

What it cannot show: that the PLLs lock and the frequencies are right. That
needs a reference on XA.
"""

import time

from machine import Pin

import fieldtest as ft
from si5351 import ADDR, Si5351, _int_params

CLK_PIN = {0: 6, 1: 5, 2: 4}
# Registers whose eight bits are all parameter bits (AN619): PLL A, PLL B,
# and the dividers of CLK0..2, without the byte that holds the R divider.
_FULL = [r for base in (26, 34, 42, 50, 58) for r in range(base, base + 8) if r != base + 2]
_PATTERNS = (0x00, 0xFF, 0x55, 0xAA)


class _Tally:
    def __init__(self):
        self.failed = 0

    def check(self, ok, text):
        print("  %s  %s" % ("ok  " if ok else "FAIL", text))
        self.failed += 0 if ok else 1
        return ok

    def info(self, text):
        print("  --    %s" % text)


def _levels(pin, pull):
    """The pin read 5 times with the given pull: 0, 1, or None if the reads differ."""
    p = Pin(pin, Pin.IN, pull)
    time.sleep_ms(5)
    seen = set()
    for _ in range(5):
        seen.add(p.value())
        time.sleep_ms(2)
    return seen.pop() if len(seen) == 1 else None


def _status_text(s):
    names = ((0x80, "SYS_INIT"), (0x40, "PLL B unlocked"), (0x20, "PLL A unlocked"),
             (0x10, "no CLKIN"), (0x08, "no signal on XA/XB"))
    flags = [n for bit, n in names if s & bit]
    return "0x%02x (%s; revision %d)" % (s, ", ".join(flags) if flags else "no flag", s & 3)


def run():
    """Run the check and print the result. Returns True if nothing failed."""
    t = _Tally()

    print("1. I2C")
    i2c, pins = ft.find_si5351(quiet=True)
    if not t.check(i2c is not None, "the chip answers at address 0x60"):
        print("   nothing more can be tested: check the supply, SDA (GP2), SCL (GP3) and the pull-ups")
        return False
    t.info("on SDA GP%d, SCL GP%d, %d Hz; devices on the bus: %s" % (
        pins[0], pins[1], ft.I2C_HZ, [hex(a) for a in i2c.scan()]))
    si = Si5351(i2c, ref=ft.REF_HZ, src="xtal")

    def w(reg, value):
        i2c.writeto_mem(ADDR, reg, value if isinstance(value, bytes) else bytes([value]))

    errors = 0
    for _ in range(200):
        try:
            si.r(0)
        except OSError:
            errors += 1
    t.check(errors == 0, "200 reads of register 0 without a bus error (%d errors)" % errors)

    print("2. Start-up and status")
    s = si.r(0)
    for _ in range(200):
        if not s & 0x80:
            break
        time.sleep_ms(5)
        s = si.r(0)
    if not t.check(not s & 0x80, "system initialization finished"):
        print("   the chip stays in SYS_INIT: stopping here")
        return False
    t.info("register 0 = %s" % _status_text(s))
    t.info("register 1 (latched) = 0x%02x" % si.r(1))

    print("3. Registers hold what is written")
    w(3, 0xFF)  # outputs disabled and powered down while the parameters hold nonsense
    for reg in range(16, 24):
        w(reg, 0x80)
    bad = []
    for pattern in _PATTERNS:
        for reg in _FULL:
            w(reg, pattern)
        for reg in _FULL:
            got = si.r(reg)
            if got != pattern:
                bad.append((reg, pattern, got))
    for reg in _FULL:  # a different value in each, to catch one register answering for another
        w(reg, (reg * 7 + 3) & 0xFF)
    for reg in _FULL:
        got = si.r(reg)
        if got != (reg * 7 + 3) & 0xFF:
            bad.append((reg, (reg * 7 + 3) & 0xFF, got))
    t.check(not bad, "%d registers, 5 patterns each: %d wrong%s" % (
        len(_FULL), len(bad), "" if not bad else " (register, wrote, read): %s" % bad[:6]))
    t.check(si.r(3) == 0xFF and [si.r(r) for r in range(16, 24)] == [0x80] * 8,
            "the output control registers kept their values meanwhile")
    for base, a in ((26, 81), (34, 87), (42, 80), (50, 80), (58, 48)):
        w(base, _int_params(a))  # sane parameters again
    if bad:
        print("   register faults: stopping here")
        return False

    print("4. Output drivers, static (register 24, outputs disabled)")
    w(15, 0x00)
    w(183, 0xD2)
    for clk in range(3):
        w(16 + clk, 0x4C | (0x20 if clk == 2 else 0))  # powered up, own divider, 2 mA
    w(177, 0xAC)
    time.sleep_ms(50)
    wired = []
    for clk in range(3):
        pin = CLK_PIN[clk]
        res = {}
        for name, code in (("low", 0), ("high", 1), ("released", 2)):
            w(24, code << (2 * clk))
            time.sleep_ms(20)
            res[name] = (_levels(pin, Pin.PULL_UP), _levels(pin, Pin.PULL_DOWN))
        w(24, 0)
        Pin(pin, Pin.IN, None)
        text = "CLK%d on GP%d: set low reads %s, set high reads %s, released reads %s (pull-up, pull-down)" % (
            clk, pin, res["low"], res["high"], res["released"])
        if res["low"] == (0, 0) and res["high"] == (1, 1) and res["released"] == (1, 0):
            t.check(True, text)
            wired.append(clk)
        elif res["low"] == res["high"] == res["released"] == (1, 0):
            t.info(text)
            t.info("  GP%d only follows the Pico's own pull: no wire to CLK%d, or the output does nothing" % (pin, clk))
        else:
            t.check(False, text)
    if not wired:
        t.info("no output could be checked")

    print("5. Outputs enabled, no reference (reported only)")
    w(3, 0xF8)
    time.sleep_ms(300)
    t.info("register 0 = %s" % _status_text(si.r(0)))
    for clk in range(3):
        hz = ft.count_timed(CLK_PIN[clk], 1)
        t.info("CLK%d on GP%d: %d edges in one second" % (clk, CLK_PIN[clk], hz))
    si.off()
    w(24, 0)
    for pin in CLK_PIN.values():
        Pin(pin, Pin.IN, None)

    print()
    if t.failed:
        print("RESULT: %d check(s) FAILED" % t.failed)
    else:
        print("RESULT: no check failed. I2C and the registers work%s." % (
            "; output drivers checked on CLK%s" % ", CLK".join([str(c) for c in wired]) if wired else
            "; the output drivers could not be checked"))
    print("Not tested: lock and frequency, which need a reference on XA. Outputs are off.")
    return not t.failed
