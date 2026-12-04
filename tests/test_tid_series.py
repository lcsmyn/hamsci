"""Station phase series, their alignment, and splitting at segment breaks."""

import numpy as np
import pytest

from wwvdsp.dsp import KalmanDoppler, run
from wwvdsp.dsp.phasors import STEER_PHASE, Phasors
from wwvdsp.tid import align, pieces, station_phase, tid_velocity
from test_tid_velocity import ARRAY_15KM, DT, plane, simulate

T = 1.024


def phasors_of(phase, epoch_s=0.0, cn0=45.0, seed=0):
    """Block phasors with the given true phase, rad."""
    n = phase.size
    t = (np.arange(n) + 0.5) * T
    n0 = np.full((n, 1), 10 ** (-cn0 / 10))
    rng = np.random.default_rng(seed)
    noise = np.sqrt(n0 / T / 2) * (rng.standard_normal((n, 1)) + 1j * rng.standard_normal((n, 1)))
    return Phasors(t, np.exp(1j * phase)[:, None] + noise, n0, 1 / T, np.zeros(1), T, epoch_s=epoch_s)


def tid_phase(n):
    t = (np.arange(n) + 0.5) * T
    return 2 * np.pi * 0.1 * 1200 / (2 * np.pi) * (1 - np.cos(2 * np.pi * t / 1200))


def whole_cycles_apart(a, b):
    d = (a - b) / (2 * np.pi)
    return np.abs(d - np.round(d)).max() < 0.05 and np.ptp(np.round(d)) == 0


# -- one station -------------------------------------------------------------------


def test_station_phase_from_the_kalman_filter_keeps_its_segments():
    n = 3000
    truth = tid_phase(n)
    ph = phasors_of(truth)
    valid = ph.valid.copy()
    valid[1000:1600] = False                 # 10 min: the track is lost
    out = run(KalmanDoppler(), ph.replace(valid=valid))
    t, phase, seg = station_phase(out, 0)
    assert np.array_equal(t, out.abs_time_s)
    assert (seg[:1000] == 0).all() and (seg[1600:] == 1).all()
    assert np.isnan(phase[seg < 0]).all()
    # Compared where phases were measured (the filter coasts a little into
    # the gap, drifting as it should).
    for s in (0, 1):
        rows = (seg == s) & valid[:, 0]
        assert whole_cycles_apart(phase[rows], truth[rows])


def test_station_phase_without_the_filter_breaks_at_every_gap():
    n = 400
    truth = tid_phase(n)
    ph = phasors_of(truth)
    # Steered: the steering phase carries most of it, in full, and the
    # residual moves slowly.
    steer = (0.9 * truth + 2 * np.pi * 3.3e-4 * ph.time_s)[:, None]
    z = ph.phasor * np.exp(-1j * steer)
    valid = ph.valid.copy()
    valid[200] = False
    z[200] = np.nan
    ph = ph.replace(phasor=z, valid=valid, info={STEER_PHASE: steer})
    _, phase, seg = station_phase(ph, 0)
    assert (seg[:200] == 0).all() and seg[200] == -1 and (seg[201:] == 1).all()
    for s in (0, 1):
        assert whole_cycles_apart(phase[seg == s], truth[seg == s])


# -- several stations ------------------------------------------------------------------


def test_align_puts_stations_on_one_grid():
    truth = tid_phase(100)
    a = phasors_of(truth[:80])
    b = phasors_of(truth[10:], epoch_s=10 * T)            # starts 10 blocks later
    c = phasors_of(truth[:50], epoch_s=0.1 * T)           # within a quarter block
    t, phases, segs = align([a, b, c], 0)
    assert t.size == 100 and t[0] == pytest.approx(0.5 * T)
    assert np.isnan(phases[80:, 0]).all() and np.isfinite(phases[:80, 0]).all()
    assert np.isnan(phases[:10, 1]).all() and (segs[:10, 1] == -1).all()
    assert np.isnan(phases[50:, 2]).all()
    with pytest.raises(ValueError):
        align([a, phasors_of(truth, epoch_s=0.5 * T)], 0)


def test_pieces_split_at_gaps_and_segment_changes():
    phases = np.zeros((12, 3))
    segs = np.zeros((12, 3), dtype=int)
    phases[3, 1] = np.nan                    # a gap at one station
    segs[7:, 2] = 1                          # a new segment at another
    segs[:, 0] = 5                           # segment numbers need not agree
    assert pieces(phases, segs) == [slice(0, 3), slice(4, 7), slice(7, 12)]
    assert pieces(phases) == [slice(0, 3), slice(4, 12)]


def test_velocity_across_a_segment_break():
    # 12 h; station 1 loses its track for 10 min at 6 h and comes back off
    # by 7 cycles plus the phase it had. Split at the break, the two halves
    # give V; joined across it, the jump is a false Doppler at one station.
    import test_tid_velocity as tv
    old, tv.HOURS = tv.HOURS, 12
    try:
        v = np.array([80.0, -60.0])
        waves = [(300.0, plane(0, 200e3), 0.3), (200.0, plane(90, 150e3), 1.1)]
        phi = simulate(ARRAY_15KM, v, waves)
    finally:
        tv.HOURS = old
    n = phi.shape[0]
    brk, gap = n // 2, 600
    segs = np.zeros((n, 3), dtype=int)
    segs[brk:, 1] = 1
    segs[brk:brk + gap, 1] = -1
    jumped = phi.copy()
    jumped[brk:, 1] += 2 * np.pi * 7.0 + 2.1
    jumped[brk:brk + gap, 1] = np.nan
    r = tid_velocity(jumped, ARRAY_15KM, DT, segments=segs)
    err = np.hypot(*(r.v - v)) / np.hypot(*v)
    assert err < 0.02                                    # 1.0 %
    # Joined across the break (as the old interpolation did): 6.6 % off,
    # growing with the jump (12 % for 30 cycles).
    joined = jumped.copy()
    ok = np.isfinite(joined[:, 1])
    joined[:, 1] = np.interp(np.arange(n), np.flatnonzero(ok), joined[ok, 1])
    bad = tid_velocity(joined, ARRAY_15KM, DT)
    assert np.hypot(*(bad.v - v)) / np.hypot(*v) > 5 * err


def test_too_short_pieces_are_an_error():
    phi = np.zeros((4 * 3600, 3))
    phi[2 * 3600] = np.nan                   # two pieces of 2 h: both too short
    with pytest.raises(ValueError):
        tid_velocity(phi, ARRAY_15KM, DT)
