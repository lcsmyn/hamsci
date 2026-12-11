"""Tests for the reference-link stages and the Phasors fields they use."""

import numpy as np
import pytest

from wwvdsp.dsp import Phasors, Pipeline, run
from wwvdsp.dsp.phasors import STEER_PHASE
from wwvdsp.dsp.reference import LineReference, SubtractReference

T = 1.024
F_WWV = np.array([5e6, 10e6, 15e6, 20e6, 25e6])
F_BEACON = np.array([10.125e6, 18.125e6])
F = np.concatenate([F_WWV, F_BEACON])
B = [5, 6]


def phasors(phase, n0=1e-9, steer=None, epoch=0.0, freq=F):
    """Phasors holding the given full phase; with ``steer``, the phasor holds
    the residual and the steering phase goes into info."""
    n, m = phase.shape
    info = {}
    if steer is not None:
        info[STEER_PHASE] = steer
        phase = phase - steer
    return Phasors((np.arange(n) + 0.5) * T, np.exp(1j * phase), np.full((n, m), n0), 1 / T,
                   np.zeros(m), T, info=info, center_hz=freq.copy(), epoch_s=epoch)


def clock_like(n, rng):
    """A fast-wandering flat phase and time error, as a crystal and an
    upconverter give: (alpha (n,), beta (n,))."""
    t = (np.arange(n) + 0.5) * T
    beta = 2e-6 * t + np.cumsum(rng.normal(0, 3e-10 * T, n))
    alpha = 2 * np.pi * 125e6 * np.cumsum(rng.normal(0, 3e-10 * T, n)) + 0.3
    return alpha, beta


def wrapped_diff(a, b):
    d = np.angle(np.exp(1j * (a - b)))
    return d - d[0]


# -- Phasors ---------------------------------------------------------------


def test_join_columns():
    n = 10
    a = phasors(np.zeros((n, 2)), freq=np.array([5e6, 10e6]), steer=np.ones((n, 2)))
    b = phasors(np.zeros((n, 1)), freq=np.array([10.125e6]))
    b = b.replace(info={"code_delay_s": np.arange(n)})
    j = Phasors.join_columns([a, b])
    assert j.n_tones == 3 and j.rf_hz.tolist() == [5e6, 10e6, 10.125e6]
    assert (j.steer_phase[:, :2] == 1).all() and (j.steer_phase[:, 2] == 0).all()
    assert j.info["code_delay_s"].tolist() == list(range(n))
    with pytest.raises(ValueError):
        Phasors.join_columns([a, b.blocks(slice(1, None))])
    with pytest.raises(ValueError):
        Phasors.join_columns([a, b.replace(epoch_s=1.0)])
    # Channels at different sample rates: the same window gives variance
    # factors that differ in the last digit (Hann, 48000 and 9600 samples).
    assert Phasors.join_columns([a, b.replace(variance_factor=a.variance_factor * (1 + 2e-16))]).n_tones == 3
    with pytest.raises(ValueError):
        Phasors.join_columns([a, b.replace(variance_factor=a.variance_factor * 1.01)])
    with pytest.raises(ValueError):
        a.replace(center_hz=None).rf_hz


# -- LineReference ---------------------------------------------------------


def test_line_removes_flat_phase_and_time_error_exactly():
    rng = np.random.default_rng(0)
    n = 500
    alpha, beta = clock_like(n, rng)
    sky = np.cumsum(rng.normal(0, 0.05, (n, 5)), axis=0)
    full = alpha[:, None] + 2 * np.pi * F * beta[:, None]
    full[:, :5] += sky
    # Steering follows the clock to within a little, as a tracker would.
    steer = full - rng.normal(0, 0.3, full.shape)
    out = run(LineReference(B), phasors(full, steer=steer))
    assert out.valid.all()
    for c in range(5):
        assert np.abs(wrapped_diff(np.angle(out.phasor[:, c]), sky[:, c])).max() < 1e-6
    assert (out.steer_phase[:, :5] == 0).all()
    te = out.info["line_time_error_s"]
    assert np.allclose(te - te[0], beta - beta[0], rtol=0, atol=1e-15)
    ip = out.info["line_phase_rad"]
    assert np.abs(wrapped_diff(ip, alpha)).max() < 1e-6
    # Beacon columns pass through.
    assert np.allclose(out.phasor[:, B], phasors(full, steer=steer).phasor[:, B])


