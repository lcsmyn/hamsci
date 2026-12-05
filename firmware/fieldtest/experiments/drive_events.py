# After the first rework: do the single-second events (register 1 = 0xE0, counts far high)
# depend on the output drive? The chip is programmed once: CLK0 = PLL A x81 /80,
# CLK2 = PLL B x76 /42, both PLL integer bits on, CLK1 = reference copy through /8.
# Then blocks of BLOCK_S seconds in turn, changed without a PLL reset:
#   2 mA  all three outputs at 2 mA (drive bits of registers 16..18 only)
#   8 mA  all three at 8 mA
#   off   all three outputs disabled (register 3), PLLs and dividers still running
# Register 1 is polled every 20 ms and cleared after each event. In the 2 mA and 8 mA
# blocks the three outputs are counted in each GPS second as well.
#
#     mpremote run experiments/drive_events.py
import time, rp2, fieldtest as ft
from si5351 import Si5351
BLOCK_S = 30
CYCLES = 5
STATES = (('2 mA', 0), ('8 mA', 3), ('off ', None))
REF = 9999996.59
EXP = (REF * 81 / 80, REF / 8, REF * 76 / 42)
NAMES = ('CLK0', 'ref/8', 'CLK2')

ft.set_sysclk(); ft.xor_b_low()
i2c, _ = ft.find_si5351(quiet=True)
si = Si5351(i2c, ref=ft.REF_HZ, src='xtal')
si.reset()
si.set_pll(0, 81); si.set_pll(1, 76)
si.w(22, 0xC0); si.w(23, 0xC0)
si.set_output(0, 0, 80, 2); si.set_output(2, 1, 42, 2)
si.w(52, 0x30)
si.w(187, si.r(187) | 0x40); si.w(17, 0x00)
si.reset_plls(); si.enable([0, 1, 2])
time.sleep(1.0); si.clear_sticky()
base = (si.r(16) & 0xFC, 0x00, si.r(18) & 0xFC)

sms = ft.start_pps_counters((6, 4))
xa = rp2.StateMachine(2, ft._edges_pps, in_base=ft._input(5), jmp_pin=ft._input(ft.PPS_PIN))
xa.active(1)
order = [sms[0], xa, sms[1]]
totals = {}   # state name -> [seconds polled, flag events, seconds counted, seconds off by more than 3]
t_start = time.ticks_ms()
try:
    for blk in range(CYCLES * len(STATES)):
        name, code = STATES[blk % len(STATES)]
        if code is None:
            si.w(3, 0xFF)
        else:
            for i in range(3):
                si.w(16 + i, base[i] | code)
            si.w(3, 0xF8)
        for sm in order:            # drop counts from before the change
            while sm.rx_fifo():
                sm.get()
        skip = 2
        rows, events = [], []
        time.sleep_ms(50); si.clear_sticky()
        t0 = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < BLOCK_S * 1000:
            s = si.r(1)
            if s & 0xF8:
                live = si.r(0)
                t = time.ticks_diff(time.ticks_ms(), t_start) / 1000
                events.append(t)
                print('    %6.1f s  [%s]  register 1 = %02x, register 0 = %02x' % (t, name, s, live))
                si.clear_sticky()
            if code is not None and min([sm.rx_fifo() for sm in order]):
                c = [ft.pps_word(sm) for sm in order]
                if skip:
                    skip -= 1
                else:
                    d = [c[i] - EXP[i] for i in range(3)]
                    rows.append(d)
                    if abs(d[0]) > 3 or abs(d[1]) > 3 or abs(d[2]) > 3:
                        print('    %6.1f s  [%s]  second off: CLK0 %+.0f  ref/8 %+.1f  CLK2 %+.0f Hz' % (
                            time.ticks_diff(time.ticks_ms(), t_start) / 1000, name, d[0], d[1], d[2]))
            time.sleep_ms(20)
        tot = totals.setdefault(name, [0, 0, 0, 0])
        tot[0] += BLOCK_S; tot[1] += len(events)
        line = 'block %2d  %s  flag events %d' % (blk, name, len(events))
        if code is not None:
            bad = len([d for d in rows if abs(d[0]) > 3 or abs(d[1]) > 3 or abs(d[2]) > 3])
            tot[2] += len(rows); tot[3] += bad
            if rows:
                med = [sorted([d[i] for d in rows])[len(rows) // 2] for i in range(3)]
                line += '   %d s counted, %d off by more than 3   medians: CLK0 %+.0f  ref/8 %+.1f  CLK2 %+.0f Hz' % (
                    len(rows), bad, med[0], med[1], med[2])
            else:
                line += '   no counts'
        print(line)
finally:
    ft.stop_counters(sms); xa.active(0)
    si.off()
print()
for name, _ in STATES:
    t = totals.get(name)
    if t:
        print('%s  %3d s watched, %d flag events;  %3d s counted, %d seconds off by more than 3' % (
            name, t[0], t[1], t[2], t[3]))
print('outputs off')
