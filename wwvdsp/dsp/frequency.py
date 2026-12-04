"""Stage: frequency as the slope of phase, with inverse-variance weighting.

``PhaseSlope`` is a ``Stage``: the phasors pass through unchanged, and each
block gains, in ``info``, the estimate of the window it belongs to. It is a
check with no prior on the ionosphere (unlike ``KalmanDoppler``, whose
``rate_noise`` is one): use it to tune that prior on real recordings, and
where independent estimates are wanted. Give it measured phases (put it
before ``KalmanDoppler``, or run that with ``replace_phase=False``), since
filtered phases are correlated from block to block.

``info`` gains, per tone (columns not measured NaN, 0 or False)::

    slope_freq_hz       fitted frequency, Hz, relative to the tone's offset
    slope_sigma_hz      its rms error from the blocks' sigma_i
    slope_phase         fitted phase at the window centre, rad, wrapped
    slope_chi2          weighted scatter about the line per degree of freedom
    slope_n_used        blocks used in the fit
    slope_n_rejected    blocks dropped as outliers
    slope_valid         the window could be fitted

and per block::

    slope_window        index of the window the block takes its values
                        from, from 0 in a run; -1 for none (the partial
                        window at the end of a run, or between windows)
    slope_time_s        that window's centre time
    slope_centre        True at one block per window (its centre block):
                        the rows holding independent estimates

With overlapping windows (``hop_s`` shorter than ``window_s``) a block takes
the window whose centre is nearest. ``windows(ph)`` collects one row per
window.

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
should then be multiplied by sqrt(chi2) (``windows`` gives that as
``sigma_hz_scaled``).

Latency: a window is measured once ``context_s`` of blocks after it have
arrived, so blocks are released that much late; ``flush`` releases the
rest.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from .phasors import Phasors

FREQ = "slope_freq_hz"
SIGMA_FREQ = "slope_sigma_hz"
PHASE = "slope_phase"
CHI2 = "slope_chi2"
N_USED = "slope_n_used"
N_REJECTED = "slope_n_rejected"
VALID = "slope_valid"
WINDOW = "slope_window"
TIME = "slope_time_s"
CENTRE = "slope_centre"

_PER_TONE = {FREQ: np.nan, SIGMA_FREQ: np.nan, PHASE: np.nan, CHI2: np.nan,
             N_USED: 0, N_REJECTED: 0, VALID: False}


def windows(ph: Phasors) -> dict:
    """One row per window from ``PhaseSlope``'s output: the ``info``
    entries at the window centre blocks, without the ``slope_`` prefix,
    every column (those not measured NaN), plus ``time_s`` (window
    centres), ``window`` and ``sigma_hz_scaled`` (``sigma_hz`` scaled up by
    the observed scatter when that is larger)."""
    if CENTRE not in ph.info:
        raise ValueError("no PhaseSlope output in these phasors")
    rows = np.flatnonzero(ph.info[CENTRE])
    out = {k[len("slope_"):]: ph.info[k][rows] for k in _PER_TONE}
    out["time_s"] = ph.info[TIME][rows]
    out["window"] = ph.info[WINDOW][rows]
    out["sigma_hz_scaled"] = out["sigma_hz"] * np.sqrt(np.maximum(out["chi2"], 1.0))
    return out


class PhaseSlope:
    """Stage: frequency in windows of ``window_s``, added to ``info``.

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
                   Blocks are released this much late; near the ends of a
                   run the context is shorter.
    min_fraction:  fraction of a window's blocks that must remain for a fit
                   (at least 3 blocks).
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
        self._template = None

    # -- set-up -------------------------------------------------------------

    def _configure(self, ph: Phasors) -> None:
        layout = (tuple(ph.offsets_hz), ph.block_seconds)
        if layout == self._layout:
            return
        if self._layout is not None and self._seen:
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
        self._layout = layout
        self._template = ph.blocks(slice(0, 0))
        self.reset()

    # -- stage interface ----------------------------------------------------

    def reset(self) -> None:
        """Forget held-back blocks; the next block starts a new run."""
        if self._layout is None:
            return
        self._buf = self._template
        self._buf_start = 0       # run index of the buffer's first block
        self._seen = 0            # blocks received in this run
        self._released = 0        # blocks returned in this run
        self._next_w = 0          # next window to measure
        self._results = {}        # window -> (centre time, per-tone dict)

    def process(self, ph: Phasors) -> Phasors:
        """Add consecutive blocks; return those whose windows are measured."""
        self._configure(ph)
        self._template = ph.blocks(slice(0, 0))
        self._buf = Phasors.concatenate([self._buf, ph])
        self._seen += ph.n_blocks
        self._measure_ready(final=False)
        return self._release(final=False)

    def flush(self) -> Phasors:
        """End of a run: measure the windows still possible, return the
        blocks held back (the partial window's without estimates) and start
        again."""
        if self._layout is None:
            raise RuntimeError("flush called before any phasors were processed")
        self._measure_ready(final=True)
        out = self._release(final=True)
        self.reset()
        return out

    # -- windows ------------------------------------------------------------

    def _measure_ready(self, final: bool) -> None:
        n, hop, c = self.n_blocks, self.hop_blocks, self.context_blocks
        # Second differences need one block beyond the context.
        after = 0 if final else (c + 1 if c else 0)
        ws = []
        w = self._next_w
        while w * hop + n + after <= self._seen:
            ws.append(w)
            w += 1
        if not ws:
            return
        starts = np.array(ws) * hop - self._buf_start
        time_s, res = self._measure(self._buf, starts)
        for i, w in enumerate(ws):
            self._results[w] = (time_s[i], {k: v[i] for k, v in res.items()})
        self._next_w = ws[-1] + 1

    def _assign(self, b: int) -> int:
        """Window block ``b`` takes its values from, or -1."""
        n, hop = self.n_blocks, self.hop_blocks
        lo = max(0, -(-(b - n + 1) // hop))
        hi = min(b // hop, self._next_w - 1)
        if lo > hi:
            return -1
        w = int(np.floor((b - (n - 1) / 2) / hop + 0.5))
        return min(max(w, lo), hi)

    def _release(self, final: bool) -> Phasors:
        hop, n, c = self.hop_blocks, self.n_blocks, self.context_blocks
        stop = self._seen if final else min(self._seen, self._next_w * hop)
        if stop <= self._released:
            return self._template
        a, b = self._released - self._buf_start, stop - self._buf_start
        out = self._buf.blocks(slice(a, b))
        k = out.n_blocks
        info = dict(out.info)
        for key, fill in _PER_TONE.items():
            dtype = bool if key == VALID else (int if key in (N_USED, N_REJECTED) else float)
            info[key] = np.full((k, out.n_tones), fill, dtype=dtype)
        window = np.full(k, -1)
        centre = np.zeros(k, dtype=bool)
        time_s = np.full(k, np.nan)
        for i in range(k):
            blk = self._released + i
            w = self._assign(blk)
            if w < 0:
                continue
            window[i] = w
            t, vals = self._results[w]
            time_s[i] = t
            centre[i] = blk == w * hop + (n - 1) // 2
            for key, v in vals.items():
                info[key][i, self._cols] = v
        info.update({WINDOW: window, TIME: time_s, CENTRE: centre})
        self._released = stop

        # Keep what later windows and releases need: the unreleased blocks,
        # and the next window's context with one block before it.
        keep = min(self._released, self._next_w * hop - (c + 1 if c else 0))
        keep = max(keep, self._buf_start)
        self._buf = self._buf.blocks(slice(keep - self._buf_start, None))
        self._buf_start = keep
        first_needed = max(0, -(-(self._released - n + 1) // hop))
        self._results = {w: r for w, r in self._results.items() if w >= first_needed}
        return out.replace(info=info)

    def _measure(self, ph: Phasors, starts: np.ndarray):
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
        out = {k: np.full(shape, np.nan) for k in (FREQ, SIGMA_FREQ, PHASE, "amp", CHI2)}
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
                (out[FREQ][w, k], out[SIGMA_FREQ][w, k], out[PHASE][w, k],
                 out["amp"][w, k], out[CHI2][w, k], n_used[w, k], n_rej[w, k]) = r
        del out["amp"]
        out.update({N_USED: n_used, N_REJECTED: n_rej, VALID: np.isfinite(out[FREQ])})
        return centre, out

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
