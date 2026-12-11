"""The tick timer (docs/plans/reflection_height_and_band_lag.md, Section 1.2).

The channel is simulated in the time domain by ``sim.samples``: a carrier
with Doppler, amplitude-modulated by the ticks at a known delay, sampled
directly (the timer's replica is built in the frequency domain, so the two
paths are independent; the unfiltered tick aliases a little, which is the
0.05 us seen without noise)."""

import numpy as np
import pytest

from wwvdsp.dsp import CoherentIntegrator, Phasors, PilotReference, TickTimer
from wwvdsp.dsp import tick as T
from wwvdsp.dsp.tick import tick_spectrum
from wwvdsp.sim.samples import Component, channel_samples, pilot_pair, tick_envelope

F = 10e6
FIRST = 0.3057           # transmit time of a tick; its second of the minute is 1
EPOCH = 0.7              # so that round(EPOCH + arrival) labels the seconds rightly
ENV = tick_envelope(FIRST, first_second=1)


def carrier(doppler=0.3, phase=0.7):
    return lambda t: 2 * np.pi * doppler * t + phase


def wwv(delay=0.0, envelope=ENV, amplitude=1.0, **kw):
    return Component(amplitude, F, carrier(**kw), envelope=envelope, delay_s=delay)


def run(components, seconds, cn0=39.0, seed=0, fs=16000.0, offsets=(0.0,), center=F, epoch=EPOCH,
        chunk_s=8.0, block_s=1.024, change=None, steer=None, **timer_kw):
    """Samples through a ``CoherentIntegrator`` and a ``TickTimer``; the
    phasors that come out. ``change`` alters the integrator's phasors
    before the timer sees them."""
    noise = 0.0 if cn0 is None else 10 ** (-cn0 / 10)
    rng = np.random.default_rng(seed)
    integ = CoherentIntegrator(fs, list(offsets), block_s, epoch_s=epoch, steerable=steer is not None)
    if steer is not None:
        integ.steer(steer)
    timer = TickTimer(fs, **timer_kw)
    total, step, out = int(seconds * fs), int(round(chunk_s * fs)), []
    for start in range(0, total, step):
        x = channel_samples(fs, min(step, total - start), center, components, noise_density=noise, rng=rng,
                            start=start)
        ph = integ.process(x)
        out.append(timer.process(x, ph if change is None else change(ph)))
    out.append(timer.flush())
    return Phasors.concatenate(out)


def stacks(ph, truth=FIRST, column=0):
    """Rows holding a tick time, and the timing errors there, s."""
    rows = np.flatnonzero(np.isfinite(ph.info[T.TIME][:, column]))
    err = (ph.info[T.TIME][rows, column] - truth + 0.5) % 1.0 - 0.5
    return rows, err


def flags(ph, rows, column=0):
    return ph.info[T.FLAGS][rows, column].astype(int)


# -- the replica -------------------------------------------------------------------

def test_tick_spectrum_is_the_transform_of_the_tick():
    dt = 1e-7
    t = (np.arange(int(0.005 / dt)) + 0.5) * dt
    s = np.sin(2 * np.pi * 1000.0 * t)
    for f in (0.0, 137.0, 1000.0, -1000.0, 1200.0, -2750.0):
        direct = np.sum(s * np.exp(-2j * np.pi * f * t)) * dt
        assert abs(tick_spectrum(f) - direct) < 1e-9
    assert abs(tick_spectrum(0.0)) < 1e-15            # whole cycles: no mean
    assert abs(tick_spectrum(1200.0)) < 1e-15         # WWVH's tone is orthogonal over 5 ms


# -- timing ------------------------------------------------------------------------

