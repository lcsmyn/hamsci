"""Check plutoddc against numpy.

    cc -O3 -o /tmp/plutoddc_host plutoddc.c -lm        (on an arm64 machine)
    python check_ddc.py /tmp/plutoddc_host

or, to check the build that runs on the PlutoSky (its inner loop is ARMv7
assembly, which the arm64 build does not have):

    python check_ddc.py --write-input in.iq --n 150000
    (on the PlutoSky)  plutoddc -i in.iq -o /tmp -g 16
    (copy /tmp/run_0000_pluto back)
    python check_ddc.py --compare run_0000_pluto --n 150000

Feeds the program (file input, ``-i``) five tones off the channel centres
plus a strong tone that must be rejected, then checks three things:

1. Every output sample equals an integer model of the program's arithmetic
   (the same tables from filters.h, the same rounding steps), exactly.
2. The output is close to the definition in double precision without any
   of the program's intermediate rounding: round the samples to 8 bits, mix
   with exp(-j 2 pi f n), stage 1 window, stage 2 FIR.
3. The times in meta.json and the gain: a tone at f + d with phase p at
   input sample 0 must come out as exp(j (2 pi d t_k + p)) at unity gain.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
FS = 20e6
D1 = 80
BLOCK = 1024 * D1           # the program's default capture block


def tables() -> dict:
    text = (HERE / "filters.h").read_text()
    out: dict = {}
    for name, val in re.findall(r"#define (\w+) ([-0-9.e+]+)", text):
        out[name] = float(val) if "." in val or "e" in val else int(val)
    for name, body in re.findall(r"static const \w+ (\w+)\[\d+\][^=]*= \{(.*?)\};", text, re.S):
        out[name] = np.array([int(v) for v in body.replace("\n", " ").split(",") if v.strip()], dtype=np.int64)
    return out


def phasor(f: Fraction, n: np.ndarray) -> np.ndarray:
    """exp(-j 2 pi f n), the phase reduced exactly in integers."""
    k = (f.numerator * n.astype(object)) % f.denominator
    return np.exp(-2j * np.pi * k.astype(float) / f.denominator)


def model_stage1(tb: dict, xi: np.ndarray, xq: np.ndarray, hops: int) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """The program's stage 1 in integers: per channel, (re, im) int samples."""
    w = tb["stage1_w"].reshape(5, 4, 16).transpose(1, 0, 2)
    idx = (np.arange(hops)[:, None, None, None] + np.arange(4)[None, :, None, None]) * D1 \
        + (np.arange(5)[None, None, :, None] * 16 + np.arange(16)[None, None, None, :])
    fk = tb["fold_k"].reshape(5, 4)
    j = np.arange(hops)
    kern = {"wwv5": tb["dot_wwv"].reshape(3, 1, 2, 16)[0], "wwv10": tb["dot_wwv"].reshape(3, 1, 2, 16)[1],
            "wwv15": tb["dot_wwv"].reshape(3, 1, 2, 16)[2], "b30": tb["dot_b30"].reshape(2, 2, 16)[j % 2],
            "b15": tb["dot_b15"].reshape(2, 2, 16)[j % 2]}

    def rs3(v):
        return (v + 4) >> 3

    def qrd(v, c):
        return (2 * v * int(c) + 32768) >> 16

    def plane(x):
        """One plane's share of each channel: (re, im) of the 16-point products."""
        p = x[idx] * w[None]
        u, v = p[:, 0] + p[:, 2], p[:, 1] + p[:, 3]
        d = u - v
        g = rs3(u + v).sum(1)
        pa, pb = (sum(qrd(d[:, k], fk[k, n]) for k in range(5)) for n in range(2))
        for f in (g, pa, pb):
            assert np.abs(f).max() < 32768
        out = {}
        for name in ("wwv5", "wwv10", "wwv15"):
            c, s = kern[name][:, 0], kern[name][:, 1]
            out[name] = ((g * c).sum(1), (g * s).sum(1))
        c, s = kern["b15"][:, 0], kern["b15"][:, 1]            # (pa + j pb)(c + j s)
        out["b15"] = ((pa * c - pb * s).sum(1), (pa * s + pb * c).sum(1))
        c, s = kern["b30"][:, 0], kern["b30"][:, 1]            # (pa - j pb)(c + j s)
        out["b30"] = ((pa * c + pb * s).sum(1), (pa * s - pb * c).sum(1))
        return out

    def keep(v):                               # 1/32768, rounded, saturating
        assert np.abs(v).max() < 2**31
        return np.clip((v + 16384) >> 15, -32768, 32767)

    di, dq = plane(xi), plane(xq)              # the Q plane counts as j times itself
    return {name: (keep(di[name][0] - dq[name][1]), keep(di[name][1] + dq[name][0])) for name in di}


