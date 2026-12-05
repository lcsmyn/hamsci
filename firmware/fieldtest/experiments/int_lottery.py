import time, rp2, fieldtest as ft
from si5351 import Si5351
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
REF = 9999996.59
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
exp = (REF * 81 / 80, REF, REF * 76 / 42)
print('All at 2 mA. CLK0 = PLL A x81 /80, CLK2 = PLL B x76 /42, CLK1 = copy of the reference. 2 s after each programming.')
print('The PLL integer bits (registers 22 and 23, bit 6) are off and on in turn.')
print('prog  bits   CLK0 error Hz     mean ppm | ref copy | CLK2 error Hz       mean ppm')
res = {False: [], True: []}
try:
    for k in range(60):
        on = k % 2 == 1
        si.reset()
        si.set_pll(0, 81); si.set_pll(1, 76)
        si.w(22, 0xC0 if on else 0x80); si.w(23, 0xC0 if on else 0x80)
        si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
        si.w(187, si.r(187) | 0x40); si.w(17, 0x00)
        si.reset_plls(); si.enable([0, 1, 2])
        time.sleep(1.0); si.clear_sticky()
        sms = ft.start_pps_counters((6, 4))
        xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
        xa.active(1)
        order = [sms[0], xa, sms[1]]
        rows, first, last = [], True, time.ticks_ms()
        while len(rows) < 2 and time.ticks_diff(time.ticks_ms(), last) < 3500:
            if min([sm.rx_fifo() for sm in order]):
                c = [ft.pps_word(sm) for sm in order]
                last = time.ticks_ms()
                if first:
                    first = False
                else:
                    rows.append(c)
        ft.stop_counters(sms); xa.active(0)
        if not rows:
            print('%3d   %s   no counts' % (k, 'ON ' if on else 'off')); continue
        d = [[r[i] - exp[i] for r in rows] for i in range(3)]
        ppm = sum(d[0]) / len(rows) / exp[0] * 1e6
        res[on].append(ppm)
        print('%3d   %s   %-16s %+9.2f | %-7s | %-18s %+9.2f  r22=%02x r23=%02x%s' % (
            k, 'ON ' if on else 'off', ' '.join(['%+.0f' % v for v in d[0]]), ppm,
            ' '.join(['%+.0f' % v for v in d[1]]),
            ' '.join(['%+.0f' % v for v in d[2]]), sum(d[2]) / len(rows) / exp[2] * 1e6,
            si.r(22), si.r(23), '  sticky %02x' % (si.r(1) & 0xE8) if si.r(1) & 0xE8 else ''))
    for on in (False, True):
        v = sorted(res[on])
        print('bits %s: %d programmings; CLK0 over 100 ppm in %d, 5 to 100 ppm in %d, 1 to 5 ppm in %d, under 1 ppm in %d; median %+.2f ppm, highest %+.1f ppm' % (
            'ON ' if on else 'off', len(v), len([x for x in v if x > 100]), len([x for x in v if 5 < x <= 100]),
            len([x for x in v if 1 < x <= 5]), len([x for x in v if x <= 1]), v[len(v) // 2], v[-1]))
finally:
    si.off(); print('outputs off')
