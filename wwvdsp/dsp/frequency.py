"""Frequency as the slope of phase, with inverse-variance weighting.

Over a short window the phase of a tone is a straight line whose slope is
its frequency. Fitting that line by least squares to the block phasors gives

    sigma_f = sigma_phi / (2 pi) * sqrt(12 / (N (N^2 - 1))) / T

for N equal blocks of length T: 0.40 mHz over 5 s at 39 dB-Hz, within 2 % of
the Cramer-Rao bound. The error falls as N^-3/2, but the window must be short
enough that the frequency is steady inside it.

Weighting: each block gets its own phase error sigma_i from its C/N0
(``Phasors.sigma_phase``) and weight 1/sigma_i^2, so seconds in a fade or under
a burst of noise count for less. Blocks below ``min_cn0`` are left out, since
their phase error is no longer Gaussian.

Outliers: a block is dropped when its leave-one-out residual (its distance
from the line fitted to the other blocks) exceeds ``reject_sigma`` times its
expected size; the worst block goes first and the line is refitted until
none is left. On sky paths the phase scatter is often far above sigma_i
(multipath), which would reject almost everything, so the threshold is also
scaled by the scatter actually seen around the window: the robust rms of the
phase second differences over ``context_s`` either side, in units of their
expected size from the sigma_i. Second differences remove any straight line,
need no unwrapping, and an outlier touches only three of them, so one bad
block cannot raise the threshold enough to hide itself. That is why the scale
comes from a context and not from the window: five blocks cannot tell a bad
block from general scatter.

Unwrapping: a coarse frequency from adjacent-block phase differences is
removed first, so the remaining phase changes little from block to block and
unwraps safely. Doppler must stay within +-1/(2T) (+-0.49 Hz for 1.024 s
blocks), as for any measurement from these phasors.

``chi2`` is the weighted scatter about the line relative to the sigma_i. It
is about 1 when the noise estimate explains the scatter; well above 1 means
multipath, a changing frequency or underestimated noise, and ``sigma_hz``
should then be multiplied by sqrt(chi2).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .phasors import Phasors


@dataclass(frozen=True)
class FrequencyEstimates:
    """Frequency of some tones in consecutive windows.

    Frequencies are relative to each tone's offset (the Doppler, plus any
    tuning error). Windows without enough usable blocks are NaN and invalid.
    """

    time_s: np.ndarray
    """Window centre times, seconds. Shape (n_windows,)."""
    freq_hz: np.ndarray
    """Fitted frequency. (n_windows, n_tones)."""
    sigma_hz: np.ndarray
    """Its rms error from the blocks' sigma_i. Same shape."""
    phase: np.ndarray
    """Fitted phase at the window centre, rad, wrapped. Same shape."""
    amplitude: np.ndarray
    """Inverse-variance weighted mean amplitude of the blocks used. Same shape."""
    chi2: np.ndarray
    """Weighted scatter about the line per degree of freedom. Same shape."""
    n_used: np.ndarray
    """Blocks used in the fit. Same shape."""
    n_rejected: np.ndarray
    """Blocks dropped as outliers. Same shape."""
    valid: np.ndarray
    """False where the window could not be fitted. Same shape."""
    offsets_hz: np.ndarray
    """Offset of each tone in the stream, Hz. Shape (n_tones,)."""
    columns: np.ndarray
    """Which ``Phasors`` column each tone came from. Shape (n_tones,)."""
    window_seconds: float
    """Length of one window."""

    @property
    def n_windows(self) -> int:
        return self.time_s.size

    @property
    def sigma_hz_scaled(self) -> np.ndarray:
        """``sigma_hz`` scaled up by the observed scatter when that is larger."""
        return self.sigma_hz * np.sqrt(np.maximum(self.chi2, 1.0))

    def replace(self, **changes) -> "FrequencyEstimates":
        return dataclasses.replace(self, **changes)

    @staticmethod
    def concatenate(parts: Sequence["FrequencyEstimates"]) -> "FrequencyEstimates":
        """Join consecutive pieces of one run."""
        parts = list(parts)
        if not parts:
            raise ValueError("nothing to concatenate")
        first = parts[0]
        if any(not np.array_equal(p.columns, first.columns) for p in parts):
            raise ValueError("pieces have different tones")
        names = ("time_s", "freq_hz", "sigma_hz", "phase", "amplitude", "chi2",
                 "n_used", "n_rejected", "valid")
        return first.replace(**{n: np.concatenate([getattr(p, n) for p in parts]) for n in names})


