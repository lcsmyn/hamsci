# Extra edges on the reference inside the chip, counted through CLK1's R divider (/8, 2 mA),
# with no carriers, and with the old pair at 2 mA and at 8 mA.
#
#     mpremote run experiments/ref_edges_baseline.py
import time, rp2, fieldtest as ft
from si5351 import Si5351
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
REF = 9999996.59
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
def run(tag, carriers, drive, n):
    si.reset()
    si.set_pll(0, 81); si.set_pll(1, 87)
    if carriers:
        si.set_output(0, 0, 80, drive); si.set_output(2, 1, 48, drive)
    si.w(52, 0x30)                                  # R1 = /8
    si.w(187, si.r(187) | 0x40); si.w(17, 0x00)     # CLK1: reference copy, 2 mA
    si.reset_plls(); si.enable([0, 1, 2] if carriers else [1])
    time.sleep(1.0); si.clear_sticky()
    xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
    sms = ft.start_pps_counters((6, 4)) if carriers else []
    xa.active(1)
    order = [xa] + list(sms)
    rows, first, last = [], True, time.ticks_ms()
    while len(rows) < n and time.ticks_diff(time.ticks_ms(), last) < 3500:
        if min([sm.rx_fifo() for sm in order]):
            c = [ft.pps_word(sm) for sm in order]
            last = time.ticks_ms()
            if first:
                first = False
            else:
                rows.append(c)
    if sms:
        ft.stop_counters(sms)
    xa.active(0)
    if not rows:
        print('%-40s no counts' % tag); return
    e1 = REF / 8
    d1 = [r[0] - e1 for r in rows]
    line = '%-40s %d s  ref copy /8: %+.2f to %+.2f Hz, mean %+.3f Hz = %+.3f ppm = %+.1f extra reference edges a second' % (
        tag, len(rows), min(d1), max(d1), sum(d1) / len(rows), sum(d1) / len(rows) / e1 * 1e6, 8 * sum(d1) / len(rows))
    if carriers:
        d0 = [r[1] - REF * 81 / 80 for r in rows]; d2 = [r[2] - REF * 87 / 48 for r in rows]
        line += ' | CLK0 %+.0f to %+.0f Hz (%+.3f ppm)  CLK2 %+.0f to %+.0f Hz (%+.3f ppm)' % (
            min(d0), max(d0), sum(d0) / len(rows) / (REF * 81 / 80) * 1e6,
            min(d2), max(d2), sum(d2) / len(rows) / (REF * 87 / 48) * 1e6)
    print(line)
try:
    run('no carriers, PLLs running', False, 2, 20)
    run('old pair at 2 mA', True, 2, 30)
    run('old pair at 8 mA', True, 8, 20)
    run('no carriers again', False, 2, 10)
finally:
    si.off(); print('outputs off')
