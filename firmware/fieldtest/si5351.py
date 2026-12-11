"""Si5351 with integer dividers (MicroPython; also runs on a PC for tests).

Each output is ref * a / d with a an integer PLL multiplier (15..90) and d an
even integer output divider, so every frequency is an exact rational multiple
of the reference. Register map and rules: Skyworks AN619.

Programming follows the data sheet's procedure (Si5351A/B/C-B rev 1.3,
figure 10): outputs disabled, drivers powered down, the new configuration
written, both PLLs reset with register 177 = 0xAC, outputs enabled. It is
done slowly on purpose, since it happens once: the chip must be out of
system initialization before every write, every write is read back, there
is a pause after each, and the outputs are enabled only after the PLLs have
reported lock without a break for LOCK_HOLD.

The caller passes a machine.I2C (anything with readfrom_mem and writeto_mem).
"""

import time

ADDR = 0x60
VCO_MIN = 600_000_000
VCO_MAX = 900_000_000
A_MIN, A_MAX = 15, 90  # PLL multiplier
D_MIN, D_MAX = 6, 2048  # output divider, even (4 needs another mode)

PLL_RESET = 0xAC  # register 177: both PLLs, the value of the data sheet's figure 10
WRITE_GAP = 0.001  # seconds between a write and its read-back
WRITE_TRIES = 3  # writes of one register before giving up
STEP_GAP = 0.01  # seconds between the steps of the procedure
POLL = 0.005  # seconds between status polls
LOCK_HOLD = 0.05  # seconds the PLLs must report lock without a break
LOCK_TIMEOUT = 1.0  # seconds to wait for that (power-up to valid output is 10 ms at most)


def plan(ref, f):
    """Return (vco, a, d) with ref * a == f * d, all integers, or raise."""
    for d in range(D_MIN, D_MAX + 1, 2):
        vco = f * d
        if vco > VCO_MAX:
            break
        if vco >= VCO_MIN and vco % ref == 0 and A_MIN <= vco // ref <= A_MAX:
            return vco, vco // ref, d
    raise ValueError("no integer plan for %d Hz from a %d Hz reference" % (f, ref))


def _gcd(a, b):
    while b:
        a, b = b, a % b
    return a


def ratio(entry):
    """A plan entry (a, d), a whole or a fraction (n, c): (num, den) with CLK = ref * num / den, in lowest terms."""
    a, d = entry
    n, c = a if isinstance(a, tuple) else (a, 1)
    g = _gcd(n, c * d)
    return n // g, c * d // g


