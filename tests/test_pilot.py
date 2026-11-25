"""Tests for pilot referencing."""

import numpy as np
import pytest

from wwvdsp.dsp import CoherentIntegrator, Phasors, PilotReference, run

T = 1.024
PILOT = 10e6 / 2048
OFFSETS = [0.0, PILOT, -PILOT]
PILOT_PHASE = {PILOT: 1.0, -PILOT: -2.0}
ZERO = lambda t: 0 * t


def carrier_truth(t):
    """Phase the sky path gives the carrier: 50 mHz Doppler."""
    return 2 * np.pi * 0.05 * t + 0.3


def make(n, theta, tau=ZERO, offsets=OFFSETS, pilot_amp=10.0, n0=1e-12, rng=None, carriers=(0,)):
    """Phasors as the integrator would give them, with chain phase ``theta``
    and chain delay ``tau`` applied to every tone."""
    t = (np.arange(n) + 0.5) * T
    cols = []
    for i, b in enumerate(offsets):
        chain = theta(t) - 2 * np.pi * b * tau(t)
        if i in carriers:
            cols.append(np.exp(1j * (carrier_truth(t) + chain)))
        else:
            cols.append(pilot_amp * np.exp(1j * (PILOT_PHASE.get(b, 0.5) + chain)))
    z = np.stack(cols, axis=1)
    if rng is not None:
        s = np.sqrt(n0 / T / 2)
        z = z + s * (rng.standard_normal(z.shape) + 1j * rng.standard_normal(z.shape))
    return Phasors(t, z, np.full(z.shape, n0), 1 / T, np.array(offsets, float), T)


def residual(r: Phasors, col=0):
    """Corrected carrier phase minus the truth, with its mean removed."""
    e = np.unwrap(r.phase[:, col] - carrier_truth(r.time_s))
    return e - np.mean(e)


def test_output_has_same_columns_and_pilots_pass_through():
    ph = make(300, lambda t: 0.01 * t)
    r = run(PilotReference([1, 2]), ph)
    assert r.phasor.shape == ph.phasor.shape
    assert np.array_equal(r.offsets_hz, ph.offsets_hz) and r.block_seconds == T
    assert np.array_equal(r.phasor[:, 1:], ph.phasor[:, 1:])
    assert np.allclose(r.info["pilot_correction"][:, 1:], 0)
    assert r.info["pilot_amplitude"].shape == (300, 2)
    assert r.info["pilot_delay_s"].shape == (300,)


def test_ramp_and_delay_removed_exactly():
    # Linear drift in phase and delay is fitted exactly, including at the ends.
    tau = lambda t: 2e-6 * t / 1000
    ph = make(1000, lambda t: 0.05 * t, tau, offsets=[1000.0, PILOT, -PILOT])
    r = run(PilotReference([1, 2]), ph)
    assert r.valid.all()
    assert np.allclose(residual(r), 0, atol=1e-8)
    d = r.info["pilot_delay_s"] - tau(r.time_s)
    assert np.allclose(d - d.mean(), 0, atol=1e-12)
    assert np.allclose(r.info["pilot_amplitude"], 10.0)


def test_slow_drift_removed():
    theta = lambda t: 2 * np.sin(2 * np.pi * t / 5000) + 0.03 * t
    tau = lambda t: 1e-6 * np.sin(2 * np.pi * t / 4000)
    ph = make(3000, theta, tau)
    r = run(PilotReference([1, 2]), ph)
    uncorrected = np.unwrap(ph.phase[:, 0] - carrier_truth(ph.time_s))
    assert np.ptp(uncorrected) > 50
    assert np.abs(residual(r)).max() < 3e-3  # curvature of the drift within 100 s


def test_streaming_matches_one_shot():
    rng = np.random.default_rng(0)
    ph = make(700, lambda t: np.sin(t / 300), n0=1e-3, rng=rng)
    whole = run(PilotReference([1, 2]), ph)
    ref = PilotReference([1, 2])
    parts, pos = [], 0
    for size in (0, 1, 13, 200, 1, 0, 300, 185):
        parts.append(ref.process(ph.blocks(slice(pos, pos + size))))
        pos += size
    parts.append(ref.flush())
    stream = Phasors.concatenate(parts)
    assert pos == 700
    assert np.allclose(stream.phasor, whole.phasor, rtol=0, atol=1e-12)
    assert np.allclose(stream.time_s, whole.time_s)
    assert np.array_equal(stream.valid, whole.valid)
    for k in whole.info:
        assert np.allclose(stream.info[k], whole.info[k], equal_nan=True)


def test_output_lags_by_half_a_window():
    ref = PilotReference([1, 2], window_s=20 * T)
    ph = make(50, ZERO)
    assert ref.process(ph).n_blocks == 40
    assert ref.flush().n_blocks == 10


