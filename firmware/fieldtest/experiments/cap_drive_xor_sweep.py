# Sweep of the XA load capacitance and the carrier drive again, with the Si5351 breakout at
# 2.5 V (diode in its supply, 2.545 V measured), and with the XOR gates idle and transmitting.
#
# 10.125 + 21.125 MHz as in the job (PLL A x81 /80, PLL B x84.5 /40). Each round programs the
# chip once at 2 mA (one PLL reset), then goes through 24 conditions of BLOCK_S seconds without
# another reset:
#   XA load capacitance 6, 8, 10 pF (register 183)
#   x  carrier drive 2, 4, 6, 8 mA (registers 16 and 18, both carriers alike)
#   x  XOR B inputs low (no output from the gate pairs) or normal (both carriers out, as in the job)
# The order is shifted from round to round. A second is "off" if either carrier is more than
# one count from its expected value.
#
#     mpremote run experiments/cap_drive_xor_sweep.py
import time, fieldtest as ft
from machine import Pin
from si5351 import Si5351
BLOCK_S = 20
SKIP = 2
ROUNDS = 4
SHIFT = 6
CAPS = ((6, 0x52), (8, 0x92), (10, 0xD2))
DRIVES = ((2, 0), (4, 1), (6, 2), (8, 3))
XOR = (('low', ()), ('normal', (29, 26)))    # the B inputs that are high
REF_MHZ = 9999996590
E0 = (REF_MHZ * 81 // 80 + 500) // 1000
E2 = (REF_MHZ * 169 // 80 + 500) // 1000
B = {n: Pin(n, Pin.OUT, value=0) for n in (26, 27, 28, 29)}

def levels(high):
    for n, pin in B.items():
        pin.value(1 if n in high else 0)

ft.set_sysclk()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
conds = [(c, d, x) for c in CAPS for d in DRIVES for x in XOR]
total = {}   # (pF, mA, xor) -> [seconds, seconds off, sum CLK0 error, largest CLK0 error, blocks with a latched flag]
print('expected %d and %d Hz; a second is "off" if either carrier is more than 1 count out' % (E0, E2))
sms = None
try:
    for rnd in range(ROUNDS):
        levels(())
        si.w(183, 0xD2)
        si.setup_plan({0: (81, 80), 2: ((169, 2), 40)}, 2)
        time.sleep(1.0); si.clear_sticky()
        base = (si.r(16) & 0xFC, si.r(18) & 0xFC)
        sms = ft.start_pps_counters((6, 4))
        print('round %d' % rnd)
        for k in range(len(conds)):
            (pf, capreg), (ma, code), (xname, high) = conds[(k + SHIFT * rnd) % len(conds)]
            si.w(183, capreg)
            si.w(16, base[0] | code); si.w(18, base[1] | code)
            levels(high)
            time.sleep_ms(50); si.clear_sticky()
            for sm in sms:               # drop counts from before the change
                while sm.rx_fifo():
                    sm.get()
            skip = SKIP
            rows = []
            t0 = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), t0) < BLOCK_S * 1000:
                if min([sm.rx_fifo() for sm in sms]):
                    w = [ft.pps_word(sm) for sm in sms]
                    if skip:
                        skip -= 1
                    elif w[0] < 15000000:        # not a second with a missed PPS edge
                        rows.append((w[0] - E0, w[1] - E2))
                time.sleep_ms(10)
            sticky = si.r(1) & 0xE8
            line = '  %2d pF  %d mA  XOR %-6s' % (pf, ma, xname)
            if rows:
                d0 = [r[0] for r in rows]; d2 = [r[1] for r in rows]
                off = len([1 for x, y in rows if abs(x) > 1 or abs(y) > 1])
                t = total.setdefault((pf, ma, xname), [0, 0, 0, 0, 0])
                t[0] += len(rows); t[1] += off; t[2] += sum(d0)
                t[3] = max(t[3], max([abs(x) for x in d0])); t[4] += 1 if sticky else 0
                line += ' %2d s  off %2d  CLK0 %+d to %+d Hz  CLK2 %+d to %+d Hz' % (
                    len(rows), off, min(d0), max(d0), min(d2), max(d2))
            else:
                line += ' no counts'
            print(line + ('   register 1 = %02x' % sticky if sticky else ''))
        ft.stop_counters(sms); sms = None
finally:
    if sms:
        ft.stop_counters(sms)
    levels(())
    si.w(183, 0xD2)
    si.off()
print()
print('all rounds:  pF  mA  XOR     seconds  off  CLK0 mean error Hz  CLK0 largest Hz  blocks with a latched flag')
for (pf, _) in CAPS:
    for (ma, _) in DRIVES:
        for (xname, _) in XOR:
            t = total.get((pf, ma, xname))
            if t and t[0]:
                print('            %3d  %2d  %-6s  %5d  %4d  %+12.2f  %12d  %8d' % (
                    pf, ma, xname, t[0], t[1], t[2] / t[0], t[3], t[4]))
print('outputs off, B inputs low, load capacitance back at 10 pF')
