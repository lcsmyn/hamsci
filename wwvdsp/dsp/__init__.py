"""Measurement building blocks that work on sample arrays.

Samples go into ``CoherentIntegrator``, which produces ``Phasors``. Every
later stage takes ``Phasors`` and returns ``Phasors`` with the same columns,
so stages can be chained in a ``Pipeline`` and switched on or off freely.
At an offsite station, ``SteeredReceiver`` runs the beacon channels
through ``CarrierTracker`` and steers the WWV integrators from them with
``ClockSteer``; ``SubtractReference`` and ``LineReference`` then apply the
reference-link correction. ``KalmanDoppler`` and ``PhaseSlope`` are
further stages that add each tone's Doppler to ``info`` (the first also
filters the phase). ``DopplerAnalyzer`` reads the result and gives
``DopplerSpectra``.
"""

from .burst import BurstTime, BurstTimer
from .carrier import CarrierTracker
from .code import CodeIntegrator, ReferenceCode
from .coherent import CoherentIntegrator, baseband_offset, integrate
from .doppler import DopplerAnalyzer, DopplerSpectra, block_response
from .frequency import PhaseSlope
from .kalman import KalmanDoppler
from .phasors import Phasors
from .pilot import PilotReference
from .receiver import SteeredReceiver
from .reference import ClockSteer, LineReference, SubtractReference
from .stage import Pipeline, Stage, run
from .tone import Tone, measure_tone

__all__ = [
    "BurstTime",
    "BurstTimer",
    "CarrierTracker",
    "ClockSteer",
    "CodeIntegrator",
    "CoherentIntegrator",
    "DopplerAnalyzer",
    "DopplerSpectra",
    "KalmanDoppler",
    "LineReference",
    "PhaseSlope",
    "Phasors",
    "PilotReference",
    "Pipeline",
    "ReferenceCode",
    "Stage",
    "SteeredReceiver",
    "SubtractReference",
    "Tone",
    "baseband_offset",
    "block_response",
    "integrate",
    "measure_tone",
    "run",
]
