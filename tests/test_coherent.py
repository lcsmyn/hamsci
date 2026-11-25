"""Tests for coherent integration."""

import numpy as np
import pytest

from wwvdsp.dsp import CoherentIntegrator, Phasors, baseband_offset, integrate

FS = 12000.0
PILOT = 10e6 / 2048  # 4882.8125 Hz


def tone(freq, seconds, amp=1.0, phase=0.0, fs=FS, start=0):
    t = (start + np.arange(int(seconds * fs))) / fs
    return amp * np.exp(1j * (2 * np.pi * freq * t + phase))


def noise(n, density, rng, fs=FS):
    """Complex white noise with total power ``density`` per Hz."""
    s = np.sqrt(density * fs / 2)
    return s * (rng.standard_normal(n) + 1j * rng.standard_normal(n))


def test_baseband_offset():
    assert baseband_offset(10e6 + 5, 10e6) == 5
    assert baseband_offset(10e6 + 5, 10e6, sign=-1) == -5


def test_exact_tone_gives_constant_phasor():
    r = integrate(tone(PILOT, 20, amp=0.3, phase=0.7), FS, [PILOT])
    assert r.phasor.shape == (20, 1)
    assert np.allclose(r.amplitude, 0.3, rtol=1e-9)
    assert np.allclose(r.phase, 0.7, atol=1e-9)
    assert np.allclose(r.time_s, np.arange(20) + 0.5 - 0.5 / FS)


def test_frequency_error_is_phase_slope():
    delta = 0.0123  # Hz
    r = integrate(tone(-1500 + delta, 30, phase=-1.0), FS, [-1500])
    phase = np.unwrap(r.phase[:, 0])
    slope, intercept = np.polyfit(r.time_s, phase, 1)
    assert slope / (2 * np.pi) == pytest.approx(delta, rel=1e-9)
    assert intercept == pytest.approx(-1.0, abs=1e-9)  # phase referred to t = 0
    assert np.allclose(r.amplitude, np.sinc(delta), rtol=1e-9)


def test_several_tones_are_separated():
    x = tone(0.0, 6, 1.0, 0.1) + tone(PILOT, 6, 0.5, 0.2) + tone(-PILOT, 6, 0.25, 0.3)
    # 1.024 s holds a whole number of pilot cycles, so the tones do not leak.
    r = integrate(x, FS, [0.0, PILOT, -PILOT], block_seconds=1.024)
    assert np.allclose(r.amplitude, [1.0, 0.5, 0.25], rtol=1e-9)
    assert np.allclose(r.phase, [0.1, 0.2, 0.3], atol=1e-9)
    # 1 s does not: leakage is about 1/(pi * 4883) of the other tone.
    r = integrate(x, FS, [0.0, PILOT, -PILOT])
    err = np.abs(r.amplitude - [1.0, 0.5, 0.25])
    assert 1e-6 < err.max() < 2e-4


def test_streaming_matches_one_shot():
    rng = np.random.default_rng(0)
    x = tone(PILOT + 0.2, 10) + noise(int(10 * FS), 1e-4, rng)
    whole = integrate(x, FS, [PILOT, 0.0])
    integ = CoherentIntegrator(FS, [PILOT, 0.0])
    parts, pos = [], 0
    for size in (1, 7000, 12000, 30001, 5, 100000):
        parts.append(integ.process(x[pos:pos + size]))
        pos += size
    stream = Phasors.concatenate(parts)
    assert stream.phasor.shape == whole.phasor.shape
    assert np.allclose(stream.phasor, whole.phasor, rtol=0, atol=1e-12)
    assert np.allclose(stream.noise_density, whole.noise_density)
    assert np.allclose(stream.time_s, whole.time_s)


def test_phase_reference_stays_exact_over_long_runs():
    # A block far into a run must give the same phase as the first block.
    integ = CoherentIntegrator(FS, [PILOT + 0.123456789])
    integ._blocks_done = 10**9  # about 30 years of 1 s blocks
    start = integ._blocks_done * integ.block_len
    f = integ.offsets_hz[0]
    m = np.arange(integ.block_len)
    # Build the tone with exact integer arithmetic for the starting phase.
    from fractions import Fraction
    cycles0 = float((Fraction(float(f)) * start / Fraction(FS)) % 1)
    x = np.exp(2j * np.pi * (cycles0 + f * m / FS) + 0.5j)
    r = integ.process(x)
    assert r.phase[0, 0] == pytest.approx(0.5, abs=1e-9)


def test_noise_density_cn0_and_sigma_phase():
    rng = np.random.default_rng(1)
    seconds, density, amp = 400, 2e-4, 1.0  # C/N0 = 37 dB-Hz
    x = tone(100.0, seconds, amp) + noise(int(seconds * FS), density, rng)
    r = integrate(x, FS, [100.0])
    assert np.mean(r.noise_density) == pytest.approx(density, rel=0.08)
    assert np.mean(r.cn0_dbhz) == pytest.approx(10 * np.log10(amp**2 / density), abs=0.5)
    expected_sigma = 1 / np.sqrt(2 * amp**2 / density * 1.0)
    assert np.std(r.phase) == pytest.approx(expected_sigma, rel=0.1)
    assert np.mean(r.sigma_phase) == pytest.approx(expected_sigma, rel=0.08)


def test_noise_estimate_ignores_off_bin_tone_and_a_stray_line():
    rng = np.random.default_rng(2)
    seconds, density = 100, 1e-6
    x = tone(0.3, seconds) + noise(int(seconds * FS), density, rng)  # strong, 0.3 Hz off
    x += tone(15.0, seconds, amp=0.05)  # a line inside the noise bins
    r = integrate(x, FS, [0.0])
    assert np.mean(r.noise_density) == pytest.approx(density, rel=0.25)


def test_hann_window():
    rng = np.random.default_rng(3)
    seconds, density = 300, 2e-4
    x = tone(0.0, seconds, phase=0.4) + noise(int(seconds * FS), density, rng)
    r = integrate(x, FS, [0.0], window="hann")
    assert r.variance_factor == pytest.approx(1.5, rel=1e-3)  # 1.76 dB worse than rect
    assert np.mean(r.amplitude) == pytest.approx(1.0, rel=0.01)
    assert np.std(r.phase) == pytest.approx(np.mean(r.sigma_phase), rel=0.1)


def test_block_length_and_reset():
    r = integrate(tone(50.0, 3), FS, [50.0], block_seconds=0.5)
    assert r.phasor.shape == (6, 1)
    assert np.allclose(np.diff(r.time_s), 0.5)
    integ = CoherentIntegrator(FS, [50.0])
    assert integ.process(tone(50.0, 0.5)).phasor.shape == (0, 1)
    integ.reset()
    assert integ.process(tone(50.0, 1.0)).phasor.shape == (1, 1)


def test_bad_arguments():
    with pytest.raises(ValueError):
        CoherentIntegrator(FS, [0.0], block_seconds=1.00001)
    with pytest.raises(ValueError):
        CoherentIntegrator(FS, [0.0], window="blackman")
    with pytest.raises(ValueError):
        CoherentIntegrator(FS, [0.0]).process(np.zeros((10, 8)))
