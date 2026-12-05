import time, rp2, fieldtest as ft
from si5351 import Si5351
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
REF = 9999996.59   # the reference as counted in the 30 minute run
def program(si, b, d2, fba, fbb, ref_copy):
    si.reset()
    si.set_pll(0, 81); si.set_pll(1, b)
    si.w(22, 0xC0 if fba else 0x80); si.w(23, 0xC0 if fbb else 0x80)
    si.set_output(0, 0, 80, 2); si.set_output(2, 1, d2, 2)
    if ref_copy:
        si.w(187, si.r(187) | 0x40); si.w(17, 0x00)     # CLK1: reference copy, 2 mA
    si.reset_plls(); si.enable([0, 1, 2] if ref_copy else [0, 2])
    time.sleep(1.0); si.clear_sticky(); time.sleep(0.3)

print('TEST 1: all at 2 mA. CLK0 x81 /80 and CLK2 x76 /42, both PLL integer bits on. CLK1 = copy of the reference.')
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
try:
    program(si, 76, 42, True, True, True)
    print('registers 16..18 %s  22,23 %02x %02x  183 %02x  187 %02x  status %02x' % (
        ' '.join(['%02x' % si.r(r) for r in (16, 17, 18)]), si.r(22), si.r(23), si.r(183), si.r(187), si.r(0)))
    sms = ft.start_pps_counters((6, 4))
    xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
    xa.active(1)
    order = [sms[0], xa, sms[1]]
    exp = (REF * 81 / 80, REF, REF * 76 / 42)
    n, first, last, bad_ratio = 0, True, time.ticks_ms(), 0
    print('second   CLK0 error Hz (ppm)     CLK1 ref copy error Hz     CLK2 error Hz (ppm)     1701*CLK2 - 3040*CLK0 (limit 4741)')
    while n < 30 and time.ticks_diff(time.ticks_ms(), last) < 3500:
        if min([sm.rx_fifo() for sm in order]):
            c = [ft.pps_word(sm) for sm in order]
            last = time.ticks_ms()
            if first:
                first = False
                continue
            r = 1701 * c[2] - 3040 * c[0]
            bad_ratio += abs(r) > 4741
            print('%4d   %+9.1f (%+8.1f)     %+5.1f     %+9.1f (%+8.1f)     %+d' % (
                n, c[0] - exp[0], (c[0] - exp[0]) / exp[0] * 1e6, c[1] - exp[1],
                c[2] - exp[2], (c[2] - exp[2]) / exp[2] * 1e6, r))
            n += 1
    print('%d seconds, ratio outside the limit in %d, sticky %02x' % (n, bad_ratio, si.r(1) & 0xE8))
    ft.stop_counters(sms); xa.active(0)
finally:
    si.off()

print()
print('TEST 2: internal load capacitance on XA and XB (register 183). 2 mA, CLK1 off, 12 s each.')
def run(tag, cap, b, d2, fba, fbb, n=12):
    s = Si5351(i2c, ref=ft.REF_HZ, src='xtal', load_pf=cap)
    try:
        program(s, b, d2, fba, fbb, False)
        reg = s.r(183)
        c = ft.pps_counts([6, 4], n)
        if c is None:
            print('%-44s no counts' % tag); return
        out = []
        for v, e in ((c[0], REF * 81 / 80), (c[1], REF * b / d2)):
            d = [x - e for x in v]
            out.append('%+8.1f to %+8.1f Hz (mean %+8.2f ppm)' % (min(d), max(d), sum(d) / len(d) / e * 1e6))
        print('%-44s reg183=%02x  CLK0 %s   CLK2 %s   sticky %02x' % (tag, reg, out[0], out[1], s.r(1) & 0xE8))
    finally:
        s.off()
for cap in (10, 8, 6, 10, 6, 8):
    run('%2d pF  x76 /42, integer bits off' % cap, cap, 76, 42, False, False)
for cap in (10, 8, 6, 10, 6, 8):
    run('%2d pF  x76 /42, both integer bits on' % cap, cap, 76, 42, True, True)
for cap in (10, 8, 6):
    run('%2d pF  old pair x87 /48' % cap, cap, 87, 48, False, False)
print('outputs off')
