"""TID velocity by gradient plus Doppler (report, Section 5.2), checked on a
simulated pattern drifting over the array.

Each station sees the pattern at its path midpoint, which moves half as far
as the station: phi_i(t) = F(m_i - V t), m_i = (tx + rx_i) / 2."""

import numpy as np
import pytest

from wwvdsp.tid import tid_velocity, wave_vector

DT = 1.0
HOURS = 6
TX = np.array([-1.5e6, 0.0])                        # transmitter far to the west
ARRAY_15KM = np.array([[0.0, 0.0], [15e3, 0.0], [5e3, 12e3]])
ARRAY_L = np.array([[0.0, 0.0], [40.0, 0.0], [0.0, 40.0]])


def plane(az_deg, wavelength_m):
    a = np.radians(az_deg)
    return 2 * np.pi / wavelength_m * np.array([np.sin(a), np.cos(a)])


def simulate(rx, v, waves, noise_rad=0.0, seed=0):
    """Phases (n, 3) of a frozen pattern sum_j A_j cos(k_j . x + p_j)
    drifting at ``v``; ``waves`` is a list of (A, k, p)."""
    t = np.arange(int(HOURS * 3600 / DT)) * DT
    mid = (TX + rx) / 2
    phi = np.zeros((t.size, 3))
    for amp, k, p in waves:
        x = mid[None, :, :] - t[:, None, None] * np.asarray(v)[None, None, :]
        phi += amp * np.cos(x @ k + p)
    rng = np.random.default_rng(seed)
    return phi + noise_rad * rng.standard_normal(phi.shape)


def test_a_drifting_pattern_gives_its_velocity():
    # Two waves in different directions, frozen, drifting at V: the full V.
    v = np.array([80.0, -60.0])
    waves = [(300.0, plane(0, 200e3), 0.3), (200.0, plane(90, 150e3), 1.1)]
    r = tid_velocity(simulate(ARRAY_15KM, v, waves), ARRAY_15KM, DT)
    assert not r.planar
    assert r.v == pytest.approx(v, rel=0.03)
    assert np.all(r.sigma_v < 0.05 * np.hypot(*v))


def test_a_single_plane_wave_gives_its_phase_velocity():
    # The report's example: 200 km wavelength, 30 min, 111 m/s, here
    # travelling 30 degrees east of north.
    k = plane(30, 200e3)
    v = 111.1 * k / np.hypot(*k)
    r = tid_velocity(simulate(ARRAY_15KM, v, [(360.0, k, 0.0)]), ARRAY_15KM, DT)
    assert r.planar
    assert r.phase_speed == pytest.approx(111.1, rel=0.03)
    assert r.azimuth_deg == pytest.approx(30.0, abs=2.0)
    kk, lam = wave_vector(r.v, 1800.0)
    assert lam == pytest.approx(200e3, rel=0.03)
    assert np.degrees(np.arctan2(kk[0], kk[1])) == pytest.approx(30.0, abs=2.0)


def test_small_array_with_noise_offsets_drifts_and_a_gap():
    # Option A: 40 m baselines. Per-station constant offsets and slow
    # drifts (calibration, clocks) are outside the band; white phase noise
    # of 11 mrad per second (3.5 mrad in 10 s, the report's figure). The
    # gap is not filled: it cuts the record, and the piece before it is too
    # short for the band and is skipped.
    # Seen periods: 200 km / 120 m/s = 28 min, 120 km / 50 m/s = 40 min.
    v = np.array([-120.0, 50.0])
    waves = [(300.0, plane(270, 200e3), 0.0), (250.0, plane(0, 120e3), 2.0)]
    phi = simulate(ARRAY_L, v, waves, noise_rad=0.011, seed=1)
    t = np.arange(phi.shape[0]) * DT
    phi += np.array([1.0, -7.0, 40.0]) + np.outer(t, [1e-4, -3e-4, 2e-4])
    phi[5000:5030, 1] = np.nan
    r = tid_velocity(phi, ARRAY_L, DT)
    assert r.v == pytest.approx(v, rel=0.1)


def test_speed_scales_with_the_symmetry_factor():
    v = np.array([80.0, -60.0])
    waves = [(300.0, plane(0, 200e3), 0.3), (200.0, plane(90, 150e3), 1.1)]
    phi = simulate(ARRAY_15KM, v, waves)
    a = tid_velocity(phi, ARRAY_15KM, DT)
    b = tid_velocity(phi, ARRAY_15KM, DT, symmetry=1.0)
    assert b.v == pytest.approx(2 * a.v)
    assert b.azimuth_deg == pytest.approx(a.azimuth_deg)


