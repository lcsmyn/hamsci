"""The burst timer (test 2 of the reference-link plan, second half).

The channel is simulated at a high sample rate, with the burst band-limited
in the time domain (sine integrals), then passed through a real decimating
FIR filter: an independent path from the timer's frequency-domain replica.
The timer does not model that filter (deferred; see the module notes), so
burst times come out one filter delay late."""

from functools import lru_cache

import numpy as np
import pytest
from scipy import signal

from wwvdsp.dsp.burst import BurstTimer, burst_spectrum
from wwvdsp.dsp.code import mls
from wwvdsp.sim.samples import Component, bandlimited_burst_envelope, channel_samples

F_R = 10.125e6
CHIPS = mls((7, 3))
OTHER = mls((7, 3, 2, 1))
RC = 128.0
BURST_S = CHIPS.size / RC
OS = 8          # oversampling of the simulated channel before the DDC filter


def ddc(fs):
    """A linear-phase decimating FIR: passband to 0.4 fs, and its delay."""
    h = signal.firwin(int(OS * 24) + 1, 0.4 * fs, fs=OS * fs)
    return h, (h.size - 1) / 2 / (OS * fs)


@lru_cache(maxsize=None)
def channel(fs, seconds, first_s, period_s, offset_hz=500.0, ppm=1.0, upconverter_hz=0.0, chips="30m"):
    """Noiseless samples of a beacon channel after the DDC filter, and the
    true time error ``beta``."""
    seq = CHIPS if chips == "30m" else OTHER
    beta = lambda tau: ppm * 1e-6 * tau + 0.5 * 2e-9 / 60 * tau**2
    alpha = (lambda tau: 2 * np.pi * upconverter_hz * tau) if upconverter_hz else None
    env = bandlimited_burst_envelope(seq, RC, first_s, 0.8 * OS * fs, period_s)
    x = channel_samples(OS * fs, int(seconds * fs) * OS, F_R - offset_hz,
                        [Component(1.0, F_R, 0.3, envelope=env)], beta=beta, alpha=alpha)
    h, _ = ddc(fs)
    y = signal.oaconvolve(x, h)[:x.size][::OS]
    y.setflags(write=False)
    return y, beta


def true_centres(fs, beta, first_s, period_s, seconds, offset_s=0.5 * BURST_S):
    """Receiver sample counter at which the point ``offset_s`` after chip 0
    of each burst arrives (the centre by default)."""
    out = []
    for t_c in np.arange(first_s, seconds, period_s) + offset_s:
        tau = t_c
        for _ in range(5):
            tau = t_c + beta(tau)
        out.append(tau * fs)
    return np.array(out)


def timer(fs, period_s, offset_hz=500.0, ppm=1.0, **kw):
    """The timer, given the carrier's frequency in the channel as the
    carrier tracker would: the crystal moves it by -ppm at 10 MHz."""
    return BurstTimer(fs, CHIPS, RC, period_s, carrier_hz=offset_hz - F_R * ppm * 1e-6, **kw)


def errors(found, fs, beta, first, period, seconds):
    """Timing errors, s, after the DDC filter's delay."""
    _, delay = ddc(fs)
    truth = true_centres(fs, beta, first, period, seconds, found[0].ref_offset_s)
    return np.array([(b.ref_sample - c) / fs - delay for b, c in zip(found, truth)])


def noisy(y, fs, cn0, seed):
    rng = np.random.default_rng(seed)
    s = np.sqrt(10 ** (-cn0 / 10) * fs / 2)
    return y + s * (rng.standard_normal(y.size) + 1j * rng.standard_normal(y.size))


# -- the replica -------------------------------------------------------------------


def test_burst_spectrum_is_the_transform_of_the_chips():
    fs = 4096.0
    n = 8192          # 2 s: the whole burst and some carrier-free zeros
    t = (np.arange(n) + 0.5) / fs      # midpoints: the chip edges fall between
    k = np.floor(t * RC).astype(int)
    x = np.where(k < CHIPS.size, CHIPS[np.minimum(k, CHIPS.size - 1)], 0.0)
    f = np.fft.fftfreq(n, 1 / fs)
    # Midpoint sum of the transform against the exact one, at low
    # frequencies where the sampling does not matter.
    low = np.abs(f) < 200
    approx = np.fft.fft(x)[low] * np.exp(-1j * np.pi * f[low] / fs) / fs
    exact = burst_spectrum(f[low], CHIPS, RC)
    assert np.abs(approx - exact).max() < 1e-3 * np.abs(exact).max()


# -- timing ------------------------------------------------------------------------


@pytest.mark.parametrize("fs, offset, up", [(8000.0, 500.0, 0.0), (8000.0, 0.0, 0.0), (8000.0, -250.0, 1250.0),
                                           (8000.0, 2000.0, 0.0), (48000.0, 500.0, 0.0)])
