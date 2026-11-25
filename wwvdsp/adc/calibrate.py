"""ADC reference voltage from a tone of known amplitude."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..dsp.tone import measure_tone
from .scaling import AdcScale


@dataclass(frozen=True)
class VrefResult:
    vref: float
    """Reference voltage implied by the measurement."""
    counts_peak: float
    """Tone amplitude in counts, after correcting for ``chain_gain``."""
    fraction_of_full_scale: float
    freq_hz: float
    """Frequency at which the tone was found."""
    max_abs_count: float
    """Largest sample magnitude; near full scale means the input clipped."""


def estimate_vref(
    samples: np.ndarray,
    sample_rate: float,
    tone_hz: float,
    tone_vpeak: float,
    scale: AdcScale = AdcScale(),
    chain_gain: float = 1.0,
) -> VrefResult:
    """Reference voltage that makes ``samples`` read ``tone_vpeak``.

    samples:    real ADC counts containing the tone.
    tone_vpeak: known peak voltage of the tone at the input connector.
    chain_gain: amplitude gain of any digital filter between the ADC and
                ``samples`` at ``tone_hz`` (for example the CIC droop).

    The result uses ``scale.range_factor``, ``scale.frontend_gain`` and
    ``scale.sample_bits``; ``scale.vref`` is ignored.
    """
    tone = measure_tone(samples, sample_rate, expected_hz=tone_hz)
    counts_peak = tone.amplitude / chain_gain
    fraction = counts_peak / scale.full_scale_counts
    full_scale_vpeak = tone_vpeak / fraction
    vref = 2 * full_scale_vpeak * scale.frontend_gain / scale.range_factor
    return VrefResult(
        vref=vref,
        counts_peak=counts_peak,
        fraction_of_full_scale=fraction,
        freq_hz=tone.freq_hz,
        max_abs_count=float(np.max(np.abs(samples))),
    )
