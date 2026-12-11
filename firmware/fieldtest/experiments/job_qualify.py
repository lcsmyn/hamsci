# Qualify the beacon configuration for a long job: fieldtest.PLAN (10.125 MHz = x81 /80 on CLK0,
# 380/21 MHz = x76 /42 on CLK2) at fieldtest.DRIVE_MA, CLK1 off, as beacon.start() programs it.
# Blocks of BLOCK_S seconds alternate between the two choices of the PLL integer bits:
#   rule  AN619's rule: bit set for x76 (even), clear for x81 (odd)
#   both  bit set on both PLLs
# Each block programs the chip afresh (one PLL reset), so the blocks also sample the state
# the chip lands in. Both carriers are counted in every GPS second.
#
#     mpremote run experiments/job_qualify.py
import time, fieldtest as ft
from si5351 import Si5351
BLOCK_S = 150
ROUNDS = 3
MODES = (('rule', None), ('both', True))
CAP = None        # XA load capacitance register value to try (0x52 = 6 pF, 0x92 = 8 pF); None = 10 pF
REF_MHZ = 9999996590  # the reference in millihertz, as counted against GPS (MV89A control input grounded)
# Expected counts as whole numbers: MicroPython's floats are single precision,
# which is 1 Hz at 10 MHz and 2 Hz at 18 MHz.
EXP = ((REF_MHZ * 81 // 80 + 500) // 1000, (REF_MHZ * 76 // 42 + 500) // 1000)

ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
tot = {}
print('carriers against %d and %d Hz (reference 9999996.59 Hz * 81/80 and * 76/42); a second is "off" if either is more than 1 count out' % EXP)
try:
    for blk in range(ROUNDS * len(MODES)):
        name, mode = MODES[blk % len(MODES)]
        si.setup_plan(ft.PLAN, ft.DRIVE_MA, mode)
        if CAP is not None:
            si.w(183, CAP)
        time.sleep(1.0); si.clear_sticky()
        status = si.r(0)
        sms = ft.start_pps_counters((6, 4))
        rows, first, missed, gaps = [], True, 0, 0
        t0 = last = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < BLOCK_S * 1000:
            if min([sm.rx_fifo() for sm in sms]):
                c = [ft.pps_word(sm) for sm in sms]
                last = time.ticks_ms()
                if first:
                    first = False
                elif c[0] > EXP[0] + EXP[0] // 2:
                    missed += 1            # a PPS edge was missed: two seconds in one count
                else:
                    rows.append((c[0] - EXP[0], c[1] - EXP[1]))
            elif time.ticks_diff(time.ticks_ms(), last) > 3500:
                gaps += 1; last = time.ticks_ms()
            time.sleep_ms(20)
        ft.stop_counters(sms)
        sticky = si.r(1) & 0xE8
        t = tot.setdefault(name, [0, 0, 0.0, 0.0, 0, 0, 0])
        if not rows:
            print('block %d  %s  no counts (status %02x, %d gaps of 3.5 s)' % (blk, name, status, gaps))
            t[6] += gaps
            continue
        d0 = [r[0] for r in rows]; d2 = [r[1] for r in rows]
        off = len([1 for a, b in rows if abs(a) > 1 or abs(b) > 1])
        t[0] += len(rows); t[1] += off; t[2] += sum(d0); t[3] += sum(d2); t[4] += 1 if sticky else 0
        t[5] += missed; t[6] += gaps
        print('block %d  %s  reg22=%02x reg23=%02x  %3d s  CLK0 %+d to %+d Hz (mean %+.3f ppm)  CLK2 %+d to %+d Hz (mean %+.3f ppm)  off %d s%s%s%s' % (
            blk, name, si.r(22), si.r(23), len(rows), min(d0), max(d0), sum(d0) / len(d0) / EXP[0] * 1e6,
            min(d2), max(d2), sum(d2) / len(d2) / EXP[1] * 1e6, off,
            '  register 1 = %02x' % sticky if sticky else '',
            '  missed PPS %d' % missed if missed else '', '  gaps %d' % gaps if gaps else ''))
finally:
    si.off()
print()
for name, _ in MODES:
    t = tot.get(name)
    if t and t[0]:
        print('%s: %d s, %d s off (%.1f %%), mean CLK0 %+.3f ppm, CLK2 %+.3f ppm; blocks with a status flag %d; missed PPS %d; gaps %d' % (
            name, t[0], t[1], 100.0 * t[1] / t[0], t[2] / t[0] / EXP[0] * 1e6, t[3] / t[0] / EXP[1] * 1e6, t[4], t[5], t[6]))
print('outputs off')
