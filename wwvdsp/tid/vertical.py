"""Lag between two bands on one path (SUMMARY_REPORT, Section 7).

Two frequencies from one transmitter reflect at different heights. A
disturbance whose phase moves vertically reaches one height before the
other, so the two bands' phase records are copies of each other shifted in
time. With band 1 the lower frequency,

    x_2(t) ~= a x_1(t - tau_12)

defines ``tau_12``: positive when band 2's record follows band 1's. For a
perturbation going as cos(omega t - k_z z), omega tau_12 = k_z (h_2 - h_1).
That last step, and so the sign of k_z, is not checked here: it needs a
simulated layer, which is not built yet. What is checked is the
definition above.

Input: the two bands' unwrapped phase, rad, on one time grid, lower band
first; ``series.align([ph, ph], [column_1, column_2])`` builds it from one
station's ``Phasors`` and gives the segments. Use the phase (after
``KalmanDoppler``, its phase state, which is what ``align`` takes), not
``kalman_freq_hz``: the filter's Doppler estimate lags by an amount that
depends on ``rate_noise`` and C/N0, which differ between bands. The lag
between two Doppler records is the lag between the two phase records.

Method
------
1. Each continuous piece is averaged to ``resample_s``, band-passed in one
   period band and trimmed (``series.band_passed``, the velocity's
   processing; the same filter on both bands, zero phase).
2. Cross-correlation in the time domain, summed over pieces and divided
   by the number of products at each lag. Its maximum within half the mean
   period of zero lag is ``tau_xcorr_s``. Half a period is where the
   phase lag reaches pi: beyond it a lag cannot be told from the one a
   whole period less, and the peak nearest zero is taken as the right one.
3. Band 2 is shifted by that lag and the cross-spectrum
   S_12(f) = <X_2 X_1*> of the aligned pieces is estimated with Slepian
   (DPSS) tapers. Aligning first matters: the tapers average over a band
   2W wide, and a lag of 5 min turns the phase by more than a radian
   across it. Every piece gets the same W in Hz (``time_bandwidth`` over
   the longest piece's length), so a longer piece gives more tapers.
4. Per frequency bin (bins 2W apart, so nearly independent): the phase
   lag -arg S_12 plus what the shift took out, the coherence gamma^2, and
   the phase's variance (1 - gamma^2) / (2 n gamma^2) for n tapers.
5. ``tau_s`` from a weighted fit of phase = 2 pi f tau through the origin
   over the bins with coherence above ``min_coherence``. ``chi2`` near 1
   says one delay fits; much more, that the bins disagree (several waves
   with different vertical wavelengths).
   Steps 3 to 5 are repeated with the fitted remainder added to the
   shift, until the remainder is under a hundredth of a sample.
6. ``sigma_tau_s`` is the larger of two: the fit's own, from the bins'
   coherence, and a jackknife over the tapers. The first alone was 10 to
   50 % too small in simulation (the weights come from the same few
   tapers as the phases); the larger of the two matched the scatter to
   within 10 % with the default ``time_bandwidth``.

``phase_rad`` is 2 pi tau at the mean frequency of the cross-power in the
bins used (taken on a finer grid than the bins): the quantity that enters
k_z.

Not seen by this function: whether both bands are one-hop F2 throughout
(cut the record first), and a lag beyond half a period, which reads as the
one a period less; ``ambiguous`` is set only when the result is within
``margin_rad`` of pi or the correlation's maximum is at the edge of its
search.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import signal

from .series import band_passed


@dataclass(frozen=True)
class BandLag:
    tau_s: float
    """Lag of band 2 behind band 1, s; NaN if no bin is coherent enough."""
    sigma_tau_s: float
    """Its standard deviation: the larger of the two below."""
    phase_rad: float
    """2 pi f tau at the mean frequency of the cross-power."""
    sigma_phase_rad: float
    period_s: float
    """One over that mean frequency."""
    coherence: float
    """Magnitude-squared coherence of the two aligned records over the
    whole band."""
    ambiguous: bool
    """The phase lag is within ``margin_rad`` of pi, or the correlation's
    maximum was at the edge of its search."""
    tau_xcorr_s: float
    """Lag from the time-domain cross-correlation's peak (step 2)."""
    chi2: float
    """Reduced chi-squared of the fit over the bins used; NaN with one bin."""
    n_averages: int
    """Tapers averaged in each bin, all pieces together."""
    sigma_formal_s: float
    """Standard deviation of ``tau_s`` from the bins' coherence."""
    sigma_jackknife_s: float
    """The same from the scatter of the fit with each taper left out in
    turn; NaN with fewer than four tapers."""
    freq_hz: np.ndarray
    """Bin frequencies."""
    phase_f_rad: np.ndarray
    """Phase lag in each bin, rad."""
    sigma_f_rad: np.ndarray
    """Its standard deviation."""
    coherence_f: np.ndarray
    """Magnitude-squared coherence in each bin."""
    used: np.ndarray
    """Bins in the fit."""
    start_s: float
    """Time of the first sample used, s from the first row of ``phases``."""
    end_s: float
    duration_s: float
    """Length of filtered record used (gaps and trimmed ends not counted)."""
    rf_hz: tuple[float, float] | None
    """The two bands' frequencies, as given."""