class PhaseSlope:
    """Measures frequency in windows of ``window_s`` from a stream of ``Phasors``.

    Like ``DopplerAnalyzer`` it reads ``Phasors`` (normally after
    ``PilotReference``) and returns its own type, so it goes at the end of a
    pipeline.

    window_s:      window length; rounded to a whole number of blocks.
    hop_s:         time between window starts; default ``window_s``, giving
                   independent estimates. A shorter hop gives a smoother,
                   correlated series.
    columns:       which tones to measure; default all of them.
    weighting:     True for 1/sigma_i^2 weights, False for equal weights.
    min_cn0:       blocks below this C/N0 (dB-Hz) are not used.
    reject_sigma:  outlier threshold in units of a block's expected
                   leave-one-out residual, scaled up by the scatter around
                   the window; None to keep every block.
    context_s:     time either side of a window used to measure that scatter.
                   Results lag the input by this much; near the ends of a run
                   the context is shorter.
    min_fraction:  fraction of a window's blocks that must remain for a fit
                   (at least 3 blocks).

    Partial windows at the end of a run are dropped.
    """

    def __init__(
        self,
        window_s: float = 5.0,
        hop_s: float | None = None,
        columns: Sequence[int] | None = None,
        weighting: bool = True,
        min_cn0: float = 10.0,
        reject_sigma: float | None = 3.0,
        context_s: float = 30.0,
        min_fraction: float = 0.6,
    ):
        if not window_s > 0 or (hop_s is not None and not hop_s > 0):
            raise ValueError("window_s and hop_s must be positive")
        if reject_sigma is not None and not reject_sigma > 0:
            raise ValueError("reject_sigma must be positive")
        if not context_s >= 0:
            raise ValueError("context_s must not be negative")
        if not 0 < min_fraction <= 1:
            raise ValueError("min_fraction must be in (0, 1]")
        self.window_s = float(window_s)
        self.hop_s = self.window_s if hop_s is None else float(hop_s)
        self.columns = None if columns is None else [int(c) for c in columns]
        self.weighting = bool(weighting)
        self.min_cn0 = float(min_cn0)
        self.reject_sigma = reject_sigma
        self.context_s = float(context_s)
        self.min_fraction = float(min_fraction)
        self._layout = None
        self._pending = None

    # -- set-up -------------------------------------------------------------

    def _configure(self, ph: Phasors) -> None:
        layout = (tuple(ph.offsets_hz), ph.block_seconds)
        if layout == self._layout:
            return
        if self._pending is not None and self._pending.n_blocks:
            raise ValueError("tones or block length changed in the middle of a run")
        cols = list(range(ph.n_tones)) if self.columns is None else self.columns
        if not cols or any(not 0 <= c < ph.n_tones for c in cols):
            raise ValueError("column out of range")
        T = ph.block_seconds
        self.n_blocks = int(round(self.window_s / T))
        self.hop_blocks = max(1, int(round(self.hop_s / T)))
        if self.n_blocks < 3:
            raise ValueError("window_s must cover at least 3 blocks")
        self.min_blocks = max(3, int(np.ceil(self.min_fraction * self.n_blocks)))
        self.context_blocks = int(round(self.context_s / T)) if self.reject_sigma is not None else 0
        self._cols = np.array(cols)
        self._offsets = ph.offsets_hz[self._cols].copy()
        self._layout = layout
        self._template = ph.blocks(slice(0, 0))
        self.reset()

    def _empty(self) -> FrequencyEstimates:
        z = np.zeros((0, self._cols.size))
        return FrequencyEstimates(np.zeros(0), z, z, z, z, z, z.astype(int), z.astype(int),
                                  z.astype(bool), self._offsets, self._cols,
                                  self.n_blocks * self._layout[1])

    # -- stream interface ---------------------------------------------------

    def reset(self) -> None:
        """Forget held-back blocks; the next block starts a new run."""
        if self._layout is not None:
            self._pending = self._template
            self._history = 0  # blocks of context kept before the next window

    def process(self, ph: Phasors) -> FrequencyEstimates:
        """Add consecutive blocks; return every window whose context is complete."""
        self._configure(ph)
        self._pending = Phasors.concatenate([self._pending, ph])
        return self._emit(self.context_blocks)

    def flush(self) -> FrequencyEstimates:
        """End of a run: return the windows still held back, drop the partial
        window and start again."""
        if self._layout is None:
            raise RuntimeError("flush called before any phasors were processed")
        out = self._emit(0)
        self.reset()
        return out

    # -- internals ----------------------------------------------------------

    def _emit(self, after: int) -> FrequencyEstimates:
        """Measure every window with ``after`` blocks available beyond it."""
        ph, n, hop, c = self._pending, self.n_blocks, self.hop_blocks, self.context_blocks
        room = ph.n_blocks - self._history - n - after
        n_windows = room // hop + 1 if room >= 0 else 0
        if n_windows == 0:
            return self._empty()
        starts = self._history + hop * np.arange(n_windows)
        out = self._measure(ph, starts)
        nxt = self._history + hop * n_windows
        keep_from = max(0, nxt - c)
        self._pending = ph.blocks(slice(keep_from, None))
        self._history = nxt - keep_from
        return out

    def _measure(self, ph: Phasors, starts: np.ndarray) -> FrequencyEstimates:
        cols, n, c = self._cols, self.n_blocks, self.context_blocks
        T = ph.block_seconds
        z = ph.phasor[:, cols]
        with np.errstate(invalid="ignore", divide="ignore"):
            sigma = ph.sigma_phase[:, cols]
            usable = (ph.valid[:, cols] & np.isfinite(z) & (ph.cn0_dbhz[:, cols] >= self.min_cn0)
                      & np.isfinite(sigma) & (sigma > 0))
        second = self._second_differences(ph.time_s, z, sigma, usable, T)
        index = starts[:, None] + np.arange(n)
        times = ph.time_s[index]
        centre = times.mean(axis=1)

        shape = (starts.size, cols.size)
        out = {k: np.full(shape, np.nan) for k in ("freq", "sigma", "phase", "amp", "chi2")}
        n_used = np.zeros(shape, dtype=int)
        n_rej = np.zeros(shape, dtype=int)
        for w, s0 in enumerate(starts):
            rows = index[w]
            t = times[w] - centre[w]
            context = second[max(0, s0 - c):s0 + n + c]
            for k in range(cols.size):
                ok = usable[rows, k]
                if ok.sum() < self.min_blocks:
                    continue
                d = context[:, k]
                d = d[np.isfinite(d)]
                scale = max(1.0, 1.4826 * np.median(np.abs(d))) if d.size >= 5 else 1.0
                r = self._fit_window(t[ok], z[rows, k][ok], sigma[rows, k][ok], T, scale)
                if r is None:
                    continue
                (out["freq"][w, k], out["sigma"][w, k], out["phase"][w, k],
                 out["amp"][w, k], out["chi2"][w, k], n_used[w, k], n_rej[w, k]) = r

        valid = np.isfinite(out["freq"])
        return FrequencyEstimates(
            centre, out["freq"], out["sigma"], out["phase"], out["amp"], out["chi2"],
            n_used, n_rej, valid, self._offsets, cols, n * T)

    @staticmethod
    def _second_differences(time_s, z, sigma, usable, T):
        """Phase second differences in units of their expected rms, one per
        block (NaN where the block or a neighbour is unusable or not adjacent)."""
        out = np.full(z.shape, np.nan)
        if z.shape[0] < 3:
            return out
        adjacent = np.isclose(np.diff(time_s), T, rtol=1e-6)
        ok = usable[:-2] & usable[1:-1] & usable[2:] & (adjacent[:-1] & adjacent[1:])[:, None]
        with np.errstate(invalid="ignore"):
            d = np.angle(z[2:] * z[:-2] * np.conj(z[1:-1]) ** 2)
            d /= np.sqrt(sigma[:-2] ** 2 + 4 * sigma[1:-1] ** 2 + sigma[2:] ** 2)
        out[1:-1] = np.where(ok, d, np.nan)
        return out

    def _fit_window(self, t, z, sigma, T, scale):
        """Fit one window's usable blocks; None if too few survive."""
        # Coarse frequency from adjacent blocks, removed before unwrapping.
        adjacent = np.isclose(np.diff(t), T, rtol=1e-6)
        lag = np.sum((z[1:] * np.conj(z[:-1]))[adjacent])
        coarse = np.angle(lag) / (2 * np.pi * T) if lag != 0 else 0.0
        phi = np.unwrap(np.angle(z * np.exp(-2j * np.pi * coarse * t)))
        ivw = 1 / sigma**2
        weight = ivw if self.weighting else np.ones(sigma.size)

        keep = np.ones(t.size, dtype=bool)
        while self.reject_sigma is not None and keep.sum() > self.min_blocks:
            # Leave-one-out residuals from the inverse-variance fit:
            # r_i / (1 - h_i), with variance sigma_i^2 / (1 - h_i).
            fit = self._line(t[keep], phi[keep], ivw[keep])
            if fit is None:
                return None
            a, b, _ = fit
            tk, wk = t[keep], ivw[keep]
            s0, s1, s2 = wk.sum(), (wk * tk).sum(), (wk * tk * tk).sum()
            h = wk * (s2 - 2 * tk * s1 + tk**2 * s0) / (s0 * s2 - s1**2)
            with np.errstate(divide="ignore", invalid="ignore"):
                u = np.abs(phi[keep] - a - b * tk) / (sigma[keep] * np.sqrt(1 - h))
            worst = np.nanargmax(u)
            if not u[worst] > self.reject_sigma * scale:
                break
            keep[np.flatnonzero(keep)[worst]] = False
        if keep.sum() < self.min_blocks:
            return None
        fit = self._line(t[keep], phi[keep], weight[keep])
        if fit is None:
            return None
        a, b, var_b = fit

        m = keep.sum()
        res = phi[keep] - a - b * t[keep]
        chi2 = np.sum(res**2 * ivw[keep]) / (m - 2) if m > 2 else np.nan
        if self.weighting:
            sig_b = np.sqrt(var_b)
        else:
            # Equal weights: propagate the sigma_i through the unweighted fit.
            tc = t[keep] - t[keep].mean()
            sig_b = np.sqrt(np.sum(tc**2 * sigma[keep] ** 2)) / np.sum(tc**2)
        amp = np.sum(ivw[keep] * np.abs(z[keep])) / np.sum(ivw[keep])
        freq = coarse + b / (2 * np.pi)
        phase = np.angle(np.exp(1j * a))
        return freq, sig_b / (2 * np.pi), phase, amp, chi2, m, t.size - m

    @staticmethod
    def _line(t, y, w):
        """Weighted straight line y = a + b t; returns a, b and var(b)."""
        s0, s1, s2 = w.sum(), (w * t).sum(), (w * t * t).sum()
        p0, p1 = (w * y).sum(), (w * t * y).sum()
        d = s0 * s2 - s1**2
        if not d > 1e-12 * s0 * s2:
            return None
        return (s2 * p0 - s1 * p1) / d, (s0 * p1 - s1 * p0) / d, s0 / d
