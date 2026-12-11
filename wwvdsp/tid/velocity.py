"""TID horizontal velocity by gradient plus Doppler (SUMMARY_REPORT, Section 5.2).

The disturbance is a pattern drifting horizontally at V. Moving the
ionosphere by V t is the same as moving transmitter and receiver by -V t,
so, with the disturbance near the midpoint of a single hop,

    d(phi)/dt = -V . (grad_rx phi + grad_tx phi) ~= -symmetry * V . g

where g is the horizontal phase gradient at the receivers. Three stations
give two baselines, the rows of B, and B g = (phi_1 - phi_0, phi_2 - phi_0)
at every sample. d(phi)/dt is the Doppler, taken from the mean phase of the
stations. V follows by least squares over time.

No reflection height, incidence angle or mirror model enters. Only
band-passed fluctuations are used, so constant or slowly drifting offsets
between stations (fringe ambiguity, calibration, clocks) do not matter.

Input: the three stations' unwrapped phase of one tone, rad, on a common
time grid, and the stations' positions, m, east and north. ``series.align``
builds the grid from the stations' ``Phasors`` (normally after the
reference-link correction and ``KalmanDoppler``) and gives each station's
segments too.

Gaps are not filled. The record is cut into pieces wherever a phase is
missing or, with ``segments``, wherever a station's segment changes (after
a gap the tracker could not bridge its phase is off by an unknown number of
cycles: joining across would put a false Doppler there). Short gaps should
be bridged upstream; ``KalmanDoppler`` coasts across them.

Processing of each piece, as in the report: average to ``resample_s``
(10 s), zero-phase band-pass (Butterworth, ``sosfiltfilt``) in one period
band, so that each TID present gets its own V; drop ``trim_s`` at each end
where the filter has not settled; solve for g(t). Pieces too short for that
are skipped. One V is then fitted to all pieces together.

The band-pass is a flag (``bandpass``). Off, each piece is only averaged,
and its mean gradient and mean d(phi)/dt are removed: that takes out
constant offsets between stations (a fringe ambiguity, calibration, a
different cycle count in each piece) but not slow drifts (clock residuals,
the terminator), and keeps every period, so two TIDs drifting at different
velocities give a mixture. ``band_s``, ``trim_s`` and ``order`` are then
unused, pieces need only 10 averaged samples, and ``sigma_v`` takes the
averaged samples as independent.

Single plane wave: g(t) then varies along one axis only (the wave vector),
and only the component of V along it is defined: the horizontal phase
velocity. The principal components of g(t) find the axis. When the smaller
over the larger eigenvalue is below ``plane_ratio`` the fit is made along
the axis only, and ``planar`` is set.

Points to watch (report, Section 5.2):
- Sign convention: checked against the simulator in ``tests/test_tid_velocity.py``
  (a pattern drifting at V is recovered as V). It also depends on the sign
  convention of the phases given, which must be that of the Doppler
  (phase increasing with a positive Doppler).
- Symmetry factor: 2 for a disturbance at the path midpoint; it drifts
  towards 1 if the gradient sits nearer one end of the path. Speed scales
  as 1 / symmetry; direction is unaffected.
- Mode-mixed segments must be removed first: with two rays the gradient
  means nothing.
- ``sigma_v`` is from the residuals, with the degrees of freedom of a
  band-limited signal (about 2 x duration x bandwidth), so it is
  approximate.
- ``explained`` says how much of the Doppler the fitted drift accounts
  for, over all the samples fitted. It is a mark of the fit as a whole: a
  TID that fills a part of the record and noise the rest gives a middling
  value, the fit being weighted by amplitude.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import signal

from .series import pieces


@dataclass(frozen=True)
class TIDVelocity:
    v: np.ndarray
    """Drift velocity (east, north), m/s."""
    sigma_v: np.ndarray
    """Approximate standard deviation of each component, m/s."""
    planar: bool
    """g(t) lies along one axis: only the component of V along it is
    determined, and ``v`` is that component times the axis."""
    axis: np.ndarray
    """Principal axis of g(t) (east, north), unit vector; the wave vector's
    direction up to sign for a plane wave."""
    eigen_ratio: float
    """Smaller over larger eigenvalue of the gradient's second moment."""
    time_s: np.ndarray
    """Times of the samples used, s from the first row of ``phases``."""
    gradient: np.ndarray
    """g(t), rad/m (east, north), (n, 2)."""
    dphidt: np.ndarray
    """Band-passed d(phi)/dt, rad/s, (n,)."""
    explained: float
    """How well the fit is: the fraction of the mean square of ``dphidt``
    that ``-symmetry * v . gradient`` accounts for, 1 minus the residual's
    sum of squares over that of ``dphidt``. 1 when one pattern drifting at
    ``v`` explains every sample; between 0 and 1 always. Low when what is
    in the band is not one drifting pattern, and also when the gradient is
    noisy (noise in ``gradient`` lowers it even if ``v`` is right). For
    unrelated ``gradient`` and ``dphidt`` it is not 0 but about the number
    of fitted components (2, or 1 if ``planar``) over the number of
    independent values, about 2 x duration x bandwidth."""

    @property
    def speed(self) -> float:
        return float(np.hypot(*self.v))

    @property
    def azimuth_deg(self) -> float:
        """Direction of travel, degrees clockwise from north."""
        return float(np.degrees(np.arctan2(self.v[0], self.v[1])) % 360)

    @property
    def phase_speed(self) -> float:
        """Horizontal phase speed of a single plane wave: V along the axis."""
        return float(abs(self.v @ self.axis))


