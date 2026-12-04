"""The beacon codes and the code tracker (test 2 of the reference-link plan)."""

import numpy as np
import pytest

from wwvdsp.dsp import Phasors
from wwvdsp.dsp.code import BEACON_TAPS, CodeIntegrator, ReferenceCode, mls
from wwvdsp.sim.samples import Component, channel_samples

FS = 8000.0
T = 1.024
F_R = 10.125e6
OFF = 500.0
CODE = ReferenceCode.beacon("30m")
OTHER = ReferenceCode.beacon("17m")


def beacon(seconds, cn0=75.0, phase=0.0, beta=None, echoes=(), code=CODE, seed=0, **kw):
    """Samples of one beacon channel: the direct path, then (relative level
    dB, delay s, extra phase) echoes."""
    comps = [Component(1.0, F_R, phase, code, 0.3)]
    for level, delay, ph in echoes:
        comps.append(Component(10 ** (level / 20), F_R, ph, code, 0.3 + delay))
    return channel_samples(FS, int(seconds * FS), F_R - OFF, comps, beta=beta,
                           noise_density=10 ** (-cn0 / 10), rng=np.random.default_rng(seed), **kw)


def full_phase(ph):
    ok = ph.valid[:, 0]
    return ok, ph.steer_phase[ok, 0] + np.angle(ph.phasor[ok, 0])


def block_truth(ph, ok, phase_of_tau):
    """The full phase a perfect block integrator reports: the block average
    of the carrier against the integrator's own steered carrier, plus the
    steering phase. Where the phase curves inside a block this differs from
    its value at the centre, by an amount that depends on the steering."""
    N = int(round(T * FS))
    out = []
    for i in np.flatnonzero(ok):
        m = np.arange(N)
        tau = (i * N + m) / FS
        steer = ph.steer_phase[i, 0]
        ramp = 2 * np.pi * (ph.info["carrier_hz"][i, 0] - OFF) * (m - 0.5 * (N - 1)) / FS
        out.append(steer + np.angle(np.mean(np.exp(1j * (phase_of_tau(tau) - steer - ramp)))))
    return np.array(out)


def error(fp, truth):
    d = np.unwrap(np.asarray(fp) - truth)
    return d - d.mean()


# -- the code ----------------------------------------------------------------


def test_sequences_are_a_preferred_pair():
    a, b = mls(BEACON_TAPS["30m"]), mls(BEACON_TAPS["17m"])
    for s in (a, b):
        acf = np.fft.ifft(np.abs(np.fft.fft(s)) ** 2).real.round()
        assert s.size == 2047 and s.sum() == -1 and acf[0] == 2047 and (acf[1:] == -1).all()
    cross = np.fft.ifft(np.fft.fft(a) * np.conj(np.fft.fft(b))).real.round()
    assert set(np.unique(cross)) == {-65, -1, 63}
    with pytest.raises(ValueError):
        mls((4, 2))  # x^4 + x^2 + 1 is not primitive


def _rrc_impulse(t, beta):
    t = np.asarray(t, float)
    out = np.empty_like(t)
    zero = np.abs(t) < 1e-12
    edge = np.abs(np.abs(t) - 1 / (4 * beta)) < 1e-9
    rest = ~zero & ~edge
    tr = t[rest]
    out[rest] = (np.sin(np.pi * tr * (1 - beta)) + 4 * beta * tr * np.cos(np.pi * tr * (1 + beta))) / (
        np.pi * tr * (1 - (4 * beta * tr) ** 2))
    out[zero] = 1 - beta + 4 * beta / np.pi
    out[edge] = beta / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta))
                                     + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
    return out


def test_waveform_is_the_rrc_filtered_sequence():
    # Direct time-domain convolution, wrapped around the period.
    phases = np.arange(0, 300, 0.125)
    n = np.arange(-60, 360)
    direct = (CODE.chips[n % CODE.length][None, :] * _rrc_impulse(phases[:, None] - n[None, :], 0.4)).sum(1)
    table = CODE.sample(phases)
    scale = np.dot(direct, table) / np.dot(direct, direct)
    assert np.abs(table - scale * direct).max() < 2e-3
    # Periodic, and unit mean square.
    assert np.allclose(CODE.sample(phases + 3 * CODE.length), table)
    assert np.mean(CODE.sample(np.arange(0, CODE.length, 1 / 16)) ** 2) == pytest.approx(1, abs=1e-3)


