"""The carrier tracker for the beacons (test 2 of the reference-link plan,
first half): plain carriers with a BPSK burst in the last second of each
minute, and identification by BPSK as well."""

import numpy as np
import pytest

from wwvdsp.dsp import Phasors
from wwvdsp.dsp.carrier import CarrierTracker
from wwvdsp.dsp.code import mls
from wwvdsp.sim.samples import Component, burst_envelope, channel_samples, keying_envelope

FS = 8000.0
T = 1.024
N = int(round(FS * T))
F_R = 10.125e6
OFF = 500.0
CHIPS = mls((7, 3))
CHIP_RATE = 128.0


def crystal(ppm=1.0, drift=2e-9):
    """Time error of a crystal ``ppm`` fast with a slow frequency drift."""
    return lambda tau: ppm * 1e-6 * tau + 0.5 * drift / 60 * tau**2


def beacon(seconds, cn0=74.0, beta=None, envelope=None, seed=0, phase=0.3, **kw):
    comps = [Component(1.0, F_R, phase, envelope=envelope)]
    return channel_samples(FS, int(seconds * FS), F_R - OFF, comps, beta=beta,
                           noise_density=10 ** (-cn0 / 10), rng=np.random.default_rng(seed), **kw)


def tracker(**kw):
    kw.setdefault("search_hz", 25.0)
    return CarrierTracker(FS, OFF, T, center_hz=F_R - OFF, **kw)


def mean_cn0(ph, ok):
    """C/N0 from the mean power and mean noise: steadier than a median of
    per-block values over a minute of blocks."""
    return 10 * np.log10(np.mean(ph.amplitude[ok, 0] ** 2) / np.mean(ph.noise_density[ok, 0]))


def phase_error(ph, beta, phase=0.3):
    """Full phase minus the carrier's phase at each valid block centre,
    unwrapped, mean removed."""
    ok = ph.valid[:, 0]
    full = ph.steer_phase[ok, 0] + np.angle(ph.phasor[ok, 0])
    tau = (np.flatnonzero(ok) * N + 0.5 * (N - 1)) / FS
    d = np.unwrap(full - (phase - 2 * np.pi * F_R * beta(tau)))
    return ok, d - d.mean()


def burst_windows(first_s, beta, seconds):
    """Sample windows of the bursts on the receiver's counter (the truth
    that ``BurstTimer`` will provide), padded by a millisecond."""
    out = []
    # Bursts repeat every minute, so one may have started before sample 0.
    for t0 in np.arange(first_s - 60.0 * np.ceil(first_s / 60.0), seconds, 60.0):
        tau = np.arange(0, seconds, 1 / FS)
        if t0 + CHIPS.size / CHIP_RATE < 0:
            continue
        lo = max(np.searchsorted(tau - beta(tau), t0) - 8, 0)
        hi = np.searchsorted(tau - beta(tau), t0 + CHIPS.size / CHIP_RATE) + 8
        out.append((lo, hi))
    return out


# -- tracking -------------------------------------------------------------------


@pytest.mark.parametrize("cn0", [40.0, 74.0])
def test_tracks_at_the_noise_limit(cn0):
    beta = crystal()
    ph = tracker().process(beacon(60, cn0, beta, seed=int(cn0)))
    assert ph.valid[1:, 0].all() and not ph.valid[0, 0]
    ok, d = phase_error(ph, beta)
    sigma = np.median(ph.sigma_phase[ok, 0])
    assert d.std() == pytest.approx(sigma, rel=0.2)
    assert mean_cn0(ph, ok) == pytest.approx(cn0, abs=0.5)
    # The steered carrier follows the crystal: 1 ppm is 10 Hz low at 10 MHz.
    assert ph.info["carrier_hz"][-1, 0] - OFF == pytest.approx(-F_R * 1e-6, abs=0.05)


def test_wide_search_and_no_lock_on_noise():
    # The Ham It Up 10 ppm off at 125 MHz: 1.25 kHz.
    beta = lambda tau: np.zeros_like(tau)
    alpha = lambda tau: 2 * np.pi * 1250.0 * tau
    ph = tracker(search_hz=1400.0).process(beacon(20, 50.0, beta, alpha=alpha))
    assert ph.valid[1:, 0].all()
    assert ph.info["carrier_hz"][-1, 0] - OFF == pytest.approx(1250.0, abs=0.01)
    noise = channel_samples(FS, 30 * N, F_R - OFF, [], noise_density=1e-5, rng=np.random.default_rng(1))
    tr = tracker(search_hz=1400.0)
    assert not tr.process(noise).valid.any() and not tr.locked


# -- bursts and identification ---------------------------------------------------


