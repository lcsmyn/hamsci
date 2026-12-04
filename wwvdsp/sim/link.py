"""Phasor-level simulation of the two-beacon reference link.

Test 1 of ``docs/plans/reference_link.md``. A transmitter and a base on
independent MV89A-class clocks; station A on a crystal; station B with a
Ham It Up upconverter and a Pluto on two independent crystals. Every chain,
antenna and path drifts with a simulated day of temperature and a rain
shower. The simulation produces, per station, the unwrapped phase of every
tone (five WWV, two beacons) as the receiver would measure it block by
block, including the tone steering that keeps crystal-clocked tones inside
the integrator's capture. ``correct`` then applies the plan's two steps, and
``evaluate`` compares the result with what it should be.

Not modelled: samples and the code tracker (each tone is a phasor with
Gaussian noise at its C/N0), sky-wave echoes, cycle slips, gaps.

Sign conventions. A station whose clock reads ``t + x(t)`` at true time
``t`` has LO phase ``2 pi f (t + x)``, so a tone arriving with phase ``p`` is
measured as ``p - 2 pi f x``, and its blocks are centred at equal steps of
its own clock, not of true time. A transmitter with clock error ``x_T``
radiates ``+2 pi f x_T``. The Ham It Up adds its LO phase,
``+2 pi f_u x_u``; the Pluto then measures the tone at ``f + f_u``. The
plan's algebra uses the opposite sign for clocks; nothing depends on it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.signal import lfilter

C = 299_792_458.0
DAY = 86400.0


# --------------------------------------------------------------------------
# Models


@dataclass(frozen=True)
class Clock:
    """Fractional frequency y(t); time error x(t) is its integral."""

    offset: float
    """y at the start."""
    white_fm: float
    """rms y per block, independent from block to block."""
    random_walk: float
    """random-walk FM: rms change of y per sqrt(second)."""
    temp_coeff: float = 0.0
    """y per degree C of (lagged) temperature."""
    temp_lag_s: float = 1800.0


MV89A = Clock(offset=3e-12, white_fm=1e-12, random_walk=1e-14)
"""Typical double-oven OCXO, free running."""

CRYSTAL = Clock(offset=1e-6, white_fm=3e-10, random_walk=1e-11, temp_coeff=5e-8)
"""A plain board crystal or cheap TCXO, in a box that follows the weather."""


@dataclass(frozen=True)
class Chain:
    """Phase of an analogue chain or antenna at RF frequency ``f``.

    A high-pass corner (loop L/R, amplifier coupling) whose frequency moves
    with temperature and wetness gives the part that is not a straight line
    in ``f``; a flat phase and a cable delay give the straight-line part.
    """

    corner_hz: float = 300e3
    corner_per_c: float = 3e-3
    """fractional change of the corner per degree C."""
    flat_per_c: float = 0.5e-3
    """rad per degree C."""
    delay_per_c: float = 19e-12
    """s per degree C: 50 m of coax at 75 ppm/C."""
    wet_flat: float = 10e-3
    """rad at full wetness."""
    wet_corner: float = 0.05
    """fractional change of the corner at full wetness."""
    lag_s: float = 1800.0

    def phase(self, f, temp, wet):
        f = np.asarray(f, float)
        fc = self.corner_hz * (1 + self.corner_per_c * temp + self.wet_corner * wet)
        return (np.arctan(fc[:, None] / f) - np.arctan(self.corner_hz / f)
                + (self.flat_per_c * temp + self.wet_flat * wet)[:, None]
                - 2 * np.pi * f * (self.delay_per_c * temp)[:, None])


@dataclass(frozen=True)
class Transmitter:
    """The beacon chain after the DAC: drivers, network, wire, radials.

    Per beacon: a temperature coefficient and a phase step when wet ground
    detunes the feedpoint. ``azimuth_wet`` is the rms of the part of the wet
    step that differs between directions (uneven radials, uneven soil).
    """

    temp_coeff: tuple = (1e-4, -1e-4)
    """rad per degree C, per beacon."""
    wet_phase: tuple = (0.10, -0.06)
    """rad at full wetness, per beacon."""
    azimuth_wet: float = 5e-3
    lag_s: float = 900.0


@dataclass(frozen=True)
class LinkConfig:
    duration_s: float = DAY
    block_seconds: float = 1.024
    wwv_hz: tuple = (5e6, 10e6, 15e6, 20e6, 25e6)
    beacon_hz: tuple = (10.125e6, 18.125e6)
    upconverter_hz: float = 125e6
    wwv_cn0: float = 39.0
    beacon_cn0: tuple = (74.0, 69.0)
    distance_m: dict = field(default_factory=lambda: {"base": 500.0, "A": 1000.0, "B": 1000.0})
    soil_delay_s: float = 0.05e-9
    """rms change of a path's delay at full wetness."""
    temp_swing_c: float = 8.0
    cloud_rms_c: float = 1.0
    rain_s: tuple = (15 * 3600.0, 18 * 3600.0)
    acquisition_error_hz: float = 0.05
    steer_gain: float = 0.25
    seed: int = 0
    clocks: dict = field(default_factory=lambda: {
        "tx": MV89A,
        "base": Clock(-2e-12, 1e-12, 1e-14),
        "A": CRYSTAL,
        "pluto": Clock(2e-6, 3e-10, 1e-11, 8e-8),
        "upconverter": Clock(10e-6, 3e-10, 1e-11, 1e-7),
    })
    chain: Chain = Chain()
    transmitter: Transmitter = Transmitter()


