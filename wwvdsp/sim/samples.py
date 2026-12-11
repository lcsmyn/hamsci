"""Complex baseband samples of one receiver channel, for testing the
sample-domain stages (code tracking, steering) against known truth.

The receiver's sample clock reads ``tau = n / sample_rate``; true time is
``t = tau - beta(tau)``, so ``beta`` is the receiver's time error (a crystal
1 ppm fast has ``beta = 1e-6 * tau``). The channel is centred at
``center_hz`` on the receiver's clock, as a digital down-converter is. A
component at RF ``f`` therefore appears at ``f - center_hz`` with phase
``-2 pi f beta``, which is the clock term the reference link removes. A
phase ``alpha(tau)`` common to the whole channel models an upconverter's LO.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

import numpy as np

from ..dsp.code import ReferenceCode


@dataclass(frozen=True)
class Component:
    """One signal arriving at the antenna."""

    amplitude: float
    rf_hz: float
    phase: Callable[[np.ndarray], np.ndarray] | float = 0.0
    """Extra phase, radians, as a function of true time (or a constant):
    propagation, Doppler, a transmitter's drift."""
    code: ReferenceCode | None = None
    """Spreading code, or None for a plain carrier."""
    delay_s: float = 0.0
    """Delay of the code and the envelope: the chip phase is
    ``chip_rate * (t - delay_s)``, the envelope is taken at ``t - delay_s``."""
    envelope: Callable[[np.ndarray], np.ndarray] | None = None
    """Real amplitude factor as a function of transmit time: keying (0 or 1),
    a BPSK burst (+1 or -1), or both multiplied; see ``burst_envelope`` and
    ``keying_envelope``."""


def channel_samples(
    sample_rate: float,
    n: int,
    center_hz: float,
    components: Sequence[Component],
    *,
    beta: Callable[[np.ndarray], np.ndarray] | None = None,
    alpha: Callable[[np.ndarray], np.ndarray] | None = None,
    noise_density: float = 0.0,
    rng: np.random.Generator | None = None,
    start: int = 0,
) -> np.ndarray:
    """Samples ``start .. start + n`` of the channel.

    ``noise_density`` is complex white noise power per Hz, so a component's
    C/N0 is ``amplitude**2 / noise_density``.
    """
    tau = (start + np.arange(n)) / sample_rate
    b = np.zeros(n) if beta is None else np.asarray(beta(tau), dtype=np.float64)
    t = tau - b
    x = np.zeros(n, dtype=np.complex128)
    for c in components:
        cycles = ((c.rf_hz - center_hz) * tau) % 1.0 - c.rf_hz * b
        extra = c.phase(t) if callable(c.phase) else c.phase
        z = c.amplitude * np.exp(1j * (2 * np.pi * cycles + extra))
        if c.code is not None:
            z = z * c.code.sample(c.code.chip_rate * (t - c.delay_s))
        if c.envelope is not None:
            z = z * c.envelope(t - c.delay_s)
        x += z
    if alpha is not None:
        x *= np.exp(1j * np.asarray(alpha(tau)))
    if noise_density > 0:
        rng = np.random.default_rng() if rng is None else rng
        s = np.sqrt(noise_density * sample_rate / 2)
        x += s * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return x


def burst_envelope(chips: np.ndarray, chip_rate: float, first_s: float, period_s: float = 60.0):
    """Envelope of a carrier BPSK-modulated by ``chips`` (+1 / -1,
    rectangular) starting at ``first_s`` and every ``period_s`` after; +1
    outside the bursts."""
    chips = np.asarray(chips, dtype=np.float64)

    def env(t):
        u = np.mod(np.asarray(t, dtype=np.float64) - first_s, period_s)
        k = np.floor(u * chip_rate).astype(np.int64)
        inside = k < chips.size
        return np.where(inside, chips[np.minimum(k, chips.size - 1)], 1.0)

    return env


def pilot_pair(amplitude: float, reference_hz: float, *, offset_hz: float = 10e6 / 2048, origin_s: float = 0.0,
               chain_delay_s: float = 0.0, phase: float = 0.0) -> list[Component]:
    """The two pilots of one band: a tone of ``offset_hz``, at zero phase
    at true time ``origin_s``, mixed with the band's reference at
    ``reference_hz`` (phase ``phase``), then delayed by ``chain_delay_s``
    in the receive chain. Lower sideband first; each has amplitude
    ``amplitude``.

    The mixer's output is ``cos(2 pi offset (t - origin)) exp(j (2 pi ref t
    + phase))``: sidebands at ``ref -+ offset`` with phases ``phase +- 2 pi
    offset origin``. The chain delay turns a tone at ``f`` by ``-2 pi f
    chain_delay_s``."""
    out = []
    for side in (-1, 1):
        f = reference_hz + side * offset_hz
        out.append(Component(amplitude, f, phase - side * 2 * np.pi * offset_hz * origin_s
                             - 2 * np.pi * f * chain_delay_s))
    return out


