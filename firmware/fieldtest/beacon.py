"""The beacons' once-a-minute BPSK burst from PIO (MicroPython, transmit board).

Each beacon is a differential pair of XOR gates with the carrier on their A
inputs and two GPIOs on their B inputs:

    30 m, 10.125 MHz (CLK0, read on GP6): XOR 1 and 2, GP28 = 1B, GP29 = 2B
    15 m, 21.125 MHz (CLK2, read on GP4): XOR 3 and 4, GP27 = 3B, GP26 = 4B

(the carriers and the upper beacon's name come from fieldtest.PLAN and BANDS)

B levels opposite: the carrier is transmitted. Swapped: inverted. Equal: no
output. A burst is 127 chips (burst_code.py) starting at a PPS edge on GP7.

Timing, in two levels:

  - Chips are counted in the carrier's own cycles, by a state machine per
    beacon, so they follow the Si5351 and not the board's crystal.
  - The B inputs must change as the carrier does, or the XOR gives a short
    pulse. The engine sees a rising edge of the carrier some clocks late, so
    it waits LEAD more system clocks and changes the B inputs at the
    carrier's next edge. LEAD is a bench calibration (calibrate()), in system
    clocks of 4 ns: the board's crystal sets that unit, and its error is of
    no account over tens of nanoseconds.

    import beacon
    beacon.start()          # program the Si5351, both carriers on (normal)
    beacon.run()            # a burst on both at second 59 of every UTC minute
    beacon.burst()          # a burst on both beacons at the next PPS
    beacon.check("30m")     # send one burst and check every chip's length
    beacon.calibrate("30m") # measure the B edge against the carrier, per LEAD
    beacon.stop()           # B inputs low: nothing transmitted
"""

import time
from array import array

import rp2
from machine import UART, Pin, mem32

import burst_code as bc
import fieldtest as ft
from si5351 import Si5351, ratio

SYS_HZ = ft.SYS_HZ
PPS_PIN = ft.PPS_PIN



def _carrier(clk):
    """The carrier on CLKn in Hz as a fraction (numerator, denominator), from fieldtest.PLAN."""
    num, den = ratio(ft.PLAN[clk])
    num *= ft.REF_HZ
    for p in (2, 3, 5, 7):
        while num % p == 0 and den % p == 0:
            num, den = num // p, den // p
    return num, den


# name: the carrier in Hz as a fraction (numerator, denominator), the GPIO it
# is read on, lower GPIO of the B pair, the pair's levels for the normal
# carrier (bit 0 = the lower GPIO), state machine.
BEACONS = {
    ft.BANDS[0]: (_carrier(0), ft.CLK0_PIN, 28, 0b10, 8),  # GP28 = 1B low, GP29 = 2B high
    ft.BANDS[2]: (_carrier(2), ft.CLK2_PIN, 26, 0b01, 9),  # GP26 = 4B high, GP27 = 3B low
}
NAMES = (ft.BANDS[0], ft.BANDS[2])

# Bench calibration: system clocks from the engine seeing a rising edge of the
# carrier to its changing the B inputs. From calibrate() on 2026-12-04 at
# 250 MHz: the B input then changes -1.6 ns (30 m) and +0.3 ns (17 m) from the
# carrier's falling edge on average, within a clock either way, at the Pico's
# pins. One more lead is one more clock (4 ns). Not yet checked at the gates.
# On 2026-12-06 (reworked board, 2 mA drive, 15 m on 21.125 MHz, system clock
# 200 MHz: a clock is 5 ns) calibrate() gave lead 4 for 30 m (-0.8 ns) and
# lead 0 for 15 m (+4.5 ns; its other leads are worse). At 250 MHz the same
# day: lead 7 (+0.9 ns) and lead 0 (-1.5 ns). The 17 m entry is the
# 2026-12-04 value for 18.125 MHz at 8 mA and 250 MHz.
LEAD = {"30m": 4, "17m": 1, "15m": 0}

