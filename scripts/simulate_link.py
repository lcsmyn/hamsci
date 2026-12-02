"""Simulate the two-beacon reference link and report what each correction leaves.

Test 1 of docs/plans/reference_link.md. Usage:

    python scripts/simulate_link.py [--hours 24] [--seed 0] [--plot out.png]

For each offsite station and each WWV band it prints the error of the
corrected WWV phase against what it should be (the base's clock and the base
antenna's straight-line part), for three corrections:

    two beacons   the plan: subtract the base, fit the line through both beacons
    one beacon    the earlier design: scale the 30 m beacon by f / f_R
    no base       two beacons, but without subtracting the base's reception

and, for the plan's correction, the error of the difference with the base's
own WWV phase, which is what interferometry and inter-station Doppler use.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wwvdsp.sim.link import LinkConfig, correct, errors, evaluate, simulate, theory_freq_rms  # noqa: E402


def row(label, err, theory):
    cols = [f"{label:<22}"]
    for i in range(err.phase_rms.size):
        cols.append(f"{1e3 * err.phase_rms[i]:7.1f} {1e3 * err.slow_phase_rms[i]:6.2f} "
                    f"{1e3 * err.freq_rms_5s[i]:8.3f} {1e6 * err.bias_hz[i]:9.3f}")
    print(" | ".join(cols))


def budget(cfg):
    """Slow error (rms of 300 s means) of the plan's correction, with one
    effect at a time switched off. The noise draws are the same in every run."""
    variants = {
        "all effects": cfg,
        "no azimuth term": replace(cfg, transmitter=replace(cfg.transmitter, azimuth_wet=0.0)),
        "no soil delay": replace(cfg, soil_delay_s=0.0),
        "no chain curvature": replace(cfg, chain=replace(cfg.chain, corner_per_c=0.0, wet_corner=0.0)),
        "none of the three": replace(
            cfg, soil_delay_s=0.0,
            transmitter=replace(cfg.transmitter, azimuth_wet=0.0),
            chain=replace(cfg.chain, corner_per_c=0.0, wet_corner=0.0)),
    }
    print("slow error budget, two beacons: rms of 300 s means, mrad, per band")
    for label, c in variants.items():
        base, stations = simulate(c)
        parts = []
        for st in stations:
            e = errors(st.time_s, correct(st, base) - st.ideal, c.block_seconds)
            parts.append(f"{st.name}: " + " ".join(f"{1e3 * v:5.2f}" for v in e.slow_phase_rms))
        print(f"  {label:<20} " + " | ".join(parts))
    print()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--plot", type=Path, help="write a plot of the slow error of the two-beacon correction")
    ap.add_argument("--budget", action="store_true",
                    help="rerun with each slow effect switched off to attribute the slow error")
    args = ap.parse_args()

    cfg = LinkConfig(duration_s=args.hours * 3600, seed=args.seed)
    if args.hours < 20:
        # Keep the rain shower inside a short run.
        cfg = replace(cfg, rain_s=(0.25 * cfg.duration_s, 0.5 * cfg.duration_s))
    t_start = time.time()
    base, stations = simulate(cfg)
    print(f"simulated {args.hours:g} h in {time.time() - t_start:.1f} s; "
          f"WWV {cfg.wwv_cn0:g} dB-Hz, beacons {cfg.beacon_cn0} dB-Hz at "
          f"{np.array(cfg.beacon_hz) / 1e6} MHz")
    th = theory_freq_rms(cfg.wwv_cn0, cfg.block_seconds)
    print(f"thermal limit, 5-block frequency rms: {1e3 * th:.3f} mHz "
          f"({1e3 * th * np.sqrt(2):.3f} mHz for a difference of two stations)\n")

    bands = "  ".join(f"{f / 1e6:g} MHz" for f in cfg.wwv_hz)
    print(f"per band ({bands}): phase rms mrad, 300 s-mean rms mrad, "
          f"5 s frequency rms mHz, whole-run bias uHz\n")
    results = {}
    for st in stations:
        print(f"station {st.name}")
        for label, kw in (("two beacons", dict(beacons="two", base=base)),
                          ("one beacon", dict(beacons="one", base=base)),
                          ("no base", dict(beacons="two", base=None))):
            corr = correct(st, **kw)
            ideal, vs_base = evaluate(st, base, corr, cfg.block_seconds)
            row(label, ideal, th)
            results[st.name, label] = corr - st.ideal
            if label == "two beacons":
                row("  minus base WWV", vs_base, th * np.sqrt(2))
        print()

    if args.budget:
        budget(cfg)

    if args.plot:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, axes = plt.subplots(len(stations), 1, figsize=(10, 3.2 * len(stations)), sharex=True)
        win = int(round(300 / cfg.block_seconds))
        for ax, st in zip(np.atleast_1d(axes), stations):
            err = results[st.name, "two beacons"]
            n = (err.shape[0] // win) * win
            th = st.time_s[:n].reshape(-1, win).mean(1) / 3600
            for i, f in enumerate(cfg.wwv_hz):
                e = err[:, i] - err[:, i].mean()
                ax.plot(th, 1e3 * e[:n].reshape(-1, win).mean(1), label=f"{f / 1e6:g} MHz")
            ax.axvspan(*np.array(cfg.rain_s) / 3600, color="0.9", label="rain")
            ax.set_ylabel(f"station {st.name}\nerror, mrad (300 s mean)")
            ax.legend(loc="upper left", ncol=3, fontsize=8)
        np.atleast_1d(axes)[-1].set_xlabel("hours")
        fig.tight_layout()
        fig.savefig(args.plot, dpi=120)
        print(f"wrote {args.plot}")


if __name__ == "__main__":
    main()
