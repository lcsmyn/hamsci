"""The data type that every processing stage takes and returns.

``CoherentIntegrator`` turns samples into ``Phasors``; every later stage
(pilot referencing, and the ones to come) takes ``Phasors`` and returns
``Phasors`` with the same tones in the same columns. A stage may change the
phasors, mark blocks invalid, and add its own diagnostics to ``info``, so
stages can be switched on and off without changing the code after them.

Tone steering: an integrator may follow a drifting tone by integrating at a
moving frequency. The phasor then holds only the residual phase, and the
steering's own accumulated phase at each block centre is carried in
``info[STEER_PHASE]`` (radians, per tone, absent meaning zero). The tone's
full phase is the sum, unwrapped from block to block.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np

STEER_PHASE = "steer_phase"
"""``info`` entry with each tone's accumulated steering phase, (n_blocks, n_tones)."""


@dataclass(frozen=True)
class Phasors:
    """Complex amplitude of ``n_tones`` tones over ``n_blocks`` blocks."""

    time_s: np.ndarray
    """Block centre times, seconds from the first sample. Shape (n_blocks,)."""
    phasor: np.ndarray
    """Complex amplitude of each tone. Shape (n_blocks, n_tones)."""
    noise_density: np.ndarray
    """Noise power per Hz next to each tone, input units squared. Same shape."""
    variance_factor: float
    """Phasor noise variance divided by noise density (1/T for no window)."""
    offsets_hz: np.ndarray
    """Frequency of each tone in the stream, Hz. Shape (n_tones,)."""
    block_seconds: float
    """Spacing of the blocks."""
    valid: np.ndarray = None
    """False where a stage could not produce a value; the phasor there is NaN.
    Same shape as ``phasor``; all True if not given."""
    info: dict = field(default_factory=dict)
    """Diagnostics added by stages, name -> array whose first axis is blocks."""
    center_hz: np.ndarray = None
    """RF frequency, referred to the antenna, at which each tone's channel is
    centred, so that a tone's RF frequency is ``center_hz + offsets_hz``.
    Shape (n_tones,); None if unknown. Needed when tones from different
    channels are compared by frequency."""
    epoch_s: float = 0.0
    """Time of the first sample on a timescale shared between stations, so
    that blocks of different receivers can be matched: ``epoch_s + time_s``."""

    def __post_init__(self):
        if self.valid is None:
            object.__setattr__(self, "valid", np.ones(self.phasor.shape, dtype=bool))

    @classmethod
    def empty(cls, offsets_hz: Sequence[float], block_seconds: float, variance_factor: float) -> "Phasors":
        offsets = np.atleast_1d(np.asarray(offsets_hz, dtype=np.float64))
        n = offsets.size
        return cls(np.zeros(0), np.zeros((0, n), dtype=np.complex128), np.zeros((0, n)),
                   variance_factor, offsets, block_seconds)

    @property
    def rf_hz(self) -> np.ndarray:
        """RF frequency of each tone; requires ``center_hz``."""
        if self.center_hz is None:
            raise ValueError("center_hz is not set, so RF frequencies are unknown")
        return np.asarray(self.center_hz, float) + self.offsets_hz

    @property
    def abs_time_s(self) -> np.ndarray:
        """Block centres on the shared timescale."""
        return self.epoch_s + self.time_s

    @property
    def steer_phase(self) -> np.ndarray:
        """Accumulated steering phase per block and tone; zeros if none."""
        s = self.info.get(STEER_PHASE)
        return np.zeros(self.phasor.shape) if s is None else s

    @property
    def n_blocks(self) -> int:
        return self.time_s.size

    @property
    def n_tones(self) -> int:
        return self.offsets_hz.size

    @property
    def amplitude(self) -> np.ndarray:
        return np.abs(self.phasor)

    @property
    def phase(self) -> np.ndarray:
        """Phase in radians, wrapped to (-pi, pi]."""
        return np.angle(self.phasor)

    @property
    def cn0_dbhz(self) -> np.ndarray:
        """Carrier-to-noise-density ratio in dB-Hz."""
        with np.errstate(divide="ignore", invalid="ignore"):
            return 10 * np.log10(self.amplitude**2 / self.noise_density)

    @property
    def sigma_phase(self) -> np.ndarray:
        """Expected rms phase error of each phasor, radians (high-SNR formula)."""
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.sqrt(self.noise_density * self.variance_factor / 2) / self.amplitude

    def replace(self, **changes) -> "Phasors":
        """A copy with some fields changed."""
        return dataclasses.replace(self, **changes)

    def blocks(self, index) -> "Phasors":
        """Select blocks (a slice or index array), keeping everything else."""
        return self.replace(
            time_s=self.time_s[index],
            phasor=self.phasor[index],
            noise_density=self.noise_density[index],
            valid=self.valid[index],
            info={k: v[index] for k, v in self.info.items()},
        )

    @staticmethod
    def concatenate(parts: Sequence["Phasors"]) -> "Phasors":
        """Join consecutive pieces of one run.

        A piece with no blocks may lack ``info`` entries the others have.
        """
        parts = list(parts)
        if not parts:
            raise ValueError("nothing to concatenate")
        first = parts[0]
        if any(p.n_tones != first.n_tones or p.block_seconds != first.block_seconds for p in parts):
            raise ValueError("pieces measure different tones or block lengths")
        keys = {k for p in parts for k in p.info}
        info = {}
        for k in keys:
            have = [p.info[k] for p in parts if k in p.info]
            if any(k not in p.info and p.n_blocks for p in parts):
                raise ValueError(f"info entry {k!r} missing from some pieces")
            info[k] = np.concatenate(have)
        return first.replace(
            time_s=np.concatenate([p.time_s for p in parts]),
            phasor=np.concatenate([p.phasor for p in parts]),
            noise_density=np.concatenate([p.noise_density for p in parts]),
            valid=np.concatenate([p.valid for p in parts]),
            variance_factor=next((p.variance_factor for p in parts if p.n_blocks), first.variance_factor),
            info=info,
        )

    @staticmethod
    def join_columns(parts: Sequence["Phasors"], atol_s: float = 1e-9) -> "Phasors":
        """Put the tones of several streams side by side.

        The streams must come from one sample clock (the channels of one
        board), so that their blocks coincide; their sample rates may
        differ. Per-tone ``info`` entries
        (shape (n_blocks, n_tones, ...)) are joined; one missing from some
        parts is filled with NaN there, except ``STEER_PHASE``, which is
        filled with zeros. Other entries may appear in only one part.
        """
        parts = list(parts)
        if not parts:
            raise ValueError("nothing to join")
        first = parts[0]
        for p in parts[1:]:
            if (p.n_blocks != first.n_blocks or p.block_seconds != first.block_seconds
                    or not np.isclose(p.variance_factor, first.variance_factor, rtol=1e-9, atol=0)
                    or p.epoch_s != first.epoch_s
                    or not np.allclose(p.time_s, first.time_s, rtol=0, atol=atol_s)):
                raise ValueError("streams do not share blocks; join channels of one board only")
        if any((p.center_hz is None) != (first.center_hz is None) for p in parts):
            raise ValueError("center_hz given for some streams but not others")

        def per_tone(p, v):
            return v.ndim >= 2 and v.shape[0] == p.n_blocks and v.shape[1] == p.n_tones

        info = {}
        for k in {k for p in parts for k in p.info}:
            have = [p for p in parts if k in p.info]
            if all(per_tone(p, p.info[k]) for p in have):
                tail = have[0].info[k].shape[2:]
                cols = []
                for p in parts:
                    if k in p.info:
                        cols.append(p.info[k])
                    else:
                        fill = 0.0 if k == STEER_PHASE else np.nan
                        cols.append(np.full((p.n_blocks, p.n_tones) + tail, fill))
                info[k] = np.concatenate(cols, axis=1)
            elif len(have) == 1:
                info[k] = have[0].info[k]
            else:
                raise ValueError(f"info entry {k!r} is in several streams and is not per tone")
        return first.replace(
            phasor=np.concatenate([p.phasor for p in parts], axis=1),
            noise_density=np.concatenate([p.noise_density for p in parts], axis=1),
            valid=np.concatenate([p.valid for p in parts], axis=1),
            offsets_hz=np.concatenate([p.offsets_hz for p in parts]),
            center_hz=None if first.center_hz is None
            else np.concatenate([np.broadcast_to(np.asarray(p.center_hz, float), (p.n_tones,))
                                 for p in parts]),
            info=info,
        )
