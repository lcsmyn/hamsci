"""Phase series of several stations, and where they are continuous.

The velocity method uses band-passed phase, so constant offsets between
stations do not matter, but a jump inside the record does: after a gap the
tracker could not bridge, a station's phase is off by an unknown whole
number of cycles. These helpers keep track of that:

``station_phase``  one tone of one station's ``Phasors``: full unwrapped
                   phase, rad, and its segment (phase is continuous within
                   a segment). With ``KalmanDoppler`` output, its filtered
                   phase and segments; otherwise the measured phase,
                   unwrapped block to block, with a new segment after every
                   invalid block.
``align``          several stations on one grid of the shared timescale
                   (``Phasors.abs_time_s``), NaN and segment -1 where a
                   station has no block.
``pieces``         the runs of rows in which every station has a phase and
                   stays in one segment.

``band_passed``     each such run averaged, band-passed (zero phase) in
                   one period band and trimmed: the processing the report
                   gives for the velocity, as a helper, for ``band_lag``.

``tid_velocity(..., segments=...)`` uses ``pieces`` to filter each run on
its own and fit one velocity to all of them.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
from scipy import signal

from ..dsp import kalman as K
from ..dsp.phasors import Phasors


def station_phase(ph: Phasors, column: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Shared-timescale block times, full phase (rad) and segment (-1 for
    none) of one tone."""
    if not 0 <= column < ph.n_tones:
        raise ValueError("column out of range")
    if K.SEGMENT in ph.info:
        seg = ph.info[K.SEGMENT][:, column].astype(int)
        phase = 2 * np.pi * ph.info[K.STATE][:, column, 0]
        phase = np.where(seg >= 0, phase, np.nan)
        return ph.abs_time_s, phase, seg
    ok = ph.valid[:, column] & np.isfinite(ph.phasor[:, column])
    starts = ok & ~np.concatenate([[False], ok[:-1]])
    seg = np.where(ok, np.cumsum(starts) - 1, -1)
    full = ph.steer_phase[:, column] + np.angle(ph.phasor[:, column])
    phase = np.full(ph.n_blocks, np.nan)
    for s in range(seg.max() + 1):
        rows = seg == s
        # Steering phase is carried in full; only the residual wraps.
        steer = ph.steer_phase[rows, column]
        phase[rows] = steer + np.unwrap(full[rows] - steer)
    return ph.abs_time_s, phase, seg


def align(stations: Sequence[Phasors], columns: int | Sequence[int]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """One tone from each station on a common block grid.

    stations: each station's ``Phasors`` (same block length, blocks on the
              shared timescale: ``abs_time_s`` matching between stations to
              within a quarter of a block).
    columns:  the tone's column, once or per station.

    Returns times (n,), phases (n, n_stations) and segments (n, n_stations).
    """
    stations = list(stations)
    cols = [columns] * len(stations) if np.ndim(columns) == 0 else list(columns)
    if not stations or len(cols) != len(stations):
        raise ValueError("give one column per station")
    T = stations[0].block_seconds
    if any(p.block_seconds != T for p in stations):
        raise ValueError("stations have different block lengths")
    series = [station_phase(p, c) for p, c in zip(stations, cols)]
    t0 = min(s[0][0] for s in series if s[0].size)
    index = []
    for t, _, _ in series:
        k = (t - t0) / T
        if t.size and np.abs(k - np.round(k)).max() > 0.25:
            raise ValueError("block times do not line up between stations")
        index.append(np.round(k).astype(int))
    n = max(int(k.max()) + 1 for k in index if k.size)
    phases = np.full((n, len(stations)), np.nan)
    segments = np.full((n, len(stations)), -1)
    for j, ((_, phase, seg), k) in enumerate(zip(series, index)):
        phases[k, j] = phase
        segments[k, j] = seg
    return t0 + np.arange(n) * T, phases, segments


def pieces(phases: np.ndarray, segments: np.ndarray | None = None) -> list[slice]:
    """Runs of rows in which every station has a finite phase and none
    changes segment. Without ``segments``, runs split only at NaN."""
    phases = np.asarray(phases)
    ok = np.isfinite(phases).all(axis=1)
    if segments is not None:
        segments = np.asarray(segments)
        if segments.shape != phases.shape:
            raise ValueError("segments must match phases")
        ok &= (segments >= 0).all(axis=1)
    out, start = [], None
    for i in range(phases.shape[0]):
        brk = start is not None and (not ok[i] or (segments is not None and (segments[i] != segments[i - 1]).any()))
        if brk:
            out.append(slice(start, i))
            start = None
        if ok[i] and start is None:
            start = i
    if start is not None:
        out.append(slice(start, phases.shape[0]))
    return out


def band_passed(phases: np.ndarray, dt_s: float, band_s: tuple[float, float] = (600.0, 5400.0), *,
                segments: np.ndarray | None = None, resample_s: float = 10.0, trim_s: float | None = None,
                order: int = 4) -> tuple[float, list[tuple[np.ndarray, np.ndarray]]]:
    """Each continuous piece of ``phases`` averaged to ``resample_s``,
    band-passed and trimmed, as ``tid_velocity`` does it.

    phases:     (n_samples, n_series), NaN where missing.
    dt_s:       sample spacing.
    band_s:     shortest and longest period kept, s.
    segments:   as from ``align``; the record is also cut where any changes.
    resample_s: averaging time before filtering.
    trim_s:     dropped at each end after filtering, where the filter has
                not settled; default the longest period.
    order:      Butterworth order of each band edge (``sosfiltfilt``, so
                zero phase: the same filter on every series adds no lag
                between them).

    Returns the spacing of the result, s, and per piece its times (s from
    the first row of ``phases``) and filtered values, (n, n_series).
    Pieces shorter than three longest periods are left out.
    """
    phases = np.asarray(phases, dtype=np.float64)
    if phases.ndim != 2:
        raise ValueError("phases must be (n_samples, n_series)")
    lo, hi = band_s
    if not 0 < lo < hi or not dt_s > 0 or not resample_s >= dt_s:
        raise ValueError("bad band or sample spacing")
    m = max(1, int(round(resample_s / dt_s)))
    step = m * dt_s
    if not lo > 2 * step:
        raise ValueError("the band's short end does not fit the resampling interval")
    sos = signal.butter(order, [1 / hi, 1 / lo], btype="bandpass", fs=1 / step, output="sos")
    trim = int(np.ceil((hi if trim_s is None else trim_s) / step))
    min_n = max(2 * trim + 10, 3 * hi / step)
    out = []
    for piece in pieces(phases, segments):
        x = phases[piece]
        n = x.shape[0] // m
        if n < min_n:
            continue
        t = (piece.start + np.arange(n * m)) * dt_s
        x = x[:n * m].reshape(n, m, -1).mean(axis=1)
        ts = t.reshape(n, m).mean(axis=1)
        keep = slice(trim, n - trim)
        out.append((ts[keep], signal.sosfiltfilt(sos, x, axis=0)[keep]))
    return step, out