def _spectra(parts, step, freq, half_bw, shift):
    """Tapered auto- and cross-spectra of the parts, band 2 advanced by
    ``shift`` samples (a fraction by linear interpolation: the records are
    sampled at least 60 times per period, and its phase error is under a
    millisecond): one row per taper and part, (n_averages, n_freq)."""
    s11, s22, s12 = [], [], []
    whole = int(np.floor(shift))
    part = float(shift - whole)
    for _, x in parts:
        n = x.shape[0]
        first, last = max(0, -whole), min(n, n - whole - 1)                # rows of band 1 that have a partner
        m = last - first
        if m < 8:
            continue
        a = x[first:last, 0]
        b = (1 - part) * x[first + whole:last + whole, 1] + part * x[first + whole + 1:last + whole + 1, 1]
        nw = max(half_bw * n * step, 1.0)
        k = max(int(2 * nw + 1e-6) - 1, 1)
        tapers = np.atleast_2d(signal.windows.dpss(m, nw, Kmax=k))
        e = np.exp(-2j * np.pi * np.outer(np.arange(m) * step, freq))
        fa, fb = (tapers * a) @ e, (tapers * b) @ e                       # (k, n_freq)
        s11.append(np.abs(fa) ** 2)
        s22.append(np.abs(fb) ** 2)
        s12.append(fb * np.conj(fa))
    if not s11:
        return np.zeros((0, freq.size)), np.zeros((0, freq.size)), np.zeros((0, freq.size), dtype=complex)
    return np.concatenate(s11), np.concatenate(s22), np.concatenate(s12)


def _fit(s11, s22, s12, n_avg, freq, min_coherence):
    """Coherence, phase and its variance per bin from summed spectra, and
    the fit of one delay to the bins that are coherent enough: the delay
    left after the shift (NaN if no bin is), its formal sigma, chi2."""
    with np.errstate(divide="ignore", invalid="ignore"):
        coh = np.where((s11 > 0) & (s22 > 0), np.abs(s12) ** 2 / (s11 * s22), 0.0)
        var = np.maximum((1 - coh) / (2 * max(n_avg, 1) * coh), 1e-12)
    resid = -np.angle(s12)
    used = (coh >= min_coherence) & np.isfinite(var) & (n_avg > 0)
    delta = sigma = chi2 = np.nan
    if used.any():
        w, f, r = 1 / var[used], freq[used], resid[used]
        norm = float(np.sum(w * f**2))
        delta = float(np.sum(w * f * r)) / (2 * np.pi * norm)
        sigma = 1 / (2 * np.pi * np.sqrt(norm))
        if used.sum() > 1:
            chi2 = float(np.sum(w * (r - 2 * np.pi * f * delta) ** 2) / (used.sum() - 1))
    return coh, var, resid, used, delta, sigma, chi2


def _correlation_peak(parts, step, max_lag):
    """Lag (in samples, interpolated) of the maximum of the cross-correlation
    within ``max_lag`` samples of zero, and whether it is at the edge."""
    lags = np.arange(-max_lag, max_lag + 1)
    num, count = np.zeros(lags.size), np.zeros(lags.size)
    for _, x in parts:
        n = x.shape[0]
        c = signal.correlate(x[:, 1], x[:, 0], mode="full")               # c[l] = sum x2[i + l] x1[i]
        inside = np.abs(lags) < n
        num[inside] += c[lags[inside] + n - 1]
        count[inside] += n - np.abs(lags[inside])
    c = np.where(count > 0, num / np.maximum(count, 1), -np.inf)
    i = int(np.argmax(c))
    if i == 0 or i == lags.size - 1 or not np.isfinite(c[i - 1]) or not np.isfinite(c[i + 1]):
        return float(lags[i]), True
    curve = c[i - 1] - 2 * c[i] + c[i + 1]
    return float(lags[i] + (0.5 * (c[i - 1] - c[i + 1]) / curve if curve < 0 else 0.0)), False


