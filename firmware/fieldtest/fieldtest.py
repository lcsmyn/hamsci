"""Transmit-board field tests for the Waveshare RP2350-Zero (MicroPython).

    import fieldtest
    fieldtest.overclock()      # 1. set SYS_HZ and measure it
    fieldtest.si5351_test()    # 2. find, program and measure the Si5351
    fieldtest.run()            # both
    fieldtest.si5351_off()     # stop the carriers

Run from a PC with run.py, which copies the files to the board and calls a
test. si5351_check.py has the thorough Si5351 checks, and bare_selftest.py
checks the counters here on a board with nothing connected.

Pins (docs/plans/tx_interface.md): CLK0 -> GP6, CLK2 -> GP4, GPS PPS -> GP7,
XOR B inputs GP26..GP29, Si5351 on I2C1 (SDA GP2, SCL GP3) with its 10 MHz
reference on the crystal pins.
"""

import gc
import time

import machine
import rp2
from machine import I2C, Pin

from si5351 import Si5351

# 200 MHz (2026-12-06; 250 MHz before): the board sits in the MV89A's warmth all day, and no PIO
# program needs more: each needs over 7 system clocks to a carrier cycle, and 21.125 MHz has 9.5.
SYS_HZ = 200_000_000
REF_HZ = 10_000_000
REF_MHZ = 9_999_996_590  # the reference as counted against GPS, in millihertz (MV89A control input grounded)
CLK0_PIN, CLK2_PIN, PPS_PIN = 6, 4, 7
CLK_PINS = {0: CLK0_PIN, 2: CLK2_PIN}
XOR_B_PINS = (26, 27, 28, 29)
I2C1_PAIRS = ((2, 3), (10, 11), (14, 15), (18, 19), (22, 23))  # (SDA, SCL)
I2C_HZ = 50_000  # slow on purpose: the Si5351 is set up once (it takes 100 or 400 kbps)
FREQS = {0: 10_125_000, 2: 18_125_000}  # the bench checks' pair (whole hertz)
# The beacons' carriers, CLKn = reference * a / d (a whole, or a fraction (n, c)):
# 10.125 MHz = x81 /80 and 21.125 MHz = x(169/2) /40. On 2026-12-06 this was the
# one pair found with both carriers clean (experiments/logs/freq_survey_15m_rework2.txt);
# 18.095238 MHz = (76, 42) and the other 17 m and 15 m settings were not.
PLAN = {0: (81, 80), 2: ((169, 2), 40)}
BANDS = {0: "30m", 2: "15m"}  # the beacons' names, by output
DRIVE_MA = 2  # the carriers' drive: the carrier error grows steeply with it
# The XA load setting (register 183): 6, 8 or 10 pF. 6 since 2026-12-06 (breakout at 2.5 V): in the
# sweep and in the job 10 pF gave small errors (+1 to +2 Hz for a second) that 6 and 8 pF did not.
LOAD_PF = 6
INT_MODE = None  # the PLL integer bits: None = AN619's rule (set for even whole multipliers only), True = set for all whole ones

# State machines 0..3 are on PIO0 and 4..7 on PIO1; each PIO holds 32
# instructions, and a program stays loaded once used.
_SM_PPS = (0, 1)  # _edges_pps, one per pin measured
_SM_SYS, _SM_SPIN, _SM_EDGES, _SM_SAMPLE = 4, 5, 6, 7

_keep = set()  # pins another peripheral drives (bare_selftest): do not reconfigure


@rp2.asm_pio()
def _spin():
    # X counts down once per system clock.
    label("top")
    jmp(x_dec, "top")


@rp2.asm_pio()
def _edges():
    # X counts down once per rising edge on the in pin.
    label("top")
    wait(0, pin, 0)
    wait(1, pin, 0)
    jmp(x_dec, "top")


@rp2.asm_pio()
def _edges_pps():
    # At each rising edge of the jmp pin (the PPS), push the number of rising
    # edges on the in pin since the previous one, as 0xFFFFFFFF - count.
    # Every edge is counted in exactly one second. Good to SYS_HZ / 7 (28 MHz
    # at 200 MHz): the in pin is next looked at seven clocks after the edge
    # that ends a second.
    label("pps_low")
    jmp(pin, "pps_low")
    label("pps_high")
    jmp(pin, "second")
    jmp("pps_high")
    label("second")
    mov(x, invert(null))
    label("high")  # count while the PPS is high
    wait(0, pin, 0)
    wait(1, pin, 0)
    jmp(x_dec, "high_check")
    label("high_check")
    jmp(pin, "high")
    label("low")  # count while the PPS is low
    wait(0, pin, 0)
    wait(1, pin, 0)
    jmp(x_dec, "low_check")
    label("low_check")
    jmp(pin, "done")
    jmp("low")
    label("done")  # the PPS rose again: a second is complete
    mov(isr, x)
    push()
    jmp("second")


