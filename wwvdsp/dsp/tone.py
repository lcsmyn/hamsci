"""Amplitude of a steady tone in a block of samples."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# Five-term flat-top window. Its response is flat to about 0.01 dB across a
# frequency bin, so the peak bin gives the amplitude without needing the tone
# to sit exactly on a bin.
_FLATTOP = (0.21557895, 0.41663158, 0.277263158, 0.083578947, 0.006947368)


def flattop(n: int) -> np.ndarray:
    k = 2 * np.pi * np.arange(n) / n
    a = _FLATTOP
    return a[0] - a[1] * np.cos(k) + a[2] * np.cos(2 * k) - a[3] * np.cos(3 * k) + a[4] * np.cos(4 * k)


@dataclass(frozen=True)
class Tone:
    freq_hz: float
    """Centre of the peak bin (resolution ``sample_rate / n``)."""
    amplitude: float
    """Peak amplitude for real input, magnitude for complex input."""


def measure_tone(
    x: np.ndarray,
    sample_rate: float,
    expected_hz: float | None = None,
    search_hz: float | None = None,
) -> Tone:
    """Find the strongest tone in ``x`` and return its frequency and amplitude.

    With ``expected_hz`` the search is limited to ``expected_hz +- search_hz``
    (default: 1 % of the sample rate). The mean is removed first, so DC is
    never reported.
    """
    x = np.asarray(x)
    is_complex = np.iscomplexobj(x)
    x = x.astype(np.complex128 if is_complex else np.float64)
    x = x - x.mean()
    n = x.size
    w = flattop(n)

    if is_complex:
        spec = np.fft.fft(x * w)
        freqs = np.fft.fftfreq(n, 1 / sample_rate)
        scale = 1.0 / w.sum()
    else:
        spec = np.fft.rfft(x * w)
        freqs = np.fft.rfftfreq(n, 1 / sample_rate)
        scale = 2.0 / w.sum()

    mag = np.abs(spec)
    if expected_hz is not None:
        if search_hz is None:
            search_hz = 0.01 * sample_rate
        mag = np.where(np.abs(freqs - expected_hz) <= search_hz, mag, 0.0)
    k = int(np.argmax(mag))
    return Tone(freq_hz=float(freqs[k]), amplitude=float(mag[k] * scale))
