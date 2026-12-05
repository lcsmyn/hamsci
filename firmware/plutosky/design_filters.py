"""Design the filters of the PlutoSky receiver and write them out.

    python design_filters.py          # writes ad9361_fir.ftr and filters.h

All filters are linear phase, so every channel has a constant, known delay.

- The AD9361's programmable RX FIR: 128 taps at 32.5 MSPS, decimating by 2.
- Stage 1 of the software DDC: a window of 4 x 65 = 260 samples at
  16.25 MSPS, decimating by 65 to 250 kSPS. Its coefficients are 8-bit
  integers, as the samples are, so that one NEON instruction multiplies
  sixteen of them. That limits what folds onto a channel to about -60 dB.
- Stage 2: one FIR per channel, 250 kSPS to 50 kSPS (beacons) or 10 kSPS
  (WWV). It also flattens stage 1's droop. The 17 m beacon is taken from a
  stage 1 bin 29.762 kHz above it (fs/546), so it sees stage 1's response
  off centre; its stage 2 taps are complex to flatten that.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy import signal

HERE = Path(__file__).parent

FS = 16.25e6            # AD9361 output rate
D1 = 65                 # stage 1 decimation -> 250 kSPS
M1 = 4                  # stage 1 window, in units of D1
FS1 = FS / D1
D2_BEACON, D2_WWV = 5, 25
B17_SHIFT_HZ = FS / 546          # b17 sits this far below the bin it is taken from
PROTECT_HZ = 55e3                # stage 1 keeps this much either side of a bin clean
TAPS_BEACON, TAPS_WWV = 151, 751
ROW = 80                         # one hop of samples: 5 x 13, each 13 padded to 16
B30_SCALE = 2047                 # 10 products of 32640 x 2047 fit an int32 easily


def ad9361_fir() -> np.ndarray:
    """128 taps at 2 x FS: flat to 7.0 MHz, stopped from 9.25 MHz (the
    frequencies that fold onto 0 to 7.0 MHz at 16.25 MSPS)."""
    h = signal.remez(128, [0, 7.0e6, 9.25e6, FS], [1, 0], weight=[1, 30], fs=2 * FS)
    q = np.round(h / h.sum() * 65536 * 0.985).astype(int)   # used with RX GAIN -6 dB
    assert np.abs(q).max() < 32768
    return q


def stage1_window() -> np.ndarray:
    """Length 260 at FS, decimation 65, as int8. Stops k*250 kHz +-55 kHz for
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