def wave_vector(v: np.ndarray, period_s: float) -> tuple[np.ndarray, float]:
    """Horizontal wave vector, rad/m, and wavelength, m, of a plane wave of
    the given period travelling at ``v`` (report, Section 5.3)."""
    v = np.asarray(v, float)
    omega = 2 * np.pi / period_s
    return omega * v / (v @ v), float(np.hypot(*v) * period_s)


def tid_velocity(
    phases: np.ndarray,
    positions: np.ndarray,
    dt_s: float,
    band_s: tuple[float, float] = (600.0, 5400.0),
    *,
    segments: np.ndarray | None = None,
    bandpass: bool = True,
    symmetry: float = 2.0,
    resample_s: float = 10.0,
    trim_s: float | None = None,
    plane_ratio: float = 0.05,
    order: int = 4,
) -> TIDVelocity:
    """Drift velocity of the disturbance seen by three stations.

    phases:      unwrapped phase, rad, (n_samples, 3), one column per station;
                 NaN where missing.
    segments:    segment of each phase, (n_samples, 3), as from
                 ``series.align``; the record is also cut where any changes.
    positions:   station positions, m, (3, 2), east and north; any origin.
    dt_s:        sample spacing of ``phases``.
    band_s:      shortest and longest period kept, s (default the report's
                 10 to 90 min for medium-scale TIDs).
    bandpass:    band-pass each piece (True), or only remove its means
                 (False; see the module notes).
    symmetry:    factor in d(phi)/dt = -symmetry V . g; 2 at the midpoint.
    resample_s:  averaging time before filtering.
    trim_s:      dropped at each end after filtering; default the longest
                 period.
    plane_ratio: eigenvalue ratio below which g(t) is taken as one axis.
    order:       Butterworth order of each band edge.
    """
    phases = np.asarray(phases, dtype=np.float64)
    positions = np.asarray(positions, dtype=np.float64)
    if phases.ndim != 2 or phases.shape[1] != 3:
        raise ValueError("phases must be (n_samples, 3)")
    if positions.shape != (3, 2):
        raise ValueError("positions must be (3, 2): east and north of each station")
    lo, hi = band_s
    if not 0 < lo < hi or not dt_s > 0 or not resample_s >= dt_s or not symmetry > 0:
        raise ValueError("bad band, sample spacing or symmetry")
    B = positions[1:] - positions[0]
    if abs(np.linalg.det(B)) < 1e-3 * np.prod(np.linalg.norm(B, axis=1)):
        raise ValueError("the two baselines are parallel: only the trace velocity is defined")
    m = max(1, int(round(resample_s / dt_s)))
    step = m * dt_s
    if bandpass:
        if not lo > 2 * step:
            raise ValueError("the band's short end does not fit the resampling interval")
        sos = signal.butter(order, [1 / hi, 1 / lo], btype="bandpass", fs=1 / step, output="sos")
        trim = int(np.ceil((hi if trim_s is None else trim_s) / step))
        min_n = max(2 * trim + 10, 3 * hi / step)
    else:
        trim, min_n = 0, 10

    gs, rates, times = [], [], []
    for piece in pieces(phases, segments):
        x = phases[piece]
        n = x.shape[0] // m
        if n < min_n:
            continue
        t = (piece.start + np.arange(n * m)) * dt_s
        x = x[:n * m].reshape(n, m, 3).mean(axis=1)
        ts = t.reshape(n, m).mean(axis=1)
        xb = signal.sosfiltfilt(sos, x, axis=0) if bandpass else x
        keep = slice(trim, n - trim)
        # Gradient from the differential phases; d(phi)/dt from the mean phase.
        dphi = xb[:, 1:] - xb[:, :1]                         # (n, 2)
        g = np.linalg.solve(B, dphi.T).T[keep]               # rad/m
        rate = np.gradient(xb.mean(axis=1), step)[keep]      # rad/s
        if not bandpass:
            g, rate = g - g.mean(axis=0), rate - rate.mean()
        gs.append(g)
        rates.append(rate)
        times.append(ts[keep])
    if not gs:
        raise ValueError("no continuous piece is long enough"
                         + (" for the band (about 3 longest periods)" if bandpass else ""))
    g, dphidt, ts = np.concatenate(gs), np.concatenate(rates), np.concatenate(times)
    duration = sum(t[-1] - t[0] + step for t in times)

    # Principal axes of g(t).
    evals, evecs = np.linalg.eigh(g.T @ g)
    ratio = float(evals[0] / evals[1]) if evals[1] > 0 else 0.0
    axis = evecs[:, 1]
    planar = ratio < plane_ratio
    A = -symmetry * (g @ axis)[:, None] if planar else -symmetry * g
    sol, *_ = np.linalg.lstsq(A, dphidt, rcond=None)
    resid = dphidt - A @ sol
    if bandpass:
        dof = 2 * duration * (1 / lo - 1 / hi) - A.shape[1]
    else:
        dof = dphidt.size - 3 * len(gs) - A.shape[1]       # three means per piece
    dof = max(dof, 1.0)
    cov = np.linalg.inv(A.T @ A) * (resid @ resid) / dof
    if planar:
        v = sol[0] * axis
        sigma_v = np.sqrt(cov[0, 0]) * np.abs(axis)
    else:
        v = sol
        sigma_v = np.sqrt(np.diag(cov))
    total = float(dphidt @ dphidt)
    explained = 1.0 - float(resid @ resid) / total if total > 0 else 0.0
    return TIDVelocity(v, sigma_v, bool(planar), axis, ratio, ts, g, dphidt, explained)
