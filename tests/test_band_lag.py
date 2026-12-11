"""Lag between two bands' phase records (plan, Part 2)."""

import numpy as np
import pytest

from wwvdsp.dsp import KalmanDoppler, run
from wwvdsp.tid import BandLag, align, band_lag, band_lag_windows, band_passed
from test_tid_series import T, phasors_of

STEP = 10.0


def lines(rng, n=12, periods=(900.0, 3600.0), amp=20.0):
    """A sum of sinusoids that can be evaluated at any time."""
    return amp * rng.uniform(0.3, 1.0, n), 2 * np.pi / rng.uniform(*periods, n), rng.uniform(0, 2 * np.pi, n)


def at(w, t):
    a, om, ph = w
    return (a * np.cos(np.outer(t, om) + ph)).sum(axis=1)


def two_bands(tau, hours=12.0, seed=0, gain=2.0, dt=T, white=0.1):
    """Band 2 is band 1 delayed by ``tau`` and scaled; each has its own
    offset, a slow trend hundreds of radians high, as real phases do, and
    white measurement noise of ``white`` rad per sample.

    The noise matters to the method: without any, a frequency bin that
    holds none of the lines still shows a coherence of 1 (what is in it is
    leakage and rounding, the same in both bands) and gets a full weight."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(hours * 3600 / dt)) * dt
    w = lines(rng)
    x1 = at(w, t) + 800 * np.sin(2 * np.pi * t / 86400) + 3.0
    x2 = gain * at(w, t - tau) + 1700 * np.sin(2 * np.pi * t / 86400 + 0.2) - 40.0
    return np.column_stack([x1, x2]) + white * rng.standard_normal((t.size, 2))


def gaussian(rng, n, tau=0.0, periods=(300.0, 10800.0), slope=-2.0):
    """Gaussian series with a power-law spectrum, one per delay in ``tau``,
    at ``STEP`` spacing, unit variance."""
    size = 2 * n
    f = np.fft.rfftfreq(size, STEP)
    shape = np.zeros(f.size)
    band = (f >= 1 / periods[1]) & (f <= 1 / periods[0])
    shape[band] = f[band] ** (slope / 2)
    z = shape * (rng.standard_normal(f.size) + 1j * rng.standard_normal(f.size))
    scale = 1 / np.fft.irfft(z, size).std()
    return [np.fft.irfft(z * np.exp(-2j * np.pi * f * d), size)[size // 4:size // 4 + n] * scale
            for d in np.atleast_1d(tau)]


def noisy(tau, hours, seed, noise):
    """A common Gaussian signal, delayed in band 2, plus independent
    in-band noise of ``noise`` times its amplitude in each band."""
    rng = np.random.default_rng(seed)
    n = int(hours * 3600 / STEP)
    s1, s2 = gaussian(rng, n, [0.0, tau])
    return np.column_stack([10 * (s1 + noise * gaussian(rng, n)[0]), 20 * (s2 + noise * gaussian(rng, n)[0])])


# -- the definition ---------------------------------------------------------------


@pytest.mark.parametrize("tau", [0.0, 37.0, 240.0, -300.0, 601.3])
def test_a_known_lag_is_recovered(tau):
    r = band_lag(two_bands(tau), T, rf_hz=(5e6, 10e6))
    assert isinstance(r, BandLag)
    assert r.tau_s == pytest.approx(tau, abs=0.3)
    assert r.tau_xcorr_s == pytest.approx(tau, abs=3.0)
    assert r.coherence > 0.999 and not r.ambiguous and r.used.any()
    assert r.phase_rad == pytest.approx(2 * np.pi * r.tau_s / r.period_s, abs=1e-9)
    assert 900 < r.period_s < 3600
    np.testing.assert_allclose(r.phase_f_rad[r.used], 2 * np.pi * r.freq_hz[r.used] * tau, atol=0.02)
    assert r.rf_hz == (5e6, 10e6)
    # Trimmed by the longest period at each end.
    assert r.start_s == pytest.approx(5400, abs=15) and r.end_s == pytest.approx(12 * 3600 - 5400, abs=30)
    assert r.duration_s == pytest.approx(9 * 3600, abs=30)


def test_the_sign_is_that_of_the_definition():
    """x_2(t) = a x_1(t - tau): band 2 behind band 1 is positive, and the
    bands the other way round give the opposite."""
    x = two_bands(180.0)
    assert band_lag(x, T).tau_s == pytest.approx(180.0, abs=0.3)
    assert band_lag(x[:, ::-1], T).tau_s == pytest.approx(-180.0, abs=0.3)
    # The gain between the bands does not matter.
    assert band_lag(two_bands(180.0, gain=0.3), T).tau_s == pytest.approx(180.0, abs=0.3)


def test_no_bias_and_the_sigma_matches_the_scatter():
    for hours, noise in ((12.0, 0.3), (24.0, 0.1)):
        results = [band_lag(noisy(200.0, hours, seed, noise), STEP) for seed in range(40)]
        err = np.array([r.tau_s - 200.0 for r in results])
        sigma = np.array([r.sigma_tau_s for r in results])
        assert np.isfinite(err).all()
        assert abs(err.mean()) < 3 * err.std() / np.sqrt(err.size)
        assert 0.75 < np.sqrt(np.mean((err / sigma) ** 2)) < 1.35
        assert all(r.sigma_tau_s >= r.sigma_formal_s for r in results)
        assert np.mean([r.chi2 for r in results]) < 2.5
        assert not any(r.ambiguous for r in results)
        # Better than the correlation peak alone on a red spectrum.
        assert err.std() < np.std([r.tau_xcorr_s - 200.0 for r in results])


def test_longer_records_and_less_noise_give_a_smaller_sigma():
    def sigma(hours, noise):
        return np.mean([band_lag(noisy(200.0, hours, seed, noise), STEP).sigma_tau_s for seed in range(8)])
    assert sigma(24.0, 0.3) < 0.8 * sigma(12.0, 0.3)
    assert sigma(12.0, 0.1) < 0.5 * sigma(12.0, 0.3)


def test_unrelated_records_give_no_lag():
    rng = np.random.default_rng(3)
    n = int(12 * 3600 / STEP)
    r = band_lag(np.column_stack([gaussian(rng, n)[0], gaussian(rng, n)[0]]), STEP)
    assert r.coherence < 0.3
    assert np.isnan(r.tau_s) and np.isnan(r.sigma_tau_s) and not r.used.any()
    assert np.isfinite(r.tau_xcorr_s) and r.freq_hz.size == r.coherence_f.size


# -- half a period ----------------------------------------------------------------


def test_a_lag_near_half_a_period_is_flagged_and_one_beyond_it_reads_a_period_less():
    t = np.arange(int(12 * 3600 / STEP)) * STEP
    period = 1800.0

    noise = 0.05 * np.random.default_rng(0).standard_normal((t.size, 2))

    def lag(tau, **kw):
        x = np.column_stack([np.cos(2 * np.pi * t / period), np.cos(2 * np.pi * (t - tau) / period)])
        return band_lag(x + noise, STEP, **kw)

    r = lag(0.2 * period)
    assert r.tau_s == pytest.approx(0.2 * period, abs=1.0) and not r.ambiguous
    assert r.phase_rad == pytest.approx(0.4 * np.pi, abs=0.01) and r.period_s == pytest.approx(period, rel=0.02)
    near = lag(0.46 * period)
    assert near.ambiguous and abs(near.tau_s) == pytest.approx(0.46 * period, abs=2.0)
    # Not seen: the lag a period less is taken, and it is far enough from pi not to be flagged.
    beyond = lag(0.65 * period)
    assert beyond.tau_s == pytest.approx(-0.35 * period, abs=1.0) and not beyond.ambiguous
    # The margin is an argument.
    assert lag(0.2 * period, margin_rad=2.0).ambiguous


# -- gaps and segments ------------------------------------------------------------


def test_gaps_split_the_record_and_all_pieces_go_into_one_lag():
    x = two_bands(240.0, hours=24.0)
    n = x.shape[0]
    gap = slice(n // 2, n // 2 + 600)                        # 10 min missing in one band
    x[gap, 1] = np.nan
    r = band_lag(x, T)
    assert r.tau_s == pytest.approx(240.0, abs=0.5)
    assert r.duration_s == pytest.approx(24 * 3600 - 600 * T - 4 * 5400, abs=60)
    assert r.start_s == pytest.approx(5400, abs=15) and r.end_s == pytest.approx(24 * 3600 - 5400, abs=30)


def test_a_segment_change_cuts_the_record():
    """After a gap the tracker could not bridge, a band's phase is off by
    whole cycles. With the segments given the two sides are filtered apart."""
    x = two_bands(240.0, hours=24.0)
    n = x.shape[0]
    x[n // 2:, 1] += 2 * np.pi * 7
    segments = np.zeros(x.shape, dtype=int)
    segments[n // 2:, 1] = 1
    assert band_lag(x, T, segments=segments).tau_s == pytest.approx(240.0, abs=0.5)
    step, parts = band_passed(x, T, segments=segments)
    assert len(parts) == 2 and step == pytest.approx(10 * T)
    assert all(p.shape[1] == 2 and t.size == p.shape[0] for t, p in parts)
    # Left joined, the step of 44 rad goes through the band-pass and stays in the record.
    joined = band_passed(x, T)[1]
    clean = band_passed(two_bands(240.0, hours=24.0), T)[1]
    assert len(joined) == 1 and len(clean) == 1
    assert np.abs(joined[0][1][:, 1] - clean[0][1][:, 1]).max() > 5.0
    np.testing.assert_allclose(joined[0][1][:, 0], clean[0][1][:, 0])


def test_pieces_too_short_are_left_out():
    x = two_bands(240.0, hours=12.0)
    x[::4000, 0] = np.nan                                   # no piece longer than 68 min
    with pytest.raises(ValueError):
        band_lag(x, T)
    x = two_bands(240.0, hours=12.0)
    x[int(10 * 3600 / T), 0] = np.nan                       # 10 h, then 2 h: the second is too short
    r = band_lag(x, T)
    assert r.tau_s == pytest.approx(240.0, abs=0.5) and r.end_s < 10 * 3600 - 5400 + 30


# -- from phasors -----------------------------------------------------------------


def test_through_the_kalman_filter_with_the_bands_filtered_differently():
    """The filter's phase state adds no lag of its own, to a fraction of a
    second, even when the two bands' filters differ by a factor of 1000 in
    ``rate_noise`` and by 15 dB in C/N0 (plan, Section 2.2)."""
    tau = 200.0
    n = int(8 * 3600 / T)
    t = (np.arange(n) + 0.5) * T
    w = lines(np.random.default_rng(5))
    p1, p2 = at(w, t), 2 * at(w, t - tau)
    measured = np.column_stack([p1, p2]) + 0.01 * np.random.default_rng(6).standard_normal((n, 2))
    plain = band_lag(measured, T).tau_s
    assert plain == pytest.approx(tau, abs=0.6)
    for rate_noise, cn0 in (((0.25e-10, 1e-10), (45, 45)), ((1e-10, 1e-10), (45, 30)), ((1e-12, 1e-9), (40, 40))):
        lower = run(KalmanDoppler(rate_noise[0]), phasors_of(p1, cn0=cn0[0], seed=1))
        upper = run(KalmanDoppler(rate_noise[1]), phasors_of(p2, cn0=cn0[1], seed=2))
        _, phases, segments = align([lower, upper], 0)
        r = band_lag(phases, T, segments=segments, rf_hz=(5e6, 10e6))
        assert r.tau_s == pytest.approx(plain, abs=0.15)


# -- windows ----------------------------------------------------------------------


def test_windows_follow_a_lag_that_changes():
    t = np.arange(int(24 * 3600 / STEP)) * STEP
    rng = np.random.default_rng(8)
    w = lines(rng, periods=(900.0, 1800.0))
    x = np.column_stack([at(w, t), np.where(t < 12 * 3600, at(w, t - 120.0), at(w, t - 300.0))])
    x += 0.05 * rng.standard_normal(x.shape)
    out = band_lag_windows(x, STEP, 4 * 3600.0, band_s=(600.0, 2400.0))
    assert len(out) >= 8
    for r in out:
        assert r.end_s - r.start_s <= 4 * 3600.0
        if r.end_s < 11.5 * 3600:
            assert r.tau_s == pytest.approx(120.0, abs=3.0)
        if r.start_s > 12.5 * 3600:
            assert r.tau_s == pytest.approx(300.0, abs=3.0)
    starts = [r.start_s for r in out]
    assert np.allclose(np.diff(starts), 2 * 3600.0)
    # A window mostly inside a gap is left out.
    x[int(8 * 3600 / STEP):int(11 * 3600 / STEP), 0] = np.nan
    fewer = band_lag_windows(x, STEP, 4 * 3600.0, band_s=(600.0, 2400.0))
    assert 0 < len(fewer) < len(out)


def test_arguments():
    x = two_bands(100.0, hours=6.0, dt=STEP)
    for bad in (dict(time_bandwidth=0.5), dict(min_coherence=1.0), dict(margin_rad=4.0), dict(rf_hz=(10e6, 5e6)),
                dict(band_s=(5400.0, 600.0)), dict(resample_s=1.0), dict(band_s=(15.0, 600.0))):
        with pytest.raises(ValueError):
            band_lag(x, STEP, **bad)
    with pytest.raises(ValueError):
        band_lag(x[:, :1], STEP)
    with pytest.raises(ValueError):
        band_lag(np.column_stack([x, x[:, 0]]), STEP)
    with pytest.raises(ValueError):
        band_lag_windows(x, STEP, 600.0)                    # shorter than two shortest periods
    with pytest.raises(ValueError):
        band_lag_windows(x, STEP, 7200.0, hop_s=0.0)
    with pytest.raises(ValueError):
        band_passed(x[:, 0], STEP)