def test_one_beacon_scales_by_frequency():
    rng = np.random.default_rng(1)
    n = 300
    alpha, beta = clock_like(n, rng)
    alpha = 0.01 * np.arange(n)  # a slow flat phase the single beacon cannot see
    full = alpha[:, None] + 2 * np.pi * F * beta[:, None]
    out = run(LineReference([5]), phasors(full, steer=full - 0.1))
    # The time error is removed; the flat phase is left scaled by 1 - f / f_b.
    for c in range(5):
        expected = alpha * (1 - F[c] / F[5])
        assert np.abs(wrapped_diff(np.angle(out.phasor[:, c]), expected)).max() < 1e-6
    assert np.isnan(out.info["line_phase_rad"]).all()


def test_beacon_noise_is_propagated():
    rng = np.random.default_rng(2)
    n = 20000
    n0 = np.full((n, 7), 1e-4)
    n0[:, B] = [4e-4, 1e-3]
    full = np.zeros((n, 7))
    sigma = np.sqrt(n0 / T / 2)
    ph = phasors(full).replace(noise_density=n0)
    ph = ph.replace(phasor=ph.phasor * np.exp(1j * sigma * rng.standard_normal((n, 7))))
    out = run(LineReference(B), ph)
    scatter = np.std(np.angle(out.phasor[:, :5]), axis=0)
    assert scatter == pytest.approx(np.median(out.sigma_phase[:, :5], axis=0), rel=0.03)
    # 25 MHz is extrapolated: its beacon noise is amplified about 2x.
    assert out.sigma_phase[0, 4] > 1.5 * ph.sigma_phase[0, 4]


def test_line_invalid_beacon_and_streaming():
    rng = np.random.default_rng(3)
    n = 200
    alpha, beta = clock_like(n, rng)
    full = alpha[:, None] + 2 * np.pi * F * beta[:, None]
    ph = phasors(full, steer=full - rng.normal(0, 0.2, full.shape))
    valid = ph.valid.copy()
    valid[50:53, 6] = False
    z = ph.phasor.copy()
    z[~valid] = np.nan
    ph = ph.replace(phasor=z, valid=valid)
    whole = run(LineReference(B), ph)
    assert not whole.valid[50:53, :5].any() and whole.valid[53:, :5].all()
    st = LineReference(B)
    parts = [st.process(ph.blocks(slice(a, b))) for a, b in ((0, 1), (1, 51), (51, 52), (52, 200))]
    s = Phasors.concatenate(parts + [st.flush()])
    assert np.allclose(s.phasor, whole.phasor, equal_nan=True, rtol=0, atol=1e-12)


# -- SubtractReference -----------------------------------------------------


def test_subtract_interpolates_the_base():
    rng = np.random.default_rng(4)
    n = 400
    tx = np.cumsum(rng.normal(0, 1e-3, n)) + 0.02 * np.arange(n) * T  # transmitter drift
    base_phase = np.zeros((n, 7))
    base_phase[:, B] = tx[:, None] * [1.0, 1.8]
    base = phasors(base_phase, epoch=0.37)
    # Offsite blocks fall between the base's; the transmitter's phase there
    # is the linear interpolation (the drift is linear between blocks here).
    t_off = (np.arange(n) + 0.5) * T + 2.0
    off_phase = np.zeros((n, 7))
    for j, k in enumerate(B):
        off_phase[:, k] = np.interp(t_off, base.abs_time_s, base_phase[:, k]) + 0.5
    off = phasors(off_phase, epoch=2.0)
    sub = SubtractReference(B, B)
    sub.add_reference(base)
    out = run(sub, off)
    inside = (t_off >= base.abs_time_s[0]) & (t_off <= base.abs_time_s[-1])
    assert (out.valid[:, B].all(axis=1) == inside).all()
    assert np.allclose(np.angle(out.phasor[inside][:, B]), 0.5, atol=1e-9)
    assert out.valid[:, :5].all()  # other columns untouched