@dataclass(frozen=True)
class Received:
    """What one station measures: unwrapped phase of every tone per block."""

    name: str
    time_s: np.ndarray
    """True time of each block centre, (n,)."""
    phase: np.ndarray
    """Unwrapped measured phase, (n, n_tones). Arbitrary whole cycles at start."""
    freq_hz: np.ndarray
    """RF frequency of each tone, (n_tones,)."""
    wwv_cols: np.ndarray
    beacon_cols: np.ndarray
    ideal: np.ndarray | None = None
    """For offsite stations: what the corrected WWV phase should be,
    (n, n_wwv), up to a constant."""
    steer: np.ndarray | None = None
    """Steering phase, (n, n_tones); None where the station does not steer."""
    start_s: float = 0.0
    """The station's own clock reading at the start of its first block."""
    cn0_dbhz: np.ndarray | None = None
    """C/N0 of each tone, (n_tones,)."""

    def to_phasors(self, block_seconds):
        """The measurement as the receiver's ``Phasors``: residual phasors,
        steering phase in ``info``, block times on the station's own clock
        from ``start_s`` (``epoch_s``), RF frequencies in ``center_hz``."""
        from ..dsp.phasors import STEER_PHASE, Phasors

        n, m = self.phase.shape
        steer = np.zeros((n, m)) if self.steer is None else self.steer
        z = np.exp(1j * (self.phase - steer))
        n0 = np.broadcast_to(10 ** (-np.asarray(self.cn0_dbhz) / 10), (n, m)).copy()
        info = {} if self.steer is None else {STEER_PHASE: steer}
        return Phasors((np.arange(n) + 0.5) * block_seconds, z, n0, 1 / block_seconds,
                       np.zeros(m), block_seconds, info=info,
                       center_hz=self.freq_hz.copy(), epoch_s=self.start_s)


# --------------------------------------------------------------------------
# Building blocks


def lag(x, tau_s, step_s):
    """First-order low-pass, started at the first value."""
    a = step_s / (tau_s + step_s)
    y, _ = lfilter([a], [1, a - 1], x, zi=[x[0] * (1 - a)])
    return y