def stage2(decim: int, pass_hz: float, taps: int, shift_hz: float = 0.0, stop_weight: float = 300.0) -> np.ndarray:
    """At FS1, decimating by ``decim``: the whole chain flat to +-pass_hz,
    stopped beyond FS1/decim - pass_hz. A channel sees stage 1's response at
    its own frequency plus ``shift_hz`` (0 for all but b17, which is taken
    from a bin above it: -B17_SHIFT_HZ). A shift makes the taps complex;
    they are conjugate-symmetric, so the response is real once the delay is
    removed and the delay stays constant."""
    fs2 = FS1 / decim
    w1 = stage1_window().astype(float)
    w1 /= w1.sum()
    fp = np.linspace(-pass_hz, pass_hz, 161)
    ns = int(8 * taps * (FS1 / 2 - (fs2 - pass_hz)) / FS1)          # eight points per tap spacing
    fs_ = np.concatenate([np.linspace(-FS1 / 2, -(fs2 - pass_hz), ns), np.linspace(fs2 - pass_hz, FS1 / 2, ns)])
    f = np.concatenate([fp, fs_])
    a1 = resp(w1, fp + shift_hz, FS).real                 # stage 1 seen from the channel
    want = np.concatenate([1 / a1, np.zeros(len(fs_))])
    wt = np.concatenate([np.ones(len(fp)), stop_weight * np.ones(len(fs_))])
    m = np.arange(1, (taps - 1) // 2 + 1)
    cols = [np.ones((len(f), 1)), 2 * np.cos(2 * np.pi * np.outer(f, m) / FS1)]
    if shift_hz:
        cols.append(2 * np.sin(2 * np.pi * np.outer(f, m) / FS1))
    A = np.hstack(cols)
    sol = np.linalg.lstsq(A * wt[:, None], want * wt, rcond=None)[0]
    a = sol[1:1 + len(m)]
    if not shift_hz:
        return np.concatenate([a[::-1], [sol[0]], a])
    b = sol[1 + len(m):]
    # h[c + m] = a - jb and h[c - m] = a + jb give a0 + 2 a cos + 2 b sin
    return np.concatenate([(a + 1j * b)[::-1], [sol[0]], a - 1j * b])


def channel_filters():
    return {
        "wwv": stage2(D2_WWV, 4e3, TAPS_WWV),
        "b30": stage2(D2_BEACON, 20e3, TAPS_BEACON),
        "b17": stage2(D2_BEACON, 20e3, TAPS_BEACON, -B17_SHIFT_HZ),
    }


def db(x):
    return 20 * np.log10(np.abs(x) + 1e-300)


def report():
    q = ad9361_fir()
    f = np.linspace(0, FS, 4001)
    r = db(resp(q / q.sum(), f, 2 * FS))
    print(f"AD9361 FIR: sum {q.sum()}, max {np.abs(q).max()}, ripple to 7.0 MHz "
          f"{np.ptp(r[f <= 7.0e6]):.3f} dB, worst stop from 9.25 MHz {r[f >= 9.25e6].max():.1f} dB")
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
        d, p, shift = (D2_WWV, 4e3, 0.0) if name == "wwv" else (D2_BEACON, 20e3, -B17_SHIFT_HZ if name == "b17" else 0.0)
        fs2 = FS1 / d
        fp = np.linspace(-p, p, 401)
        tot = db(resp(h, fp, FS1) * resp(wn, fp + shift, FS))
        fsb = np.concatenate([np.linspace(-FS1 / 2, -(fs2 - p), 2000), np.linspace(fs2 - p, FS1 / 2, 2000)])
        im = np.abs(resp(h, fp, FS1).imag).max()
        print(f"stage 2 {name}: {len(h)} taps{' complex' if np.iscomplexobj(h) else ''}, chain ripple over +-{p/1e3:.0f} kHz "
              f"{np.ptp(tot):.4f} dB, worst stop {db(resp(h, fsb, FS1)).max():.1f} dB, phase error {im:.1e}")


def write():
    q = ad9361_fir()
    lines = [
        "# PlutoSky receiver: 16.25 MSPS, RX FIR decimating by 2, flat to 7.0 MHz",
        "# made by design_filters.py",
        "TX 3 GAIN 0 INT 2",
        "RX 3 GAIN -6 DEC 2",
        "RTX 1040000000 130000000 130000000 65000000 32500000 16250000",
        "RRX 1040000000 260000000 130000000 65000000 32500000 16250000",
        "BWTX 14000000",
        "BWRX 15000000",
    ] + [f"{c},{c}" for c in q]
    (HERE / "ad9361_fir.ftr").write_text("\n".join(lines) + "\n")

    def farr(name, h):
        body = ",\n".join("    " + ", ".join(f"{v:.9e}f" for v in h[i:i + 6]) for i in range(0, len(h), 6))
        return f"static const float {name}[{len(h)}] = {{\n{body}\n}};\n"

    def iarr(ctype, name, v, per=16):
        body = ",\n".join("    " + ", ".join(str(int(x)) for x in v[i:i + per]) for i in range(0, len(v), per))
        return f"static const {ctype} {name}[{len(v)}] __attribute__((aligned(16))) = {{\n{body}\n}};\n"

    w = stage1_window()
    flt = channel_filters()
    text = "/* made by design_filters.py; do not edit */\n"
    text += f"#define STAGE1_LEN {len(w)}\n#define STAGE1_SUM {int(w.sum())}\n#define ROW {ROW}\n"
    # One hop of samples is kept as a row of 5 x 13, each 13 padded to 16, so
    # that every vector load is aligned and a fold modulo 13 is a sum of
    # vectors. The window, in four pieces of 65, and the b30 kernel
    # exp(+j 2 pi 9 m / 130), m < 65, are laid out the same way, zero in the pads.
    def rows(v):
        out = np.zeros((5, 16), int)
        out[:, :13] = np.asarray(v).reshape(5, 13)
        return out.ravel()

    text += iarr("int8_t", "stage1_seg", np.concatenate([rows(q) for q in w.reshape(M1, D1)]))
    m = np.arange(D1)
    text += f"#define B30_SCALE {B30_SCALE}\n"
    text += iarr("int16_t", "b30_cos", rows(np.round(B30_SCALE * np.cos(2 * np.pi * 9 * m / 130))))
    text += iarr("int16_t", "b30_sin", rows(np.round(B30_SCALE * np.sin(2 * np.pi * 9 * m / 130))))
    text += f"#define STAGE2_WWV_LEN {TAPS_WWV}\n#define STAGE2_BEACON_LEN {TAPS_BEACON}\n"
    text += farr("stage2_wwv", flt["wwv"]) + farr("stage2_b30", flt["b30"])
    text += farr("stage2_b17_re", flt["b17"].real) + farr("stage2_b17_im", flt["b17"].imag)
    (HERE / "filters.h").write_text(text)


if __name__ == "__main__":
    report()
    write()
