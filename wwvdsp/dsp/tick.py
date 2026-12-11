"""Timing of WWV's second ticks: the group delay of one band.

See ``docs/plans/reflection_height_and_band_lag.md``. At the start of every
second WWV amplitude-modulates its carrier with 5 ms of 1000 Hz (none on
seconds 29 and 59; a 0.8 s tone on second 0). The tick travels at the group
velocity, so its arrival time on two bands differs by the difference of
their group paths: the measurement behind the virtual-height difference.
``TickTimer`` finds the ticks in one band's channel and measures when they
arrive on the receiver's sample counter, once per stack (a minute).

It takes the channel's samples together with the raw phasors that the
channel's ``CoherentIntegrator`` made from the same samples, and returns
those phasors unchanged with its results in ``info``, so it sits in a chain
like any stage, between the integrator and ``PilotReference``::

    integ = CoherentIntegrator(fs, [0.0, -4882.8125, 4882.8125], 1.024)
    ticks = TickTimer(fs, column=0)
    pilots = PilotReference(pilot_columns=[1, 2])
    for x in source:
        handle(pilots.process(ticks.process(x, integ.process(x))))

``info`` gains, per tone (NaN except in the carrier's column, and there
only in the one block that holds each stack's time)::

    tick_time_s        arrival of the tick's start, modulo the tick period,
                       s on the channel's sample clock (zero at the first
                       sample)
    tick_sigma_s       its standard deviation, from the fit's residual
    tick_snr_db        tick energy of the stack over noise density, dB
    tick_depth         tick amplitude over carrier amplitude (the
                       modulation depth); negative if the tick starts by
                       lowering the carrier
    tick_n             seconds stacked
    tick_drift_s       arrival in the second half of the stack minus the
                       first half
    tick_drift_sigma_s its standard deviation
    tick_chi2          residual noise over the noise the phasors predict
    tick_carrier_rad   rms angle of the carrier in the windows after they
                       are turned by the phasors' phase
    tick_flags         sum of the ``FLAG_`` values below; 0 if none

Method
------
In a window from ``pre_s`` before a tick to ``post_s`` after its start the
signal is carrier and tick only (WWV silences its other modulation from
10 ms before each second to 25 ms after it)::

    x(t) = A exp(j theta(t)) [1 + m s(t - t_a)],   s = sin(2 pi 1000 t), 0 <= t < 5 ms

1. Carrier phase from the phasors. ``theta`` is the carrier's full phase
   (steering phase plus the phasor's angle, plus the tone's offset in the
   channel), unwrapped and interpolated linearly between the centres of the
   two blocks either side. The phasors must be raw: a stage that corrects
   the phase (``PilotReference``, ``LineReference``) removes a phase that
   the samples still carry. Turning the window by ``-theta`` puts the
   carrier on the real axis, and the tick with it.
   The other tones of the phasors (the pilots, 4.9 kHz either side) lie
   inside the window's band and are not part of the tick's model, so each
   is subtracted from the samples first, at the amplitude and phase its
   own column gives (``remove``). Left in, pilots 10 dB below the carrier
   moved the fitted time by about 0.5 us in simulation.
2. Stack. The turned windows of ``stack_s`` are summed, weighted by the
   carrier's amplitude from the phasors, so that seconds in a fade count
   for less. The noise is taken as steady over a stack (the median of the
   phasors' noise density): a block's own noise estimate is good to about
   15 %, and next to a strong carrier it varies by far more, so weighting
   by it would only move the stack's effective time about. One tick is too
   weak to time alone: its correlation peaks are 1 ms apart under a 5 ms
   triangle, the neighbour 80 % of the right one, and at 39 dB-Hz a single
   tick would land a cycle off about one time in twenty. Stacks are cut on
   a grid of ``stack_s`` from ``epoch_s``, so the channels of one board
   stack the same seconds.
3. Fit. The stack's mean is the carrier (the tick is whole cycles). The
   rest is correlated with the tick; the peak with the tick's sign right
   against the carrier selects the cycle, and ``_delayfit.fit_delay`` (the
   fit ``BurstTimer`` uses, without the frequency) gives the delay to a
   fraction of a sample, the amplitude, the noise from the residual and
   the delay's standard deviation.
4. Checks. Each half of the stack is fitted on its own (``tick_drift_s``);
   the residual is searched for a second arrival; the residual noise is
   compared with the phasors' noise; and the carrier's angle in the turned
   windows should be zero.

Acquisition folds ``acquire_s`` of turned samples at the tick period and
correlates the folded second with the tick. The steady tones (500 and
600 Hz) and the time code fold coherently too but hardly correlate with
5 ms of 1000 Hz. Tracking then searches each stack ``search_s`` either
side of the last arrival; after ``max_misses`` stacks without a tick it
acquires again.

Seconds of the minute are labelled from ``epoch_s`` (to the nearest
second, so the epoch must be within about 0.4 s of UTC) and those in
``skip_seconds`` are left out. With an epoch that is not UTC give
``skip_seconds=()``: two empty seconds and the minute tone in sixty cost
little.

Reading the result, and the analogue chain
------------------------------------------
``stacks(ph)`` gives one row per stack. ``tick_difference(lower, upper)``
gives the difference of the tick times of two bands of one board, the
quantity the virtual-height difference comes from, with the analogue
chain's delay removed by the pilots:

    (t_2 - d_2) - (t_1 - d_1)

``d`` being each band's ``pilot_delay_s`` from ``PilotReference``. The
pilots enter after the antenna and reach the ADC through the same chain as
the tick, and their phase difference gives that chain's group delay, the
delay a tick sees. The channel's digital filters are in ``d`` as well, so
they cancel even where two bands' filters differ.

``pilot_delay_s`` has two constants in it. The pilots are the sidebands of
one 4882.8 Hz signal mixed with each band's reference, so their phase
difference also holds that signal's time origin on the sample clock: the
same in every band, as long as the bands' channels start at the same
sample, so it drops out of the difference. And each pilot's phase is
unwrapped from wherever it started, which leaves each band's delay off by
a whole number of ``1 / pilot_spacing_hz`` (102.4 us). The difference
``d_2 - d_1`` is therefore folded into half that either side of
``calibration_s``; the true difference between two bands' chains is far
smaller. What the pilots do not cover: the antenna, and any difference
between the bands' pilot injection paths (``calibration_s``).

Not done yet: a check that the gaps at seconds 29 and 59 are where the
labels say; a fold period that follows a crystal clock (a 1 ppm error
moves the tick 60 us across a one-minute stack, the same in every band);
WWVH's tick (1200 Hz, expected some 8 ms after WWV's on 5, 10 and 15 MHz),
which is neither modelled nor masked; a measured tick shape in place of
the ideal one.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from ._delayfit import edge_taper, fit_delay
from .phasors import Phasors

TIME = "tick_time_s"
SIGMA = "tick_sigma_s"
SNR = "tick_snr_db"
DEPTH = "tick_depth"
N_USED = "tick_n"
DRIFT = "tick_drift_s"
DRIFT_SIGMA = "tick_drift_sigma_s"
CHI2 = "tick_chi2"
CARRIER = "tick_carrier_rad"
FLAGS = "tick_flags"
_KEYS = (TIME, SIGMA, SNR, DEPTH, N_USED, DRIFT, DRIFT_SIGMA, CHI2, CARRIER, FLAGS)

FLAG_DRIFT = 1
"""The two halves of the stack disagree: by more than ``drift_sigma`` of
their noise, or by more than a quarter cycle of the tone (a change of mode
inside the stack, or one half on the wrong cycle)."""
FLAG_PEAK = 2
"""The residual holds a second arrival more than ``peak_min_s`` from the
first (two hops, two layers)."""
FLAG_CHI2 = 4
"""The residual noise is more than ``chi2_max`` times what the phasors
predict (a widened or distorted tick, interference)."""
FLAG_CARRIER = 8
"""The carrier in the turned windows is more than ``carrier_max_rad`` rms
off the real axis: its phase moved within the blocks (multipath), or the
phasors given were not the raw ones."""

_ACQUIRE, _TRACK = "acquire", "track"
_WAIT, _BAD = "wait", "bad"


def tick_spectrum(f_hz: np.ndarray, tone_hz: float = 1000.0, tick_s: float = 0.005) -> np.ndarray:
    """Fourier transform of ``sin(2 pi tone_hz t)`` for ``0 <= t < tick_s``
    and zero outside."""
    f = np.asarray(f_hz, dtype=np.float64)

    def half(g):  # integral of exp(-2j pi g t) over the tick
        return tick_s * np.sinc(g * tick_s) * np.exp(-1j * np.pi * g * tick_s)

    return (half(f - tone_hz) - half(f + tone_hz)) / 2j


class TickTimer:
    """Stage: arrival time of the second ticks in one band's channel.

    sample_rate:     complex samples per second of the channel; a whole
                     number of samples per ``period_s``.
    column:          the carrier's column in the phasors.
    remove:          columns of the steady tones to subtract from the
                     samples before the tick is looked for; default all
                     the other columns (the pilots). A tone is subtracted
                     wherever its blocks are valid.
    tone_hz, tick_s: the tick: frequency and length.
    period_s:        time between ticks on the receiver's clock.
    stack_s:         length of a stack.
    pre_s, post_s:   the window: this long before the predicted start of a
                     tick and after it. It must stay inside WWV's silence
                     (10 ms before the second, 25 ms after).
    search_s:        once found, the tick is searched this far either side
                     of the last arrival.
    acquire_s:       seconds folded to find the tick.
    detect_db:       acquisition: correlation peak over the largest
                     correlation away from it.
    min_snr_db:      least tick energy of a stack over noise density.
    max_misses:      after this many stacks in a row without a tick,
                     acquire again.
    polarity:        +1 if the tick starts by raising the carrier, -1 if
                     by lowering it, None to take the better fit (the two
                     differ by half a cycle, 0.5 ms; ``tick_depth`` then
                     tells which was found).
    skip_seconds:    seconds of the minute left out of the stacks.
    min_fraction:    a stack needs this fraction of its seconds.
    drift_sigma, peak_ratio, peak_sigma, peak_min_s, chi2_max, carrier_max_rad:
                     thresholds of the flags. A second arrival is flagged
                     above ``peak_ratio`` of the first, or ``peak_sigma``
                     times the noise if that is more.

    ``process(x, ph)`` takes consecutive samples and the phasors made from
    the same stream (any chunking; the integrator must have started at the
    same first sample, so that ``ph.time_s`` counts from it). It returns
    the blocks of ``ph`` once the stack they belong to is fitted, so they
    come out up to ``stack_s`` late. ``flush`` fits the last, partial stack
    if it has enough seconds and returns the rest.
    """

    def __init__(
        self,
        sample_rate: float,
        column: int = 0,
        *,
        remove: Sequence[int] | None = None,
        tone_hz: float = 1000.0,
        tick_s: float = 0.005,
        period_s: float = 1.0,
        stack_s: float = 60.0,
        pre_s: float = 0.008,
        post_s: float = 0.024,
        search_s: float = 0.0015,
        acquire_s: float = 20.0,
        detect_db: float = 8.0,
        min_snr_db: float = 18.0,
        max_misses: int = 3,
        polarity: int | None = 1,
        skip_seconds: Sequence[int] = (0, 29, 59),
        min_fraction: float = 0.5,
        drift_sigma: float = 4.0,
        peak_ratio: float = 0.3,
        peak_sigma: float = 4.0,
        peak_min_s: float = 0.0003,
        chi2_max: float = 2.0,
        carrier_max_rad: float = 0.3,
    ):
        fs = float(sample_rate)
        p = fs * period_s
        if abs(p - round(p)) > 1e-6:
            raise ValueError("the tick period must be a whole number of samples")
        if not (tone_hz > 0 and tick_s > 0 and fs > 4 * tone_hz):
            raise ValueError("bad tone, tick length or sample rate")
        if abs(tone_hz * tick_s - round(tone_hz * tick_s)) > 1e-9:
            raise ValueError("the tick must be a whole number of cycles")
        if not (pre_s > search_s > 0 and post_s > tick_s + search_s and pre_s + post_s < period_s / 2):
            raise ValueError("the window must hold the tick and the search either side of it")
        if not (stack_s >= 4 * period_s and acquire_s >= 2 * period_s and 0 < min_fraction <= 1):
            raise ValueError("bad stack or acquisition length")
        if polarity not in (1, -1, None):
            raise ValueError("polarity must be +1, -1 or None")
        self.sample_rate = fs
        self.column = int(column)
        self.remove = None if remove is None else [int(c) for c in remove]
        self.tone_hz, self.tick_s, self.period_s = float(tone_hz), float(tick_s), float(period_s)
        self.stack_s = float(stack_s)
        self.detect_db, self.min_snr_db = float(detect_db), float(min_snr_db)
        self.max_misses = int(max_misses)
        self.polarity = polarity
        self.skip_seconds = frozenset(int(s) for s in skip_seconds)
        self.min_fraction = float(min_fraction)
        self.drift_sigma, self.peak_ratio, self.peak_sigma = float(drift_sigma), float(peak_ratio), float(peak_sigma)
        self.chi2_max, self.carrier_max_rad = float(chi2_max), float(carrier_max_rad)

        self._p = int(round(p))                              # samples per tick period
        self._pre = int(round(pre_s * fs))                   # window samples before the tick
        self._n = self._pre + int(round(post_s * fs))        # window length
        self._search = int(np.ceil(search_s * fs))
        self._peak_min = int(np.ceil(peak_min_s * fs))
        self._n_acq = int(round(acquire_s / period_s))
        self._n_stack = stack_s / period_s
        self._configured = False

    # -- set-up -------------------------------------------------------------

    def _replica(self, n: int, pre: int):
        """The tick starting at sample ``pre`` of an ``n``-sample segment in
        the carrier's frame: samples, spectrum, the taper and each bin's
        angular frequency (rad per sample). As in ``BurstTimer``, a bin that
        wrapped past the channel's Nyquist frequency when the channel was
        turned down by the carrier's offset is given the tick's spectrum at
        the frequency it came from, and the taper is in the channel's frame."""
        fs, f0 = self.sample_rate, self._f0
        f = np.fft.fftfreq(n, 1.0 / fs)
        fch = (f + f0 + fs / 2) % fs - fs / 2
        fp = fch - f0
        taper = edge_taper(fch, fs)
        spec = fs * tick_spectrum(fp, self.tone_hz, self.tick_s) * np.exp(-2j * np.pi * fp * pre / fs) * taper
        return np.fft.ifft(spec), spec, taper, 2 * np.pi * fp / fs

    def _configure(self, ph: Phasors) -> None:
        if not 0 <= self.column < ph.n_tones:
            raise ValueError("column out of range")
        n = ph.block_seconds * self.sample_rate
        if abs(n - round(n)) > 1e-6:
            raise ValueError("the phasors' blocks are not a whole number of samples at this sample rate")
        others = [c for c in range(ph.n_tones) if c != self.column] if self.remove is None else self.remove
        if any(not 0 <= c < ph.n_tones or c == self.column for c in others) or len(set(others)) != len(others):
            raise ValueError("remove must name other columns of the phasors, each once")
        self._layout = (ph.n_tones, ph.block_seconds, ph.epoch_s)
        self._tones = [self.column] + list(others)          # the carrier first
        self._offsets = np.asarray(ph.offsets_hz, dtype=np.float64)[self._tones]
        self._f0 = float(ph.offsets_hz[self.column])
        self._epoch = float(ph.epoch_s)
        self._win = self._replica(self._n, self._pre)
        self._fold_replica = self._replica(self._p, 0)
        self._configured = True
        self.reset()
        self._held = ph.blocks(slice(0, 0))

    # -- state --------------------------------------------------------------

    def reset(self) -> None:
        """Forget everything and restart the sample counter at zero."""
        if not self._configured:
            return
        self._buf = np.empty(0, dtype=np.complex128)
        self._buf_start = 0                    # sample counter of _buf[0]
        self._received = 0
        # One row per block received and still needed: its centre (samples)
        # and the carrier's noise density; and per tone (the carrier, then
        # those to remove) the unwrapped full phase, the segment within
        # which it is continuous (-1 invalid) and the amplitude.
        k = len(self._tones)
        self._centre, self._n0 = np.empty(0), np.empty(0)
        self._phase, self._seg, self._amp = np.empty((0, k)), np.empty((0, k), dtype=int), np.empty((0, k))
        self._segment = [-1] * k
        self._last = [None] * k                # (steer, residual, unwrapped) of each tone's last valid block
        self._held = self._held.blocks(slice(0, 0)) if hasattr(self, "_held") else None
        self._held_info = {k: np.empty((0, self._layout[0])) for k in _KEYS}
        self._release_before = 0.0
        self._mode = _ACQUIRE
        self._q = 0                            # next second (acquire) or tick (track) to take
        self._fold = np.zeros(self._p, dtype=np.complex128)
        self._fold_n = 0
        self._base = 0                         # tick q starts near sample _base + q * _p
        self._stack = None
        self._misses = 0

    @property
    def locked(self) -> bool:
        return self._configured and self._mode == _TRACK

    # -- stage interface ----------------------------------------------------

    def process(self, x: np.ndarray, ph: Phasors) -> Phasors:
        """Add consecutive samples and the phasors made from them; return
        the blocks whose stack is done."""
        x = np.asarray(x)
        if x.ndim != 1:
            raise ValueError("expected a one-dimensional array of samples")
        if not self._configured:
            self._configure(ph)
        elif (ph.n_tones, ph.block_seconds, ph.epoch_s) != self._layout:
            raise ValueError("tones, block length or epoch changed in the middle of a run")
        self._buf = np.concatenate([self._buf, x])
        self._received += x.size
        self._add_blocks(ph)
        while self._step():
            pass
        return self._release(False)

    def flush(self) -> Phasors:
        """End of a run: fit the stack in progress if it has enough seconds,
        return every block still held, and start again."""
        if not self._configured:
            raise RuntimeError("flush called before any phasors were processed")
        if self._stack is not None:
            self._finish_stack()
        out = self._release(True)
        self.reset()
        return out

    # -- phasors in, phasors out --------------------------------------------

    def _add_blocks(self, ph: Phasors) -> None:
        if ph.n_blocks == 0:
            return
        n, k = ph.n_blocks, len(self._tones)
        phase, seg, amp = np.full((n, k), np.nan), np.full((n, k), -1), np.full((n, k), np.nan)
        for t, c in enumerate(self._tones):
            ok = ph.valid[:, c] & np.isfinite(ph.phasor[:, c]) & (np.abs(ph.phasor[:, c]) > 0)
            steer = ph.steer_phase[:, c]
            for i in range(n):
                if not ok[i]:
                    self._last[t] = None
                    continue
                res = float(np.angle(ph.phasor[i, c]))
                last = self._last[t]
                if last is None:
                    self._segment[t] += 1
                    full = steer[i] + res
                else:
                    # The steering phase is carried in full; only the residual wraps.
                    step = res - last[1]
                    full = last[2] + (steer[i] - last[0]) + step - 2 * np.pi * np.round(step / (2 * np.pi))
                self._last[t] = (steer[i], res, full)
                phase[i, t], seg[i, t], amp[i, t] = full, self._segment[t], abs(ph.phasor[i, c])
        self._centre = np.concatenate([self._centre, ph.time_s * self.sample_rate])
        self._n0 = np.concatenate([self._n0, ph.noise_density[:, self.column]])
        self._phase = np.concatenate([self._phase, phase])
        self._seg = np.concatenate([self._seg, seg])
        self._amp = np.concatenate([self._amp, amp])
        self._held = Phasors.concatenate([self._held, ph])
        pad = np.full((ph.n_blocks, ph.n_tones), np.nan)
        self._held_info = {k: np.concatenate([v, pad]) for k, v in self._held_info.items()}

    def _release(self, everything: bool) -> Phasors:
        centre = self._held.time_s * self.sample_rate
        n = self._held.n_blocks if everything else int(np.searchsorted(centre, self._release_before))
        out = self._held.blocks(slice(0, n))
        out = out.replace(info={**out.info, **{k: v[:n] for k, v in self._held_info.items()}})
        self._held = self._held.blocks(slice(n, None))
        self._held_info = {k: v[n:] for k, v in self._held_info.items()}
        return out

    # -- carrier phase from the blocks --------------------------------------

    def _turned(self, lo: int, hi: int):
        """Samples ``lo`` to ``hi`` with the other tones subtracted and the
        carrier turned onto the real axis, with the carrier's mean amplitude
        and noise density in the blocks used; ``_WAIT`` if the blocks have
        not all arrived, ``_BAD`` if one of the carrier's is invalid or its
        phase is not continuous across them.

        Each tone's phase is its offset in the channel plus its unwrapped
        block phases, interpolated between block centres."""
        c = self._centre
        if c.size == 0 or c[-1] < hi - 1:
            return _WAIT
        i1 = int(np.searchsorted(c, hi - 1, side="left"))
        i0 = int(np.searchsorted(c, lo, side="right")) - 1
        if i0 < 0:
            return _BAD
        rows = slice(i0, i1 + 1)
        seg = self._seg[rows]
        if (seg[:, 0] < 0).any() or (seg[:, 0] != seg[0, 0]).any():
            return _BAD
        n = np.arange(lo, hi)
        x = self._buf[lo - self._buf_start:hi - self._buf_start]

        def tone(t):
            cycles = (self._offsets[t] * n / self.sample_rate) % 1.0
            return 2 * np.pi * cycles + np.interp(n, c[rows], self._phase[rows, t])

        for t in range(1, len(self._tones)):
            if (seg[:, t] >= 0).all() and (seg[:, t] == seg[0, t]).all():
                x = x - np.interp(n, c[rows], self._amp[rows, t]) * np.exp(1j * tone(t))
        return x * np.exp(-1j * tone(0)), self._amp[rows, 0].mean(), self._n0[rows].mean()

    def _drop(self, upto: int) -> None:
        """Forget samples before ``upto`` and the blocks no longer needed."""
        k = min(max(upto - self._buf_start, 0), self._buf.size)
        self._buf = self._buf[k:]
        self._buf_start += k
        keep = int(np.searchsorted(self._centre, upto, side="right")) - 1
        if keep > 0:
            self._centre, self._n0 = self._centre[keep:], self._n0[keep:]
            self._phase, self._seg, self._amp = self._phase[keep:], self._seg[keep:], self._amp[keep:]

    # -- one step -----------------------------------------------------------

    def _step(self) -> bool:
        """Take the next second if its samples and blocks are in; False if
        it has to wait."""
        return self._step_acquire() if self._mode == _ACQUIRE else self._step_track()

    def _step_acquire(self) -> bool:
        lo, hi = self._q * self._p, (self._q + 1) * self._p
        if self._received < hi:
            return False
        got = self._turned(lo, hi)
        if got is _WAIT:
            return False
        self._q += 1
        if got is not _BAD:
            self._fold += got[0]
            self._fold_n += 1
        self._drop(hi)
        self._release_before = float(hi)
        if self._fold_n >= self._n_acq:
            k = self._find_fold()
            self._fold[:] = 0
            self._fold_n = 0
            if k is not None:
                self._mode = _TRACK
                self._base = k
                self._q = int(np.ceil((hi + self._pre - k) / self._p))
                self._stack = None
                self._misses = 0
        return True

    def _find_fold(self) -> int | None:
        """Sample of the folded second at which the tick starts, or None."""
        r, spec, taper, _ = self._fold_replica
        carrier = self._fold.mean()
        z = np.fft.fft(self._fold - carrier) * taper
        corr = np.fft.ifft(z * np.conj(spec))
        metric = np.abs(corr) if self.polarity is None else self.polarity * np.real(corr * np.conj(carrier))
        k = int(np.argmax(metric))
        power = np.abs(corr) ** 2
        guard = int(np.ceil((self.tick_s + 2 / self.tone_hz) * self.sample_rate))
        off = np.ones(self._p, dtype=bool)
        off[np.arange(k - guard, k + guard + 1) % self._p] = False
        if metric[k] <= 0 or 10 * np.log10(power[k] / power[off].max()) < self.detect_db:
            return None
        return k

    def _step_track(self) -> bool:
        tick = self._base + self._q * self._p             # predicted start of tick q
        lo, hi = tick - self._pre, tick - self._pre + self._n
        j = int(np.floor((self._epoch + tick / self.sample_rate) / self.stack_s))
        if self._stack is not None and j != self._stack["j"]:
            # The stack before this tick is complete. Fitting it may move
            # the prediction or lose the lock, so start the step again.
            self._finish_stack()
            self._release_before = float(lo)
            return True
        if self._received < hi:
            return False
        got = self._turned(lo, hi)
        if got is _WAIT:
            return False
        if self._stack is None:
            self._stack = {"j": j, "y": [], "amp": [], "n0": [], "tick": []}
        self._q += 1
        second = int(np.round(self._epoch + tick / self.sample_rate)) % 60
        if got is not _BAD and second not in self.skip_seconds:
            y, amp, n0 = got
            self._stack["y"].append(y)
            self._stack["amp"].append(amp)
            self._stack["n0"].append(n0)
            self._stack["tick"].append(tick)
        self._drop(hi - self._n)                           # the next window may start before this one ends
        return True

    # -- one stack ----------------------------------------------------------

    def _fit(self, y: np.ndarray, amp: np.ndarray, n0: float):
        """Fit the tick in the sum of the turned windows ``y``, weighted by
        their carrier amplitudes ``amp``; ``n0`` is the noise density.
        Returns None if there is no carrier, else a dict; ``delay`` is in
        samples after the predicted start."""
        r, spec, taper, w = self._win
        weight = amp
        norm = float(weight @ amp)
        if not norm > 0:
            return None
        stack = (weight @ y) / norm                        # carrier 1, tick of amplitude m
        carrier = stack.mean()
        if not abs(carrier) > 0:
            return None
        z = stack - carrier
        corr = np.fft.ifft(np.fft.fft(z) * taper * np.conj(spec))
        lags = np.arange(-self._search, self._search + 1)
        at = corr[lags % self._n]
        metric = np.abs(at) if self.polarity is None else self.polarity * np.real(at * np.conj(carrier))
        k = int(lags[int(np.argmax(metric))])
        x = np.roll(z, -k)
        fit = fit_delay(x, r, spec, taper, w, frequency=False)
        energy = float(np.sum(np.abs(r) ** 2))
        b = fit.amplitude
        with np.errstate(divide="ignore"):
            snr_db = float(10 * np.log10(abs(b) ** 2 * energy / fit.noise_var)) if fit.noise_var > 0 else np.inf
        predicted = n0 * self.sample_rate / norm                # noise variance per sample of the stack
        # A second arrival: the residual against the tick, away from the first.
        resid = np.fft.fft(x) * taper - b * spec * np.exp(-1j * w * fit.delay)
        rc = np.abs(np.fft.ifft(resid * np.conj(spec)))
        inside = np.arange(-self._pre, self._n - self._pre - int(np.ceil(self.tick_s * self.sample_rate)) + 1) - k
        inside = inside[np.abs(inside) >= self._peak_min]
        unit = abs(b) * float(np.real(np.vdot(spec, spec))) / self._n
        second = float(rc[inside % self._n].max() / unit) if inside.size and unit > 0 else 0.0
        return {
            "delay": k + fit.delay, "sigma": fit.sigma, "snr_db": snr_db,
            "depth": float(np.real(b * np.conj(carrier)) / abs(carrier) ** 2),
            "chi2": fit.noise_var / predicted if np.isfinite(predicted) and predicted > 0 else np.nan,
            "second": second,
        }

    def _finish_stack(self) -> None:
        """Fit the stack in progress, write its results into the block that
        holds its time, and move the prediction to where the tick was."""
        st, self._stack = self._stack, None
        n_used = len(st["y"])
        if n_used < max(4, self.min_fraction * self._n_stack):
            return                                         # a partial stack: neither a result nor a miss
        fs = self.sample_rate
        y = np.array(st["y"])
        amp, tick = np.array(st["amp"]), np.array(st["tick"], dtype=np.float64)
        n0 = float(np.median(st["n0"]))
        full = self._fit(y, amp, n0)
        sign_ok = full is not None and (self.polarity is None or full["depth"] * self.polarity > 0)
        if not sign_ok or full["snr_db"] < self.min_snr_db:
            self._misses += 1
            if self._misses > self.max_misses:
                self._mode = _ACQUIRE
                self._q = int(np.ceil((self._base + self._q * self._p) / self._p))
            return
        self._misses = 0

        gain = amp**2                                      # each second's share of the tick's energy
        when = float(gain @ tick / gain.sum())             # the stack's time, samples
        flags = 0
        # The two halves, split at the middle of the stack's span on the grid.
        middle = ((st["j"] + 0.5) * self.stack_s - self._epoch) * fs
        halves = [self._fit(y[s], amp[s], n0) if s.sum() >= 2 else None
                  for s in (tick < middle, tick >= middle)]
        drift = drift_sigma = np.nan
        if all(h is not None and np.isfinite(h["sigma"]) for h in halves):
            drift = (halves[1]["delay"] - halves[0]["delay"]) / fs
            drift_sigma = float(np.hypot(halves[0]["sigma"], halves[1]["sigma"])) / fs
            if abs(drift) > self.drift_sigma * drift_sigma or abs(drift) > 0.25 / self.tone_hz:
                flags |= FLAG_DRIFT
        if full["second"] > max(self.peak_ratio, self.peak_sigma * 10 ** (-full["snr_db"] / 20)):
            flags |= FLAG_PEAK
        if full["chi2"] > self.chi2_max:
            flags |= FLAG_CHI2
        carrier_rad = float(np.sqrt(np.mean(np.angle(y.mean(axis=1)) ** 2)))
        if carrier_rad > self.carrier_max_rad:
            flags |= FLAG_CARRIER

        arrival = self._base + full["delay"]               # of tick 0, samples
        values = {
            TIME: (arrival % self._p) / fs, SIGMA: full["sigma"] / fs, SNR: full["snr_db"],
            DEPTH: full["depth"], N_USED: n_used, DRIFT: drift, DRIFT_SIGMA: drift_sigma,
            CHI2: full["chi2"], CARRIER: carrier_rad, FLAGS: flags,
        }
        centre = self._held.time_s * fs
        if centre.size:
            row = int(np.argmin(np.abs(centre - when)))
            for key, value in values.items():
                self._held_info[key][row, self.column] = value
        # Follow the tick: later windows are cut around where it was found.
        self._base = int(np.round(arrival))