def weather(t, cfg, rng):
    """Temperature (deg C about the mean) and wetness (0..1) on grid ``t``."""
    step = t[1] - t[0]
    temp = cfg.temp_swing_c * np.sin(2 * np.pi * (t / DAY - 0.375))
    clouds = lag(rng.standard_normal(t.size), 600.0, step)
    temp = temp + cfg.cloud_rms_c * clouds / clouds.std()
    raining = ((t >= cfg.rain_s[0]) & (t < cfg.rain_s[1])).astype(float)
    wet = np.empty_like(t)
    w, up, down = 0.0, step / (600.0 + step), step / (3 * 3600.0 + step)
    for i, r in enumerate(raining):
        w += (up if r > w else down) * (r - w)
        wet[i] = w
    return temp, wet


def clock_error(clock, t, temp, rng):
    """Time error x(t) on the grid ``t``, zero at the start."""
    step = t[1] - t[0]
    n = t.size
    y = (clock.offset
         + clock.temp_coeff * lag(temp, clock.temp_lag_s, step)
         + np.cumsum(rng.standard_normal(n)) * clock.random_walk * np.sqrt(step)
         + rng.standard_normal(n) * clock.white_fm)
    return np.concatenate([[0.0], np.cumsum(y[:-1]) * step])


def sky_phase(f, t, rng):
    """WWV sky phase, (n, n_f): a diurnal swing and three TIDs, scaling as 1/f."""
    p = 40 * np.sin(2 * np.pi * t / DAY + 1.0)
    for period, amp in ((1200.0, 3.0), (2400.0, 6.0), (5400.0, 10.0)):
        p = p + amp * np.sin(2 * np.pi * t / period + rng.uniform(0, 2 * np.pi))
    return p[:, None] * (10e6 / np.asarray(f, float))


def block_times(x_grid, grid, n_blocks, step, start):
    """True times of blocks centred at equal steps of a station's own clock."""
    tau = start + (np.arange(n_blocks) + 0.5) * step
    t = tau.copy()
    for _ in range(3):
        t = tau - np.interp(t, grid, x_grid)
    return t


def track(true_phase, sigma, freq_hz, beacon_cols, step, rng, acq_error_hz, gain):
    """Measure phase block by block with tone steering.

    Each tone is integrated at a steered frequency; the phasor holds only
    the residual, which is unwrapped and added to the known steering phase.
    The steering frequency of every tone comes from the straight line, in
    frequency, through the two beacons' measured frequencies.
    """
    n, m = true_phase.shape
    noise = sigma * (rng.standard_normal((n, m)) + 1j * rng.standard_normal((n, m)))
    b = np.asarray(beacon_cols)
    f1, f2 = freq_hz[b]
    nu_b = (true_phase[1, b] - true_phase[0, b]) / (2 * np.pi * step) + acq_error_hz
    steer = np.zeros((n, m))
    resid = np.empty((n, m))
    s = np.zeros(m)
    for k in range(n):
        steer[k] = s
        resid[k] = np.angle(np.exp(1j * (true_phase[k] - s)) + noise[k])
        if k:
            d = resid[k, b] - resid[k - 1, b]
            inc = steer[k, b] - steer[k - 1, b] + (d + np.pi) % (2 * np.pi) - np.pi
            nu_b = nu_b + gain * (inc / (2 * np.pi * step) - nu_b)
        nu = nu_b[0] + (nu_b[1] - nu_b[0]) * (freq_hz - f1) / (f2 - f1)
        s = s + 2 * np.pi * nu * step
    return steer, np.unwrap(resid, axis=0)


def sigma_phase(cn0_dbhz, step):
    """rms phase per block at a given C/N0."""
    return 1 / np.sqrt(2 * 10 ** (np.asarray(cn0_dbhz, float) / 10) * step)


# --------------------------------------------------------------------------
# The simulation