@pytest.mark.parametrize("first_s", [59.0, 59.5, 3.3])
def test_unknown_bursts_are_rejected_without_a_slip(first_s):
    beta = crystal()
    env = burst_envelope(CHIPS, CHIP_RATE, first_s)
    ph = tracker().process(beacon(130, 74.0, beta, env))
    windows = burst_windows(first_s, beta, 130)
    hit = np.zeros(ph.n_blocks, bool)
    for lo, hi in windows:
        hit[lo // N:(hi - 1) // N + 1] = True
    # Every block the burst touches is invalid, and only those, besides the
    # first; a burst in the first block also spoils acquisition there.
    expected = hit.copy()
    expected[0] = True
    expected[1] |= hit[0]
    assert np.array_equal(~ph.valid[:, 0], expected)
    ok, d = phase_error(ph, beta)
    assert np.abs(d).max() < 5 * np.median(ph.sigma_phase[ok, 0])


def test_blanked_bursts_keep_every_block():
    beta = crystal()
    first_s = 59.3
    env = burst_envelope(CHIPS, CHIP_RATE, first_s)
    tr = tracker()
    for lo, hi in burst_windows(first_s, beta, 130):
        tr.blank(lo, hi)
    ph = tr.process(beacon(130, 74.0, beta, env, seed=2))
    kept = ph.info["kept"][:, 0]
    part = kept < 1
    assert part.sum() == 5
    # Every block with enough left after blanking is valid: the burst before
    # sample 0 leaves 71 % of block 0, the next 91 % and 12 % of its two
    # blocks, the last 50 % and 53 %.
    assert np.array_equal(ph.valid[1:, 0], kept[1:] >= tr.min_kept)
    part &= ph.valid[:, 0]
    ok, d = phase_error(ph, beta)
    sigma = ph.sigma_phase[ok, 0]
    # The blanked blocks report their larger noise, and are right to.
    assert (sigma[part[ok]] > 1.2 * np.median(sigma)).all()
    assert np.std(d / sigma) == pytest.approx(1.0, rel=0.2)
    assert mean_cn0(ph, ok) == pytest.approx(74.0, abs=0.5)


def _bpsk_id(start_s, seconds, rate=31.25, seed=0):
    """Envelope of a BPSK identification: random +1 / -1 bits (unknown to
    the receiver) at ``rate`` per second, +1 outside."""
    bits = 1.0 - 2.0 * np.random.default_rng(seed).integers(0, 2, int(seconds * rate))

    def env(t):
        k = np.floor((np.asarray(t) - start_s) * rate).astype(np.int64)
        inside = (k >= 0) & (k < bits.size)
        return np.where(inside, bits[np.clip(k, 0, bits.size - 1)], 1.0)

    return env


def test_bpsk_identification_is_rejected_without_a_slip():
    # 10 s of identification at 31.25 bit/s, content unknown to the
    # receiver: it reverses sub-blocks as a burst does.
    beta = crystal()
    start = 20.3
    ph = tracker().process(beacon(60, 74.0, beta, _bpsk_id(start, 10.0), seed=3))
    blocks = np.arange(ph.n_blocks)
    touched = ((blocks + 1) * T > start) & (blocks * T < start + 10.0)
    assert not ph.valid[touched, 0].any()
    assert ph.valid[1:, 0][~touched[1:]].all()
    ok, d = phase_error(ph, beta)
    assert np.abs(d).max() < 5 * np.median(ph.sigma_phase[ok, 0])


def test_coasts_through_a_gap_without_a_slip():
    beta = crystal(drift=5e-9)
    env = keying_envelope([(0.0, 20.0), (30.0, 60.0)], rise_s=0.005)
    ph = tracker(max_coast_s=15.0).process(beacon(60, 74.0, beta, env, seed=4))
    gap = (np.arange(ph.n_blocks) * T > 19.5) & ((np.arange(ph.n_blocks) + 1) * T < 30.5)
    assert not ph.valid[gap, 0].any()
    assert ph.valid[30:, 0].all()
    # No slip: the phase picks up where it was. The blocks half keyed
    # either side of the gap measure the phase by extrapolating from their
    # centroid, which under this drift's curvature differs from a full
    # block's average by a few tenths of a milliradian.
    ok, d = phase_error(ph, beta)
    assert np.abs(d).max() < 0.005
    full = ok & (np.abs(np.arange(ph.n_blocks) * T - 25) > 6)
    assert np.std(d[full[ok]]) == pytest.approx(np.median(ph.sigma_phase[ok, 0]), rel=0.3)


# -- streaming and arguments --------------------------------------------------------


def test_streaming_equals_one_shot():
    beta = crystal()
    first_s = 10.4
    x = beacon(25, 60.0, beta, burst_envelope(CHIPS, CHIP_RATE, first_s), seed=5)
    windows = burst_windows(first_s, beta, 25)
    a = tracker()
    for w in windows:
        a.blank(*w)
    whole = a.process(x)
    b = tracker()
    cuts = [0, 7, N + 3, 5 * N, 5 * N + 1, x.size]
    parts = []
    for p, q in zip(cuts[:-1], cuts[1:]):
        if p == 5 * N:
            for w in windows:
                b.blank(*w)
        parts.append(b.process(x[p:q]))
    s = Phasors.concatenate(parts)
    assert np.array_equal(s.valid, whole.valid)
    assert np.allclose(s.phasor, whole.phasor, equal_nan=True, rtol=0, atol=1e-12)
    assert np.allclose(s.steer_phase, whole.steer_phase, rtol=0, atol=1e-9)
    b.flush()
    assert not b.locked


def test_arguments():
    with pytest.raises(ValueError):
        CarrierTracker(FS, OFF, 0.0001)
    with pytest.raises(ValueError):
        CarrierTracker(FS, OFF, T, search_hz=FS)
    with pytest.raises(ValueError):
        tracker().process(np.zeros((2, 2)))
    with pytest.raises(ValueError):
        CarrierTracker(FS, OFF, T, search_hz=1.0).process(np.zeros(N))
