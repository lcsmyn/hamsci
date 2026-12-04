"""Tone steering: the steerable integrator, ClockSteer, and the offsite
front end that ties them to the beacon trackers."""

import numpy as np
import pytest

from wwvdsp.dsp import CoherentIntegrator, Phasors, run
from wwvdsp.dsp.burst import BurstTimer
from wwvdsp.dsp.carrier import CarrierTracker
from wwvdsp.dsp.code import mls
from wwvdsp.dsp.phasors import STEER_PHASE
from wwvdsp.dsp.receiver import SteeredReceiver
from wwvdsp.dsp.reference import ClockSteer, LineReference
from wwvdsp.sim.samples import Component, bandlimited_burst_envelope, channel_samples

FS = 8000.0
T = 1.024
N = int(round(FS * T))
F_WWV = np.array([5e6, 10e6, 15e6, 20e6, 25e6])
F_BEACON = np.array([10.125e6, 18.125e6])
OFF_W, OFF_B = 250.0, 500.0
# The beacons' bursts, in the last second of the transmitter's minute; the
# test runs start 40 s before it, so one burst falls in a minute's run.
SEQUENCES = [mls(taps) for taps in [(7, 3), (7, 3, 2, 1)]]
# Band-limited to +-3.2 kHz: a rectangular envelope sampled at 8 kSPS would
# put every chip edge on a sample and move the burst by tens of us.
BURSTS = [bandlimited_burst_envelope(c, 128.0, 40.0, 0.8 * FS) for c in SEQUENCES]


# -- steerable CoherentIntegrator ---------------------------------------------


