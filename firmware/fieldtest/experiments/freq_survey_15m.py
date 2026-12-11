# Which 15 m setting is stable right now? (copy of freq_survey.py with 15 m settings) CLK0 stays 10.125 MHz (PLL A x81 /80, integer bit clear);
# CLK2 goes through the settings below in turn, 2 mA, CLK1 off, BLOCK_S seconds each, ROUNDS times.
# Each block programs the chip afresh. Settings with a fraction run PLL B in its fractional mode:
# the frequency is still an exact ratio of the reference, ref * (a + b/c) / d.
#
#     mpremote run experiments/freq_survey.py
import time, fieldtest as ft
from si5351 import Si5351
BLOCK_S = 40
ROUNDS = 2
REF_MHZ = 9999996590   # the reference in millihertz, as counted against GPS
# name, a, b, c, d: CLK2 = ref * (a + b/c) / d
SETTINGS = (
    ('18.125000 MHz  x87 /48  integer (17 m, the old pair) ', 87, 0, 1, 48),
    ('21.125000 MHz  x(84+1/2) /40  fraction              ', 84, 1, 2, 40),
    ('21.111111 MHz  x76 /36  integer                     ', 76, 0, 1, 36),
    ('21.052632 MHz  x80 /38  integer                     ', 80, 0, 1, 38),
    ('21.176471 MHz  x72 /34  integer                     ', 72, 0, 1, 34),
    ('21.190476 MHz  x89 /42  integer                     ', 89, 0, 1, 42),
)
E0 = (REF_MHZ * 81 // 80 + 500) // 1000

def pll_b(si, a, b, c):
    if b == 0:
        si.set_pll(1, a)
        return
    p1 = 128 * a + (128 * b) // c - 512
    p2 = 128 * b - c * ((128 * b) // c)
    si.w(34, bytes([(c >> 8) & 0xFF, c & 0xFF, (p1 >> 16) & 3, (p1 >> 8) & 0xFF, p1 & 0xFF,
                    ((c >> 16) & 0xF) << 4 | ((p2 >> 16) & 0xF), (p2 >> 8) & 0xFF, p2 & 0xFF]))
    si.w(23, 0x80)
    si.plls[1] = a

ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
tot = {}
print('a second is "off" if either carrier is more than 1 count from its expected count')
try:
    for rnd in range(ROUNDS):
        for name, a, b, c, d in SETTINGS:
            e2 = (REF_MHZ * (a * c + b) // (c * d) + 500) // 1000
            si.reset()
            si.set_pll(0, 81); pll_b(si, a, b, c)
            si.set_output(0, 0, 80, 2); si.set_output(2, 1, d, 2)
            locked = si.reset_plls(); si.enable([0, 2])
            time.sleep(1.0); si.clear_sticky()
            sms = ft.start_pps_counters((6, 4))
            rows, first = [], True
            t0 = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), t0) < BLOCK_S * 1000:
                if min([sm.rx_fifo() for sm in sms]):
                    w = [ft.pps_word(sm) for sm in sms]
                    if first:
                        first = False
                    elif w[0] < 15000000:
                        rows.append((w[0] - E0, w[1] - e2))
                time.sleep_ms(20)
            ft.stop_counters(sms)
            sticky = si.r(1) & 0xE8
            if not rows:
                print('%s no counts%s' % (name, '' if locked else '  NOT locked')); continue
            d0 = [r[0] for r in rows]; d2 = [r[1] for r in rows]
            off = len([1 for x, y in rows if abs(x) > 1 or abs(y) > 1])
            t = tot.setdefault(name, [0, 0, 0, 0])
            t[0] += len(rows); t[1] += off; t[2] += sum(d0); t[3] += sum(d2)
            print('%s %2d s  CLK0 %+d to %+d Hz (%+.3f ppm)  CLK2 %+d to %+d Hz (%+.3f ppm)  off %d s%s%s' % (
                name, len(rows), min(d0), max(d0), sum(d0) / len(d0) / E0 * 1e6,
                min(d2), max(d2), sum(d2) / len(d2) / e2 * 1e6, off,
                '  register 1 = %02x' % sticky if sticky else '', '' if locked else '  NOT locked'))
finally:
    si.off()
print()
for name, a, b, c, d in SETTINGS:
    t = tot.get(name)
    if t:
        print('%s %3d s, off %3d s (%3.0f %%), CLK0 mean %+.3f ppm, CLK2 mean %+.3f Hz' % (
            name, t[0], t[1], 100.0 * t[1] / t[0], t[2] / t[0] / E0 * 1e6, t[3] / t[0]))
print('outputs off')