@pytest.mark.parametrize("fs", [16000.0, 10000.0])
@pytest.mark.parametrize("delay", [0.0, 13.7e-6, 31.25e-6, 250e-6, 777.7e-6])
def test_times_the_tick_at_any_fraction_of_a_sample(fs, delay):
    ph = run([wwv(delay)], 150, cn0=None, fs=fs)
    rows, err = stacks(ph, FIRST + delay)
    assert rows.size == 2
    assert np.abs(err).max() < 0.15e-6
    np.testing.assert_allclose(ph.info[T.DEPTH][rows, 0], 1.0, atol=2e-3)
    # The second stack is a whole minute less seconds 0, 29 and 59.
    assert ph.info[T.N_USED][rows[1], 0] == 57


def test_returns_the_phasors_unchanged_whatever_the_chunks():
    fs, seconds = 16000.0, 150
    x = channel_samples(fs, int(seconds * fs), F, [wwv()], noise_density=10 ** -3.9, rng=np.random.default_rng(3))
    plain = CoherentIntegrator(fs, [0.0], 1.024, epoch_s=EPOCH).process(x)
    results = []
    for step in (int(8 * fs), int(0.37 * fs), x.size):
        integ, timer, out = CoherentIntegrator(fs, [0.0], 1.024, epoch_s=EPOCH), TickTimer(fs), []
        for i in range(0, x.size, step):
            out.append(timer.process(x[i:i + step], integ.process(x[i:i + step])))
        ph = Phasors.concatenate(out + [timer.flush()])
        assert ph.n_blocks == plain.n_blocks
        np.testing.assert_allclose(ph.phasor, plain.phasor, rtol=0, atol=1e-12)
        np.testing.assert_allclose(ph.time_s, plain.time_s)
        assert ph.valid.all()
        results.append(ph)
    assert stacks(results[0])[0].size == 2
    for key in T._KEYS:
        assert results[0].info[key].shape == (plain.n_blocks, 1)
        for other in results[1:]:
            np.testing.assert_allclose(results[0].info[key], other.info[key], rtol=1e-6, atol=1e-10, equal_nan=True)


def test_precision_and_the_reported_sigma():
    """39 dB-Hz is the report's -90 dBm in residential noise: 25 us per
    tick, 3.3 us per minute (plan, Section 1.1)."""
    ph = run([wwv(123.4e-6)], 1300, cn0=39.0, seed=39)
    rows, err = stacks(ph, FIRST + 123.4e-6)
    full = rows[ph.info[T.N_USED][rows, 0] == 57]
    assert full.size >= 20
    rms = np.sqrt(np.mean(err[np.isin(rows, full)] ** 2))
    assert 2.4e-6 < rms < 4.3e-6
    assert rms == pytest.approx(np.median(ph.info[T.SIGMA][full, 0]), rel=0.25)
    assert np.median(ph.info[T.SNR][full, 0]) == pytest.approx(30.6, abs=1.0)
    assert np.median(ph.info[T.CHI2][full, 0]) == pytest.approx(1.0, abs=0.15)
    # The halves: each sqrt(2) worse than the stack, their difference twice.
    assert np.nanstd(ph.info[T.DRIFT][full, 0]) == pytest.approx(2 * 3.3e-6, rel=0.35)
    assert (flags(ph, rows) == 0).all()


def test_difference_between_two_bands():
    """Two bands of one board stack the same seconds, and the difference of
    their tick times is the difference of their delays."""
    d = 37e-6
    lo = run([wwv(0.0, doppler=0.15, phase=0.2)], 700, seed=5)
    hi = run([wwv(d, doppler=0.3, phase=1.4)], 700, seed=10)
    r1, _ = stacks(lo)
    r2, _ = stacks(hi)
    assert r1.size >= 10
    # Stack times are means weighted by amplitude, so they may fall a block apart.
    assert r1.size == r2.size and np.abs(r1 - r2).max() <= 1
    diff = hi.info[T.TIME][r2, 0] - lo.info[T.TIME][r1, 0]
    sigma = np.hypot(hi.info[T.SIGMA][r2, 0], lo.info[T.SIGMA][r1, 0])
    assert abs(diff.mean() - d) < 3 * np.sqrt(np.mean(sigma**2) / diff.size)
    assert np.abs(diff - d).max() < 4 * sigma.max()


