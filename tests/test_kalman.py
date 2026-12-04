"""The Kalman Doppler stage, on phasors simulated directly."""

import numpy as np
import pytest
from scipy.integrate import cumulative_trapezoid

from wwvdsp.dsp import kalman as K
from wwvdsp.dsp.kalman import KalmanDoppler
from wwvdsp.dsp.phasors import STEER_PHASE, Phasors
from wwvdsp.dsp.stage import Pipeline, run

T = 1.024
TID = lambda t: 0.1 * np.sin(2 * np.pi * t / 1200)      # Hz


def phasors(phase_cycles, cn0, seed=0, extra=None):
    """Block phasors of unit amplitude with the given true phase (cycles,
    one column per tone) at C/N0 ``cn0`` (number or per block)."""
    phase_cycles = np.atleast_2d(np.asarray(phase_cycles).T).T
    n, k = phase_cycles.shape
    t = (np.arange(n) + 0.5) * T
    n0 = np.broadcast_to(10 ** (-np.asarray(cn0, float) / 10), (k, n)).T.copy() if np.ndim(cn0) <= 1 \
        else 10 ** (-np.asarray(cn0) / 10)
    rng = np.random.default_rng(seed)
    noise = np.sqrt(n0 / T / 2) * (rng.standard_normal((n, k)) + 1j * rng.standard_normal((n, k)))
    z = np.exp(2j * np.pi * phase_cycles) + noise
    return Phasors(t, z, n0, 1 / T, np.zeros(k), T)


def integrate(freq, n):
    """True phase, cycles, at the block centres for a Doppler freq(t)."""
    t = (np.arange(n) + 0.5) * T
    tt = np.linspace(0, t[-1], 16 * n + 1)
    return np.interp(t, tt, cumulative_trapezoid(freq(tt), tt, initial=0)), freq(t)


def track(ph, **kw):
    return run(KalmanDoppler(**kw), ph)


def on_model(n, q, seed):
    """A state sequence drawn from the filter's own model."""
    rng = np.random.default_rng(seed)
    F = K.transition(T)
    L = np.linalg.cholesky(K.process_noise(T, q))
    x = np.zeros((n, 3))
    x[0] = [0.0, 0.05, 0.0]
    for i in range(1, n):
        x[i] = F @ x[i - 1] + L @ rng.standard_normal(3)
    return x


def slips(out, phase_cycles, col=0):
    """Whole cycles between the filtered and the true phase, relative to
    the first block."""
    d = out.info[K.STATE][:, col, 0] - phase_cycles
    ok = np.isfinite(d)
    return np.round(d[ok] - d[ok][0])


# -- accuracy ------------------------------------------------------------------


def test_consistent_on_its_own_model():
    n, q = 20000, 1e-10
    x = on_model(n, q, 1)
    out = track(phasors(x[:, 0], 40.0, 2), rate_noise=q)
    state, cov = out.info[K.STATE], out.info[K.COV]
    s = slice(200, None)
    for i in range(3):
        e = (state[s, 0, i] - x[s, i]) / np.sqrt(cov[s, 0, i, i])
        assert np.std(e) == pytest.approx(1.0, abs=0.1)
        assert abs(np.mean(e)) < 0.2
    assert np.mean(out.info[K.NIS][s, 0]) == pytest.approx(1.0, abs=0.05)
    assert not out.info[K.REJECTED].any() and (out.info[K.SEGMENT] == 0).all()


def test_follows_a_tid():
    n = 6000
    phase, f = integrate(TID, n)
    out = track(phasors(phase, 40.0, 3))
    e = out.info[K.FREQ][200:, 0] - f[200:]
    assert np.sqrt(np.mean(e**2)) < 0.25e-3
    assert abs(np.mean(e)) < 0.02e-3
    assert np.std(e / out.info[K.SIGMA_FREQ][200:, 0]) < 1.2
    assert not slips(out, phase).any()


