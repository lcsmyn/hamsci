# Do the XOR gates' B inputs change the carriers' state? Every test before the job trial ran
# with the B inputs low (no output from the gate pairs); the job runs with them opposite (the
# carrier is transmitted) and keys them for the identification.
# 10.125 + 21.125 MHz, 2 mA, programmed until 10 s are clean with the B inputs low (at most
# TRIES times), then nothing on the Si5351 is touched. Blocks of BLOCK_S seconds:
#   low      all four B inputs low: no output from either pair
#   normal   both pairs opposite: both carriers out, as in the job
#   30m      only the 30 m pair opposite          15m   only the 15 m pair opposite
#   keyed    both pairs switched between normal and low every 80 ms (a Morse dot at 15 wpm)
#
#     mpremote run experiments/xor_b_levels.py
import time, fieldtest as ft
from machine import Pin
from si5351 import Si5351
BLOCK_S = 25
TRIES = 8
REF_MHZ = 9999996590
E0 = (REF_MHZ * 81 // 80 + 500) // 1000
E2 = (REF_MHZ * 169 // 80 + 500) // 1000
B = {n: Pin(n, Pin.OUT, value=0) for n in (26, 27, 28, 29)}
NORMAL = {'30m': (29,), '15m': (26,)}   # the B input that is high for the normal carrier

def levels(names):
    high = [p for n in names for p in NORMAL[n]]
    for n, pin in B.items():
        pin.value(1 if n in high else 0)

def counts(sms, seconds, skip, keyed=False):
    rows = []
    t0 = t_key = time.ticks_ms()
    on = True
    while time.ticks_diff(time.ticks_ms(), t0) < seconds * 1000:
        if keyed and time.ticks_diff(time.ticks_ms(), t_key) >= 80:
            t_key = time.ticks_ms()
            on = not on
            levels(('30m', '15m') if on else ())
        if min([sm.rx_fifo() for sm in sms]):
            w = [ft.pps_word(sm) for sm in sms]
            if skip:
                skip -= 1
            elif w[0] < 15000000:
                rows.append((w[0] - E0, w[1] - E2))
        time.sleep_ms(5)
    return rows

ft.set_sysclk()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
print('expected %d and %d Hz; a second is "off" if either carrier is more than 1 count out' % (E0, E2))
try:
    for n in range(TRIES):
        levels(())
        si.setup_plan({0: (81, 80), 2: ((169, 2), 40)}, 2)
        time.sleep(1.0); si.clear_sticky()
        sms = ft.start_pps_counters((6, 4))
        rows = counts(sms, 12, 1)
        off = len([1 for x, y in rows if abs(x) > 1 or abs(y) > 1])
        print('programming %d, B low: %d s, off %d s' % (n + 1, len(rows), off))
        if rows and not off:
            break
        ft.stop_counters(sms)
    else:
        sms = ft.start_pps_counters((6, 4))
        print('no clean draw: going on as it is')
    for name, names, keyed in (('low   ', (), False), ('normal', ('30m', '15m'), False), ('low   ', (), False),
                               ('30m   ', ('30m',), False), ('15m   ', ('15m',), False), ('low   ', (), False),
                               ('normal', ('30m', '15m'), False), ('keyed ', ('30m', '15m'), True), ('low   ', (), False)):
        levels(names)
        rows = counts(sms, BLOCK_S, 2, keyed)
        sticky = si.r(1) & 0xE8
        if sticky:
            si.clear_sticky()
        if not rows:
            print('%s no counts' % name); continue
        d0 = [r[0] for r in rows]; d2 = [r[1] for r in rows]
        off = len([1 for x, y in rows if abs(x) > 1 or abs(y) > 1])
        print('%s %2d s  CLK0 %+d to %+d Hz  CLK2 %+d to %+d Hz  off %d s%s' % (
            name, len(rows), min(d0), max(d0), min(d2), max(d2), off, '  register 1 = %02x' % sticky if sticky else ''))
    ft.stop_counters(sms)
finally:
    levels(())
    si.off()
print('outputs off, B inputs low')
