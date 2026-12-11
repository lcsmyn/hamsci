# Does 10.125 MHz + 21.125 MHz hold? Both carriers on, 2 mA, CLK1 off.
# CLK0 = ref * 81 / 80 (PLL A, integer); CLK2 = ref * (84 + 1/2) / 40 (PLL B, fractional).
# Part 1: FRESH programmings, FRESH_S seconds each (is the clean state drawn every time?).
# Part 2: one programming, then HOLD_N reports of HOLD_S seconds with nothing touched (does it stay?).
#
#     mpremote run experiments/qualify_21125.py
import time, machine, fieldtest as ft
from si5351 import Si5351
FRESH, FRESH_S = 4, 60
HOLD_N, HOLD_S = 6, 120
REF_MHZ = 9999996590   # the reference in millihertz, as counted against GPS
E0 = (REF_MHZ * 81 // 80 + 500) // 1000
E2 = (REF_MHZ * 169 // 80 + 500) // 1000

def program():
    a, b, c = 84, 1, 2
    p1 = 128 * a + (128 * b) // c - 512
    p2 = 128 * b - c * ((128 * b) // c)
    si.reset()
    si.set_pll(0, 81)
    si.w(34, bytes([(c >> 8) & 0xFF, c & 0xFF, (p1 >> 16) & 3, (p1 >> 8) & 0xFF, p1 & 0xFF,
                    ((c >> 16) & 0xF) << 4 | ((p2 >> 16) & 0xF), (p2 >> 8) & 0xFF, p2 & 0xFF]))
    si.w(23, 0x80)
    si.plls[1] = a
    si.set_output(0, 0, 80, 2); si.set_output(2, 1, 40, 2)
    ok = si.reset_plls(); si.enable([0, 2])
    time.sleep(1.0); si.clear_sticky()
    return ok

_adc = machine.ADC(machine.ADC.CORE_TEMP)

def chip_c():
    """The Pico's own temperature sensor, in Celsius (good for changes; its absolute value is rough)."""
    v = sum([_adc.read_u16() for _ in range(64)]) / 64 * 3.3 / 65535
    return 27 - (v - 0.706) / 0.001721

def watch(name, sms, seconds, skip):
    rows, miss = [], 0
    t0 = time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), t0) < seconds * 1000:
        if min([sm.rx_fifo() for sm in sms]):
            w = [ft.pps_word(sm) for sm in sms]
            if skip:
                skip -= 1
            elif w[0] < 15000000:
                rows.append((w[0] - E0, w[1] - E2))
            else:
                miss += 1
        time.sleep_ms(20)
    sticky = si.r(1) & 0xE8
    if sticky:
        si.clear_sticky()
    if not rows:
        print('%s no counts' % name); return
    d0 = [r[0] for r in rows]; d2 = [r[1] for r in rows]
    off = [(x, y) for x, y in rows if abs(x) > 1 or abs(y) > 1]
    tot[0] += len(rows); tot[1] += len(off)
    print('%s %3d s  CLK0 %+d to %+d Hz  CLK2 %+d to %+d Hz  off %d s  %.1f C%s%s%s' % (
        name, len(rows), min(d0), max(d0), min(d2), max(d2), len(off), chip_c(),
        '  missed PPS %d' % miss if miss else '', '  register 1 = %02x' % sticky if sticky else '',
        '  ' + ' '.join(['%+d,%+d' % o for o in off[:8]]) if off else ''))

ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
tot = [0, 0]
print('expected %d and %d Hz; a second is "off" if either carrier is more than 1 count out' % (E0, E2))
try:
    for n in range(FRESH):
        ok = program()
        sms = ft.start_pps_counters((6, 4))
        watch('fresh %d%s' % (n, '' if ok else ' NOT locked'), sms, FRESH_S, 1)
        ft.stop_counters(sms)
    ok = program()
    sms = ft.start_pps_counters((6, 4))
    for n in range(HOLD_N):
        watch('hold %2d-%2d min%s' % (2 * n, 2 * n + 2, '' if ok else ' NOT locked'), sms, HOLD_S, 1 if n == 0 else 0)
    ft.stop_counters(sms)
finally:
    si.off()
print()
print('total %d s, off %d s' % (tot[0], tot[1]))
print('outputs off')
