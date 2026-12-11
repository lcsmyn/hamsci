"""Check trxrec against numpy.

    cc -O3 -o /tmp/trxrec_host trxrec.c -lm
    python check_trxrec.py /tmp/trxrec_host

Feeds the program frames from a file (``-i``): in every recorded channel a
tone off the channel centre (in two of the WWV channels at the pilots'
offsets, -4882.8125 and +4882.8125 Hz), and in the WWV channels a strong
tone that the decimating filter must reject. Then checks:

1. Every output sample equals a model of the program's arithmetic (the taps
   from decim.h, the same order of sums, the same rounding), exactly.
2. The times in meta.json and the gain: a tone at f + d with phase p at
   input sample 0 must come out as exp(j (2 pi d t_k + p)) at unity gain.
3. Files: a run cut into several files per channel reads back whole, and
   index.jsonl gives each file's first sample.
4. A gap (``-x``): the files end at the gap, the samples after it are those
   of a filter started afresh on the frames after the lost ones, and the
   line in index.jsonl says where it was.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
FS = 48000.0
GAIN = 20000.0
RECEIVER = {"wwv5": 0, "wwv10": 1, "wwv15": 2, "b30": 3, "b15": 4}
BEACONS = ("b30", "b15")
PILOT = 10e6 / 2048                                                    # the pilots' offset: 4882.8125 Hz
TONE = {"wwv5": (-PILOT, 0.3, 0.25), "wwv10": (PILOT, 1.1, 0.2), "wwv15": (40.0, -2.0, 0.3),
        "b30": (12500.0, 0.7, 0.4), "b15": (-15000.0, 2.5, 0.35)}      # offset Hz, phase, amplitude
REJECT_HZ = 11000.0                                                    # folds to -5 kHz at 16 kSPS


def taps() -> tuple[np.ndarray, int, int]:
    text = (HERE / "decim.h").read_text()
    d = {k: int(v) for k, v in re.findall(r"#define (\w+) (\d+)", text)}
    body = re.search(r"decim_h\[DECIM_TAPS\] = \{(.*?)\};", text, re.S).group(1)
    h = np.array([float(v.strip().rstrip("f")) for v in body.replace("\n", " ").split(",") if v.strip()], dtype=np.float32)
    assert len(h) == d["DECIM_TAPS"]
    return h, d["DECIM"], d["DECIM_DELAY"]


def frames(n: int, rng) -> np.ndarray:
    """(n, 8) complex64 as the FPGA gives them."""
    t = np.arange(n) / FS
    x = (rng.standard_normal((n, 8)) + 1j * rng.standard_normal((n, 8))) * 0.002
    for name, (d, p, a) in TONE.items():
        x[:, RECEIVER[name]] += a * np.exp(1j * (2 * np.pi * d * t + p))
        if name not in BEACONS:
            x[:, RECEIVER[name]] += 0.5 * np.exp(2j * np.pi * REJECT_HZ * t)
    return x.astype(np.complex64)


def to_int16(a: np.ndarray) -> np.ndarray:
    q = np.where(a >= 0, np.floor(a + 0.5), np.ceil(a - 0.5))
    return np.clip(q, -32768, 32767).astype(np.int16)


def model(x: np.ndarray, name: str) -> np.ndarray:
    """What the program writes for one channel from consecutive frames x: (m, 2) int16."""
    z = x[:, RECEIVER[name]]
    re, im = z.real.astype(np.float64), z.imag.astype(np.float64)
    if name not in BEACONS:
        h, dec, _ = taps()
        k = (len(z) - len(h)) // dec + 1 if len(z) >= len(h) else 0
        yr, yi = np.zeros(k), np.zeros(k)
        for m in range(len(h)):                     # the program's order of sums
            yr += float(h[m]) * re[m:m + dec * k:dec]
            yi += float(h[m]) * im[m:m + dec * k:dec]
        re, im = yr, yi
    return np.stack([to_int16(re * GAIN), to_int16(im * GAIN)], axis=1)


def run(exe: str, x: np.ndarray, *args: str) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="trxrec_"))
    x.tofile(tmp / "in.bin")
    subprocess.run([exe, "-i", str(tmp / "in.bin"), "-o", str(tmp), "-g", repr(GAIN), *args], check=True,
                   stderr=subprocess.DEVNULL)
    return tmp / "run_0000_trx"


def read_index(run_dir: Path) -> list[dict]:
    return [json.loads(line) for line in (run_dir / "index.jsonl").read_text().splitlines()]


def read_files(run_dir: Path, entries: list[dict], name: str) -> np.ndarray:
    parts = [np.fromfile(run_dir / e["file"], dtype="<i2").reshape(-1, 2) for e in entries if e.get("channel") == name]
    return np.concatenate(parts) if parts else np.zeros((0, 2), np.int16)


def main(exe: str) -> None:
    rng = np.random.default_rng(1)
    h, dec, delay = taps()

    # 1 to 3: one run of 3.2 s with one-second files
    n = 153_611
    x = frames(n, rng)
    run_dir = run(exe, x, "-f", "1")
    meta = json.loads((run_dir / "meta.json").read_text())
    index = read_index(run_dir)
    assert meta["format"] == "trxrec 1" and meta["gain"] == GAIN and meta["input_rate_hz"] == FS
    for c in meta["channels"]:
        name = c["name"]
        beacon = name in BEACONS
        assert c["decimation"] == (1 if beacon else dec) and c["first_sample_input_time"] == (0 if beacon else delay)
        assert c["sample_rate_hz"] == FS / c["decimation"] and c["receiver"] == RECEIVER[name]
        assert c["nco_num"] == round(c["rf_hz_nominal"] / 125e6 * 2**32)
        want = model(x, name)
        mine = [e for e in index if e.get("channel") == name]
        got = read_files(run_dir, index, name)
        assert len(got) == len(want), (name, len(got), len(want))
        diff = int(np.abs(got.astype(int) - want.astype(int)).max())
        per_file = int(c["samples_per_file"])
        assert [e["first_sample"] for e in mine] == list(range(0, len(want), per_file)), name
        assert all((run_dir / e["file"]).stat().st_size == 4 * min(per_file, len(want) - e["first_sample"]) for e in mine)
        # the tone, at the times meta.json gives
        d, p, a = TONE[name]
        t = (c["first_sample_input_time"] + np.arange(len(got)) * c["decimation"]) / meta["input_rate_hz"]
        z = (got[:, 0] + 1j * got[:, 1]) / meta["gain"]
        r = np.mean(z * np.exp(-1j * (2 * np.pi * d * t + p))) / a
        rej = ""
        if not beacon:
            fold = REJECT_HZ - c["sample_rate_hz"]
            w = np.hanning(len(z))                  # keeps the wanted tone out of this estimate
            leak = np.abs(np.sum(w * z * np.exp(-2j * np.pi * fold * t))) / w.sum() / 0.5
            rej = f", tone at {REJECT_HZ / 1e3:g} kHz down {-20 * np.log10(leak + 1e-30):.0f} dB"
            assert leak < 10 ** (-80 / 20), (name, leak)
        print(f"{name:6s} {len(got):7d} samples at {c['sample_rate_hz']:g}/s in {len(mine)} files  model: max difference {diff}  "
              f"tone at {d:+10.4f} Hz: phase {np.angle(r) * 1e3:+.2f} mrad, gain {20 * np.log10(abs(r)):+.3f} dB{rej}")
        assert diff == 0, name
        assert abs(np.angle(r)) < 2e-3 and abs(20 * np.log10(abs(r))) < 0.02, name

    # 4: a gap after 60 001 frames, 1234 frames lost
    at, lost = 60_001, 1234
    run_dir = run(exe, x, "-x", f"{at},{lost}")
    index = read_index(run_dir)
    marks = [i for i, e in enumerate(index) if "gap" in e]
    assert len(marks) == 1, index
    g = index[marks[0]]
    assert g["gap"] == 1 and g["input_samples_before"] == at and g["lost_input_samples_estimate"] == lost
    for name in RECEIVER:
        before = [e for e in index[:marks[0]] if e.get("channel") == name]
        after = [e for e in index[marks[0] + 1:] if e.get("channel") == name]
        assert len(before) == 1 and len(after) == 1, name
        a, b = model(x[:at], name), model(x[at + lost:], name)
        ga, gb = read_files(run_dir, before, name), read_files(run_dir, after, name)
        assert before[0]["first_sample"] == 0 and after[0]["first_sample"] == len(a), name
        assert np.array_equal(ga, a) and np.array_equal(gb, b), name
    print(f"gap after {at} frames, {lost} lost: every channel's files end and restart there, samples equal the model")
    print("ok")


if __name__ == "__main__":
    main(sys.argv[1])