def test_the_band_selects_one_tid():
    # Two drifting patterns, seen at periods of 36 and 55 min (slow) and of
    # 4 and 8 min (fast): each band gives its own velocity. The fast one's
    # 10 km waves need the small array (the gradient must be linear across
    # it).
    va, vb = np.array([100.0, 0.0]), np.array([0.0, -40.0])
    pa = simulate(ARRAY_L, va, [(300.0, plane(80, 210e3), 0.0), (200.0, plane(140, 210e3), 1.0)])
    pb = simulate(ARRAY_L, vb, [(20.0, plane(170, 10e3), 0.5), (15.0, plane(120, 10e3), 0.2)])
    slow = tid_velocity(pa + pb, ARRAY_L, DT, band_s=(1200.0, 5400.0))
    fast = tid_velocity(pa + pb, ARRAY_L, DT, band_s=(120.0, 600.0))
    assert slow.v == pytest.approx(va, abs=5.0)
    assert fast.v == pytest.approx(vb, abs=3.0)


def test_explained_marks_how_well_one_drift_fits():
    # One pattern drifting at V: the fitted drift accounts for the Doppler.
    v = np.array([80.0, -60.0])
    waves = [(300.0, plane(0, 200e3), 0.3), (200.0, plane(90, 150e3), 1.1)]
    one = tid_velocity(simulate(ARRAY_15KM, v, waves), ARRAY_15KM, DT)
    assert one.explained > 0.99
    resid = one.dphidt + 2.0 * one.gradient @ one.v
    assert one.explained == pytest.approx(1 - resid @ resid / (one.dphidt @ one.dphidt))
    k = plane(30, 200e3)
    wave = tid_velocity(simulate(ARRAY_15KM, 111.1 * k / np.hypot(*k), [(360.0, k, 0.0)]), ARRAY_15KM, DT)
    assert wave.planar and wave.explained > 0.99

    # Two patterns with different velocities in one band: no single V fits.
    pa = simulate(ARRAY_15KM, [100.0, 0.0], [(300.0, plane(80, 210e3), 0.0), (200.0, plane(140, 210e3), 1.0)])
    pb = simulate(ARRAY_15KM, [0.0, -40.0], [(300.0, plane(170, 100e3), 0.5), (200.0, plane(120, 90e3), 0.2)])
    two = tid_velocity(pa + pb, ARRAY_15KM, DT)
    assert 0.5 < two.explained < 0.9

    # Nothing drifting: each station wanders on its own. Not 0, but about
    # the two fitted components over the independent values in the record
    # (2 x 3 h x 1.48 mHz = 32).
    n = int(HOURS * 3600 / DT)
    nothing = [tid_velocity(np.cumsum(np.random.default_rng(seed).standard_normal((n, 3)), axis=0),
                            ARRAY_15KM, DT).explained for seed in range(10)]
    assert all(0 <= e < 0.35 for e in nothing) and np.mean(nothing) < 0.15


def test_the_band_pass_can_be_switched_off():
    # Off, constant offsets (here a different number of cycles at each
    # station) are still removed, and a single drifting pattern still gives
    # its V, from shorter pieces.
    v = np.array([80.0, -60.0])
    waves = [(300.0, plane(0, 200e3), 0.3), (200.0, plane(90, 150e3), 1.1)]
    phi = simulate(ARRAY_15KM, v, waves) + 2 * np.pi * np.array([3.0, -11.0, 40.0])
    off = tid_velocity(phi, ARRAY_15KM, DT, bandpass=False)
    on = tid_velocity(phi, ARRAY_15KM, DT)
    assert off.v == pytest.approx(v, rel=0.03)
    assert off.time_s.size > on.time_s.size              # nothing trimmed
    short = tid_velocity(phi[:2 * 3600], ARRAY_15KM, DT, bandpass=False)
    assert short.v == pytest.approx(v, rel=0.05)
    with pytest.raises(ValueError):
        tid_velocity(phi[:2 * 3600], ARRAY_15KM, DT)    # too short for the band

    # But slow drifts between stations (here 0.3 and 0.16 mHz, clock
    # residuals) stay in and bias it, by 13 %, far outside its sigma: an
    # error sigma cannot see. The band-pass removes them.
    t = np.arange(phi.shape[0]) * DT
    drift = phi + np.outer(t, [0.0, 2e-3, -1e-3])
    assert tid_velocity(drift, ARRAY_15KM, DT).v == pytest.approx(v, rel=0.03)
    bad = tid_velocity(drift, ARRAY_15KM, DT, bandpass=False)
    err = np.hypot(*(bad.v - v))
    assert err > 0.1 * np.hypot(*v) and err > 10 * np.hypot(*bad.sigma_v)


def test_arguments():
    phi = np.zeros((HOURS * 3600, 3))
    with pytest.raises(ValueError):
        tid_velocity(phi, np.array([[0, 0], [10e3, 0], [20e3, 0]]), DT)   # parallel
    with pytest.raises(ValueError):
        tid_velocity(phi[:, :2], ARRAY_15KM, DT)
    with pytest.raises(ValueError):
        tid_velocity(phi[:3600], ARRAY_15KM, DT)                         # too short
    with pytest.raises(ValueError):
        tid_velocity(phi, ARRAY_15KM, DT, band_s=(600.0, 300.0))
