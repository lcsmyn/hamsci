"""Carrier tracker for the reference beacons.

See ``docs/plans/reference_link.md``. Each beacon is a plain carrier for
59 s of every minute. In the last second it is BPSK-modulated by a short
code burst, for timing; every 10 minutes it is BPSK-modulated by the
identification. The carrier keeps its phase through both: the
transmitter's synthesizer runs on, and the XOR rests at "no inversion".

``CarrierTracker`` turns samples of one beacon channel into ``Phasors``, one
block per ``block_seconds`` on the same sample counter as the WWV channels,
so that the outputs can be joined with ``Phasors.join_columns``. It finds
the carrier by an FFT search, then tracks it with a phase-locked loop whose
steering is carried in ``info[STEER_PHASE]``: steering plus residual is the
carrier's full phase, and the loop's noise never reaches the measurement.

Bursts, identification and fades:

- **Fades and gaps.** A block in which the carrier is missing for a while
  is the same carrier at lower amplitude. Its phase is valid as it stands.
- **Bursts, once their windows are known.** ``blank(start, stop)`` sets
  those samples to zero before integration, so the block is again a gated
  carrier. The phasor is the mean over the samples kept, and the noise is
  reported for a full block, so that ``sigma_phase`` stays right.
- **Bursts and identification, not located.** The code is real against the
  carrier, so a burst only changes a block's amplitude, but its chips can
  be negative. Where they dominate a block its sign flips, which would put
  a half-cycle slip into the loop; and where they only weigh part of it
  they move the block's effective time far from its centre. Each block is
  therefore cut into sub-blocks. A gated carrier gives sub-block phasors
  that point the same way as the block, or are only noise; a burst gives
  some that point the opposite way. A block with a sub-block reversed by
  more than ``max_reversal`` standard deviations of its noise is invalid,
  and the loop coasts.

Gating moves a block's effective time to the centroid of its envelope. So
that the phase is still the phase at the block centre, the frequency the
loop believes the carrier has (its integral path) is removed inside the
block before summing; the steering itself differs from it by the loop's
deliberate pull, which would otherwise tilt the phase across the block.
"""

from __future__ import annotations

from fractions import Fraction

import numpy as np

from .coherent import _BLACKMAN_HARRIS, _NOISE_BINS
from .phasors import STEER_PHASE, Phasors

_ACQUIRE, _TRACK = "acquire", "track"
_PAD = 4
"""Zero padding of the acquisition FFT."""

_REAL_MEDIAN = 0.727
"""Expected median over mean of the noise bins' power, for a real signal
under the Blackman-Harris window. The bins either side of zero are
conjugates, and the window correlates neighbours, so the ln 2 of
independent exponential values reads 5 % high. Measured by simulation:
0.730 at 8192 samples per block, 0.725 at 49152."""


