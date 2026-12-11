# Does the order of programming, or which PLL feeds which carrier, change the state?
# Both carriers on (10.125 MHz on CLK0, 18.095238 MHz on CLK2), 2 mA, CLK1 off, BLOCK_S seconds
# each, ROUNDS times. Variants:
#   together   both PLLs programmed, one reset of both (register 177 = 0xAC): the normal way
#   A then B   PLL A programmed and reset alone (0x20), locked, CLK0 on for 2 s; then PLL B (0x80), CLK2 on
#   B then A   the same in the other order
#   swapped    10.125 MHz from PLL B and 18.095238 MHz from PLL A, reset together
#
#     mpremote run experiments/sequence_and_swap.py
import time, fieldtest as ft
from si5351 import Si5351, ADDR
BLOCK_S = 40
ROUNDS = 2
REF_MHZ = 9999996590
EXP = ((REF_MHZ * 81 // 80 + 500) // 1000, (REF_MHZ * 76 // 42 + 500) // 1000)
ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')

def reset_one(bit, lol):
    i2c.writeto_mem(ADDR, 177, bytes([bit]))
    good = 0
    for _ in range(200):
        good = 0 if si.r(0) & (0x80 | lol) else good + 1
        if good >= 10:
            return True
        time.sleep_ms(5)
    return False

def together():
    si.reset(); si.set_pll(0, 81); si.set_pll(1, 76)
    si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
    ok = si.reset_plls(); si.enable([0, 2]); return ok

def a_then_b():
    si.reset(); si.set_pll(0, 81); si.set_output(0, 0, 80, 2)
    ok = reset_one(0x20, 0x20); si.enable([0]); time.sleep(2)
    si.set_pll(1, 76); si.set_output(2, 1, 42, 2)
    ok = reset_one(0x80, 0x40) and ok; si.enable([0, 2]); return ok

def b_then_a():
    si.reset(); si.set_pll(1, 76); si.set_output(2, 1, 42, 2)
    ok = reset_one(0x80, 0x40); si.enable([2]); time.sleep(2)
    si.set_pll(0, 81); si.set_output(0, 0, 80, 2)
    ok = reset_one(0x20, 0x20) and ok; si.enable([0, 2]); return ok

def swapped():
    si.reset(); si.set_pll(0, 76); si.set_pll(1, 81)
    si.set_output(0, 1, 80, 2); si.set_output(2, 0, 42, 2)
    ok = si.reset_plls(); si.enable([0, 2]); return ok

VARIANTS = (('together', together), ('A then B', a_then_b), ('B then A', b_then_a), ('swapped ', swapped))
tot = {}
print('a second is "off" if either carrier is more than 1 count from its expected count')
try:
    for rnd in range(ROUNDS):
        for name, fn in VARIANTS:
            ok = fn()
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
                        rows.append((w[0] - EXP[0], w[1] - EXP[1]))
                time.sleep_ms(20)
            ft.stop_counters(sms)
            sticky = si.r(1) & 0xE8
            if not rows:
                print('%s no counts%s' % (name, '' if ok else '  NOT locked')); continue
            d0 = [r[0] for r in rows]; d2 = [r[1] for r in rows]
            off = len([1 for x, y in rows if abs(x) > 1 or abs(y) > 1])
            t = tot.setdefault(name, [0, 0, 0])
            t[0] += len(rows); t[1] += off; t[2] += sum(d0)
            print('%s  %2d s  CLK0 %+d to %+d Hz (%+.3f ppm)  CLK2 %+d to %+d Hz (%+.3f ppm)  off %d s%s%s' % (
                name, len(rows), min(d0), max(d0), sum(d0) / len(d0) / EXP[0] * 1e6,
                min(d2), max(d2), sum(d2) / len(d2) / EXP[1] * 1e6, off,
                '  register 1 = %02x' % sticky if sticky else '', '' if ok else '  NOT locked'))
finally:
    si.off()
print()
for name, _ in VARIANTS:
    t = tot.get(name)
    if t:
        print('%s  %3d s, off %3d s (%3.0f %%), CLK0 mean %+.3f ppm' % (name, t[0], t[1], 100.0 * t[1] / t[0], t[2] / t[0] / EXP[0] * 1e6))
print('outputs off')
