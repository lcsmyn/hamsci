"""The GPS receiver's PPS quantization error (MicroPython; the parsing also runs on a PC).

The receiver is a u-blox NEO-M8N (protocol 18) on UART1: GP9 receives from
it, GP8 sends to it, 9600 baud. It places each PPS edge on a tick of its own
clock, so the edge is up to about 10 ns from where it should be. Before each
pulse it can say how far, in its UBX-TIM-TP message: qErr, in picoseconds.

    import gps
    gps.qerr(120)   # enable TIM-TP, then compare qErr with the measured PPS intervals

Enabling the message changes the receiver's running configuration only; it
is not saved, and a power cycle of the receiver puts it back.
"""

import time
from array import array

SYNC = b"\xb5\x62"
TIM_TP = (0x0D, 0x01)
CFG_MSG = (0x06, 0x01)
ACK_ACK = (0x05, 0x01)


def ubx(cls, mid, payload=b""):
    """A UBX frame."""
    body = bytes([cls, mid, len(payload) & 0xFF, len(payload) >> 8]) + payload
    a = b = 0
    for c in body:
        a = (a + c) & 0xFF
        b = (b + a) & 0xFF
    return SYNC + body + bytes([a, b])


def take_frames(buf):
    """Split the UBX frames out of received bytes.

    Returns ([(class, id, payload)], rest): frames with a good checksum, and
    the bytes to keep for next time (an unfinished frame, or nothing).
    """
    frames = []
    i = 0
    while True:
        i = buf.find(SYNC, i)
        if i < 0:
            return frames, buf[-1:] if buf[-1:] == SYNC[:1] else b""
        if i + 6 > len(buf):
            return frames, buf[i:]
        n = buf[i + 4] | (buf[i + 5] << 8)
        if n > 1024:  # not a frame: the sync bytes turned up in other data
            i += 2
            continue
        end = i + 8 + n
        if end > len(buf):
            return frames, buf[i:]
        a = b = 0
        for c in buf[i + 2:end - 2]:
            a = (a + c) & 0xFF
            b = (b + a) & 0xFF
        if (a, b) == (buf[end - 2], buf[end - 1]):
            frames.append((buf[i + 2], buf[i + 3], bytes(buf[i + 6:end - 2])))
            i = end
        else:
            i += 2


def _u4(p, k):
    return p[k] | (p[k + 1] << 8) | (p[k + 2] << 16) | (p[k + 3] << 24)


def tim_tp(payload):
    """(tow_ms, qerr_ps, flags) from a UBX-TIM-TP payload: the next pulse's time of week and quantization error."""
    if len(payload) != 16:
        raise ValueError("TIM-TP payload is 16 bytes")
    q = _u4(payload, 8)
    return _u4(payload, 0), q - (1 << 32) if q & 0x80000000 else q, payload[14]


def enable_tim_tp(uart, timeout_ms=1500):
    """Ask the receiver for TIM-TP once a pulse on this port. True if it acknowledged."""
    uart.read()
    uart.write(ubx(CFG_MSG[0], CFG_MSG[1], bytes([TIM_TP[0], TIM_TP[1], 1])))
    buf, t0 = b"", time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), t0) < timeout_ms:
        data = uart.read()
        if data:
            frames, buf = take_frames(buf + data)
            for cls, mid, payload in frames:
                if (cls, mid) == ACK_ACK and payload == bytes(CFG_MSG):
                    return True
    return False


