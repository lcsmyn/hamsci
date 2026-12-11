"""The beacon job, standalone: carriers, a burst a minute, and a log in the board's flash (MicroPython).

    import job
    job.run()          # for ever; Ctrl-C stops it (the carriers stay on)
    job.run(2)         # stop after two bursts, for a bench check

With main.py on the board it starts at power-up, with no computer.

What it does:
  - waits until the Si5351 answers and its PLLs lock (the reference may still
    be warming up), trying every 5 s, then turns both carriers on
    (beacon.start(): fieldtest.PLAN, DRIVE_MA, INT_MODE);
  - sends a burst on both beacons at second 59 of every UTC minute, as
    beacon.run() does, when the GPS gives a valid time;
  - every ID_EVERY minutes sends the station's call sign in PSK31 (Varicode,
    31.25 symbols/s, readable with fldigi and the like) from second
    ID_SECOND, by reversing the carrier through the XOR gates as the burst
    does: the carrier is never off. The lower beacon at minute 0, 10, 20,
    ... of the hour and the upper one 5 minutes later, so that one beacon is
    always plain (docs/plans/reference_link.md). The call sign is sent
    ID_REPEAT times after ID_PREAMBLE reversals. It is read from the file
    CALLSIGN_FILE on the board; without it the placeholder PLACEHOLDER is
    sent, and the log says so. Set it before a job that transmits:
        mpremote exec "open('callsign.txt', 'w').write('AB1CDE')"
  - counts both carriers in every GPS second (PIO, exact to a count) and
    writes one line a minute to LOG: see joblog.py for the line;
  - looks for the Si5351's clean state. The chip can come up, or drift, into
    a state in which both carriers run fast and unevenly (see
    si5351_carrier_error.md). After each programming the job watches PROBE_S
    seconds of counts; if they are not clean (joblog.stable) it programs the
    chip again, which draws a new state, up to TRIES_MAX times; then it
    carries on as it is for HOLD_MIN minutes before trying again. While
    running, a minute with more than REROLL_OFF seconds off starts the
    search again. A clean state that lasted less than GOOD_MIN minutes does
    not count: the programmings go on being counted, and each hold in a row
    is twice as long as the last (up to 8 * HOLD_MIN), so that a board on
    which programming again does not help is mostly left alone. The chip is
    only programmed between seconds WINDOW[0] and WINDOW[1] of a minute and
    never during a burst or an identification; each programming stops the
    carriers for a fraction of a second, breaks their phase, and is counted
    in the log (rst).
  - reads the Si5351's status every 10 s. If it reports loss of lock or of
    the reference twice running, the chip is programmed again from the start.
  - an error in the job itself is logged, and the job starts again after 10 s.

The flash is written once a minute, just after second 0, when the burst is
over: a write stops Python for some tens of milliseconds (the PIO programs
and the burst's DMA run on). Messages are held until then.

The board's LED (GP16): steady = running with GPS time; blinking once a
second = running, no GPS time (no bursts); blinking fast = waiting for the Si5351.

Reading the log from a computer:  mpremote cp :job_log.txt .
"""

import os
import time

from machine import UART, Pin

import beacon
import burst_code as bc
import fieldtest as ft
import joblog
from si5351 import ratio

CALLSIGN_FILE = "callsign.txt"  # one line: the station's call sign
PLACEHOLDER = "N0CALL"  # sent if there is no such file: not for a job that transmits
ID_EVERY = 10  # minutes
ID_SECOND = 2  # the second of the minute at which the identification starts
ID_REPEAT = 2  # times the call sign is sent in one identification
ID_PREAMBLE = 32  # reversals before the text, for the receiving program to find the signal (1 s)

PROBE_S = 10  # seconds of counts that must be clean after a programming
PROBE_SKIP = 2  # counts dropped after a programming: the outputs were off for part of them
TRIES_MAX = 10  # programmings in a row without a clean state before carrying on as it is
HOLD_MIN = 10  # minutes to carry on before the search starts again (doubles, to 8 times, while nothing helps)
GOOD_MIN = 5  # minutes a clean state must last to count as found
REROLL_OFF = 6  # seconds off in a minute, above which the search starts again
WINDOW = (3, 45)  # seconds of the minute in which the chip may be programmed again
TOL_PPM = 1  # how far a carrier's median may be from its expected count (the reference itself may be off)