def test_a_weak_band_with_longer_stacks():
    """At 22 dB-Hz a minute is not enough; five minutes are. The carrier
    phase from the phasors still holds there."""
    assert stacks(run([wwv()], 400, cn0=22.0, seed=1))[0].size == 0
    ph = run([wwv()], 1300, cn0=22.0, seed=1, stack_s=300.0, acquire_s=300.0)
    rows, err = stacks(ph)
    assert rows.size >= 3
    assert (np.abs(err) < 4 * ph.info[T.SIGMA][rows, 0]).all()
    assert np.abs(err).max() < 60e-6                  # far inside a cycle


@pytest.mark.parametrize("case", ["offset", "steered", "invalid", "9600"])
def test_carrier_phase_from_the_phasors(case):
    kw = {}
    if case == "offset":                              # carrier 500 Hz off the channel centre
        kw = dict(offsets=(500.0,), center=F - 500.0)
    elif case == "steered":                           # the phasor holds only a residual
        kw = dict(steer=0.27)
    elif case == "9600":                              # the existing TRX-Duo run's rate
        kw = dict(fs=9600.0, block_s=1.0)
    elif case == "invalid":
        count = [0]

        def drop(ph):
            bad = (count[0] + np.arange(ph.n_blocks)) % 17 == 5
            count[0] += ph.n_blocks
            valid, phasor = ph.valid.copy(), ph.phasor.copy()
            valid[bad], phasor[bad] = False, np.nan
            return ph.replace(valid=valid, phasor=phasor)

        kw = dict(change=drop)
    ph = run([wwv()], 200, seed=4, **kw)
    rows, err = stacks(ph)
    assert rows.size >= 2
    assert (np.abs(err) < 4 * ph.info[T.SIGMA][rows, 0]).all()
    assert (flags(ph, rows) == 0).all()
    np.testing.assert_allclose(ph.info[T.CARRIER][rows, 0], 0.044, atol=0.015)
    if case == "invalid":                             # a tick next to a bad block is left out
        assert (ph.info[T.N_USED][rows, 0] < 57).all()


def test_corrected_phasors_are_flagged():
    """Phasors that a correcting stage has turned no longer hold the phase
    the samples carry: the carrier in the windows is off the real axis."""
    turned = lambda ph: ph.replace(phasor=ph.phasor * np.exp(-0.8j))
    ph = run([wwv()], 200, seed=4, change=turned)
    rows, _ = stacks(ph)
    assert rows.size >= 2
    assert (flags(ph, rows) & T.FLAG_CARRIER).all()
    np.testing.assert_allclose(ph.info[T.CARRIER][rows, 0], 0.8, atol=0.05)


def test_polarity():
    """A tick that starts by lowering the carrier looks like the other kind
    half a cycle away at 90 % of the correlation."""
    inverted = tick_envelope(FIRST, first_second=1, polarity=-1)
    for polarity in (-1, None):
        ph = run([wwv(envelope=inverted)], 200, seed=2, polarity=polarity)
        rows, err = stacks(ph)
        assert rows.size >= 2 and np.abs(err).max() < 15e-6
        assert (ph.info[T.DEPTH][rows, 0] < -0.9).all()
    ph = run([wwv(envelope=inverted)], 200, seed=2, polarity=1)
    rows, err = stacks(ph)
    np.testing.assert_allclose(np.abs(err), 0.5e-3, atol=15e-6)
    ph = run([wwv()], 200, seed=2, polarity=None)
    rows, err = stacks(ph)
    assert np.abs(err).max() < 15e-6 and (ph.info[T.DEPTH][rows, 0] > 0.9).all()


def test_seconds_of_the_minute():
    ph = run([wwv()], 200, seed=8)
    rows, _ = stacks(ph)
    assert ph.info[T.N_USED][rows[1], 0] == 57
    # An epoch that is not UTC: every second stacked, empty ones and the
    # minute tone included, at little cost.
    ph = run([wwv()], 200, seed=8, epoch=17.2, skip_seconds=())
    rows, err = stacks(ph)
    assert (ph.info[T.N_USED][rows, 0] == 60).any()
    assert (np.abs(err) < 4 * ph.info[T.SIGMA][rows, 0]).all()
    assert (flags(ph, rows) == 0).all()