def test_echo_suppression_by_the_pulse():
    # The plan's numbers: 16 dB at the sporadic-E delay (1.3 chips), and the
    # pulse at least 40 dB down from 3.3 chips on.
    db = lambda lag: 20 * np.log10(np.abs(CODE.autocorrelation(lag)))
    assert db(1.34) == pytest.approx(-16.0, abs=0.5)
    assert db(np.arange(3.3, 20, 0.01)).max() < -40
    assert CODE.autocorrelation(0.0) == pytest.approx(1.0)


# -- acquisition and tracking ------------------------------------------------


@pytest.mark.parametrize("cn0, ppm", [(40.0, 1.3), (75.0, -0.8)])
def test_tracks_the_carrier_to_the_noise_limit(cn0, ppm):
    # A crystal off by ~1 ppm puts the beacon ~10 Hz away; the carrier also
    # wanders by a slowly curving phase.
    beta = lambda tau: ppm * 1e-6 * tau
    wander = lambda t: 0.4 * np.sin(2 * np.pi * t / 60)
    integ = CodeIntegrator(FS, CODE, OFF, T, search_hz=20.0)
    ph = integ.process(beacon(120, cn0, wander, beta))
    ok, fp = full_phase(ph)
    assert ok[2:].all()  # locked within two blocks, and never lost
    truth = block_truth(ph, ok, lambda tau: -2 * np.pi * F_R * beta(tau) + wander(tau - beta(tau)))
    e = error(fp, truth)[3:]
    sigma = np.median(ph.sigma_phase[ok, 0])
    assert e.std() == pytest.approx(sigma, rel=0.2)
    assert np.median(ph.cn0_dbhz[ok, 0]) == pytest.approx(cn0, abs=0.5)
    # The reported delay is the path delay plus the receiver's time error,
    # once the delay loop has learnt the chip rate (a few microseconds before).
    d = ph.info["code_delay_s"][ok, 0] - (0.3 + beta(ph.time_s[ok]))
    assert np.abs(d).max() < 1e-5
    assert np.abs(d[40:]).max() < (5e-6 if cn0 < 50 else 1e-7)
    assert ph.info["carrier_hz"][-1, 0] == pytest.approx(OFF - ppm * 1e-6 * F_R, abs=0.05)


def test_wide_search():
    # The upconverter station: a Ham It Up 10 ppm off at 125 MHz moves the
    # beacon by 1.25 kHz.
    alpha = lambda tau: 2 * np.pi * 1250.0 * tau
    ph = CodeIntegrator(FS, CODE, OFF, T, search_hz=1400.0, profile_lags=None).process(
        beacon(10, 70.0, alpha=alpha))
    assert ph.valid[2:, 0].all()
    assert ph.info["carrier_hz"][-1, 0] == pytest.approx(OFF + 1250.0, abs=0.05)


def test_no_lock_on_the_other_code_or_on_noise():
    noise = channel_samples(FS, int(30 * FS), F_R - OFF, [], noise_density=10 ** -7.5,
                            rng=np.random.default_rng(4))
    for x in (beacon(30, 75.0, code=OTHER), noise):
        integ = CodeIntegrator(FS, CODE, OFF, T, profile_lags=None)
        ph = integ.process(x)
        assert not ph.valid.any() and not integ.locked
    # With both codes in the channel at equal power it locks on its own. The
    # other code's cross-product is real interference: it counts in the
    # noise estimate (about 35 dB-Hz here), so some blocks fall below min_cn0.
    x = beacon(20, 75.0, code=OTHER) + beacon(20, 300.0, phase=1.0, seed=5)
    ph = CodeIntegrator(FS, CODE, OFF, T, profile_lags=None).process(x)
    v = ph.valid[:, 0]
    assert v.mean() > 0.5
    assert np.abs(ph.info["code_delay_s"][v, 0] - 0.3).max() < 1e-5


# -- sky wave ----------------------------------------------------------------


def _echo_run(level_db, delay_s, doppler_hz, cn0=75.0, seconds=100):
    echo = (level_db, delay_s, lambda t: 2 * np.pi * doppler_hz * t + 1.0)
    integ = CodeIntegrator(FS, CODE, OFF, T)
    ph = integ.process(beacon(seconds, cn0, echoes=[echo]))
    ok, fp = full_phase(ph)
    assert ok[2:].all()
    return integ, ph, ok, error(fp, 0.0)[3:]


