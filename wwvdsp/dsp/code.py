"""Spread-spectrum reference beacons: the code and its tracker.

See ``docs/plans/reference_link.md``. Each beacon is a carrier with binary
phase modulation by a maximal-length sequence (2047 chips at 2 kchip/s,
root-raised-cosine chips). An offsite receiver correlates against a replica
of the code at the direct-path delay: the code is removed ("wiped off"), and
what is left is a steady carrier whose phase is measured exactly as for a
WWV tone. A sky-wave copy of the beacon arrives some chips later and leaks
into the result only by the raised-cosine pulse at that delay.

``ReferenceCode``
    The chip sequence and its shaped waveform, sampled at any chip phase.

``CodeIntegrator``
    Samples of one beacon channel in, ``Phasors`` out, one block per
    ``block_seconds`` on the same sample counter as the WWV channels, so
    that the outputs can be joined with ``Phasors.join_columns``. It finds
    the code by an FFT search over delay and frequency, then tracks the
    delay (early-late) and the carrier (phase-locked, frequency-aided), and
    carries the carrier steering in ``info[STEER_PHASE]``.

The replica is real, so the wiped-off phase does not depend on the delay
estimate: a delay error only lowers the amplitude.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Sequence

import numpy as np

from .coherent import _BLACKMAN_HARRIS, _NOISE_BINS
from .phasors import STEER_PHASE, Phasors

BEACON_TAPS = {"30m": (11, 2), "17m": (11, 8, 5, 2)}
"""Feedback polynomials (exponents of x^11 + ... + 1) of the two beacons'
sequences. They are a preferred pair: their periodic cross-correlation is at
most 65 / 2047 (-30 dB), so a channel tuned to the wrong beacon cannot lock."""


def mls(taps: Sequence[int]) -> np.ndarray:
    """Maximal-length sequence as +1 / -1 chips.

    ``taps`` lists the exponents of the feedback polynomial except the
    constant term, e.g. (11, 2) for x^11 + x^2 + 1, which must be primitive.
    The register starts with all ones.
    """
    n = max(taps)
    if n < 2 or any(t < 1 for t in taps):
        raise ValueError("taps must be positive exponents with the degree the largest")
    length = 2**n - 1
    a = np.ones(length + n, dtype=np.uint8)
    inner = [t for t in taps if t < n]
    for k in range(length):
        v = a[k]
        for t in inner:
            v ^= a[k + t]
        a[k + n] = v
    chips = 1.0 - 2.0 * a[:length]
    if (np.fft.ifft(np.abs(np.fft.fft(chips)) ** 2).real[1:] > 0).any():
        raise ValueError("the polynomial is not primitive: not a maximal-length sequence")
    return chips


def rrc_response(f_hz, chip_rate: float, rolloff: float) -> np.ndarray:
    """Amplitude response of a root-raised-cosine chip filter (1 at DC)."""
    a = np.abs(np.asarray(f_hz, dtype=np.float64)) / chip_rate
    lo, hi = (1 - rolloff) / 2, (1 + rolloff) / 2
    with np.errstate(invalid="ignore", divide="ignore"):
        edge = np.cos(np.pi / (2 * rolloff) * (a - lo)) if rolloff > 0 else np.zeros_like(a)
    return np.where(a <= lo, 1.0, np.where(a <= hi, edge, 0.0))


class ReferenceCode:
    """A periodic, root-raised-cosine shaped binary code.

    chips:      the +1 / -1 sequence (one period).
    chip_rate:  chips per second.
    rolloff:    excess bandwidth of the chip filter.
    oversample: table points per chip; the waveform is interpolated
                linearly between them.

    The waveform is built from its Fourier series, so it is exactly periodic
    with no truncation of the filter; it is scaled to unit mean square. Chip
    ``k`` is centred at chip phase ``k``.
    """

    def __init__(self, chips: np.ndarray, chip_rate: float = 2000.0, rolloff: float = 0.4,
                 oversample: int = 64):
        chips = np.asarray(chips, dtype=np.float64)
        if chips.ndim != 1 or chips.size < 2 or not np.isin(chips, (-1.0, 1.0)).all():
            raise ValueError("chips must be a sequence of +1 and -1")
        if not 0 < rolloff <= 1 or chip_rate <= 0 or oversample < 4:
            raise ValueError("bad chip rate, roll-off or oversampling")
        self.chips = chips
        self.length = chips.size
        self.chip_rate = float(chip_rate)
        self.rolloff = float(rolloff)
        self.oversample = int(oversample)
        self.period_s = self.length / self.chip_rate

        m = self.length * self.oversample
        k = np.fft.fftfreq(m, 1.0 / m).round().astype(int)
        spectrum = np.fft.fft(chips)[k % self.length] * rrc_response(k / self.period_s, chip_rate, rolloff)
        table = np.fft.ifft(spectrum).real
        table /= np.sqrt(np.mean(table**2))
        self._table = np.append(table, table[0])
        acf = np.fft.ifft(np.abs(np.fft.fft(table)) ** 2).real
        acf /= acf[0]
        self._acf = np.append(acf, acf[0])

    @classmethod
    def beacon(cls, name: str, **kw) -> "ReferenceCode":
        """The code of beacon ``"30m"`` or ``"17m"`` (see ``BEACON_TAPS``)."""
        return cls(mls(BEACON_TAPS[name]), **kw)

    def _lookup(self, table, phase):
        p = np.mod(np.asarray(phase, dtype=np.float64), self.length) * self.oversample
        i = np.floor(p).astype(np.int64)
        i = np.minimum(i, self.length * self.oversample - 1)
        u = p - i
        return table[i] * (1 - u) + table[i + 1] * u

    def sample(self, chip_phase) -> np.ndarray:
        """The shaped waveform at the given chip phases (any real values)."""
        return self._lookup(self._table, chip_phase)

    def autocorrelation(self, lag_chips) -> np.ndarray:
        """Periodic autocorrelation of the waveform, 1 at zero lag: the
        raised-cosine pulse, plus the sequence's -1/length off the peak."""
        return self._lookup(self._acf, lag_chips)