# -- the checks ----------------------------------------------------------------------

def test_a_steady_drift_gives_the_arrival_at_the_stacks_time():
    rate = 3e-6 / 60                                   # 3 us per minute: sunrise
    drifting = lambda t: ENV(t - rate * t)
    # A strong signal first: the drift is seen (and, being real, flagged).
    ph = run([wwv(envelope=drifting)], 320, cn0=80.0, seed=4)
    rows = np.flatnonzero(np.isfinite(ph.info[T.TIME][:, 0]))
    truth = FIRST + rate * ph.time_s[rows]
    assert np.abs(ph.info[T.TIME][rows, 0] - truth).max() < 0.3e-6
    full = rows[ph.info[T.N_USED][rows, 0] == 57]
    np.testing.assert_allclose(ph.info[T.DRIFT][full, 0], rate * 30, atol=0.3e-6)
    assert (flags(ph, full) & T.FLAG_DRIFT).all()
    # At 39 dB-Hz it is far below the halves' noise: no flag.
    ph = run([wwv(envelope=drifting)], 320, seed=4)
    rows = np.flatnonzero(np.isfinite(ph.info[T.TIME][:, 0]))
    assert (flags(ph, rows) == 0).all()


@pytest.mark.parametrize("step, result", [(60e-6, "flag"), (1e-3, "flag"), (0.5e-3, "none")])
def test_a_jump_inside_a_stack(step, result):
    """The stack that holds the jump is flagged by its halves; a jump of
    half a cycle makes the halves cancel, and the stack gives no time."""
    jumping = lambda t: ENV(t - np.where(t > 150.0, step, 0.0))
    ph = run([wwv(envelope=jumping)], 320, seed=5)
    rows, err = stacks(ph)
    inside = rows[(ph.time_s[rows] > 119.3) & (ph.time_s[rows] < 179.3)]
    if result == "none":
        assert inside.size == 0
    else:
        assert inside.size == 1 and flags(ph, inside)[0] & T.FLAG_DRIFT
        assert ph.info[T.DRIFT][inside[0], 0] == pytest.approx(step, abs=15e-6)
    others = ~np.isin(rows, inside)
    assert not (flags(ph, rows[others]) & T.FLAG_DRIFT).any()
    # The timer follows the tick to its new place.
    after = ph.time_s[rows] > 180.0
    np.testing.assert_allclose(err[after], step, atol=15e-6)


def test_a_separate_second_arrival_is_flagged():
    ph = run([wwv(), wwv(6e-3, amplitude=0.5)], 320, seed=1)
    rows, err = stacks(ph)
    assert rows.size >= 4 and (flags(ph, rows) & T.FLAG_PEAK).all()
    assert (np.abs(err) < 5 * ph.info[T.SIGMA][rows, 0]).all()


def test_overlapping_rays_bias_the_time_unseen():
    """What the timer cannot see (plan, "Risks"). Two rays closer than the
    tick's length give one tick: its time is pulled toward the second ray
    and no flag is set. The Doppler side has to catch these."""
    # O and X: 30 us apart, 20 mHz apart in Doppler, fading against each
    # other. The time is their amplitude-weighted mean, 0.7 / 1.7 * 30 us.
    ph = run([wwv(), Component(0.7, F, carrier(0.32, 1.9), envelope=ENV, delay_s=30e-6)], 620, seed=1)
    rows, err = stacks(ph)
    assert err.mean() == pytest.approx(12.4e-6, abs=4e-6)
    assert (flags(ph, rows) == 0).all()
    # A quarter cycle later at half the amplitude, steady: atan(0.5) of a cycle.
    ph = run([wwv(), wwv(250e-6, amplitude=0.5)], 320, seed=1)
    rows, err = stacks(ph)
    assert err.mean() == pytest.approx(73.8e-6, abs=8e-6)
    assert (flags(ph, rows) == 0).all()