@rp2.asm_pio()
def _sys_pps():
    # At each rising edge of the jmp pin (the PPS), push the number of system
    # clocks since the previous one, as 0xFFFFFFFF - count, at two clocks per
    # count (less four clocks a second spent on the push).
    label("pps_low")
    jmp(pin, "pps_low")
    label("pps_high")
    jmp(pin, "second")
    jmp("pps_high")
    label("second")
    mov(x, invert(null))
    label("high")
    jmp(x_dec, "high_check")
    label("high_check")
    jmp(pin, "high")
    label("low")
    jmp(pin, "done")
    jmp(x_dec, "low")
    label("done")
    mov(isr, x)
    push()
    jmp("second")


@rp2.asm_pio(autopush=True, push_thresh=32)
def _sample():
    # Sample the in pin every system clock, 32 samples to a word.
    in_(pins, 1)


# Run on a live state machine to read X; costs it two cycles.
_MOV_ISR_X = rp2.asm_pio_encode("mov(isr, x)", 0)
_PUSH = rp2.asm_pio_encode("push()", 0)


def _input(n):
    """The Pin for a GPIO, made an input unless something else drives it."""
    return Pin(n) if n in _keep else Pin(n, Pin.IN)


def _read_x(sm):
    sm.exec(_MOV_ISR_X)
    sm.exec(_PUSH)
    return sm.get()


def _read_x_at(sm, deadline):
    """Read X when time.ticks_us() reaches deadline."""
    gc.collect()  # so that no collection lands in the wait
    _read_x(sm)  # the first read after other work is slower: discard one
    while time.ticks_diff(time.ticks_us(), deadline) < 0:
        pass
    return _read_x(sm)


def _rate(sm, seconds=1):
    """Counts per second of a running state machine whose X counts down.

    X is read twice by the same code, a whole number of seconds apart on the
    microsecond timer, so the delay of the read cancels. Repeats to about
    10 ppm of one second.
    """
    start = time.ticks_add(time.ticks_us(), 30_000)
    x1 = _read_x_at(sm, start)
    time.sleep_ms(seconds * 1000 - 50)
    x2 = _read_x_at(sm, time.ticks_add(start, seconds * 1_000_000))
    return ((x1 - x2) & 0xFFFFFFFF) // seconds


def measure_sysclk(seconds=1):
    """System clock in Hz, counted by PIO against the timer.

    Both come from the same 12 MHz crystal, so this checks the PLL ratio
    (and that PIO really runs at it), not the crystal.
    """
    sm = rp2.StateMachine(_SM_SPIN, _spin)
    sm.active(1)
    try:
        return _rate(sm, seconds)
    finally:
        sm.active(0)


def count_timed(pin, seconds=1):
    """Frequency on a GPIO in Hz, gated by the timer (so with the crystal's error)."""
    sm = rp2.StateMachine(_SM_EDGES, _edges, in_base=_input(pin))
    sm.active(1)
    try:
        return _rate(sm, seconds)
    finally:
        sm.active(0)


def _wait_words(sms, timeout_ms):
    """Wait until every state machine has a word to read. False on timeout."""
    t0 = time.ticks_ms()
    while min([sm.rx_fifo() for sm in sms]) == 0:
        if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
            return False
        time.sleep_ms(5)
    return True


def start_pps_counters(pins, sysclk=False):
    """Start a PPS-gated edge counter per GPIO (at most two), and one for the system clock.

    Returns the running state machines, the system clock's last. At every PPS
    each pushes a word; pps_word() turns it into a count. Stop them with
    stop_counters().
    """
    pps = _input(PPS_PIN)
    sms = [
        rp2.StateMachine(_SM_PPS[i], _edges_pps, in_base=_input(p), jmp_pin=pps)
        for i, p in enumerate(pins)
    ]
    if sysclk:
        sms.append(rp2.StateMachine(_SM_SYS, _sys_pps, jmp_pin=pps))
    for sm in sms:
        sm.active(1)
    return sms


def stop_counters(sms):
    for sm in sms:
        sm.active(0)


def pps_word(sm):
    """The newest count a PPS-gated edge counter has pushed (it must have one)."""
    # A state machine that caught an earlier PPS than the others has an
    # extra word the first time: the last word is the common second.
    word = 0
    for _ in range(sm.rx_fifo()):
        word = sm.get()
    return 0xFFFFFFFF - word


def pps_counts(pins, seconds=1, timeout_ms=3500):
    """Rising edges on each GPIO (at most two) in each of the same PPS seconds.

    Returns one list of `seconds` counts per pin, each exact to ±1, or None if
    a pin has no clock or there is no PPS on GP7.
    """
    sms = start_pps_counters(pins)
    try:
        out = [[] for _ in pins]
        for _ in range(seconds):
            if not _wait_words(sms, timeout_ms):
                return None
            for sm, counts in zip(sms, out):
                counts.append(pps_word(sm))
        return out
    finally:
        stop_counters(sms)


