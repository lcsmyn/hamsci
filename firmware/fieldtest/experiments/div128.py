import time, rp2, fieldtest as ft
from si5351 import Si5351
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
REF = 9999996.59
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
print('All at 2 mA. PLL A x81 /80, PLL B x76 /42, both PLL integer bits on, CLK1 = copy of the reference. 4 s after each programming.')
def variant(tag, r0, r2, n=10):
    exp = (REF * 81 / 80 / r0, REF, REF * 76 / 42 / r2)
    print()
    print('%s   (expected CLK0 %.2f Hz, CLK2 %.2f Hz; one count is %.1f and %.1f ppm)' % (
        tag, exp[0], exp[2], 1e6 / exp[0], 1e6 / exp[2]))
    print('prog   CLK0 error Hz each second        mean ppm |  CLK1 ref copy | CLK2 error Hz each second          mean ppm | reg 44, 60')
    for k in range(n):
        si.reset()
        si.set_pll(0, 81); si.set_pll(1, 76)
        si.w(22, 0xC0); si.w(23, 0xC0)
        si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
        if r0 == 128:
            si.w(44, 0x70)      # R0 divider: /128
        if r2 == 128:
            si.w(60, 0x70)      # R2 divider: /128
        si.w(187, si.r(187) | 0x40); si.w(17, 0x00)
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
            print('%3d   no counts (reg 44 %02x, 60 %02x)' % (k, si.r(44), si.r(60))); continue
        d = [[r[i] - exp[i] for r in rows] for i in range(3)]
        print('%3d   %-34s %+9.1f |  %s | %-34s %+9.1f | %02x %02x%s' % (
            k, ' '.join(['%+.1f' % v for v in d[0]]), sum(d[0]) / len(rows) / exp[0] * 1e6,
            ' '.join(['%+.0f' % v for v in d[1]]),
            ' '.join(['%+.1f' % v for v in d[2]]), sum(d[2]) / len(rows) / exp[2] * 1e6,
            si.r(44), si.r(60), '  sticky %02x' % (si.r(1) & 0xE8) if si.r(1) & 0xE8 else ''))
try:
    variant('A: CLK0 divided by 128 (79.1 kHz), CLK2 at full rate (18.095 MHz)', 128, 1)
    variant('B: CLK0 at full rate (10.125 MHz), CLK2 divided by 128 (141.4 kHz)', 1, 128)
    variant('C: both divided by 128', 128, 128)
finally:
    si.off(); print('outputs off')