def test_steering_phase_plus_residual_is_the_full_phase():
    # A tone 3.3 Hz off, far outside the +-0.49 Hz capture, then 3.0 Hz off.
    n_blocks = 20
    m = np.arange(n_blocks * N)
    f = np.where(m < 10 * N, 3.3, 3.0)
    phase = 2 * np.pi * np.cumsum(f) / FS + 0.4
    x = np.exp(1j * (2 * np.pi * 100.0 * m / FS + phase))
    integ = CoherentIntegrator(FS, [100.0], T, steerable=True)
    parts = []
    for i in range(n_blocks):
        integ.steer(f[i * N])
        parts.append(integ.process(x[i * N:(i + 1) * N]))
    ph = Phasors.concatenate(parts)
    centre = (np.arange(n_blocks) * N + (N - 1) // 2)
    truth = 0.5 * (phase[centre] + phase[centre + 1])
    full = ph.steer_phase[:, 0] + np.angle(ph.phasor[:, 0])
    d = np.angle(np.exp(1j * (full - truth)))
    assert np.abs(d).max() < 1e-6
    # The steering phase is carried in full: 3.3 Hz over 10 blocks is 34 cycles.
    assert ph.steer_phase[9, 0] > 2 * np.pi * 30
    assert np.abs(ph.phasor[:, 0]).min() > 0.999


def test_steering_streams_and_resets():
    rng = np.random.default_rng(0)
    x = rng.standard_normal(7 * N) + 1j * rng.standard_normal(7 * N)
    a = CoherentIntegrator(FS, [0.0, 50.0], T, steerable=True)
    a.steer([1.5, -2.0])
    whole = a.process(x)
    b = CoherentIntegrator(FS, [0.0, 50.0], T, steerable=True)
    b.steer([1.5, -2.0])
    s = Phasors.concatenate([b.process(x[:100]), b.process(x[100:3 * N + 5]), b.process(x[3 * N + 5:])])
    assert np.allclose(s.phasor, whole.phasor, rtol=0, atol=1e-12)
    assert np.allclose(s.steer_phase, whole.steer_phase, rtol=0, atol=1e-9)
    b.flush()
    assert (b.deviation_hz == 0).all()
    with pytest.raises(RuntimeError):
        CoherentIntegrator(FS, [0.0], T).steer([1.0])
    # Without steering nothing changes: no steering entry in info.
    assert STEER_PHASE not in CoherentIntegrator(FS, [0.0], T).process(x).info


# -- ClockSteer ----------------------------------------------------------------


def _beacon_phasors(dev_hz, n, steer_err=0.2, ok=None):
    """Beacon phasors whose full phase advances at ``dev_hz`` (n, 2)."""
    t = (np.arange(n) + 0.5) * T
    full = 2 * np.pi * np.cumsum(dev_hz, axis=0) * T
    steer = full + np.random.default_rng(1).normal(0, steer_err, full.shape)
    valid = np.ones(full.shape, bool) if ok is None else ok
    z = np.where(valid, np.exp(1j * (full - steer)), np.nan)
    return Phasors(t, z, np.full(full.shape, 1e-9), 1 / T, np.full(2, OFF_B), T, valid=valid,
                   info={STEER_PHASE: steer}, center_hz=F_BEACON - OFF_B)


def test_clock_steer_draws_the_line_in_frequency():
    # A crystal error x moves a tone at f by -f x; an upconverter adds the
    # same shift u at every frequency.
    x, u = 1.1e-6, 37.0
    dev = u - F_BEACON * x
    n = 12
    ph = _beacon_phasors(np.tile(dev, (n, 1)), n)
    cs = ClockSteer(window_s=4.0)
    assert not cs.ready
    for i in range(n):
        cs.update(ph.blocks(slice(i, i + 1)))
    assert cs.ready
    assert np.allclose(cs.deviation_hz(F_WWV), u - F_WWV * x, rtol=0, atol=1e-9)


def test_clock_steer_holds_through_a_gap():
    n = 60
    dev = np.tile([-11.0, -20.0], (n, 1))
    ok = np.ones((n, 2), bool)
    ok[20:30, 0] = False  # 10 s identification on the 30 m beacon
    cs = ClockSteer(window_s=4.0, max_hold_s=15.0)
    ph = _beacon_phasors(dev, n, ok=ok)
    for i in range(n):
        cs.update(ph.blocks(slice(i, i + 1)))
        assert cs.ready == (i >= 1)
    ok[:, 0] = False
    cs = ClockSteer(window_s=4.0, max_hold_s=5.0)
    ph = _beacon_phasors(dev, n, ok=np.where(np.arange(n)[:, None] < 10, True, ok))
    for i in range(n):
        cs.update(ph.blocks(slice(i, i + 1)))
    assert not cs.ready


# -- the front end, end to end --------------------------------------------------


def _station(seconds, beta, alpha, rng, wwv_cn0=45.0, beacon_cn0=72.0):
    """Samples of the five WWV channels and the two beacon channels of one
    board, and the WWV phases arriving at the antenna."""
    n = int(seconds * FS)
    wwv_phase = [(lambda t, k=k: 0.5 * np.sin(2 * np.pi * t / (30 + 7 * k) + k)) for k in range(5)]
    tones = [channel_samples(FS, n, f - OFF_W, [Component(1.0, f, wwv_phase[k])], beta=beta, alpha=alpha,
                             noise_density=10 ** (-wwv_cn0 / 10), rng=rng) for k, f in enumerate(F_WWV)]
    beacons = [channel_samples(FS, n, f - OFF_B, [Component(1.0, f, 0.7 * j, envelope=BURSTS[j])], beta=beta,
                               alpha=alpha, noise_density=10 ** (-beacon_cn0 / 10), rng=rng)
               for j, f in enumerate(F_BEACON)]
    return tones, beacons, wwv_phase


def _receiver(search_hz, timers=False):
    return SteeredReceiver(
        [CoherentIntegrator(FS, [OFF_W], T, center_hz=f - OFF_W, steerable=True) for f in F_WWV],
        [CarrierTracker(FS, OFF_B, T, center_hz=f - OFF_B, search_hz=search_hz) for f in F_BEACON],
        bursts=[BurstTimer(FS, c, carrier_hz=OFF_B) for c in SEQUENCES] if timers else None)


@pytest.mark.parametrize("station", ["A", "B"])
def test_steered_receiver_and_line_recover_wwv(station):
    rng = np.random.default_rng(3)
    if station == "A":
        # A crystal 1 ppm fast with a wobble: WWV arrives 5 to 25 Hz off.
        beta = lambda tau: 1e-6 * tau + 2e-9 * 50 / (2 * np.pi) * np.sin(2 * np.pi * tau / 50)
        alpha, search = None, 25.0
    else:
        # The Pluto 2 ppm slow; the Ham It Up 10 ppm off at 125 MHz (1.25 kHz)
        # with a fast wandering phase.
        beta = lambda tau: -2e-6 * tau
        alpha = lambda tau: 2 * np.pi * 1250.0 * tau + 3.0 * np.sin(2 * np.pi * tau / 20)
        search = 1400.0
    tones, beacons, wwv_phase = _station(60, beta, alpha, rng)
    rx = _receiver(search)
    out = Phasors.concatenate([rx.process(tones, beacons), rx.flush()])
    assert out.n_tones == 7 and np.allclose(out.rf_hz, np.concatenate([F_WWV, F_BEACON]))
    # WWV becomes valid as soon as the beacons give the steering.
    assert out.valid[4:, :5].all() and not out.valid[0, :5].any()
    # The burst (40.0 to 41.0 s) spoils the beacons' block 39; the steering
    # holds through it and the line skips it.
    assert not out.valid[39, 5:].any() and out.valid[39, :5].all()
    cor = run(LineReference([5, 6]), out)
    ok = cor.valid[:, :5].all(axis=1)
    assert not ok[39] and ok[4:39].all() and ok[41:].all()
    tau_b = (np.flatnonzero(ok)[:, None] * N + np.arange(N)) / FS
    for k in range(5):
        # The corrected phase is the WWV phase at the antenna (block average,
        # up to a constant); the clocks and the upconverter are gone.
        truth = np.angle(np.mean(np.exp(1j * wwv_phase[k](tau_b - beta(tau_b))), axis=1))
        d = np.unwrap(np.angle(cor.phasor[ok, k]) - truth)
        d -= d.mean()
        assert d.std() == pytest.approx(np.median(cor.sigma_phase[ok, k]), rel=0.3)


@pytest.mark.parametrize("station", ["A", "B"])
def test_burst_timers_blank_the_next_burst(station):
    # Bursts at 40 s and 100 s. The first is not yet located, so the beacon
    # blocks it touches are lost; it is timed, the second is predicted and
    # blanked, and the beacon blocks around it stay valid.
    rng = np.random.default_rng(5)
    if station == "A":
        beta, alpha, search = (lambda tau: 1e-6 * tau), None, 25.0
    else:
        beta = lambda tau: -2e-6 * tau
        alpha = lambda tau: 2 * np.pi * 1250.0 * tau + 0.5 * np.sin(2 * np.pi * tau / 20)
        search = 1400.0
    tones, beacons, wwv_phase = _station(130, beta, alpha, rng)
    rx = _receiver(search, timers=True)
    out = Phasors.concatenate([rx.process(tones, beacons)])
    bursts = rx.pop_bursts()
    assert rx.pop_bursts() == [[], []]
    first, second = int(40.0 / T), int(100.0 / T)
    assert not out.valid[first, 5:].any()
    near = slice(second - 1, second + 3)
    assert out.valid[near, 5:].all()
    # The burst (100.0 to 101.0 s) falls in blocks 97 and 98.
    assert (out.info["kept"][second:second + 2, 5:] < 1).all()
    assert (out.info["kept"][second - 1, 5:] == 1).all()
    cor = run(LineReference([5, 6]), out)
    assert cor.valid[near, :5].all()
    for j in range(2):
        assert len(bursts[j]) == 2
        for b, t0 in zip(bursts[j], (40.0, 100.0)):
            # Arrival of the reference point on the receiver's counter
            # (t = tau - beta(tau)); no channel filter in this simulation.
            t = t0 + b.ref_offset_s
            tau = t
            for _ in range(3):
                tau = t + beta(tau)
            assert b.ref_sample / FS == pytest.approx(tau, abs=5 * b.sigma_s(FS))


def test_steered_receiver_streams():
    rng = np.random.default_rng(4)
    beta = lambda tau: 1e-6 * tau
    tones, beacons, _ = _station(15, beta, None, rng)
    whole = _receiver(25.0)
    a = Phasors.concatenate([whole.process(tones, beacons), whole.flush()])
    rx = _receiver(25.0)
    cuts = [0, 3, 9000, 40000, 40001, tones[0].size]
    parts = [rx.process([x[p:q] for x in tones], [x[p:q] for x in beacons]) for p, q in zip(cuts[:-1], cuts[1:])]
    b = Phasors.concatenate(parts + [rx.flush()])
    assert np.array_equal(a.valid, b.valid)
    assert np.allclose(a.phasor, b.phasor, equal_nan=True, rtol=0, atol=1e-12)
    assert np.allclose(a.steer_phase, b.steer_phase, rtol=0, atol=1e-9)


def test_steered_receiver_arguments():
    good = CoherentIntegrator(FS, [OFF_W], T, center_hz=5e6, steerable=True)
    code = CarrierTracker(FS, OFF_B, T, center_hz=10.125e6)
    with pytest.raises(ValueError):
        SteeredReceiver([CoherentIntegrator(FS, [OFF_W], T, center_hz=5e6)], [code])
    with pytest.raises(ValueError):
        SteeredReceiver([good], [CarrierTracker(FS, OFF_B, T)])
    with pytest.raises(ValueError):
        SteeredReceiver([CoherentIntegrator(2 * FS, [OFF_W], T, center_hz=5e6, steerable=True)], [code])
    rx = SteeredReceiver([good], [code])
    with pytest.raises(ValueError):
        rx.process([np.zeros(10)], [np.zeros(11)])
