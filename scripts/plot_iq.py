#!/usr/bin/env python3
"""Phase, frequency and noise over time of the carriers in a recorded run.

Takes a run folder written by plutoddc (``meta.json`` and the channels'
``.iq`` files), puts each channel through the front end
(``CoherentIntegrator``) at the frequency where its carrier sits in the
stream, and plots, per channel:

    phase      unwrapped phase of the phasors against the reference
    frequency  from the phase step between consecutive blocks
    noise      the phasors' ``noise_density``, as the integrator estimates it
               next to the carrier

The channels are those named ``wwv...`` in ``meta.json`` unless
``--channels`` names others; the sample rates come from ``meta.json``.

Nothing here corrects the receiver's own oscillators (no pilot, no
reference link), so their drift is in the phase and frequency in full.

The carrier is generally not at 0 Hz in the stream: the receiver's
oscillators are off by parts per million of more than 100 MHz. The script
looks for it: the strongest line of the channel's spectrum averaged over
the run at 1 Hz resolution, leaving out ``--skip`` Hz either side of 0 Hz,
where the radio's own clocks can leave a line. ``--offset wwv5=-1921.5``
sets a channel's carrier by hand instead. Either way it must be within
about 1/(2 x block) of the truth over the whole run; a phase step of more
than half a cycle between blocks cannot be told from one the other way.

Example:
    python scripts/plot_iq.py data/run_0002 --out plots/run_0002_wwv.png
"""

from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from run_folder import channel_names, find_carrier, load_channel, lost_samples, read_meta, sample_rate
from wwvdsp.dsp import CoherentIntegrator

EVERY_BLOCK = "#b8b8b8"
MEDIAN = "#257de0"
TEXT = "#191919"


def running_median(x: np.ndarray, n: int) -> np.ndarray:
    """Median of consecutive groups of ``n`` values."""
    m = x.size // n
    return np.median(x[:m * n].reshape(m, n), axis=1)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("run", help="run folder (holds meta.json and the .iq files)")
    p.add_argument("--channels", nargs="+", help="channels to plot (default: those named wwv...)")
    p.add_argument("--offset", nargs="+", default=[], metavar="NAME=HZ",
                   help="carrier frequency in a channel's stream, instead of searching for it")
    p.add_argument("--skip", type=float, default=20.0,
                   help="the carrier search leaves out this many Hz either side of 0 Hz (default 20)")
    p.add_argument("--block", type=float, default=0.1, help="integration time, s (default 0.1)")
    p.add_argument("--window", choices=("rect", "hann"), default="hann")
    p.add_argument("--smooth", type=int, default=50, help="blocks per median point (default 50)")
    p.add_argument("--out", help="default: <run folder name>_iq.png")
    a = p.parse_args(argv)

    run = Path(a.run)
    meta = read_meta(run)
    names = a.channels or [c for c in channel_names(meta) if c.startswith("wwv")]
    if not names:
        p.error("no channels named wwv... in meta.json; give --channels")
    given = {}
    for item in a.offset:
        name, sep, value = item.partition("=")
        if not sep or name not in names:
            p.error(f"--offset {item}: write NAME=HZ with NAME one of {', '.join(names)}")
        given[name] = float(value)
    if lost_samples(run):
        print("warning: log.jsonl reports lost samples; the phase is not continuous across them")
    out = a.out or f"{run.resolve().name}_iq.png"

    n = len(names)
    fig, ax = plt.subplots(n, 3, figsize=(19, 3.2 * n), sharex=True, squeeze=False, constrained_layout=True)
    for row, name in enumerate(names):
        rate = sample_rate(meta, name)
        x = load_channel(run, name)
        found = name not in given
        offset = find_carrier(x, rate, a.skip) if found else given[name]
        ph = CoherentIntegrator(rate, [offset], a.block, a.window).process(x)
        z = ph.phasor[:, 0]
        t = ph.time_s

        phase = np.unwrap(np.angle(z))
        # Frequency from the phase step between consecutive blocks, at the
        # time halfway between them.
        freq = np.angle(z[1:] * np.conj(z[:-1])) / (2 * np.pi * ph.block_seconds)
        tf = 0.5 * (t[1:] + t[:-1])
        s = a.smooth
        fmed = running_median(freq, s)

        ax[row, 0].plot(t, phase, lw=1, color=MEDIAN)
        ax[row, 0].set_ylabel("phase (rad)", color=TEXT)
        ax[row, 0].set_title(f"{name}: phase against {offset:g} Hz", loc="left", fontsize=10, color=TEXT)

        ax[row, 1].plot(tf, freq, lw=0.3, color=EVERY_BLOCK, label="every block")
        ax[row, 1].plot(running_median(tf, s), fmed, lw=1.2, color=MEDIAN, label=f"median of {s}")
        limit = 0.5 / ph.block_seconds
        ax[row, 1].set_ylim(-limit, limit)
        ax[row, 1].set_ylabel("frequency (Hz)", color=TEXT)
        ax[row, 1].set_title(f"{name}: frequency from {offset:g} Hz", loc="left", fontsize=10, color=TEXT)
        if row == 0:
            ax[row, 1].legend(loc="upper right", fontsize=8, frameon=False)

        noise_db = 10 * np.log10(ph.noise_density[:, 0])
        ax[row, 2].plot(t, noise_db, lw=0.3, color=EVERY_BLOCK)
        ax[row, 2].plot(running_median(t, s), running_median(noise_db, s), lw=1.2, color=MEDIAN)
        ax[row, 2].set_ylabel("noise density (dB, file units$^2$/Hz)", color=TEXT)
        ax[row, 2].set_title(f"{name}: noise density next to the carrier", loc="left", fontsize=10, color=TEXT)

        print(f"{name}: {z.size} blocks, {t[-1]:.1f} s at {rate:g} samples/s, "
              f"reference {offset:g} Hz ({'found' if found else 'given'}); "
              f"median noise density {np.median(noise_db):.1f} dB (file units^2/Hz), "
              f"median C/N0 {np.median(ph.cn0_dbhz):.1f} dB-Hz; "
              f"frequency from reference: median {np.median(freq):+.3f} Hz, "
              f"medians of {s} blocks from {fmed.min():+.3f} to {fmed.max():+.3f} Hz; "
              f"phase at the end {phase[-1] - phase[0]:+.0f} rad")
        if max(-fmed.min(), fmed.max()) > 0.8 * limit:
            print(f"  warning: the frequency comes within 20 % of the +-{limit:g} Hz that {ph.block_seconds:g} s "
                  "blocks can tell apart; use a shorter --block or another --offset")

    for x in ax.ravel():
        x.grid(alpha=0.25, lw=0.5)
        x.tick_params(colors=TEXT, labelsize=9)
    for x in ax[-1]:
        x.set_xlabel("time from the first sample (s)", color=TEXT)
    fig.suptitle(f"{run.resolve().name}: {ph.block_seconds:g} s blocks, {a.window} window; "
                 "the receiver's oscillators are not corrected", fontsize=11, color=TEXT)
    fig.savefig(out, dpi=110)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
