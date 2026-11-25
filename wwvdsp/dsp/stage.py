"""The interface shared by processing stages, and a pipeline to chain them.

A stage takes ``Phasors`` and returns ``Phasors`` with the same columns:

    process(ph)  add consecutive blocks; return the blocks that are ready.
                 A stage that needs future blocks (a smoother) holds some back.
    flush()      end of a run: return the blocks still held back.
    reset()      forget everything held back.

Example, with the stages chosen at run time:

    integ = CoherentIntegrator(fs, offsets, block_seconds=1.024)
    stages = []
    if use_pilots:
        stages.append(PilotReference(pilot_columns=[1, 2]))
    pipe = Pipeline(stages)
    for chunk in source:
        handle(pipe.process(integ.process(chunk)))
    handle(pipe.flush())
"""

from __future__ import annotations

from typing import Protocol, Sequence, runtime_checkable

from .phasors import Phasors


@runtime_checkable
class Stage(Protocol):
    def process(self, ph: Phasors) -> Phasors: ...
    def flush(self) -> Phasors: ...
    def reset(self) -> None: ...


class Pipeline:
    """Stages applied in order. A pipeline is itself a stage; with no stages
    it passes phasors through unchanged."""

    def __init__(self, stages: Sequence[Stage] = ()):
        self.stages = list(stages)
        self._template: Phasors | None = None

    def process(self, ph: Phasors) -> Phasors:
        self._template = ph.blocks(slice(0, 0))
        for stage in self.stages:
            ph = stage.process(ph)
        return ph

    def flush(self) -> Phasors:
        """Flush each stage in turn, passing what it releases through the rest."""
        if self._template is None:
            raise RuntimeError("flush called before any phasors were processed")
        out = self._template
        for stage in self.stages:
            out = Phasors.concatenate([stage.process(out), stage.flush()])
        return out

    def reset(self) -> None:
        for stage in self.stages:
            stage.reset()


def run(stage: Stage, ph: Phasors) -> Phasors:
    """Apply a stage (or pipeline) to a whole run at once."""
    return Phasors.concatenate([stage.process(ph), stage.flush()])
