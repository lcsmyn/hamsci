"""The Si5351 field-test driver (firmware/fieldtest/si5351.py), on a fake bus."""

import importlib.util
import pathlib

import pytest

_path = pathlib.Path(__file__).parents[1] / "firmware" / "fieldtest" / "si5351.py"
_spec = importlib.util.spec_from_file_location("si5351", _path)
si5351 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(si5351)


class FakeI2C:
    """A register file behind the machine.I2C calls the driver uses."""

    def __init__(self, status=0x00):
        self.reg = {0: status, 149: 0x80, 177: 0x00}  # spread spectrum on, to be cleared
        self.writes = []
        self.drop = {}  # register -> number of writes to it that are lost
        self.unlocked_reads = 0  # status reads after a PLL reset that show both PLLs unlocked

    def writeto_mem(self, addr, reg, data):
        assert addr == si5351.ADDR
        for i, value in enumerate(data):
            self.writes.append((reg + i, value))
            if self.drop.get(reg + i):
                self.drop[reg + i] -= 1
                continue
            self.reg[reg + i] = value
        if reg == 177:
            self.after_reset = self.unlocked_reads

    after_reset = 0

    def readfrom_mem(self, addr, reg, n):
        assert addr == si5351.ADDR
        if reg == 0 and self.after_reset:
            self.after_reset -= 1
            return bytes([self.reg[0] | 0x60])
        return bytes(self.reg.get(reg + i, 0) for i in range(n))


def _p1(reg, base):
    return ((reg[base + 2] & 3) << 16) | (reg[base + 3] << 8) | reg[base + 4]


@pytest.mark.parametrize(
    "f, vco, a, d",
    [(10_125_000, 810_000_000, 81, 80), (18_125_000, 870_000_000, 87, 48)],
)
def test_plan_beacon_carriers(f, vco, a, d):
    assert si5351.plan(10_000_000, f) == (vco, a, d)
    assert 10_000_000 * a == f * d


def test_plan_is_exact_or_raises():
    for f in range(1_000_000, 30_000_000, 137_000):
        try:
            vco, a, d = si5351.plan(10_000_000, f)
        except ValueError:
            continue
        assert 10_000_000 * a == f * d == vco
        assert si5351.VCO_MIN <= vco <= si5351.VCO_MAX
        assert d % 2 == 0 and 15 <= a <= 90
    with pytest.raises(ValueError):
        si5351.plan(10_000_000, 10_125_001)


def test_setup_registers():
    i2c = FakeI2C()
    si = si5351.Si5351(i2c, ref=10_000_000)  # reference on the crystal pins
    out = si.setup({0: 10_125_000, 2: 18_125_000})
    reg = i2c.reg

    assert out == {
        0: (10_125_000, 0, 810_000_000, 81, 80),
        2: (18_125_000, 1, 870_000_000, 87, 48),
    }
    assert reg[15] == 0x00  # both PLLs from the crystal pins
    assert reg[183] == 0xD2  # 10 pF, reserved bits as AN619 asks
    assert reg[149] == 0x00  # spread spectrum off
    assert [reg[165], reg[166], reg[167]] == [0, 0, 0]  # no phase offsets
    # AN619: P1 = 128 a - 512, P2 = 0, P3 = 1 for a divider of exactly a
    assert _p1(reg, 26) == 128 * 81 - 512 and reg[27] == 1  # PLL A
    assert _p1(reg, 34) == 128 * 87 - 512 and reg[35] == 1  # PLL B
    assert _p1(reg, 42) == 128 * 80 - 512 and reg[43] == 1  # MS0
    assert _p1(reg, 58) == 128 * 48 - 512 and reg[59] == 1  # MS2
    for base in (26, 34, 42, 58):
        assert reg[base] == 0  # P3 high byte
        assert [reg[base + i] for i in (5, 6, 7)] == [0, 0, 0]  # P2 = 0
    assert reg[16] == 0x4F  # CLK0: on, integer mode (80 is even), PLL A, 8 mA
    assert reg[18] == 0x6F  # CLK2: the same on PLL B (48 is even)
    assert reg[17] == 0x80  # CLK1 powered down
    # 81 and 87 are odd: the PLLs must not be put in integer mode (AN619 3.2.1)
    assert reg[22] == 0x80 and reg[23] == 0x80
    assert reg[3] == 0xFA  # CLK0 and CLK2 enabled, the rest off
    assert reg[177] == 0xAC  # both PLLs reset, the data sheet's value
    # the outputs come on only after the PLL reset
    order = [r for r, _ in i2c.writes]
    assert order.index(177) < len(order) - 1 - order[::-1].index(3)
    assert si.plls == {0: 81, 1: 87}


