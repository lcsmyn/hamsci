"""Conversion between ADC counts, volts at the input connector, and dBm."""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .base import ADC_CLOCK_HZ


@dataclass(frozen=True)
class AdcScale:
    """Voltage scale of the ADC as seen in the delivered sample words.

    vref:          ADC reference voltage. Nominal 1.25 V; replace it with the
                   value measured by ``scripts/test_vref.py``.
    range_factor:  full-scale peak-to-peak input divided by vref. For the
                   LTC2208 this is 1.8 with the internal gain stage off
                   (2.25 Vpp at 1.25 V) and 1.2 with it on (1.5 Vpp).
    frontend_gain: voltage gain from the input connector to the ADC pins.
                   Left at 1, the measured vref absorbs it.
    sample_bits:   width of the sample words the FPGA design delivers. Pavel
                   Demin's stock designs keep the top 14 bits of the ADC bus.
    impedance:     input impedance, used only for dBm conversion.
    """

    vref: float = 1.25
    range_factor: float = 1.8
    frontend_gain: float = 1.0
    sample_bits: int = 14
    impedance: float = 50.0

    @property
    def full_scale_counts(self) -> float:
        return float(2 ** (self.sample_bits - 1))

    @property
    def full_scale_vpeak(self) -> float:
        """Peak voltage at the connector that reaches ADC full scale."""
        return self.range_factor * self.vref / 2 / self.frontend_gain

    @property
    def volts_per_count(self) -> float:
        return self.full_scale_vpeak / self.full_scale_counts

    def counts_to_volts(self, counts):
        return np.asarray(counts, dtype=np.float64) * self.volts_per_count

    def volts_to_counts(self, volts):
        return np.asarray(volts, dtype=np.float64) / self.volts_per_count

    def with_vref(self, vref: float) -> "AdcScale":
        return replace(self, vref=vref)


def vpeak_to_dbm(vpeak, impedance: float = 50.0):
    """Power of a sine of the given peak voltage, in dBm."""
    return 10 * np.log10(np.asarray(vpeak, dtype=np.float64) ** 2 / (2 * impedance) / 1e-3)


def dbm_to_vpeak(dbm, impedance: float = 50.0):
    """Peak voltage of a sine of the given power."""
    return np.sqrt(2 * impedance * 1e-3 * 10 ** (np.asarray(dbm, dtype=np.float64) / 10))


def cic_response(freq_hz, decimation: int, stages: int = 6, clock_hz: float = ADC_CLOCK_HZ):
    """Amplitude response of a CIC decimator at ``freq_hz``, normalised to 1 at DC.

    ``freq_hz`` is the frequency at the CIC input (before decimation).
    """
    x = np.pi * np.asarray(freq_hz, dtype=np.float64) / clock_hz
    with np.errstate(divide="ignore", invalid="ignore"):
        h = np.sin(decimation * x) / (decimation * np.sin(x))
    h = np.where(np.isclose(np.sin(x), 0.0), 1.0, h)
    return np.abs(h) ** stages
