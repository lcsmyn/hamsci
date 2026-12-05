"""Check plutoddc against a direct numpy computation.

    cc -O3 -o /tmp/plutoddc_host plutoddc.c -lm        (on an arm64 machine)
    python check_ddc.py /tmp/plutoddc_host

Feeds the program (file input, ``-i``) five tones off the channel centres
plus a strong tone that must be rejected, and compares every output sample
with the definition in double precision: round the samples to 8 bits, mix
with exp(-j 2 pi f n), stage 1 window, stage 2 FIR (b17: mix to the bin
11/26, window, turn by the remaining -fs/546, complex stage 2 FIR). Then
checks the times in meta.json and the gain: a tone at f + d with phase p at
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
FS = 16.25e6
D1 = 65


def tables() -> dict[str, np.ndarray]:
    text = (HERE / "filters.h").read_text()
    out = {}
    for name, body in re.findall(r"static const \w+ (\w+)\[\d+\][^=]*= \{(.*?)\};", text, re.S):
        out[name] = np.array([float(v.strip().rstrip("f")) for v in body.replace("\n", " ").split(",") if v.strip()])
    return out


def phasor(f: Fraction, n: np.ndarray, offset: Fraction = Fraction(0)) -> np.ndarray:
    """exp(-j 2 pi f (n + offset)), the phase reduced exactly in integers."""
    den = f.denominator * offset.denominator
    k = (f.numerator * (n.astype(object) * offset.denominator + offset.numerator)) % den
    return np.exp(-2j * np.pi * k.astype(float) / den)


def main(exe: str) -> None:
    rng = np.random.default_rng(1)
    n = 400_000
    t = np.arange(n)
    chans = {"wwv5": Fraction(-5, 13), "wwv10": Fraction(-1, 13), "wwv15": Fraction(3, 13),
             "b30": Fraction(-9, 130), "b17": Fraction(115, 273)}
    offs = {"wwv5": 310.0, "wwv10": -1250.0, "wwv15": 40.0, "b30": 12500.0, "b17": -15000.0}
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
    # what the program does first: round to 8 bits, halves upward, saturating
    i8 = np.clip((iq.astype(int) + 8) >> 4, -128, 127)
    x8 = i8[0::2] + 1j * i8[1::2]

    tb = tables()
    w = tb["stage1_seg"].reshape(4, 5, 16)[:, :, :13].ravel()       # rows of 5 x (13 padded to 16)
    assert len(w) == 260 and w.sum() == float(re.search(r"STAGE1_SUM (\d+)", (HERE / "filters.h").read_text())[1])
    h2 = {"wwv5": tb["stage2_wwv"], "wwv10": tb["stage2_wwv"], "wwv15": tb["stage2_wwv"], "b30": tb["stage2_b30"],
          "b17": tb["stage2_b17_re"] + 1j * tb["stage2_b17_im"]}
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "in.iq"
        iq.tofile(raw)
        subprocess.run([exe, "-i", str(raw), "-o", tmp, "-g", "16"], check=True)
        run = Path(tmp) / "run_0000"
        meta = json.loads((run / "meta.json").read_text())
        assert meta["input_bits"] == 8
        hops = (n - len(w)) // D1 + 1
        idx = np.arange(hops)[:, None] * D1 + np.arange(len(w))[None, :]
        for c in meta["channels"]:
            name = c["name"]
            f = chans[name]
            assert Fraction(c["nco_num"], c["nco_den"]) == f
            got = np.fromfile(run / f"{name}_00000.iq", "<i2").astype(float)
            got = got[0::2] + 1j * got[1::2]
            h = h2[name]
            d2 = c["decimation"] // D1
            if name == "b17":
                fb = Fraction(11, 26)
                s1 = (x8 * phasor(fb, t))[idx] @ w
                # the rest of the way down, its phase counted at the centre of each window
                s1 = s1 * phasor(f - fb, np.arange(hops) * D1, Fraction(259, 2))
            else:
                s1 = (x8 * phasor(f, t))[idx] @ w
            k = (hops - len(h)) // d2 + 1
            idx2 = np.arange(k)[:, None] * d2 + np.arange(len(h))[None, :]
            ref = 16 * 16 * (s1[idx2] @ h) / w.sum()
            # the program works in whole capture blocks of 65 samples x hops and leaves a last part hop
            assert 0 <= k - len(got) <= 1, (name, len(got), k)
            k = len(got)
            ref = ref[:k]
            err = np.abs(got - ref).max()
            # the times: phase of the tone at each output sample
            tk = c["first_sample_input_time"] + np.arange(k) * c["decimation"]
            want = np.exp(1j * (2 * np.pi * offs[name] / FS * tk + phase[name]))
            z = (got * np.conj(want)).mean()            # the tone, averaged over the run
            gain_db = 20 * np.log10(abs(z) / (16 * amp))
            print(f"{name:6s} {k:5d} samples at {c['sample_rate_hz']:.0f}/s  max error {err:.2f} counts  "
                  f"tone at {offs[name]:+8.0f} Hz: phase error {np.angle(z)*1e3:+.2f} mrad, gain {gain_db:+.3f} dB")
            assert err < 1.5, "output differs from the definition"
            assert abs(np.angle(z)) < 5e-3 and abs(gain_db) < 0.05
        print("ok")


if __name__ == "__main__":
    main(sys.argv[1])