_PIO = 2  # state machines 8..11
_PIO_BASE = 0x50400000
_SM_CAPTURE = (10, 11)  # carrier, B input
_DREQ_TX0 = 16  # PIO2's first TX FIFO

_beacons = {}
_programs = []
si = None  # the Si5351 as start() programmed it, for reading its status


def _chip_engine(lead, pps, normal):
    init = tuple(rp2.PIO.OUT_HIGH if (normal >> i) & 1 else rp2.PIO.OUT_LOW for i in range(2))

    @rp2.asm_pio(out_init=init, out_shiftdir=rp2.PIO.SHIFT_RIGHT)
    def engine():
        # Words from burst_code.burst_words. Between two changes of the B
        # inputs the carrier rises x + 2 times: x + 1 in the count loop and
        # once in the two waits before the change.
        label("idle")
        pull()  # the first word of a burst; waits here between bursts
        wait(0, gpio, pps)
        wait(1, gpio, pps)  # the burst starts at this PPS edge
        wrap_target()
        wait(0, pin, 0)
        wait(1, pin, 0)[lead]  # a rising edge of the carrier, then LEAD clocks
        out(pins, 2)  # the B inputs change at the carrier's next edge
        out(x, 30)
        jmp(not_x, "idle")  # length field 0: the burst is over, levels normal
        label("count")
        wait(0, pin, 0)
        wait(1, pin, 0)
        jmp(x_dec, "count")
        pull()
        wrap()

    _programs.append(engine)
    return engine


@rp2.asm_pio(autopush=True, push_thresh=32, in_shiftdir=rp2.PIO.SHIFT_LEFT, fifo_join=rp2.PIO.JOIN_RX)
def _capture():
    # From a rising edge of the jmp pin, sample the in pin every system clock:
    # 256 samples, the first in the top bit of the first word. Two of these
    # enabled in the same clock sample in step.
    label("high")
    jmp(pin, "high")
    label("low")
    jmp(pin, "go")
    jmp("low")
    label("go")
    wrap_target()
    in_(pins, 1)
    wrap()