def test_wwvh_ten_db_down_does_not_move_the_time():
    """A 1200 Hz tick 8.2 ms later on its own carrier, 10 dB below WWV."""
    wwvh = Component(0.3, F, carrier(0.21, 2.5), envelope=tick_envelope(FIRST, first_second=1, tone_hz=1200.0),
                     delay_s=8.2e-3)
    ph = run([wwv(), wwvh], 620, seed=3)
    rows, err = stacks(ph)
    assert rows.size >= 9
    assert abs(err.mean()) < 3 * np.sqrt(np.mean(ph.info[T.SIGMA][rows, 0] ** 2) / rows.size)
    assert (flags(ph, rows) == 0).all()


# -- lock --------------------------------------------------------------------------

def test_loses_the_tick_and_finds_it_again():
    """The ticks stop (the carrier stays) and come back 0.2 s later."""
    def env(t):
        return np.where(t < 100.0, ENV(t), np.where(t > 400.0, ENV(t - 0.2), 1.0))

    ph = run([wwv(envelope=env)], 700, seed=9)
    rows, _ = stacks(ph)
    t, time = ph.time_s[rows], ph.info[T.TIME][rows, 0]
    assert (t < 100).sum() >= 1 and (t > 400).sum() >= 3
    assert not ((t > 120) & (t < 400)).any()
    np.testing.assert_allclose(time[t < 100], FIRST, atol=15e-6)
    np.testing.assert_allclose(time[t > 400], FIRST + 0.2, atol=15e-6)
    assert ph.n_blocks == int(700 / 1.024)             # every block comes back, lock or not


def test_no_tick_from_noise_or_a_plain_carrier():
    for components in ([], [Component(1.0, F, carrier())]):
        ph = run(components, 200, seed=6)
        assert stacks(ph)[0].size == 0
        assert ph.n_blocks == int(200 / 1.024)


# -- in a chain ----------------------------------------------------------------------

def test_before_pilot_reference():
    """As in the module's example: integrator, tick timer, pilot reference.
    The tick results ride through, and the pilots' delay comes with them."""
    fs = 16000.0
    components = [wwv(), Component(0.3, F - 4882.8125, 0.4), Component(0.3, F + 4882.8125, 1.1)]
    rng = np.random.default_rng(3)
    integ = CoherentIntegrator(fs, [0.0, -4882.8125, 4882.8125], 1.024, epoch_s=EPOCH)
    timer, pilots = TickTimer(fs, column=0), PilotReference([1, 2], window_s=20.0)
    out = []
    for start in range(0, int(200 * fs), int(8 * fs)):
        x = channel_samples(fs, int(8 * fs), F, components, noise_density=10 ** -3.9, rng=rng, start=start)
        out.append(pilots.process(timer.process(x, integ.process(x))))
    out += [pilots.process(timer.flush()), pilots.flush()]
    ph = Phasors.concatenate(out)
    assert ph.n_blocks == int(200 / 1.024)
    rows, err = stacks(ph)
    assert rows.size >= 2 and (np.abs(err) < 4 * ph.info[T.SIGMA][rows, 0]).all()
    assert np.isnan(ph.info[T.TIME][:, 1:]).all()      # nothing in the pilot columns
    assert np.isfinite(ph.info["pilot_delay_s"]).all()


# -- the analogue chain, removed with the pilots ------------------------------------

FM = 10e6 / 2048         # the pilots' offset from the carrier
FOLD = 1 / (2 * FM)      # 102.4 us: what a band's pilot delay is ambiguous by


