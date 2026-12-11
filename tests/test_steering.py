"""Tone steering: the steerable integrator, ClockSteer, and the offsite
front end that ties them to the beacon trackers."""

import numpy as np
import pytest

from wwvdsp.dsp import CoherentIntegrator, Phasors, run
from wwvdsp.dsp.burst import BurstTimer
from wwvdsp.dsp.carrier import CarrierTracker
from wwvdsp.dsp.code import mls
from wwvdsp.dsp.phasors import STEER_PHASE
from wwvdsp.dsp.receiver import SteeredReceiver, block_starts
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


def test_clock_steer_window_does_not_depend_on_rounding():
    # 1 s blocks and a 4 s window: the block 4 s back is exactly on the
    # window's edge. The same blocks with their times moved by a fraction
    # of a sample must give the same frequencies, from 4 blocks each time.
    n = 40
    rng = np.random.default_rng(3)
    phase = 2 * np.pi * np.cumsum(rng.normal(-11.0, 0.05, (n, 2)), axis=0)
    base = (np.arange(n) + 0.5) * 1.0 - 0.5 / 50000
    out = []
    for shift in (0.0, 58 / 50000, 1e-3, 0.1, 1 / 3, 1234.5678):
        ph = Phasors(base + shift, np.ones((n, 2), dtype=complex), np.full((n, 2), 1e-7), 1.0, np.zeros(2), 1.0,
                     info={STEER_PHASE: phase}, center_hz=F_BEACON)
        cs = ClockSteer(window_s=4.0)
        dev = []
        for i in range(n):
            cs.update(ph.blocks(slice(i, i + 1)))
            assert cs._t[0].size == min(i + 1, 4)
            dev.append(cs.beacon_deviation_hz() if cs.ready else np.full(2, np.nan))
        out.append(np.array(dev))
    for d in out[1:]:
        assert np.allclose(d, out[0], rtol=0, atol=1e-6, equal_nan=True)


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


def test_burst_times_count_the_dropped_samples():
    # The WWV channels start 3 samples after the beacons, so the receiver
    # drops the first 3 beacon samples. The burst times must still be
    # positions in the beacon samples as given: 3 more than from a receiver
    # that is handed the beacons already cut.
    rng = np.random.default_rng(6)
    beta = lambda tau: 1e-6 * tau
    tones, beacons, _ = _station(70, beta, None, rng)
    tones = [x[3:] for x in tones]

    def receiver(**starts):
        return SteeredReceiver(
            [CoherentIntegrator(FS, [OFF_W], T, center_hz=f - OFF_W, steerable=True) for f in F_WWV],
            [CarrierTracker(FS, OFF_B, T, center_hz=f - OFF_B, search_hz=25.0) for f in F_BEACON],
            bursts=[BurstTimer(FS, c, carrier_hz=OFF_B) for c in SEQUENCES], **starts)

    cut = receiver()
    a = cut.process(tones, [x[3:] for x in beacons])
    rx = receiver(tone_start_s=[3 / FS] * 5, beacon_start_s=[0.0] * 2)
    assert rx.tone_skip == [0] * 5 and rx.beacon_skip == [3, 3]
    b = rx.process(tones, beacons)
    assert np.array_equal(a.valid, b.valid)
    assert np.allclose(b.time_s, a.time_s + 3 / FS, rtol=0, atol=1e-12)
    for got, ref in zip(rx.pop_bursts(), cut.pop_bursts()):
        assert len(got) == len(ref) == 1
        assert got[0].ref_sample == pytest.approx(ref[0].ref_sample + 3, abs=1e-9)
        # Against the truth: the burst at 40 s on the receiver's counter
        # (t = tau - beta(tau)), which starts at the beacons' first sample.
        t = 40.0 + got[0].ref_offset_s
        tau = t
        for _ in range(3):
            tau = t + beta(tau)
        assert got[0].ref_sample / FS == pytest.approx(tau, abs=5 * got[0].sigma_s(FS))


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
    with pytest.raises(ValueError):   # another block duration
        SteeredReceiver([CoherentIntegrator(FS, [OFF_W], 2 * T, center_hz=5e6, steerable=True)], [code])
    with pytest.raises(ValueError):   # another epoch
        SteeredReceiver([CoherentIntegrator(FS, [OFF_W], T, center_hz=5e6, steerable=True, epoch_s=1.0)], [code])
    with pytest.raises(ValueError):   # one start time for two channels
        SteeredReceiver([good, good], [code], tone_start_s=[0.0])
    rx = SteeredReceiver([good], [code])
    with pytest.raises(ValueError):
        rx.process([np.zeros(10)], [])
    # Unequal amounts wait for the rest, but not two blocks' worth.
    assert rx.process([np.zeros(10)], [np.zeros(11)]).n_blocks == 0
    with pytest.raises(ValueError):
        rx.process([np.zeros(2 * N)], [np.zeros(0)])