def test_a_fade_is_weighted_down_without_a_slip():
    n = 3000
    phase, f = integrate(TID, n)
    cn0 = np.full(n, 40.0)
    fade = slice(1000, 1120)              # two minutes at 13 dB-Hz
    cn0[fade] = 13.0
    out = track(phasors(phase, cn0, 4))
    sig = out.info[K.SIGMA_FREQ][:, 0]
    assert not slips(out, phase).any()
    assert sig[1110] > 3 * sig[990]
    assert abs(out.info[K.FREQ][1400, 0] - f[1400]) < 5 * sig[1400]


# -- gaps, outliers, restarts ----------------------------------------------------


def test_a_short_gap_is_coasted_and_a_long_one_ends_the_segment():
    n = 4000
    phase, f = integrate(TID, n)
    ph = phasors(phase, 40.0, 5)
    valid = ph.valid.copy()
    valid[1000:1020] = False              # 20 s: coasted
    valid[2000:2600] = False              # 10 min: track lost
    out = track(ph.replace(valid=valid))
    seg, sig = out.info[K.SEGMENT][:, 0], out.info[K.SIGMA_FREQ][:, 0]
    assert (seg[:2000] == 0).all()
    # Coasted blocks have phasors again, with a growing sigma.
    assert not out.info[K.USED][1000:1020].any() and out.valid[1000:1020].all()
    assert np.isfinite(out.phasor[1000:1020]).all()
    assert np.all(np.diff(out.sigma_phase[999:1020, 0]) > 0)
    assert sig[1019] > sig[999]
    assert not slips(out.blocks(slice(0, 2000)), phase[:2000]).any()
    # No track: invalid.
    assert not out.valid[2400:2600].any() and np.isnan(out.phasor[2400:2600]).all()
    assert (seg[2600:] == 1).all()
    assert abs(out.info[K.FREQ][3000, 0] - f[3000]) < 5 * sig[3000]


def test_outliers_are_rejected():
    n = 3000
    phase, _ = integrate(TID, n)
    clean = phasors(phase, 40.0, 6)
    rng = np.random.default_rng(7)
    bad = rng.choice(np.arange(300, n), 30, replace=False)
    z = clean.phasor.copy()
    z[bad, 0] *= np.exp(2j * np.pi * rng.uniform(0.2, 0.8, bad.size))
    out = track(clean.replace(phasor=z))
    rejected = out.info[K.REJECTED][:, 0]
    assert rejected[bad].all() and rejected.sum() == bad.size
    # The same as if those blocks had been marked invalid.
    valid = clean.valid.copy()
    valid[bad] = False
    out0 = track(clean.replace(valid=valid))
    assert np.array_equal(out.info[K.STATE], out0.info[K.STATE], equal_nan=True)


def test_a_phase_step_restarts_the_track():
    # A half-cycle step (say a slip in an earlier stage): the track rejects
    # max_rejects blocks, then restarts from the new phase.
    n = 1000
    phase, _ = integrate(TID, n)
    phase[500:] += 0.5
    out = track(phasors(phase, 40.0, 8), max_rejects=5)
    rejected, seg = out.info[K.REJECTED][:, 0], out.info[K.SEGMENT][:, 0]
    assert rejected[500:504].all()
    assert (seg[:504] == 0).all() and (seg[504:] == 1).all()
    assert not rejected[505:].any()


# -- interface ---------------------------------------------------------------------


def test_steering_phase_is_part_of_the_phase():
    n = 1500
    phase, _ = integrate(TID, n)
    ph = phasors(phase, 40.0, 9)
    steer = 2 * np.pi * (3.7 * ph.time_s + 0.002 * ph.time_s**2)[:, None]
    steered = ph.replace(phasor=ph.phasor * np.exp(-1j * steer), info={STEER_PHASE: steer})
    a = track(ph)
    b = track(steered)
    assert b.info[K.FREQ] == pytest.approx(a.info[K.FREQ], abs=1e-9)
    d = b.info[K.STATE][:, 0, 0] - a.info[K.STATE][:, 0, 0]
    assert np.abs(d - np.round(d)).max() < 1e-6
    # The steering phase is kept; the full phase is the filtered one.
    assert np.array_equal(b.steer_phase, steer)
    full = b.steer_phase + np.angle(b.phasor)
    assert np.abs(np.angle(np.exp(1j * (full - 2 * np.pi * b.info[K.STATE][..., 0])))).max() < 1e-6


