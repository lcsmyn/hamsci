# Is a carrier clean when it is the only output switching? Before the rework the high state
# needed both carrier drivers at full rate (finding 10). 2 mA, CLK1 off, BLOCK_S seconds each,
# ROUNDS times; each block programs the chip afresh with only the outputs named.
#
#     mpremote run experiments/single_carrier.py
import time, fieldtest as ft
from si5351 import Si5351
BLOCK_S = 40
ROUNDS = 2
REF_MHZ = 9999996590   # the reference in millihertz, as counted against GPS
PIN = {0: 6, 2: 4}
SETTINGS = (
    ('CLK0 alone: 10.125 MHz x81 /80          ', {0: (81, 80)}),
    ('CLK2 alone: 18.095238 MHz x76 /42        ', {2: (76, 42)}),
    ('CLK2 alone: 18.125 MHz x87 /48           ', {2: (87, 48)}),
    ('both: 10.125 MHz and 18.095238 MHz       ', {0: (81, 80), 2: (76, 42)}),
)
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
tot = {}
print('a second is "off" if a carrier is more than 1 count from its expected count')
try:
    for rnd in range(ROUNDS):
        for name, plan in SETTINGS:
            clks = sorted(plan)
            exp = [(REF_MHZ * plan[c][0] // plan[c][1] + 500) // 1000 for c in clks]
            si.setup_plan(plan, 2)
            time.sleep(1.0); si.clear_sticky()
            sms = ft.start_pps_counters([PIN[c] for c in clks])
            rows, first = [], True
            t0 = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), t0) < BLOCK_S * 1000:
                if min([sm.rx_fifo() for sm in sms]):
                    w = [ft.pps_word(sm) for sm in sms]
                    if first:
                        first = False
                    elif w[0] < 3 * exp[0] // 2:
                        rows.append([w[i] - exp[i] for i in range(len(clks))])
                time.sleep_ms(20)
            ft.stop_counters(sms)
            sticky = si.r(1) & 0xE8
            if not rows:
                print('%s no counts' % name); continue
            off = len([1 for r in rows if max([abs(x) for x in r]) > 1])
            t = tot.setdefault(name, [0, 0])
            t[0] += len(rows); t[1] += off
            text = '  '.join(['CLK%d %+d to %+d Hz (%+.3f ppm)' % (
                c, min([r[i] for r in rows]), max([r[i] for r in rows]),
                sum([r[i] for r in rows]) / len(rows) / exp[i] * 1e6) for i, c in enumerate(clks)])
            print('%s %2d s  %s  off %d s%s' % (name, len(rows), text, off, '  register 1 = %02x' % sticky if sticky else ''))
finally:
    si.off()
print()
for name, _ in SETTINGS:
    t = tot.get(name)
    if t:
        print('%s %3d s, off %3d s (%3.0f %%)' % (name, t[0], t[1], 100.0 * t[1] / t[0]))
print('outputs off')
