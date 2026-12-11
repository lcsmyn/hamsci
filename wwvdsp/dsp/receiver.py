"""Sample-domain front end of an offsite station.

``SteeredReceiver`` runs the channels of one board block by block: the
beacon channels through ``CarrierTracker``, the WWV channels through
steerable ``CoherentIntegrator``\\ s, and ``ClockSteer`` in between, so that
each WWV block is integrated at the frequency the beacons predicted from
the blocks before it. Going block by block makes the result independent of
how the samples are chunked, which a separate pass over each channel could
not be: the steering of block ``i`` must depend only on blocks before ``i``.

The output joins the WWV columns and then the beacon columns, ready for
``SubtractReference`` and ``LineReference``. WWV blocks integrated before
the steering was ready are invalid.

Sample rates: the steering is one frequency per block, in hertz, so the
channels need not share a sample rate, only the clock, the block duration
and the instants the blocks cover. A recorder may keep the beacons wide and
the WWV channels narrow. What then needs care is where each channel's
blocks start. A block's phase is measured at its centre, half a sample
before the middle of its span, and a decimating filter delays its channel:
blocks cut from the first sample of every channel would be centred at
slightly different times, and the reference stages would compare a WWV
phase with a beacon phase taken at another instant. Given the time of each
channel's first sample, the receiver drops a few samples at the start of
each channel so that all the block centres coincide (``skip``).

Bursts: with a ``BurstTimer`` per beacon, each block of a beacon's samples
goes to its timer first, turned down at the frequency its tracker is
following. Once a timer has found a burst it predicts the next, a period
ahead, and the receiver hands that window to the beacon's tracker to blank,
so from the second burst on the beacon blocks around a burst stay valid.
The burst times are collected for the time model (``pop_bursts``). The WWV
channels are not blanked: offsite the burst's sidebands are far below the
band noise (plan, issue 4).

Times to leave out: ``skip_times`` blanks spans of time, given by hand, in
every beacon's tracker (seconds in which a log says the beacons' frequency
jumped, for example). A beacon block that loses most of its samples is
invalid and its tracker coasts, so neither the loop nor the steering sees
those samples. ``SkipTimes`` marks blocks in phasors that already exist;
this keeps the samples out before any are made.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Sequence

import numpy as np

_SEARCH = 4096   # starts tried when looking for coinciding block centres

from .burst import BurstTime, BurstTimer
from .carrier import CarrierTracker
from .coherent import CoherentIntegrator
from .phasors import Phasors
from .reference import ClockSteer


def block_starts(start_s: Sequence[float], sample_rates: Sequence[float], block_lens: Sequence[int],
                 atol_s: float = 1e-9) -> tuple[list[int], float]:
    """Samples to drop at the start of each channel so that the first block
    of every channel is centred at the same time.

    start_s:      time of each channel's first sample, on one timescale.
    sample_rates: samples per second of each channel.
    block_lens:   samples per block of each channel.

    Returns the samples to drop per channel and the largest time by which a
    block centre still misses the common one. Raises ``ValueError`` if that
    is more than ``atol_s``: with an even ratio between two rates the
    centres are half a sample of the faster channel apart whatever is
    dropped.
    """
    start = np.asarray(start_s, dtype=np.float64)
    rates = np.asarray(sample_rates, dtype=np.float64)
    lens = np.asarray(block_lens, dtype=np.float64)
    if not (start.shape == rates.shape == lens.shape) or start.ndim != 1 or start.size == 0:
        raise ValueError("give one start, rate and block length per channel")
    centre = start + 0.5 * (lens - 1) / rates          # of block 0, nothing dropped
    a = int(np.argmin(rates))                           # the coarsest grid decides
    first = max(0, int(np.floor((centre.max() - centre[a]) * rates[a])) - 1)
    best = None
    for drop in range(first, first + _SEARCH):
        common = centre[a] + drop / rates[a]
        skip = np.rint((common - centre) * rates).astype(int)
        if (skip < 0).any():
            continue
        miss = float(np.abs(centre + skip / rates - common).max())
        if best is None or miss < best[1] - 1e-13:
            best = (skip, miss)
        if miss < 1e-13:
            break
    if best is None or best[1] > atol_s:
        miss = "no start found" if best is None else f"they stay {best[1] * 1e6:.3f} us apart"
        raise ValueError(f"the channels' block centres cannot be made to coincide: {miss}")
    return [int(k) for k in best[0]], best[1]


class SteeredReceiver:
    """WWV integrators steered from the beacon trackers of the same board.

    tones:   steerable ``CoherentIntegrator``\\ s with ``center_hz``, one per
             WWV channel (each may hold several tones).
    beacons: ``CarrierTracker``\\ s with ``center_hz``, one per beacon channel
             (anything with the same ``process``, ``reset``, ``center_hz``,
             sample rate, block length and epoch will do; the retired
             ``CodeIntegrator`` still does).
    steer:   the ``ClockSteer`` to use (default settings if not given).
    bursts:  optional ``BurstTimer``\\ s, one per beacon (None for a beacon
             without one), at its beacon's sample rate. Their windows are
             blanked in the matching tracker, which must have ``blank``.
    tone_start_s, beacon_start_s:
             time of the first sample of each channel that ``process`` will
             be given, in seconds after the channels' ``epoch_s`` (for a
             recording: the channel's first-sample time from its metadata).
             Zero for all if not given.
    atol_s:  how far apart the channels' block centres may stay.

    All channels must come from one clock and share the block duration and
    the epoch; the sample rates may differ. The receiver drops ``tone_skip``
    and ``beacon_skip`` samples at the start of each channel so that the
    blocks of all channels are centred at the same times; it raises
    ``ValueError`` if no such start exists. ``time_s`` of the output is the
    block centres in seconds after ``epoch_s``. Burst times are positions
    in the beacon's samples as given to ``process``, dropped ones counted.

    ``process`` takes one array of samples per channel, each channel in
    proportion to its rate. Leftovers wait for the next call.

    ``skip_times`` blanks spans of time in the beacons' trackers.
    """

    def __init__(self, tones: Sequence[CoherentIntegrator], beacons: Sequence[CarrierTracker],
                 steer: ClockSteer | None = None, bursts: Sequence[BurstTimer | None] | None = None, *,
                 tone_start_s: Sequence[float] | None = None, beacon_start_s: Sequence[float] | None = None,
                 atol_s: float = 1e-9):
        self.tones = list(tones)
        self.beacons = list(beacons)
        if not self.tones or not self.beacons:
            raise ValueError("give at least one WWV and one beacon channel")
        channels = self.tones + self.beacons
        if len({(c.block_seconds, c.epoch_s) for c in channels}) != 1:
            raise ValueError("channels must share block duration and epoch")
        starts = ([0.0] * len(self.tones) if tone_start_s is None else list(tone_start_s)) \
            + ([0.0] * len(self.beacons) if beacon_start_s is None else list(beacon_start_s))
        if len(starts) != len(channels):
            raise ValueError("give one start time per channel")
        self.block_lens = [c.block_len for c in channels]
        self._starts = [float(s) for s in starts]
        self._skip_spans: list[tuple[float, float]] = []
        self.skip, self.centre_miss_s = block_starts(starts, [c.sample_rate for c in channels], self.block_lens,
                                                     atol_s)
        # Output times are the first WWV channel's, moved to the shared origin.
        self._shift_s = starts[0] + self.skip[0] / self.tones[0].sample_rate
        if any(not t.steerable for t in self.tones):
            raise ValueError("the WWV integrators must be steerable")
        if any(c.center_hz is None for c in channels):
            raise ValueError("every channel needs center_hz")
        self.timers = [None] * len(self.beacons) if bursts is None else list(bursts)
        if len(self.timers) != len(self.beacons):
            raise ValueError("give one burst timer (or None) per beacon")
        for timer, beacon in zip(self.timers, self.beacons):
            if timer is None:
                continue
            if timer.sample_rate != beacon.sample_rate:
                raise ValueError("a burst timer must share its beacon's sample rate")
            if not hasattr(beacon, "blank"):
                raise ValueError("a beacon with a burst timer needs a tracker that can blank")
        self.steer = ClockSteer() if steer is None else steer
        self._template = None
        self._pending = [np.empty(0, dtype=np.complex128) for _ in channels]
        self._to_skip = list(self.skip)
        self._bursts: list[list[BurstTime]] = [[] for _ in self.beacons]
        self._blanked: list[tuple[int, int] | None] = [None] * len(self.beacons)

    @property
    def tone_skip(self) -> list[int]:
        """Samples dropped at the start of each WWV channel."""
        return self.skip[:len(self.tones)]

    @property
    def beacon_skip(self) -> list[int]:
        """Samples dropped at the start of each beacon channel."""
        return self.skip[len(self.tones):]

    def reset(self) -> None:
        for c in self.tones + self.beacons:
            c.reset()
        for timer in self.timers:
            if timer is not None:
                timer.reset()
        self.steer.reset()
        self._pending = [np.empty(0, dtype=np.complex128) for _ in self._pending]
        self._to_skip = list(self.skip)
        self._blanked = [None] * len(self.beacons)
        # The trackers forgot their windows; the spans are times, which mean
        # the same samples again once the count restarts.
        self._blank_spans(self._skip_spans)

    def skip_times(self, spans: Sequence[Sequence[float]], margin_s: float = 0.0) -> None:
        """Leave spans of time out of every beacon: their samples are set to
        zero in the trackers before integration (``CarrierTracker.blank``).

        spans:    ``(start, stop)`` pairs in seconds on the shared timescale,
                  as ``Phasors.abs_time_s`` of the output (``epoch_s`` plus
                  the time since the channels' start), ``stop`` exclusive.
        margin_s: each span is widened by this much at both ends.

        A beacon block left with less than its tracker's ``min_kept`` of
        samples is invalid and the tracker coasts through it; ``ClockSteer``
        then holds its last frequency, and ``LineReference`` makes the WWV
        blocks invalid there. A block that keeps more stays valid, measured
        from the samples kept (``info["kept"]`` is below 1), so widen the
        spans if their times are not exact. The WWV channels' samples are
        not touched.

        Call it before giving the samples concerned to ``process``: a span
        in blocks already returned has no effect. The spans are kept through
        ``reset`` and ``flush``.
        """
        s = np.asarray(spans, dtype=np.float64).reshape(-1, 2) if np.size(spans) else np.zeros((0, 2))
        if not np.isfinite(s).all() or (s[:, 1] <= s[:, 0]).any():
            raise ValueError("every span needs finite times with stop after start")
        if not margin_s >= 0:
            raise ValueError("margin_s must not be negative")
        if any(not hasattr(b, "blank") for b in self.beacons):
            raise ValueError("skipping times needs trackers that can blank")
        new = [(float(a) - margin_s, float(b) + margin_s) for a, b in s]
        self._skip_spans += new
        self._blank_spans(new)

    def _blank_spans(self, spans: Sequence[tuple[float, float]]) -> None:
        """Blank spans of shared time in each beacon's tracker."""
        nt = len(self.tones)
        for j, beacon in enumerate(self.beacons):
            # A tracker counts the samples it is given: number k is centred
            # (skip + k) samples after its channel's first sample.
            origin = beacon.epoch_s + self._starts[nt + j]
            for a, b in spans:
                lo, hi = (int(np.ceil((t - origin) * beacon.sample_rate - self.skip[nt + j] - 1e-6))
                          for t in (a, b))
                if hi > max(lo, 0):
                    beacon.blank(max(lo, 0), hi)

    def pop_bursts(self) -> list[list[BurstTime]]:
        """Burst times found since the last call, one list per beacon;
        clears them. ``ref_sample`` is the position in that beacon's samples
        as given to ``process`` since the start or the last ``flush`` (the
        samples dropped at the start are counted), so it is the position in
        a recording that was given from its first sample."""
        out, self._bursts = self._bursts, [[] for _ in self.beacons]
        return out

    def _time_bursts(self, blocks: Sequence[np.ndarray]) -> None:
        """Give one block of each beacon to its timer, and blank any newly
        predicted burst in the tracker."""
        for j, (timer, beacon, d) in enumerate(zip(self.timers, self.beacons, blocks)):
            if timer is None:
                continue
            # The timer counts from the first sample it is given, which is
            # after the samples dropped at the start of this beacon.
            skip = self.skip[len(self.tones) + j]
            self._bursts[j] += [replace(b, ref_sample=b.ref_sample + skip)
                                for b in timer.process(d, beacon.carrier_hz)]
            window = timer.next_window()
            if window is not None and window != self._blanked[j]:
                beacon.blank(*window)
                self._blanked[j] = window

    def flush(self) -> Phasors:
        """End of a run: drop partial blocks and restart time at zero."""
        if self._template is None:
            raise RuntimeError("flush called before any samples were processed")
        out = self._template
        self.reset()
        return out

    def process(self, tone_samples: Sequence[np.ndarray], beacon_samples: Sequence[np.ndarray]) -> Phasors:
        """Add consecutive samples of every channel; return completed blocks."""
        samples = list(tone_samples) + list(beacon_samples)
        if len(samples) != len(self._pending):
            raise ValueError("give samples for every channel")
        to_skip = list(self._to_skip)
        data = []
        for i, (p, x) in enumerate(zip(self._pending, samples)):
            x = np.asarray(x, dtype=np.complex128)
            if x.ndim != 1:
                raise ValueError("expected a one-dimensional array of samples per channel")
            drop = min(to_skip[i], x.size)
            to_skip[i] -= drop
            data.append(np.concatenate([p, x[drop:]]))
        n_blocks = min(d.size // n for d, n in zip(data, self.block_lens))
        if any(d.size - n_blocks * n >= 2 * n for d, n in zip(data, self.block_lens)):
            raise ValueError("the channels are not fed in step: one is two blocks ahead of another")
        self._to_skip = to_skip
        nt = len(self.tones)
        rows = []
        for b in range(n_blocks):
            block = [d[b * n:(b + 1) * n] for d, n in zip(data, self.block_lens)]
            steered = self.steer.ready
            self._time_bursts(block[nt:])
            tone_out = [t.process(x) for t, x in zip(self.tones, block[:nt])]
            beacon_out = [c.process(x) for c, x in zip(self.beacons, block[nt:])]
            # One time for the block in every channel: their centres coincide.
            time_s = tone_out[0].time_s + self._shift_s
            tone_out = [p.replace(time_s=time_s) for p in tone_out]
            beacons = Phasors.join_columns([p.replace(time_s=time_s) for p in beacon_out])
            self.steer.update(beacons)
            if self.steer.ready:
                for t in self.tones:
                    t.steer(self.steer.deviation_hz(t.center_hz + t.offsets_hz))
            if not steered:
                tone_out = [_invalid(p) for p in tone_out]
            rows.append(Phasors.join_columns(tone_out + [beacons]))
        self._pending = [d[n_blocks * n:] for d, n in zip(data, self.block_lens)]
        if self._template is None:
            if not rows:
                return self._empty()
            self._template = rows[0].blocks(slice(0, 0))
        return Phasors.concatenate([self._template] + rows) if rows else self._template

    def _empty(self) -> Phasors:
        tone_out = [t.process(np.empty(0, dtype=np.complex128)) for t in self.tones]
        beacon_out = [c.process(np.empty(0, dtype=np.complex128)) for c in self.beacons]
        return Phasors.join_columns(tone_out + beacon_out)


def _invalid(ph: Phasors) -> Phasors:
    return ph.replace(phasor=np.full(ph.phasor.shape, np.nan + 0j), valid=np.zeros(ph.phasor.shape, bool))
