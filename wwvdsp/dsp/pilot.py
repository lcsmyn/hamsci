"""Pilot referencing: remove the receive chain's phase drift from carrier phasors.

The MV89A drives the ADC clock and also makes two pilot tones that enter the
receiver next to the carrier, at +-10 MHz / 2048 from it. Anything in the
analogue chain (filters, amplifiers, cables and their temperature) shifts the
phase of the pilots and of the carrier alike, while the ionosphere acts only on
the carrier. Subtracting the pilots' phase, carried over to the carrier's
frequency, leaves the carrier's phase change along the sky path.

Carrying the phase over: a chain with a constant phase shift plus a delay
``tau`` shifts a tone at frequency ``f`` by ``theta - 2*pi*f*tau``, which is a
straight line in ``f``. Interpolating linearly between the two pilots gives the
shift at the carrier exactly; with pilots symmetric about the carrier it is
their mean. The slope gives the chain's delay as a by-product. With one pilot
only the constant part is removed.

Smoothing: the chain drifts slowly, so each pilot's phase is smoothed by a
weighted straight-line fit over ``window_s`` centred on each block. The fit
passes a steady phase ramp through unchanged (for example a tuning offset
common to all tones), works at the ends of a run and across missing blocks,
and weights each block by its inverse phase variance. Blocks where a pilot is
weaker than ``min_pilot_cn0`` are left out, and a block is only corrected if at
least ``min_coverage`` of its window holds usable pilot blocks, so that the
correction is never extrapolated far from the data it rests on.

What the pilots cannot remove: the MV89A's own frequency error and phase
noise. The pilots are made by the same oscillator that clocks the ADC, so its
errors cancel in the pilots and stay on the carrier.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .phasors import Phasors


class PilotReference:
    """Stage that corrects every non-pilot tone with the pilots.

    pilot_columns: which tones are pilots (one or two). All others are
                   treated as carriers and corrected; pilot columns pass
                   through unchanged.
    window_s:      smoothing window for the pilot phase. Longer averages more
                   pilot noise away, shorter follows faster chain drift.
    min_pilot_cn0: pilot blocks below this C/N0 (dB-Hz) are left out.
    min_coverage:  fraction of the window that must hold usable pilot blocks.
                   The default of 0.5 bridges gaps shorter than half a window
                   and still corrects the first and last blocks of a run.
    sign:          as in ``baseband_offset``; only affects the sign of the delay.

    Output: the input ``Phasors`` with carrier phasors corrected (NaN and
    ``valid`` False where no correction was possible), plus ``info``:

        pilot_correction        phase removed, rad, (n_blocks, n_tones)
        pilot_correction_sigma  its rms error, rad; nearby blocks share pilot
                                data, so these errors are correlated
        pilot_amplitude         smoothed pilot amplitudes, (n_blocks, n_pilots);
                                divide carrier amplitude by it to remove
                                gain changes of the chain
        pilot_delay_s           chain group delay from the pilots' phase
                                difference, (n_blocks,); only changes are
                                meaningful (the constant is ambiguous by
                                multiples of 1 / pilot separation); NaN with
                                one pilot

    Results lag the input by half a window; ``flush`` releases the rest.
    """

    def __init__(
        self,
        pilot_columns: Sequence[int],
        window_s: float = 100.0,
        min_pilot_cn0: float = 20.0,
        min_coverage: float = 0.5,
        sign: int = 1,
    ):
        pilots = [int(c) for c in pilot_columns]
        if not 1 <= len(pilots) <= 2 or len(set(pilots)) != len(pilots):
            raise ValueError("give one or two distinct pilot columns")
        if not window_s > 0:
            raise ValueError("window_s must be positive")
        if not 0 < min_coverage <= 1:
            raise ValueError("min_coverage must be in (0, 1]")
        self.pilot_columns = pilots
        self.window_s = float(window_s)
        self.min_pilot_cn0 = float(min_pilot_cn0)
        self.min_coverage = float(min_coverage)
        self.sign = sign
        self._layout = None  # (offsets, block_seconds) the stage is set up for
        self._pending = None

    # -- set-up -------------------------------------------------------------

    def _configure(self, ph: Phasors) -> None:
        """Set up for the tones and block length of ``ph``."""
        layout = (tuple(ph.offsets_hz), ph.block_seconds)
        if layout == self._layout:
            return
        if self._pending is not None and self._pending.n_blocks:
            raise ValueError("tones or block length changed in the middle of a run")
        offsets = ph.offsets_hz
        pilots = self.pilot_columns
        if any(not 0 <= c < offsets.size for c in pilots):
            raise ValueError("pilot column out of range")
        carriers = [c for c in range(offsets.size) if c not in pilots]
        if not carriers:
            raise ValueError("no carrier columns left")
        if self.window_s < ph.block_seconds:
            raise ValueError("window_s must be at least one block")

        self.carrier_columns = carriers
        self.half = int(round(self.window_s / ph.block_seconds)) // 2
        """Blocks either side of the centre in the smoothing window."""
        if len(pilots) == 2:
            b1, b2 = offsets[pilots]
            if b1 == b2:
                raise ValueError("the two pilots must be at different frequencies")
            u = (offsets[carriers] - b1) / (b2 - b1)
            self._interp = np.stack([1 - u, u], axis=1)
            self._delay_scale = -self.sign / (2 * np.pi * (b2 - b1))
        else:
            self._interp = np.ones((len(carriers), 1))
            self._delay_scale = np.nan
        self._layout = layout
        self._template = ph.blocks(slice(0, 0))
        self.reset()

    def reset(self) -> None:
        """Forget all data; the next block starts a new run."""
        if self._layout is None:
            return
        h, npl = self.half, len(self.pilot_columns)
        self._pending = self._template  # blocks received but not yet output
        # Pilot fit inputs: always ``half`` rows ahead of the pending blocks.
        # At the start of a run those rows are empty (zero weight), so the
        # first blocks are fitted from the data after them only.
        self._phase = np.zeros((h, npl))
        self._weight = np.zeros((h, npl))
        self._amp = np.zeros((h, npl))
        self._last_phase = np.full(npl, np.nan)

    # -- stage interface ----------------------------------------------------

    def process(self, ph: Phasors) -> Phasors:
        """Add consecutive blocks; return every block whose window is complete."""
        self._configure(ph)
        pilot = ph.phasor[:, self.pilot_columns]
        cn0 = ph.cn0_dbhz[:, self.pilot_columns]
        sigma = ph.sigma_phase[:, self.pilot_columns]
        ok = (ph.valid[:, self.pilot_columns] & (cn0 >= self.min_pilot_cn0)
              & np.isfinite(sigma) & (sigma > 0))
        with np.errstate(divide="ignore"):
            weight = np.where(ok, 1 / sigma**2, 0.0)
        phase = np.zeros(pilot.shape)
        for p in range(pilot.shape[1]):
            raw = np.angle(pilot[ok[:, p], p])
            if raw.size == 0:
                continue
            if np.isnan(self._last_phase[p]):
                self._last_phase[p] = raw[0]
            unwrapped = np.unwrap(np.concatenate([[self._last_phase[p]], raw]))[1:]
            phase[ok[:, p], p] = unwrapped
            self._last_phase[p] = unwrapped[-1]

        self._pending = Phasors.concatenate([self._pending, ph])
        self._phase = np.concatenate([self._phase, phase])
        self._weight = np.concatenate([self._weight, weight])
        self._amp = np.concatenate([self._amp, np.where(ok, np.abs(pilot), 0.0)])
        return self._output(self._pending.n_blocks - self.half)

    def flush(self) -> Phasors:
        """Return the blocks still held back, then start a new run."""
        if self._layout is None:
            raise RuntimeError("flush called before any phasors were processed")
        pad = np.zeros((self.half, len(self.pilot_columns)))
        self._phase = np.concatenate([self._phase, pad])
        self._weight = np.concatenate([self._weight, pad])
        self._amp = np.concatenate([self._amp, pad])
        out = self._output(self._pending.n_blocks)
        self.reset()
        return out

    # -- internals ----------------------------------------------------------

    def _output(self, m: int) -> Phasors:
        """Correct and return the first ``m`` pending blocks."""
        if m <= 0:
            return self._template
        h = self.half
        rows = slice(0, m + 2 * h)
        phase, var = self._fit(self._weight[rows], self._phase[rows])
        amp, _ = self._fit(self._weight[rows], self._amp[rows])

        ok = np.all(np.isfinite(phase), axis=1)
        carriers = self.carrier_columns
        block = self._pending.blocks(slice(0, m))
        correction = np.zeros((m, block.n_tones))
        sigma = np.zeros((m, block.n_tones))
        correction[:, carriers] = phase @ self._interp.T
        sigma[:, carriers] = np.sqrt(var @ (self._interp**2).T)

        phasor = block.phasor * np.exp(-1j * correction)
        valid = block.valid.copy()
        valid[np.ix_(~ok, carriers)] = False
        phasor[~valid] = np.nan
        if phase.shape[1] == 2:
            delay = self._delay_scale * (phase[:, 1] - phase[:, 0])
        else:
            delay = np.full(m, np.nan)

        info = dict(block.info)
        info.update(pilot_correction=correction, pilot_correction_sigma=sigma,
                    pilot_amplitude=amp, pilot_delay_s=delay)
        result = block.replace(phasor=phasor, valid=valid, info=info)

        self._pending = self._pending.blocks(slice(m, None))
        self._phase = self._phase[m:]
        self._weight = self._weight[m:]
        self._amp = self._amp[m:]
        return result

    def _fit(self, w: np.ndarray, y: np.ndarray):
        """Weighted straight-line fit over each window, evaluated at its centre.

        ``w`` and ``y`` have shape (n + 2*half, n_pilots); returns the fitted
        value and its variance, each (n, n_pilots). Offsets within the window
        are in blocks, so the sums stay small however long the run.
        """
        size = 2 * self.half + 1
        k = np.arange(-self.half, self.half + 1, dtype=np.float64)
        W = sliding_window_view(w, size, axis=0)
        WY = sliding_window_view(w * y, size, axis=0)
        covered = (W > 0).sum(axis=-1) >= self.min_coverage * size
        s0, s1, s2 = W.sum(axis=-1), W @ k, W @ k**2
        p0, p1 = WY.sum(axis=-1), WY @ k
        d = s0 * s2 - s1**2
        with np.errstate(divide="ignore", invalid="ignore"):
            # A line needs data at two or more offsets; otherwise use the mean.
            line = d > 1e-9 * s0 * s2
            value = np.where(line, (p0 * s2 - s1 * p1) / d, p0 / s0)
            var = np.where(line, s2 / d, 1 / s0)
        value[~covered] = np.nan
        var[~covered] = np.nan
        return value, var