# -- times left out by hand -------------------------------------------------------


def _station_with_a_jump(seconds, beta, rng, jump_hz=30.0, start_s=30.0, wwv_cn0=45.0, beacon_cn0=72.0):
    """As ``_station`` without bursts, but both beacons run ``jump_hz`` high
    for one second from ``start_s``: a whole number of cycles, so the
    carriers come back with the phase they would have had."""
    n = int(seconds * FS)
    wwv_phase = [(lambda t, k=k: 0.5 * np.sin(2 * np.pi * t / (30 + 7 * k) + k)) for k in range(5)]
    tones = [channel_samples(FS, n, f - OFF_W, [Component(1.0, f, wwv_phase[k])], beta=beta,
                             noise_density=10 ** (-wwv_cn0 / 10), rng=rng) for k, f in enumerate(F_WWV)]
    jump = [(lambda t, j=j: 0.7 * j + 2 * np.pi * jump_hz * np.clip(t - start_s, 0.0, 1.0)) for j in range(2)]
    beacons = [channel_samples(FS, n, f - OFF_B, [Component(1.0, f, jump[j])], beta=beta,
                               noise_density=10 ** (-beacon_cn0 / 10), rng=rng) for j, f in enumerate(F_BEACON)]
    return tones, beacons, wwv_phase


@pytest.mark.parametrize("margin", [0.0, 0.5])
def test_skip_times_keeps_a_beacon_jump_out(margin):
    # The beacons jump from 30.0 to 31.0 s, which is the last 70 % of block
    # 29 and the first 27 % of block 30.
    rng = np.random.default_rng(3)
    beta = lambda tau: 1e-6 * tau
    tones, beacons, wwv_phase = _station_with_a_jump(45, beta, rng)
    rx = _receiver(25.0)
    rx.skip_times([(30.0, 31.0)], margin_s=margin)
    out = Phasors.concatenate([rx.process(tones, beacons), rx.flush()])
    kept = out.info["kept"][:, 5:]
    untouched = np.ones(out.n_blocks, bool)
    if margin == 0.0:
        # Both blocks keep enough: they stay valid, measured from the rest.
        untouched[[29, 30]] = False
        assert np.allclose(kept[29], (240000 - 29 * N) / N) and np.allclose(kept[30], (31 * N - 248000) / N)
        lost = []
    else:
        # 29.5 to 31.5 s: block 28 loses its end, 29 everything, 30 all but 24 %.
        untouched[[28, 29, 30]] = False
        assert np.allclose(kept[28], (236000 - 28 * N) / N) and (kept[29] == 0).all()
        assert np.allclose(kept[30], (31 * N - 252000) / N)
        lost = [29, 30]
    assert (kept[untouched] == 1).all()
    expect = np.arange(out.n_blocks) >= 4
    expect[lost] = False
    assert (out.valid[4:, 5:] == expect[4:, None]).all()
    # The WWV channels are not blanked, and the steering holds through.
    assert out.valid[4:, :5].all()
    cor = run(LineReference([5, 6]), out)
    ok = cor.valid[:, :5].all(axis=1)
    assert np.array_equal(ok[4:], expect[4:])
    tau_b = (np.flatnonzero(ok)[:, None] * N + np.arange(N)) / FS
    for k in range(5):
        truth = np.angle(np.mean(np.exp(1j * wwv_phase[k](tau_b - beta(tau_b))), axis=1))
        d = np.unwrap(np.angle(cor.phasor[ok, k]) - truth)
        d -= d.mean()
        assert d.std() == pytest.approx(np.median(cor.sigma_phase[ok, k]), rel=0.3)


