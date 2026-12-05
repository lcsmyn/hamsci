POINTS = [(0, 0)] * 6 + [(0, p) for p in range(0, 128, 8)] + [(1, p) for p in range(0, 128, 8)] + [(0, 0)] * 6  # (inverted, phase register)
# As phase_step.py, but the real phase of CLK1 (GP5) against the reference pass-through
# on CLK2 (GP4) is measured after every PLL B reset: both pins sampled together at 250 MS/s.
import time, rp2, fieldtest as ft
from machine import Pin
from si5351 import Si5351, _int_params
@rp2.asm_pio(in_shiftdir=rp2.PIO.SHIFT_LEFT, autopush=True, push_thresh=32, fifo_join=rp2.PIO.JOIN_RX)
def _pair():
    in_(pins, 2)
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
si.reset()
si.set_pll(0, 81); si.set_pll(1, 60)
si.set_output(0, 0, 80, 2)
si.w(50, _int_params(60))
si.w(187, si.r(187) | 0x40)
si.w(18, 0x00); si.w(17, 0x80)
si.reset_plls(); si.enable([0, 2])
sms = ft.start_pps_counters((6, 4))
Pin(5, Pin.IN)
samp = rp2.StateMachine(3, _pair, in_base=Pin(4))
samp.active(1)
pop = bytes([bin(i).count('1') for i in range(256)])
def pc(v):
    return pop[v & 255] + pop[(v >> 8) & 255] + pop[(v >> 16) & 255] + pop[(v >> 24) & 255]
def phase(words=300):
    for _ in range(8):
        samp.get()
    nx = nr = nc = nrise = nhigh = 0
    for _ in range(words):
        w = samp.get()
        r = w & 0x55555555; c = (w >> 1) & 0x55555555
        nx += pc(r ^ c); nr += pc(r); nc += pc(c)
        rise = r & (~(r >> 2)) & 0x15555555
        nrise += pc(rise); nhigh += pc(c & rise)
    tot = 16 * words
    x = nx / tot; f1 = nhigh / max(nrise, 1)
    d = 50 * x if f1 < 0.5 else 100 - 50 * x
    return d, x, f1, nr / tot, nc / tot
def take(n):
    for sm in sms:
        if sm.rx_fifo():
            ft.pps_word(sm)
    if not ft._wait_words(sms, 3500):
        return None
    [ft.pps_word(sm) for sm in sms]
    rows = []
    for _ in range(n):
        if not ft._wait_words(sms, 3500):
            return None
        rows.append([ft.pps_word(sm) for sm in sms])
    return rows
print('setting             measured: CLK1 after ref (ns), differ fraction, CLK1 high at ref rise, duty ref/CLK1 | CLK0 error Hz | ref error')
try:
    for inv, ph in POINTS:
        si.w(166, ph)
        si.w(17, 0x2F | (0x10 if inv else 0))
        i2c.writeto_mem(0x60, 177, b'\x80')
        si.enable([0, 1, 2])
        time.sleep(0.05)
        si.clear_sticky()
        p = phase()
        rows = take(2)
        q = phase()
        st = si.r(1) & 0xE8
        print('%s ph %3d  | %5.1f ns x=%.3f hi=%.2f duty %.2f/%.2f | after: %5.1f ns x=%.3f | CLK0 %s | ref %s%s' % (
            'inv' if inv else 'nor', ph, p[0], p[1], p[2], p[3], p[4], q[0], q[1],
            'no counts' if rows is None else ' '.join(['%+6d' % (r[0] - 10124997) for r in rows]),
            '' if rows is None else ' '.join(['%+3d' % (r[1] - 9999997) for r in rows]),
            '  sticky %02x' % st if st else ''))
finally:
    samp.active(0); ft.stop_counters(sms); si.off(); print('outputs off')
