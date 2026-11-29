"""Measurement building blocks that work on sample arrays.

Samples go into ``CoherentIntegrator``, which produces ``Phasors``. Every
later stage takes ``Phasors`` and returns ``Phasors`` with the same columns,
so stages can be chained in a ``Pipeline`` and switched on or off freely.
``DopplerAnalyzer`` reads the result and gives ``DopplerSpectra``.
"""

from .coherent import CoherentIntegrator, baseband_offset, integrate
from .doppler import DopplerAnalyzer, DopplerSpectra, block_response
from .phasors import Phasors
from .pilot import PilotReference
from .stage import Pipeline, Stage, run
from .tone import Tone, measure_tone

__all__ = [
    "CoherentIntegrator",
    "DopplerAnalyzer",
    "DopplerSpectra",
    "Phasors",
    "PilotReference",
    "Pipeline",
    "Stage",
    "Tone",
    "baseband_offset",
    "block_response",
    "integrate",
    "measure_tone",
    "run",
]