def count_pps(pin, seconds=1):
    """Frequency on a GPIO in Hz over `seconds` PPS seconds (an int), or None."""
    counts = pps_counts([pin], seconds)
    return None if counts is None else (sum(counts[0]) + seconds // 2) // seconds


def sysclk_pps(seconds=1, timeout_ms=3500):
    """System clock in Hz in each of `seconds` PPS seconds (a list), or None.

    Unlike measure_sysclk this includes the 12 MHz crystal's error. Steady
    values also show that the PPS itself is steady.
    """
    sm = rp2.StateMachine(_SM_SYS, _sys_pps, jmp_pin=_input(PPS_PIN))
    sm.active(1)
    try:
        out = []
        for _ in range(seconds):
            if not _wait_words([sm], timeout_ms):
                return None
            out.append(2 * (0xFFFFFFFF - sm.get()))
        return out
    finally:
        sm.active(0)


def duty(pin, words=256):
    """Fraction of the time a GPIO is high, from 32 * words samples at the system clock."""
    sm = rp2.StateMachine(_SM_SAMPLE, _sample, in_base=_input(pin))
    sm.active(1)
    try:
        ones = 0
        for _ in range(words):
            w = sm.get()
            while w:
                w &= w - 1
                ones += 1
        return ones / (32 * words)
    finally:
        sm.active(0)


def set_sysclk(hz=SYS_HZ):
    if machine.freq() != hz:
        machine.freq(hz)


def overclock(hz=SYS_HZ):
    print("sysclk before: %d Hz (reported)" % machine.freq())
    set_sysclk(hz)
    meas = measure_sysclk()
    print("sysclk now:    %d Hz reported, %d Hz measured by PIO" % (machine.freq(), meas))
    ok = abs(meas - hz) < hz // 10000  # 100 ppm
    gps = sysclk_pps()
    if gps is None:
        print("no PPS on GP%d: crystal error not measured" % PPS_PIN)
    else:
        print(
            "against the GPS PPS: %d Hz (12 MHz crystal %+.1f ppm)"
            % (gps[0], (gps[0] - hz) * 1e6 / hz)
        )
    print("overclock", "OK" if ok else "FAILED")
    return ok


def xor_b_low():
    """Hold the XOR B inputs low so each XOR passes its clock straight through."""
    for p in XOR_B_PINS:
        Pin(p, Pin.OUT, value=0)


def find_si5351(quiet=False):
    """Return (machine.I2C, (sda, scl)) for the I2C1 pin pair that answers at 0x60."""
    for sda, scl in I2C1_PAIRS:
        name = "I2C1 SDA=GP%d SCL=GP%d" % (sda, scl)
        try:
            i2c = I2C(1, sda=Pin(sda), scl=Pin(scl), freq=I2C_HZ, timeout=5000)
            found = i2c.scan()
        except (OSError, ValueError) as e:
            if not quiet:
                print("%s: %s" % (name, e))
            continue
        if not quiet:
            print("%s: %s" % (name, [hex(a) for a in found]))
        if 0x60 in found:
            return i2c, (sda, scl)
    return None, None


def si5351_off():
    """Disable and power down all Si5351 outputs (stops the carriers)."""
    i2c, pins = find_si5351(quiet=True)
    if i2c is None:
        print("Si5351 (0x60) not found")
        return False
    Si5351(i2c).off()
    print("Si5351 outputs off")
    return True


def si5351_test(freqs=FREQS, ref=REF_HZ, src="xtal"):
    """Program the Si5351 and measure its outputs. They are left running.

    src: where the reference goes in: 'xtal' (the crystal pins), 'clkin',
    or 'auto' to try both.
    """
    xor_b_low()
    i2c, pins = find_si5351()
    if i2c is None:
        print("Si5351 (0x60) not found on any I2C1 pin pair: check power and pull-ups")
        return False
    for s in ("xtal", "clkin") if src == "auto" else (src,):
        si = Si5351(i2c, ref=ref, src=s)
        print("reference on %s, %d Hz. status before: 0x%02x" % (s, ref, si.r(0)))
        for clk, (f, pll, vco, a, d) in sorted(si.setup(freqs).items()):
            print(
                "  CLK%d = %d Hz: PLL%s %d Hz = ref x %d, / %d"
                % (clk, f, "AB"[pll], vco, a, d)
            )
        time.sleep_ms(100)
        locked = si.locked()
        print(
            "  status after: 0x%02x (%s)"
            % (si.r(0), "PLLs locked" if locked else "NOT locked")
        )
        if locked:
            break

    ok = locked
    for clk, pin in sorted(CLK_PINS.items()):
        if clk not in freqs:
            continue
        want = freqs[clk]
        got = count_timed(pin)
        ppm = (got - want) * 1e6 / want
        print(
            "CLK%d on GP%d: %d Hz by the timer (%+.1f ppm, includes the crystal's error)"
            % (clk, pin, got, ppm)
        )
        pps = count_pps(pin) if got else None
        if pps is None:
            print("  no PPS-gated count (needs the clock and a PPS on GP%d)" % PPS_PIN)
            ok = ok and abs(ppm) < 300  # the crystal limits this check
        else:
            ppm = (pps - want) * 1e6 / want
            print(
                "  by the GPS PPS: %d Hz, want %d (%+d Hz, %+.2f ppm)"
                % (pps, want, pps - want, ppm)
            )
            ok = ok and abs(ppm) < 2
    print("Si5351", "OK" if ok else "FAILED")
    return ok


def run():
    a = overclock()
    b = si5351_test()
    return a and b
