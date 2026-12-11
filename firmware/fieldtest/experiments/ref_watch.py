# The reference's frequency against GPS, from one carrier alone (which has been clean in every
# test): CLK0 = ref * 81 / 80 at 2 mA, CLK2 off, counted between PPS edges. One line every
# STEP_S seconds: the mean reference frequency over those seconds (their counts are back to
# back, so the sum is good to about a count: 0.01 ppm over 10 s) and the spread of the
# single-second counts.
#
#     mpremote run experiments/ref_watch.py
import time, fieldtest as ft
from si5351 import Si5351
TOTAL_S = 150
STEP_S = 10
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
si.setup_plan({0: (81, 80)}, 2)
time.sleep(1.0)
print('status %02x (01 = locked), latched %02x' % (si.r(0), si.r(1)))
si.clear_sticky()
sms = ft.start_pps_counters((6,))
rows, skip, miss = [], 1, 0
t0 = time.ticks_ms()
try:
    while time.ticks_diff(time.ticks_ms(), t0) < TOTAL_S * 1000:
        if sms[0].rx_fifo():
            w = ft.pps_word(sms[0])
            if skip:
                skip -= 1
            elif w > 15000000:
                miss += 1; rows = []
            else:
                rows.append(w)
                if len(rows) == STEP_S:
                    ref_mhz = sum(rows) * 80 * 1000 // (81 * STEP_S)      # millihertz
                    d = ref_mhz - 10000000000
                    sticky = si.r(1) & 0xE8
                    if sticky:
                        si.clear_sticky()
                    print('%4d s  reference %d.%03d Hz  (%+.3f ppm)  CLK0 counts %d to %d%s' % (
                        time.ticks_diff(time.ticks_ms(), t0) // 1000, ref_mhz // 1000, ref_mhz % 1000,
                        d / 10000.0, min(rows), max(rows), '  latched %02x' % sticky if sticky else ''))
                    rows = []
        time.sleep_ms(20)
finally:
    ft.stop_counters(sms)
    si.off()
print('missed PPS %d; outputs off' % miss)
