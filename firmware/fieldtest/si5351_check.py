"""Thorough hardware checks of the Si5351 on the transmit board (MicroPython).

    python run.py "si5351_check.check()"            # about six minutes
    python run.py "si5351_check.check(drive_ma=2)"  # the same at 2 mA output drive
    python run.py "si5351_check.watch(600)"         # report every loss of lock, live
    python run.py "si5351_check.stability(300)"     # five minutes: frequency every second, unlock timing
    python run.py "si5351_check.trials(30)"         # program the plan 30 times, 8 s each

Needs the 10 MHz reference and a GPS PPS on GP7. Every frequency is counted
between PPS edges on GP6 (CLK0) and GP4 (CLK2), both outputs over the same
seconds, so each count is exact to ±1 and is compared with the frequency the
registers ask for. The outputs are switched off at the end unless
check(leave_on=True).

What is checked, in order:
  gate      the PPS second, against the board's own clock
  bus       status, reference present, register write and read-back patterns
  baseline  the beacon plan; gives the reference's offset from GPS
  stable    the beacon plan for a minute: every second right, lock never lost
  PLL       every PLL multiplier 60..90 on both PLLs
  divider   output dividers from 40 to 2048, covering every bit of the field
  routing   each output from each PLL
  enables   each output switched off and on alone
  retune    back and forth between two plans
  ratio     the two carriers against each other over 10 s
  duty      duty cycle of both carriers

All frequency arithmetic is in integers: floats here are single precision,
about seven digits, less than a count in 10 MHz.
"""

import gc
import time
from array import array

import fieldtest as ft
from si5351 import Si5351

REF = ft.REF_HZ
PINS = ft.CLK_PINS  # {clk: GPIO}
BEACON_PLLS = {0: 81, 1: 87}
BEACON_OUTS = {0: (0, 80), 2: (1, 48)}  # clk: (pll, divider)
DRIVE_MA = 8  # output drive for every plan; check(drive_ma=...) changes it
DIVIDERS = (40, 42, 48, 62, 64, 66, 126, 128, 130, 254, 256, 258,
            510, 512, 514, 1022, 1024, 1026, 2046, 2048)


class Tally:
    def __init__(self):
        self.passed = 0
        self.failed = []

    def check(self, ok, name, detail=""):
        print("  %s %s%s" % ("ok  " if ok else "FAIL", name, " " + detail if detail else ""))
        if ok:
            self.passed += 1
        else:
            self.failed.append(name)
        return ok