def qerr(seconds=120, quiet=False):
    """Compare each pulse's qErr with the PPS intervals measured on the system clock.

    A pulse that is late by e makes the interval before it longer by e and
    the one after it shorter. So the interval from pulse k to k + 1, less the
    slow drift of the board's crystal, is e(k+1) - e(k), and a line through
    that against qErr(k+1) - qErr(k) gives the sign and size of e in terms of
    qErr. Returns (slope, rms before, rms after correction) in ns, or None.
    """
    import burst_code as bc
    import fieldtest as ft
    from machine import UART, Pin

    hz = ft.set_sysclk() or ft.SYS_HZ
    uart = UART(1, baudrate=9600, tx=Pin(8), rx=Pin(9), timeout=0, rxbuf=4096)
    time.sleep_ms(100)
    if not enable_tim_tp(uart):
        print("the receiver did not acknowledge the request for TIM-TP")
        uart.deinit()
        return None
    sms = ft.start_pps_counters([], sysclk=True)
    sm = sms[0]
    q = array("i", bytes(4 * seconds))  # qErr of the pulse that ended each interval, ps
    tow = array("I", bytes(4 * seconds))
    clocks = array("I", bytes(4 * seconds))  # system clocks in the interval
    lag = {}  # (time of week - UTC of the RMC after the pulse) mod 60 s: count
    buf, text, pending, n, started, named = b"", b"", None, 0, False, None
    t0 = time.ticks_ms()
    try:
        while n < seconds and time.ticks_diff(time.ticks_ms(), t0) < (seconds + 6) * 1000:
            if sm.rx_fifo():
                count = 2 * ft.pps_word(sm)
                if started and pending is not None:
                    tow[n], q[n], clocks[n] = pending[0], pending[1], count
                    n += 1
                    named = pending[0] // 1000
                started = True  # the first word is a part second
                pending = None
            data = uart.read()
            if data:
                frames, buf = take_frames(buf + data)
                for cls, mid, payload in frames:
                    if (cls, mid) == TIM_TP:
                        pending = tim_tp(payload)
                text += data
                while b"\n" in text:
                    line, text = text.split(b"\n", 1)
                    t = bc.rmc_time(line[line.find(b"$"):]) if b"RMC" in line else None
                    if t and named is not None:
                        d = (named - t[2]) % 60
                        lag[d] = lag.get(d, 0) + 1
                        named = None
                if len(text) > 600:
                    text = b""
    finally:
        ft.stop_counters(sms)
        uart.deinit()
    if n < 20:
        print("only %d pulses with a TIM-TP before them" % n)
        return None

    ns = 1e9 / 250_000_000
    # interval k runs from pulse k - 1 to pulse k; it needs qErr of both
    pairs = []
    for k in range(1, n):
        if tow[k] - tow[k - 1] != 1000:
            continue
        lo, hi = max(1, k - 5), min(n, k + 6)
        local = sorted(clocks[lo:hi])[(hi - lo) // 2]
        pairs.append(((clocks[k] - local) * ns, (q[k] - q[k - 1]) / 1000))
    sxx = sum([dq * dq for _, dq in pairs])
    sxy = sum([di * dq for di, dq in pairs])
    slope = sxy / sxx if sxx else 0.0
    before = (sum([di * di for di, _ in pairs]) / len(pairs)) ** 0.5
    after = (sum([(di - slope * dq) ** 2 for di, dq in pairs]) / len(pairs)) ** 0.5
    whole = (sum([(di - round(slope) * dq) ** 2 for di, dq in pairs]) / len(pairs)) ** 0.5
    # the same with qErr taken from the pulse before or after, to show the pairing is right
    shifted = {}
    for shift in (-1, 1):
        r = [(clocks[k] - sorted(clocks[max(1, k - 5):min(n, k + 6)])[(min(n, k + 6) - max(1, k - 5)) // 2]) * ns
             - round(slope) * (q[k + shift] - q[k - 1 + shift]) / 1000
             for k in range(2, n - 1)]
        shifted[shift] = (sum([v * v for v in r]) / len(r)) ** 0.5
    if not quiet:
        qs = [q[k] / 1000 for k in range(n)]
        print("%d pulses with qErr: %+.1f to %+.1f ns, rms %.1f ns" % (
            n, min(qs), max(qs), (sum([v * v for v in qs]) / n) ** 0.5))
        print("first ten (time of week ms, qErr ns, interval less its neighbours' median ns):")
        for k in range(1, min(n, 11)):
            print("  %9d  %+6.1f  %+6.1f" % (tow[k], q[k] / 1000, pairs[k - 1][0] if k - 1 < len(pairs) else 0))
        print("interval against the change in qErr: slope %+.2f (%d intervals)" % (slope, len(pairs)))
        print("PPS interval jitter: %.1f ns rms as measured, %.1f ns rms after taking out %+d x qErr" % (
            before, whole, round(slope)))
        print("(the system clock counter resolves 8 ns, which alone is about 3 ns rms on an interval)")
        print("with the qErr of the pulse before: %.1f ns rms; of the pulse after: %.1f ns rms" % (
            shifted[-1], shifted[1]))
        print("time of week named by TIM-TP less the UTC second of the RMC after the pulse, mod 60: %s" % (
            ", ".join(["%d s x%d" % (d, c) for d, c in sorted(lag.items())]) or "no RMC seen"))
    return slope, before, after
