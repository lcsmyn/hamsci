# One carrier at a time, switched only at the output drivers. The chip is programmed ONCE
# (10.125 MHz = x81 /80 on CLK0, 18.095238 MHz = x76 /42 on CLK2, 2 mA, CLK1 off); both PLLs
# and both dividers then run without a break. Blocks of BLOCK_S seconds in turn, changed with
# register 3 (output enable) alone:  CLK0 only, CLK2 only, both (the control).
#
#     mpremote run experiments/alternate_outputs.py
import time, fieldtest as ft
from si5351 import Si5351
BLOCK_S = 30
ROUNDS = 3
REF_MHZ = 9999996590
EXP = {0: (REF_MHZ * 81 // 80 + 500) // 1000, 2: (REF_MHZ * 76 // 42 + 500) // 1000}
PIN = {0: 6, 2: 4}
STATES = (('CLK0 only', (0,)), ('CLK2 only', (2,)), ('both     ', (0, 2)))
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
si.setup_plan({0: (81, 80), 2: (76, 42)}, 2)
time.sleep(1.0); si.clear_sticky()
print('programmed once; status %02x; a second is "off" if a carrier is more than 1 count from its expected count' % si.r(0))
tot = {}
try:
    for blk in range(ROUNDS * len(STATES)):
        name, clks = STATES[blk % len(STATES)]
        si.enable(list(clks))
        sms = ft.start_pps_counters([PIN[c] for c in clks])
        rows, skip = [], 2
        t0 = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < BLOCK_S * 1000:
            if min([sm.rx_fifo() for sm in sms]):
                w = [ft.pps_word(sm) for sm in sms]
                if skip:
                    skip -= 1
                elif w[0] < 3 * EXP[clks[0]] // 2:
                    rows.append([w[i] - EXP[c] for i, c in enumerate(clks)])
            time.sleep_ms(20)
        ft.stop_counters(sms)
        sticky = si.r(1) & 0xE8
        if sticky:
            si.clear_sticky()
        if not rows:
            print('%s no counts' % name); continue
        off = len([1 for r in rows if max([abs(x) for x in r]) > 1])
        t = tot.setdefault(name, [0, 0])
        t[0] += len(rows); t[1] += off
        text = '  '.join(['CLK%d %+d to %+d Hz (%+.3f ppm)' % (
            c, min([r[i] for r in rows]), max([r[i] for r in rows]),
            sum([r[i] for r in rows]) / len(rows) / EXP[c] * 1e6) for i, c in enumerate(clks)])
        print('%s %2d s  %s  off %d s%s' % (name, len(rows), text, off, '  register 1 = %02x' % sticky if sticky else ''))
finally:
    si.off()
print()
for name, _ in STATES:
    t = tot.get(name)
    if t:
        print('%s %3d s, off %3d s (%3.0f %%)' % (name, t[0], t[1], 100.0 * t[1] / t[0]))
print('outputs off')
