import time, rp2, fieldtest as ft
from si5351 import Si5351
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
REF = 9999996.59
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
exp = (REF * 81 / 80, REF, REF * 76 / 42)
print('All at 2 mA. CLK0 x81 /80, CLK2 x76 /42, both PLL integer bits on, CLK1 = copy of the reference. 8 s after each programming.')
print('prog   CLK0 error Hz (mean ppm)            CLK1 ref copy error Hz    CLK2 error Hz (mean ppm)            ratio outside limit   sticky')
try:
    for k in range(12):
        si.reset()
        si.set_pll(0, 81); si.set_pll(1, 76)
        si.w(22, 0xC0); si.w(23, 0xC0)
        si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
        si.w(187, si.r(187) | 0x40); si.w(17, 0x00)
        si.reset_plls(); si.enable([0, 1, 2])
        time.sleep(1.0); si.clear_sticky()
        sms = ft.start_pps_counters((6, 4))
        xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
        xa.active(1)
        order = [sms[0], xa, sms[1]]
        rows, first, last = [], True, time.ticks_ms()
        while len(rows) < 8 and time.ticks_diff(time.ticks_ms(), last) < 3500:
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
        d = [[r[i] - exp[i] for r in rows] for i in range(3)]
        bad = len([1 for r in rows if abs(1701 * r[2] - 3040 * r[0]) > 4741])
        print('%3d   %+9.1f to %+9.1f (%+8.2f)    %+5.1f to %+5.1f    %+9.1f to %+9.1f (%+8.2f)    %d of %d    %02x' % (
            k, min(d[0]), max(d[0]), sum(d[0]) / len(rows) / exp[0] * 1e6, min(d[1]), max(d[1]),
            min(d[2]), max(d[2]), sum(d[2]) / len(rows) / exp[2] * 1e6, bad, len(rows), si.r(1) & 0xE8))
finally:
    si.off(); print('outputs off')
