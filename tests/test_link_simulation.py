"""The reference-link simulation reproduces the plan's claims (test 1)."""

from dataclasses import replace

import numpy as np
import pytest

pytest.importorskip("scipy")

from wwvdsp.sim.link import (  # noqa: E402
    LinkConfig, correct, errors, evaluate, line_weights, simulate, theory_freq_rms)

HOURS = 2.0


@pytest.fixture(scope="module")
def run():
    cfg = LinkConfig(duration_s=HOURS * 3600, rain_s=(1800.0, 3600.0), seed=1)
    return cfg, *simulate(cfg)


def test_line_weights_reproduce_a_line():
    f_b = np.array([10.125e6, 18.125e6])
    f = np.array([5e6, 15e6, 25e6])
    w1, w2 = line_weights(f_b, f)
    assert np.allclose(w1 + w2, 1)
    a, b = 0.3, 2e-8
    assert np.allclose(w1 * (a + b * f_b[0]) + w2 * (a + b * f_b[1]), a + b * f)


def test_two_beacons_reach_the_thermal_limit(run):
    # Crystals, the Pluto and the Ham It Up are removed block by block:
    # what is left at 5 s is WWV's own noise, at every band, at both stations.
    cfg, base, stations = run
    th = theory_freq_rms(cfg.wwv_cn0, cfg.block_seconds)
    for st in stations:
        ideal, vs_base = evaluate(st, base, correct(st, base), cfg.block_seconds)
        assert ideal.freq_rms_5s == pytest.approx(np.full(5, th), rel=0.08)
        assert np.abs(ideal.bias_hz).max() < 2e-6
        # Against the base's own WWV: two stations' noise, the base's reduced
        # by interpolating it onto the offsite block times (between 1 and
        # 1/sqrt(2) in rms, depending on where the blocks fall).
        r = vs_base.freq_rms_5s / th
        assert (r > 0.95 * np.sqrt(1.5)).all() and (r < 1.05 * np.sqrt(2)).all()


def test_one_beacon_fails_at_the_upconverter_station(run):
    cfg, base, (a, b) = run
    th = theory_freq_rms(cfg.wwv_cn0, cfg.block_seconds)
    one_a = errors(a.time_s, correct(a, base, beacons="one") - a.ideal, cfg.block_seconds)
    one_b = errors(b.time_s, correct(b, base, beacons="one") - b.ideal, cfg.block_seconds)
    # At A a single beacon still removes the crystal...
    assert one_a.freq_rms_5s == pytest.approx(np.full(5, th), rel=0.08)
    # ...at B it leaves the Ham It Up's wander everywhere but at f_R.
    assert one_b.freq_rms_5s[[0, 2, 3, 4]].min() > 100 * th


def test_without_rain_effects_only_noise_is_left():
    cfg = LinkConfig(duration_s=HOURS * 3600, rain_s=(1800.0, 3600.0), seed=2, soil_delay_s=0.0)
    cfg = replace(cfg, transmitter=replace(cfg.transmitter, azimuth_wet=0.0))
    base, stations = simulate(cfg)
    floor = np.sqrt(1 / (2 * 10 ** (cfg.wwv_cn0 / 10) * cfg.block_seconds)) / np.sqrt(300 / cfg.block_seconds)
    for st in stations:
        e = errors(st.time_s, correct(st, base) - st.ideal, cfg.block_seconds)
        # Transmitter drift, both clocks, chain flat and delay parts all gone;
        # chain and base-antenna curvature stay well under a milliradian.
        assert e.slow_phase_rms.max() < 2 * floor


def test_skipping_the_base_leaves_the_transmitter(run):
    cfg, base, stations = run
    for st in stations:
        with_base = errors(st.time_s, correct(st, base) - st.ideal, cfg.block_seconds)
        without = errors(st.time_s, correct(st, None) - st.ideal, cfg.block_seconds)
        assert (without.slow_phase_rms > 10 * with_base.slow_phase_rms).all()
