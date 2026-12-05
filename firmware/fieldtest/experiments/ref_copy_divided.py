# Does the reference copy carry extra edges that only show after a divider inside the chip?
# All at 2 mA. CLK0 = PLL A x81 /80, CLK2 = PLL B x76 /42, both PLL integer bits on, at full rate.
# CLK1 = the oscillator pass-through (the reference copy), through its R divider:
# /1 (10 MHz at the pin), /2 (5 MHz), /128 (78.125 kHz). The R divider is a counter inside
# the chip; the Pico only sees its output.
#
#     mpremote run experiments/ref_copy_divided.py
import time, rp2, fieldtest as ft
from si5351 import Si5351
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
REF = 9999996.59
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
RDIV = {1: 0x00, 2: 0x10, 8: 0x30, 128: 0x70}
ORDER = (1, 2, 128, 8)   # R divider used at successive programmings
ROUNDS = 8
print('prog  CLK1 = ref copy /R    CLK0 error Hz    mean ppm | CLK1 error Hz        mean ppm | CLK2 error Hz        mean ppm | reg 52')
try:
    for k in range(ROUNDS * len(ORDER)):
        r = ORDER[k % len(ORDER)]
        exp = (REF * 81 / 80, REF / r, REF * 76 / 42)
        si.reset()
        si.set_pll(0, 81); si.set_pll(1, 76)
        si.w(22, 0xC0); si.w(23, 0xC0)
        si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
        si.w(52, RDIV[r])
        si.w(187, si.r(187) | 0x40); si.w(17, 0x00)
        si.reset_plls(); si.enable([0, 1, 2])
        time.sleep(1.0); si.clear_sticky()
        sms = ft.start_pps_counters((6, 4))
        xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
        xa.active(1)
        order = [sms[0], xa, sms[1]]
        rows, first, last = [], True, time.ticks_ms()
        while len(rows) < 3 and time.ticks_diff(time.ticks_ms(), last) < 3500:
            if min([sm.rx_fifo() for sm in order]):
                c = [ft.pps_word(sm) for sm in order]
                last = time.ticks_ms()
                if first:
                    first = False
                else:
                    rows.append(c)
        ft.stop_counters(sms); xa.active(0)
        if not rows:
            print('%3d   /%-3d   no counts' % (k, r)); continue
        d = [[x[i] - exp[i] for x in rows] for i in range(3)]
        print('%3d   /%-3d   %-22s %+9.2f | %-20s %+9.2f | %-22s %+9.2f | %02x%s' % (
            k, r, ' '.join(['%+.0f' % v for v in d[0]]), sum(d[0]) / len(rows) / exp[0] * 1e6,
            ' '.join(['%+.1f' % v for v in d[1]]), sum(d[1]) / len(rows) / exp[1] * 1e6,
            ' '.join(['%+.0f' % v for v in d[2]]), sum(d[2]) / len(rows) / exp[2] * 1e6,
            si.r(52), '  sticky %02x' % (si.r(1) & 0xE8) if si.r(1) & 0xE8 else ''))
finally:
    si.off(); print('outputs off')
