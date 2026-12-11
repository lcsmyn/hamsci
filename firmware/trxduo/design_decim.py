"""Design the decimating filter of the TRX-Duo recorder and write it out.

    python design_decim.py          # writes decim.h

The FPGA (Pavel Demin's sdr_receiver) gives every channel at 48 kSPS. The
beacon channels are recorded as they are. The WWV channels go through this
filter and are recorded at 16 kSPS:

    y[k] = sum_m h[m] x[3 k + m],    m = 0 .. TAPS - 1

- Flat to +-6 kHz. The station's pilot tones sit at +-10 MHz / 2048 =
  +-4882.8125 Hz from each WWV carrier and must be inside the flat part,
  with room to spare. (Until 2026-12-05 this was 9.6 kSPS, flat to +-3 kHz:
  the pilots were beyond the edge of that channel, folded and 11.7 dB down.)
- Stopped from 10 kHz = 16 - 6, so that nothing folds into the +-6 kHz that
  is kept; between 6 and 8 kHz what folds in is not stopped, and that part
  of the output band is not to be used.
- Linear phase with an odd number of taps, so the delay is a whole number
  of 48 kSPS samples: output sample k is centred on input sample
  3 k + (TAPS - 1) / 2. With that, and dividing by an odd number, the blocks
  of the WWV and beacon channels can be centred at the same instants (see
  docs/plans/trx_duo_usb_recording.md, section 2).
- The taps are 32-bit floats, as the FPGA's samples are.

The FPGA's own filters are not compensated: their response over +-6 kHz of
a 48 kSPS channel has not been measured here.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy import signal

HERE = Path(__file__).parent

FS_IN = 48000.0
DECIM = 3
FS_OUT = FS_IN / DECIM
PASS_HZ = 6000.0
PILOT_HZ = 10e6 / 2048
STOP_HZ = FS_OUT - PASS_HZ
TAPS = 77                # 0.003 dB ripple, -110 dB stop; int16 output spans 96 dB
STOP_WEIGHT = 100.0      # stopband error counts this much more than passband error


def design() -> np.ndarray:
    assert TAPS % 2 == 1, "an odd number of taps keeps the delay a whole number of samples"
    h = signal.firls(TAPS, [0, PASS_HZ, STOP_HZ, FS_IN / 2], [1, 1, 0, 0], weight=[1, STOP_WEIGHT**2], fs=FS_IN)
    h = (h / h.sum()).astype(np.float32)
    assert np.array_equal(h, h[::-1])
    return h


def resp(h, f):
    """Response at frequencies f, with the delay to the centre tap removed."""
    c = (len(h) - 1) / 2
    return np.exp(-2j * np.pi * np.outer(f, np.arange(len(h)) - c) / FS_IN) @ h.astype(np.float64)


def db(x):
    return 20 * np.log10(np.abs(x) + 1e-300)


def report(h):
    fp = np.linspace(-PASS_HZ, PASS_HZ, 801)
    fs = np.linspace(STOP_HZ, FS_IN / 2, 4001)
    print(f"{len(h)} taps float32 at {FS_IN / 1e3:g} kSPS, decimating by {DECIM} to {FS_OUT / 1e3:g} kSPS")
    print(f"ripple over +-{PASS_HZ / 1e3:g} kHz {np.ptp(db(resp(h, fp))):.5f} dB, "
          f"worst stop from {STOP_HZ / 1e3:g} kHz {db(resp(h, fs)).max():.1f} dB, "
          f"phase error {np.abs(resp(h, fp).imag).max():.1e}")
    print(f"at the pilots, +-{PILOT_HZ:.4f} Hz: {db(resp(h, np.array([PILOT_HZ])))[0]:+.5f} dB")
    print(f"delay {(len(h) - 1) // 2} input samples = {(len(h) - 1) / 2 / FS_IN * 1e6:.2f} us; "
          f"{3 * 2 * FS_OUT * len(h) / 1e6:.1f} million multiply-adds a second for three channels")


def write(h):
    rows = ",\n".join("    " + ", ".join(f"{float(x):.9e}f" for x in h[i:i + 5]) for i in range(0, len(h), 5))
    (HERE / "decim.h").write_text(
        "/* made by design_decim.py; do not edit */\n"
        f"#define DECIM {DECIM}\n"
        f"#define DECIM_TAPS {len(h)}\n"
        f"#define DECIM_DELAY {(len(h) - 1) // 2}      /* input samples */\n"
        f"static const float decim_h[DECIM_TAPS] = {{\n{rows}\n}};\n")


if __name__ == "__main__":
    taps = design()
    report(taps)
    write(taps)
