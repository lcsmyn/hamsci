"""Tests for frequency from the slope of phase (the PhaseSlope stage)."""

import numpy as np
import pytest

from types import SimpleNamespace

from wwvdsp.dsp import CoherentIntegrator, PhaseSlope, Phasors, Pipeline, run
from wwvdsp.dsp import frequency as F

T = 1.024


def make(n, freq=0.0123, amp=1.0, n0=1.0 / 7943, rng=None, offsets=(0.0,), phase0=0.3):
    """Phasors of a steady line; ``n0`` may be per block. Default 39 dB-Hz."""
    t = (np.arange(n) + 0.5) * T
    z = amp * np.exp(1j * (2 * np.pi * freq * t + phase0))
    z = np.repeat(z[:, None], len(offsets), axis=1)
    n0 = np.broadcast_to(np.asarray(n0, float).reshape(-1, 1), z.shape).copy()
    if rng is not None:
        s = np.sqrt(n0 / T / 2)
        z = z + s * (rng.standard_normal(z.shape) + 1j * rng.standard_normal(z.shape))
    return Phasors(t, z, n0, 1 / T, np.array(offsets, float), T)


def measure(ph, **kw):
    """Per-window results, read back from the stage's output."""
    out = run(PhaseSlope(**kw), ph)
    w = F.windows(out)
    return SimpleNamespace(n_windows=w["time_s"].size, out=out, **w)


def theory(sigma_phi, n):
    return sigma_phi / (2 * np.pi * T) * np.sqrt(12 / (n * (n**2 - 1)))


def test_precision_matches_the_report():
    # 39 dB-Hz: 7.9 mrad per block; 5 blocks give about 0.4 mHz.
    rng = np.random.default_rng(0)
    ph = make(5 * 4000, rng=rng)
    r = measure(ph, window_s=5 * T)
    sigma_phi = np.sqrt(1 / 7943 / T / 2)
    assert r.n_windows == 4000 and r.valid.all()
    expected = theory(sigma_phi, 5)
    assert expected == pytest.approx(0.39e-3, rel=0.05)
    assert np.median(r.sigma_hz) == pytest.approx(expected, rel=0.02)
    assert np.std(r.freq_hz) == pytest.approx(expected, rel=0.05)
    assert np.mean(r.freq_hz) == pytest.approx(0.0123, abs=3 * expected / np.sqrt(4000))
    assert np.mean(r.chi2) == pytest.approx(1, rel=0.05)


def test_window_length_scales_as_n_to_the_three_halves():
    rng = np.random.default_rng(1)
    ph = make(10 * 2000, rng=rng)
    r = measure(ph, window_s=10 * T)
    assert np.std(r.freq_hz) == pytest.approx(theory(np.sqrt(1 / 7943 / T / 2), 10), rel=0.06)


def test_inverse_variance_weighting_helps_when_noise_varies():
    # Every other block is 20 dB noisier: weighting nearly ignores them.
    rng = np.random.default_rng(2)
    n0 = np.where(np.arange(10 * 3000) % 2, 100 / 7943, 1 / 7943)
    ph = make(n0.size, n0=n0, rng=rng)
    w = measure(ph, window_s=10 * T, reject_sigma=None)
    u = measure(ph, window_s=10 * T, reject_sigma=None, weighting=False)
    assert np.std(w.freq_hz) < 0.3 * np.std(u.freq_hz)
    assert np.std(w.freq_hz) == pytest.approx(np.median(w.sigma_hz), rel=0.06)
    assert np.std(u.freq_hz) == pytest.approx(np.median(u.sigma_hz), rel=0.06)