def simulate(cfg: LinkConfig = LinkConfig()):
    """Run the link. Returns ``(base, [A, B])`` as ``Received``."""
    rng = np.random.default_rng(cfg.seed)
    T = cfg.block_seconds
    grid = np.arange(0.0, cfg.duration_s + 30.0, T)
    temp, wet = weather(grid, cfg, rng)
    x = {k: clock_error(c, grid, temp, rng) for k, c in cfg.clocks.items()}

    f_w = np.array(cfg.wwv_hz)
    f_b = np.array(cfg.beacon_hz)
    freq = np.concatenate([f_w, f_b])
    wcols = np.arange(f_w.size)
    bcols = np.arange(f_w.size, freq.size)
    sigma = sigma_phase(np.concatenate([np.full(f_w.size, cfg.wwv_cn0), cfg.beacon_cn0]), T)
    sky_seed = rng.integers(2**32)

    def chain_on_grid(seed):
        r = np.random.default_rng(seed)
        ch = cfg.chain
        # Each chain gets its own thermal lag and its own share of the weather.
        tl = lag(temp, ch.lag_s * r.uniform(0.5, 1.5), T)
        wl = wet * r.uniform(0.5, 1.5)
        return lambda f, t: interp_cols(t, grid, ch.phase(f, tl, wl))

    tx = cfg.transmitter
    tx_temp = lag(temp, tx.lag_s, T)
    d_tx = (tx_temp[:, None] * np.array(tx.temp_coeff)
            + wet[:, None] * np.array(tx.wet_phase))

    def path(name):
        """Phase of the transmitted beacons along the path to station ``name``."""
        az = wet[:, None] * rng.normal(0, tx.azimuth_wet, f_b.size)
        delay = cfg.distance_m[name] / C + wet * rng.normal(0, cfg.soil_delay_s)
        return lambda t: interp_cols(t, grid, d_tx + az - 2 * np.pi * f_b * delay[:, None])

    def sky(t):
        return sky_phase(freq, t, np.random.default_rng(sky_seed))

    n_blocks = int((cfg.duration_s - 10.0) / T)
    a0 = chain_on_grid(rng.integers(2**32))

    # Base: MV89A, chain removed by its pilots, antenna a0 left.
    start0 = rng.uniform(0, T)
    t0 = block_times(x["base"], grid, n_blocks, T, start0)
    x0 = np.interp(t0, grid, x["base"])[:, None]
    p0 = sky(t0) - 2 * np.pi * freq * x0 + a0(freq, t0)
    p0[:, bcols] = (2 * np.pi * f_b * np.interp(t0, grid, x["tx"])[:, None]
                    + path("base")(t0) - 2 * np.pi * f_b * x0 + a0(f_b, t0))
    noise = sigma * (rng.standard_normal(p0.shape) + 1j * rng.standard_normal(p0.shape))
    p0 = np.unwrap(np.angle(np.exp(1j * p0) + noise), axis=0)
    cn0 = np.concatenate([np.full(f_w.size, cfg.wwv_cn0), cfg.beacon_cn0])
    base = Received("base", t0, p0, freq, wcols, bcols, start_s=start0, cn0_dbhz=cn0)

    stations = []
    for name in ("A", "B"):
        ck = chain_on_grid(rng.integers(2**32))
        clock = x["A"] if name == "A" else x["pluto"]
        start = 5.0 + rng.uniform(0, T)
        tk = block_times(clock, grid, n_blocks, T, start)
        xk = np.interp(tk, grid, clock)[:, None]
        if name == "A":
            rx = -2 * np.pi * freq * xk
        else:
            xu = np.interp(tk, grid, x["upconverter"])[:, None]
            rx = 2 * np.pi * cfg.upconverter_hz * xu - 2 * np.pi * (freq + cfg.upconverter_hz) * xk
        true = sky(tk) + rx + ck(freq, tk)
        true[:, bcols] += (2 * np.pi * f_b * np.interp(tk, grid, x["tx"])[:, None]
                           + path(name)(tk) - sky(tk)[:, bcols])
        steer, resid = track(true, sigma, freq, bcols, T, rng, cfg.acquisition_error_hz, cfg.steer_gain)
        w1, w2 = line_weights(f_b, f_w)
        a0_b = a0(f_b, tk)
        ideal = (sky(tk)[:, wcols] - 2 * np.pi * f_w * np.interp(tk, grid, x["base"])[:, None]
                 + w1 * a0_b[:, :1] + w2 * a0_b[:, 1:])
        stations.append(Received(name, tk, steer + resid, freq, wcols, bcols, ideal,
                                 steer=steer, start_s=start, cn0_dbhz=cn0))
    return base, stations