LOG = "job_log.txt"
OLD_LOG = "job_log_old.txt"
ROTATE_AT = 1_000_000  # bytes: at a start, a log this big is moved to OLD_LOG
MIN_FREE = 150_000  # bytes free in the flash below which nothing more is written
STATUS_EVERY_MS = 10_000
GAP_MS = 3500  # no count for this long: no PPS, or a carrier stopped
LED_PIN = 16
FAULT = 0xE8  # register 0: SYS_INIT, LOL_B, LOL_A, LOS_XTAL

_logging = True
_led = None
_led_on = None


class _Restart(Exception):
    pass


def _free():
    s = os.statvfs("/")
    return s[0] * s[3]


def _write(lines):
    """Append lines to the log (one open and close). Stops logging if the flash is nearly full."""
    global _logging
    for text in lines:
        print(text)
    if not _logging:
        return
    try:
        if _free() < MIN_FREE:
            _logging = False
            lines = list(lines) + ["flash nearly full: logging stopped"]
        with open(LOG, "a") as f:
            for text in lines:
                f.write(text + "\n")
    except OSError as e:
        _logging = False
        print("log write failed, logging stopped: %r" % e)


def callsign():
    """The call sign in CALLSIGN_FILE, or PLACEHOLDER if there is none or it has a character with no code here."""
    try:
        with open(CALLSIGN_FILE) as f:
            text = f.read().strip().upper()
        bc.psk31_bits(text)
        return text
    except (OSError, KeyError, ValueError):
        return PLACEHOLDER