def test_sporadic_e_echo_leaks_by_the_pulse():
    # 0.67 ms (1.34 chips) late, 20 dB down, with its own slow Doppler: the
    # tracked phase ripples by the echo times the pulse at that delay.
    integ, ph, ok, e = _echo_run(-20.0, 0.67e-3, 0.05)
    expect = 0.1 * abs(CODE.autocorrelation(1.34))
    assert 0.5 * (e.max() - e.min()) == pytest.approx(expect, rel=0.35)
    # At the plan's level (51 dB under the ground wave, after the vertical's
    # null) the ripple is about half a milliradian.
    integ, ph, ok, e = _echo_run(-51.0, 0.67e-3, 0.05)
    assert e.std() < 1e-3


def test_f2_echo_and_the_delay_profile():
    # 2 ms (4 chips) late with 0.3 Hz Doppler. The pulse is 60 dB down there,
    # but an echo with its own Doppler leaks through the code's ambiguity
    # sidelobes (about 1/sqrt(2047)) instead: still 30 dB or more.
    integ, ph, ok, e = _echo_run(-20.0, 2.0e-3, 0.3)
    assert 0.5 * (e.max() - e.min()) < 0.1 * 10 ** (-30 / 20)
    # The delay profile shows the echo at 4 chips, at its level reduced by
    # its Doppler over the block.
    lags = integ.profile_lags
    prof = np.abs(ph.info["delay_profile"][ok, 0, :]).mean(axis=0)
    assert lags[np.argmax(np.where(lags > 2, prof, 0))] == 4.0
    assert prof[lags == 4.0][0] == pytest.approx(0.1 * np.sinc(0.3 * T), rel=0.05)
    assert prof[lags == 0.0][0] == pytest.approx(1.0, rel=0.02)
    assert prof[(lags >= 6)].max() < 0.01


# -- gaps and streaming -------------------------------------------------------


def test_coasts_through_the_identification_gap():
    # 10 s of plain carrier instead of code: invalid, loops coast, and the
    # code and carrier resume without a new search or a cycle slip.
    beta = lambda tau: 1e-6 * tau + 0.5e-11 * tau**2
    seconds = 60
    x = beacon(seconds, 75.0, beta=beta)
    cw = channel_samples(FS, int(seconds * FS), F_R - OFF, [Component(1.0, F_R, 0.0)], beta=beta,
                         noise_density=10 ** -7.5, rng=np.random.default_rng(9))
    gap = slice(int(25 * FS), int(35 * FS))
    x[gap] = cw[gap]
    integ = CodeIntegrator(FS, CODE, OFF, T, profile_lags=None)
    ph = integ.process(x)
    t = ph.time_s
    inside = (t > 25 + T) & (t < 35 - T)
    assert not ph.valid[inside, 0].any()
    after = t > 35 + T
    assert ph.valid[after, 0].all() and ph.valid[2:, 0][t[2:] < 25 - T].all()
    ok, fp = full_phase(ph)
    truth = block_truth(ph, ok, lambda tau: -2 * np.pi * F_R * beta(tau))
    assert np.abs(error(fp, truth)).max() < 0.01


def test_streaming_equals_one_shot():
    x = beacon(30, 60.0, beta=lambda tau: 1e-6 * tau, echoes=[(-25.0, 0.67e-3, 0.5)])
    whole = CodeIntegrator(FS, CODE, OFF, T).process(x)
    integ = CodeIntegrator(FS, CODE, OFF, T)
    cuts = [0, 1, 5000, 8191, 20000, 120000, x.size]
    parts = [integ.process(x[a:b]) for a, b in zip(cuts[:-1], cuts[1:])]
    s = Phasors.concatenate(parts)
    assert s.n_blocks == whole.n_blocks
    assert np.array_equal(s.valid, whole.valid)
    assert np.allclose(s.phasor, whole.phasor, equal_nan=True, rtol=0, atol=1e-12)
    for k in whole.info:
        assert np.allclose(s.info[k], whole.info[k], equal_nan=True, rtol=0, atol=1e-9)
    assert integ.flush().n_blocks == 0 and not integ.locked


def test_bad_arguments():
    with pytest.raises(ValueError):
        CodeIntegrator(FS, CODE, OFF, 1.0001)
    with pytest.raises(ValueError):
        CodeIntegrator(3000.0, CODE, OFF, T)
    with pytest.raises(ValueError):
        ReferenceCode(np.array([1.0, 0.0, -1.0]))