def test_even_pll_multiplier_uses_integer_mode():
    i2c = FakeI2C()
    si = si5351.Si5351(i2c)
    si.reset()
    si.set_pll(0, 80)
    si.set_pll(1, 75)
    assert i2c.reg[22] == 0xC0  # FBA_INT set for 80
    assert i2c.reg[23] == 0x80  # not for 75


def test_clkin_source_and_load():
    i2c = FakeI2C()
    si5351.Si5351(i2c, ref=25_000_000, src="clkin", load_pf=8).setup({0: 10_000_000})
    assert i2c.reg[15] == 0x0C
    assert i2c.reg[183] == 0x92
    assert i2c.reg[3] == 0xFE


def test_locked_checks_reference_and_used_plls():
    i2c = FakeI2C()
    si = si5351.Si5351(i2c)
    assert not si.locked()  # nothing set up yet
    si.setup({0: 10_125_000})  # PLL A only
    i2c.reg[0] = 0x40  # PLL B unlocked: not in use
    assert si.locked()
    i2c.reg[0] = 0x20  # PLL A unlocked
    assert not si.locked()
    i2c.reg[0] = 0x08  # no signal on the crystal pins
    assert not si.locked()
    i2c.reg[0] = 0x10  # CLKIN loss of signal: not the source
    assert si.locked()
    si.setup({0: 10_125_000, 2: 18_125_000})
    i2c.reg[0] = 0x40
    assert not si.locked()


def test_sticky_status():
    i2c = FakeI2C()
    si = si5351.Si5351(i2c)
    si.setup({0: 10_125_000, 2: 18_125_000})
    i2c.reg[1] = 0xE0
    assert si.lost_lock()
    si.clear_sticky()
    assert i2c.reg[1] == 0 and not si.lost_lock()
    i2c.reg[1] = 0x80  # SYS_INIT alone is not a loss of lock
    assert not si.lost_lock()


def test_verify_reports_registers_that_changed():
    i2c = FakeI2C()
    si = si5351.Si5351(i2c)
    si.setup({0: 10_125_000, 2: 18_125_000})
    assert si.verify() == []
    i2c.reg[30] ^= 0x01
    assert si.verify() == [(30, i2c.reg[30] ^ 0x01, i2c.reg[30])]


def test_enable_and_off():
    i2c = FakeI2C()
    si = si5351.Si5351(i2c)
    si.setup({0: 10_125_000, 2: 18_125_000})
    si.enable([2])
    assert i2c.reg[3] == 0xFB
    si.enable([])
    assert i2c.reg[3] == 0xFF
    si.off()
    assert i2c.reg[3] == 0xFF and all(i2c.reg[r] == 0x80 for r in range(16, 24))


def test_bad_arguments():
    with pytest.raises(ValueError):
        si5351.Si5351(FakeI2C(), src="gps")
    si = si5351.Si5351(FakeI2C())
    with pytest.raises(ValueError):  # three VCO frequencies
        si.setup({0: 10_125_000, 1: 18_125_000, 2: 10_000_000})
    with pytest.raises(ValueError):  # VCO below 600 MHz
        si.set_pll(0, 59)
    with pytest.raises(ValueError):
        si.set_pll(0, 91)
    with pytest.raises(ValueError):  # odd divider
        si.set_output(0, 0, 81)
    with pytest.raises(ValueError):
        si.set_output(0, 0, 4)


def test_a_lost_write_is_repeated():
    i2c = FakeI2C()
    i2c.drop = {30: 1, 16: 2}
    si = si5351.Si5351(i2c)
    si.setup({0: 10_125_000, 2: 18_125_000})
    assert si.rewrites >= 2 and si.verify() == []
    assert i2c.reg[16] == 0x4F and i2c.reg[3] == 0xFA


def test_a_register_that_will_not_take_the_value_raises():
    i2c = FakeI2C()
    i2c.drop = {30: 99}
    si = si5351.Si5351(i2c)
    with pytest.raises(OSError):
        si.setup({0: 10_125_000})
    assert i2c.reg.get(3) == 0xFF  # the outputs were never enabled


def test_no_write_during_system_initialization():
    i2c = FakeI2C(status=0x80)
    si = si5351.Si5351(i2c)
    with pytest.raises(OSError):
        si.reset()
    assert i2c.writes == []


