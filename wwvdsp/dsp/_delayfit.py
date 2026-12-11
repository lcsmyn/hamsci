"""The delay fit shared by ``BurstTimer`` and ``TickTimer``.

Both timers have a known waveform (the replica) and a segment of samples in
the carrier's frame, already placed within a sample or so of the replica,
and want the remaining delay as a fraction of a sample. The replica is
given by its spectrum on the segment's FFT grid, so a delay ``d`` is the
linear phase ``exp(-1j * w * d)``, exact for any ``d``.

``fit_delay`` maximises ``|C|^2`` by Newton steps, ``C`` being the
correlation of the segment with the replica delayed by ``d``; with
``frequency`` the segment is also turned by a residual carrier frequency
``nu``, fitted jointly. The complex amplitude follows, the noise comes from
the residual, and the delay's standard deviation from the linearised fit.

Data and replica are tapered alike toward the channel's Nyquist frequency
(``edge_taper``), so that a flat replica has no edge where the real channel
has its stop band.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

TAPER_FROM = 0.8
"""Data and replica taper to zero at the channel's Nyquist frequency from
this fraction of it."""


def edge_taper(channel_hz: np.ndarray, sample_rate: float) -> np.ndarray:
    """Raised-cosine taper per bin: 1 up to ``TAPER_FROM`` of the Nyquist
    frequency, 0 at it. ``channel_hz`` is each bin's frequency in the
    channel (not in the carrier's frame)."""
    u = np.clip((np.abs(channel_hz) / (sample_rate / 2) - TAPER_FROM) / (1 - TAPER_FROM), 0.0, 1.0)
    return 0.5 + 0.5 * np.cos(np.pi * u)


@dataclass(frozen=True)
class DelayFit:
    delay: float
    """Delay of the replica that fits the segment, samples."""
    freq: float
    """Residual carrier frequency, cycles per sample; 0 if not fitted."""
    amplitude: complex
    """Complex amplitude of the replica in the segment."""
    noise_var: float
    """Variance of the complex noise per sample, from the residual, scaled
    back to white noise."""
    sigma: float
    """Standard deviation of ``delay`` from that noise, samples."""
    stretch_ref: float
    """A stretch of the segment by ``eps`` about the coordinate
    ``m = stretch_ref`` (``m`` counted from the segment's middle) leaves the
    fitted delay unbiased; about ``m = 0`` it moves it by
    ``eps * stretch_ref``."""


def fit_delay(x: np.ndarray, replica: np.ndarray, replica_spec: np.ndarray, taper: np.ndarray,
              w: np.ndarray, *, frequency: bool = True, max_iter: int = 30) -> DelayFit:
    """Fit the delay of ``replica`` in the segment ``x``.

    x:            the segment, complex, in the carrier's frame.
    replica:      the replica at zero delay, same length.
    replica_spec: its FFT (already tapered where its parts were built in
                  the frequency domain).
    taper:        ``edge_taper`` on the same bins.
    w:            angular frequency of each bin in the carrier's frame, rad
                  per sample.
    frequency:    also fit a residual carrier frequency.
    """
    mr = x.size
    m = np.arange(mr) - mr / 2
    fc = np.conj(replica_spec) * taper / mr
    d, nu = 0.0, 0.0
    y0 = None if frequency else np.fft.fft(x)
    for _ in range(max_iter):
        if frequency:
            y = x * np.exp(-2j * np.pi * nu * m)
            y0, y1, y2 = np.fft.fft(y), np.fft.fft(-2j * np.pi * m * y), np.fft.fft(-((2 * np.pi * m) ** 2) * y)
        e = fc * np.exp(1j * w * d)
        c, cd, cdd = np.sum(y0 * e), np.sum(1j * w * y0 * e), np.sum(-(w**2) * y0 * e)
        if frequency:
            cn, cnn, cdn = np.sum(y1 * e), np.sum(y2 * e), np.sum(1j * w * y1 * e)
            grad = 2 * np.real(np.conj(c) * np.array([cd, cn]))
            hess = 2 * np.real(np.array([
                [np.conj(cd) * cd + np.conj(c) * cdd, np.conj(cd) * cn + np.conj(c) * cdn],
                [np.conj(cn) * cd + np.conj(c) * cdn, np.conj(cn) * cn + np.conj(c) * cnn]]))
            if not (np.linalg.eigvalsh(hess) < 0).all():
                break
            step = -np.linalg.solve(hess, grad)
            step = np.clip(step, [-1.0, -1.0 / mr], [1.0, 1.0 / mr])
            d, nu = d + float(step[0]), nu + float(step[1])
            if abs(step[0]) < 1e-9 and abs(step[1]) < 1e-12:
                break
        else:
            grad = 2 * np.real(np.conj(c) * cd)
            hess = 2 * np.real(np.conj(cd) * cd + np.conj(c) * cdd)
            if not hess < 0:
                break
            step = float(np.clip(-grad / hess, -1.0, 1.0))
            d += step
            if abs(step) < 1e-9:
                break
    # Amplitude and noise, in the frequency domain with the data tapered
    # like the replica; the noise is scaled back to white noise.
    ys = np.fft.fft(x * np.exp(-2j * np.pi * nu * m)) * taper
    rs = replica_spec * np.exp(-1j * w * d)
    amp = np.vdot(rs, ys) / np.vdot(rs, rs).real
    resid = ys - amp * rs
    noise_var = float(np.sum(np.abs(resid) ** 2) / mr**2 / np.mean(taper**2))

    # Bound and reference point from the linearised fit: parameters delay,
    # frequency (if fitted), and the complex amplitude (two columns).
    dr = np.fft.ifft(1j * w * replica_spec)            # derivative of the replica
    cols = [-dr, 2j * np.pi * m * replica, replica, 1j * replica] if frequency else [-dr, replica, 1j * replica]
    gram = np.array([[np.real(np.vdot(a_, b_)) for b_ in cols] for a_ in cols])
    inv = np.linalg.inv(gram)
    with np.errstate(divide="ignore", invalid="ignore"):
        sigma = float(np.sqrt(noise_var / (2 * abs(amp) ** 2) * inv[0, 0]))
    # A stretch about segment coordinate m = 0 perturbs the replica by
    # -eps m r'; the fitted delay moves by eps * k1, and a pure delay of
    # one sample (-r') by one sample, so a stretch about m = k1 leaves
    # the delay unbiased.
    k1 = float((inv @ np.array([np.real(np.vdot(c_, -m * dr)) for c_ in cols]))[0])
    return DelayFit(float(d), float(nu), complex(amp), noise_var, sigma, k1)
