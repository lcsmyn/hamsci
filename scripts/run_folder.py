"""Read a run folder written by plutoddc (``firmware/plutosky``).

A run folder holds ``meta.json`` (the channels and their sample rates),
``log.jsonl``, and each channel's samples in ``<name>_00000.iq``,
``<name>_00001.iq``, ...: raw interleaved little-endian int16, I then Q.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np


def read_meta(run_dir) -> dict:
    """The run's ``meta.json``."""
    path = Path(run_dir) / "meta.json"
    if not path.is_file():
        raise SystemExit(f"{run_dir}: no meta.json, so this is not a run folder")
    return json.loads(path.read_text())


def channel_names(meta: dict) -> list[str]:
    return [c["name"] for c in meta["channels"]]


def sample_rate(meta: dict, name: str) -> float:
    for c in meta["channels"]:
        if c["name"] == name:
            return float(c["sample_rate_hz"])
    raise SystemExit(f"no channel {name!r} in meta.json; it has {', '.join(channel_names(meta))}")


def lost_samples(run_dir) -> bool:
    """True if any line of the run's log reports lost samples."""
    path = Path(run_dir) / "log.jsonl"
    if not path.is_file():
        return False
    for line in path.read_text().splitlines():
        try:
            if json.loads(line).get("lost_samples"):
                return True
        except json.JSONDecodeError:
            continue
    return False


def load_channel(run_dir, name: str) -> np.ndarray:
    """All samples of one channel, its files joined in order, as complex64."""
    paths = sorted(Path(run_dir).glob(f"{name}_[0-9]*.iq"))
    if not paths:
        raise SystemExit(f"{run_dir}: no files for channel {name!r}")
    parts = []
    for p in paths:
        raw = np.fromfile(p, dtype="<i2")
        parts.append(raw[:raw.size // 2 * 2].astype(np.float32).view(np.complex64))
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def averaged_spectrum(x: np.ndarray, rate: float, resolution_hz: float) -> tuple[np.ndarray, np.ndarray]:
    """Power density of ``x`` averaged over the whole array.

    Hann-windowed segments of ``rate / resolution_hz`` samples, half
    overlapping. Returns the frequencies (Hz, ascending) and the density in
    input units squared per Hz, the unit of ``Phasors.noise_density``. A
    steady line of amplitude ``A`` stands ``A**2 / (1.5 * resolution_hz)``
    high.
    """
    n = int(round(rate / resolution_hz))
    if n < 8 or n > x.size:
        raise SystemExit(f"a resolution of {resolution_hz:g} Hz needs segments of {n} samples; "
                         f"the channel has {x.size} at {rate:g} samples/s")
    w = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / n)).astype(np.float32)
    starts = range(0, x.size - n + 1, n // 2)
    power = np.zeros(n)
    for s in starts:
        power += np.abs(np.fft.fft(x[s:s + n] * w)) ** 2
    density = power / (len(starts) * rate * float(np.sum(w.astype(np.float64) ** 2)))
    return np.fft.fftshift(np.fft.fftfreq(n, 1.0 / rate)), np.fft.fftshift(density)


def find_carrier(x: np.ndarray, rate: float, skip_hz: float, resolution_hz: float = 1.0) -> float:
    """Frequency of the strongest line in the averaged spectrum, leaving out
    ``skip_hz`` either side of 0 Hz."""
    f, density = averaged_spectrum(x, rate, resolution_hz)
    density = np.where(np.abs(f) < skip_hz, 0.0, density)
    return float(f[np.argmax(density)])