def band(f, path_s, chain_s, origin_s=0.0, cn0=80.0, seed=0, start_s=0.0, pilots=0.3, seconds=330, **timer_kw):
    """One band of a board through integrator, tick timer and pilot
    reference: a tick delayed by its path and by the receive chain, and
    the two pilots made from a 4882.8 Hz signal whose phase is zero at
    ``origin_s``, delayed by the chain. The recording starts at true time
    ``start_s``."""
    fs = 16000.0
    components = [Component(1.0, f, carrier(0.2, 0.3), envelope=ENV, delay_s=path_s + chain_s)]
    components += pilot_pair(pilots, f, origin_s=origin_s, chain_delay_s=chain_s, phase=1.0)
    rng = np.random.default_rng(seed)
    integ = CoherentIntegrator(fs, [0.0, -FM, FM], 1.024, epoch_s=EPOCH + start_s)
    timer, reference = TickTimer(fs, **timer_kw), PilotReference([1, 2])
    first, step, out = int(round(start_s * fs)), int(8 * fs), []
    for start in range(0, int(seconds * fs), step):
        x = channel_samples(fs, step, f, components, noise_density=10 ** (-cn0 / 10), rng=rng, start=first + start)
        out.append(reference.process(timer.process(x, integ.process(x))))
    out += [reference.process(timer.flush()), reference.flush()]
    return Phasors.concatenate(out)


@pytest.mark.parametrize("origin, start, chain_lo, chain_hi", [
    (0.0, 0.0, 0.0, 0.0),
    (33.3e-6, 0.0, 2.0e-6, 0.3e-6),
    (71e-6, 12.3456, 2.0e-6, 0.3e-6),          # the recording starts at another time
    (5e-6, 3.21, 0.3e-6, 2.0e-6),              # the two bands' pilot delays come out a fold apart
    (51e-6, 7.0, 40e-6, 1e-6),
])
def test_pilot_delays_cancel_the_chain(origin, start, chain_lo, chain_hi):
    """A chain delay in either band moves the plain difference and leaves
    the corrected one where it was, whatever the 4882.8 Hz signal's time
    origin and whenever the recording starts (plan, Section 1.3)."""
    true = 37e-6
    lo = band(5e6, 0.0, chain_lo, origin, seed=1, start_s=start)
    hi = band(10e6, true, chain_hi, origin, seed=2, start_s=start)
    d = T.tick_difference(lo, hi)
    assert d["time_s"].size >= 4 and (d["flags"] == 0).all()
    np.testing.assert_allclose(d["chain_s"], chain_hi - chain_lo, atol=5e-9)
    np.testing.assert_allclose(d["raw_s"], true + chain_hi - chain_lo, atol=0.25e-6)
    np.testing.assert_allclose(d["difference_s"], true, atol=0.25e-6)
    # Each band's pilot delay is its chain's delay plus the signal's origin
    # on the recording's clock, up to a whole number of folds.
    began = round(start * 16000.0) / 16000.0               # the first sample's true time
    for ph, chain in ((lo, chain_lo), (hi, chain_hi)):
        got = T.stacks(ph)["pilot_delay_s"]
        off = got - (chain + origin - began)
        np.testing.assert_allclose(off - FOLD * np.round(off / FOLD), 0.0, atol=5e-9)
    if origin == 5e-6:                                     # here the two bands come out a fold apart
        plain = T.stacks(hi)["pilot_delay_s"][0] - T.stacks(lo)["pilot_delay_s"][0]
        assert abs(plain) > FOLD / 2


def test_the_corrected_difference_in_noise():
    true, chains = 37e-6, (20e-6, 1e-6)
    lo = band(5e6, 0.0, chains[0], 12e-6, cn0=39.0, seed=3, seconds=700)
    hi = band(10e6, true, chains[1], 12e-6, cn0=39.0, seed=4, seconds=700)
    d = T.tick_difference(lo, hi)
    n = d["time_s"].size
    assert n >= 10 and (d["flags"] == 0).all()
    assert d["sigma_s"].mean() == pytest.approx(np.sqrt(2) * 3.4e-6, rel=0.25)
    assert abs(d["difference_s"].mean() - true) < 3 * np.sqrt(np.mean(d["sigma_s"] ** 2) / n)
    assert np.abs(d["difference_s"] - true).max() < 4 * d["sigma_s"].max()
    # The pilots, 10 dB below the carrier, add about 0.1 us of their own.
    assert np.std(d["chain_s"]) < 0.2e-6
    # Without the correction the chains' 19 us stay in.
    plain = T.tick_difference(lo, hi, pilot_delay=False)
    np.testing.assert_allclose(plain["difference_s"], d["raw_s"])
    assert plain["difference_s"].mean() == pytest.approx(true - 19e-6, abs=5e-6)
    # A known difference between the bands' pilot injection paths is not chain delay.
    cal = T.tick_difference(lo, hi, calibration_s=3e-6)
    np.testing.assert_allclose(cal["difference_s"] - d["difference_s"], 3e-6, atol=1e-12)


