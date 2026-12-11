# Where do the large disturbances come from: the reference as the chip receives it, or the PLL?
# CLK0 = ref * 81 / 80 (PLL A) at 2 mA and CLK1 = the reference copy through /8 (no PLL in its
# way), CLK2 off. Both counted between PPS edges. A line for every second that is not clean
# (CLK0 more than 2 counts from the median of the last quiet seconds, or the copy more than one
# count = 8 reference edges out), and a summary line every STEP_S seconds with the reference's
# frequency from the quiet seconds.
#
#     mpremote run experiments/ref_watch2.py
import time, rp2, fieldtest as ft
from si5351 import Si5351
TOTAL_S = 480
STEP_S = 30
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
si.reset()
si.set_pll(0, 81)
si.set_pll(1, 81)                               # unused, but programmed: after a power-up PLL B has no
                                                # settings and its loss-of-lock flag would stay set
si.set_output(0, 0, 80, 2)
si.w(52, 0x30)                                  # CLK1's R divider: /8
si.w(187, si.r(187) | 0x40); si.w(17, 0x00)     # CLK1 = the reference, 2 mA
ok = si.reset_plls()
si.enable([0, 1])
time.sleep(1.0)
print('locked %s, status %02x, latched %02x' % (ok, si.r(0), si.r(1)))
si.clear_sticky()
sm0 = ft.start_pps_counters((6,))[0]
sm1 = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
sm1.active(1)
quiet, bad, skip, n = [], 0, 1, 0
t0 = t_step = time.ticks_ms()
try:
    while time.ticks_diff(time.ticks_ms(), t0) < TOTAL_S * 1000:
        if sm0.rx_fifo() and sm1.rx_fifo():
            c0, c1 = ft.pps_word(sm0), ft.pps_word(sm1)
            if skip:
                skip -= 1
            else:
                n += 1
                live, sticky = si.r(0), si.r(1) & 0xE8
                if sticky:
                    si.clear_sticky()
                m0 = sorted(quiet)[len(quiet) // 2] if quiet else c0
                e1 = c1 * 8 - (m0 * 80 + 40) // 81          # the copy's edges less the reference's, from CLK0's median
                if abs(c0 - m0) > 2 or abs(e1) > 8 or sticky:
                    bad += 1
                    print('%4d s  CLK0 %+d Hz   reference copy %+d edges   status %02x latched %02x' % (
                        time.ticks_diff(time.ticks_ms(), t0) // 1000, c0 - m0, e1, live, sticky))
                else:
                    quiet.append(c0)
                    quiet = quiet[-STEP_S:]
        if time.ticks_diff(time.ticks_ms(), t_step) >= STEP_S * 1000:
            t_step = time.ticks_ms()
            if quiet:
                ref_mhz = sum(quiet) * 80 * 1000 // (81 * len(quiet))
                print('%4d s  -- reference %d.%03d Hz (%+.3f ppm) from the last %d quiet s; %d s disturbed of %d so far' % (
                    time.ticks_diff(time.ticks_ms(), t0) // 1000, ref_mhz // 1000, ref_mhz % 1000,
                    (ref_mhz - 10000000000) / 10000.0, len(quiet), bad, n))
        time.sleep_ms(20)
finally:
    sm1.active(0)
    ft.stop_counters([sm0])
    si.off()
print('%d s disturbed of %d; outputs off' % (bad, n))
