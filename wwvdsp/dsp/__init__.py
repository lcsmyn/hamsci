"""Measurement building blocks that work on sample arrays.

Samples go into ``CoherentIntegrator``, which produces ``Phasors``. Every
later stage takes ``Phasors`` and returns ``Phasors`` with the same columns,
so stages can be chained in a ``Pipeline`` and switched on or off freely.
``DopplerAnalyzer`` and ``PhaseSlope`` read the result and give
``DopplerSpectra`` and ``FrequencyEstimates``.
"""

from .coherent import CoherentIntegrator, baseband_offset, integrate
from .doppler import DopplerAnalyzer, DopplerSpectra, block_response
from .frequency import FrequencyEstimates, PhaseSlope
from .phasors import Phasors
from .pilot import PilotReference
from .stage import Pipeline, Stage, run
from .tone import Tone, measure_tone

__all__ = [
    "CoherentIntegrator",
    "DopplerAnalyzer",
    "DopplerSpectra",
    "FrequencyEstimates",
    "PhaseSlope",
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
