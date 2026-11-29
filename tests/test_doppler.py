"""Tests for Doppler spectra and line finding."""

import numpy as np
import pytest

from wwvdsp.dsp import CoherentIntegrator, DopplerAnalyzer, DopplerSpectra, Phasors

T = 1.024


def make(n, lines, n0=1e-6, rng=None, offsets=(0.0,)):
    """Phasors holding the given (freq_hz, amplitude) lines on every tone,
    as if from an integrator with no block response."""
    t = (np.arange(n) + 0.5) * T
    z = sum(a * np.exp(2j * np.pi * f * t) for f, a in lines) * np.ones(n)
    z = np.repeat(z[:, None], len(offsets), axis=1)
    if rng is not None:
        s = np.sqrt(n0 / T / 2)
        z = z + s * (rng.standard_normal(z.shape) + 1j * rng.standard_normal(z.shape))
    return Phasors(t, z, np.full(z.shape, n0), 1 / T, np.array(offsets, float), T)


def analyse(ph, **kw):
    a = DopplerAnalyzer(**kw)
    return DopplerSpectra.concatenate([a.process(ph), a.flush()])


def test_two_modes_through_the_integrator():
    # Two modes, the weaker one near the edge of the span where the block
    # response takes 2.5 dB off it; 40 dB-Hz for the strong one.
    fs, seconds = 1000.0, 600
    rng = np.random.default_rng(0)
    t = np.arange(int(seconds * fs)) / fs
    modes = [(0.100, 1.0), (-0.400, 0.4)]
    x = sum(a * np.exp(2j * np.pi * f * t + 1j * f) for f, a in modes)
    x = x + np.sqrt(1e-4 * fs / 2) * (rng.standard_normal(t.size) + 1j * rng.standard_normal(t.size))
    ph = CoherentIntegrator(fs, [0.0], block_seconds=T).process(x)

    d = analyse(ph, frame_blocks=64)
    assert d.n_frames == (ph.n_blocks - 64) // 32 + 1
    assert (d.n_lines[:, 0] == 2).all()
    f = d.line_freq_hz[:, 0, :2]
    p = d.line_power[:, 0, :2]
    assert np.abs(f[:, 0] - 0.100).max() < 1e-3
    assert np.abs(f[:, 1] + 0.400).max() < 2e-3
    assert np.median(10 * np.log10(p[:, 0])) == pytest.approx(0, abs=0.3)
    assert np.median(10 * np.log10(p[:, 1] / 0.16)) == pytest.approx(0, abs=0.3)
    # Discrete modes: nearly all the power is in the two lines.
    assert np.nansum(d.line_fraction[:, 0], axis=1).min() > 0.95


def test_spread_continuum_is_not_mistaken_for_lines():
    # Scattered propagation: a random walk in phase spreads the carrier over
    # a band. The picker still finds bumps, but each holds little power.
    rng = np.random.default_rng(6)
    n = 64 * 20
    walk = np.cumsum(rng.standard_normal(n)) * 1.0
    ph = make(n, [(0.0, 1.0)])
    ph = ph.replace(phasor=ph.phasor * np.exp(1j * walk)[:, None])
    d = analyse(ph, hop_blocks=64, block_window=None)
    assert np.median(d.line_fraction[:, 0, 0]) < 0.5
    assert np.median(d.spread_hz[:, 0]) > 0.05

    line = analyse(make(n, [(0.0, 1.0)], n0=1e-6, rng=rng), hop_blocks=64, block_window=None)
    assert np.allclose(line.line_fraction[:, 0, 0], 1, atol=0.02)
    assert np.median(line.spread_hz[:, 0]) * 64 * T == pytest.approx(0.58, abs=0.1)


def test_sidelobes_are_not_lines():
    rng = np.random.default_rng(1)
    d = analyse(make(640, [(0.037, 1.0)], n0=1e-7, rng=rng), block_window=None)
    assert (d.n_lines[:, 0] == 1).all()
    d = analyse(make(640, [(0.037, 1.0)], n0=1e-7, rng=rng), block_window=None,
                window="rect")
    assert (d.n_lines[:, 0] == 1).all()


