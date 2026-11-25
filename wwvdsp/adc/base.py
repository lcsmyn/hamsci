"""Pieces shared by every board client."""

from __future__ import annotations

import socket
from typing import Protocol

import numpy as np

ADC_CLOCK_HZ = 125e6
"""ADC sample clock. On this system it is derived from the MV89A."""

DEFAULT_PORT = 1001
"""TCP port used by all of Pavel Demin's servers."""


class SampleSource(Protocol):
    """What downstream processing needs from any source of samples."""

    sample_rate: float

    def read(self, n: int) -> np.ndarray:
        """Return ``n`` consecutive samples (rows, for multi-channel sources)."""
        ...

    def close(self) -> None: ...


class TcpClient:
    """A TCP connection that can read an exact number of bytes."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 5.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None

    def connect(self) -> None:
        if self._sock is None:
            self._sock = socket.create_connection((self.host, self.port), self.timeout)

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _send(self, data: bytes) -> None:
        if self._sock is None:
            raise RuntimeError("not connected")
        self._sock.sendall(data)

    def _recv_exact(self, n_bytes: int) -> bytearray:
        if self._sock is None:
            raise RuntimeError("not connected")
        buf = bytearray(n_bytes)
        view = memoryview(buf)
        got = 0
        while got < n_bytes:
            k = self._sock.recv_into(view[got:], n_bytes - got)
            if k == 0:
                raise ConnectionError(
                    f"{self.host}:{self.port} closed the connection after "
                    f"{got} of {n_bytes} bytes"
                )
            got += k
        return buf
