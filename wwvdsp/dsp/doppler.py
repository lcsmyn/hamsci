"""Doppler spectra: resolve several propagation modes on one tone.

One block cannot separate modes: its frequency resolution is 1/T, about 1 Hz,
while modes differ in Doppler by tens to hundreds of mHz. The information is
in how the phasor changes from block to block. A Fourier transform over N
consecutive phasors gives the spectrum around each tone with resolution
1/(N T), and each mode appears as its own line.

    resolution   1 / (N T)        64 blocks of 1.024 s: 15 mHz
    span         +-1 / (2 T)      1.024 s blocks: +-0.49 Hz

Choosing N: a longer frame resolves closer modes, but only while each mode's
Doppler stays inside one resolution cell. A mode drifting at r Hz/s smears
over r N T, so the useful length is about sqrt(1/r): roughly 30 s at
1 mHz/s.

Points to keep in mind:

* Apply pilot referencing first, or chain drift smears every line.
* Each block attenuates a line at Doppler f by the integrator's response,
  sinc(f T) for a rectangular block, 3.9 dB at the edge of the span. It is
  divided out here (``block_window``), and the noise level with it.
* A line outside the span folds back in, only partly suppressed by that
  response. If Doppler can exceed +-1/(2T), use shorter blocks (0.128 s keeps
  the pilots on exact nulls and gives +-3.9 Hz).
* The frame window's sidelobes look like weak lines next to a strong one.
  Peaks further below the strongest than ``dynamic_range_db`` are ignored;
  the default is set from the window's sidelobe level.
* Not every spectrum is made of lines. Scattered propagation spreads the
  power over a band, and the peak picker then reports the highest bumps of
  that continuum. ``line_fraction`` says how much of the frame's power sits
  in each line's main lobe: near 1 in total for discrete modes, small for a
  continuum. ``spread_hz`` gives the rms width either way.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .phasors import Phasors

# name: (dynamic range for peaks in dB, minimum line separation in 1/(N T)).
# The dynamic range sits a few dB above the highest sidelobe (rect -13 dB,
# Hann -31 dB, Blackman -58 dB); the separation is the main lobe's half width.
_WINDOWS = {"rect": (10.0, 1.0), "hann": (25.0, 2.0), "blackman": (50.0, 3.0)}


def _window(name: str, n: int) -> np.ndarray:
    k = 2 * np.pi * np.arange(n) / n
    if name == "rect":
        return np.ones(n)
    if name == "hann":
        return 0.5 - 0.5 * np.cos(k)
    return 0.42 - 0.5 * np.cos(k) + 0.08 * np.cos(2 * k)


def block_response(freq_hz: np.ndarray, block_seconds: float, block_window: str | None) -> np.ndarray:
    """Power gain of one integration block for a line ``freq_hz`` from its tone."""
    x = np.asarray(freq_hz, dtype=np.float64) * block_seconds
    if block_window is None:
        return np.ones(x.shape)
    if block_window == "rect":
        return np.sinc(x) ** 2
    if block_window == "hann":
        return (np.sinc(x) / (1 - x**2)) ** 2
    raise ValueError('block_window must be "rect", "hann" or None')


@dataclass(frozen=True)
class DopplerSpectra:
    """Doppler spectra of some tones over ``n_frames`` frames.

    Powers are in phasor amplitude squared: a steady line of amplitude A
    reads A**2 at its peak. Frequencies are relative to each tone's offset.
    Frames that are not covered well enough are NaN.
    """

    time_s: np.ndarray
    """Frame centre times, seconds. Shape (n_frames,)."""
    freq_hz: np.ndarray
    """Doppler of each bin, Hz, ascending. Shape (n_bins,)."""
    power: np.ndarray
    """Line power per bin, block response divided out. (n_frames, n_bins, n_tones)."""
    noise_floor: np.ndarray
    """Expected noise power per bin at 0 Hz Doppler. (n_frames, n_tones)."""
    block_response: np.ndarray
    """Power gain of the integration blocks per bin, already divided out of
    ``power``. Shape (n_bins,)."""
    coverage: np.ndarray
    """Fraction of each frame's blocks that were valid. (n_frames, n_tones)."""
    line_freq_hz: np.ndarray
    """Lines found, strongest first, NaN-padded. (n_frames, n_tones, max_lines)."""
    line_power: np.ndarray
    """Their powers, same units as ``power``. Same shape."""
    line_snr_db: np.ndarray
    """Their peak power over the noise in their bin, dB. Same shape."""
    line_fraction: np.ndarray
    """Fraction of the frame's signal power (noise removed, within the search
    range) inside each line's main lobe. Same shape. The sum over lines is
    near 1 for discrete modes and small for a spread continuum."""
    spread_hz: np.ndarray
    """Rms Doppler width of the frame's signal power, Hz. (n_frames, n_tones).
    A single line reads about the window's own width, 0.6 / frame_seconds
    for Hann."""
    offsets_hz: np.ndarray
    """Offset of each analysed tone in the stream, Hz. Shape (n_tones,)."""
    columns: np.ndarray
    """Which ``Phasors`` column each tone came from. Shape (n_tones,)."""
    frame_seconds: float
    """Length of one frame."""
    resolution_hz: float
    """1 / frame_seconds. Lines closer than about twice this merge."""

    @property
    def n_frames(self) -> int:
        return self.time_s.size

    @property
    def noise_power(self) -> np.ndarray:
        """Expected noise power in each bin, (n_frames, n_bins, n_tones)."""
        return self.noise_floor[:, None, :] / self.block_response[None, :, None]

    @property
    def snr_db(self) -> np.ndarray:
        """Power over the noise in each bin, dB."""
        with np.errstate(divide="ignore", invalid="ignore"):
            return 10 * np.log10(self.power / self.noise_power)

    @property
    def n_lines(self) -> np.ndarray:
        """Number of lines found, (n_frames, n_tones)."""
        return np.isfinite(self.line_freq_hz).sum(axis=-1)

    def replace(self, **changes) -> "DopplerSpectra":
        return dataclasses.replace(self, **changes)

    def frames(self, index) -> "DopplerSpectra":
        """Select frames (a slice or index array)."""
        return self.replace(
            time_s=self.time_s[index], power=self.power[index],
            noise_floor=self.noise_floor[index], coverage=self.coverage[index],
            line_freq_hz=self.line_freq_hz[index], line_power=self.line_power[index],
            line_snr_db=self.line_snr_db[index],
            line_fraction=self.line_fraction[index], spread_hz=self.spread_hz[index],
        )

    @staticmethod
    def concatenate(parts: Sequence["DopplerSpectra"]) -> "DopplerSpectra":
        """Join consecutive pieces of one run."""
        parts = list(parts)
        if not parts:
            raise ValueError("nothing to concatenate")
        first = parts[0]
        if any(not np.array_equal(p.freq_hz, first.freq_hz)
               or not np.array_equal(p.columns, first.columns) for p in parts):
            raise ValueError("pieces have different bins or tones")
        join = lambda name: np.concatenate([getattr(p, name) for p in parts])
        return first.replace(**{name: join(name) for name in (
            "time_s", "power", "noise_floor", "coverage",
            "line_freq_hz", "line_power", "line_snr_db", "line_fraction",
            "spread_hz")})


