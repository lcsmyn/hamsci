#!/usr/bin/env python3
"""Run the coherent integrator on an I/Q recording and plot the result.

Reads raw interleaved little-endian int16 I/Q (SigMF "ci16_le" data file).

Example:
    python scripts/plot_phasors.py test_data/rec.sigmf-data --rate 200 \
        --start 2021-11-29T18:33:48 --out plots/rec.png
"""

from __future__ import annotations

import argparse
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from wwvdsp.dsp import integrate


def load_ci16(path: str) -> np.ndarray:
    raw = np.fromfile(path, dtype="<i2")
    return raw[0::2] + 1j * raw[1::2]


def running_median(x: np.ndarray, n: int) -> np.ndarray:
    """Median of consecutive groups of ``n`` values."""
    m = x.size // n
    return np.median(x[:m * n].reshape(m, n), axis=1)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("path")
    p.add_argument("--rate", type=float, required=True, help="samples per second")
    p.add_argument("--offset", type=float, default=0.0, help="tone frequency in the stream, Hz")
    p.add_argument("--block", type=float, default=1.0, help="integration time, s")
    p.add_argument("--start", help="UTC start time, ISO format (for the time axis)")
    p.add_argument("--smooth", type=int, default=60, help="blocks per median point")
    p.add_argument("--out", default="phasors.png")
    a = p.parse_args(argv)

    r = integrate(load_ci16(a.path), a.rate, [a.offset], a.block)
    z = r.phasor[:, 0]
    hours = r.time_s / 3600
    xlabel = "hours from start"
    if a.start:
        t0 = datetime.fromisoformat(a.start)
        hours = hours + t0.hour + t0.minute / 60 + t0.second / 3600
        xlabel = f"hours UTC from {t0.date()} 00:00"

    # Frequency from the phase step between consecutive blocks.
    freq = np.angle(z[1:] * np.conj(z[:-1])) / (2 * np.pi * a.block)
    s = a.smooth
    hs = running_median(hours, s)

    fig, ax = plt.subplots(5, 1, figsize=(12, 15), sharex=True, constrained_layout=True)
    ax[0].plot(hours, 20 * np.log10(r.amplitude[:, 0]), lw=0.3, color="0.7")
    ax[0].plot(hs, 20 * np.log10(running_median(r.amplitude[:, 0], s)), lw=1)
    ax[0].set_ylabel("amplitude\n(dB, ADC units)")

    ax[1].plot(hours, 10 * np.log10(r.noise_density[:, 0]), lw=0.3, color="0.7")
    ax[1].plot(hs, 10 * np.log10(running_median(r.noise_density[:, 0], s)), lw=1)
    ax[1].set_ylabel("noise density\n(dB, units$^2$/Hz)")

    ax[2].plot(hours, r.cn0_dbhz[:, 0], lw=0.3, color="0.7")
    ax[2].plot(hs, running_median(r.cn0_dbhz[:, 0], s), lw=1)
    ax[2].set_ylabel("C/N0 (dB-Hz)")

    ax[3].plot(hours[1:], 1e3 * freq, lw=0.3, color="0.7")
    ax[3].plot(running_median(hours[1:], s), 1e3 * running_median(freq, s), lw=1)
    lim = 1e3 * max(0.05, 4 * np.std(running_median(freq, s)))
    med = 1e3 * np.median(freq)
    ax[3].set_ylim(med - lim, med + lim)
    ax[3].set_ylabel("frequency offset\n(mHz)")

    # Spectrogram of the phasor series: shows every component within
    # +-1/(2*block) Hz of the reference, not only the strongest.
    nseg = 512
    m = z.size // nseg
    seg = z[:m * nseg].reshape(m, nseg) * np.hanning(nseg)
    spec = np.fft.fftshift(np.abs(np.fft.fft(seg, axis=1)) ** 2, axes=1)
    f = np.fft.fftshift(np.fft.fftfreq(nseg, a.block))
    db = 10 * np.log10(spec.T + 1e-30)
    top = np.percentile(db, 99.9)
    ax[4].pcolormesh(hours[:m * nseg:nseg], f, db, vmin=top - 70, vmax=top, shading="auto")
    ax[4].set_ylabel("spectrum of phasors\n(Hz from reference)")
    ax[4].set_xlabel(xlabel)

    for x in ax[:4]:
        x.grid(alpha=0.3)
    fig.suptitle(f"{a.path.split('/')[-1]}\n{a.block:g} s blocks, reference at {a.offset:g} Hz; "
                 f"grey: every block, blue: median of {s}")
    fig.savefig(a.out, dpi=110)

    print(f"blocks: {z.size}, duration {r.time_s[-1] / 3600:.2f} h")
    print(f"median amplitude {np.median(r.amplitude):.1f}, median C/N0 {np.median(r.cn0_dbhz):.1f} dB-Hz")
    print(f"median frequency offset {1e3 * np.median(freq):.2f} mHz")
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