def test_skip_times_are_on_the_shared_timescale():
    # The WWV channels start 3 samples after the beacons, so the receiver
    # drops the first 3 beacon samples: sample k that a tracker counts is
    # (3 + k) / FS after the epoch.
    epoch = 1_800_000_000.0
    rng = np.random.default_rng(8)
    tones, beacons, _ = _station(15, lambda tau: 1e-6 * tau, None, rng)
    tones = [x[3:] for x in tones]
    rx = SteeredReceiver(
        [CoherentIntegrator(FS, [OFF_W], T, center_hz=f - OFF_W, steerable=True, epoch_s=epoch) for f in F_WWV],
        [CarrierTracker(FS, OFF_B, T, center_hz=f - OFF_B, search_hz=25.0, epoch_s=epoch) for f in F_BEACON],
        tone_start_s=[3 / FS] * 5, beacon_start_s=[0.0] * 2)
    rx.skip_times([(10.0, 11.0)])                       # not on the shared timescale: long past
    rx.skip_times([(epoch + 10.0, epoch + 11.0), (epoch - 5.0, epoch - 1.0), (epoch - 1.0, epoch + 0.5)])
    rx.skip_times([])
    blanked = np.zeros(15 * N, bool)
    blanked[80000 - 3:88000 - 3] = True
    blanked[:4000 - 3] = True

    def kept(out):
        assert out.n_blocks == 14
        assert np.allclose(out.abs_time_s[0], epoch + 3 / FS + 0.5 * (N - 1) / FS, rtol=0, atol=1e-6)
        return out.info["kept"][:, 5:]

    expect = 1 - blanked[:14 * N].reshape(14, N).mean(axis=1)
    first = kept(Phasors.concatenate([rx.process(tones, beacons), rx.flush()]))
    assert np.allclose(first, expect[:, None], rtol=0, atol=1e-12)
    assert (expect < 1).sum() == 3
    # The spans are still there after the flush.
    again = kept(rx.process(tones, beacons))
    assert np.array_equal(first, again)


def test_skip_times_arguments():
    good = CoherentIntegrator(FS, [OFF_W], T, center_hz=5e6, steerable=True)
    tracker = CarrierTracker(FS, OFF_B, T, center_hz=10.125e6)
    rx = SteeredReceiver([good], [tracker])
    with pytest.raises(ValueError):
        rx.skip_times([(3.0, 3.0)])
    with pytest.raises(ValueError):
        rx.skip_times([(3.0, np.inf)])
    with pytest.raises(ValueError):
        rx.skip_times([(3.0, 4.0)], margin_s=-0.1)

    class NoBlank:
        """A beacon channel that cannot blank."""
        sample_rate, block_len, block_seconds = tracker.sample_rate, tracker.block_len, tracker.block_seconds
        epoch_s, center_hz = tracker.epoch_s, tracker.center_hz

    with pytest.raises(ValueError):
        SteeredReceiver([good], [NoBlank()]).skip_times([(3.0, 4.0)])


# -- channels at different sample rates -------------------------------------------