class DopplerAnalyzer:
    """Turns a stream of ``Phasors`` into Doppler spectra and the lines in them.

    This is not a phasor stage: it reads ``Phasors`` (normally after
    ``PilotReference``) and returns ``DopplerSpectra``, so it goes at the end
    of a pipeline, alongside whatever else reads the phasors.

    frame_blocks:      blocks per frame, N. Resolution is 1 / (N T).
    hop_blocks:        blocks between frame starts; default N // 2.
    window:            frame window, "hann" (default), "blackman" or "rect".
                       Blackman shows weaker modes next to strong ones but
                       merges close ones; rect resolves best but its sidelobes
                       hide anything less than about 10 dB down.
    pad:               zero-padding factor; finer bins for peak positions.
                       It adds no resolution.
    columns:           which tones to analyse; default all of them.
    max_lines:         lines kept per frame and tone.
    min_snr_db:        weakest line kept, over the noise in its bin.
    dynamic_range_db:  lines more than this below the frame's strongest are
                       taken to be sidelobes and dropped. Default from the window.
    min_separation_hz: closest two lines may be. Default: the window's main
                       lobe half width, ``window`` factor / (N T).
    max_doppler_hz:    search only |Doppler| below this; default the whole span.
    block_window:      the integrator's window, "rect" or "hann", whose
                       response is divided out; None to leave it in.
    min_coverage:      frames with a smaller fraction of valid blocks are NaN.

    Partial frames at the end of a run are dropped.
    """

    def __init__(
        self,
        frame_blocks: int = 64,
        hop_blocks: int | None = None,
        window: str = "hann",
        pad: int = 4,
        columns: Sequence[int] | None = None,
        max_lines: int = 3,
        min_snr_db: float = 10.0,
        dynamic_range_db: float | None = None,
        min_separation_hz: float | None = None,
        max_doppler_hz: float | None = None,
        block_window: str | None = "rect",
        min_coverage: float = 0.8,
    ):
        if frame_blocks < 4:
            raise ValueError("frame_blocks must be at least 4")
        hop = frame_blocks // 2 if hop_blocks is None else int(hop_blocks)
        if hop < 1:
            raise ValueError("hop_blocks must be at least 1")
        if window not in _WINDOWS:
            raise ValueError('window must be "rect", "hann" or "blackman"')
        if pad < 1 or max_lines < 1:
            raise ValueError("pad and max_lines must be at least 1")
        if not 0 < min_coverage <= 1:
            raise ValueError("min_coverage must be in (0, 1]")
        block_response(0.0, 1.0, block_window)  # checks the name
        self.frame_blocks = int(frame_blocks)
        self.hop_blocks = hop
        self.window = window
        self.pad = int(pad)
        self.columns = None if columns is None else [int(c) for c in columns]
        self.max_lines = int(max_lines)
        self.min_snr_db = float(min_snr_db)
        self.dynamic_range_db = _WINDOWS[window][0] if dynamic_range_db is None else float(dynamic_range_db)
        self.min_separation_hz = min_separation_hz
        self.max_doppler_hz = max_doppler_hz
        self.block_window = block_window
        self.min_coverage = float(min_coverage)
        self._layout = None
        self._pending = None

    # -- set-up -------------------------------------------------------------

    def _configure(self, ph: Phasors) -> None:
        layout = (tuple(ph.offsets_hz), ph.block_seconds)
        if layout == self._layout:
            return
        if self._pending is not None and self._pending.n_blocks:
            raise ValueError("tones or block length changed in the middle of a run")
        cols = list(range(ph.n_tones)) if self.columns is None else self.columns
        if not cols or any(not 0 <= c < ph.n_tones for c in cols):
            raise ValueError("column out of range")
        n, T = self.frame_blocks, ph.block_seconds
        self._cols = np.array(cols)
        self._nfft = n * self.pad
        self._win = _window(self.window, n)
        self.frame_seconds = n * T
        self.resolution_hz = 1 / self.frame_seconds
        self.freq_hz = np.fft.fftshift(np.fft.fftfreq(self._nfft, T))
        self._response = block_response(self.freq_hz, T, self.block_window)
        sep = self.min_separation_hz
        self._separation = _WINDOWS[self.window][1] * self.resolution_hz if sep is None else float(sep)
        limit = np.inf if self.max_doppler_hz is None else self.max_doppler_hz
        self._search = np.abs(self.freq_hz) <= limit
        self._offsets = ph.offsets_hz[self._cols].copy()
        self._layout = layout
        self._template = ph.blocks(slice(0, 0))
        self.reset()

    def _empty(self) -> DopplerSpectra:
        nb, nt, nl = self.freq_hz.size, self._cols.size, self.max_lines
        return DopplerSpectra(
            np.zeros(0), self.freq_hz, np.zeros((0, nb, nt)), np.zeros((0, nt)),
            self._response, np.zeros((0, nt)), np.zeros((0, nt, nl)),
            np.zeros((0, nt, nl)), np.zeros((0, nt, nl)), np.zeros((0, nt, nl)),
            np.zeros((0, nt)), self._offsets, self._cols, self.frame_seconds,
            self.resolution_hz)

    # -- stream interface ---------------------------------------------------

    def reset(self) -> None:
        """Forget held-back blocks; the next block starts a new run."""
        if self._layout is not None:
            self._pending = self._template

    def process(self, ph: Phasors) -> DopplerSpectra:
        """Add consecutive blocks; return every frame that is complete."""
        self._configure(ph)
        pending = Phasors.concatenate([self._pending, ph])
        n, hop = self.frame_blocks, self.hop_blocks
        n_frames = (pending.n_blocks - n) // hop + 1 if pending.n_blocks >= n else 0
        self._pending = pending.blocks(slice(n_frames * hop, None))
        if n_frames == 0:
            return self._empty()
        index = np.arange(n_frames)[:, None] * hop + np.arange(n)
        return self._analyse(pending, index)

    def flush(self) -> DopplerSpectra:
        """End of a run: drop the partial frame and start again."""
        if self._layout is None:
            raise RuntimeError("flush called before any phasors were processed")
        self.reset()
        return self._empty()

    # -- internals ----------------------------------------------------------

    def _analyse(self, ph: Phasors, index: np.ndarray) -> DopplerSpectra:
        cols = self._cols
        z = ph.phasor[:, cols][index]                     # (frames, n, tones)
        valid = ph.valid[:, cols][index] & np.isfinite(z)
        w = self._win[None, :, None] * valid
        sw, sw2 = w.sum(axis=1), (w**2).sum(axis=1)
        coverage = valid.mean(axis=1)
        good = (coverage >= self.min_coverage) & (sw > 0)

        with np.errstate(divide="ignore", invalid="ignore"):
            s = np.fft.fft(np.where(valid, z, 0) * w, self._nfft, axis=1) / sw[:, None, :]
            power = np.fft.fftshift(np.abs(s) ** 2, axes=1) / self._response[None, :, None]
            density = np.where(valid, ph.noise_density[:, cols][index], np.nan)
            n0 = np.nanmedian(np.where(good[:, None, :], density, 0.0), axis=1)
            floor = n0 * ph.variance_factor * sw2 / sw**2
        power[~np.broadcast_to(good[:, None, :], power.shape)] = np.nan
        floor[~good] = np.nan

        # Signal power per bin with the expected noise taken off, over the
        # search range; it sets the spread and the share of each line.
        noise = floor[:, None, :] / self._response[None, :, None]
        sig = np.clip(power - noise, 0, None) * self._search[None, :, None]
        total = sig.sum(axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            mean = (sig * self.freq_hz[None, :, None]).sum(axis=1) / total
            spread = np.sqrt((sig * (self.freq_hz[None, :, None] - mean[:, None, :]) ** 2)
                             .sum(axis=1) / total)

        shape = (index.shape[0], cols.size, self.max_lines)
        freq, pk, snr, frac = (np.full(shape, np.nan) for _ in range(4))
        for f, c in zip(*np.nonzero(good)):
            freq[f, c], pk[f, c], snr[f, c] = self._lines(power[f, :, c], floor[f, c])
            for k in range(self.max_lines):
                if np.isfinite(freq[f, c, k]) and total[f, c] > 0:
                    lobe = np.abs(self.freq_hz - freq[f, c, k]) < self._separation
                    frac[f, c, k] = sig[f, lobe, c].sum() / total[f, c]

        return DopplerSpectra(
            ph.time_s[index].mean(axis=1), self.freq_hz, power, floor, self._response,
            coverage, freq, pk, snr, frac, spread, self._offsets, cols,
            self.frame_seconds, self.resolution_hz)

    def _lines(self, p: np.ndarray, floor: float):
        """Pick the strongest separated peaks of one spectrum."""
        out = np.full((3, self.max_lines), np.nan)
        noise = floor / self._response
        inner = np.zeros(p.size, dtype=bool)
        inner[1:-1] = (p[1:-1] >= p[:-2]) & (p[1:-1] > p[2:])
        with np.errstate(divide="ignore", invalid="ignore"):
            snr = 10 * np.log10(p / noise)
        cand = np.nonzero(inner & self._search & (snr >= self.min_snr_db))[0]
        if cand.size == 0:
            return out
        cand = cand[np.argsort(p[cand])[::-1]]
        lowest = p[cand[0]] * 10 ** (-self.dynamic_range_db / 10)
        step = self.freq_hz[1] - self.freq_hz[0]
        kept = 0
        for i in cand:
            if kept == self.max_lines or p[i] < lowest:
                break
            # Parabola through the log powers either side refines the peak.
            a, b, c = np.log(p[i - 1:i + 2])
            denom = a - 2 * b + c
            d = 0.5 * (a - c) / denom if denom < 0 else 0.0
            f = self.freq_hz[i] + d * step
            if np.any(np.abs(out[0, :kept] - f) < self._separation):
                continue
            peak = np.exp(b - 0.25 * (a - c) * d)
            out[:, kept] = f, peak, 10 * np.log10(peak / noise[i])
            kept += 1
        return out