def tick_envelope(first_s: float, *, tone_hz: float = 1000.0, tick_s: float = 0.005, period_s: float = 1.0,
                  depth: float = 1.0, polarity: int = 1, first_second: int = 1,
                  absent: Sequence[int] = (29, 59), marker_s: float | None = 0.8):
    """Envelope of a carrier amplitude-modulated by WWV's second ticks:
    ``1 + depth * sin(2 pi tone_hz u)`` for the first ``tick_s`` of every
    second, ``u`` counted from the tick's start, and 1 elsewhere.

    first_s:      transmit time of one tick's start.
    polarity:     +1 if the tick starts by raising the carrier, -1 if by
                  lowering it.
    first_second: second of the minute of the tick at ``first_s``.
    absent:       seconds of the minute with no tick.
    marker_s:     length of the tone that replaces the tick at second 0
                  (the minute marker); None for an ordinary tick there.

    Sampled as it is, not band-limited: the tick starts and ends at a zero
    crossing, so its spectrum falls as 1/f^2 and little aliases.
    """
    absent = np.asarray(sorted(absent), dtype=np.int64)

    def env(t):
        t = np.asarray(t, dtype=np.float64)
        k = np.floor((t - first_s) / period_s)
        u = t - first_s - k * period_s
        second = np.mod(k.astype(np.int64) + first_second, 60)
        length = np.full(t.shape, tick_s)
        if marker_s is not None:
            length = np.where(second == 0, marker_s, length)
        on = (u < length) & ~np.isin(second, absent)
        return 1.0 + np.where(on, depth * polarity * np.sin(2 * np.pi * tone_hz * u), 0.0)

    return env


def keying_envelope(on_off: Sequence[tuple[float, float]], rise_s: float = 0.005):
    """Envelope of a keyed carrier: 1 inside the (start, stop) key-down
    intervals, 0 elsewhere, with raised-cosine edges of ``rise_s``. Outside
    the span of the intervals the carrier is on."""
    on_off = [(float(a), float(b)) for a, b in on_off]
    lo, hi = min(a for a, _ in on_off), max(b for _, b in on_off)

    def edge(x):
        return 0.5 - 0.5 * np.cos(np.pi * np.clip(x / rise_s, 0.0, 1.0))

    def env(t):
        t = np.asarray(t, dtype=np.float64)
        e = np.zeros_like(t)
        for a, b in on_off:
            e = np.maximum(e, np.minimum(edge(t - a), edge(b - t)))
        return np.where((t < lo) | (t > hi), 1.0, e)

    return env


def bandlimited_burst_envelope(chips: np.ndarray, chip_rate: float, first_s: float, bandwidth_hz: float,
                               period_s: float = 60.0, span_s: float = 0.02):
    """As ``burst_envelope``, but band-limited to +-``bandwidth_hz / 2`` (an
    ideal low-pass), built in the time domain from sine integrals: each
    change of chip value is a band-limited step. It is for simulating a
    channel at a high sample rate before a real decimating filter, so that
    tests of the burst timer do not reuse the timer's own frequency-domain
    construction. Exact except that each burst's steps are cut off
    ``span_s`` outside it (an error of about 1 / (pi^2 bandwidth span_s))."""
    from scipy.special import sici

    chips = np.asarray(chips, dtype=np.float64)
    tc = 1.0 / chip_rate
    values = np.concatenate([[1.0], chips, [1.0]])
    steps = np.diff(values)                       # change at the start of chip k
    edges = np.flatnonzero(steps) 
    times, sizes = edges * tc, steps[edges]
    dur = chips.size * tc

    def env(t):
        t = np.asarray(t, dtype=np.float64)
        u = np.mod(t - first_s + span_s, period_s) - span_s
        out = np.ones_like(t)
        near = (u > -span_s) & (u < dur + span_s)
        if near.any():
            un = u[near]
            acc = np.ones_like(un)
            for t0, s in zip(times, sizes):
                acc += s * (0.5 + sici(np.pi * bandwidth_hz * (un - t0))[0] / np.pi)
            out[near] = acc
        return out

    return env
