N = 2  # seconds counted at each step
POINTS = [(i, p) for i in (0, 1) for p in range(0, 128, 4)]  # (inverted, phase register)
# Phase-step test: CLK0 = 10.125 MHz (PLL A x81 /80, 2 mA) is the monitor.
# CLK2 = the reference pass-through at 2 mA (counted). CLK1 = 10 MHz made by PLL B
# (x60 = 600 MHz, /60) at 8 mA, its phase stepped by CLK1_PHOFF (0.417 ns a unit) and CLK1_INV.
import time, fieldtest as ft
from si5351 import Si5351, _int_params
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
si.reset()
si.set_pll(0, 81); si.set_pll(1, 60)
si.set_output(0, 0, 80, 2)
si.w(50, _int_params(60))
si.w(187, si.r(187) | 0x40)
si.w(18, 0x00)            # CLK2: reference pass-through, 2 mA
si.w(17, 0x80)            # CLK1 off to begin with
si.reset_plls(); si.enable([0, 2])
sms = ft.start_pps_counters((6, 4))
def take(n):
    for sm in sms:
        if sm.rx_fifo():
            ft.pps_word(sm)
    if not ft._wait_words(sms, 3500):
        return None
    [ft.pps_word(sm) for sm in sms]          # the second in which the change was made
    rows = []
    for _ in range(n):
        if not ft._wait_words(sms, 3500):
            return None
        rows.append([ft.pps_word(sm) for sm in sms])
    return rows
def point(tag, n=N):
    si.clear_sticky()
    rows = take(n)
    st = si.r(1) & 0xE8
    if rows is None:
        print('%-22s no counts' % tag); return
    print('%-22s CLK0 %s   ref %s%s' % (tag, ' '.join(['%+6d' % (r[0] - 10124997) for r in rows]),
          ' '.join(['%+3d' % (r[1] - 9999997) for r in rows]), '   sticky %02x' % st if st else ''))
try:
    point('CLK1 off')
    for inv, ph in POINTS:
        si.w(166, ph)
        si.w(17, 0x2F | (0x10 if inv else 0))
        i2c.writeto_mem(0x60, 177, b'\x80')      # reset PLL B only: applies the phase
        si.enable([0, 1, 2])
        time.sleep(0.05)
        point('%s ph %3d  %5.1f ns' % ('inv' if inv else 'nor', ph, ph * 0.41667 + (50 if inv else 0)))
    si.enable([0, 2]); si.w(17, 0x80)
    point('CLK1 off')
finally:
    ft.stop_counters(sms); si.off(); print('outputs off')
