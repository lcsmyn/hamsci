"""Si5351 with integer dividers (MicroPython; also runs on a PC for tests).

Each output is ref * a / d with a an integer PLL multiplier (15..90) and d an
even integer output divider, so every frequency is an exact rational multiple
of the reference. Register map and rules: Skyworks AN619.

The caller passes a machine.I2C (anything with readfrom_mem and writeto_mem).
"""

import time

ADDR = 0x60
VCO_MIN = 600_000_000
VCO_MAX = 900_000_000
A_MIN, A_MAX = 15, 90  # PLL multiplier
D_MIN, D_MAX = 6, 2048  # output divider, even (4 needs another mode)


def plan(ref, f):
    """Return (vco, a, d) with ref * a == f * d, all integers, or raise."""
    for d in range(D_MIN, D_MAX + 1, 2):
        vco = f * d
        if vco > VCO_MAX:
            break
        if vco >= VCO_MIN and vco % ref == 0 and A_MIN <= vco // ref <= A_MAX:
            return vco, vco // ref, d
    raise ValueError("no integer plan for %d Hz from a %d Hz reference" % (f, ref))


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

    def r(self, reg, n=None):
        """Read one register (an int), or n in one transfer (bytes)."""
        data = self.i2c.readfrom_mem(self.addr, reg, n or 1)
        return data if n else data[0]

    def w(self, reg, data):
        """Write one register (an int) or several from reg up (bytes)."""
        if isinstance(data, int):
            data = bytes([data])
        self.i2c.writeto_mem(self.addr, reg, data)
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
        """Outputs off and powered down, reference source set, spread spectrum off."""
        tries = 0
        while self.r(0) & 0x80:
            tries += 1
            if tries > 200:  # one second
                raise OSError("Si5351 stuck in SYS_INIT")
            time.sleep(0.005)
        self.shadow = {}
        self.plls = {}
        self.w(3, 0xFF)  # all outputs disabled
        for reg in range(16, 24):
            self.w(reg, 0x80)  # powered down
        self.w(15, 0x0C if self.src == "clkin" else 0x00)  # both PLLs' source
        cap = {6: 0x40, 8: 0x80, 10: 0xC0}[self.load_pf]
        self.w(183, cap | 0x12)
        self.w(149, self.r(149) & 0x7F)  # spread spectrum off
        self.w(165, bytes(3))  # no phase offset on CLK0..2
        # The R dividers and divide-by-4 bits: set_output() rewrites them for the
        # output it sets, but a test that used CLK1 can leave its R divider set.
        for reg in (44, 52, 60):
            self.w(reg, 0)

    def set_pll(self, pll, a):
        """Set PLL A (0) or B (1) to ref * a. Follow with reset_plls()."""
        if not A_MIN <= a <= A_MAX:
            raise ValueError("PLL multiplier %d outside %d..%d" % (a, A_MIN, A_MAX))
        if not VCO_MIN <= self.ref * a <= VCO_MAX:
            raise ValueError("VCO %d Hz outside 600..900 MHz" % (self.ref * a))
        self.w(26 + 8 * pll, _int_params(a))
        # Integer mode is only for even values (AN619 3.2.1). An odd multiplier
        # runs in the normal mode with no fraction, which is still exact.
        self.w(22 + pll, 0x80 | (0x40 if a % 2 == 0 else 0))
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
        """Reset both PLLs, which also aligns the outputs. Needed after set_pll."""
        self.i2c.writeto_mem(self.addr, 177, bytes([self.r(177) | 0xA0]))
        time.sleep(0.01)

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
        """Program freqs = {clk: Hz}, clk in 0..2. Returns {clk: (Hz, pll, vco, a, d)}."""
        vcos, out = [], {}
        for clk in sorted(freqs):
            vco, a, d = plan(self.ref, freqs[clk])
            if vco not in vcos:
                if len(vcos) == 2:
                    raise ValueError("more than two VCO frequencies needed")
                vcos.append(vco)
            out[clk] = (freqs[clk], vcos.index(vco), vco, a, d)

        self.reset()
        for pll, vco in enumerate(vcos):
            self.set_pll(pll, vco // self.ref)
        for clk, (_, pll, _, _, d) in out.items():
            self.set_output(clk, pll, d, drive_ma)
        self.reset_plls()
        self.enable(list(out))
        return out