def model_stage2(zr: np.ndarray, zi: np.ndarray, hq: np.ndarray, d2: int, k: int) -> tuple[np.ndarray, np.ndarray]:
    """The program's stage 2 sums: each 32-bit lane takes every eighth tap,
    and is divided by 32 and rounded before the lanes are added."""
    n8 = (len(hq) + 7) // 8 * 8
    pos = np.arange(k)[:, None] * d2

    def lanes(z, taps):                        # (k, 8): one sum per lane
        t = np.pad(taps.astype(np.int64), (0, n8 - len(taps)))
        zz = np.pad(z, (0, n8))[pos + np.arange(n8)[None, :]] * t[None, :]
        v = zz.reshape(k, -1, 8).sum(1)
        assert np.abs(v).max() < 2**31
        return (v + 16) >> 5

    return lanes(zr, hq).sum(1), lanes(zi, hq).sum(1)


def away(v: np.ndarray) -> np.ndarray:
    """Round to nearest, halves away from zero, as the program does."""
    return np.trunc(v + np.copysign(0.5, v))


def main(exe: str | None, n: int = 400_000, write_input: str | None = None, compare: str | None = None) -> None:
    rng = np.random.default_rng(1)
    t = np.arange(n)
    chans = {"wwv5": Fraction(-3, 8), "wwv10": Fraction(-1, 8), "wwv15": Fraction(1, 8),
             "b30": Fraction(-19, 160), "b15": Fraction(69, 160)}
    offs = {"wwv5": 310.0, "wwv10": -1250.0, "wwv15": 40.0, "b30": 12500.0, "b15": -15000.0}
    phase = {k: rng.uniform(-np.pi, np.pi) for k in chans}
    amp = 160.0                                     # 12-bit counts; 10 counts after rounding to 8 bits
    x = np.zeros(n, complex)
    for k, f in chans.items():
        x += amp * np.exp(1j * (2 * np.pi * (float(f) + offs[k] / FS) * t + phase[k]))
    x += 900.0 * np.exp(2j * np.pi * (2.0e6 + 250e3 + 700.0) / FS * t)      # strong, off every channel
    x += rng.normal(0, 12, n) + 1j * rng.normal(0, 12, n)
    iq = np.empty(2 * n, "<i2")
    iq[0::2] = np.round(x.real)
    iq[1::2] = np.round(x.imag)
    if write_input:
        iq.tofile(write_input)
        print(f"wrote {write_input}: {n} samples")
        return
    # what the program does first: round to 8 bits, halves upward, saturating
    i8 = np.clip((iq.astype(np.int64) + 8) >> 4, -128, 127)
    xi, xq = i8[0::2], i8[1::2]
    x8 = xi + 1j * xq

    tb = tables()
    w = tb["stage1_w"].reshape(5, 4, 16).transpose(1, 0, 2).ravel()
    assert len(w) == 320 and w.sum() == tb["STAGE1_SUM"]
    taps = {"wwv5": ("WWV", tb["stage2_wwv"]), "wwv10": ("WWV", tb["stage2_wwv"]), "wwv15": ("WWV", tb["stage2_wwv"]),
            "b30": ("BEACON", tb["stage2_beacon"]), "b15": ("BEACON", tb["stage2_beacon"])}
    # the program takes whole blocks, then the whole hops of the last part block
    used = n // BLOCK * BLOCK + (n % BLOCK) // D1 * D1
    hops = used // D1 - 3
    s1 = model_stage1(tb, xi, xq, hops)
    idx = np.arange(hops)[:, None] * D1 + np.arange(len(w))[None, :]
    with tempfile.TemporaryDirectory() as tmp:
        if compare:
            run = Path(compare)
        else:
            raw = Path(tmp) / "in.iq"
            iq.tofile(raw)
            subprocess.run([exe, "-i", str(raw), "-o", tmp, "-g", "16"], check=True)
            run = Path(tmp) / "run_0000_pluto"
        results = {c["name"]: np.fromfile(run / f"{c['name']}_00000.iq", "<i2").astype(float)
                   for c in json.loads((run / "meta.json").read_text())["channels"]}
        meta = json.loads((run / "meta.json").read_text())
    assert meta["input_bits"] == 8
    for c in meta["channels"]:
        name = c["name"]
        f = chans[name]
        assert Fraction(c["nco_num"], c["nco_den"]) == f
        got = results[name]
        got = got[0::2] + 1j * got[1::2]
        which, hq = taps[name]
        ntap = tb[f"STAGE2_{which}_LEN"]
        hq = hq[:ntap]
        d2 = c["decimation"] // D1
        assert c["first_sample_input_time"] == D1 * (ntap - 1) / 2 + (len(w) - 1) / 2
        k = (hops - ntap) // d2 + 1
        assert len(got) == k, (name, len(got), k)
        idx2 = np.arange(k)[:, None] * d2 + np.arange(ntap)[None, :]
        scale = 16.0 * 16.0 * 128.0 * 32.0 / tb["STAGE1_SUM"] / tb[f"STAGE2_{which}_SCALE"]

        # 1. the integer model
        re, im = model_stage2(*s1[name], hq, d2, k)
        model = away(re * scale) + 1j * away(im * scale)
        exact = np.abs(got - model).max()

        # 2. the definition, no intermediate rounding
        h = hq / tb[f"STAGE2_{which}_SCALE"]
        d1 = (x8 * phasor(f, t))[idx] @ w
        ref = 16 * 16 * (d1[idx2] @ h) / w.sum()
        err = got - ref

        # 3. the times: phase of the tone at each output sample
        tk = c["first_sample_input_time"] + np.arange(k) * c["decimation"]
        want = np.exp(1j * (2 * np.pi * offs[name] / FS * tk + phase[name]))
        z = (got * np.conj(want)).mean()            # the tone, averaged over the run
        gain_db = 20 * np.log10(abs(z) / (16 * amp))
        print(f"{name:6s} {k:5d} samples at {c['sample_rate_hz']:.0f}/s  model: max difference {exact:.0f}  "
              f"definition: rms {np.sqrt((np.abs(err)**2).mean()):.2f} max {np.abs(err).max():.2f} counts  "
              f"tone at {offs[name]:+6.0f} Hz: phase {np.angle(z)*1e3:+.2f} mrad, gain {gain_db:+.3f} dB")
        assert exact == 0, "output differs from the integer model"
        assert np.sqrt((np.abs(err) ** 2).mean()) < 1.0 and np.abs(err).max() < 5.0, "output far from the definition"
        assert abs(np.angle(z)) < 5e-3 and abs(gain_db) < 0.05
    print("ok")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("exe", nargs="?", help="a plutoddc built for this machine")
    ap.add_argument("--n", type=int, default=400_000, help="input samples")
    ap.add_argument("--write-input", help="only write the test input to this file")
    ap.add_argument("--compare", help="check a run directory made elsewhere from that input")
    a = ap.parse_args()
    if not (a.exe or a.write_input or a.compare):
        ap.error("give a program, --write-input or --compare")
    main(a.exe, a.n, a.write_input, a.compare)