def test_block_starts():
    # Same rate, same start: nothing to drop.
    assert block_starts([0.0, 0.0], [8000.0, 8000.0], [8192, 8192]) == ([0, 0], 0.0)
    # 9.6 kSPS made from 48 kSPS by averaging 5: its sample 0 is centred on
    # sample 2 of the fast channel, and the block centres already coincide.
    skip, miss = block_starts([2 / 48000, 0.0], [9600.0, 48000.0], [9600, 48000])
    assert skip == [0, 0] and miss < 1e-12
    # Station A: 16 kSPS sample 0 is at 48 kSPS sample 38 (a 77-tap filter).
    # The fast channel drops 37, with 1 s blocks and with 1.024 s blocks.
    skip, miss = block_starts([38 / 48000, 0.0], [16000.0, 48000.0], [16000, 48000])
    assert skip == [0, 37] and miss < 1e-12
    skip, miss = block_starts([38 / 48000, 0.0], [16000.0, 48000.0], [16384, 49152])
    assert skip == [0, 37] and miss < 1e-12
    # Station B: 10 kSPS sample 0 is at 50 kSPS sample 60. The fast channel
    # starts 58 samples late; one that starts late already drops less.
    skip, miss = block_starts([60 / 50000, 0.0], [10000.0, 50000.0], [10000, 50000])
    assert skip == [0, 58] and miss < 1e-12
    skip, miss = block_starts([60 / 50000, 0.0, 30 / 50000], [10000.0, 50000.0, 50000.0], [10000, 50000, 50000])
    assert skip == [0, 58, 28] and miss < 1e-12
    # The slow channel's centre is 12 fast samples early: it drops 3 of its
    # own (15 fast samples), and the fast channel the other 3.
    skip, miss = block_starts([0.0, 10 / 50000], [10000.0, 50000.0], [10000, 50000])
    assert skip == [3, 3] and miss < 1e-12
    # Divide by 6 with equal starts: the centres stay half a fast sample apart.
    with pytest.raises(ValueError, match="10.417 us"):
        block_starts([0.0, 0.0], [8000.0, 48000.0], [8000, 48000])
    skip, miss = block_starts([0.0, 0.0], [8000.0, 48000.0], [8000, 48000], atol_s=20e-6)
    assert skip[0] == 1 and skip[1] in (3, 4) and miss == pytest.approx(0.5 / 48000)
    with pytest.raises(ValueError):
        block_starts([0.0], [8000.0, 48000.0], [8000, 48000])


