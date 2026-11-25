"""Coherent integration of known tones in a complex baseband stream.

For each tone and each block of ``block_seconds`` the integrator returns one
complex number (a phasor):

    phasor = sum(w[n] * x[n] * exp(-2j*pi*f*t[n])) / sum(w)

where ``f`` is the tone's frequency in the stream and ``t`` is time since the
first sample ever given to the integrator. Because ``t`` runs on across
blocks, the phasor's angle is the tone's phase at the centre of the block
relative to an ideal oscillator at ``f``. A tone that is off by ``d`` Hz shows
up as a phase advancing by ``2*pi*d`` per second from block to block, so the
frequency error is the slope of the unwrapped phase.

Each phasor comes with an estimate of the noise density next to the tone,
which gives C/N0 and the expected phase error of that block.

Choosing the block length: with no window, a second tone leaks into the
result at about 1/(pi * separation * T) of its amplitude unless the
separation times T is a whole number. The pilots sit 10 MHz / 2048 =
4882.8125 Hz from the carrier, so T = 1.024 s (5000 cycles) puts them
exactly on a null, while T = 1 s leaves a ripple that repeats every 16 blocks.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Sequence

import numpy as np

_NOISE_BINS = np.arange(6, 41)
"""Bins either side of the tone used for the noise estimate (in units of 1/T)."""

_BLACKMAN_HARRIS = (0.35875, 0.48829, 0.14128, 0.01168)
"""Window for the noise estimate. Its sidelobes are 92 dB down, so a strong
tone does not leak into the noise bins; its main lobe is 4 bins either side."""

_CHUNK_BLOCKS = 16


def baseband_offset(signal_hz: float, tuned_hz: float, sign: int = 1) -> float:
    """Frequency at which ``signal_hz`` appears in a channel tuned to ``tuned_hz``.

    ``sign`` is +1 if signals above the tuned frequency appear at positive
    baseband frequencies, -1 if the receiver's spectrum is inverted.
    """
    return sign * (signal_hz - tuned_hz)


@dataclass(frozen=True)
class Phasors:
    """Result of integrating ``n_tones`` tones over ``n_blocks`` blocks."""

    time_s: np.ndarray
    """Block centre times, seconds from the first sample. Shape (n_blocks,)."""
    phasor: np.ndarray
    """Complex amplitude of each tone. Shape (n_blocks, n_tones)."""
    noise_density: np.ndarray
    """Noise power per Hz next to each tone, input units squared. Same shape."""
    variance_factor: float
    """Phasor noise variance divided by noise density (1/T for no window)."""

    @property
    def amplitude(self) -> np.ndarray:
        return np.abs(self.phasor)

    @property
    def phase(self) -> np.ndarray:
        """Phase in radians, wrapped to (-pi, pi]."""
        return np.angle(self.phasor)

    @property
    def cn0_dbhz(self) -> np.ndarray:
        """Carrier-to-noise-density ratio in dB-Hz."""
        with np.errstate(divide="ignore"):
            return 10 * np.log10(self.amplitude**2 / self.noise_density)

    @property
    def sigma_phase(self) -> np.ndarray:
        """Expected rms phase error of each phasor, radians (high-SNR formula)."""
        with np.errstate(divide="ignore"):
            return np.sqrt(self.noise_density * self.variance_factor / 2) / self.amplitude

    @staticmethod
    def concatenate(parts: Sequence["Phasors"]) -> "Phasors":
        return Phasors(
            np.concatenate([p.time_s for p in parts]),
            np.concatenate([p.phasor for p in parts]),
            np.concatenate([p.noise_density for p in parts]),
            parts[0].variance_factor,
        )


class CoherentIntegrator:
    """Streaming coherent integrator for a fixed set of tones.

    sample_rate:   samples per second of the complex input.
    offsets_hz:    frequency of each tone in the stream (see ``baseband_offset``).
    block_seconds: integration time per output; must be a whole number of samples.
    window:        "rect" (best in white noise) or "hann" (use when strong
                   signals a few Hz away leak into the result; costs 1.8 dB).

    Feed samples with ``process`` in pieces of any size. Samples must be
    consecutive: if the source drops samples, start a new integrator.
    """

    def __init__(
        self,
        sample_rate: float,
        offsets_hz: Sequence[float],
        block_seconds: float = 1.0,
        window: str = "rect",
    ):
        n = sample_rate * block_seconds
        if abs(n - round(n)) > 1e-9 or round(n) < 2 * int(_NOISE_BINS[-1]) + 2:
            raise ValueError("block_seconds must be a whole, sufficient number of samples")
        if window not in ("rect", "hann"):
            raise ValueError('window must be "rect" or "hann"')
        self.sample_rate = float(sample_rate)
        self.offsets_hz = np.atleast_1d(np.asarray(offsets_hz, dtype=np.float64))
        self.block_len = int(round(n))
        self.block_seconds = self.block_len / self.sample_rate

        m = np.arange(self.block_len)
        k = 2 * np.pi * m / self.block_len
        hann = 0.5 - 0.5 * np.cos(k)
        a = _BLACKMAN_HARRIS
        self._noise_window = a[0] - a[1] * np.cos(k) + a[2] * np.cos(2 * k) - a[3] * np.cos(3 * k)
        self._noise_window_energy = float(np.sum(self._noise_window**2))
        self._window = np.ones(self.block_len) if window == "rect" else hann
        self._window_sum = float(self._window.sum())
        self.variance_factor = self.sample_rate * float(np.sum(self._window**2)) / self._window_sum**2

        # Reference oscillator over one block, per tone. The phase at the start
        # of each block is added separately so that it stays exact over long runs.
        self._reference = np.exp(-2j * np.pi * np.outer(self.offsets_hz, m) / self.sample_rate)
        self._cycles_per_block = [Fraction(float(f)) * self.block_len / Fraction(self.sample_rate)
                                  for f in self.offsets_hz]

        self._pending = np.empty(0, dtype=np.complex128)
        self._blocks_done = 0

    @property
    def n_tones(self) -> int:
        return self.offsets_hz.size

    def reset(self) -> None:
        """Forget buffered samples and restart time at zero."""
        self._pending = np.empty(0, dtype=np.complex128)
        self._blocks_done = 0

    def process(self, x: np.ndarray) -> Phasors:
        """Add consecutive samples; return phasors for every block completed."""
        x = np.asarray(x)
        if x.ndim != 1:
            raise ValueError("expected a one-dimensional array of samples")
        data = np.concatenate([self._pending, x]) if self._pending.size else x
        n_blocks = data.size // self.block_len
        self._pending = np.array(data[n_blocks * self.block_len:], dtype=np.complex128)

        phasor = np.empty((n_blocks, self.n_tones), dtype=np.complex128)
        noise = np.empty((n_blocks, self.n_tones))
        for start in range(0, n_blocks, _CHUNK_BLOCKS):
            stop = min(start + _CHUNK_BLOCKS, n_blocks)
            blocks = data[start * self.block_len:stop * self.block_len].reshape(-1, self.block_len)
            index = self._blocks_done + np.arange(start, stop)
            phasor[start:stop], noise[start:stop] = self._integrate(blocks, index)

        first = self._blocks_done
        self._blocks_done += n_blocks
        time_s = (first + np.arange(n_blocks) + 0.5) * self.block_seconds - 0.5 / self.sample_rate
        return Phasors(time_s, phasor, noise, self.variance_factor)

    def _integrate(self, blocks: np.ndarray, index: np.ndarray):
        phasor = np.empty((blocks.shape[0], self.n_tones), dtype=np.complex128)
        noise = np.empty((blocks.shape[0], self.n_tones))
        for k in range(self.n_tones):
            start_cycles = np.array([float((self._cycles_per_block[k] * int(i)) % 1) for i in index])
            mixed = blocks * self._reference[k] * np.exp(-2j * np.pi * start_cycles)[:, None]
            phasor[:, k] = mixed @ self._window / self._window_sum

            # Noise from windowed bins either side of the tone. The window
            # keeps the tone itself out of them; the median ignores stray
            # lines. Bin powers are exponentially distributed, so the mean is
            # the median divided by ln 2.
            spectrum = np.fft.fft(mixed * self._noise_window, axis=1)
            side = np.concatenate([spectrum[:, _NOISE_BINS], spectrum[:, -_NOISE_BINS]], axis=1)
            mean_power = np.median(np.abs(side) ** 2, axis=1) / np.log(2)
            noise[:, k] = mean_power / (self.sample_rate * self._noise_window_energy)
        return phasor, noise


def integrate(
    x: np.ndarray,
    sample_rate: float,
    offsets_hz: Sequence[float],
    block_seconds: float = 1.0,
    window: str = "rect",
) -> Phasors:
    """Integrate a whole recording at once. Trailing partial blocks are dropped."""
    return CoherentIntegrator(sample_rate, offsets_hz, block_seconds, window).process(x)