def _up():
    return "up %7d s" % (time.ticks_ms() // 1000)


def _led_set(on):
    """LED on or off (dim blue: the same whatever the colour order). Never raises."""
    global _led, _led_on
    if on == _led_on:
        return
    _led_on = on
    try:
        if _led is None:
            import neopixel

            _led = neopixel.NeoPixel(Pin(LED_PIN), 1)
        _led[0] = (0, 0, 12) if on else (0, 0, 0)
        _led.write()
    except Exception:
        pass


def _blink(period_ms):
    _led_set((time.ticks_ms() // (period_ms // 2)) % 2 == 0)


def _start():
    """Try every 5 s until the Si5351 is programmed and locked and the carriers are on."""
    tries = 0
    while True:
        why = None
        try:
            if beacon.start() is not None:
                return tries
            why = "not found, or the PLLs do not lock (no reference yet?)"
        except OSError as e:
            why = repr(e)
        if tries % 12 == 0:  # once a minute
            _write(["%s Si5351 not ready: %s; trying every 5 s" % (_up(), why)])
        tries += 1
        t0 = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < 5000:
            _blink(200)
            time.sleep_ms(20)


def _session(minutes):
    """Carriers on, then bursts, counts and the log until `minutes` bursts are sent. Returns bursts sent."""
    tries = _start()
    si = beacon.si
    _write(["%s carriers on after %d tries: plan %s, %d mA, XA load %d pF (reg183=%02x), integer bits reg22=%02x reg23=%02x, "
            "status %02x, lock after %s s, %d writes repeated, flash free %d kB" % (
                _up(), tries + 1, ft.PLAN, ft.DRIVE_MA, ft.LOAD_PF, si.r(183), si.r(22), si.r(23), si.r(0),
                si.lock_s, si.rewrites, _free() // 1000)])
    si.clear_sticky()
    # CLK0 : CLK2 as whole numbers, and the counts expected from the reference
    (n0, d0), (n2, d2) = ratio(ft.PLAN[0]), ratio(ft.PLAN[2])
    joblog.RATIO = (n0 * d2, n2 * d0)
    expect = ((ft.REF_MHZ * n0 // d0 + 500) // 1000, (ft.REF_MHZ * n2 // d2 + 500) // 1000)
    tol = (expect[0] * TOL_PPM // 1_000_000 + 1, expect[1] * TOL_PPM // 1_000_000 + 1)
    ident = {}  # name: (minute of the ID_EVERY at which it identifies, the words)
    call = callsign()
    text = " ".join([call] * ID_REPEAT)
    for i, name in enumerate(sorted(beacon._beacons, key=lambda n: beacon._beacons[n].hz)):
        b = beacon._beacons[name]
        ident[name] = ((i * ID_EVERY // 2) % ID_EVERY,
                       bc.psk31_words(text, b.num, b.normal, b.inverted, b.den, ID_PREAMBLE))
    took, longest = bc.psk31_seconds(text, ID_PREAMBLE)
    _write(["%s identification: \"%s\" in PSK31 every %d min at second %d (%s), %.1f s, "
            "longest inverted stretch %.2f s%s" % (
                _up(), text, ID_EVERY, ID_SECOND,
                ", ".join(["%s at minute %d" % (n, ident[n][0]) for n in sorted(ident)]), took, longest,
                "  ** PLACEHOLDER: no usable %s on the board **" % CALLSIGN_FILE if call == PLACEHOLDER else "")])

    uart = UART(1, baudrate=9600, tx=Pin(8), rx=Pin(9), timeout=0, rxbuf=2048)
    pps = Pin(ft.PPS_PIN, Pin.IN)
    sms = ft.start_pps_counters((ft.CLK_PINS[0], ft.CLK_PINS[2]))
    first = beacon._beacons[sorted(beacon._beacons)[0]]
    b_pin = Pin(first.b_base)
    rest = first.normal & 1

    was, t_pps, since_rmc = pps.value(), None, 2
    buf, sent, queued, last_b = b"", 0, None, rest
    cur = date = None  # the UTC second and date of the last valid RMC sentence
    t_rmc = time.ticks_ms()
    had_time = False
    events = []  # messages held for the next write
    minute, mkey, m_t0 = joblog.Minute(_up()), None, time.ticks_ms()
    skip = 1  # counts to drop: the first is a part of a second
    t_word = t_status = time.ticks_ms()
    unlocked = 0
    # the search for the clean state: "probe" (watching PROBE_S counts), "run", or "hold"
    state, tries, probe0, probe2 = "probe", 1, [], []
    again = False  # the chip is to be programmed again at the next allowed moment
    t_hold = t_clean = 0
    holds = 0  # holds in a row, with no clean state that lasted between them
    whole = False  # the minute so far was all in the "run" state
    try:
        while minutes is None or sent < minutes:
            now = time.ticks_ms()
            v = pps.value()
            if v and not was:
                t_pps = now
                since_rmc += 1
            was = v

            level = b_pin.value()
            if level != last_b and level != rest and queued:
                sent += 1  # the first chip: the B inputs left their normal levels
                minute.burst += 1
                queued = None
            last_b = level

            # the carriers' counts for the second that just ended
            if sms[0].rx_fifo() and sms[1].rx_fifo():
                c0, c2 = ft.pps_word(sms[0]), ft.pps_word(sms[1])
                t_word = now
                timed = cur is not None and since_rmc <= 1
                key = (date, cur[0], cur[1]) if timed else None
                if key != mkey or len(minute.c0) >= 60 or time.ticks_diff(now, m_t0) > 75_000:
                    if state == "run" and whole and len(minute.c0) >= 30 and len(minute.off()) > REROLL_OFF:
                        if time.ticks_diff(now, t_clean) >= GOOD_MIN * 60_000:
                            tries = holds = 0
                        if tries >= TRIES_MAX:
                            hold = HOLD_MIN << min(holds, 3)
                            events.append("%s %d seconds off in the minute, %d programmings did not help: "
                                          "carrying on for %d min" % (_up(), len(minute.off()), tries, hold))
                            state, t_hold, holds = "hold", now, holds + 1
                        else:
                            events.append("%s %d seconds off in the minute: looking for a clean state again" % (
                                _up(), len(minute.off())))
                            state, again = "probe", True
                    whole = state == "run"
                    _write([minute.line()] + events)
                    events = []
                    if timed and date:
                        stamp = "%04d-%02d-%02d %02d:%02d" % (date[0], date[1], date[2], cur[0], cur[1])
                    else:
                        stamp = _up()
                    minute, mkey, m_t0 = joblog.Minute(stamp), key, now
                if skip:
                    skip -= 1
                elif c0 > 15_000_000:
                    minute.miss += 1  # two seconds in one count: a PPS edge was missed
                else:
                    minute.add(cur[2] if timed else None, c0, c2)
                    if state != "run":
                        whole = False
                    if state == "probe" and not again:
                        probe0.append(c0)
                        probe2.append(c2)
                        if len(probe0) >= PROBE_S:
                            if joblog.stable(probe0, probe2, expect, tol):
                                events.append("%s clean state after %d programmings" % (_up(), tries))
                                state, t_clean = "run", now
                            elif tries >= TRIES_MAX:
                                hold = HOLD_MIN << min(holds, 3)
                                events.append("%s no clean state in %d programmings: carrying on for %d min" % (
                                    _up(), tries, hold))
                                state, t_hold, holds = "hold", now, holds + 1
                            else:
                                again = True
                            probe0, probe2 = [], []
            elif time.ticks_diff(now, t_word) > GAP_MS:
                minute.gap += 1
                t_word = now
                if time.ticks_diff(now, m_t0) > 75_000:  # no counts at all: still a line a minute
                    _write([minute.line()] + events)
                    events = []
                    minute, mkey, m_t0 = joblog.Minute(_up()), None, now

            if state == "hold" and time.ticks_diff(now, t_hold) > (HOLD_MIN << min(holds - 1, 3)) * 60_000:
                state, tries, again = "probe", 0, True
            # program the chip again: a new draw of its state. Not near a burst or during one.
            if again and not queued and (cur is None or WINDOW[0] <= cur[2] <= WINDOW[1]) \
                    and not any([b.busy() for b in beacon._beacons.values()]):
                si.setup_plan(ft.PLAN, ft.DRIVE_MA, ft.INT_MODE)
                if not si.locked():
                    raise _Restart("PLLs not locked after programming (status %02x)" % si.r(0))
                si.clear_sticky()
                again, skip, probe0, probe2 = False, PROBE_SKIP, [], []
                tries += 1
                minute.rst += 1
                unlocked = 0
                t_word = t_status = time.ticks_ms()

            # the Si5351's status, away from the burst's start
            if time.ticks_diff(now, t_status) > STATUS_EVERY_MS and not (cur and cur[2] >= 55):
                t_status = now
                s0, s1 = si.r(0), si.r(1) & 0xF8
                minute.status = s0
                minute.sticky |= s1
                if s1:
                    si.clear_sticky()
                unlocked = unlocked + 1 if s0 & FAULT else 0
                if unlocked >= 2:
                    raise _Restart("Si5351 status %02x twice running" % s0)

            data = uart.read()
            if data:
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    t = bc.rmc_time(line)
                    if t is None:
                        continue
                    fresh = since_rmc == 1 and t_pps is not None and time.ticks_diff(time.ticks_ms(), t_pps) < 800
                    since_rmc = 0
                    cur, date, t_rmc = t, bc.rmc_date(line) or date, now
                    if not had_time:
                        had_time = True
                        events.append("%s GPS time %02d:%02d:%02d UTC" % (_up(), t[0], t[1], t[2]))
                    idle = fresh and not any([b.busy() for b in beacon._beacons.values()])
                    if t[2] == 58 and idle:
                        beacon.burst()
                        queued = t
                    elif t[2] == ID_SECOND - 1 and idle:
                        due = [n for n in sorted(ident) if t[1] % ID_EVERY == ident[n][0]]
                        for name in due:
                            beacon._beacons[name].send(ident[name][1])  # starts at the next PPS edge
                        if due:
                            events.append("%s identification sent on %s at %02d:%02d:%02d UTC" % (
                                _up(), " and ".join(due), t[0], t[1], ID_SECOND))
                if len(buf) > 512:
                    buf = b""
            if cur is not None and time.ticks_diff(now, t_rmc) > 3000:
                cur = None
                had_time = False
                events.append("%s GPS time lost" % _up())

            if cur is None:
                _blink(1000)
            else:
                _led_set(True)
        t0 = time.ticks_ms()  # let the last burst finish
        while sent and time.ticks_diff(time.ticks_ms(), t0) < 1100:
            pass
        return sent
    finally:
        ft.stop_counters(sms)
        uart.deinit()
        _write([minute.line()] + events)


def run(minutes=None):
    """Run the job (see the module's text). minutes: stop after this many bursts; None: for ever."""
    global _logging
    _logging = True
    try:
        if os.stat(LOG)[6] > ROTATE_AT:
            try:
                os.remove(OLD_LOG)
            except OSError:
                pass
            os.rename(LOG, OLD_LOG)
    except OSError:
        pass  # no log yet
    _write(["%s job start: flash free %d kB" % (_up(), _free() // 1000)])
    while True:
        try:
            sent = _session(minutes)
            _write(["%s job done: %d bursts; carriers still on" % (_up(), sent)])
            return sent
        except KeyboardInterrupt:
            _write(["%s job stopped by Ctrl-C; carriers still on" % _up()])
            raise
        except _Restart as e:
            _write(["%s restart: %s" % (_up(), e)])
        except Exception as e:
            _write(["%s error: %r; starting again in 10 s" % (_up(), e)])
            t0 = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), t0) < 10_000:
                _blink(200)
                time.sleep_ms(20)