def interp_cols(t, grid, values):
    return np.stack([np.interp(t, grid, v) for v in values.T], axis=1)


# --------------------------------------------------------------------------
# Correction and evaluation


def line_weights(f_beacons, f):
    """Weights of the two beacons in the straight line evaluated at ``f``."""
    f1, f2 = f_beacons
    f = np.asarray(f, float)
    return (f2 - f) / (f2 - f1), (f - f1) / (f2 - f1)


def correct(station: Received, base: Received | None, beacons: str = "two"):
    """The plan's correction. Returns corrected WWV phase, (n, n_wwv).

    beacons: "two" fits the line through both beacons; "one" scales the
             first beacon by f / f_1 (the single-reference design).
    base:    the base's measurement to subtract per beacon (step 1), or None
             to skip that step.
    """
    y = station.phase[:, station.beacon_cols].copy()
    if base is not None:
        for j, c in enumerate(base.beacon_cols):
            y[:, j] -= np.interp(station.time_s, base.time_s, base.phase[:, c])
    f_b = station.freq_hz[station.beacon_cols]
    f_w = station.freq_hz[station.wwv_cols]
    if beacons == "two":
        w1, w2 = line_weights(f_b, f_w)
        line = w1 * y[:, :1] + w2 * y[:, 1:]
    elif beacons == "one":
        line = y[:, :1] * f_w / f_b[0]
    else:
        raise ValueError(beacons)
    return station.phase[:, station.wwv_cols] - line


def slope_hz(t, e, window):
    """Least-squares frequency of ``e`` over non-overlapping windows, (n_w, cols)."""
    n = (t.size // window) * window
    tt = t[:n].reshape(-1, window)
    ee = e[:n].reshape(-1, window, e.shape[1])
    tc = tt - tt.mean(axis=1, keepdims=True)
    b = np.einsum("wk,wkc->wc", tc, ee - ee.mean(axis=1, keepdims=True)) / (tc**2).sum(axis=1)[:, None]
    return b / (2 * np.pi)


@dataclass(frozen=True)
class Errors:
    """Error statistics per WWV band."""

    phase_rms: np.ndarray
    """rad, after removing the mean."""
    slow_phase_rms: np.ndarray
    """rad, of 300 s means: what is not block-to-block noise."""
    freq_rms_5s: np.ndarray
    """Hz, of 5-block least-squares frequency."""
    bias_hz: np.ndarray
    """Hz, least-squares frequency over the whole run."""


def errors(t, e, step):
    e = e - e.mean(axis=0)
    win = int(round(300 / step))
    n = (e.shape[0] // win) * win
    slow = e[:n].reshape(-1, win, e.shape[1]).mean(axis=1)
    return Errors(
        phase_rms=np.sqrt((e**2).mean(axis=0)),
        slow_phase_rms=np.sqrt((slow**2).mean(axis=0)),
        freq_rms_5s=np.sqrt((slope_hz(t, e, 5) ** 2).mean(axis=0)),
        bias_hz=slope_hz(t, e, t.size)[0],
    )


def evaluate(station: Received, base: Received, corrected, step):
    """Errors against the ideal, and of the difference with the base's WWV."""
    against_ideal = errors(station.time_s, corrected - station.ideal, step)
    base_w = np.stack([np.interp(station.time_s, base.time_s, base.phase[:, c])
                       for c in base.wwv_cols], axis=1)
    against_base = errors(station.time_s, corrected - base_w, step)
    return against_ideal, against_base


def theory_freq_rms(cn0_dbhz, step, n=5):
    """rms of an n-block slope from thermal noise alone."""
    s = sigma_phase(cn0_dbhz, step)
    return s / (2 * np.pi * step) * np.sqrt(12 / (n * (n**2 - 1)))
