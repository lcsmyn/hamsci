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

Bursts: with a ``BurstTimer`` per beacon, each block of a beacon's samples
goes to its timer first, turned down at the frequency its tracker is
following. Once a timer has found a burst it predicts the next, a period
ahead, and the receiver hands that window to the beacon's tracker to blank,
so from the second burst on the beacon blocks around a burst stay valid.
The burst times are collected for the time model (``pop_bursts``). The WWV
channels are not blanked: offsite the burst's sidebands are far below the
band noise (plan, issue 4).
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from .burst import BurstTime, BurstTimer
from .carrier import CarrierTracker
from .coherent import CoherentIntegrator
from .phasors import Phasors
from .reference import ClockSteer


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
             without one), on the same sample rate. Their windows are
             blanked in the matching tracker, which must have ``blank``.

    All channels must share the sample rate and block length (one board).
    ``process`` takes one array of samples per channel, all the same length.
    """

    def __init__(self, tones: Sequence[CoherentIntegrator], beacons: Sequence[CarrierTracker],
                 steer: ClockSteer | None = None, bursts: Sequence[BurstTimer | None] | None = None):
        self.tones = list(tones)
        self.beacons = list(beacons)
        if not self.tones or not self.beacons:
            raise ValueError("give at least one WWV and one beacon channel")
        channels = self.tones + self.beacons
        if len({(c.sample_rate, c.block_len, c.epoch_s) for c in channels}) != 1:
            raise ValueError("channels must share sample rate, block length and epoch")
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
        self.block_len = self.tones[0].block_len
        self._template = None
        self._pending = [np.empty(0, dtype=np.complex128) for _ in channels]
        self._bursts: list[list[BurstTime]] = [[] for _ in self.beacons]
        self._blanked: list[tuple[int, int] | None] = [None] * len(self.beacons)

    def reset(self) -> None:
        for c in self.tones + self.beacons:
            c.reset()
        for timer in self.timers:
            if timer is not None:
                timer.reset()
        self.steer.reset()
        self._pending = [np.empty(0, dtype=np.complex128) for _ in self._pending]
        self._blanked = [None] * len(self.beacons)

    def pop_bursts(self) -> list[list[BurstTime]]:
        """Burst times found since the last call, one list per beacon (on
        the shared sample counter); clears them."""
        out, self._bursts = self._bursts, [[] for _ in self.beacons]
        return out

    def _time_bursts(self, data: Sequence[np.ndarray], sl: slice) -> None:
        """Give one block of each beacon to its timer, and blank any newly
        predicted burst in the tracker."""
        for j, (timer, beacon, d) in enumerate(zip(self.timers, self.beacons, data)):
            if timer is None:
                continue
            self._bursts[j] += timer.process(d[sl], beacon.carrier_hz)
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
        if len({np.size(x) for x in samples}) != 1:
            raise ValueError("all channels must get the same number of samples")
        data = [np.concatenate([p, np.asarray(x, dtype=np.complex128)]) for p, x in zip(self._pending, samples)]
        n_blocks = data[0].size // self.block_len
        nt = len(self.tones)
        rows = []
        for b in range(n_blocks):
            sl = slice(b * self.block_len, (b + 1) * self.block_len)
            steered = self.steer.ready
            self._time_bursts(data[nt:], sl)
            tone_out = [t.process(d[sl]) for t, d in zip(self.tones, data[:nt])]
            beacon_out = [c.process(d[sl]) for c, d in zip(self.beacons, data[nt:])]
            beacons = Phasors.join_columns(beacon_out)
            self.steer.update(beacons)
            if self.steer.ready:
                for t in self.tones:
                    t.steer(self.steer.deviation_hz(t.center_hz + t.offsets_hz))
            if not steered:
                tone_out = [_invalid(p) for p in tone_out]
            rows.append(Phasors.join_columns(tone_out + [beacons]))
        self._pending = [d[n_blocks * self.block_len:] for d in data]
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