def _hz(num, den):
    """num / den as text with two decimals, by integer arithmetic."""
    q, r = divmod((num * 100 + den // 2) // den, 100)
    return "%d.%02d" % (q, r)


def _ppb(got, num, den):
    """Parts per 1e9 by which the count got differs from num / den."""
    return ((got * den - num) * 1_000_000_000) // num


def program(si, plls, outs):
    """plls = {pll: multiplier}, outs = {clk: (pll, divider)}: program and enable."""
    si.reset()
    for pll, a in sorted(plls.items()):
        si.set_pll(pll, a)
    for clk, (pll, d) in sorted(outs.items()):
        si.set_output(clk, pll, d, DRIVE_MA)
    si.reset_plls()
    si.enable(sorted(outs))


def measure(t, si, name, plls, outs, eps_ppb, seconds=1):
    """Program a plan and check lock, the registers and both frequencies.

    eps_ppb: the reference's offset from GPS. Returns the measured offsets in
    ppb, one per output, or None if there was no count.
    """
    program(si, plls, outs)
    time.sleep(0.1)
    locked = si.locked()
    si.clear_sticky()
    clks = sorted(outs)
    counts = ft.pps_counts([PINS[c] for c in clks], seconds)
    lost = si.lost_lock()
    bad = si.verify()

    ok = locked and not lost and not bad and counts is not None
    text, ppbs = [], []
    for i, clk in enumerate(clks):
        pll, d = outs[clk]
        num = REF * plls[pll] * seconds  # expected count = num / d
        if counts is None:
            text.append("CLK%d %s Hz -> no count" % (clk, _hz(num, d * seconds)))
            continue
        got = sum(counts[i])
        ppb = _ppb(got, num, d)
        ppbs.append(ppb)
        # residual after the reference's offset, in units of 1/d count
        resid = got * d - num - num * eps_ppb // 1_000_000_000
        tol = 2 * d + num // 5_000_000  # 2 counts + 0.2 ppm
        ok = ok and abs(resid) <= tol
        text.append(
            "CLK%d %s Hz -> %s (%+.2f ppm)"
            % (clk, _hz(num, d * seconds), _hz(got, seconds), ppb / 1000)
        )
    if not locked:
        text.append("NOT LOCKED")
    if lost:
        text.append("LOST LOCK (sticky 0x%02x)" % si.r(1))
    if bad:
        text.append("REGISTERS %s" % ["%d: wrote %02x read %02x" % b for b in bad])
    t.check(ok, name + ":", "  ".join(text))
    return ppbs if counts is not None else None


def check_gate(t, seconds=5):
    print("PPS gate: the system clock counted in each PPS second")
    counts = ft.sysclk_pps(seconds)
    if not t.check(counts is not None, "PPS present on GP%d" % ft.PPS_PIN):
        return False
    spread = max(counts) - min(counts)
    # the crystal holds much better than this from second to second
    return t.check(spread * 10_000_000 <= counts[0], "PPS seconds steady",
                   "(system clock %d Hz, spread %d Hz over %d s)" % (counts[0], spread, seconds))


def check_stable(t, si, eps, seconds=60):
    print("stability: the beacon plan left alone for %d s" % seconds)
    program(si, BEACON_PLLS, BEACON_OUTS)
    time.sleep(0.3)
    si.clear_sticky()
    clks = sorted(BEACON_OUTS)
    counts = ft.pps_counts([PINS[c] for c in clks], seconds)
    if not t.check(counts is not None, "PPS-gated counts"):
        return
    for i, clk in enumerate(clks):
        pll, d = BEACON_OUTS[clk]
        num = REF * BEACON_PLLS[pll]
        bad, worst = 0, 0
        for got in counts[i]:
            resid = got * d - num - num * eps // 1_000_000_000
            if abs(resid) > 2 * d + num // 5_000_000:
                bad += 1
            if abs(resid) > abs(worst):
                worst = resid
        t.check(bad == 0, "CLK%d right in every second" % clk,
                "(%d of %d seconds off; worst %+.2f ppm from the reference)"
                % (bad, seconds, worst * 1e6 / num))
    sticky = si.r(1)
    t.check(not si.lost_lock(), "lock held for %d s" % seconds, "(sticky status 0x%02x)" % sticky)


def check_bus(t, si):
    print("bus and registers")
    st = si.status()
    t.check(not st["sys_init"], "device ready", "(status 0x%02x, revision %d)" % (st["raw"], st["revid"]))
    t.check(not st["los_xtal"], "reference present on the crystal pins")

    si.reset()  # outputs off: the PLL registers are free to scribble on
    regs = (26, 27, 29, 30, 31, 32, 33)  # the full-byte PLL A parameter registers
    patterns = [0x00, 0xFF, 0x55, 0xAA] + [1 << b for b in range(8)]
    errors = 0
    for p in patterns:
        for i, reg in enumerate(regs):
            si.w(reg, (p + 37 * i) & 0xFF)  # a different value in each register
        for i, reg in enumerate(regs):
            if si.r(reg) != (p + 37 * i) & 0xFF:
                errors += 1
    t.check(errors == 0, "single-register write and read-back",
            "(%d patterns x %d registers, %d errors)" % (len(patterns), len(regs), errors))

    block = bytes([0x12, 0x34, 0x56, 0x78, 0x9A])
    si.w(37, block)  # PLL B parameters, written in one transfer
    burst = bytes(si.r(37, len(block)))
    single = bytes([si.r(37 + i) for i in range(len(block))])
    t.check(burst == block and single == block, "multi-register write and read-back")


def check_baseline(t, si, seconds=5):
    """The beacon plan. Returns the reference's offset from GPS in ppb, or None."""
    print("baseline: the beacon plan, %d s" % seconds)
    program(si, BEACON_PLLS, BEACON_OUTS)
    time.sleep(0.1)
    if not t.check(si.locked(), "PLLs locked", "(status 0x%02x)" % si.r(0)):
        return None
    clks = sorted(BEACON_OUTS)
    counts = ft.pps_counts([PINS[c] for c in clks], seconds)
    if not t.check(counts is not None, "PPS-gated counts on GP%d and GP%d" % (PINS[0], PINS[2])):
        return None
    ppbs = []
    for i, clk in enumerate(clks):
        pll, d = BEACON_OUTS[clk]
        num = REF * BEACON_PLLS[pll] * seconds
        ppb = _ppb(sum(counts[i]), num, d)
        ppbs.append(ppb)
        spread = max(counts[i]) - min(counts[i])
        t.check(spread <= 3, "CLK%d steady" % clk,
                "%s Hz: counts %s (%+.2f ppm)" % (_hz(num, d * seconds), counts[i], ppb / 1000))
    eps = sum(ppbs) // len(ppbs)
    t.check(abs(ppbs[0] - ppbs[1]) <= 300 and abs(eps) < 5000,
            "both carriers show the same reference offset",
            "(reference = 10 MHz %+.2f ppm against GPS)" % (eps / 1000))
    return eps


def check_plls(t, si, eps):
    print("PLL multipliers 60..90 (VCO 600..900 MHz), outputs / 80")
    for a in range(60, 91):
        measure(t, si, "A x%d, B x%d" % (a, 150 - a),
                {0: a, 1: 150 - a}, {0: (0, 80), 2: (1, 80)}, eps)


def check_dividers(t, si, eps):
    print("output dividers, CLK0 from 900 MHz and CLK2 from 600 MHz")
    n = len(DIVIDERS)
    for i in range(n):
        d0, d2 = DIVIDERS[i], DIVIDERS[n - 1 - i]
        measure(t, si, "CLK0 / %d, CLK2 / %d" % (d0, d2),
                {0: 90, 1: 60}, {0: (0, d0), 2: (1, d2)}, eps)


def check_routing(t, si, eps):
    print("routing: each output from each PLL (A = 810 MHz, B = 870 MHz)")
    for p0, p2 in ((0, 0), (1, 1), (1, 0), (0, 1)):
        measure(t, si, "CLK0 from %s, CLK2 from %s" % ("AB"[p0], "AB"[p2]),
                BEACON_PLLS, {0: (p0, 80), 2: (p2, 48)}, eps)


def check_enables(t, si, eps):
    print("output enables")
    program(si, BEACON_PLLS, BEACON_OUTS)
    time.sleep(0.1)
    for on in ([2], [0], [], [0, 2]):
        si.enable(on)
        time.sleep(0.05)
        ok, text = True, []
        for clk in sorted(PINS):
            pll, d = BEACON_OUTS[clk]
            num = REF * BEACON_PLLS[pll]
            if clk in on:
                counts = ft.pps_counts([PINS[clk]])
                got = counts[0][0] if counts else 0
                resid = got * d - num - num * eps // 1_000_000_000
                ok = ok and abs(resid) <= 2 * d + num // 5_000_000
                text.append("CLK%d on: %d Hz" % (clk, got))
            else:
                got = ft.count_timed(PINS[clk])
                ok = ok and got == 0
                text.append("CLK%d off: %d edges" % (clk, got))
        t.check(ok, "enabled %s:" % (on or "none"), "  ".join(text))


def check_retune(t, si, eps, cycles=5):
    print("retune between two plans, %d times" % cycles)
    other_plls, other_outs = {0: 75, 1: 64}, {0: (0, 100), 2: (1, 32)}
    for i in range(cycles):
        measure(t, si, "%d other" % (i + 1), other_plls, other_outs, eps)
        measure(t, si, "%d beacon" % (i + 1), BEACON_PLLS, BEACON_OUTS, eps)


def check_ratio(t, si, seconds=10):
    """The carriers against each other. Returns the reference's offset in ppb."""
    print("carrier ratio over %d s (18.125 / 10.125 = 145 / 81)" % seconds)
    program(si, BEACON_PLLS, BEACON_OUTS)
    time.sleep(0.1)
    si.clear_sticky()
    counts = ft.pps_counts([PINS[0], PINS[2]], seconds)
    if not t.check(counts is not None, "PPS-gated counts"):
        return None
    s0, s2 = sum(counts[0]), sum(counts[1])
    # Both counts cover the same seconds, so the PPS and the reference cancel
    # and each sum is exact to ±1: |81 s2 - 145 s0| <= 81 + 145, doubled here.
    cross = 81 * s2 - 145 * s0
    t.check(abs(cross) <= 2 * (81 + 145), "ratio exact to the counting limit",
            "(CLK0 %d, CLK2 %d edges; 81 x CLK2 - 145 x CLK0 = %+d, limit 452)" % (s0, s2, cross))
    t.check(not si.lost_lock(), "no loss of lock or reference in %d s" % seconds)
    return _ppb(s0, REF * 81 * seconds, 80)


def check_duty(t):
    print("duty cycle (sampled at the system clock)")
    for clk in sorted(PINS):
        pct = ft.duty(PINS[clk]) * 100
        t.check(40 < pct < 60, "CLK%d duty cycle" % clk, "%.1f %%" % pct)


def watch(seconds=600, plls=None, outs=None):
    """Run a plan (the beacon plan by default) and print every loss of lock as it happens.

    Reads the status register about 2000 times a second. Returns the number
    of events. The outputs are left running.
    """
    ft.set_sysclk()
    ft.xor_b_low()
    i2c, pins = ft.find_si5351(quiet=True)
    if i2c is None:
        print("Si5351 (0x60) not found")
        return None
    si = Si5351(i2c, ref=REF, src="xtal")
    events = 0
    program(si, plls or BEACON_PLLS, outs or BEACON_OUTS)
    time.sleep(0.3)
    mask = si._fault_mask()
    print("watching for %d s, drive %d mA; status 0x%02x" % (seconds, DRIVE_MA, si.r(0)))
    t0 = time.ticks_ms()
    since = None
    bits = 0
    while time.ticks_diff(time.ticks_ms(), t0) < seconds * 1000:
        s = si.r(0) & mask
        if s and since is None:
            since, bits = time.ticks_us(), s
        elif s:
            bits |= s
        elif since is not None:
            events += 1
            print("  %7.2f s: %s%s%s for %.1f ms" % (
                time.ticks_diff(time.ticks_ms(), t0) / 1000,
                "PLL A unlocked " if bits & 0x20 else "",
                "PLL B unlocked " if bits & 0x40 else "",
                "reference lost " if bits & 0x18 else "",
                time.ticks_diff(time.ticks_us(), since) / 1000))
            since = None
    print("%d loss-of-lock events in %d s" % (events, seconds))
    return events


def _median(values):
    v = sorted(values)
    return v[len(v) // 2]


def _spacing(times):
    """Describe how a list of event times (seconds) is spaced."""
    if len(times) < 3:
        return "too few to say whether they are periodic"
    gaps = [b - a for a, b in zip(times, times[1:])]
    mean = sum(gaps) / len(gaps)
    spread = (sum([(g - mean) ** 2 for g in gaps]) / len(gaps)) ** 0.5
    cv = spread / mean
    text = "gaps %.1f to %.1f s, mean %.1f s, spread/mean %.2f: " % (min(gaps), max(gaps), mean, cv)
    if cv < 0.25:
        return text + "roughly periodic, about every %.1f s" % mean
    if cv < 1.3:
        return text + "irregular, like random arrivals"
    return text + "bunched: quiet stretches and clusters"


def stability(seconds=300, leave_on=False, plls=None, outs=None):
    """Frequency every second and every loss of lock, for `seconds` (the beacon plan by default).

    Counts both outputs and the system clock between PPS edges, and reads the
    lock status about 2000 times a second in between. Prints each disturbed
    second and each unlock as it happens, then how often and how regularly
    they came. The per-second data is saved on the board as stability.csv.
    Returns True if nothing was disturbed.
    """
    plls, outs = plls or BEACON_PLLS, outs or BEACON_OUTS
    ft.set_sysclk()
    ft.xor_b_low()
    i2c, pins = ft.find_si5351(quiet=True)
    if i2c is None:
        print("Si5351 (0x60) not found")
        return None
    si = Si5351(i2c, ref=REF, src="xtal")
    program(si, plls, outs)
    time.sleep(0.5)
    if not si.locked():
        print("PLLs not locked 0.5 s after programming (status 0x%02x); measuring anyway" % si.r(0))
    mask = si._fault_mask()
    clks = sorted(outs)
    sms = ft.start_pps_counters([PINS[c] for c in clks], sysclk=True)
    # Storage is allocated before the loop: objects made during a long run end
    # up scattered through the heap and leave no room for anything large.
    width = len(sms) + 2  # per second: ms, a count per state machine, sticky
    store = array("I", bytes(4 * width * seconds))
    ustore = array("I", bytes(4 * 4 * 3000))  # per unlock: ms, duration us, status bits, ms after the PPS
    done = caught = 0
    dropped = 0  # unlocks beyond the 3000 kept
    try:
        if not ft._wait_words(sms, 3500):
            print("no PPS-gated counts: needs both clocks and a PPS on GP%d" % ft.PPS_PIN)
            return None
        for sm in sms:
            ft.pps_word(sm)  # the first, partly settled second: discard
        si.clear_sticky()
        print("measuring for %d s, drive %d mA" % (seconds, DRIVE_MA))
        t0 = last_pps = last_word = time.ticks_ms()
        since, bits = None, 0
        while done < seconds:
            status = si.r(0) & mask
            if status and since is None:
                since, bits, at = time.ticks_us(), status, time.ticks_ms()
            elif status:
                bits |= status
            elif since is not None:
                if caught < 3000:
                    k = 4 * caught
                    ustore[k] = time.ticks_diff(at, t0)
                    ustore[k + 1] = time.ticks_diff(time.ticks_us(), since)
                    ustore[k + 2] = bits
                    ustore[k + 3] = time.ticks_diff(at, last_pps)
                    caught += 1
                else:
                    dropped += 1
                since = None
            if min([sm.rx_fifo() for sm in sms]):
                now = time.ticks_ms()
                k = width * done
                store[k] = time.ticks_diff(now, t0)
                for i, sm in enumerate(sms):
                    store[k + 1 + i] = ft.pps_word(sm)
                store[k + width - 2] *= 2  # the system clock counter counts every other clock
                sticky = si.r(1) & mask
                if sticky:
                    si.clear_sticky()
                store[k + width - 1] = sticky
                done += 1
                last_pps = last_word = now
                if done % 60 == 0:
                    print("  %d s done, %d unlocks seen so far" % (done, caught + dropped))
            elif time.ticks_diff(time.ticks_ms(), last_word) > 3500:
                print("counts stopped after %d s: clock or PPS lost" % done)
                break
    finally:
        ft.stop_counters(sms)
        if not leave_on:
            si.off()
    if not done:
        return None
    gc.collect()
    rows = [(store[k], [store[k + 1 + i] for i in range(len(sms))], store[k + width - 1])
            for k in range(0, width * done, width)]
    unlocks = [tuple(ustore[k:k + 4]) for k in range(0, 4 * caught, 4)]
    if since is not None:  # still unlocked at the end
        unlocks.append((time.ticks_diff(at, t0), time.ticks_diff(time.ticks_us(), since),
                        bits, time.ticks_diff(at, last_pps)))
    with open("unlocks.csv", "w") as f:
        f.write("ms,duration_us,status_bits,ms_after_pps\n")
        for u in unlocks:
            f.write("%d,%d,%d,%d\n" % u)
    n = len(rows)
    names = ["CLK%d" % c for c in clks] + ["sysclk"]
    med = [_median([r[1][i] for r in rows]) for i in range(len(names))]
    with open("stability.csv", "w") as f:
        f.write("ms,%s,sticky\n" % ",".join(names))
        for ms, counts, sticky in rows:
            f.write("%d,%s,%d\n" % (ms, ",".join([str(c) for c in counts]), sticky))

    # The gate is the GPS PPS, and a PPS edge that comes early or late changes
    # every count in that second by the same fraction. The system clock count
    # against its neighbours' median measures the gate, so that is taken out.
    sys_counts = [r[1][-1] for r in rows]
    gate_ns = []  # how much longer each PPS second was than its neighbours
    for k in range(n):
        local = _median(sys_counts[max(0, k - 5):k + 6])
        gate_ns.append((sys_counts[k] - local) * 1e9 / local)
    resid = [[rows[k][1][i] - med[i] - round(med[i] * gate_ns[k] * 1e-9) for i in range(len(clks))]
             for k in range(n)]
    # With two outputs: their ratio needs no gate at all. c_a * ka == c_b * kb exactly.
    ka = kb = 0
    if len(clks) == 2:
        (pa, da), (pb, db) = outs[clks[0]], outs[clks[1]]
        ka, kb = plls[pb] * da, plls[pa] * db
        g, h = ka, kb
        while h:
            g, h = h, g % h
        ka, kb = ka // g, kb // g

    print("\nfrequency, %d seconds:" % n)
    off_times = []
    for k, (ms, counts, sticky) in enumerate(rows):
        cross = counts[1] * kb - counts[0] * ka if ka else 0
        if max([abs(d) for d in resid[k]]) > 2 or abs(cross) > ka + kb or sticky:
            off_times.append(ms / 1000)
            print("  second %3d: %s%s%s" % (k, "  ".join(
                ["%s %+.2f ppm" % (names[i], resid[k][i] * 1e6 / med[i]) for i in range(len(clks))]),
                "  outputs disagree" if abs(cross) > ka + kb else "",
                "  LOCK LOST" if sticky else ""))
    for i, clk in enumerate(clks):
        pll, d = outs[clk]
        clean = [r[i] for r in resid if abs(r[i]) <= 2]
        print("  %s: median %d Hz (%+.3f ppm from programmed), clean seconds within %+d/%+d Hz"
              % (names[i], med[i], _ppb(med[i], REF * plls[pll], d) / 1000, min(clean), max(clean)))
    if ka:
        total = sum([r[1][1] for r in rows]) * kb - sum([r[1][0] for r in rows]) * ka
        print("  ratio over the whole run: %d x %s - %d x %s = %+d (exact is 0, counting limit %d)"
              % (kb, names[1], ka, names[0], total, ka + kb))
    print("  system clock %d Hz per PPS second, drifted %+d Hz over the run"
          % (med[-1], _median(sys_counts[-11:]) - _median(sys_counts[:11])))
    jitter = [k for k in range(n) if abs(gate_ns[k]) > 60]
    print("  GPS PPS: seconds %+.0f to %+.0f ns from their neighbours; %d beyond 60 ns%s"
          % (min(gate_ns), max(gate_ns), len(jitter),
             " (seconds %s)" % ", ".join([str(k) for k in jitter[:12]]) if jitter else ""))
    print("  %d of %d seconds disturbed (%.1f %%)" % (len(off_times), n, 100 * len(off_times) / n))
    if off_times:
        print("  disturbed seconds: %s" % _spacing(off_times))

    print("\nloss of lock: %d events caught by polling%s" % (
        len(unlocks) + dropped, " (first 3000 kept, 40 shown)" if dropped else ""))
    for ms, us, bits, phase in unlocks[:40]:
        print("  at %7.2f s: %s%s%sfor %.1f ms, %d ms after the PPS" % (
            ms / 1000,
            "PLL A " if bits & 0x20 else "", "PLL B " if bits & 0x40 else "",
            "reference lost " if bits & 0x18 else "", us / 1000, phase))
    missed = [r[0] / 1000 for r in rows if r[2]]
    print("  %d seconds had the chip's lock-lost flag set" % len(missed))
    # group unlocks less than 1.5 s apart into bursts
    times = sorted([u[0] / 1000 for u in unlocks] + missed)
    bursts = [t for k, t in enumerate(times) if k == 0 or t - times[k - 1] > 1.5]
    if bursts:
        print("  %d separate bursts in %d s, one per %.0f s on average" % (len(bursts), n, n / len(bursts)))
        print("  bursts: %s" % _spacing(bursts))
    else:
        print("  none in %d s" % n)
    print("outputs %s; per-second data in stability.csv on the board" % ("left running" if leave_on else "off"))
    return not off_times and not unlocks


def trials(n=30, seconds=8, plls=None, outs=None):
    """Program the same plan n times and watch each for `seconds` (the beacon plan by default).

    Each programming resets the PLLs, which sets a new phase between the
    outputs and the reference. Prints, per trial, each output's count in
    every second less the median over all trials, and any loss of lock.
    Returns the number of trials with a disturbed second.
    """
    plls, outs = plls or BEACON_PLLS, outs or BEACON_OUTS
    ft.set_sysclk()
    ft.xor_b_low()
    i2c, pins = ft.find_si5351(quiet=True)
    if i2c is None:
        print("Si5351 (0x60) not found")
        return None
    si = Si5351(i2c, ref=REF, src="xtal")
    clks = sorted(outs)
    data = []  # per trial: (rows of counts, unlocked polls, sticky seconds)
    try:
        for trial in range(n):
            program(si, plls, outs)
            time.sleep(0.3)
            mask = si._fault_mask()
            sms = ft.start_pps_counters([PINS[c] for c in clks], sysclk=True)
            rows, polls, sticky = [], 0, 0
            try:
                if not ft._wait_words(sms, 3500):
                    print("trial %d: no PPS-gated counts" % trial)
                    data.append(([], 0, 0))
                    continue
                for sm in sms:
                    ft.pps_word(sm)
                si.clear_sticky()
                last = time.ticks_ms()
                while len(rows) < seconds and time.ticks_diff(time.ticks_ms(), last) < 3500:
                    if si.r(0) & mask:
                        polls += 1
                    if min([sm.rx_fifo() for sm in sms]):
                        rows.append([ft.pps_word(sm) for sm in sms])
                        last = time.ticks_ms()
                        if si.r(1) & mask:
                            sticky += 1
                            si.clear_sticky()
            finally:
                ft.stop_counters(sms)
            data.append((rows, polls, sticky))
    finally:
        si.off()
    every = [r for rows, _, _ in data for r in rows]
    if not every:
        return None
    med = [_median([r[i] for r in every]) for i in range(len(clks) + 1)]
    bad = 0
    for trial, (rows, polls, sticky) in enumerate(data):
        devs = [[r[i] - med[i] for r in rows] for i in range(len(clks))]
        gate = max([abs(r[-1] - med[-1]) for r in rows]) * 8 if rows else 0  # ns, 2 clocks a count
        off = sticky or polls or len(rows) < seconds or max([abs(d) for dd in devs for d in dd]) > 2
        bad += 1 if off else 0
        print("  %s trial %2d: %s%s%s" % (
            "BAD" if off else "ok ", trial,
            "  ".join(["CLK%d %s" % (c, devs[i]) for i, c in enumerate(clks)]),
            "  LOCK LOST in %d s" % sticky if sticky or polls else "",
            "  (PPS moved %d ns)" % gate if gate > 100 else ""))
    print("%d of %d programmings disturbed; medians %s Hz; outputs off" % (bad, len(data), med[:-1]))
    return bad


def check(leave_on=False, drive_ma=None):
    global DRIVE_MA
    if drive_ma is not None:
        DRIVE_MA = drive_ma
    print("output drive %d mA" % DRIVE_MA)
    ft.set_sysclk()  # the PPS counter needs 250 MHz for the faster outputs
    ft.xor_b_low()
    i2c, pins = ft.find_si5351()
    if i2c is None:
        print("Si5351 (0x60) not found on any I2C1 pin pair: check power and pull-ups")
        return False
    si = Si5351(i2c, ref=REF, src="xtal")
    t = Tally()
    try:
        gate = check_gate(t)
        check_bus(t, si)
        eps = check_baseline(t, si) if gate else None
        if eps is not None:
            check_stable(t, si, eps)
            check_plls(t, si, eps)
            check_dividers(t, si, eps)
            check_routing(t, si, eps)
            check_enables(t, si, eps)
            check_retune(t, si, eps)
            end = check_ratio(t, si)
            check_duty(t)
            if end is not None:
                print("reference offset: %+.3f ppm at the start, %+.3f ppm at the end"
                      % (eps / 1000, end / 1000))
    finally:
        if not leave_on:
            si.off()
    print("outputs %s" % ("left running" if leave_on else "off"))
    print("Si5351 check: %d passed, %d failed" % (t.passed, len(t.failed)))
    for name in t.failed:
        print("  failed: %s" % name)
    return not t.failed