def test_times_the_burst_through_an_unmodelled_linear_phase_filter(fs, offset, up):
    # Noiseless: a crystal 1 ppm fast and drifting, the carrier anywhere in
    # the channel (B's upconverter moves it 1250 Hz). The DDC filter is
    # linear-phase, so its only effect is its delay, wherever the carrier
    # sits. What is left, a nanosecond or so growing with the offset, is
    # constant from burst to burst; it comes from the simulated channel
    # (it vanishes at 48 kSPS, or with a longer simulated filter).
    period, seconds, first = 5.0, 12.0, 1.3
    y, beta = channel(fs, seconds, first, period, offset, 1.0, up)
    found = timer(fs, period, offset + up).process(y)
    assert len(found) >= 2
    err = errors(found, fs, beta, first, period, seconds)
    assert np.abs(err).max() < 4e-9
    assert np.ptp(err) < 0.1e-9
    for b in found:
        assert b.snr_db > 70
        # The drift's frequency error, found by the fit.
        assert abs(b.freq_hz) < 5e-3


@pytest.mark.parametrize("cn0", [45.0, 65.0])
def test_precision_is_the_bound(cn0):
    fs, period, seconds, first = 8000.0, 5.0, 7.5, 1.3
    y, beta = channel(fs, seconds, first, period)
    err, sig = [], []
    for seed in range(60):
        b = timer(fs, period).process(noisy(y, fs, cn0, seed))[0]
        err.append(errors([b], fs, beta, first, period, seconds)[0])
        sig.append(b.sigma_s(fs))
        assert b.cn0_dbhz() == pytest.approx(cn0, abs=0.5)
    err, sig = np.array(err), np.median(sig)
    assert np.std(err) == pytest.approx(sig, rel=0.25)
    assert abs(np.mean(err)) < 3 * sig / np.sqrt(err.size)


def test_bound_matches_the_plan():
    # The plan's table: 30 m at 74 dB-Hz in a +-4 kHz channel, about 99 ns.
    # This channel's filter passes +-3.2 kHz. Measured at 54 dB-Hz and
    # scaled, since at 74 dB-Hz the unmodelled passband shape would count as
    # noise (see the module notes).
    fs, period, seconds, first = 8000.0, 5.0, 7.5, 1.3
    y, _ = channel(fs, seconds, first, period)
    b = timer(fs, period).process(noisy(y, fs, 54.0, 0))[0]
    assert 90e-9 < b.sigma_s(fs) / 10 < 130e-9


# -- streaming ----------------------------------------------------------------------


def test_finds_the_bursts_anywhere_and_predicts_the_next():
    fs, period, seconds, first = 8000.0, 60.0, 130.0, 37.2
    y, beta = channel(fs, seconds, first, period)
    x = noisy(y, fs, 60.0, 1)
    tm = timer(fs, period)
    assert tm.next_window() is None
    truth = true_centres(fs, beta, first, period, seconds)
    found = tm.process(x[:int(98 * fs)])
    assert len(found) == 1 and tm.locked
    lo, hi = tm.next_window()
    _, delay = ddc(fs)
    half = 0.5 * BURST_S * fs
    # The window is as received, so it includes the filter's delay.
    assert lo < truth[1] - half + delay * fs and truth[1] + half + delay * fs < hi
    assert hi - lo < BURST_S * fs + 0.005 * fs
    found += tm.process(x[int(98 * fs):])
    assert len(found) == 2
    assert np.abs(errors(found, fs, beta, first, period, seconds)).max() < 5 * found[0].sigma_s(fs)

    # Chunked input gives the same.
    tm2 = timer(fs, period)
    cuts = [0, 5, 123457, int(61 * fs), int(98.3 * fs), x.size]
    chunked = sum((tm2.process(x[p:q]) for p, q in zip(cuts[:-1], cuts[1:])), [])
    assert [b.ref_sample for b in chunked] == pytest.approx([b.ref_sample for b in found], abs=1e-6)


def test_no_burst_from_noise_or_the_other_beacon():
    fs, period, seconds, first = 8000.0, 5.0, 12.0, 1.3
    noise = noisy(np.zeros(int(seconds * fs), complex), fs, 0.0, 2) * 1e-3
    assert timer(fs, period).process(noise) == []
    y, _ = channel(fs, seconds, first, period, chips="17m")
    tm = timer(fs, period)
    assert tm.process(noisy(y, fs, 74.0, 3)) == [] and not tm.locked


def test_arguments():
    with pytest.raises(ValueError):
        BurstTimer(8000.0, np.array([1.0, 0.0, 1.0, 1.0, -1.0, 1.0, 1.0]))
    with pytest.raises(ValueError):
        BurstTimer(100.0, CHIPS)
    with pytest.raises(ValueError):
        BurstTimer(8000.0, CHIPS, period_s=1.0)
    with pytest.raises(ValueError):
        BurstTimer(8000.0, CHIPS).process(np.zeros((2, 2)))