def test_close_modes_resolved_or_merged():
    res = 1 / (64 * T)
    rng = np.random.default_rng(2)
    wide = make(640, [(0.0, 1.0), (4 * res, 0.7)], n0=1e-6, rng=rng)
    assert (analyse(wide, block_window=None).n_lines[:, 0] == 2).all()
    narrow = make(640, [(0.0, 1.0), (0.5 * res, 0.7)], n0=1e-6, rng=rng)
    assert (analyse(narrow, block_window=None).n_lines[:, 0] == 1).all()


def test_noise_floor_matches_noise():
    rng = np.random.default_rng(3)
    n0 = 1e-3
    d = analyse(make(64 * 200, [], n0=n0, rng=rng), hop_blocks=64)
    ratio = d.power / d.noise_power
    assert np.mean(ratio) == pytest.approx(1, rel=0.03)
    # With nothing but noise, a 10 dB threshold rarely triggers.
    assert d.n_lines.mean() < 0.1


def test_streaming_matches_one_shot():
    rng = np.random.default_rng(4)
    ph = make(500, [(0.05, 1.0), (-0.2, 0.3)], n0=1e-4, rng=rng, offsets=(0.0, 4882.8125))
    whole = analyse(ph, frame_blocks=40, hop_blocks=7)
    a = DopplerAnalyzer(frame_blocks=40, hop_blocks=7)
    parts, pos = [], 0
    for size in (0, 3, 39, 1, 120, 0, 200, 137):
        parts.append(a.process(ph.blocks(slice(pos, pos + size))))
        pos += size
    parts.append(a.flush())
    stream = DopplerSpectra.concatenate(parts)
    assert pos == 500 and stream.n_frames == whole.n_frames == (500 - 40) // 7 + 1
    assert np.allclose(stream.power, whole.power, rtol=1e-12, atol=0)
    assert np.allclose(stream.time_s, whole.time_s)
    assert np.allclose(stream.line_freq_hz, whole.line_freq_hz, equal_nan=True)


def test_invalid_blocks():
    rng = np.random.default_rng(5)
    ph = make(64 * 3, [(0.1, 1.0)], n0=1e-5, rng=rng)
    z, valid = ph.phasor.copy(), ph.valid.copy()
    valid[10:14] = False          # frame 0: a few gaps, still analysed
    valid[64 + 5:64 + 30] = False  # frame 1: too few blocks left
    z[~valid] = np.nan
    d = analyse(ph.replace(phasor=z, valid=valid), hop_blocks=64, block_window=None)
    assert d.coverage[:, 0] == pytest.approx([60 / 64, 39 / 64, 1.0])
    assert abs(d.line_freq_hz[0, 0, 0] - 0.1) < 1e-3
    assert np.isnan(d.power[1]).all() and d.n_lines[1, 0] == 0
    assert d.n_lines[2, 0] == 1


def test_columns_and_search_limit():
    ph = make(128, [(0.3, 1.0), (-0.05, 0.5)], offsets=(0.0, 100.0, 200.0))
    d = analyse(ph, columns=[2], max_doppler_hz=0.2, block_window=None)
    assert d.power.shape[2] == 1 and d.offsets_hz.tolist() == [200.0]
    assert np.allclose(d.line_freq_hz[:, 0, 0], -0.05, atol=1e-3)
    assert d.n_lines[:, 0].tolist() == [1] * d.n_frames


def test_bad_arguments():
    for kw in (dict(frame_blocks=2), dict(hop_blocks=0), dict(window="kaiser"),
               dict(pad=0), dict(min_coverage=0), dict(block_window="blackman")):
        with pytest.raises(ValueError):
            DopplerAnalyzer(**kw)
    with pytest.raises(ValueError):
        DopplerAnalyzer(columns=[3]).process(make(10, []))
    with pytest.raises(RuntimeError):
        DopplerAnalyzer().flush()