_ACQUIRE, _TRACK = "acquire", "track"


class CodeIntegrator:
    """Streaming code tracker and carrier-phase integrator for one beacon.

    sample_rate:       complex samples per second of the beacon's channel.
    code:              the beacon's ``ReferenceCode``.
    carrier_offset_hz: nominal frequency of the carrier in the channel.
    block_seconds:     output block length, as for the WWV channels.
    search_hz:         acquisition searches the carrier this far either side
                       of nominal (+-20 Hz for a 1 ppm crystal at 18 MHz;
                       the Ham It Up's tolerance at the upconverter station).
    center_hz, epoch_s: as for ``CoherentIntegrator``.
    spacing_chips:     early-late correlator spacing, either side of prompt.
    profile_lags:      lags, in chips after the prompt, at which the delay
                       profile is reported each block; None for none.
    detect_db:         acquisition threshold: correlation peak power over the
                       mean off-peak power of the best frequency bin. Noise
                       alone reaches about 13 dB, the other beacon's code
                       about 6 dB; a beacon at 40 dB-Hz gives 40 dB.
    min_cn0:           blocks below this C/N0 are invalid and the loops coast.
    max_coast_s:       after this long without a valid block, search again.
    pll, fll, dll:     loop gains (see ``_update``).

    Output: one row per block, from the first sample, so the blocks line up
    with a ``CoherentIntegrator`` on the same sample counter. Rows before
    lock, and while coasting, are invalid (NaN). The phasor is the
    wiped-off carrier against the steered carrier; the steering phase,
    relative to ``carrier_offset_hz``, is in ``info[STEER_PHASE]``, so that
    steering plus residual is the carrier's full phase. ``info`` also has,
    per block and tone (one tone): ``code_delay_s`` (arrival time of chip 0
    modulo the period, on this receiver's sample clock; NaN before lock),
    ``carrier_hz`` (frequency of the steered carrier in the channel) and,
    with ``profile_lags``, ``delay_profile`` (complex correlation at each
    lag, same units as the phasor, shape (n_blocks, 1, n_lags)).

    Noise density is measured from the quadrature part of the wiped-off
    signal, after turning the carrier to the real axis. The in-phase part
    carries the code's self-noise (the product of the shaped code with its
    replica is not constant), which equals thermal noise at about
    100 dB-Hz: harmless offsite, but the base may see the beacons stronger
    than that. The quadrature estimate holds to 130 dB-Hz. A strong
    sky-wave copy is not in phase and adds to the estimate, so under a
    strong echo the reported noise is pessimistic.
    """

    def __init__(
        self,
        sample_rate: float,
        code: ReferenceCode,
        carrier_offset_hz: float,
        block_seconds: float = 1.024,
        *,
        search_hz: float = 20.0,
        center_hz: float | None = None,
        epoch_s: float = 0.0,
        spacing_chips: float = 0.5,
        profile_lags: Sequence[float] | None = tuple(np.arange(-2.0, 14.01, 0.5)),
        detect_db: float = 20.0,
        min_cn0: float = 30.0,
        max_coast_s: float = 30.0,
        pll: tuple[float, float] = (0.3, 0.05),
        fll: float = 0.1,
        dll: tuple[float, float] = (0.2, 0.02),
    ):
        n = sample_rate * block_seconds
        if abs(n - round(n)) > 1e-9 or round(n) < 2 * int(_NOISE_BINS[-1]) + 2:
            raise ValueError("block_seconds must be a whole, sufficient number of samples")
        if sample_rate < 2 * code.chip_rate:
            raise ValueError("sample rate too low for the code's bandwidth")
        self.sample_rate = float(sample_rate)
        self.code = code
        self.carrier_offset_hz = float(carrier_offset_hz)
        self.block_len = int(round(n))
        self.block_seconds = self.block_len / self.sample_rate
        self.search_hz = float(search_hz)
        self.center_hz = None if center_hz is None else np.array([float(center_hz)])
        self.epoch_s = float(epoch_s)
        self.spacing = float(spacing_chips)
        self.profile_lags = None if profile_lags is None else np.asarray(profile_lags, dtype=np.float64)
        self.detect_db = float(detect_db)
        self.min_cn0 = float(min_cn0)
        self.max_coast_s = float(max_coast_s)
        self.pll, self.fll, self.dll = tuple(pll), float(fll), tuple(dll)
        # As CoherentIntegrator computes it for a rectangular window, so that
        # the two outputs can be joined.
        self.variance_factor = self.sample_rate * self.block_len / self.block_len**2
        self.period_samples = int(round(code.period_s * self.sample_rate))

        # Delay discriminator slope: D = Re[(E - L) conj P] / |P|^2 against
        # the chip error, from the code's own autocorrelation.
        eps = 1e-3
        r = code.autocorrelation
        disc = [(r(e - self.spacing) - r(e + self.spacing)) / r(e) for e in (-eps, eps)]
        self._dll_slope = float((disc[1] - disc[0]) / (2 * eps))

        m = np.arange(self.block_len)
        k = 2 * np.pi * m / self.block_len
        a = _BLACKMAN_HARRIS
        self._noise_window = a[0] - a[1] * np.cos(k) + a[2] * np.cos(2 * k) - a[3] * np.cos(3 * k)
        self._noise_window_energy = float(np.sum(self._noise_window**2))
        self._nominal = np.exp(-2j * np.pi * self.carrier_offset_hz * m / self.sample_rate)
        self._cycles_per_block = Fraction(self.carrier_offset_hz) * self.block_len / Fraction(self.sample_rate)
        self.reset()

    # -- state -------------------------------------------------------------

    def reset(self) -> None:
        """Forget everything and restart time at zero."""
        self._pending = np.empty(0, dtype=np.complex128)
        self._blocks_done = 0
        self._dev_cycles = 0.0          # steering cycles at the next block start, in full
        self._dev_hz = 0.0              # steering deviation for the next block
        self._freq_state = 0.0
        self._start_acquisition()

    def _start_acquisition(self):
        self._mode = _ACQUIRE
        self._acq = np.empty(0, dtype=np.complex128)
        self._acq_start = self._blocks_done * self.block_len
        self._chip = 0.0                # chip phase at the next block start
        self._chip_rate = self.code.chip_rate / self.sample_rate   # chips per sample
        self._coast_s = 0.0

    @property
    def locked(self) -> bool:
        return self._mode == _TRACK

    # -- streaming ---------------------------------------------------------

    def flush(self) -> Phasors:
        """End of a run: drop any partial block and restart time at zero."""
        self.reset()
        return self._phasors([])

    def process(self, x: np.ndarray) -> Phasors:
        """Add consecutive samples; return phasors for every block completed."""
        x = np.asarray(x)
        if x.ndim != 1:
            raise ValueError("expected a one-dimensional array of samples")
        data = np.concatenate([self._pending, x]) if self._pending.size else x
        n_blocks = data.size // self.block_len
        self._pending = np.array(data[n_blocks * self.block_len:], dtype=np.complex128)
        rows = []
        for b in range(n_blocks):
            rows.append(self._block(np.asarray(data[b * self.block_len:(b + 1) * self.block_len],
                                               dtype=np.complex128)))
        return self._phasors(rows)

    def _phasors(self, rows) -> Phasors:
        n = len(rows)
        first = self._blocks_done - n
        time_s = (first + np.arange(n) + 0.5) * self.block_seconds - 0.5 / self.sample_rate
        col = lambda key, dtype=np.float64: np.array([r[key] for r in rows], dtype=dtype).reshape(n, 1)
        phasor = col("phasor", np.complex128)
        info = {STEER_PHASE: col("steer"), "code_delay_s": col("delay"), "carrier_hz": col("carrier")}
        if self.profile_lags is not None:
            info["delay_profile"] = np.array([r["profile"] for r in rows], dtype=np.complex128).reshape(
                n, 1, self.profile_lags.size)
        valid = np.isfinite(phasor)
        return Phasors(time_s, phasor, col("noise"), self.variance_factor,
                       np.array([self.carrier_offset_hz]), self.block_seconds, valid=valid, info=info,
                       center_hz=self.center_hz, epoch_s=self.epoch_s)

    # -- one block ---------------------------------------------------------

    def _mix(self, block: np.ndarray, index: int) -> tuple[np.ndarray, float]:
        """Remove the steered carrier; return the mixed block and the steering
        phase at its centre. Advances the steering phase by one block."""
        start = float((self._cycles_per_block * index) % 1) + self._dev_cycles % 1
        dev = self._dev_hz
        m = np.arange(self.block_len)
        mixed = block * self._nominal * np.exp(-2j * np.pi * (start + dev * m / self.sample_rate))
        steer = 2 * np.pi * (self._dev_cycles + dev * 0.5 * (self.block_len - 1) / self.sample_rate)
        self._dev_cycles += dev * self.block_len / self.sample_rate
        return mixed, steer

    def _block(self, block: np.ndarray) -> dict:
        index = self._blocks_done
        self._blocks_done += 1
        carrier = self.carrier_offset_hz + self._dev_hz
        mixed, steer = self._mix(block, index)
        empty = dict(phasor=np.nan, noise=np.nan, steer=steer, delay=np.nan, carrier=carrier,
                     profile=np.full(0 if self.profile_lags is None else self.profile_lags.size, np.nan + 0j))

        if self._mode == _ACQUIRE:
            self._acq = np.concatenate([self._acq, block])
            while self._mode == _ACQUIRE and self._acq.size >= self.period_samples:
                if self._acquire(index + 1):
                    break
                # Not found: slide on by one block and wait for more samples.
                self._acq = self._acq[self.block_len:]
                self._acq_start += self.block_len
            return empty

        n = self.block_len
        chip = self._chip + self._chip_rate * np.arange(n)
        prompt_r = self.code.sample(chip)
        wiped = mixed * prompt_r
        p = wiped.mean()
        h = n // 2
        p1, p2 = wiped[:h].mean(), wiped[h:].mean()
        early = (mixed * self.code.sample(chip + self.spacing)).mean()
        late = (mixed * self.code.sample(chip - self.spacing)).mean()
        profile = empty["profile"]
        if self.profile_lags is not None:
            profile = np.array([(mixed * self.code.sample(chip - lag)).mean() for lag in self.profile_lags])

        # Residual frequency inside the block, from the two halves.
        half_s = h / self.sample_rate
        df_block = np.angle(p2 * np.conj(p1)) / (2 * np.pi * half_s) if abs(p1) and abs(p2) else 0.0
        noise = self._noise(wiped, np.angle(p), df_block)
        cn0 = 10 * np.log10(abs(p) ** 2 / noise) if noise > 0 else np.inf

        centre_chip = self._chip + self._chip_rate * 0.5 * (n - 1)
        centre_time = (index + 0.5) * self.block_seconds - 0.5 / self.sample_rate
        delay = (centre_time - centre_chip / self.code.chip_rate) % self.code.period_s

        self._chip = (self._chip + self._chip_rate * n) % self.code.length
        if cn0 >= self.min_cn0:
            self._coast_s = 0.0
            self._update(p, early, late, df_block)
            return dict(phasor=p, noise=noise, steer=steer, delay=delay, carrier=carrier, profile=profile)

        self._coast_s += self.block_seconds
        if self._coast_s > self.max_coast_s:
            self._start_acquisition()
        return dict(empty, delay=delay)

    def _noise(self, wiped, phase, df_block) -> float:
        """Noise density from the quadrature part of the wiped-off block."""
        n = wiped.size
        t = (np.arange(n) - 0.5 * (n - 1)) / self.sample_rate
        q = (wiped * np.exp(-1j * (phase + 2 * np.pi * df_block * t))).imag
        spectrum = np.fft.fft(q * self._noise_window)
        side = np.concatenate([spectrum[_NOISE_BINS], spectrum[-_NOISE_BINS]])
        mean_power = np.median(np.abs(side) ** 2) / np.log(2)
        # A real part carries half the complex noise's power.
        return 2 * mean_power / (self.sample_rate * self._noise_window_energy)

    def _update(self, p, early, late, df_block) -> None:
        """Loops, once per valid block.

        Carrier: a phase-locked loop on the block phasor (proportional gain
        ``pll[0]``, integral ``pll[1]``) with frequency aiding from the two
        half-blocks (``fll``); it keeps the residual near zero so that the
        full phase can be unwrapped. The steering it applies is accounted
        exactly, so its noise does not reach the measurement.

        Code: early-late on the dot product with the prompt, normalised so
        that the discriminator is the chip error; proportional gain
        ``dll[0]`` on the chip phase, integral ``dll[1]`` on the chip rate.
        """
        a, b = self.pll
        T = self.block_seconds
        e = np.angle(p)
        self._freq_state += b * e / (2 * np.pi * T) + self.fll * df_block
        self._dev_hz = self._freq_state + a * e / (2 * np.pi * T)

        chip_error = float(np.real((early - late) * np.conj(p)) / abs(p) ** 2) / self._dll_slope
        chip_error = float(np.clip(chip_error, -0.5, 0.5))
        k1, k2 = self.dll
        self._chip = (self._chip + k1 * chip_error) % self.code.length
        self._chip_rate += k2 * chip_error / self.block_len

    # -- acquisition -------------------------------------------------------

    def _acquire(self, next_block: int) -> bool:
        """Search one code period of buffered samples over delay and frequency.

        Frequency bins one period apart are circular shifts of the
        spectrum, so each bin costs one inverse FFT; a second pass on the
        samples turned by half a bin fills in between. On success, sets the
        chip phase and carrier for block ``next_block`` and starts tracking.
        """
        npd = self.period_samples
        fs = self.sample_rate
        start = self._acq_start
        m = np.arange(npd)
        seg = self._acq[:npd] * np.exp(-2j * np.pi * self.carrier_offset_hz * ((start + m) / fs))
        rho = self.code.chip_rate / fs
        rep = np.conj(np.fft.fft(self.code.sample(rho * m)))
        bin_hz = fs / npd
        kmax = int(np.ceil(self.search_hz / bin_hz))
        shifts = np.arange(-kmax, kmax + 1)
        best = None
        for half in (0.0, 0.5):
            spec = np.fft.fft(seg * np.exp(-2j * np.pi * half * m / npd))
            for chunk in np.array_split(shifts, max(1, shifts.size // 64)):
                corr = np.fft.ifft(np.stack([np.roll(spec, -k) for k in chunk]) * rep, axis=1)
                power = np.abs(corr) ** 2
                for j, k in enumerate(chunk):
                    f = (k + half) * bin_hz
                    if abs(f) > self.search_hz + 0.5 * bin_hz:
                        continue
                    lag = int(np.argmax(power[j]))
                    if best is None or power[j, lag] > best[0]:
                        best = (power[j, lag], f, lag, power[j])
        if best is None:
            return False
        peak, f, lag, power = best
        guard = int(np.ceil(3 / rho))
        off = np.ones(npd, dtype=bool)
        off[(lag + np.arange(-guard, guard + 1)) % npd] = False
        if 10 * np.log10(peak / power[off].mean()) < self.detect_db:
            return False

        # Refine delay and frequency by parabolas through the neighbours.
        y = power[[(lag - 1) % npd, lag, (lag + 1) % npd]]
        den = y[0] - 2 * y[1] + y[2]
        frac = 0.5 * (y[0] - y[2]) / den if den < 0 else 0.0
        replica = self.code.sample(rho * (m - lag - frac))

        def power_at(f_hz):
            return abs(np.sum(seg * np.exp(-2j * np.pi * f_hz * m / fs) * replica)) ** 2

        lo, mid, hi = (power_at(f + d * bin_hz) for d in (-0.5, 0.0, 0.5))
        den = lo - 2 * mid + hi
        f_hat = f + (0.25 * (lo - hi) / den * bin_hz if den < 0 else 0.0)

        # Chip phase at the segment's first sample is -rho * delay; carry it
        # to the start of the next block.
        chip0 = -rho * (lag + frac)
        n_next = next_block * self.block_len
        self._chip = (chip0 + rho * (n_next - start)) % self.code.length
        self._chip_rate = rho
        self._dev_hz = f_hat
        self._freq_state = f_hat
        self._mode = _TRACK
        self._coast_s = 0.0
        self._acq = np.empty(0, dtype=np.complex128)
        return True
