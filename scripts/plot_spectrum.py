#!/usr/bin/env python3
"""Spectrum of one channel of a recorded run, averaged over the run.

Takes a run folder written by plutoddc and a channel name from its
``meta.json``, and plots the power density of the channel's samples against
frequency in the channel (0 Hz is the channel's centre, ``f_ddc_hz`` in
``meta.json``). The whole channel is shown unless ``--span`` narrows it.

The average is over the whole run, so a line that drifts is smeared over
the frequencies it visited.

Example:
    python scripts/plot_spectrum.py data/run_0002 wwv10 --out plots/run_0002_wwv10_spectrum.png
    python scripts/plot_spectrum.py data/run_0002 wwv10 --span -2100 -1900 --resolution 0.1
"""

from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from run_folder import averaged_spectrum, load_channel, read_meta, sample_rate

LINE = "#257de0"
TEXT = "#191919"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("run", help="run folder (holds meta.json and the .iq files)")
    p.add_argument("channel", help="channel name, as in meta.json (wwv5, wwv10, ...)")
    p.add_argument("--resolution", type=float, default=1.0, help="frequency resolution, Hz (default 1)")
    p.add_argument("--span", type=float, nargs=2, metavar=("LOW", "HIGH"),
                   help="frequencies in the channel to show, Hz (default: the whole channel)")
    p.add_argument("--out", help="default: <run folder name>_<channel>_spectrum.png")
    a = p.parse_args(argv)

    run = Path(a.run)
    rate = sample_rate(read_meta(run), a.channel)
    x = load_channel(run, a.channel)
    f, density = averaged_spectrum(x, rate, a.resolution)
    low, high = a.span if a.span else (-rate / 2, rate / 2)
    show = (f >= low) & (f <= high)
    if show.sum() < 2:
        p.error(f"--span holds no points; the channel runs from {-rate / 2:g} to {rate / 2:g} Hz")
    f, db = f[show], 10 * np.log10(density[show] + 1e-30)
    out = a.out or f"{run.resolve().name}_{a.channel}_spectrum.png"

    fig, ax = plt.subplots(figsize=(13, 5), constrained_layout=True)
    ax.plot(f, db, lw=0.8, color=LINE)
    ax.set_xlim(low, high)
    ax.set_xlabel("frequency in the channel (Hz)", color=TEXT)
    ax.set_ylabel("power density (dB, file units$^2$/Hz)", color=TEXT)
    ax.grid(alpha=0.25, lw=0.5)
    ax.tick_params(colors=TEXT, labelsize=9)
    ax.set_title(f"{run.resolve().name} {a.channel}: spectrum averaged over {x.size / rate:.1f} s, "
                 f"{f[1] - f[0]:g} Hz resolution, Hann window", loc="left", fontsize=11, color=TEXT)
    fig.savefig(out, dpi=110)

    top = int(np.argmax(db))
    print(f"{a.channel}: {x.size} samples, {x.size / rate:.1f} s at {rate:g} samples/s; "
          f"{f[1] - f[0]:g} Hz resolution; strongest point shown {db[top]:.1f} dB at {f[top]:+.1f} Hz, "
          f"median {np.median(db):.1f} dB")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