def _estimate(parts, step, band_s, time_bandwidth, min_coherence, margin_rad, rf_hz) -> BandLag:
    lo, hi = band_s
    longest = max(x.shape[0] for _, x in parts) * step
    width = 1 / lo - 1 / hi
    half_bw = min(time_bandwidth / longest, width / 2)       # the tapers' band no wider than the filter's
    n_bins = max(1, int(round(width / (2 * half_bw))))
    freq = 1 / hi + (np.arange(n_bins) + 0.5) * width / n_bins

    # Where the power is, for the correlation's search range: on a finer
    # grid than the bins, which may be as few as one.
    n_fine = max(64, 8 * n_bins)
    fine = 1 / hi + (np.arange(n_fine) + 0.5) * width / n_fine
    fine_bin = np.minimum((np.arange(n_fine) * n_bins) // n_fine, n_bins - 1)
    s11, s22, _ = _spectra(parts, step, fine, half_bw, 0)
    power = np.sqrt(s11.sum(axis=0) * s22.sum(axis=0))
    mean_f = float(power @ fine / power.sum()) if power.sum() > 0 else float(fine.mean())
    peak, edge = _correlation_peak(parts, step, max(1, int(np.ceil(0.5 / mean_f / step))))
    # Align band 2 on band 1 and fit what is left; twice more if needed,
    # with what was left added to the shift. A fit of a remainder is off
    # by a fraction of it (a bin's phase is taken at the bin's centre, the
    # power may sit to one side), so the remainder is made small.
    shift = float(peak)
    for _ in range(3):
        t11, t22, t12 = _spectra(parts, step, freq, half_bw, shift)
        n_avg = t11.shape[0]
        s11, s22, s12 = t11.sum(axis=0), t22.sum(axis=0), t12.sum(axis=0)
        coh, var, resid, used, delta, formal, chi2 = _fit(s11, s22, s12, n_avg, freq, min_coherence)
        if not np.isfinite(delta) or abs(delta) < 0.01 * step:
            break
        shift += delta / step
        delta = 0.0
    phase_f = resid + 2 * np.pi * freq * shift * step
    band_coh = float(np.abs(s12.sum()) ** 2 / (s11.sum() * s22.sum())) if s11.sum() > 0 and s22.sum() > 0 else 0.0
    tau = sigma = phase = sigma_phase = period = jack = np.nan
    if used.any():
        tau = shift * step + delta
        # Jackknife over the tapers: the fit again with each one left out.
        left = np.array([_fit(s11 - t11[i], s22 - t22[i], s12 - t12[i], n_avg - 1, freq, min_coherence)[4]
                         for i in range(n_avg)] if n_avg > 3 else [])
        left = left[np.isfinite(left)]
        if left.size > 3:
            jack = float(np.sqrt((left.size - 1) / left.size * np.sum((left - left.mean()) ** 2)))
        sigma = float(np.nanmax([formal, jack]))
        cross = np.abs(_spectra(parts, step, fine, half_bw, shift)[2].sum(axis=0)) * used[fine_bin]
        centre = float(cross @ fine / cross.sum()) if cross.sum() > 0 else float(freq[used].mean())
        phase, sigma_phase, period = 2 * np.pi * centre * tau, 2 * np.pi * centre * sigma, 1 / centre
    ambiguous = bool(edge or (np.isfinite(phase) and abs(phase) > np.pi - margin_rad))
    return BandLag(
        float(tau), float(sigma), float(phase), float(sigma_phase), float(period), band_coh, ambiguous,
        float(peak * step), float(chi2), int(n_avg), float(formal), float(jack), freq, phase_f, np.sqrt(var), coh, used,
        float(min(t[0] for t, _ in parts)), float(max(t[-1] for t, _ in parts)),
        float(sum(x.shape[0] for _, x in parts) * step), None if rf_hz is None else (float(rf_hz[0]), float(rf_hz[1])))


def _check(phases, time_bandwidth, min_coherence, margin_rad, rf_hz):
    phases = np.asarray(phases, dtype=np.float64)
    if phases.ndim != 2 or phases.shape[1] != 2:
        raise ValueError("phases must be (n_samples, 2): the lower band, then the upper")
    if not time_bandwidth >= 1 or not 0 <= min_coherence < 1 or not 0 <= margin_rad < np.pi:
        raise ValueError("bad time_bandwidth, min_coherence or margin_rad")
    if rf_hz is not None and (len(rf_hz) != 2 or not 0 < rf_hz[0] < rf_hz[1]):
        raise ValueError("rf_hz must be the lower band's frequency, then the upper's")
    return phases


def band_lag(
    phases: np.ndarray,
    dt_s: float,
    band_s: tuple[float, float] = (600.0, 5400.0),
    *,
    segments: np.ndarray | None = None,
    resample_s: float = 10.0,
    trim_s: float | None = None,
    order: int = 4,
    time_bandwidth: float = 8.0,
    min_coherence: float = 0.5,
    margin_rad: float = 0.5,
    rf_hz: tuple[float, float] | None = None,
) -> BandLag:
    """Lag of the upper band's phase record behind the lower band's.

    phases:         unwrapped phase, rad, (n_samples, 2): the lower band,
                    then the upper; NaN where missing.
    dt_s:           sample spacing of ``phases``.
    band_s:         shortest and longest period kept, s (default 10 to
                    90 min; use the velocity's band for the same TID).
    segments:       segment of each phase, (n_samples, 2), as from
                    ``series.align``; the record is also cut where either
                    changes.
    resample_s, trim_s, order:
                    as in ``series.band_passed``.
    time_bandwidth: the tapers' NW on the longest piece; 2 NW - 1 tapers
                    there. Larger averages more and resolves less in
                    frequency. Cut down where 2W would exceed the band.
    min_coherence:  bins below this magnitude-squared coherence are left
                    out of the fit.
    margin_rad:     ``ambiguous`` is set when the phase lag is within this
                    of pi.
    rf_hz:          the two bands' frequencies, kept in the result.

    All pieces go into one estimate; ``band_lag_windows`` gives one per
    stretch of time.
    """
    phases = _check(phases, time_bandwidth, min_coherence, margin_rad, rf_hz)
    step, parts = band_passed(phases, dt_s, band_s, segments=segments, resample_s=resample_s, trim_s=trim_s,
                              order=order)
    if not parts:
        raise ValueError("no continuous piece is long enough for the band (about 3 longest periods)")
    return _estimate(parts, step, band_s, time_bandwidth, min_coherence, margin_rad, rf_hz)


def band_lag_windows(
    phases: np.ndarray,
    dt_s: float,
    window_s: float,
    hop_s: float | None = None,
    band_s: tuple[float, float] = (600.0, 5400.0),
    *,
    min_fraction: float = 0.5,
    time_bandwidth: float = 2.0,
    **options,
) -> list[BandLag]:
    """``band_lag`` in windows of ``window_s`` every ``hop_s`` (default
    half a window), for a lag that changes through a wave packet.

    The record is filtered once, as in ``band_lag``; each window then takes
    the filtered samples inside it. Windows are laid from the first
    filtered sample. A window with less than ``min_fraction`` of its length
    in filtered samples is left out, as are stretches inside a window
    shorter than two of the band's shortest periods. ``time_bandwidth``
    defaults lower than ``band_lag``'s, a window being short; the other
    options are ``band_lag``'s.
    """
    estimate = {k: options.pop(k) for k in ("min_coherence", "margin_rad", "rf_hz") if k in options}
    estimate = {"min_coherence": 0.5, "margin_rad": 0.5, "rf_hz": None, **estimate}
    phases = _check(phases, time_bandwidth, estimate["min_coherence"], estimate["margin_rad"], estimate["rf_hz"])
    hop_s = window_s / 2 if hop_s is None else hop_s
    if not window_s >= 2 * band_s[0] or not hop_s > 0 or not 0 < min_fraction <= 1:
        raise ValueError("bad window, hop or min_fraction")
    step, parts = band_passed(phases, dt_s, band_s, **options)
    if not parts:
        raise ValueError("no continuous piece is long enough for the band (about 3 longest periods)")
    first, last = min(t[0] for t, _ in parts), max(t[-1] for t, _ in parts)
    out = []
    for start in np.arange(first, last - window_s + step + 1e-9, hop_s):
        inside = []
        for t, x in parts:
            rows = (t >= start) & (t < start + window_s)
            if rows.sum() * step >= 2 * band_s[0]:
                inside.append((t[rows], x[rows]))
        if sum(x.shape[0] for _, x in inside) * step >= min_fraction * window_s:
            out.append(_estimate(inside, step, band_s, time_bandwidth, **estimate))
    return out
