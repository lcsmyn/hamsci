"""Marking blocks unusable by hand.

``SkipTimes`` is a stage that makes blocks invalid in spans of time given
from outside the data: seconds in which a log says a beacon's frequency
jumped, for example. Later stages already leave invalid blocks out, so
nothing else has to know about the spans: ``LineReference`` makes a WWV
block invalid where a beacon is, ``SubtractReference`` does not interpolate
across a long gap, and the Doppler stages fit only the blocks left.

The spans are on the phasors' shared timescale, ``Phasors.abs_time_s``
(``epoch_s + time_s``). They mean UTC only if ``epoch_s`` was set to the UTC
time of the first sample when the phasors were made; it is zero unless
given.

Marking a block does not mend the phase across it. A beacon that jumped can
come back a whole number of cycles from where the unwrapping expects it
(``reference.py``: cycle-slip detection is not handled yet).
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from .phasors import Phasors

SKIPPED = "skipped"
"""``info`` entry, True where a ``SkipTimes`` marked the block. (n_blocks, n_tones)."""


class SkipTimes:
    """Stage: make blocks invalid in given spans of time.

    spans:    ``(start, stop)`` pairs in seconds on the phasors' shared
              timescale (``abs_time_s``), ``stop`` exclusive. They may
              overlap and come in any order.
    columns:  columns to mark; default all.
    margin_s: each span is widened by this much at both ends, for a clock
              that is not exact or a jump that takes time to settle.

    A block covers ``block_seconds`` centred on its time. It is marked if
    any part of that lies inside a span: a block that only touches a span's
    edge is kept.

    Output: marked blocks have ``valid`` False and a NaN phasor in the
    chosen columns; everything else passes through. ``info`` gains
    ``skipped`` (per block and tone, True where this stage marked the
    block, whether or not it was valid before).
    """

    def __init__(self, spans: Sequence[Sequence[float]], columns: Sequence[int] | None = None,
                 margin_s: float = 0.0):
        s = np.asarray(spans, dtype=np.float64).reshape(-1, 2) if np.size(spans) else np.zeros((0, 2))
        if not np.isfinite(s).all() or (s[:, 1] <= s[:, 0]).any():
            raise ValueError("every span needs finite times with stop after start")
        if not margin_s >= 0:
            raise ValueError("margin_s must not be negative")
        self.columns = None if columns is None else [int(c) for c in columns]
        self.margin_s = float(margin_s)
        # Widened, sorted, and joined where they overlap, so that the spans
        # are disjoint and a block needs comparing with one of them only.
        s = s[np.argsort(s[:, 0])] + np.array([-self.margin_s, self.margin_s])
        merged: list[list[float]] = []
        for a, b in s:
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        self.spans = np.array(merged).reshape(-1, 2)
        self._template: Phasors | None = None

    @classmethod
    def seconds(cls, seconds: Sequence[float], columns: Sequence[int] | None = None,
                margin_s: float = 0.0) -> "SkipTimes":
        """Skip whole seconds, each named by the time it began at."""
        start = np.asarray(seconds, dtype=np.float64).ravel()
        return cls(np.stack([start, start + 1.0], axis=1), columns, margin_s)

    def reset(self) -> None:
        """Nothing is held back, so there is nothing to forget."""

    def flush(self) -> Phasors:
        if self._template is None:
            raise RuntimeError("flush called before any phasors were processed")
        return self._template

    def hit(self, ph: Phasors) -> np.ndarray:
        """True for each block of ``ph`` that lies partly inside a span. (n_blocks,)"""
        if not self.spans.size:
            return np.zeros(ph.n_blocks, dtype=bool)
        lo = ph.abs_time_s - 0.5 * ph.block_seconds
        hi = ph.abs_time_s + 0.5 * ph.block_seconds
        # The first span that ends after the block begins is the only one
        # that can reach into it.
        i = np.searchsorted(self.spans[:, 1], lo, side="right")
        start = np.append(self.spans[:, 0], np.inf)[i]
        return start < hi

    def process(self, ph: Phasors) -> Phasors:
        cols = list(range(ph.n_tones)) if self.columns is None else self.columns
        if any(not 0 <= c < ph.n_tones for c in cols):
            raise ValueError("column out of range")
        skipped = np.zeros(ph.phasor.shape, dtype=bool)
        skipped[:, cols] = self.hit(ph)[:, None]
        phasor = np.where(skipped, np.nan + 0j, ph.phasor)
        info = dict(ph.info)
        info[SKIPPED] = skipped | info[SKIPPED] if SKIPPED in info else skipped
        out = ph.replace(phasor=phasor, valid=ph.valid & ~skipped, info=info)
        self._template = out.blocks(slice(0, 0))
        return out
