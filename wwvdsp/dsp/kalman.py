"""Stage: Kalman filter of each tone's phase, Doppler and Doppler rate.

``KalmanDoppler`` is a ``Stage``: ``Phasors`` in, ``Phasors`` out, the same
columns, so it can be switched on or off in a ``Pipeline`` like any other.
Normally it goes after ``LineReference``.

Output phasors: in each tracked column the phase is the filter's estimate
(the measured amplitude is kept), and the noise density is set so that
``Phasors.sigma_phase`` is the filter's phase standard deviation. A block
the filter coasted across (invalid input, or a rejected phase) therefore
has a phasor again, with a larger sigma; a block where there is no track is
invalid. The steering phase is left as it was, so the full phase is still
``steer_phase + angle(phasor)``. With ``replace_phase=False`` the phasors
pass through unchanged and only ``info`` is added. Note that filtered phases
of neighbouring blocks are correlated, unlike measured ones: a later stage
that weights blocks as independent (``PhaseSlope``) should be given the
measured phases.

``info`` gains, per tone (untracked columns NaN, False or -1):

    kalman_freq_hz         Doppler, Hz, relative to the tone's offset (the
                           Doppler plus any tuning error), (n_blocks, n_tones)
    kalman_sigma_hz        its standard deviation
    kalman_rate_hz_s       Doppler rate, Hz/s
    kalman_sigma_rate_hz_s its standard deviation
    kalman_innovation      measured minus predicted phase, cycles, wrapped;
                           NaN where nothing was measured
    kalman_nis             innovation squared over its predicted variance;
                           about 1 on average when the model fits
    kalman_used            the block's phase updated the track
    kalman_rejected        the block's phase was measured but gated out
    kalman_segment         track segment, from 0 per tone, -1 where none;
                           phase is continuous within a segment
    kalman_state           filtered [phase, f, fdot] in cycles (full phase,
                           steering included), Hz, Hz/s, (n_blocks, n_tones, 3)
    kalman_cov             its covariance, (n_blocks, n_tones, 3, 3)
    kalman_pred_state      state predicted from the previous block, before
                           this block's update (a segment's first block: its
                           starting state)
    kalman_pred_cov        its covariance

The last four are what a Rauch-Tung-Striebel smoother needs (not built yet).

Why a Kalman filter, compared with a line fit over a fixed window
(``PhaseSlope``): it weights each block by its own phase error, from its
C/N0, so a fade counts for less and an invalid block not at all; it unwraps
each phase against the prediction, not the previous noisy phase, the main
defence against cycle slips in fades; and it chooses its own averaging time
from how fast the Doppler may change against how noisy the phases are.

Model, per tone, with phase in cycles::

    x = [phase, f, fdot]              cycles, Hz, Hz/s
    x[k+1] = F x[k] + w,   F = [[1, dt, dt^2/2], [0, 1, dt], [0, 0, 1]]
    z[k]   = phase[k] + v, var(v) = (sigma_i^2 + extra_phase_rad^2) / (2 pi)^2

``w`` is the effect of white noise on d(fdot)/dt with density ``rate_noise``
((Hz/s)^2 per Hz): the Doppler rate wanders as a random walk. That density
is the one real choice. It is a prior on how fast the ionosphere can change,
and it sets the averaging time: larger follows faster changes and averages
less. Simulated on a TID of 0.1 Hz Doppler amplitude and 20 min period at
40 dB-Hz: 1e-10 gives 0.15 mHz rms; ten times smaller lags the TID (errors
twice the reported sigma, ``kalman_nis`` about 1.3, the sign of it); ten
times larger averages less (0.22 mHz, the reported sigma 35 % high).
Doppler scales with the carrier, so scale the density by the square of the
frequency ratio between bands (it may be given per tone).

Gating: a block whose innovation exceeds ``gate_sigma`` of its predicted
spread is not used (an impulse, a burst of interference). After
``max_rejects`` rejections in a row the filter restarts from the current
phase: a run of rejections means the track, not the data, is wrong.

Segments: when, after a missed block, the predicted phase spread grows past
``max_phase_sigma`` cycles (a long gap), the phase can no longer be
unwrapped across the gap, so the track ends and the next usable block
starts a new segment. Each segment starts from the first block's phase,
``init_freq_hz`` and a wide spread, so the second block sets the
frequency; Doppler must be within +-1/(2T) Hz (+-0.49 Hz for 1.024 s
blocks) for that, as for any measurement from these phasors.

Not modelled: several propagation modes at once. The innovations are then
not white and ``kalman_nis`` grows: a cheap flag that the single Doppler is
a mixture there.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from .phasors import Phasors

FREQ = "kalman_freq_hz"
SIGMA_FREQ = "kalman_sigma_hz"
RATE = "kalman_rate_hz_s"
SIGMA_RATE = "kalman_sigma_rate_hz_s"
INNOVATION = "kalman_innovation"
NIS = "kalman_nis"
USED = "kalman_used"
REJECTED = "kalman_rejected"
SEGMENT = "kalman_segment"
STATE = "kalman_state"
COV = "kalman_cov"
PRED_STATE = "kalman_pred_state"
PRED_COV = "kalman_pred_cov"


def _wrap_cycles(x):
    return x - np.round(x)


def transition(dt: float) -> np.ndarray:
    """State transition over ``dt`` seconds."""
    return np.array([[1.0, dt, dt * dt / 2], [0.0, 1.0, dt], [0.0, 0.0, 1.0]])


def process_noise(dt: float, rate_noise: float) -> np.ndarray:
    """Process noise over ``dt`` for white noise on d(fdot)/dt."""
    return rate_noise * np.array([[dt**5 / 20, dt**4 / 8, dt**3 / 6],
                                  [dt**4 / 8, dt**3 / 3, dt**2 / 2],
                                  [dt**3 / 6, dt**2 / 2, dt]])


class KalmanDoppler:
    """Stage: Kalman filter of phase, Doppler and Doppler rate per tone.

    rate_noise:       density of the white noise driving the Doppler rate,
                      (Hz/s)^2 per Hz; a number, or one per tone tracked.
    columns:          which tones to track; default all. Others pass through.
    replace_phase:    put the filtered phase and its sigma in the phasors
                      (True), or leave them as measured and only add info.
    min_cn0:          blocks below this C/N0 (dB-Hz) are not used, since
                      their phase error is no longer Gaussian.
    extra_phase_rad:  phase noise added in quadrature to each block's own,
                      for scatter the C/N0 does not explain (multipath).
    gate_sigma:       a phase farther than this many predicted standard
                      deviations from the prediction is rejected.
    max_rejects:      after this many rejections in a row, restart.
    max_phase_sigma:  end the track when, after a missed block, the
                      predicted phase spread exceeds this, cycles. (Not
                      while a new segment is taking its first blocks,
                      whose spread starts wide on purpose.)
    init_freq_hz, init_sigma_hz, init_sigma_rate:
                      a new segment's starting frequency, and the spread of
                      its frequency and rate.

    Causal: ``process`` returns every block it is given; nothing is held
    back, and ``flush`` returns no blocks.
    """

    def __init__(
        self,
        rate_noise: float | Sequence[float] = 1e-10,
        columns: Sequence[int] | None = None,
        replace_phase: bool = True,
        min_cn0: float = 10.0,
        extra_phase_rad: float = 0.0,
        gate_sigma: float = 5.0,
        max_rejects: int = 5,
        max_phase_sigma: float = 0.15,
        init_freq_hz: float = 0.0,
        init_sigma_hz: float = 0.3,
        init_sigma_rate: float = 0.01,
    ):
        q = np.atleast_1d(np.asarray(rate_noise, dtype=np.float64))
        if q.ndim != 1 or not (q > 0).all():
            raise ValueError("rate_noise must be positive")
        if not gate_sigma > 0 or not max_phase_sigma > 0 or max_rejects < 1:
            raise ValueError("gate_sigma, max_phase_sigma and max_rejects must be positive")
        if not extra_phase_rad >= 0 or not init_sigma_hz > 0 or not init_sigma_rate > 0:
            raise ValueError("bad noise or starting spreads")
        self.rate_noise = q
        self.columns = None if columns is None else [int(c) for c in columns]
        self.replace_phase = bool(replace_phase)
        self.min_cn0 = float(min_cn0)
        self.extra_phase_rad = float(extra_phase_rad)
        self.gate_sigma = float(gate_sigma)
        self.max_rejects = int(max_rejects)
        self.max_phase_sigma = float(max_phase_sigma)
        self.init_freq_hz = float(init_freq_hz)
        self.init_sigma_hz = float(init_sigma_hz)
        self.init_sigma_rate = float(init_sigma_rate)
        self._layout = None
        self._template = None

    # -- stage interface ---------------------------------------------------------

    def reset(self) -> None:
        """Forget the tracks; the next block starts a new run."""
        if self._layout is None:
            return
        k = self._cols.size
        self._x = np.full((k, 3), np.nan)
        self._P = np.full((k, 3, 3), np.nan)
        self._active = np.zeros(k, dtype=bool)
        self._segment = np.full(k, -1)
        self._rejects = np.zeros(k, dtype=int)
        self._missed = np.zeros(k, dtype=bool)     # last block not used
        self._amp = np.full(k, np.nan)             # last measured amplitude
        self._last_t = None

    def flush(self) -> Phasors:
        if self._template is None:
            raise RuntimeError("flush called before any phasors were processed")
        self.reset()
        return self._template

    def process(self, ph: Phasors) -> Phasors:
        """Add consecutive blocks; return them, filtered."""
        self._configure(ph)
        self._template = ph.blocks(slice(0, 0))
        if ph.n_blocks == 0:
            return ph
        tr = self._filter(ph)
        return self._output(ph, tr)

    # -- set-up ----------------------------------------------------------------

    def _configure(self, ph: Phasors) -> None:
        layout = (tuple(ph.offsets_hz), ph.block_seconds)
        if layout == self._layout:
            return
        if self._layout is not None and self._last_t is not None:
            raise ValueError("tones or block length changed in the middle of a run")
        cols = list(range(ph.n_tones)) if self.columns is None else self.columns
        if not cols or any(not 0 <= c < ph.n_tones for c in cols) or len(set(cols)) != len(cols):
            raise ValueError("bad columns")
        if self.rate_noise.size not in (1, len(cols)):
            raise ValueError("give rate_noise once or once per tone tracked")
        self._cols = np.array(cols)
        self._q = np.broadcast_to(self.rate_noise, (len(cols),)).copy()
        self._layout = layout
        self.reset()

    # -- the filter ----------------------------------------------------------------

    def _start(self, j, z, r):
        self._x[j] = [z, self.init_freq_hz, 0.0]
        self._P[j] = np.diag([r, self.init_sigma_hz**2, self.init_sigma_rate**2])
        self._active[j] = True
        self._segment[j] += 1
        self._rejects[j] = 0
        self._missed[j] = False

    def _filter(self, ph: Phasors) -> dict:
        n, k, cols = ph.n_blocks, self._cols.size, self._cols
        zph = ph.phasor[:, cols]
        with np.errstate(invalid="ignore", divide="ignore"):
            sigma = ph.sigma_phase[:, cols]
            usable = (ph.valid[:, cols] & np.isfinite(zph) & (ph.cn0_dbhz[:, cols] >= self.min_cn0)
                      & np.isfinite(sigma) & (sigma > 0))
        meas = (ph.steer_phase[:, cols] + np.angle(zph)) / (2 * np.pi)
        r = (np.where(usable, sigma, 0.0) ** 2 + self.extra_phase_rad**2) / (2 * np.pi) ** 2

        x_out = np.full((n, k, 3), np.nan)
        P_out = np.full((n, k, 3, 3), np.nan)
        x_pred = np.full((n, k, 3), np.nan)
        P_pred = np.full((n, k, 3, 3), np.nan)
        innov = np.full((n, k), np.nan)
        nis = np.full((n, k), np.nan)
        used = np.zeros((n, k), dtype=bool)
        rejected = np.zeros((n, k), dtype=bool)
        seg = np.full((n, k), -1)
        amp = np.full((n, k), np.nan)
        gate2 = self.gate_sigma**2
        limit = self.max_phase_sigma**2

        for i in range(n):
            t = ph.time_s[i]
            if self._last_t is not None and self._active.any():
                dt = t - self._last_t
                F = transition(dt)
                a = self._active
                self._x[a] = self._x[a] @ F.T
                self._P[a] = F @ self._P[a] @ F.T + self._q[a, None, None] * process_noise(dt, 1.0)
                lost = a & self._missed & (self._P[:, 0, 0] > limit)
                self._active[lost] = False
                self._x[lost] = np.nan
                self._P[lost] = np.nan
            self._last_t = t
            x_pred[i] = self._x
            P_pred[i] = self._P

            self._missed[:] = True
            for j in range(k):
                if not usable[i, j]:
                    continue
                self._amp[j] = abs(zph[i, j])
                if not self._active[j]:
                    self._start(j, meas[i, j], r[i, j])
                    x_pred[i, j], P_pred[i, j] = self._x[j], self._P[j]
                    used[i, j] = True
                    continue
                P = self._P[j]
                s = P[0, 0] + r[i, j]
                nu = _wrap_cycles(meas[i, j] - self._x[j, 0])
                innov[i, j], nis[i, j] = nu, nu * nu / s
                if nis[i, j] > gate2:
                    rejected[i, j] = True
                    self._rejects[j] += 1
                    if self._rejects[j] >= self.max_rejects:
                        self._start(j, meas[i, j], r[i, j])
                        x_pred[i, j], P_pred[i, j] = self._x[j], self._P[j]
                        innov[i, j] = nis[i, j] = np.nan
                        used[i, j], rejected[i, j] = True, False
                    continue
                gain = P[:, 0] / s
                self._x[j] = self._x[j] + gain * nu
                self._P[j] = P - np.outer(gain, P[0, :])
                self._rejects[j] = 0
                self._missed[j] = False
                used[i, j] = True

            x_out[i] = self._x
            P_out[i] = self._P
            seg[i] = np.where(self._active, self._segment, -1)
            amp[i] = np.where(self._active, self._amp, np.nan)

        return dict(x=x_out, P=P_out, x_pred=x_pred, P_pred=P_pred, innov=innov, nis=nis,
                    used=used, rejected=rejected, seg=seg, amp=amp)

    # -- output ----------------------------------------------------------------------

    def _output(self, ph: Phasors, tr: dict) -> Phasors:
        n, cols = ph.n_blocks, self._cols

        def full(values, fill, tail=(), dtype=float):
            out = np.full((n, ph.n_tones) + tail, fill, dtype=dtype)
            out[:, cols] = values
            return out

        x, P = tr["x"], tr["P"]
        info = dict(ph.info)
        info.update({
            FREQ: full(x[..., 1], np.nan),
            SIGMA_FREQ: full(np.sqrt(P[..., 1, 1]), np.nan),
            RATE: full(x[..., 2], np.nan),
            SIGMA_RATE: full(np.sqrt(P[..., 2, 2]), np.nan),
            INNOVATION: full(tr["innov"], np.nan),
            NIS: full(tr["nis"], np.nan),
            USED: full(tr["used"], False, dtype=bool),
            REJECTED: full(tr["rejected"], False, dtype=bool),
            SEGMENT: full(tr["seg"], -1, dtype=int),
            STATE: full(x, np.nan, (3,)),
            COV: full(P, np.nan, (3, 3)),
            PRED_STATE: full(tr["x_pred"], np.nan, (3,)),
            PRED_COV: full(tr["P_pred"], np.nan, (3, 3)),
        })
        if not self.replace_phase:
            return ph.replace(info=info)

        phasor = ph.phasor.copy()
        noise = ph.noise_density.copy()
        valid = ph.valid.copy()
        track = tr["seg"] >= 0
        amp = tr["amp"]
        phase = 2 * np.pi * x[..., 0] - ph.steer_phase[:, cols]
        sig2 = (2 * np.pi) ** 2 * P[..., 0, 0]
        phasor[:, cols] = np.where(track, amp * np.exp(1j * phase), np.nan)
        noise[:, cols] = np.where(track, 2 * amp**2 * sig2 / ph.variance_factor, np.nan)
        valid[:, cols] = track
        return ph.replace(phasor=phasor, noise_density=noise, valid=valid, info=info)