# -- reading the result --------------------------------------------------------------

PILOT_DELAY = "pilot_delay_s"
"""``PilotReference``'s ``info`` entry with the chain's group delay."""


def stacks(ph: Phasors, column: int = 0, *, average_s: float = 60.0) -> dict:
    """One row per stack from ``TickTimer``'s output for one tone: the
    ``info`` entries at the blocks that hold a tick time, without the
    ``tick_`` prefix (``time_s`` becomes ``tick_s``, ``flags`` is whole
    numbers), plus

        time_s         the stack's time on the shared timescale
                       (``Phasors.abs_time_s`` of its block)
        row            that block's index
        pilot_delay_s  ``PilotReference``'s ``pilot_delay_s`` averaged over
                       the blocks within ``average_s / 2`` of the stack's;
                       NaN if the phasors have not been through
                       ``PilotReference`` with two pilots, or it gave none
                       there
    """
    if TIME not in ph.info:
        raise ValueError("no TickTimer output in these phasors")
    if not 0 <= column < ph.n_tones:
        raise ValueError("column out of range")
    rows = np.flatnonzero(np.isfinite(ph.info[TIME][:, column]))
    out = {k[len("tick_"):]: ph.info[k][rows, column] for k in _KEYS}
    out["tick_s"] = out.pop("time_s")
    out["flags"] = out["flags"].astype(int)
    out["time_s"] = ph.abs_time_s[rows]
    out["row"] = rows
    delay = np.full(rows.size, np.nan)
    if PILOT_DELAY in ph.info:
        d = np.asarray(ph.info[PILOT_DELAY], dtype=np.float64)
        half = max(0, int(round(0.5 * average_s / ph.block_seconds)))
        for i, r in enumerate(rows):
            near = d[max(r - half, 0):r + half + 1]
            if np.isfinite(near).any():
                delay[i] = np.nanmean(near)
    out["pilot_delay_s"] = delay
    return out


