"""Design the filters of the PlutoSky receiver and write them out.

    python design_filters.py          # writes ad9361_fir.ftr and filters.h

All filters are linear phase, so every channel has a constant, known delay.

- The AD9361's programmable RX FIR: 128 taps at 40 MSPS, decimating by 2.
- Stage 1 of the software DDC: a window of 4 x 80 = 320 samples at
  20 MSPS, decimating by 80 to 250 kSPS. Its coefficients are 8-bit
  integers, as the samples are, so that one NEON instruction multiplies
  eight of them. That limits what folds onto a channel to about -60 dB.
- Stage 2: one FIR for the WWV channels and one for the beacons, 250 kSPS
  to 10 kSPS (WWV) or 50 kSPS (beacons), with 16-bit integer taps. It also
  flattens stage 1's droop.

The frequency plan (docs/plans/pluto_21125_beacon.md): RX LO 137.5 MHz, the
tones at -3/8, -1/8, +1/8 (WWV 5, 10, 15 MHz), -19/160 (b30, 10.125 MHz)
and +69/160 (b15, 21.125 MHz) of the sample rate.

The program is integer throughout; tables() gives every table it uses.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy import signal

HERE = Path(__file__).parent

FS = 20e6               # AD9361 output rate
D1 = 80                 # stage 1 decimation -> 250 kSPS
M1 = 4                  # stage 1 window, in units of D1
FS1 = FS / D1
D2_BEACON, D2_WWV = 5, 25
WWV_BINS = (-6, -2, 2)           # the WWV tones, in units of FS / 16
B30_M, B15_M = -19, 69           # the beacons, in units of FS / 160
FIR_PASS_HZ = 8.7e6              # the AD9361's FIR; b15 is 8.625 MHz from the LO
PROTECT_HZ = 55e3                # stage 1 keeps this much either side of a bin clean
TAPS_BEACON, TAPS_WWV = 151, 751
ROW = 80                         # one hop of samples: 5 sub-rows of 16
DOT_SCALE = 2048                 # the 16-point kernels are Q11


def ad9361_fir() -> np.ndarray:
    """128 taps at 2 x FS: flat to 8.7 MHz, stopped from 11.3 MHz (the
    frequencies that fold onto 0 to 8.7 MHz at 20 MSPS)."""
    h = signal.remez(128, [0, FIR_PASS_HZ, FS - FIR_PASS_HZ, FS], [1, 0], weight=[1, 30], fs=2 * FS)
    q = np.round(h / h.sum() * 65536 * 0.985).astype(int)   # used with RX GAIN -6 dB
    assert np.abs(q).max() < 32768
    return q


def stage1_window() -> np.ndarray:
    """Length 320 at FS, decimation 80, as int8. Stops k*250 kHz +-55 kHz for
    every k, which is all that folds onto +-55 kHz of a bin. Scaled so that
    the four taps that meet one sample position sum to 255 at most: then
    w0 x0 +- w1 x1 +- w2 x2 +- w3 x3 always fits an int16."""
    n = M1 * D1
    bands, desired, weight = [0, 10e3], [1], [1]
    k = 1
    while k * FS1 - PROTECT_HZ < FS / 2:
        bands += [k * FS1 - PROTECT_HZ, min(k * FS1 + PROTECT_HZ, FS / 2)]
        desired.append(0)
        weight.append(300)
        k += 1
    h = signal.remez(n, bands, desired, weight=weight, fs=FS, maxiter=500, grid_density=32)
    scale = min(127 / np.abs(h).max(), 255 / np.abs(h).reshape(M1, D1).sum(0).max())
    q = np.round(h * scale).astype(int)
    assert np.array_equal(q, q[::-1])
    assert np.abs(q).max() <= 127 and np.abs(q).reshape(M1, D1).sum(0).max() <= 255
    return q


def resp(h, f, fs):
    """Response of y[k] = sum_m h[m] z[k + m] (the form the program uses) at
    frequencies f, with the delay to the centre tap removed."""
    c = (len(h) - 1) / 2
    return np.exp(2j * np.pi * np.outer(f, np.arange(len(h)) - c) / fs) @ h


def stage2(decim: int, pass_hz: float, taps: int, stop_weight: float = 300.0) -> np.ndarray:
    """At FS1, decimating by ``decim``: the whole chain (stage 1's droop
    times this filter) flat to +-pass_hz, stopped beyond FS1/decim - pass_hz.
    Symmetric taps, so the delay is constant."""
    fs2 = FS1 / decim
    w1 = stage1_window().astype(float)
    w1 /= w1.sum()
    fp = np.linspace(-pass_hz, pass_hz, 161)
    ns = int(8 * taps * (FS1 / 2 - (fs2 - pass_hz)) / FS1)          # eight points per tap spacing
    fs_ = np.concatenate([np.linspace(-FS1 / 2, -(fs2 - pass_hz), ns), np.linspace(fs2 - pass_hz, FS1 / 2, ns)])
    f = np.concatenate([fp, fs_])
    a1 = resp(w1, fp, FS).real                            # stage 1 seen from the channel
    want = np.concatenate([1 / a1, np.zeros(len(fs_))])
    wt = np.concatenate([np.ones(len(fp)), stop_weight * np.ones(len(fs_))])
    m = np.arange(1, (taps - 1) // 2 + 1)
    A = np.hstack([np.ones((len(f), 1)), 2 * np.cos(2 * np.pi * np.outer(f, m) / FS1)])
    sol = np.linalg.lstsq(A * wt[:, None], want * wt, rcond=None)[0]
    a = sol[1:]
    return np.concatenate([a[::-1], [sol[0]], a])


def channel_filters():
    return {
        "wwv": stage2(D2_WWV, 4e3, TAPS_WWV),
        "beacon": stage2(D2_BEACON, 20e3, TAPS_BEACON),
    }


def quantise_taps(h: np.ndarray) -> tuple[np.ndarray, float]:
    """Stage 2 taps as int16, padded with zeros to a multiple of 8, and the
    scale used. The program sums 16 x 16 bit products in 32-bit lanes, each
    lane taking every eighth tap; the scale is the largest for which no lane
    can overflow whatever the samples are."""
    n8 = (len(h) + 7) // 8 * 8
    lane = np.abs(np.pad(h, (0, n8 - len(h)))).reshape(-1, 8).sum(0).max()
    scale = min(32767 / np.abs(h).max(), (2**31 - 1) / 32768 / lane * 0.999)
    q = np.pad(np.round(h * scale).astype(int), (0, n8 - len(h)))
    assert np.abs(q).max() <= 32767 and 32768 * np.abs(q).reshape(-1, 8).sum(0).max() < 2**31
    return q, float(scale)


def tables() -> dict:
    """Everything the program needs, as integers. See plutoddc.c for how
    each is used; check_ddc.py reads the same numbers back from filters.h."""
    w = stage1_window()
    t: dict = {"STAGE1_LEN": len(w), "STAGE1_SUM": int(w.sum()), "ROW": ROW}
    # A hop of samples is a row of 5 sub-rows k of 16. The window, four
    # pieces q of 80, in the order the program walks it: [k][q][16 lanes].
    t["stage1_w"] = w.reshape(M1, 5, 16).transpose(1, 0, 2)
    # Sample n = 80 q + 16 k + r of the window at hop j. A beacon at m / 160
    # of the sample rate, m odd, has the oscillator
    #   exp(-j 2 pi m (80 j + n) / 160)
    #     = (-1)^j (-1)^q exp(-j 2 pi m k / 10) exp(-j 2 pi m r / 160).
    # (-1)^q is the alternating sum u - v of the pieces. The turn per sub-row
    # is exp(+j 2 pi k / 10) for m = 69 (b15) and its conjugate for m = -19
    # (b30), so one pair of sums serves both: what the program multiplies
    # u - v of sub-row k by, as Q15 with the division by 8 in it, is
    # [pa, pb, 0, 0] = 4096 [cos, sin](2 pi k / 10).
    assert B15_M % 10 == 9 and B30_M % 10 == 1
    k = np.arange(5)
    t["fold_k"] = np.stack([np.round(4096 * np.cos(0.2 * np.pi * k)), np.round(4096 * np.sin(0.2 * np.pi * k)),
                            0 * k, 0 * k], axis=1)

    # 16-point kernels, Q11, as [cos 16 lanes][sin 16 lanes]
    def kern(phase_cycles):                       # exp(+j 2 pi phase)
        return np.stack([np.round(DOT_SCALE * np.cos(2 * np.pi * phase_cycles)),
                         np.round(DOT_SCALE * np.sin(2 * np.pi * phase_cycles))]).astype(int)

    r = np.arange(16)
    t["DOT_SCALE"] = DOT_SCALE
    t["dot_wwv"] = np.array([kern(-kk * r / 16) for kk in WWV_BINS])
    # a beacon at hop j: (-1)^j exp(-j 2 pi m r / 160)
    t["dot_b30"] = np.array([kern(-B30_M * r / 160 + 0.5 * j) for j in range(2)])
    t["dot_b15"] = np.array([kern(-B15_M * r / 160 + 0.5 * j) for j in range(2)])
    for name, h in channel_filters().items():
        q, scale = quantise_taps(h)
        t[f"STAGE2_{name.upper()}_LEN"] = len(h)
        t[f"STAGE2_{name.upper()}_SCALE"] = scale
        t[f"stage2_{name}"] = q
    return t


def db(x):
    return 20 * np.log10(np.abs(x) + 1e-300)


def report():
    q = ad9361_fir()
    f = np.linspace(0, FS, 4001)
    r = db(resp(q / q.sum(), f, 2 * FS))
    print(f"AD9361 FIR: sum {q.sum()}, max {np.abs(q).max()}, ripple to {FIR_PASS_HZ / 1e6:g} MHz "
          f"{np.ptp(r[f <= FIR_PASS_HZ]):.3f} dB, worst stop from {(FS - FIR_PASS_HZ) / 1e6:g} MHz "
          f"{r[f >= FS - FIR_PASS_HZ].max():.1f} dB")
    w = stage1_window()
    wn = w / w.sum()
    worst = {}
    for half in (5e3, 25e3, 55e3):
        worst[half] = max(db(resp(wn, k * FS1 + np.linspace(-half, half, 201), FS)).max()
                          for k in range(1, int(FS / 2 / FS1) + 1))
    print(f"stage 1: {len(w)} taps int8, sum {w.sum()}, droop at 20 / 50 kHz "
          f"{db(resp(wn, np.array([20e3]), FS))[0]:.2f} / {db(resp(wn, np.array([50e3]), FS))[0]:.2f} dB, "
          "worst folding onto +-5 / 25 / 55 kHz " + " / ".join(f"{worst[h]:.1f}" for h in (5e3, 25e3, 55e3)) + " dB")
    for name, h in channel_filters().items():
        d, p = (D2_WWV, 4e3) if name == "wwv" else (D2_BEACON, 20e3)
        fs2 = FS1 / d
        fp = np.linspace(-p, p, 401)
        tot = db(resp(h, fp, FS1) * resp(wn, fp, FS))
        fsb = np.concatenate([np.linspace(-FS1 / 2, -(fs2 - p), 2000), np.linspace(fs2 - p, FS1 / 2, 2000)])
        im = np.abs(resp(h, fp, FS1).imag).max()
        print(f"stage 2 {name}: {len(h)} taps, chain ripple over +-{p/1e3:.0f} kHz "
              f"{np.ptp(tot):.4f} dB, worst stop {db(resp(h, fsb, FS1)).max():.1f} dB, phase error {im:.1e}")


def write():
    q = ad9361_fir()
    lines = [
        "# PlutoSky receiver: 20 MSPS, RX FIR decimating by 2, flat to 8.7 MHz",
        "# made by design_filters.py",
        "TX 3 GAIN 0 INT 2",
        "RX 3 GAIN -6 DEC 2",
        "RTX 1280000000 160000000 160000000 80000000 40000000 20000000",
        "RRX 1280000000 320000000 160000000 80000000 40000000 20000000",
        "BWTX 18000000",
        "BWRX 18000000",
    ] + [f"{c},{c}" for c in q]
    (HERE / "ad9361_fir.ftr").write_text("\n".join(lines) + "\n")

    def iarr(ctype, name, v, per=16):
        body = ",\n".join("    " + ", ".join(str(int(x)) for x in v[i:i + per]) for i in range(0, len(v), per))
        return f"static const {ctype} {name}[{len(v)}] __attribute__((aligned(16))) = {{\n{body}\n}};\n"

    text = "/* made by design_filters.py; do not edit */\n"
    for name, v in tables().items():
        if np.isscalar(v):
            text += f"#define {name} {v!r}\n"
        else:
            text += iarr("int8_t" if name == "stage1_w" else "int16_t", name, np.asarray(v).ravel())
    (HERE / "filters.h").write_text(text)


if __name__ == "__main__":
    report()
    write()
