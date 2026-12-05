# The quick check for the Si5351 carrier error: six settings, 12 s each, 2 mA, CLK1 off.
# Runs 1, 4 and 6 are the old pair (clean on 2026-12-05); runs 2, 3 and 5 use the
# 17 m setting x76 /42, which made both carriers run fast. After a hardware change,
# runs 2, 3 and 5 should come back within a hertz or two if the change cured it.
# The outcome is drawn at each programming, so run it several times.
#
#     mpremote run experiments/six_runs.py
import time, fieldtest as ft
from si5351 import Si5351
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
REF = 9999996.59   # the reference as counted on 2026-12-05 (MV89A control input grounded)
def run(tag, b, d2, fba, fbb, n=12):
    si.reset()
    si.set_pll(0, 81); si.set_pll(1, b)
    si.w(22, 0xC0 if fba else 0x80); si.w(23, 0xC0 if fbb else 0x80)   # PLL integer bits
    si.set_output(0, 0, 80, 2); si.set_output(2, 1, d2, 2)
    si.reset_plls(); si.enable([0, 2])
    time.sleep(1.0); si.clear_sticky(); time.sleep(0.5)
    c = ft.pps_counts([6, 4], n)
    if c is None:
        print(tag, ' no counts'); return
    out = []
    for v, e in ((c[0], REF * 81 / 80), (c[1], REF * b / d2)):
        d = [x - e for x in v]
        out.append('%+8.1f to %+8.1f Hz (mean %+8.2f ppm)' % (min(d), max(d), sum(d) / len(d) / e * 1e6))
    print('%-58s CLK0 %s   CLK2 %s   reg22=%02x reg23=%02x sticky %02x' % (
        tag, out[0], out[1], si.r(22), si.r(23), si.r(1)))
try:
    run('1 old pair: x81 bit off /80, x87 bit off /48', 87, 48, False, False)
    run('2 x81 bit off /80, x76 bit OFF /42', 76, 42, False, False)
    run('3 x81 bit off /80, x76 bit ON /42', 76, 42, False, True)
    run('4 x81 bit ON /80, x87 bit off /48', 87, 48, True, False)
    run('5 x81 bit ON /80, x76 bit ON /42', 76, 42, True, True)
    run('6 old pair again', 87, 48, False, False)
finally:
    si.off(); print('outputs off')
