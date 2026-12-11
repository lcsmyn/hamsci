# Ringing or interference? Extra reference edges against the XA load capacitance and the
# carrier drive.
#
# CLK1 is the reference copy through /8 at 2 mA throughout: it counts the edges the chip's
# own reference buffer makes, 8 edges to a count, with no PLL in the way. The carriers are
# CLK0 = PLL A x81 /80 and CLK2 = PLL B x76 /42, both PLL integer bits on (the harsh setting).
#
# Each round programs the chip once (one PLL reset), then goes through nine conditions of
# BLOCK_S seconds without another reset:
#   XA load capacitance 6, 8, 10 pF (register 183)  x  carriers off, 2 mA, 8 mA
# "Carriers off" disables CLK0 and CLK2 at their drivers (register 3); the PLLs and dividers
# keep running. The order of the conditions is shifted from round to round.
#
# Reading it: extra edges with the carriers off would be the XA waveform alone (ringing).
# Extra edges that come only with the carriers and grow with their drive are interference.
# A dependence on the capacitance says the waveform at XA sets how easily it is disturbed.
#
#     mpremote run experiments/cap_drive_matrix.py
import time, rp2, fieldtest as ft
from si5351 import Si5351
BLOCK_S = 8
ROUNDS = 6
CAPS = ((6, 0x52), (8, 0x92), (10, 0xD2))
DRIVES = (('off', None), ('2 mA', 0), ('8 mA', 3))
REF = 9999996.59
EXP = (REF * 81 / 80, REF / 8, REF * 76 / 42)
EXP_I = (10124997, 18095232)   # the carriers' expected counts as whole numbers (floats here are single precision)

ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
conds = [(c, d) for c in CAPS for d in DRIVES]
total = {}   # (pF, drive) -> [seconds, sum of extra edges, max extra edges, seconds with extra edges, sum CLK0 ppm, carrier seconds]
sms = ft.start_pps_counters((6, 4))
xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
xa.active(1)
order = [sms[0], xa, sms[1]]
print('extra reference edges per second (8 per count; the clean reading is -5 or +3), and the carriers\' error')
try:
    for rnd in range(ROUNDS):
        si.reset()
        si.set_pll(0, 81); si.set_pll(1, 76)
        si.w(22, 0xC0); si.w(23, 0xC0)
        si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
        si.w(52, 0x30)
        si.w(187, si.r(187) | 0x40); si.w(17, 0x00)
        locked = si.reset_plls()
        si.enable([0, 1, 2])
        time.sleep(1.0); si.clear_sticky()
        base = (si.r(16) & 0xFC, si.r(18) & 0xFC)
        print('round %d%s' % (rnd, '' if locked else '   PLLs did NOT report lock'))
        for k in range(len(conds)):
            (pf, capreg), (dname, code) = conds[(k + 4 * rnd) % len(conds)]
            si.w(183, capreg)
            if code is None:
                si.w(3, 0xFD)            # only CLK1 enabled
            else:
                si.w(16, base[0] | code); si.w(18, base[1] | code)
                si.w(3, 0xF8)
            for sm in order:             # drop counts from before the change
                while sm.rx_fifo():
                    sm.get()
            skip = 2
            rows = []
            time.sleep_ms(50); si.clear_sticky()
            t0 = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), t0) < BLOCK_S * 1000:
                watch = [xa] if code is None else order
                if min([sm.rx_fifo() for sm in watch]):
                    c = [ft.pps_word(sm) if sm in watch else 0 for sm in order]
                    if skip:
                        skip -= 1
                    elif c[1] < 1.5 * EXP[1]:      # not a second with a missed PPS edge
                        rows.append(((c[1] - EXP[1]) * 8,
                                     None if code is None else (c[0] - EXP_I[0]) / EXP[0] * 1e6,
                                     None if code is None else (c[2] - EXP_I[1]) / EXP[2] * 1e6))
                time.sleep_ms(20)
            sticky = si.r(1) & 0xE8
            tot = total.setdefault((pf, dname), [0, 0.0, -1e9, 0, 0.0, 0])
            line = '  %2d pF  carriers %-4s ' % (pf, dname)
            if rows:
                ex = [r[0] for r in rows]
                tot[0] += len(ex); tot[1] += sum(ex); tot[2] = max(tot[2], max(ex))
                tot[3] += len([e for e in ex if e > 6])
                line += ' ref edges: %s' % ' '.join(['%+.0f' % e for e in ex])
                if code is not None:
                    p0 = [r[1] for r in rows]; p2 = [r[2] for r in rows]
                    tot[4] += sum(p0); tot[5] += len(p0)
                    line += '   CLK0 %+.2f ppm  CLK2 %+.2f ppm' % (sum(p0) / len(p0), sum(p2) / len(p2))
            else:
                line += ' no counts'
            print(line + ('   register 1 = %02x' % sticky if sticky else ''))
finally:
    ft.stop_counters(sms); xa.active(0)
    si.w(183, 0xD2)
    si.off()
print()
print('all rounds:  pF  carriers  seconds  mean extra edges/s  most in a second  seconds with extra edges  CLK0 mean ppm')
for (pf, _) in CAPS:
    for (dname, _) in DRIVES:
        t = total.get((pf, dname))
        if t and t[0]:
            print('            %3d  %-8s  %5d  %12.1f  %15.0f  %15d  %s' % (
                pf, dname, t[0], t[1] / t[0], t[2], t[3], '%+.2f' % (t[4] / t[5]) if t[5] else ''))
print('outputs off, load capacitance back at 10 pF')
