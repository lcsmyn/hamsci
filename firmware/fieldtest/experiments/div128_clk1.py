import time, rp2, fieldtest as ft
from si5351 import Si5351, _int_params
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
REF = 9999996.59
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
print('All at 2 mA. CLK0 = PLL A x81 /80 and CLK2 = PLL B x76 /42 at full rate, both PLL integer bits on. 4 s after each programming.')
def variant(tag, pll, d, n):
    exp = (REF * 81 / 80, REF * (81 if pll == 0 else 76) / d / 128, REF * 76 / 42)
    print()
    print('%s   (expected CLK1 %.2f Hz; one count is %.1f ppm)' % (tag, exp[1], 1e6 / exp[1]))
    print('prog   CLK0 error Hz each second          mean ppm | CLK1 error Hz each second   mean ppm | CLK2 error Hz each second          mean ppm')
    for k in range(n):
        si.reset()
        si.set_pll(0, 81); si.set_pll(1, 76)
        si.w(22, 0xC0); si.w(23, 0xC0)
        si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
        si.w(50, _int_params(d)); si.w(52, 0x70)        # MS1 = /d, then R1 = /128
        si.w(17, 0x4C | (pll << 5))                     # CLK1: integer mode, its PLL, own divider, 2 mA
        si.reset_plls(); si.enable([0, 1, 2])
        time.sleep(1.0); si.clear_sticky()
        sms = ft.start_pps_counters((6, 4))
        xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
        xa.active(1)
        order = [sms[0], xa, sms[1]]
        rows, first, last = [], True, time.ticks_ms()
        while len(rows) < 4 and time.ticks_diff(time.ticks_ms(), last) < 3500:
            if min([sm.rx_fifo() for sm in order]):
                c = [ft.pps_word(sm) for sm in order]
                last = time.ticks_ms()
                if first:
                    first = False
                else:
                    rows.append(c)
        ft.stop_counters(sms); xa.active(0)
        if not rows:
            print('%3d   no counts' % k); continue
        d_ = [[r[i] - exp[i] for r in rows] for i in range(3)]
        print('%3d   %-36s %+9.1f | %-26s %+9.1f | %-36s %+9.1f%s' % (
            k, ' '.join(['%+.0f' % v for v in d_[0]]), sum(d_[0]) / len(rows) / exp[0] * 1e6,
            ' '.join(['%+.1f' % v for v in d_[1]]), sum(d_[1]) / len(rows) / exp[1] * 1e6,
            ' '.join(['%+.0f' % v for v in d_[2]]), sum(d_[2]) / len(rows) / exp[2] * 1e6,
            '  sticky %02x' % (si.r(1) & 0xE8) if si.r(1) & 0xE8 else ''))
try:
    variant('E: CLK1 = PLL A /80 /128 (79.1 kHz)', 0, 80, 12)
    variant('F: CLK1 = PLL B /42 /128 (141.4 kHz)', 1, 42, 12)
finally:
    si.off(); print('outputs off')