def test_outliers_rejected():
    # A glitch in one block of every fifth window (one block in 25).
    rng = np.random.default_rng(3)
    ph = make(5 * 1000, rng=rng)
    for pos, slope_biased in ((2, False), (0, True)):
        z = ph.phasor.copy()
        z[pos::25] *= np.exp(0.5j)
        glitched = ph.replace(phasor=z)
        kept = measure(glitched, window_s=5 * T)
        plain = measure(glitched, window_s=5 * T, reject_sigma=None)
        hit = np.zeros(kept.n_windows, dtype=bool)
        hit[::5] = True
        assert (kept.n_rejected[hit, 0] >= 1).all() and kept.n_rejected[hit, 0].mean() < 1.05
        assert kept.n_rejected[~hit, 0].mean() < 0.05  # few false rejections
        # Mid-window the glitch shifts the phase; at the edge, the slope.
        if slope_biased:
            assert np.abs(plain.freq_hz[hit, 0] - 0.0123).min() > 1e-2
            assert np.abs(kept.freq_hz[hit, 0] - 0.0123).max() < 5 * np.median(kept.sigma_hz)
        else:
            err = np.angle(np.exp(1j * (plain.phase[hit, 0] - kept.phase[hit, 0])))
            assert np.abs(err).min() > 0.05


def test_scatter_above_sigma_does_not_reject_everything():
    # Multipath-like phase wobble 20x the thermal noise: no rejection
    # spree, and chi2 reports the excess.
    rng = np.random.default_rng(4)
    ph = make(5 * 400, rng=rng)
    wobble = 20 * np.sqrt(1 / 7943 / T / 2) * rng.standard_normal(ph.n_blocks)
    r = measure(ph.replace(phasor=ph.phasor * np.exp(1j * wobble)[:, None]), window_s=5 * T)
    assert r.valid.mean() > 0.95
    assert r.n_rejected.mean() < 0.3
    assert np.median(r.chi2) > 100
    assert np.std(r.freq_hz[r.valid]) == pytest.approx(np.median(r.sigma_hz_scaled[r.valid]), rel=0.3)


def test_large_doppler_unwraps():
    # 0.45 Hz is 0.46 cycles per block: raw phase steps are nearly pi.
    rng = np.random.default_rng(5)
    r = measure(make(5 * 200, freq=0.45, rng=rng), window_s=5 * T)
    assert np.abs(r.freq_hz - 0.45).max() < 5e-3


def test_end_to_end_with_integrator():
    fs, seconds = 1000.0, 100
    rng = np.random.default_rng(6)
    t = np.arange(int(seconds * fs)) / fs
    x = np.exp(2j * np.pi * 0.0377 * t) + np.sqrt(1e-4 * fs / 2) * (
        rng.standard_normal(t.size) + 1j * rng.standard_normal(t.size))
    ph = CoherentIntegrator(fs, [0.0], block_seconds=T).process(x)
    r = measure(ph, window_s=5 * T)
    assert r.valid.all()
    assert np.abs(r.freq_hz - 0.0377).max() < 5 * np.median(r.sigma_hz)


def test_invalid_and_weak_blocks_and_gaps():
    rng = np.random.default_rng(7)
    ph = make(30, rng=rng)
    valid = ph.valid.copy()
    valid[1] = False            # window 0: one gap, still fitted
    valid[5:8] = False          # window 1: too few left
    n0 = ph.noise_density.copy()
    n0[12] = 1e3                # window 2: one block below min_cn0
    z = ph.phasor.copy()
    z[~valid] = np.nan
    r = measure(ph.replace(phasor=z, valid=valid, noise_density=n0), window_s=5 * T)
    assert r.n_windows == 6
    assert r.valid[:, 0].tolist() == [True, False, True, True, True, True]
    assert r.n_used[[0, 2], 0].tolist() == [4, 4]
    assert np.isnan(r.freq_hz[1, 0])