class Beacon:
    """One beacon's chip engine. Making it turns the carrier on (normal)."""

    def __init__(self, name, lead=None):
        self.name = name
        (self.num, self.den), self.clk, self.b_base, self.normal, self.sm_id = BEACONS[name]
        self.hz = self.num // self.den  # to the hertz below, for the coarse uses
        self.inverted = self.normal ^ 3
        self.lead = LEAD[name] if lead is None else lead
        # After the change the engine must be back before the carrier rises again.
        if not 0 <= self.lead <= min(31, SYS_HZ // self.hz - 7):
            raise ValueError("lead %d out of range for %s" % (self.lead, name))
        self.bits = bc.mls(bc.TAPS[name])
        self.cycles = bc.chip_cycles(self.num, len(self.bits), den=self.den)
        self.words = bc.burst_words(self.bits, self.cycles, self.normal, self.inverted)
        self.sm = rp2.StateMachine(
            self.sm_id,
            _chip_engine(self.lead, PPS_PIN, self.normal),
            in_base=Pin(self.clk, Pin.IN),
            out_base=Pin(self.b_base),
        )
        self.dma = rp2.DMA()
        self._txf = _PIO_BASE + 0x10 + 4 * (self.sm_id - 8)
        self._treq = _DREQ_TX0 + self.sm_id - 8
        self.sm.active(1)

    def send(self, words=None):
        """Queue a burst (default: the beacon's own): it starts at the next PPS edge."""
        words = self.words if words is None else words
        ctrl = self.dma.pack_ctrl(size=2, inc_read=True, inc_write=False, treq_sel=self._treq)
        self.dma.config(read=words, write=self._txf, count=len(words), ctrl=ctrl, trigger=True)

    def toggle(self, cycles=4):
        """From the next PPS edge, invert and restore every `cycles` carrier cycles, for calibration.

        Runs until stop() (about 100 s at most). Not a signal to transmit.
        """
        w = (cycles - 2) << 2
        self._ring = array("I", [w | self.inverted, w | self.normal])
        ctrl = self.dma.pack_ctrl(
            size=2, inc_read=True, inc_write=False, ring_size=3, ring_sel=False, treq_sel=self._treq
        )
        self.dma.config(read=self._ring, write=self._txf, count=0x0FFFFFFF, ctrl=ctrl, trigger=True)

    def busy(self):
        """True while a burst is queued or its words are still being taken."""
        return bool(self.dma.active() or self.sm.tx_fifo())

    def stop(self):
        """Engine off, both B inputs low: nothing transmitted."""
        self.dma.active(0)
        self.dma.close()
        self.sm.active(0)
        for p in (self.b_base, self.b_base + 1):
            Pin(p, Pin.OUT, value=0)


def _unload():
    pio = rp2.PIO(_PIO)
    for prog in _programs + [_capture]:
        try:
            pio.remove_program(prog)
        except (ValueError, OSError):
            pass  # was not loaded
    _programs.clear()


def stop():
    """Stop every beacon: all four B inputs low, nothing transmitted. The Si5351 is left running."""
    for b in _beacons.values():
        b.stop()
    _beacons.clear()
    for i in _SM_CAPTURE:
        rp2.StateMachine(i).active(0)
    _unload()
    ft.xor_b_low()


def start(names=NAMES, program_si5351=True, lead=None):
    """250 MHz, the Si5351 on the beacon plan, and the named beacons' carriers on (normal).

    lead: {name: clocks} to try in place of LEAD. Returns {name: Beacon}, or
    None if the Si5351 is not found or not locked.
    """
    global si
    stop()
    ft.set_sysclk()
    if program_si5351:
        i2c, pins = ft.find_si5351(quiet=True)
        if i2c is None:
            print("Si5351 (0x60) not found")
            return None
        si = Si5351(i2c, ref=ft.REF_HZ, src="xtal", load_pf=ft.LOAD_PF)
        si.setup_plan(ft.PLAN, ft.DRIVE_MA, ft.INT_MODE)
        time.sleep(0.5)
        if not si.locked():
            print("PLLs not locked (status 0x%02x)" % si.r(0))
            si.off()
            return None
    for name in names:
        _beacons[name] = Beacon(name, (lead or {}).get(name))
    return _beacons


def burst(names=None):
    """Queue a burst on the named beacons (default: all started): they start at the same, next PPS edge.

    Call it well inside a second, not within a few milliseconds of the PPS.
    """
    for name in names or sorted(_beacons):
        _beacons[name].send()


def check(name="30m", bursts=1):
    """Send bursts and count the carrier's cycles between the B inputs' rising edges.

    Each B input gates an edge counter (fieldtest's, on PIO0). Every interval
    must be the sum of its chips' lengths. The first may read one more: the
    counter starts on the B input's edge itself and later intervals on the
    carrier edge after it. Returns True if so.
    """
    b = _beacons[name]
    ok = True
    for n in range(bursts):
        sms = [
            rp2.StateMachine(ft._SM_PPS[i], ft._edges_pps, in_base=Pin(b.clk), jmp_pin=Pin(b.b_base + i))
            for i in range(2)
        ]
        for sm in sms:
            sm.active(1)
        got = [[], []]
        b.send()
        t0 = time.ticks_ms()
        last = t0
        # up to a second to the PPS, a second of burst; stop 300 ms after the last edge
        while time.ticks_diff(time.ticks_ms(), t0) < 2600:
            for sm, g in zip(sms, got):
                while sm.rx_fifo():
                    g.append(0xFFFFFFFF - sm.get())
                    last = time.ticks_ms()
            if got[0] and time.ticks_diff(time.ticks_ms(), last) > 300 and not b.busy():
                break
        for sm in sms:
            sm.active(0)
        for i in range(2):
            want = bc.rising_edges(b.bits, b.cycles, b.normal, b.inverted, i)
            pin = "GP%d" % (b.b_base + i)
            if len(got[i]) != len(want):
                ok = False
                print("  FAIL %s burst %d, %s: %d intervals, expected %d" % (name, n, pin, len(got[i]), len(want)))
                continue
            errs = [g - w for g, w in zip(got[i], want)]
            good = errs[0] in (0, 1) and not any(errs[1:])
            ok = ok and good
            print("  %s %s burst %d, %s: %d intervals, %d cycles in all; errors %+d to %+d cycles, sum %+d" % (
                "ok  " if good else "FAIL", name, n, pin, len(want), sum(want), min(errs), max(errs), sum(errs)))
    return ok


def capture(b, trigger=None, timeout_ms=1500):
    """256 samples each of the carrier and the lower B input, in step, from a rising edge of the trigger.

    trigger: a GPIO number; default the lower B input itself. Returns
    (carrier, b_input) as lists of 0 and 1 at one per system clock, or None.
    """
    trigger = Pin(b.b_base if trigger is None else trigger)
    sms = [
        rp2.StateMachine(_SM_CAPTURE[0], _capture, in_base=Pin(b.clk), jmp_pin=trigger),
        rp2.StateMachine(_SM_CAPTURE[1], _capture, in_base=Pin(b.b_base), jmp_pin=trigger),
    ]
    mask = sum([1 << (i - 8) for i in _SM_CAPTURE])
    mem32[_PIO_BASE + 0x2000] = mask  # CTRL, set alias: both enabled in the same clock
    t0 = time.ticks_ms()
    while min([sm.rx_fifo() for sm in sms]) < 8:
        if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
            mem32[_PIO_BASE + 0x3000] = mask
            return None
    out = []
    for sm in sms:
        bits = []
        for _ in range(8):
            w = sm.get()
            for k in range(31, -1, -1):
                bits.append((w >> k) & 1)
        out.append(bits)
    mem32[_PIO_BASE + 0x3000] = mask  # CTRL, clear alias
    return out


def offsets(carrier, b_input):
    """For each change of the B input, its distance in clocks from the nearest carrier edge (+ = after)."""
    edges = [k for k in range(1, len(carrier)) if carrier[k] != carrier[k - 1]]
    out = []
    for i in range(1, len(b_input)):
        if b_input[i] != b_input[i - 1] and edges:
            k = min(edges, key=lambda e: abs(i - e))
            out.append(i - k)
    return out


def align(name="30m", lead=None, captures=100, quiet=False):
    """Measure where the B input changes against the carrier's edges, at the Pico's pins.

    Runs the calibration toggle with this lead and samples both pins at the
    system clock. Returns the mean offset in clocks (+ = B changes after the
    carrier's edge), or None. Stops all beacons when done.
    """
    beacons = start((name,), lead=None if lead is None else {name: lead})
    if beacons is None:
        return None
    b = beacons[name]
    b.toggle()
    hist, n = {}, 0
    for _ in range(captures):
        c = capture(b)
        if c is None:
            break
        for d in offsets(c[0], c[1]):
            hist[d] = hist.get(d, 0) + 1
            n += 1
    stop()
    if not n:
        print("%s lead %d: no captures (no PPS to start the toggle, or no carrier)" % (name, b.lead))
        return None
    mean = sum([d * k for d, k in hist.items()]) / n
    if not quiet:
        print("%s lead %2d: B input %+.2f clocks (%+.1f ns) from the carrier's edge; clocks: %s" % (
            name, b.lead, mean, mean * 1e9 / SYS_HZ,
            "  ".join(["%+d x%d" % (d, hist[d]) for d in sorted(hist)])))
    return mean


def calibrate(name="30m", leads=None):
    """Try each lead and report the offset at the Pico's pins; the best goes in LEAD.

    The gates see the carrier and the B inputs after their own traces, so a
    scope on the XOR outputs has the last word.
    """
    top = min(31, SYS_HZ // (BEACONS[name][0][0] // BEACONS[name][0][1]) - 7)
    best = None
    for lead in leads or range(top + 1):
        mean = align(name, lead)
        if mean is not None and (best is None or abs(mean) < abs(best[1])):
            best = (lead, mean)
    if best:
        print("%s: lead %d is closest (%+.2f clocks); LEAD has %d" % (name, best[0], best[1], LEAD[name]))
    return best


def start_delay(name="30m", bursts=5):
    """Send bursts and measure, in system clocks, from the PPS edge to the first change of the B inputs.

    The capture starts two to four clocks after the PPS edge. The delay
    should lie within one carrier cycle: the engine starts on the carrier's
    first rising edge after the PPS. Returns the delays in clocks.
    """
    b = _beacons[name]
    out = []
    for _ in range(bursts):
        while b.busy():
            pass
        time.sleep_ms(50)
        b.send()
        c = capture(b, trigger=PPS_PIN, timeout_ms=2500)
        if c is None:
            print("%s: no capture (no PPS?)" % name)
            break
        change = [i for i in range(1, 256) if c[1][i] != c[1][i - 1]]
        out.append(change[0] if change else None)
        time.sleep_ms(1100)  # let the burst finish
    period = SYS_HZ / b.hz
    print("%s: B inputs first change %s clocks after the capture starts (one carrier cycle is %.1f clocks)"
          % (name, out, period))
    return out


def run(minutes=None, names=NAMES, quiet=False):
    """Carriers on, and a burst on every beacon at second 59 of each UTC minute.

    minutes: stop after this many bursts (None: for ever, until Ctrl-C).
    The GPS (UART1, GP9, 9600 baud) sends an RMC sentence about 0.35 s after
    the PPS edge it names. When one names second 58 the bursts are queued,
    and the engines start them at the next PPS edge, which is second 59.
    A second without a valid fix has no burst. The carriers stay on at the
    end: stop() turns them off. Returns the number of bursts sent.
    """
    if start(names) is None:
        return 0
    uart = UART(1, baudrate=9600, tx=Pin(8), rx=Pin(9), timeout=0, rxbuf=2048)
    pps = Pin(PPS_PIN, Pin.IN)
    first = _beacons[sorted(_beacons)[0]]
    b_pin = Pin(first.b_base)
    rest = first.normal & 1
    was, t_pps, since_rmc = pps.value(), None, 2
    buf, sent, queued, last_b = b"", 0, None, rest
    if not quiet:
        print("carriers on; waiting for the GPS time")
    try:
        while minutes is None or sent < minutes:
            v = pps.value()
            if v and not was:
                t_pps = time.ticks_ms()
                since_rmc += 1
            was = v
            level = b_pin.value()
            if level != last_b and level != rest and queued:
                # the first chip: the B inputs left their normal levels
                if not quiet:
                    print("burst %d at %02d:%02d:59 UTC, started %d ms after its PPS edge (as polled)" % (
                        sent + 1, queued[0], queued[1], time.ticks_diff(time.ticks_ms(), t_pps)))
                sent += 1
                queued = None
            last_b = level
            data = uart.read()
            if not data:
                continue
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                t = bc.rmc_time(line)
                if t is None:
                    continue
                fresh = since_rmc == 1 and t_pps is not None and time.ticks_diff(time.ticks_ms(), t_pps) < 800
                since_rmc = 0
                if t[2] == 58 and fresh and not any([b.busy() for b in _beacons.values()]):
                    burst()
                    queued = t
            if len(buf) > 512:
                buf = b""
        # let the last burst finish before returning
        t0 = time.ticks_ms()
        while sent and time.ticks_diff(time.ticks_ms(), t0) < 1100:
            pass
    except KeyboardInterrupt:
        pass
    uart.deinit()
    if not quiet:
        print("%d bursts sent; carriers still on" % sent)
    return sent