def test_pilots_are_subtracted_before_the_tick_is_timed():
    """The pilots lie in the window's band. Subtracted with their own
    phasors they do not matter, however strong; left in, pilots 30 dB above
    the carrier hide the tick."""
    results = [T.stacks(band(10e6, 0.0, 1e-6, 20e-6, cn0=39.0, seed=1, pilots=p)) for p in (0.3, 30.0)]
    for st in results:
        assert st["tick_s"].size >= 4 and (st["flags"] == 0).all()
        assert (np.abs(st["tick_s"] - FIRST - 1e-6) < 4 * st["sigma_s"]).all()
    np.testing.assert_allclose(results[0]["tick_s"], results[1]["tick_s"], atol=0.2e-6)
    left_in = band(10e6, 0.0, 1e-6, 20e-6, cn0=39.0, seed=1, pilots=30.0, remove=())
    assert T.stacks(left_in)["tick_s"].size == 0


def test_reading_the_stacks():
    ph = band(10e6, 0.0, 1e-6, 20e-6, cn0=39.0, seed=1)
    st = T.stacks(ph)
    assert set(st) >= {"time_s", "row", "tick_s", "sigma_s", "snr_db", "depth", "n", "drift_s", "flags",
                       "pilot_delay_s"}
    np.testing.assert_allclose(st["time_s"], ph.abs_time_s[st["row"]])
    np.testing.assert_allclose(st["tick_s"], ph.info[T.TIME][st["row"], 0])
    assert st["flags"].dtype.kind == "i"
    assert T.stacks(ph, 1)["tick_s"].size == 0             # nothing in a pilot's column
    # Without PilotReference there is no pilot delay to give.
    plain = run([wwv()], 200, seed=4)
    assert np.isnan(T.stacks(plain)["pilot_delay_s"]).all()
    with pytest.raises(ValueError):
        T.tick_difference(plain, plain)
    assert T.tick_difference(plain, plain, pilot_delay=False)["difference_s"] == pytest.approx(0.0, abs=1e-12)
    with pytest.raises(ValueError):
        T.stacks(Phasors.empty([0.0], 1.024, 1.0))          # no TickTimer output
    with pytest.raises(ValueError):
        T.tick_difference(ph, ph.replace(epoch_s=ph.epoch_s + 1.0))


def test_arguments():
    with pytest.raises(ValueError):
        TickTimer(16000.5)                             # ticks not a whole number of samples apart
    with pytest.raises(ValueError):
        TickTimer(16000.0, tick_s=0.0052)              # not whole cycles
    with pytest.raises(ValueError):
        TickTimer(16000.0, pre_s=0.001)                # no room to search before the tick
    with pytest.raises(ValueError):
        TickTimer(16000.0, polarity=0)
    with pytest.raises(RuntimeError):
        TickTimer(16000.0).flush()
    timer = TickTimer(16000.0, column=2)
    with pytest.raises(ValueError):
        timer.process(np.zeros(16, complex), Phasors.empty([0.0], 1.024, 1.0))
    timer = TickTimer(16000.0, remove=[0])                 # the carrier's own column
    with pytest.raises(ValueError):
        timer.process(np.zeros(16, complex), Phasors.empty([0.0, 100.0], 1.024, 1.0))
    timer = TickTimer(16000.0)
    with pytest.raises(ValueError):
        timer.process(np.zeros(16, complex), Phasors.empty([0.0], 1.0001, 1.0))   # blocks not whole samples