def test_missing_pilot_blocks():
    ph = make(3000, lambda t: 0.4 * np.sin(2 * np.pi * t / 3000))
    z = ph.phasor.copy()
    z[1000:1030, 1:] = 0  # shorter than the window: bridged by neighbours
    z[2000:2300, 1:] = 0  # longer than the window: no correction possible
    r = run(PilotReference([1, 2]), ph.replace(phasor=z))
    assert r.valid[:2000, 0].all() and r.valid[2300:, 0].all()
    assert not r.valid[2000:2300, 0].any()
    assert np.isnan(r.phasor[2100, 0])
    good = r.valid[:, 0]
    e = np.unwrap(r.phase[good, 0] - carrier_truth(r.time_s[good]))
    assert np.abs(e - e[0]).max() < 2e-3


def test_invalid_input_blocks_are_not_used():
    ph = make(500, lambda t: 0.01 * t)
    z = ph.phasor.copy()
    z[200:210, 1] *= np.exp(3j)  # a glitch an earlier stage flagged
    valid = ph.valid.copy()
    valid[200:210, 1] = False
    r = run(PilotReference([1, 2]), ph.replace(phasor=z, valid=valid))
    assert np.abs(residual(r)).max() < 1e-8


def test_one_pilot():
    theta = lambda t: 0.02 * t + 0.1 * np.sin(t / 500)
    r = run(PilotReference([1]), make(1500, theta, offsets=[0.0, PILOT]))
    assert np.abs(residual(r)).max() < 1e-3
    assert np.isnan(r.info["pilot_delay_s"]).all()


def test_correction_sigma_matches_scatter():
    rng = np.random.default_rng(4)
    n0 = 1e-2  # pilots at amplitude 10: 40 dB-Hz, 7 mrad per block
    ph = make(6000, ZERO, n0=n0, rng=rng)
    z = ph.phasor.copy()
    z[:, 0] = make(6000, ZERO).phasor[:, 0]  # noise-free carrier: only the correction is noisy
    r = run(PilotReference([1, 2]), ph.replace(phasor=z))
    inner = slice(100, -100)
    e = residual(r)[inner]
    predicted = np.median(r.info["pilot_correction_sigma"][inner, 0])
    assert predicted == pytest.approx(np.sqrt(n0 / T / 2) / 10 / np.sqrt(2 * 99), rel=0.05)
    assert np.std(e) == pytest.approx(predicted, rel=0.25)


def test_end_to_end_with_integrator():
    fs, seconds = 12000.0, 123
    rng = np.random.default_rng(5)
    t = np.arange(int(seconds * fs)) / fs
    theta = 0.8 + 0.02 * t + 0.5 * (t / 120) ** 2
    tau = 2e-5 * t / 120
    doppler = 0.0123
    x = np.exp(1j * (2 * np.pi * doppler * t + 0.4 + theta))
    for b, psi in PILOT_PHASE.items():
        x += 3 * np.exp(1j * (2 * np.pi * b * t + psi + theta - 2 * np.pi * b * tau))
    x += np.sqrt(1e-4 * fs / 2) * (rng.standard_normal(t.size) + 1j * rng.standard_normal(t.size))

    ph = CoherentIntegrator(fs, OFFSETS, block_seconds=T).process(x)
    r = run(PilotReference([1, 2], window_s=20), ph)

    raw_slope = np.polyfit(ph.time_s, np.unwrap(ph.phase[:, 0]), 1)[0] / (2 * np.pi)
    slope = np.polyfit(r.time_s, np.unwrap(r.phase[:, 0]), 1)[0] / (2 * np.pi)
    assert abs(raw_slope - doppler) > 1e-3
    assert slope == pytest.approx(doppler, abs=3e-5)
    d = r.info["pilot_delay_s"] - 2e-5 * r.time_s / 120
    assert np.std(d) < 3e-8


def test_bad_arguments():
    with pytest.raises(ValueError):
        PilotReference([])
    with pytest.raises(ValueError):
        PilotReference([1, 1])
    with pytest.raises(ValueError):
        PilotReference([1, 2], min_coverage=0)
    with pytest.raises(ValueError):
        PilotReference([1, 3]).process(make(10, ZERO))
    with pytest.raises(ValueError):
        PilotReference([0, 1]).process(make(10, ZERO, offsets=[PILOT, -PILOT], carriers=()))
    with pytest.raises(ValueError):
        PilotReference([1, 2], window_s=0.5).process(make(10, ZERO))
    with pytest.raises(ValueError):
        PilotReference([1, 2]).process(make(10, ZERO, offsets=[0.0, PILOT, PILOT]))
    with pytest.raises(RuntimeError):
        PilotReference([1, 2]).flush()
    ref = PilotReference([1, 2])
    ref.process(make(10, ZERO))
    with pytest.raises(ValueError):  # tones changed mid-run
        ref.process(make(10, ZERO, offsets=[5.0, PILOT, -PILOT]))