def test_phasors_pass_through_with_estimates_per_block():
    rng = np.random.default_rng(9)
    ph = make(23, rng=rng, offsets=(0.0, 4882.8125))
    out = run(PhaseSlope(window_s=5 * T, columns=[1]), ph)
    assert np.array_equal(out.phasor, ph.phasor) and np.array_equal(out.valid, ph.valid)
    assert np.array_equal(out.time_s, ph.time_s)
    # Four whole windows; the last three blocks have none.
    assert out.info[F.WINDOW].tolist() == [0] * 5 + [1] * 5 + [2] * 5 + [3] * 5 + [-1] * 3
    assert np.flatnonzero(out.info[F.CENTRE]).tolist() == [2, 7, 12, 17]
    assert out.info[F.TIME][7] == pytest.approx(ph.time_s[7])
    # Every block of a window carries its values; column 0 not measured.
    f = out.info[F.FREQ]
    assert (f[5:10, 1] == f[7, 1]).all() and np.isnan(f[:, 0]).all() and np.isnan(f[20:, 1]).all()
    assert (out.info[F.VALID][:20, 1]).all() and not out.info[F.VALID][:, 0].any()


def test_overlapping_windows_take_the_nearest_centre():
    ph = make(12, rng=np.random.default_rng(10))
    out = run(PhaseSlope(window_s=5 * T, hop_s=2 * T, reject_sigma=None), ph)
    # Windows start at 0, 2, 4, 6 (centres 2, 4, 6, 8; the last covers 6 to
    # 10). A tie goes to the later window; block 11 is in none.
    assert out.info[F.WINDOW].tolist() == [0, 0, 0, 1, 1, 2, 2, 3, 3, 3, 3, -1]
    assert np.flatnonzero(out.info[F.CENTRE]).tolist() == [2, 4, 6, 8]


def test_a_stage_in_a_pipeline_with_the_kalman_filter():
    from wwvdsp.dsp import KalmanDoppler
    from wwvdsp.dsp import kalman as K
    ph = make(5 * 200, rng=np.random.default_rng(11))
    out = run(Pipeline([PhaseSlope(window_s=5 * T), KalmanDoppler()]), ph)
    assert F.FREQ in out.info and K.FREQ in out.info
    w = F.windows(out)
    k = out.info[K.FREQ][out.info[F.CENTRE]]
    assert np.abs(w["freq_hz"][50:] - k[50:]).max() < 5 * np.median(w["sigma_hz"])


def test_streaming_matches_one_shot():
    rng = np.random.default_rng(8)
    ph = make(203, rng=rng, offsets=(0.0, 4882.8125))
    whole = run(PhaseSlope(window_s=5 * T, hop_s=2 * T, context_s=10 * T), ph)
    m = PhaseSlope(window_s=5 * T, hop_s=2 * T, context_s=10 * T)
    parts, pos = [], 0
    for size in (0, 1, 4, 50, 0, 100, 48):
        parts.append(m.process(ph.blocks(slice(pos, pos + size))))
        pos += size
    parts.append(m.flush())
    s = Phasors.concatenate(parts)
    assert pos == 203 and s.n_blocks == 203
    assert np.array_equal(s.time_s, ph.time_s) and np.array_equal(s.phasor, ph.phasor)
    for key in (F.FREQ, F.SIGMA_FREQ, F.CHI2, F.N_USED, F.WINDOW, F.CENTRE):
        assert np.array_equal(s.info[key], whole.info[key], equal_nan=True), key
    assert F.windows(s)["time_s"].size == (203 - 5) // 2 + 1
    # Blocks come out late by the context, not more.
    m2 = PhaseSlope(window_s=5 * T, context_s=10 * T)
    assert m2.process(ph.blocks(slice(0, 30))).n_blocks == 15


def test_bad_arguments():
    for kw in (dict(window_s=0), dict(hop_s=-1), dict(reject_sigma=0), dict(min_fraction=0)):
        with pytest.raises(ValueError):
            PhaseSlope(**kw)
    with pytest.raises(ValueError):
        PhaseSlope(window_s=2 * T).process(make(10))
    with pytest.raises(ValueError):
        PhaseSlope(columns=[2]).process(make(10))
    with pytest.raises(RuntimeError):
        PhaseSlope().flush()
