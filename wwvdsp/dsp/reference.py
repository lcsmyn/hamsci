"""Reference-link correction at the offsite stations.

See ``docs/plans/reference_link.md``. Two stages, applied in this order to
the joined WWV and beacon phasors of one offsite board:

``SubtractReference``
    Subtracts, per beacon, the phase the base station received from the
    same beacon, interpolated onto the offsite block times. This removes
    everything the transmitter did: its clock and its whole chain up to the
    radiated field.

``LineReference``
    Fits, block by block, a straight line of phase against RF frequency
    through the beacons and subtracts it, evaluated at each WWV frequency.
    A phase that is the same at every frequency (the Ham It Up's LO, a
    chain's flat phase) and one proportional to frequency (any clock error,
    a chain's delay) are removed exactly. With one beacon only the second
    kind is assumed, and the beacon phase is scaled by ``f / f_beacon``.

Both work on full phase: the steering phase (``Phasors.steer_phase``) plus
the residual in the phasor, unwrapped from block to block. Unwrapping needs
the residual to move by less than half a cycle between usable blocks, which
steering ensures for crystal-clocked boards. The steering phase must be
carried in full, never reduced modulo a cycle: the line's weights are not
whole numbers, so a whole cycle dropped from a beacon's steering phase would
move every corrected WWV phase by a fraction of a cycle.

``ClockSteer`` applies the same line to frequency instead of phase: from
the beacons' measured frequencies it gives the deviation at which each WWV
tone arrives, to steer the WWV integrators (``SteeredReceiver``).

Not handled yet: cycle-slip detection, and the code tracker's identification
gaps (a beacon missing for 10 s is bridged only if its residual stays
within half a cycle).
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from .phasors import STEER_PHASE, Phasors


def _wrap(x):
    return (x + np.pi) % (2 * np.pi) - np.pi


class _Unwrapper:
    """Continuous full phase of some columns across calls."""

    def __init__(self, n: int):
        self.full = np.full(n, np.nan)
        self.steer = np.zeros(n)
        self.angle = np.zeros(n)

    def __call__(self, angle, steer, ok):
        """Full phase where ``ok``, NaN elsewhere; arrays (n_blocks, n)."""
        out = np.full(angle.shape, np.nan)
        for j in range(angle.shape[1]):
            for i in np.flatnonzero(ok[:, j]):
                if np.isnan(self.full[j]):
                    self.full[j] = steer[i, j] + angle[i, j]
                else:
                    self.full[j] += steer[i, j] - self.steer[j] + _wrap(angle[i, j] - self.angle[j])
                self.steer[j], self.angle[j] = steer[i, j], angle[i, j]
                out[i, j] = self.full[j]
        return out


def _usable(ph: Phasors, cols, min_cn0):
    sigma = ph.sigma_phase[:, cols]
    return (ph.valid[:, cols] & np.isfinite(ph.phasor[:, cols]) & np.isfinite(sigma)
            & (sigma > 0) & (ph.cn0_dbhz[:, cols] >= min_cn0))


class SubtractReference:
    """Stage: subtract the base station's reception of each beacon.

    columns:           beacon columns of the offsite phasors.
    reference_columns: the same beacons' columns in the base's phasors.
    max_gap_s:         interpolate only between base blocks at most this
                       far apart; offsite blocks elsewhere become invalid.
    min_cn0:           base blocks below this C/N0 are not used.

    Feed the base's phasors with ``add_reference`` (all at once offline, or
    as they arrive). ``process`` returns offsite blocks once base data
    reaches past them; ``flush`` returns the rest, invalid where uncovered.
    Blocks are matched on ``abs_time_s``. A timing error ``dt`` costs the
    base phase's rate of change times ``dt``; the base sees only the
    transmitter's slow drift, so even a second is harmless.

    Output: the beacon phasors multiplied by ``exp(-1j * base_phase)``, with
    the base's phase variance added to their noise density; ``info`` gains
    ``reference_phase`` (the subtracted phase, per tone, zero in other
    columns).
    """

    def __init__(self, columns: Sequence[int], reference_columns: Sequence[int],
                 max_gap_s: float = 5.0, min_cn0: float = 20.0):
        self.columns = [int(c) for c in columns]
        self.reference_columns = [int(c) for c in reference_columns]
        if not self.columns or len(self.columns) != len(self.reference_columns):
            raise ValueError("give the same number of columns and reference columns")
        if not max_gap_s > 0:
            raise ValueError("max_gap_s must be positive")
        self.max_gap_s = float(max_gap_s)
        self.min_cn0 = float(min_cn0)
        self._template = None
        self.reset()

    def reset(self) -> None:
        """Forget all data, offsite and base."""
        self._pending = self._template
        n = len(self.columns)
        self._ref_t = np.zeros(0)
        self._ref_phase = np.zeros((0, n))
        self._ref_var = np.zeros((0, n))
        self._ref_unwrap = _Unwrapper(n)

    def add_reference(self, ref: Phasors) -> None:
        """Append consecutive base blocks."""
        if ref.n_blocks == 0:
            return
        if any(not 0 <= c < ref.n_tones for c in self.reference_columns):
            raise ValueError("reference column out of range")
        cols = self.reference_columns
        t = ref.abs_time_s
        if self._ref_t.size and t[0] <= self._ref_t[-1]:
            raise ValueError("reference blocks must be added in time order")
        ok = _usable(ref, cols, self.min_cn0)
        phase = self._ref_unwrap(np.angle(ref.phasor[:, cols]), ref.steer_phase[:, cols], ok)
        var = np.where(ok, ref.sigma_phase[:, cols] ** 2, np.nan)
        self._ref_t = np.concatenate([self._ref_t, t])
        self._ref_phase = np.concatenate([self._ref_phase, phase])
        self._ref_var = np.concatenate([self._ref_var, var])

    def process(self, ph: Phasors) -> Phasors:
        if any(not 0 <= c < ph.n_tones for c in self.columns):
            raise ValueError("column out of range")
        if self._template is None:
            self._template = ph.blocks(slice(0, 0))
        if self._pending is None:
            self._pending = self._template
        self._pending = Phasors.concatenate([self._pending, ph])
        if not self._ref_t.size:
            return self._template
        m = int(np.searchsorted(self._pending.abs_time_s, self._ref_t[-1], side="right"))
        return self._output(m)

    def flush(self) -> Phasors:
        if self._template is None:
            raise RuntimeError("flush called before any phasors were processed")
        out = self._output(self._pending.n_blocks)
        self.reset()
        return out

    def _output(self, m: int) -> Phasors:
        if m <= 0:
            return self._template
        block = self._pending.blocks(slice(0, m))
        self._pending = self._pending.blocks(slice(m, None))
        t = block.abs_time_s
        cols = self.columns
        phase = np.full((m, len(cols)), np.nan)
        var = np.full((m, len(cols)), np.nan)
        rt = self._ref_t
        if rt.size >= 2:
            i = np.clip(np.searchsorted(rt, t, side="right"), 1, rt.size - 1)
            t0, t1 = rt[i - 1], rt[i]
            inside = (t >= t0) & (t <= t1) & (t1 - t0 <= self.max_gap_s)
            u = np.where(inside, (t - t0) / np.where(t1 > t0, t1 - t0, 1.0), 0.0)[:, None]
            p0, p1 = self._ref_phase[i - 1], self._ref_phase[i]
            v0, v1 = self._ref_var[i - 1], self._ref_var[i]
            phase = np.where(inside[:, None], (1 - u) * p0 + u * p1, np.nan)
            var = np.where(inside[:, None], (1 - u) ** 2 * v0 + u ** 2 * v1, np.nan)
            # Drop base data no longer needed (keep one block before the rest).
            keep = max(int(np.searchsorted(rt, t[-1], side="right")) - 1, 0)
            self._ref_t = rt[keep:]
            self._ref_phase = self._ref_phase[keep:]
            self._ref_var = self._ref_var[keep:]

        ok = np.isfinite(phase)
        phasor = block.phasor.copy()
        noise = block.noise_density.copy()
        valid = block.valid.copy()
        ref_phase = np.zeros(block.phasor.shape)
        for j, c in enumerate(cols):
            phasor[:, c] = np.where(ok[:, j], phasor[:, c] * np.exp(-1j * np.nan_to_num(phase[:, j])), np.nan)
            amp2 = np.abs(block.phasor[:, c]) ** 2
            noise[:, c] = noise[:, c] + amp2 * np.nan_to_num(var[:, j]) * 2 / block.variance_factor
            valid[:, c] &= ok[:, j]
            ref_phase[:, c] = np.nan_to_num(phase[:, j])
        phasor[~valid] = np.nan
        info = dict(block.info)
        info["reference_phase"] = ref_phase
        return block.replace(phasor=phasor, noise_density=noise, valid=valid, info=info)


class LineReference:
    """Stage: remove the straight line in frequency fitted to the beacons.

    beacon_columns: one or two beacon columns.
    columns:        columns to correct; default all others.
    min_cn0:        beacon blocks below this C/N0 are not used.

    Needs ``center_hz`` so that every tone's RF frequency is known. Works
    block by block, with no smoothing: offsite clocks wander within seconds,
    and every block's beacons carry that block's clock error exactly.

    Output: corrected columns hold the corrected phase (wrapped, with their
    steering phase folded in, which is now zero), and the beacons' noise,
    weighted by the line, added to their noise density. A block is valid
    where its tone and all beacons are. Beacon columns pass through.
    ``info`` gains:

        line_correction   phase subtracted, rad, (n_blocks, n_tones); the
                          offsite clock's full phase, so large
        line_time_error_s slope of the line over 2 pi: the station's time
                          error (clock plus chain delay) relative to the
                          base, up to a constant, (n_blocks,); the sign
                          follows the phase convention of the data
        line_phase_rad    intercept at 0 Hz, (n_blocks,); NaN with one
                          beacon
    """

    def __init__(self, beacon_columns: Sequence[int], columns: Sequence[int] | None = None,
                 min_cn0: float = 20.0):
        self.beacon_columns = [int(c) for c in beacon_columns]
        if not 1 <= len(self.beacon_columns) <= 2 or len(set(self.beacon_columns)) != len(self.beacon_columns):
            raise ValueError("give one or two distinct beacon columns")
        self.columns = None if columns is None else [int(c) for c in columns]
        self.min_cn0 = float(min_cn0)
        self._unwrap = _Unwrapper(len(self.beacon_columns))
        self._template = None

    def reset(self) -> None:
        self._unwrap = _Unwrapper(len(self.beacon_columns))

    def flush(self) -> Phasors:
        if self._template is None:
            raise RuntimeError("flush called before any phasors were processed")
        self.reset()
        return self._template

    def process(self, ph: Phasors) -> Phasors:
        b = self.beacon_columns
        if any(not 0 <= c < ph.n_tones for c in b):
            raise ValueError("beacon column out of range")
        cols = self.columns if self.columns is not None else [c for c in range(ph.n_tones) if c not in b]
        if any(not 0 <= c < ph.n_tones or c in b for c in cols) or not cols:
            raise ValueError("bad columns to correct")
        f = ph.rf_hz
        self._template = ph.blocks(slice(0, 0))
        if ph.n_blocks == 0:
            return ph

        ok = _usable(ph, b, self.min_cn0)
        steer = ph.steer_phase
        y = self._unwrap(np.angle(ph.phasor[:, b]), steer[:, b], ok)
        var = ph.sigma_phase[:, b] ** 2
        fb = f[b]
        fc = f[cols]
        if len(b) == 2:
            if fb[0] == fb[1]:
                raise ValueError("the beacons must be at different frequencies")
            w = np.stack([(fb[1] - fc) / (fb[1] - fb[0]), (fc - fb[0]) / (fb[1] - fb[0])], axis=1)
            slope = (y[:, 1] - y[:, 0]) / (fb[1] - fb[0])
            intercept = y[:, 0] - slope * fb[0]
        else:
            w = (fc / fb[0])[:, None]
            slope = y[:, 0] / fb[0]
            intercept = np.full(ph.n_blocks, np.nan)
        line = y @ w.T                       # (n_blocks, n_cols)
        line_var = var @ (w ** 2).T

        good = ok.all(axis=1)
        phasor = ph.phasor.copy()
        noise = ph.noise_density.copy()
        valid = ph.valid.copy()
        new_steer = steer.copy()
        correction = np.zeros(ph.phasor.shape)
        z = ph.phasor[:, cols]
        corrected = np.exp(1j * _wrap(np.angle(z) + steer[:, cols] - np.nan_to_num(line)))
        phasor[:, cols] = np.abs(z) * corrected
        noise[:, cols] = noise[:, cols] + np.abs(z) ** 2 * np.nan_to_num(line_var) * 2 / ph.variance_factor
        valid[:, cols] &= good[:, None]
        new_steer[:, cols] = 0.0
        correction[:, cols] = np.where(good[:, None], line, np.nan)
        phasor[~valid] = np.nan

        info = dict(ph.info)
        if STEER_PHASE in info or steer.any():
            info[STEER_PHASE] = new_steer
        info.update(line_correction=correction,
                    line_time_error_s=np.where(good, slope / (2 * np.pi), np.nan),
                    line_phase_rad=np.where(good, intercept, np.nan))
        return ph.replace(phasor=phasor, noise_density=noise, valid=valid, info=info)


class ClockSteer:
    """Where each tone arrives, from the beacons' frequencies.

    A crystal-clocked board sees every tone shifted by its clock error (and,
    with an upconverter, by the same amount at every frequency): a straight
    line in frequency, like the phase. The beacons do not move with the
    ionosphere, so the line through their measured frequency deviations
    gives each WWV tone's deviation from nominal, which keeps it inside the
    integrator's capture range (about +-0.5 Hz at 1 s blocks).

    window_s:   each beacon's frequency is the slope of its full phase over
                its usable blocks in the last ``window_s`` seconds: the
                newest block and those a whole number k of blocks before
                it with ``k * block_seconds < window_s`` (4 blocks for a
                4 s window and 1 s blocks). Counting whole blocks keeps
                the choice clear of rounding in the block times.
    min_cn0:    beacon blocks below this C/N0 are not used.
    max_hold_s: a beacon with too few recent blocks (an identification
                gap) keeps its last frequency for this long.

    Feed the beacon phasors (beacon columns only, with ``center_hz``) block
    by block with ``update``; then ``deviation_hz(rf_hz)`` gives the
    deviation at any RF frequencies, once ``ready``. With one beacon the
    deviation is scaled by ``f / f_beacon``, which assumes no upconverter.
    """

    def __init__(self, window_s: float = 4.0, min_cn0: float = 30.0, max_hold_s: float = 30.0):
        if window_s <= 0 or max_hold_s < 0:
            raise ValueError("window_s must be positive and max_hold_s not negative")
        self.window_s = float(window_s)
        self.min_cn0 = float(min_cn0)
        self.max_hold_s = float(max_hold_s)
        self.reset()

    def reset(self) -> None:
        self._rf = None
        self._unwrap = None
        self._t = []
        self._phase = []
        self._freq = None
        self._freq_time = None
        self._now = None

    def update(self, beacons: Phasors) -> None:
        """Add consecutive blocks of the beacon phasors."""
        if beacons.n_blocks == 0:
            return
        rf = beacons.rf_hz
        n = rf.size
        if not 1 <= n <= 2:
            raise ValueError("give one or two beacon columns")
        if self._rf is None:
            if n == 2 and rf[0] == rf[1]:
                raise ValueError("the beacons must be at different frequencies")
            self._rf = rf.copy()
            self._unwrap = _Unwrapper(n)
            self._t = [np.zeros(0) for _ in range(n)]
            self._phase = [np.zeros(0) for _ in range(n)]
            self._freq = np.full(n, np.nan)
            self._freq_time = np.full(n, -np.inf)
        elif not np.array_equal(rf, self._rf):
            raise ValueError("beacon frequencies changed")
        cols = list(range(n))
        ok = _usable(beacons, cols, self.min_cn0)
        full = self._unwrap(np.angle(beacons.phasor), beacons.steer_phase, ok)
        t = beacons.time_s
        self._now = t[-1]
        block_s = beacons.block_seconds
        for j in cols:
            tj = np.concatenate([self._t[j], t[ok[:, j]]])
            pj = np.concatenate([self._phase[j], full[ok[:, j], j]])
            recent = np.rint((self._now - tj) / block_s) * block_s < self.window_s
            self._t[j], self._phase[j] = tj[recent], pj[recent]
            if self._t[j].size >= 2:
                slope = np.polyfit(self._t[j] - self._t[j][-1], self._phase[j] - self._phase[j][-1], 1)[0]
                self._freq[j] = slope / (2 * np.pi)
                self._freq_time[j] = self._now

    @property
    def ready(self) -> bool:
        return (self._freq is not None and np.isfinite(self._freq).all()
                and (self._now - self._freq_time <= self.max_hold_s).all())

    def beacon_deviation_hz(self) -> np.ndarray:
        """Each beacon's current frequency deviation from nominal, Hz."""
        if not self.ready:
            raise RuntimeError("no current beacon frequencies")
        return self._freq.copy()

    def deviation_hz(self, rf_hz) -> np.ndarray:
        """Deviation from nominal at which tones at ``rf_hz`` arrive."""
        d = self.beacon_deviation_hz()
        f = np.asarray(rf_hz, dtype=np.float64)
        fb = self._rf
        if fb.size == 1:
            return d[0] * f / fb[0]
        return d[0] + (d[1] - d[0]) * (f - fb[0]) / (fb[1] - fb[0])