def test_outputs_wait_for_lock():
    i2c = FakeI2C()
    i2c.unlocked_reads = 7
    si = si5351.Si5351(i2c)
    si.setup({0: 10_125_000, 2: 18_125_000})
    assert si.lock_s is not None and si.lock_s >= si5351.LOCK_HOLD
    assert i2c.after_reset == 0 and i2c.reg[3] == 0xFA

    i2c = FakeI2C()
    si = si5351.Si5351(i2c)
    si.reset()
    i2c.reg[0] = 0x20  # PLL A never locks
    si.set_pll(0, 81)
    si.set_output(0, 0, 80)
    assert not si.reset_plls() and si.lock_s is None


def test_setup_leaves_outputs_off_without_lock(monkeypatch):
    monkeypatch.setattr(si5351, "LOCK_TIMEOUT", 0.1)
    i2c = FakeI2C()
    i2c.unlocked_reads = 10_000
    si = si5351.Si5351(i2c)
    si.setup({0: 10_125_000, 2: 18_125_000})
    assert i2c.reg[3] == 0xFF and not si.locked()


def test_setup_plan_for_a_carrier_that_is_not_whole_hertz():
    i2c = FakeI2C()
    si = si5351.Si5351(i2c, ref=10_000_000)
    assert si.setup_plan({0: (81, 80), 2: (76, 42)}, drive_ma=2) == {0: 0, 2: 1}
    reg = i2c.reg
    assert _p1(reg, 26) == 128 * 81 - 512 and _p1(reg, 34) == 128 * 76 - 512
    assert _p1(reg, 42) == 128 * 80 - 512 and _p1(reg, 58) == 128 * 42 - 512
    assert reg[22] == 0x80 and reg[23] == 0xC0  # AN619's rule: integer bit for 76, not for 81
    assert reg[16] == 0x4C and reg[18] == 0x6C  # 2 mA, PLL A and PLL B
    assert reg[17] == 0x80 and reg[3] == 0xFA
    assert si.plls == {0: 81, 1: 76}

    si.setup_plan({0: (81, 80), 2: (76, 42)}, drive_ma=2, int_mode=True)
    assert reg[22] == 0xC0 and reg[23] == 0xC0
    si.setup_plan({0: (81, 80), 2: (76, 42)}, drive_ma=2, int_mode=False)
    assert reg[22] == 0x80 and reg[23] == 0x80
    with pytest.raises(ValueError):
        si.setup_plan({0: (81, 80), 1: (76, 42), 2: (87, 48)})


def test_setup_plan_with_a_fractional_multiplier():
    """10 MHz * 84.5 / 40 = 21.125 MHz: PLL B at a + b/c = 84 + 1/2."""
    i2c = FakeI2C()
    si = si5351.Si5351(i2c, ref=10_000_000)
    assert si.setup_plan({0: (81, 80), 2: ((169, 2), 40)}, drive_ma=2) == {0: 0, 2: 1}
    reg = i2c.reg
    assert _p1(reg, 26) == 128 * 81 - 512
    assert _p1(reg, 34) == 128 * 84 + 64 - 512  # P1 = 128 a + floor(128 b / c) - 512
    assert (reg[34] << 8 | reg[35]) == 2  # P3 = c
    assert ((reg[39] & 0x0F) << 16 | reg[40] << 8 | reg[41]) == 0  # P2 = 128 b - c floor(128 b / c)
    assert reg[22] == 0x80 and reg[23] == 0x80  # no integer bit on either
    assert _p1(reg, 42) == 128 * 80 - 512 and _p1(reg, 58) == 128 * 40 - 512
    assert reg[3] == 0xFA and si.locked()
    # a fraction that is a whole number is programmed as one
    si.setup_plan({0: ((162, 2), 80), 2: ((152, 2), 42)}, drive_ma=2)
    assert reg[22] == 0x80 and reg[23] == 0xC0 and si.plls == {0: 81, 1: 76}
    # P2 that is not zero: 86 + 6/7
    si.setup_plan({2: ((608, 7), 48)})
    assert _p1(reg, 26) == 128 * 86 + 109 - 512
    assert ((reg[31] & 0x0F) << 16 | reg[32] << 8 | reg[33]) == 128 * 6 - 7 * 109
    with pytest.raises(ValueError):
        si.setup_plan({2: ((1000, 7), 48)})  # 142.9: out of range


def test_ratio():
    assert si5351.ratio((81, 80)) == (81, 80)
    assert si5351.ratio((76, 42)) == (38, 21)
    assert si5351.ratio(((169, 2), 40)) == (169, 80)