def test_output_phasors():
    n = 2000
    phase, _ = integrate(TID, n)
    ph = phasors(phase, 40.0, 11)
    out = track(ph)
    # Same blocks and columns; the phase is the filter's, the amplitude the
    # measured one, and sigma_phase the filter's phase sigma.
    assert out.n_blocks == n and out.n_tones == 1
    assert np.abs(out.phasor) == pytest.approx(np.abs(ph.phasor))
    assert out.sigma_phase[:, 0] == pytest.approx(2 * np.pi * np.sqrt(out.info[K.COV][:, 0, 0, 0]))
    err = np.angle(out.phasor[200:, 0] * np.exp(-2j * np.pi * phase[200:]))
    assert np.std(err / out.sigma_phase[200:, 0]) == pytest.approx(1.0, abs=0.25)
    # The forward filter leans on the latest block: 0.56 of the measured
    # phase noise here.
    assert np.std(err) < 0.7 * np.median(ph.sigma_phase)
    # Off: phasors as measured, info added.
    raw = track(ph, replace_phase=False)
    assert np.array_equal(raw.phasor, ph.phasor) and np.array_equal(raw.noise_density, ph.noise_density)
    assert np.array_equal(raw.info[K.STATE], out.info[K.STATE], equal_nan=True)


def test_a_stage_in_a_pipeline_with_streaming_and_columns():
    n = 2000
    p1, _ = integrate(TID, n)
    p2, _ = integrate(lambda t: 0.18 * np.sin(2 * np.pi * t / 1200), n)
    ph = phasors(np.stack([p1, np.zeros(n), p2], axis=1), 40.0, 10)
    kw = dict(rate_noise=[1e-10, 3.2e-10], columns=[0, 2])
    whole = run(Pipeline([KalmanDoppler(**kw)]), ph)
    assert whole.info[K.STATE].shape == (n, 3, 3)
    # The untracked column passes through.
    assert np.array_equal(whole.phasor[:, 1], ph.phasor[:, 1])
    assert np.isnan(whole.info[K.FREQ][:, 1]).all() and (whole.info[K.SEGMENT][:, 1] == -1).all()
    # Chunked input gives the same.
    stage = KalmanDoppler(**kw)
    cuts = [0, 1, 777, 778, 1500, n]
    parts = [stage.process(ph.blocks(slice(a, b))) for a, b in zip(cuts[:-1], cuts[1:])]
    joined = Phasors.concatenate(parts + [stage.flush()])
    for key in (K.STATE, K.COV, K.SEGMENT):
        assert np.array_equal(joined.info[key], whole.info[key], equal_nan=True)
    assert np.array_equal(joined.phasor, whole.phasor, equal_nan=True)
    # After a flush, a new run starts from scratch.
    again = stage.process(ph)
    assert np.array_equal(again.info[K.STATE], whole.info[K.STATE], equal_nan=True)


def test_arguments():
    with pytest.raises(ValueError):
        KalmanDoppler(0.0)
    with pytest.raises(ValueError):
        KalmanDoppler(gate_sigma=0)
    with pytest.raises(ValueError):
        KalmanDoppler([1e-10, 1e-10, 1e-10]).process(phasors(np.zeros((10, 2)), 40.0))
    with pytest.raises(ValueError):
        KalmanDoppler(columns=[0, 0]).process(phasors(np.zeros((10, 2)), 40.0))
    with pytest.raises(ValueError):
        KalmanDoppler(columns=[3]).process(phasors(np.zeros(10), 40.0))
    with pytest.raises(RuntimeError):
        KalmanDoppler().flush()
