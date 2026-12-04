"""DEFERRED (2026-12-02): BurstTimer with channel-filter modelling.

Saved copy of wwvdsp/dsp/burst.py from before the filter-response parts
were removed at the user's request (see docs/plans/reference_link.md,
Deferred decisions, item 3). Not imported or tested; kept for reference.
The parts removed from the live module: the ``response`` and
``filter_delay_s`` arguments, and their use in ``_replica`` and in the
reference-point offset.
"""

"""Timing of the beacons' once-a-minute BPSK bursts.

See ``docs/plans/reference_link.md``. In the last second of every minute each
beacon's carrier is BPSK-modulated by a 127-chip maximal-length sequence at
128 chips/s, rectangular chips, starting at a fixed time on the
transmitter's GPSDO. ``BurstTimer`` finds each burst in one beacon channel
and measures when it arrived on the receiver's sample counter. The bursts do
two jobs only: they fix the 125 ns ambiguity of the carrier-pair timing,
and they give the windows that ``CarrierTracker`` blanks. Phase and Doppler
never use them.

Method
------
The replica is built in the frequency domain from the exact spectrum of a
burst of rectangular chips,

    S(f) = Tc sinc(f Tc) exp(-j pi f Tc) sum_j c_j exp(-j 2 pi f j Tc),

so there is nothing to truncate or interpolate, and a delay of any fraction
of a sample is exact. The carrier is +1 either side of the burst, and the
replica includes it: a guard of plain carrier either side of the burst, in
which the signal is known too. The channel is turned down by the tracked
carrier frequency, so the replica is in the carrier's frame; the channel
filter, if given, is applied as it is seen from the carrier,
``H(f + f0) / H(f0)``, and its delay as a linear phase.

1. Coarse: correlate with the chips alone by FFT, over the whole minute
   when searching, or a few chips around the prediction once found.
2. Detection: the peak must stand ``detect_db`` above the largest
   correlation more than two chips away (the m-sequence's own sidelobes are
   about 20 dB down; another beacon's sequence, or noise, gives no such
   peak) and the burst's E/N0 must exceed ``min_snr_db``.
3. Fine: Newton steps on the magnitude of the correlation with the full
   replica (burst and carrier guards), jointly over a continuous delay and a
   residual carrier frequency; the carrier phase and amplitude are fitted
   too. The frequency must be free: wherever the channel filter is not
   symmetric about the carrier (a carrier 500 Hz off the centre of a
   +-3.2 kHz channel, say), the envelope is complex and delay couples to
   frequency, by about 24 ns per millihertz there and 95 ns per millihertz
   at 1750 Hz off. Freeing it costs nothing measurable, because the plain
   carrier in the guards fixes the frequency: the delay's bound grows by
   0.002 % and 0.02 % in those two cases.
4. Noise: from the residual after subtracting the fitted replica, so model
   error (an unmodelled filter, carrier phase wander within the burst) makes
   the reported standard deviation pessimistic, never optimistic.

The reference point. A receiver clock off by ``eps`` stretches the burst by
``eps`` (about 1 us for 1 ppm), and a fit with an unstretched replica then
times correctly only one point of the burst: the centroid of its timing
information, as seen through the fit with its nuisance parameters. For the
30 m sequence that is about 31 ms from the burst's centre, which would be a
31 ns bias per ppm if the centre were reported. The timer computes that
point from the replica and reports its arrival (``ref_sample``) together
with its offset after chip 0 in transmitter time (``ref_offset_s``), so the
pair is exact whatever the clock's rate.

The channel filter: when it matters (deferred decision 3 in the plan)
--------------------------------------------------------------------
Rectangular chips put timing information (the burst's energy times
frequency squared) evenly from about 128 Hz out to the channel's edge. A
replica without the channel filter therefore measures the filter's phase
delay averaged over the whole channel, weighted toward its edges. Only the
filter's phase matters: with the carrier phase removed, its gain only
weights that average and adds no bias, even when lopsided. So:

- A linear-phase filter (CIC, half-band, symmetric FIR: the usual DDC
  stages, and the AD9363's decimators) only adds a constant delay, exactly
  (taps - 1) / 2 samples per stage, wherever the carrier sits in the
  channel. Give it as ``filter_delay_s``; no measurement needed. Identical
  boards (the base and station A) cancel anyway when burst times are
  differenced.
- A non-linear-phase filter (an IIR decimator) gives a bias that also
  depends on where the carrier sits. For order-6 Butterworth or elliptic
  filters at 20 kHz in a 48 kSPS channel, computed: about 15 us in all,
  changing by 0.1 / 6 to 8 / 36 to 49 / 385 to 657 ns as the carrier moves
  50 / 500 / 1250 / 5000 Hz from the centre, and 3 to 4 us away from the
  filter's group delay at the carrier. Give its response as ``response``,
  or keep the carrier near the channel centre.
- The cost is never phase jitter. A slowly varying bias matters only if it
  exceeds about 30 ns, when the ambiguity integer can be chosen wrong; that
  shifts the station's timestamps by a constant 125 ns and nothing else.

Whether the TRX-Duo's DDC is linear-phase is still to be found out.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np

_ACQUIRE, _TRACK = "acquire", "track"


@dataclass(frozen=True)
class BurstTime:
    """One timed burst."""

    ref_sample: float
    """Sample counter (since the timer's last reset), fractional, at which
    the burst's reference point arrived at the channel filter's input."""
    ref_offset_s: float
    """Time of the reference point after the start of chip 0, on the
    transmitter's clock. Close to the burst's centre; see the module notes."""
    sigma_samples: float
    """Standard deviation of ``ref_sample`` from the measured noise."""
    snr_db: float
    """Burst energy over noise density, E/N0, dB."""
    amplitude: float
    """Carrier amplitude fitted to the burst and its guards."""
    peak_db: float
    """Correlation peak over the largest one more than two chips away."""
    freq_hz: float
    """Carrier frequency found in the burst, against the one given."""

    def ref_s(self, sample_rate: float) -> float:
        return self.ref_sample / sample_rate

    def sigma_s(self, sample_rate: float) -> float:
        return self.sigma_samples / sample_rate

    def cn0_dbhz(self, chips: int = 127, chip_rate: float = 128.0) -> float:
        return self.snr_db - 10 * np.log10(chips / chip_rate)


def burst_spectrum(f_hz: np.ndarray, chips: np.ndarray, chip_rate: float) -> np.ndarray:
    """Fourier transform of a burst of rectangular chips, chip 0 starting at
    t = 0, values ``chips`` (+1 / -1) and zero outside."""
    f = np.asarray(f_hz, dtype=np.float64)
    tc = 1.0 / chip_rate
    j = np.arange(chips.size) * tc
    out = np.empty(f.shape, dtype=np.complex128)
    flat_f, flat_o = f.reshape(-1), out.reshape(-1)
    for sl in np.array_split(np.arange(flat_f.size), max(1, flat_f.size // 4096)):
        flat_o[sl] = np.exp(-2j * np.pi * np.outer(flat_f[sl], j)) @ chips
    return tc * np.sinc(f * tc) * np.exp(-1j * np.pi * f * tc) * out


class BurstTimer:
    """Streaming timer of one beacon's bursts.

    sample_rate:     complex samples per second of the beacon's channel.
    chips:           the burst's +1 / -1 sequence.
    chip_rate:       chips per second.
    period_s:        time between bursts on the transmitter's clock.
    carrier_hz:      nominal carrier frequency in the channel; ``process``
                     can pass the tracker's current value instead.
    response:        channel filter's complex response as a function of
                     frequency in the channel (Hz), its delay included or
                     not; None for flat. Only its phase matters.
    filter_delay_s:  a pure delay to add to ``response``: the known delay of
                     linear-phase stages.
    guard_s:         plain carrier either side of the burst in the replica.
    taper_from:      data and replica are both tapered to zero at the
                     channel's Nyquist frequency, from this fraction of it
                     (raised cosine), so that a replica described by its
                     delay alone has no edge where the channel has its
                     stop band. Set it at or above the channel's passband.
    search_chips:    once found, the next burst is searched this far either
                     side of its prediction.
    detect_db:       detection: peak over the largest correlation more than
                     two chips away.
    min_snr_db:      detection: least burst E/N0.
    max_misses:      after this many predicted bursts not found, search the
                     whole period again.

    ``process(x, carrier_hz)`` takes consecutive samples and returns the
    ``BurstTime`` of every burst completed in them. Searching needs a full
    period plus a burst of samples; after that each burst is reported as
    soon as its samples are in. ``next_window`` gives the predicted span of
    the next burst on the sample counter, for ``CarrierTracker.blank``.
    """

    def __init__(
        self,
        sample_rate: float,
        chips: np.ndarray,
        chip_rate: float = 128.0,
        period_s: float = 60.0,
        *,
        carrier_hz: float = 0.0,
        response: Callable[[np.ndarray], np.ndarray] | None = None,
        filter_delay_s: float = 0.0,
        guard_s: float = 0.05,
        taper_from: float = 0.8,
        search_chips: float = 4.0,
        detect_db: float = 10.0,
        min_snr_db: float = 20.0,
        max_misses: int = 3,
    ):
        chips = np.asarray(chips, dtype=np.float64)
        if chips.ndim != 1 or chips.size < 7 or not np.isin(chips, (-1.0, 1.0)).all():
            raise ValueError("chips must be a sequence of +1 and -1")
        burst_s = chips.size / chip_rate
        if sample_rate < 4 * chip_rate or period_s < burst_s + 4 * guard_s or guard_s <= 0:
            raise ValueError("bad sample rate, period or guard")
        self.sample_rate = float(sample_rate)
        self.chips = chips
        self.chip_rate = float(chip_rate)
        self.period_s = float(period_s)
        self.burst_s = burst_s
        self.carrier_hz = float(carrier_hz)
        self.response = response
        self.filter_delay_s = float(filter_delay_s)
        self.search_chips = float(search_chips)
        if not 0 < taper_from <= 1:
            raise ValueError("taper_from must be in (0, 1]")
        self.taper_from = float(taper_from)
        self.detect_db = float(detect_db)
        self.min_snr_db = float(min_snr_db)
        self.max_misses = int(max_misses)

        fs = self.sample_rate
        self._pre = int(np.ceil(guard_s * fs))             # replica samples before chip 0
        self._burst_n = burst_s * fs                        # burst length, samples (fractional)
        self._mr = 1 << int(np.ceil(np.log2(2 * self._pre + self._burst_n + 2)))
        self._f = np.fft.fftfreq(self._mr, 1.0 / fs)
        # Spectra of the chips alone and of the chips minus one (the
        # carrier's +1 is added in the time domain) on the FFT grid, before
        # the shift to chip 0 at sample ``_pre``; bins that wrap past the
        # channel's Nyquist frequency are recomputed per search.
        self._chips_base = burst_spectrum(self._f, chips, chip_rate)
        self._dip_base = burst_spectrum(self._f, chips - 1.0, chip_rate)
        self._period_n = self.period_s * fs
        self.reset()

    # -- state --------------------------------------------------------------

    def reset(self) -> None:
        """Forget everything and restart the sample counter at zero."""
        self._buf = np.empty(0, dtype=np.complex128)
        self._buf_start = 0            # sample counter of _buf[0]
        self._received = 0             # samples received since reset
        self._rot_cycles = 0.0         # derotation phase at the next sample, cycles
        self._mode = _ACQUIRE
        self._expected = None          # predicted replica start (sample counter)
        self._misses = 0

    @property
    def locked(self) -> bool:
        return self._mode == _TRACK

    def next_window(self, margin_s: float = 0.002) -> tuple[int, int] | None:
        """Predicted span of the next burst as received (filter delay
        included), widened by ``margin_s`` either side; None until a burst
        has been found."""
        if self._expected is None:
            return None
        delay = self._delay_s() * self.sample_rate
        lo = self._expected + self._pre + delay - margin_s * self.sample_rate
        hi = self._expected + self._pre + self._burst_n + delay + margin_s * self.sample_rate
        return int(np.floor(lo)), int(np.ceil(hi))

    # -- streaming ----------------------------------------------------------

    def process(self, x: np.ndarray, carrier_hz: float | None = None) -> list[BurstTime]:
        """Add consecutive samples, turned down by ``carrier_hz`` (the
        carrier's frequency in the channel; default the nominal one)."""
        x = np.asarray(x)
        if x.ndim != 1:
            raise ValueError("expected a one-dimensional array of samples")
        f = self.carrier_hz if carrier_hz is None else float(carrier_hz)
        n = np.arange(x.size)
        rot = np.exp(-2j * np.pi * (self._rot_cycles % 1.0 + f * n / self.sample_rate))
        self._rot_cycles = (self._rot_cycles + f * x.size / self.sample_rate) % 1.0
        self._buf = np.concatenate([self._buf, x * rot])
        self._received += x.size
        self._f0 = f
        out = []
        while True:
            found = self._step()
            if found is None:
                break
            if found is not False:
                out.append(found)
        return out

    def _step(self):
        """One search if enough samples are in: a BurstTime, False (searched,
        nothing found), or None (not enough samples yet)."""
        mr = self._mr
        if self._mode == _ACQUIRE:
            need = int(np.ceil(self._period_n)) + mr
            if self._buf.size < need:
                return None
            lo, hi = self._buf_start, self._buf_start + need - mr
            result = self._search(lo, hi)
            if result is None:
                # No burst in this period (faded, or absent): move on by one.
                self._drop(self._buf_start + int(self._period_n))
                return False
            self._mode = _TRACK
            self._misses = 0
            return self._found(result)

        m = self.search_chips * self.sample_rate / self.chip_rate
        lo = int(np.floor(self._expected - m))
        hi = int(np.ceil(self._expected + m))
        if self._buf_start + self._buf.size < hi + mr:
            return None
        result = self._search(max(lo, self._buf_start), hi)
        if result is None:
            self._misses += 1
            self._expected += self._period_n
            if self._misses > self.max_misses:
                self._mode = _ACQUIRE
                self._expected = None
                self._drop(hi)
            else:
                self._drop(int(np.floor(self._expected - m)))
            return False
        self._misses = 0
        return self._found(result)

    def _found(self, result):
        start, bt = result
        self._expected = start + self._period_n
        m = self.search_chips * self.sample_rate / self.chip_rate
        self._drop(int(np.floor(self._expected - m)))
        return bt

    def _drop(self, upto: int) -> None:
        k = min(max(upto - self._buf_start, 0), self._buf.size)
        self._buf = self._buf[k:]
        self._buf_start += k

    # -- one search ---------------------------------------------------------

    def _delay_s(self) -> float:
        return self.filter_delay_s

    def _replica(self):
        """Spectra, in the carrier's frame, of the chips-only and the full
        replica, and the angular frequency of each bin, rad per sample.

        After the channel is turned down by the carrier frequency f0, FFT
        bin f holds what was at channel frequency fch = f + f0 wrapped into
        the channel, which is f' = fch - f0 from the carrier: f itself
        except for the bins that wrapped. The replica uses f', the channel
        filter is evaluated at fch, and the taper is in the channel's
        frame."""
        fs, f0 = self.sample_rate, self._f0
        fch = (self._f + f0 + fs / 2) % fs - fs / 2
        fp = fch - f0
        chips_s, dip_s = self._chips_base.copy(), self._dip_base.copy()
        wrapped = np.abs(fp - self._f) > fs / 4
        if wrapped.any():
            chips_s[wrapped] = burst_spectrum(fp[wrapped], self.chips, self.chip_rate)
            dip_s[wrapped] = burst_spectrum(fp[wrapped], self.chips - 1.0, self.chip_rate)
        g = fs * np.exp(-2j * np.pi * fp * (self._pre / fs + self._delay_s()))
        if self.response is not None:
            h = np.asarray(self.response(fch), dtype=np.complex128)
            h0 = complex(np.asarray(self.response(np.array([f0])))[0])
            if h0 == 0:
                raise ValueError("the channel response is zero at the carrier")
            g = g * h / h0
        u = np.clip((np.abs(fch) / (fs / 2) - self.taper_from) / max(1 - self.taper_from, 1e-12), 0.0, 1.0)
        taper = 0.5 + 0.5 * np.cos(np.pi * u)
        return chips_s * g * taper, dip_s * g * taper, taper, 2 * np.pi * fp / fs

    def _search(self, lo: int, hi: int):
        """Find a burst whose replica starts between counters ``lo`` and
        ``hi``; return (replica start, BurstTime) or None."""
        mr, fs = self._mr, self.sample_rate
        chips_spec, dip_spec, taper, w = self._replica()
        chips_r = np.fft.ifft(chips_spec)
        full_r = 1.0 + np.fft.ifft(dip_spec)
        full_spec = np.fft.fft(full_r)

        a, b = lo - self._buf_start, hi - self._buf_start
        seg = self._buf[a:b + mr]
        size = 1 << int(np.ceil(np.log2(seg.size + mr)))
        corr = np.fft.ifft(np.fft.fft(seg, size) * np.conj(np.fft.fft(chips_r, size)))[:b - a + 1]
        power = np.abs(corr) ** 2
        k = int(np.argmax(power))
        guard = int(np.ceil(2 * fs / self.chip_rate))
        off = np.ones(power.size, dtype=bool)
        off[max(k - guard, 0):k + guard + 1] = False
        peak_db = 10 * np.log10(power[k] / power[off].max()) if off.any() else np.inf
        if peak_db < self.detect_db:
            return None

        # Fine delay and frequency on the full replica, by Newton steps on
        # |C|^2, C the correlation of the segment (turned by -nu) with the
        # replica delayed by d.
        x = seg[k:k + mr]
        m = np.arange(mr) - mr / 2
        fc = np.conj(full_spec) * taper / mr
        d, nu = 0.0, 0.0
        for _ in range(30):
            y = x * np.exp(-2j * np.pi * nu * m)
            y0, y1, y2 = np.fft.fft(y), np.fft.fft(-2j * np.pi * m * y), np.fft.fft(-((2 * np.pi * m) ** 2) * y)
            e = fc * np.exp(1j * w * d)
            c, cd, cdd = np.sum(y0 * e), np.sum(1j * w * y0 * e), np.sum(-(w**2) * y0 * e)
            cn, cnn, cdn = np.sum(y1 * e), np.sum(y2 * e), np.sum(1j * w * y1 * e)
            grad = 2 * np.real(np.conj(c) * np.array([cd, cn]))
            hess = 2 * np.real(np.array([
                [np.conj(cd) * cd + np.conj(c) * cdd, np.conj(cd) * cn + np.conj(c) * cdn],
                [np.conj(cn) * cd + np.conj(c) * cdn, np.conj(cn) * cn + np.conj(c) * cnn]]))
            if not (np.linalg.eigvalsh(hess) < 0).all():
                break
            step = -np.linalg.solve(hess, grad)
            step = np.clip(step, [-1.0, -1.0 / mr], [1.0, 1.0 / mr])
            d, nu = d + float(step[0]), nu + float(step[1])
            if abs(step[0]) < 1e-9 and abs(step[1]) < 1e-12:
                break
        # Amplitude and noise, in the frequency domain with the data tapered
        # like the replica; the noise is scaled back to white noise.
        ys = np.fft.fft(x * np.exp(-2j * np.pi * nu * m)) * taper
        rs = full_spec * np.exp(-1j * w * d)
        amp = np.vdot(rs, ys) / np.vdot(rs, rs).real
        resid = ys - amp * rs
        noise_var = float(np.sum(np.abs(resid) ** 2) / mr**2 / np.mean(taper**2))
        snr_db = 10 * np.log10(abs(amp) ** 2 * self._burst_n / noise_var) if noise_var > 0 else np.inf
        if snr_db < self.min_snr_db:
            return None

        # Bound and reference point from the linearised fit: parameters delay,
        # frequency, and the complex amplitude (two columns).
        dr = np.fft.ifft(1j * w * full_spec)            # derivative of the replica
        cols = [-dr, 2j * np.pi * m * full_r, full_r, 1j * full_r]
        gram = np.array([[np.real(np.vdot(a_, b_)) for b_ in cols] for a_ in cols])
        inv = np.linalg.inv(gram)
        sigma = float(np.sqrt(noise_var / (2 * abs(amp) ** 2) * inv[0, 0]))
        # A stretch about segment coordinate m = 0 perturbs the replica by
        # -eps m r'; the fitted delay moves by eps * k1, and a pure delay of
        # one sample (-r') by one sample, so a stretch about m = k1 leaves
        # the delay unbiased.
        k1 = float((inv @ np.array([np.real(np.vdot(c_, -m * dr)) for c_ in cols]))[0])

        chip0 = lo + k + d + self._pre                  # chip 0 at the filter input, fitted
        offset = mr / 2 + k1 - self._pre - self._delay_s() * fs
        bt = BurstTime(ref_sample=float(chip0 + offset), ref_offset_s=float(offset / fs),
                       sigma_samples=sigma, snr_db=float(snr_db), amplitude=float(abs(amp)),
                       peak_db=float(peak_db), freq_hz=float(nu * fs))
        start = lo + k + d
        return start, bt
