"""Tests for the ADC clients, run against stand-in servers on localhost."""

import importlib.util
import socket
import struct
import threading
from pathlib import Path

import numpy as np
import pytest

from wwvdsp.adc import (
    AdcScale,
    AdcTestClient,
    SdrReceiverClient,
    cic_response,
    dbm_to_vpeak,
    estimate_vref,
    tuned_frequency,
    vpeak_to_dbm,
)
from wwvdsp.adc.adc_test import BLOCK_SAMPLES
from wwvdsp.dsp import measure_tone


def serve(handler):
    """Run ``handler(conn)`` for one connection; return the port."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run():
        conn, _ = srv.accept()
        try:
            handler(conn)
        except OSError:
            pass
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]


def tone_counts(freq, vpeak, vref, decimation=4, n=BLOCK_SAMPLES, phase=0.3):
    """Samples the adc_test design would deliver for a tone at the connector."""
    scale = AdcScale(vref=vref)
    fs = 125e6 / decimation
    amp = vpeak / scale.volts_per_count * cic_response(freq, decimation)
    t = np.arange(n) / fs
    return np.round(amp * np.sin(2 * np.pi * freq * t + phase) + 3.0).astype("<i2")


def test_scale_nominal():
    s = AdcScale()
    assert s.full_scale_counts == 8192
    assert s.full_scale_vpeak == pytest.approx(1.125)
    assert s.counts_to_volts(8192) == pytest.approx(1.125)
    assert AdcScale(sample_bits=16).full_scale_counts == 32768


def test_dbm_round_trip():
    assert dbm_to_vpeak(0.0) == pytest.approx(0.316228, rel=1e-5)
    assert vpeak_to_dbm(dbm_to_vpeak(-37.5)) == pytest.approx(-37.5)


def test_cic_response():
    assert cic_response(0.0, 4) == pytest.approx(1.0)
    assert 20 * np.log10(cic_response(1e6, 4)) == pytest.approx(-0.082, abs=0.005)
    assert cic_response(31.25e6, 4) == pytest.approx(0.0, abs=1e-12)


def test_measure_tone_off_bin():
    fs, n = 48000.0, 48000
    t = np.arange(n) / fs
    real = 0.7 * np.cos(2 * np.pi * 1000.37 * t + 1.0) + 0.2
    assert measure_tone(real, fs).amplitude == pytest.approx(0.7, rel=2e-3)
    cplx = 0.4 * np.exp(-2j * np.pi * 2500.5 * t)
    tone = measure_tone(cplx, fs)
    assert tone.amplitude == pytest.approx(0.4, rel=2e-3)
    assert tone.freq_hz == pytest.approx(-2500.5, abs=1.0)


def test_tuned_frequency():
    f = tuned_frequency(10_000_000)
    assert abs(f - 10e6) < 125e6 / 2**32  # within one tuning step
    assert f != 10e6
    assert tuned_frequency(0) == 0.0


def test_adc_test_client_and_vref():
    vref_true, freq, vpeak = 1.2345, 1e6, 0.2
    blocks = [np.full(BLOCK_SAMPLES, 7, "<i2"), tone_counts(freq, vpeak, vref_true)]

    def handler(conn):
        for b in blocks:
            conn.sendall(b.tobytes())

    with AdcTestClient("127.0.0.1", serve(handler)) as adc:
        assert adc.sample_rate == 31.25e6
        x = adc.read_block()  # the first block is skipped as start-up
        assert x.dtype == np.dtype("<i2") and x.size == BLOCK_SAMPLES
        assert np.array_equal(x, blocks[1])
        r = estimate_vref(x, adc.sample_rate, freq, vpeak, chain_gain=float(adc.cic_gain(freq)))
    assert r.vref == pytest.approx(vref_true, rel=1e-3)
    assert r.fraction_of_full_scale == pytest.approx(vpeak / (0.9 * vref_true), rel=1e-3)


def test_adc_test_client_short_stream():
    port = serve(lambda conn: conn.sendall(b"\0" * 1000))
    with pytest.raises(ConnectionError):
        AdcTestClient("127.0.0.1", port).connect()


def test_sdr_receiver_client():
    received = {}
    frames = (np.arange(200 * 8) + 1j * np.arange(200 * 8)).astype("<c8")

    def handler(conn):
        buf = b""
        while len(buf) < 40:
            buf += conn.recv(40 - len(buf))
        received["ctrl"] = struct.unpack("<10i", buf)
        conn.sendall(frames.tobytes())

    rx = SdrReceiverClient(
        "127.0.0.1", [5_000_000, 10_000_000, 15_000_000], rate=96000,
        inputs=[1, 2, 1], port=serve(handler), settle=0,
    )
    with rx:
        x = rx.read(200)
    assert received["ctrl"] == (2, 1, 5_000_000, 10_000_000, *[15_000_000] * 6)
    assert x.shape == (200, 8) and x.dtype == np.dtype("<c8")
    assert np.array_equal(x[:, 3], frames[3::8])
    assert rx.n_used == 3 and len(rx.tuned_freqs) == 8


def test_sdr_receiver_rejects_bad_settings():
    with pytest.raises(ValueError):
        SdrReceiverClient("h", [1e6], rate=44100)
    with pytest.raises(ValueError):
        SdrReceiverClient("h", [1e6] * 9)
    with pytest.raises(ValueError):
        SdrReceiverClient("h", [1e6], inputs=3)


def test_vref_script_end_to_end(capsys):
    vref_true, freq, dbm = 1.30, 2e6, -3.0
    block = tone_counts(freq, float(dbm_to_vpeak(dbm)), vref_true).tobytes()

    def handler(conn):
        for _ in range(4):
            conn.sendall(block)

    path = Path(__file__).parent.parent / "scripts" / "test_vref.py"
    spec = importlib.util.spec_from_file_location("vref_script", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    rc = script.main(["--host", "127.0.0.1", "--port", str(serve(handler)),
                      "--freq", str(freq), "--dbm", str(dbm), "--blocks", "3"])
    out = capsys.readouterr().out
    assert rc == 0
    line = next(l for l in out.splitlines() if l.startswith("reference voltage"))
    assert float(line.split()[2]) == pytest.approx(vref_true, rel=1e-3)