@pytest.mark.parametrize("fs_beacon, r, lead", [(48000.0, 3, 37), (48000.0, 5, 0), (50000.0, 5, 58)])
def test_steered_receiver_with_wwv_at_a_lower_rate_than_the_beacons(fs_beacon, r, lead):
    # The WWV channels at a third or a fifth of the beacons' rate must give
    # what they give at the beacons' rate. They carry no noise here, so the
    # two runs can be compared closely; the beacons, and so the steering, are
    # the same samples in both. The slow channels are the fast ones averaged
    # in groups of ``r`` from sample ``lead``: slow sample 0 is centred on
    # fast sample ``lead + (r - 1) / 2``. r = 3 with lead = 37 is station A's
    # layout (48 and 16 kSPS, the WWV filter 38 fast samples late); r = 5 with
    # lead = 58 is station B's (50 and 10 kSPS, 60 fast samples late). In
    # both the receiver has to drop the first ``lead`` samples of the beacons.
    rng = np.random.default_rng(7)
    seconds, block_s, mid = 30, 1.0, (r - 1) // 2
    fs_wwv = fs_beacon / r
    n = int(seconds * fs_beacon) + lead
    # The Pluto 2 ppm slow, the upconverter 1.25 kHz off with a wandering phase.
    beta = lambda tau: -2e-6 * tau
    alpha = lambda tau: 2 * np.pi * 1250.0 * tau + 3.0 * np.sin(2 * np.pi * tau / 20)
    f_wwv = F_WWV[:3]
    wwv_phase = [(lambda t, k=k: 0.5 * np.sin(2 * np.pi * t / (30 + 7 * k) + k)) for k in range(3)]
    fast = [channel_samples(fs_beacon, n, f - OFF_W, [Component(1.0, f, wwv_phase[k])], beta=beta, alpha=alpha)
            for k, f in enumerate(f_wwv)]
    slow = [x[lead:].reshape(-1, r).mean(axis=1) for x in fast]
    beacons = [channel_samples(fs_beacon, n, f - OFF_B, [Component(1.0, f, 0.7 * j)], beta=beta, alpha=alpha,
                               noise_density=10 ** -7.2, rng=rng) for j, f in enumerate(F_BEACON)]

    def receiver(fs, **starts):
        return SteeredReceiver(
            [CoherentIntegrator(fs, [OFF_W], block_s, center_hz=f - OFF_W, steerable=True) for f in f_wwv],
            [CarrierTracker(fs_beacon, OFF_B, block_s, center_hz=f - OFF_B, search_hz=1400.0) for f in F_BEACON],
            **starts)

    # Equal rates, every channel from sample ``lead``.
    same = receiver(fs_beacon)
    assert same.skip == [0] * 5
    a = same.process([x[lead:] for x in fast], [x[lead:] for x in beacons])
    # Mixed rates, the channels as a recorder gives them, in uneven pieces.
    mixed = receiver(fs_wwv, tone_start_s=[(lead + mid) / fs_beacon] * 3, beacon_start_s=[0.0] * 2)
    assert mixed.tone_skip == [0] * 3 and mixed.beacon_skip == [lead] * 2
    cuts = [0, 7, 9000, 123456, n]
    b = Phasors.concatenate([mixed.process([x[p // r:q // r] for x in slow], [x[p:q] for x in beacons])
                             for p, q in zip(cuts[:-1], cuts[1:])])

    assert a.n_blocks == b.n_blocks == seconds and a.n_tones == b.n_tones == 5
    assert np.array_equal(a.valid, b.valid) and a.valid[4:].all()
    assert np.allclose(b.rf_hz, a.rf_hz) and b.block_seconds == a.block_seconds
    # Block centres, counted from the first sample given to each receiver.
    assert np.allclose(a.time_s, (np.arange(seconds) + 0.5) * block_s - 0.5 / fs_beacon, rtol=0, atol=1e-12)
    assert np.allclose(b.time_s, a.time_s + lead / fs_beacon, rtol=0, atol=1e-12)
    # The beacons are the same samples in the same blocks.
    assert np.allclose(b.phasor[:, 3:], a.phasor[:, 3:], rtol=0, atol=1e-12, equal_nan=True)
    assert np.allclose(b.steer_phase[:, 3:], a.steer_phase[:, 3:], rtol=0, atol=1e-9)
    # WWV: the full phase (steering plus residual) is the same but for a
    # constant, ``mid`` fast samples of the channel's offset frequency, because
    # the slow channel counts its offset tone from its own first sample.
    ok = a.valid[:, :3].all(axis=1)
    full_a = a.steer_phase[ok, :3] + np.angle(a.phasor[ok, :3])
    full_b = b.steer_phase[ok, :3] + np.angle(b.phasor[ok, :3])
    d = np.angle(np.exp(1j * (full_b - full_a - 2 * np.pi * OFF_W * mid / fs_beacon)))
    assert np.abs(d).max() < 1e-6
    # The amplitude is that of the average of five at the tone's frequency
    # in the channel (offset, upconverter error and clock error).
    f_in = OFF_W + 1250.0 + 2e-6 * f_wwv
    gain = np.sin(np.pi * f_in * r / fs_beacon) / (r * np.sin(np.pi * f_in / fs_beacon))
    assert np.allclose(np.abs(b.phasor[ok, :3]) / np.abs(a.phasor[ok, :3]), gain, rtol=1e-3)
    # And the reference stage sees the same WWV phases.
    ca, cb = run(LineReference([3, 4]), a), run(LineReference([3, 4]), b)
    assert np.array_equal(ca.valid, cb.valid)
    ok = ca.valid[:, :3].all(axis=1)
    d = np.angle(cb.phasor[ok, :3] / ca.phasor[ok, :3])
    assert np.abs(d - d.mean(axis=0)).max() < 1e-6