class CarrierTracker:
    """Streaming carrier tracker and phase integrator for one beacon.

    sample_rate:       complex samples per second of the beacon's channel.
    carrier_offset_hz: nominal frequency of the carrier in the channel.
    block_seconds:     output block length, as for the WWV channels.
    search_hz:         acquisition searches the carrier this far either side
                       of nominal (+-20 Hz for a 1 ppm crystal at 18 MHz;
                       the Ham It Up's tolerance at the upconverter station).
    center_hz, epoch_s: as for ``CoherentIntegrator``.
    detect_db:         acquisition threshold: the spectral peak over the
                       median power of the searched band. Noise alone
                       reaches about 10 dB over a +-1.4 kHz search; a
                       carrier at 40 dB-Hz gives about 38 dB.
    min_cn0:           blocks below this C/N0 are invalid and the loop coasts.
    max_reversal:      blocks with a sub-block reversed against the block by
                       more than this many standard deviations of noise are
                       invalid and the loop coasts (see the module notes).
    min_kept:          blocks with less than this fraction of samples left
                       after blanking are invalid and the loop coasts.
    sub_blocks:        number of sub-blocks for the coherence test.
    max_coast_s:       after this long without a valid block, search again.
    pll, fll:          loop gains (see ``_update``).

    Output: one row per block, from the first sample. Rows before lock and
    while coasting are invalid (NaN). ``info`` has, per block and tone (one
    tone), the steering phase ``STEER_PHASE`` relative to
    ``carrier_offset_hz``; ``carrier_hz``, the steered carrier's frequency
    in the channel; ``coherence``, the magnitude of the sum of the
    sub-block phasors over the sum of their magnitudes; ``reversal``, the
    largest reversal in standard deviations (0 if none); and ``kept``, the
    fraction of the block not blanked.

    Noise density comes from the quadrature part of the block after turning
    the carrier to the real axis, in bins away from the carrier. BPSK and
    gating modulate only the in-phase part, so the estimate holds through
    both.
    """

    def __init__(
        self,
        sample_rate: float,
        carrier_offset_hz: float,
        block_seconds: float = 1.024,
        *,
        search_hz: float = 20.0,
        center_hz: float | None = None,
        epoch_s: float = 0.0,
        detect_db: float = 20.0,
        min_cn0: float = 30.0,
        max_reversal: float = 6.0,
        min_kept: float = 0.25,
        sub_blocks: int = 16,
        max_coast_s: float = 30.0,
        pll: tuple[float, float] = (0.3, 0.05),
        fll: float = 0.1,
    ):
        n = sample_rate * block_seconds
        if abs(n - round(n)) > 1e-9 or round(n) < 2 * int(_NOISE_BINS[-1]) + 2:
            raise ValueError("block_seconds must be a whole, sufficient number of samples")
        if not 0 < search_hz < sample_rate / 2:
            raise ValueError("search_hz must be positive and inside the channel")
        if sub_blocks < 2 or round(n) < 4 * sub_blocks:
            raise ValueError("bad number of sub-blocks")
        self.sample_rate = float(sample_rate)
        self.carrier_offset_hz = float(carrier_offset_hz)
        self.block_len = int(round(n))
        self.block_seconds = self.block_len / self.sample_rate
        self.search_hz = float(search_hz)
        self.center_hz = None if center_hz is None else np.array([float(center_hz)])
        self.epoch_s = float(epoch_s)
        self.detect_db = float(detect_db)
        self.min_cn0 = float(min_cn0)
        self.max_reversal = float(max_reversal)
        self.min_kept = float(min_kept)
        self.sub_blocks = int(sub_blocks)
        self.max_coast_s = float(max_coast_s)
        self.pll, self.fll = tuple(pll), float(fll)
        # As CoherentIntegrator computes it for a rectangular window, so that
        # the two outputs can be joined.
        self.variance_factor = self.sample_rate * self.block_len / self.block_len**2

        m = np.arange(self.block_len)
        k = 2 * np.pi * m / self.block_len
        a = _BLACKMAN_HARRIS
        self._noise_window = a[0] - a[1] * np.cos(k) + a[2] * np.cos(2 * k) - a[3] * np.cos(3 * k)
        self._hann = 0.5 - 0.5 * np.cos(k)
        self._nominal = np.exp(-2j * np.pi * self.carrier_offset_hz * m / self.sample_rate)
        self._cycles_per_block = Fraction(self.carrier_offset_hz) * self.block_len / Fraction(self.sample_rate)
        self._sub_edges = np.linspace(0, self.block_len, self.sub_blocks + 1).round().astype(int)
        self.reset()

    # -- state -------------------------------------------------------------

    def reset(self) -> None:
        """Forget everything, blanking windows included, and restart time at zero."""
        self._pending = np.empty(0, dtype=np.complex128)
        self._blocks_done = 0
        self._windows: list[tuple[int, int]] = []
        self._dev_cycles = 0.0          # steering cycles at the next block start, in full
        self._dev_hz = 0.0              # steering deviation for the next block
        self._freq_state = 0.0
        self._mode = _ACQUIRE
        self._coast_s = 0.0

    @property
    def locked(self) -> bool:
        return self._mode == _TRACK

    @property
    def carrier_hz(self) -> float:
        """Frequency, in the channel, at which the next block is integrated."""
        return self.carrier_offset_hz + self._dev_hz

    def blank(self, start: int, stop: int) -> None:
        """Set samples ``start`` to ``stop`` (sample counter since the last
        reset, ``stop`` exclusive) to zero before integration. Windows in
        blocks already returned have no effect."""
        start, stop = int(start), int(stop)
        if stop > start:
            self._windows.append((start, stop))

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
        rows = [self._block(np.asarray(data[b * self.block_len:(b + 1) * self.block_len], dtype=np.complex128))
                for b in range(n_blocks)]
        return self._phasors(rows)

    def _phasors(self, rows) -> Phasors:
        n = len(rows)
        first = self._blocks_done - n
        time_s = (first + np.arange(n) + 0.5) * self.block_seconds - 0.5 / self.sample_rate
        col = lambda key, dtype=np.float64: np.array([r[key] for r in rows], dtype=dtype).reshape(n, 1)
        phasor = col("phasor", np.complex128)
        info = {STEER_PHASE: col("steer"), "carrier_hz": col("carrier"), "coherence": col("coherence"),
                "reversal": col("reversal"), "kept": col("kept")}
        return Phasors(time_s, phasor, col("noise"), self.variance_factor,
                       np.array([self.carrier_offset_hz]), self.block_seconds, valid=np.isfinite(phasor),
                       info=info, center_hz=self.center_hz, epoch_s=self.epoch_s)

    # -- one block ---------------------------------------------------------

    def _mask(self, index: int) -> np.ndarray | None:
        """Blanking mask (1 kept, 0 blanked) of block ``index``, or None."""
        lo, hi = index * self.block_len, (index + 1) * self.block_len
        self._windows = [w for w in self._windows if w[1] > lo]
        mask = None
        for a, b in self._windows:
            if a < hi:
                if mask is None:
                    mask = np.ones(self.block_len)
                mask[max(a, lo) - lo:min(b, hi) - lo] = 0.0
        return mask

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
        carrier = self.carrier_hz
        mask = self._mask(index)
        mixed, steer = self._mix(block, index)
        n = self.block_len
        weights = np.ones(n) if mask is None else mask
        kept = float(weights.sum()) / n
        if mask is not None:
            mixed = mixed * mask
        out = dict(phasor=np.nan, noise=np.nan, steer=steer, carrier=carrier, coherence=np.nan,
                   reversal=np.nan, kept=kept)

        if self._mode == _ACQUIRE:
            if kept >= self.min_kept:
                self._acquire(mixed)
            return out
        if kept < self.min_kept:
            return self._coast(out)

        # Remove the loop's own estimate of the carrier inside the block,
        # then the ramp still left, measured from the sub-blocks, so that the
        # phase is the phase at the block centre however the block is gated.
        t = (np.arange(n) - 0.5 * (n - 1)) / self.sample_rate
        mixed = mixed * np.exp(-2j * np.pi * (self._freq_state - self._dev_hz) * t)
        edges = self._sub_edges[:-1]
        sub = np.add.reduceat(mixed, edges)
        p0 = sub.sum()
        slope = self._ramp(sub, np.add.reduceat(weights * t, edges), np.add.reduceat(weights, edges), p0)
        if slope:
            mixed = mixed * np.exp(-1j * slope * t)
        p = mixed.sum() / (kept * n)
        df_block = slope / (2 * np.pi)

        density = self._noise(mixed, weights, np.angle(p), 0.0)
        noise = density / kept

        coherence = float(abs(p0) / np.abs(sub).sum()) if np.abs(sub).sum() > 0 else 0.0
        along = (sub * np.exp(-1j * np.angle(p0))).real
        sigma = np.sqrt(np.add.reduceat(weights, edges) * density * self.sample_rate / 2)
        with np.errstate(divide="ignore", invalid="ignore"):
            z = np.where(sigma > 0, -along / sigma, 0.0)
        reversal = float(max(z.max(), 0.0))
        cn0 = 10 * np.log10(abs(p) ** 2 / noise) if noise > 0 else np.inf
        out.update(coherence=coherence, reversal=reversal)
        if cn0 < self.min_cn0 or reversal > self.max_reversal:
            return self._coast(out)
        self._coast_s = 0.0
        self._update(p, df_block)
        return dict(out, phasor=p, noise=noise)

    @staticmethod
    def _ramp(sub, weighted_t, kept, p0) -> float:
        """Phase slope inside the block, rad/s: a straight line through the
        sub-block phases (against the block's), each weighted by its power
        and placed at the centroid of its kept samples."""
        use = kept > 0
        if use.sum() < 2 or not abs(p0):
            return 0.0
        theta = np.angle(sub[use] * np.conj(p0))
        w = np.abs(sub[use]) ** 2
        tc = weighted_t[use] / kept[use]
        tm = np.sum(w * tc) / w.sum()
        den = np.sum(w * (tc - tm) ** 2)
        return float(np.sum(w * (tc - tm) * theta) / den) if den > 0 else 0.0

    def _coast(self, out: dict) -> dict:
        self._coast_s += self.block_seconds
        if self._coast_s > self.max_coast_s:
            self._mode = _ACQUIRE
            self._coast_s = 0.0
        return out

    def _noise(self, mixed, weights, phase, df_block) -> float:
        """Noise density of the kept samples, from the quadrature part."""
        n = mixed.size
        t = (np.arange(n) - 0.5 * (n - 1)) / self.sample_rate
        q = (mixed * np.exp(-1j * (phase + 2 * np.pi * df_block * t))).imag
        w = self._noise_window * weights
        spectrum = np.fft.fft(q * w)
        side = np.concatenate([spectrum[_NOISE_BINS], spectrum[-_NOISE_BINS]])
        mean_power = np.median(np.abs(side) ** 2) / _REAL_MEDIAN
        # A real part carries half the complex noise's power.
        return 2 * mean_power / (self.sample_rate * float(np.sum(w**2)))

    def _update(self, p, df_block) -> None:
        """Carrier loop, once per valid block: a phase-locked loop on the
        block phasor (proportional gain ``pll[0]``, integral ``pll[1]``) with
        frequency aiding from the two half-blocks (``fll``). It keeps the
        residual near zero so that the full phase can be unwrapped; the
        steering it applies is accounted exactly."""
        a, b = self.pll
        T = self.block_seconds
        e = np.angle(p)
        self._freq_state += b * e / (2 * np.pi * T) + self.fll * df_block
        self._dev_hz = self._freq_state + a * e / (2 * np.pi * T)

    # -- acquisition -------------------------------------------------------

    def _acquire(self, mixed: np.ndarray) -> bool:
        """Search one block (already mixed with the nominal carrier) for the
        carrier; on success, track from the next block."""
        n = self.block_len
        nfft = _PAD * n
        power = np.abs(np.fft.fft(mixed * self._hann, nfft)) ** 2
        f = np.fft.fftfreq(nfft, 1.0 / self.sample_rate) + self._dev_hz
        band = np.flatnonzero(np.abs(f) <= self.search_hz)
        if band.size < 8 * _PAD:
            raise ValueError("search_hz is too narrow for one block's resolution")
        i = band[np.argmax(power[band])]
        guard = 4 * _PAD   # the Hann main lobe is two bins either side
        off = band[np.abs(((band - i + nfft // 2) % nfft) - nfft // 2) > guard]
        if off.size == 0 or 10 * np.log10(power[i] / np.median(power[off])) < self.detect_db:
            return False
        y = np.log(power[[(i - 1) % nfft, i, (i + 1) % nfft]])
        den = y[0] - 2 * y[1] + y[2]
        frac = 0.5 * (y[0] - y[2]) / den if den < 0 else 0.0
        f_hat = f[i] + frac * self.sample_rate / nfft
        self._dev_hz = f_hat
        self._freq_state = f_hat
        self._mode = _TRACK
        self._coast_s = 0.0
        return True