def tick_difference(lower: Phasors, upper: Phasors, *, columns: Sequence[int] = (0, 0), pilot_delay: bool = True,
                    period_s: float = 1.0, pilot_spacing_hz: float = 10e6 / 1024, calibration_s: float = 0.0,
                    average_s: float = 60.0, match_s: float = 5.0) -> dict:
    """Tick time of ``upper`` minus that of ``lower``, stack by stack.

    lower, upper:     two bands of one board after ``TickTimer`` (and
                      ``PilotReference``), on one sample clock and epoch,
                      their channels starting at the same sample.
    columns:          the carrier's column in each.
    pilot_delay:      remove each band's chain delay with its pilots (see
                      the module notes); False for the plain difference.
    period_s:         the tick period; the difference is taken within half
                      of it either side of zero.
    pilot_spacing_hz: frequency between a band's two pilots.
    calibration_s:    known difference, upper minus lower, between the
                      bands' pilot delays that is not chain delay (their
                      injection paths).
    average_s:        as in ``stacks``.
    match_s:          stacks of the two bands are paired when their times
                      are within this.

    Returns, one row per stack that both bands have:

        time_s        mean of the two stacks' times
        difference_s  the difference, corrected if ``pilot_delay`` (NaN
                      where a band has no pilot delay)
        sigma_s       from the two tick times' standard deviations; the
                      pilots' noise is not included (tens of ns)
        raw_s         the plain difference
        chain_s       what was removed: the chain delay of ``upper`` minus
                      that of ``lower``, folded; NaN without pilots
        flags         the two stacks' flags, either set
    """
    if lower.epoch_s != upper.epoch_s:
        raise ValueError("the two bands must share an epoch (the channels of one board)")
    if not pilot_spacing_hz > 0 or not period_s > 0:
        raise ValueError("bad pilot spacing or period")
    a, b = stacks(lower, columns[0], average_s=average_s), stacks(upper, columns[1], average_s=average_s)
    if pilot_delay and not (PILOT_DELAY in lower.info and PILOT_DELAY in upper.info):
        raise ValueError("no pilot_delay_s: put the phasors through PilotReference, or give pilot_delay=False")
    ia, ib = [], []
    for i, t in enumerate(a["time_s"]):
        if b["time_s"].size == 0:
            break
        j = int(np.argmin(np.abs(b["time_s"] - t)))
        if abs(b["time_s"][j] - t) <= match_s:
            ia.append(i)
            ib.append(j)
    ia, ib = np.array(ia, dtype=int), np.array(ib, dtype=int)

    def fold(x, span):
        return x - span * np.round(x / span)

    raw = fold(b["tick_s"][ib] - a["tick_s"][ia], period_s)
    chain = fold(b["pilot_delay_s"][ib] - a["pilot_delay_s"][ia] - calibration_s, 1.0 / pilot_spacing_hz)
    return {
        "time_s": 0.5 * (a["time_s"][ia] + b["time_s"][ib]),
        "difference_s": raw - chain if pilot_delay else raw.copy(),
        "sigma_s": np.hypot(a["sigma_s"][ia], b["sigma_s"][ib]),
        "raw_s": raw,
        "chain_s": chain,
        "flags": a["flags"][ia] | b["flags"][ib],
    }
