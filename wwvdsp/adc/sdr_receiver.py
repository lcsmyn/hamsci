"""Client for Pavel Demin's ``sdr_receiver`` project: eight I/Q channels.

Board side (red-pitaya-notes, projects/sdr_receiver, 125 MHz version):
    eight digital down-converters, each fed from input 1 or 2, decimated by
    a CIC and two FIR filters to 48, 96 or 192 kSPS, sent over TCP 1001 as
    interleaved little-endian complex64 (channel 0..7, repeated).

    Control message, 40 bytes, little-endian int32:
        inputs   bit i set -> channel i takes ADC input 2, clear -> input 1
        rate     index into (48000, 96000, 192000)
        freq[8]  centre frequency of each channel in Hz

All eight channels come from one sample clock and one FIFO, so they are
sample-aligned with each other.

The digital gain from ADC counts to the float output is not documented, so
the output is in arbitrary units until calibrated with a known signal
(``scripts/test_vref.py --source iq``).
"""

from __future__ import annotations

import math
import struct
from collections.abc import Sequence

import numpy as np

from .base import ADC_CLOCK_HZ, DEFAULT_PORT, TcpClient

N_CHANNELS = 8
RATES = {48000: 0, 96000: 1, 192000: 2}
FRAME_BYTES = N_CHANNELS * 8


def tuned_frequency(freq_hz: float, clock_hz: float = ADC_CLOCK_HZ) -> float:
    """Frequency the board actually tunes to when asked for ``freq_hz``.

    The server rounds the request to a 32-bit phase increment (29 mHz steps)
    and scales by 2**32 - 1 instead of 2**32. Doppler measurements must use
    this value, not the requested one.
    """
    pinc = math.floor(math.modf(freq_hz / clock_hz)[0] * 0xFFFFFFFF + 0.5)
    return pinc * clock_hz / 2**32


class SdrReceiverClient(TcpClient):
    """Eight sample-aligned I/Q channels.

    freqs:  1 to 8 centre frequencies in Hz (whole numbers; the protocol
            carries integers). Unused channels repeat the last one.
    rate:   48000, 96000 or 192000 samples per second.
    inputs: ADC input (1 or 2) for each channel, or one value for all.
    settle: seconds of data discarded after tuning. The server streams with
            default settings until the control message arrives, and the
            filters need time to settle.
    """

    def __init__(
        self,
        host: str,
        freqs: Sequence[int],
        rate: int = 48000,
        inputs: int | Sequence[int] = 1,
        port: int = DEFAULT_PORT,
        settle: float = 0.5,
        timeout: float = 5.0,
    ):
        super().__init__(host, port, timeout)
        if rate not in RATES:
            raise ValueError(f"rate must be one of {sorted(RATES)}")
        self.sample_rate = float(rate)
        self.settle = settle
        self._set_channels(freqs, inputs)

    def _set_channels(self, freqs: Sequence[int], inputs: int | Sequence[int]) -> None:
        freqs = [int(f) for f in freqs]
        if not 1 <= len(freqs) <= N_CHANNELS:
            raise ValueError(f"give 1 to {N_CHANNELS} frequencies")
        self.n_used = len(freqs)
        if isinstance(inputs, int):
            inputs = [inputs] * len(freqs)
        inputs = list(inputs)
        if len(inputs) != len(freqs) or any(i not in (1, 2) for i in inputs):
            raise ValueError("inputs must be 1 or 2, one per frequency")
        pad = N_CHANNELS - len(freqs)
        self.freqs = freqs + [freqs[-1]] * pad
        self.inputs = inputs + [inputs[-1]] * pad

    @property
    def tuned_freqs(self) -> list[float]:
        """Exact centre frequency of each channel (see ``tuned_frequency``)."""
        return [tuned_frequency(f) for f in self.freqs]

    def _control(self) -> bytes:
        mask = sum(1 << i for i, inp in enumerate(self.inputs) if inp == 2)
        rate_index = RATES[int(self.sample_rate)]
        return struct.pack("<10i", mask, rate_index, *self.freqs)

    def _apply(self) -> None:
        self._send(self._control())
        if self.settle > 0:
            self._recv_exact(int(self.settle * self.sample_rate) * FRAME_BYTES)

    def connect(self) -> None:
        already = self._sock is not None
        super().connect()
        if not already:
            self._apply()

    def retune(self, freqs: Sequence[int], inputs: int | Sequence[int] = 1) -> None:
        self._set_channels(freqs, inputs)
        if self._sock is not None:
            self._apply()

    def read(self, n: int) -> np.ndarray:
        """``n`` consecutive frames as a complex64 array of shape (n, 8).

        The server silently resets its FIFO if the client reads too slowly,
        which drops samples; keep reading promptly.
        """
        data = np.frombuffer(self._recv_exact(n * FRAME_BYTES), dtype="<c8")
        return data.reshape(n, N_CHANNELS)