def _frac_params(a, b, c):
    """The 8 parameter bytes for a divider of a + b/c (AN619 3.2)."""
    p1 = 128 * a + (128 * b) // c - 512
    p2 = 128 * b - c * ((128 * b) // c)
    return bytes([(c >> 8) & 0xFF, c & 0xFF, (p1 >> 16) & 3, (p1 >> 8) & 0xFF, p1 & 0xFF,
                  ((c >> 16) & 0xF) << 4 | ((p2 >> 16) & 0xF), (p2 >> 8) & 0xFF, p2 & 0xFF])


def _int_params(a):
    """The 8 parameter bytes for a divider of exactly a (a + b/c, b = 0, c = 1)."""
    p1 = 128 * a - 512
    return bytes([0, 1, (p1 >> 16) & 3, (p1 >> 8) & 0xFF, p1 & 0xFF, 0, 0, 0])


class Si5351:
    def __init__(self, i2c, ref=10_000_000, src="xtal", addr=ADDR, load_pf=10):
        if src not in ("clkin", "xtal"):
            raise ValueError("src is 'clkin' or 'xtal'")
        self.i2c, self.ref, self.src, self.addr = i2c, ref, src, addr
        self.load_pf = load_pf
        self.plls = {}  # pll (0 = A, 1 = B) -> multiplier, as last set
        self.shadow = {}  # register -> the value last written
        self.rewrites = 0  # writes that had to be repeated (bus error or wrong read-back)
        self.lock_s = None  # how long the last reset_plls() waited for lock; None if it gave up

    def r(self, reg, n=None):
        """Read one register (an int), or n in one transfer (bytes)."""
        data = self.i2c.readfrom_mem(self.addr, reg, n or 1)
        return data if n else data[0]

    def wait_ready(self):
        """Wait until the chip is out of system initialization; OSError after one second.

        AN619: registers should not be read or written during initialization.
        """
        for _ in range(int(1.0 / POLL)):
            if not self.r(0) & 0x80:
                return
            time.sleep(POLL)
        raise OSError("Si5351 stuck in SYS_INIT")

    def w(self, reg, data):
        """Write one register (an int) or several from reg up (bytes), and read it back.

        Waits for the chip to be ready first. A bus error or a wrong
        read-back is retried (counted in self.rewrites); OSError if the
        register still does not hold the value after WRITE_TRIES writes.
        """
        if isinstance(data, int):
            data = bytes([data])
        got = None
        for _ in range(WRITE_TRIES):
            try:
                self.wait_ready()
                self.i2c.writeto_mem(self.addr, reg, data)
                time.sleep(WRITE_GAP)
                got = bytes(self.i2c.readfrom_mem(self.addr, reg, len(data)))
            except OSError as e:
                got = e
            if got == data:
                break
            self.rewrites += 1
        else:
            if isinstance(got, OSError):
                raise got
            raise OSError("Si5351 register %d: wrote %s, reads %s" % (reg, list(data), list(got)))
        for i, value in enumerate(data):
            self.shadow[reg + i] = value

    def verify(self):
        """Read back every register written. Returns [(reg, wrote, read)] that differ."""
        return [
            (reg, want, got)
            for reg, want in sorted(self.shadow.items())
            for got in (self.r(reg),)
            if got != want
        ]

    def status(self):
        s = self.r(0)
        return {
            "sys_init": bool(s & 0x80),  # still initialising
            "lol_b": bool(s & 0x40),  # PLL B not locked
            "lol_a": bool(s & 0x20),  # PLL A not locked
            "los_clkin": bool(s & 0x10),  # no signal on CLKIN
            "los_xtal": bool(s & 0x08),  # no signal on the crystal pins
            "revid": s & 3,
            "raw": s,
        }

    def _fault_mask(self):
        """Status bits that must be clear: loss of lock on a PLL in use, loss of reference."""
        mask = 0x10 if self.src == "clkin" else 0x08
        for pll in self.plls:
            mask |= 0x40 if pll else 0x20
        return mask

    def locked(self):
        """True if the reference is present and every PLL in use reports lock."""
        return bool(self.plls) and not self.r(0) & self._fault_mask()

    def clear_sticky(self):
        """Clear the latched status bits (register 1)."""
        self.i2c.writeto_mem(self.addr, 1, b"\x00")

    def lost_lock(self):
        """True if lock or the reference was lost since clear_sticky()."""
        return bool(self.r(1) & self._fault_mask())

    def reset(self):
        """Outputs off and powered down, reference source set, spread spectrum off.

        The first two steps of the data sheet's procedure. Its third, the
        interrupt masks of register 2, is for the INTR pin of the Si5351C.
        """
        self.wait_ready()
        self.shadow = {}
        self.plls = {}
        self.w(3, 0xFF)  # all outputs disabled
        time.sleep(STEP_GAP)
        for reg in range(16, 24):
            self.w(reg, 0x80)  # powered down
        time.sleep(STEP_GAP)
        self.w(15, 0x0C if self.src == "clkin" else 0x00)  # both PLLs' source
        cap = {6: 0x40, 8: 0x80, 10: 0xC0}[self.load_pf]
        self.w(183, cap | 0x12)
        self.w(149, self.r(149) & 0x7F)  # spread spectrum off
        self.w(165, bytes(3))  # no phase offset on CLK0..2
        # The R dividers and divide-by-4 bits: set_output() rewrites them for the
        # output it sets, but a test that used CLK1 can leave its R divider set.
        for reg in (44, 52, 60):
            self.w(reg, 0)

    def set_pll(self, pll, a, int_mode=None):
        """Set PLL A (0) or B (1) to ref * a. Follow with reset_plls().

        a is a whole number, or a fraction (n, c) for ref * n / c, such as
        (169, 2) for 84.5: the PLL then runs in its fractional mode, and the
        frequency is still an exact ratio of the reference.

        int_mode: the PLL's integer-mode bit (FBA_INT, FBB_INT). None follows
        AN619 3.2.1, which allows it only for even multipliers; True sets it
        whatever the multiplier (measured on 2026-12-05: an odd multiplier
        still gives the exact frequency); False leaves it clear. With a
        fraction the bit is always clear.
        """
        if isinstance(a, tuple) and a[0] % a[1] == 0:
            a = a[0] // a[1]
        if isinstance(a, tuple):
            n, c = a
            if not (1 < c < 1 << 20 and A_MIN * c <= n <= A_MAX * c):
                raise ValueError("PLL multiplier %d/%d outside %d..%d" % (n, c, A_MIN, A_MAX))
            if not VCO_MIN <= self.ref * n // c <= VCO_MAX:
                raise ValueError("VCO %d Hz outside 600..900 MHz" % (self.ref * n // c))
            self.w(26 + 8 * pll, _frac_params(n // c, n % c, c))
            self.w(22 + pll, 0x80)
            self.plls[pll] = a
            return
        if not A_MIN <= a <= A_MAX:
            raise ValueError("PLL multiplier %d outside %d..%d" % (a, A_MIN, A_MAX))
        if not VCO_MIN <= self.ref * a <= VCO_MAX:
            raise ValueError("VCO %d Hz outside 600..900 MHz" % (self.ref * a))
        self.w(26 + 8 * pll, _int_params(a))
        # With the bit clear the PLL runs in the normal mode with no fraction,
        # which is still exact.
        if int_mode is None:
            int_mode = a % 2 == 0
        self.w(22 + pll, 0x80 | (0x40 if int_mode else 0))
        self.plls[pll] = a

    def set_output(self, clk, pll, d, drive_ma=8):
        """Route CLK0..2 from a PLL through the even divider d and power it up."""
        if not (D_MIN <= d <= D_MAX and d % 2 == 0):
            raise ValueError("output divider %d is not even in %d..%d" % (d, D_MIN, D_MAX))
        drive = {2: 0, 4: 1, 6: 2, 8: 3}[drive_ma]
        self.w(42 + 8 * clk, _int_params(d))
        # integer mode | PLL select | source = own divider | drive
        self.w(16 + clk, 0x40 | (pll << 5) | 0x0C | drive)

    def reset_plls(self):
        """Reset both PLLs, which also aligns the outputs, and wait for lock. Needed after set_pll.

        Returns True once the chip is ready, the reference is present and
        the PLLs in use (both, if none was set) have reported lock without a
        break for LOCK_HOLD; False if that has not happened in LOCK_TIMEOUT.
        The latched status bits are cleared at the end.
        """
        self.wait_ready()
        time.sleep(STEP_GAP)
        self.i2c.writeto_mem(self.addr, 177, bytes([PLL_RESET]))  # the bits clear themselves
        time.sleep(STEP_GAP)
        mask = 0x80 | self._fault_mask() | (0 if self.plls else 0x60)
        need = int(LOCK_HOLD / POLL)
        good = polls = 0
        self.lock_s = None
        while polls < int(LOCK_TIMEOUT / POLL):
            polls += 1
            good = 0 if self.r(0) & mask else good + 1
            if good >= need:
                self.lock_s = STEP_GAP + polls * POLL
                break
            time.sleep(POLL)
        self.clear_sticky()
        return self.lock_s is not None

    def enable(self, clks):
        """Enable exactly these outputs (a list of 0..2)."""
        mask = 0xFF
        for clk in clks:
            mask &= ~(1 << clk)
        self.w(3, mask)

    def off(self):
        self.w(3, 0xFF)
        for reg in range(16, 24):
            self.w(reg, 0x80)

    def setup(self, freqs, drive_ma=8):
        """Program freqs = {clk: Hz}, clk in 0..2. Returns {clk: (Hz, pll, vco, a, d)}.

        The outputs are enabled only if the PLLs locked; if they did not,
        the outputs stay disabled and locked() is False. OSError if a
        register does not hold what was written.
        """
        vcos, out = [], {}
        for clk in sorted(freqs):
            vco, a, d = plan(self.ref, freqs[clk])
            if vco not in vcos:
                if len(vcos) == 2:
                    raise ValueError("more than two VCO frequencies needed")
                vcos.append(vco)
            out[clk] = (freqs[clk], vcos.index(vco), vco, a, d)

        self.setup_plan({clk: (a, d) for clk, (_, _, _, a, d) in out.items()}, drive_ma)
        return out

    def setup_plan(self, plan, drive_ma=8, int_mode=None):
        """Program plan = {clk: (a, d)}: CLKn = ref * a / d, clk in 0..2. Returns {clk: pll}.

        For carriers that are not a whole number of hertz, such as
        ref * 76 / 42, and for multipliers that are fractions, such as
        ((169, 2), 40) for ref * 84.5 / 40 (see set_pll()). At most two
        different multipliers. int_mode: see set_pll(). The outputs are enabled only if the PLLs locked; OSError
        if a register does not hold what was written.
        """
        mults = []
        for clk in sorted(plan):
            a = plan[clk][0]
            if a not in mults:
                if len(mults) == 2:
                    raise ValueError("more than two PLL multipliers needed")
                mults.append(a)
        self.reset()
        for pll, a in enumerate(mults):
            self.set_pll(pll, a, int_mode)
        for clk in sorted(plan):
            a, d = plan[clk]
            self.set_output(clk, mults.index(a), d, drive_ma)
        bad = self.verify()
        if bad:
            raise OSError("Si5351 registers changed after writing: %s" % bad)
        if self.reset_plls():
            self.enable(sorted(plan))
        return {clk: mults.index(plan[clk][0]) for clk in plan}
