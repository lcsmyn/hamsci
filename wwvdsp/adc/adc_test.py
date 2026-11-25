"""Client for Pavel Demin's ``adc_test`` project: raw samples from input 1.

Board side (red-pitaya-notes, projects/adc_test):
    ADC input 1 -> 6-stage CIC decimator -> ring buffer in RAM -> TCP 1001.
    The server sets the CIC decimation to 4 (31.25 MSPS) and sends the ring
    buffer in halves of 4 MiB. Samples are little-endian int16. The client
    sends nothing.

The stock design reads the top 14 bits of the ADC bus, so full scale is
+-8192 counts. The CIC attenuates towards the band edge; use
``cic_gain`` to correct an amplitude measured at a known frequency.
"""

from __future__ import annotations

import numpy as np

from .base import ADC_CLOCK_HZ, DEFAULT_PORT, TcpClient
from .scaling import cic_response

BLOCK_BYTES = 4096 * 1024
BLOCK_SAMPLES = BLOCK_BYTES // 2
CIC_STAGES = 6


class AdcTestClient(TcpClient):
    """Raw real samples from ADC input 1.

    decimation must match the value the server writes to the CIC (4 unless
    ``adc-test-server.c`` was edited).

    Samples within one server block are consecutive. The server gives no
    indication when it falls behind, so continuity from one block to the next
    is not guaranteed; every ``read`` therefore returns samples from a single
    block.
    """

    sample_bits = 14

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        decimation: int = 4,
        skip_blocks: int = 1,
        timeout: float = 5.0,
    ):
        super().__init__(host, port, timeout)
        self.decimation = decimation
        self.skip_blocks = skip_blocks
        self.sample_rate = ADC_CLOCK_HZ / decimation

    def connect(self) -> None:
        already = self._sock is not None
        super().connect()
        if not already:
            # The first block holds the filter start-up transient.
            for _ in range(self.skip_blocks):
                self._recv_exact(BLOCK_BYTES)

    def read_block(self) -> np.ndarray:
        """One whole server block: ``BLOCK_SAMPLES`` consecutive int16 samples."""
        return np.frombuffer(self._recv_exact(BLOCK_BYTES), dtype="<i2")

    def read(self, n: int = BLOCK_SAMPLES) -> np.ndarray:
        """The first ``n`` samples of the next block (``n <= BLOCK_SAMPLES``)."""
        if not 0 < n <= BLOCK_SAMPLES:
            raise ValueError(f"n must be between 1 and {BLOCK_SAMPLES}")
        return self.read_block()[:n]

    def cic_gain(self, freq_hz):
        """Amplitude gain of the on-board CIC at an input frequency."""
        return cic_response(freq_hz, self.decimation, CIC_STAGES)