def test_subtract_streaming_and_gaps():
    rng = np.random.default_rng(5)
    n = 300
    base_phase = np.zeros((n, 7))
    base_phase[:, B] = np.cumsum(rng.normal(0, 0.01, (n, 2)), axis=0)
    base = phasors(base_phase, epoch=0.2)
    v = base.valid.copy()
    v[100:110, 5] = False  # 10 blocks missing: longer than max_gap_s
    z = base.phasor.copy()
    z[~v] = np.nan
    base = base.replace(phasor=z, valid=v)
    off = phasors(np.zeros((n, 7)), epoch=0.7)

    sub = SubtractReference(B, B, max_gap_s=5.0)
    sub.add_reference(base)
    whole = run(sub, off)
    t = off.abs_time_s
    in_gap = (t > base.abs_time_s[99]) & (t < base.abs_time_s[110])
    assert not whole.valid[in_gap, 5].any() and whole.valid[in_gap, 6].all()

    # Base and offsite data arriving in interleaved pieces give the same.
    sub = SubtractReference(B, B, max_gap_s=5.0)
    parts, pos_b, pos_o = [], 0, 0
    for nb, no in ((10, 0), (0, 15), (100, 50), (0, 100), (190, 0), (0, 135)):
        sub.add_reference(base.blocks(slice(pos_b, pos_b + nb)))
        parts.append(sub.process(off.blocks(slice(pos_o, pos_o + no))))
        pos_b += nb
        pos_o += no
    s = Phasors.concatenate(parts + [sub.flush()])
    assert s.n_blocks == n
    assert np.allclose(s.phasor, whole.phasor, equal_nan=True, rtol=0, atol=1e-12)
    assert (s.valid == whole.valid).all()


def test_bad_arguments():
    with pytest.raises(ValueError):
        LineReference([1, 2, 3])
    with pytest.raises(ValueError):
        LineReference([1, 1])
    with pytest.raises(ValueError):
        SubtractReference([5, 6], [5])
    with pytest.raises(ValueError):
        run(LineReference([5, 9]), phasors(np.zeros((5, 7))))
    with pytest.raises(RuntimeError):
        LineReference(B).flush()
    with pytest.raises(RuntimeError):
        SubtractReference(B, B).flush()


# -- On the link simulation ------------------------------------------------


def test_stages_on_the_link_simulation():
    pytest.importorskip("scipy")
    from wwvdsp.sim.link import LinkConfig, correct, errors, simulate, theory_freq_rms

    cfg = LinkConfig(duration_s=7200.0, rain_s=(1800.0, 3600.0), seed=1)
    base, stations = simulate(cfg)
    bp = base.to_phasors(T)
    th = theory_freq_rms(cfg.wwv_cn0, T)
    for st in stations:
        sub = SubtractReference(B, B)
        sub.add_reference(bp)
        out = run(Pipeline([sub, LineReference(B)]), st.to_phasors(T))
        ok = out.valid[:, :5].all(axis=1)
        assert ok.mean() > 0.99
        phase = np.unwrap(np.angle(out.phasor[ok, :5]), axis=0)
        # Same as the simulation's own implementation of the correction, to
        # well under a beacon's noise: the stages match blocks on each
        # board's own clock rather than true time, so they interpolate the
        # base's noise at slightly different points...
        d = phase - correct(st, base)[ok]
        assert np.abs(d - d.mean(axis=0)).max() < 1e-4
        # ...so at the thermal limit, with the noise estimate to match.
        e = errors(st.time_s[ok], phase - st.ideal[ok], T)
        assert e.freq_rms_5s == pytest.approx(np.full(5, th), rel=0.08)
        sigma = np.sqrt(1 / (2 * 10 ** (cfg.wwv_cn0 / 10) * T))
        assert np.median(out.sigma_phase[ok, :5], axis=0) == pytest.approx(np.full(5, sigma), rel=0.01)
