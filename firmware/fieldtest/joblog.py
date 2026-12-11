"""One minute of the beacon job's carrier counts, as a line of text (MicroPython; also runs on a PC).

job.py counts both carriers in every GPS second and writes one line a minute
to the board's flash:

    2026-12-06 09:15 n=60 c0=10124997 -1/+3 c2=18095232 -1/+6 off=2 ratio=0 burst=1 rst=0 st=01/00 miss=0 gap=0 | 17:+3,+6 42:+2,+4

    n       seconds counted in the minute
    c0      CLK0 (10.125 MHz): the minute's median count in Hz, then the
            lowest and highest count less the median
    c2      the same for CLK2 (the upper beacon: 21.125 MHz, or what fieldtest.PLAN says)
    off     seconds in which either carrier is more than one count from its median
    ratio   seconds in which the two counts are not in the carriers' exact
            ratio RATIO (CLK0 : CLK2), within a count each: the carriers
            slipped against each other
    burst   bursts sent in the minute (1 is normal: the one at second 59)
    rst     times the Si5351 was programmed again in the minute, in search of
            a stable state (each stops the carriers for a fraction of a second)
    st      the Si5351's status: register 0 as last read / register 1 (the
            latched flags) or-ed over the minute. 01/00 is locked, nothing latched.
    miss    counts that spanned two seconds: a PPS edge was missed
    gap     times no count came for 3.5 s: no PPS, or a carrier stopped
    after | the seconds that are off, as second:CLK0,CLK2 in Hz from the
            medians (the first MAX_LISTED; then how many more)

A second is named by the UTC second in which it began; "??" if the GPS gave
no time for it. The medians are per minute, so a slow drift of the reference
does not count as an error; they are in the line, so the drift can be read.
"""

MAX_LISTED = 12
# CLK0 : CLK2. job.py sets it from fieldtest.PLAN; this is (81 / 80) : (76 / 42)
RATIO = (1701, 3040)


class Minute:
    def __init__(self, stamp):
        self.stamp = stamp  # text that starts the line
        self.secs = []  # the second of the minute each count began in, or None
        self.c0 = []
        self.c2 = []
        self.miss = self.gap = self.burst = self.sticky = self.rst = 0
        self.status = None

    def add(self, sec, c0, c2):
        self.secs.append(sec)
        self.c0.append(c0)
        self.c2.append(c2)

    def off(self):
        """Seconds in which either carrier is more than one count from the minute's median."""
        n = len(self.c0)
        if not n:
            return []
        m0 = sorted(self.c0)[n // 2]
        m2 = sorted(self.c2)[n // 2]
        return [i for i in range(n) if abs(self.c0[i] - m0) > 1 or abs(self.c2[i] - m2) > 1]

    def line(self):
        n = len(self.c0)
        st = "%s/%02x" % ("--" if self.status is None else "%02x" % self.status, self.sticky)
        tail = "burst=%d rst=%d st=%s miss=%d gap=%d" % (self.burst, self.rst, st, self.miss, self.gap)
        if not n:
            return "%s n=0 %s" % (self.stamp, tail)
        m0 = sorted(self.c0)[n // 2]
        m2 = sorted(self.c2)[n // 2]
        d0 = [c - m0 for c in self.c0]
        d2 = [c - m2 for c in self.c2]
        off = self.off()
        # N0 / N2 = 1701 / 3040 exactly; each count is good to one
        ratio = len([1 for a, b in zip(self.c0, self.c2)
                     if abs(RATIO[1] * a - RATIO[0] * b) > RATIO[0] + RATIO[1]])
        text = "%s n=%d c0=%d %+d/%+d c2=%d %+d/%+d off=%d ratio=%d %s" % (
            self.stamp, n, m0, min(d0), max(d0), m2, min(d2), max(d2), len(off), ratio, tail)
        if off:
            shown = ["%s:%+d,%+d" % ("??" if self.secs[i] is None else "%02d" % self.secs[i], d0[i], d2[i])
                     for i in off[:MAX_LISTED]]
            text += " | " + " ".join(shown)
            if len(off) > MAX_LISTED:
                text += " +%d more" % (len(off) - MAX_LISTED)
        return text


def stable(c0, c2, expect=None, tol=3):
    """Do these seconds of counts show the carriers in their clean state?

    The disturbed state adds edges to the reference, so both carriers run
    fast and unevenly. Clean is: every count of a carrier is within one of
    that carrier's median (the PPS edge's own jitter moves a count by one
    either way; a 21 MHz cycle is 47 ns); every second has the two in their exact
    ratio; and, if expect = (CLK0 Hz, CLK2 Hz) is given, each median is
    within tol counts of it (a steady offset would pass the other two).
    tol is one number, or one for each carrier.
    """
    t0, t2 = tol if isinstance(tol, tuple) else (tol, tol)
    if not c0 or len(c0) != len(c2):
        return False
    n = len(c0)
    m0, m2 = sorted(c0)[n // 2], sorted(c2)[n // 2]
    if max(c0) - m0 > 1 or m0 - min(c0) > 1 or max(c2) - m2 > 1 or m2 - min(c2) > 1:
        return False
    for a, b in zip(c0, c2):
        if abs(RATIO[1] * a - RATIO[0] * b) > RATIO[0] + RATIO[1]:
            return False
    if expect is not None and (abs(m0 - expect[0]) > t0 or abs(m2 - expect[1]) > t2):
        return False
    return True
