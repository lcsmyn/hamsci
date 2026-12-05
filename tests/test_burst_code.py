"""The transmitter's burst arithmetic (firmware/fieldtest/burst_code.py)."""

import importlib.util
import pathlib
from fractions import Fraction

import numpy as np
import pytest

from wwvdsp.dsp.code import mls

_path = pathlib.Path(__file__).parents[1] / "firmware" / "fieldtest" / "burst_code.py"
_spec = importlib.util.spec_from_file_location("burst_code", _path)
bc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bc)

CARRIERS = {"30m": 10_125_000, "17m": 18_125_000}


@pytest.mark.parametrize("name", ["30m", "17m"])
def test_sequence_is_the_receivers(name):
    bits = bc.mls(bc.TAPS[name])
    assert len(bits) == 127
    # the receiver's chip is -1 where the transmitter inverts
    assert np.array_equal(1.0 - 2.0 * np.array(bits), mls(bc.TAPS[name]))


def test_the_two_sequences_differ():
    assert bc.mls(bc.TAPS["30m"]) != bc.mls(bc.TAPS["17m"])


@pytest.mark.parametrize("name", ["30m", "17m"])
def test_chip_edges_within_half_a_cycle(name):
    f = CARRIERS[name]
    starts = bc.chip_starts(f, 127)
    assert starts[0] == 0 and len(starts) == 128
    for j, s in enumerate(starts):
        assert abs(s - Fraction(j * f, 128)) <= Fraction(1, 2)
    cycles = bc.chip_cycles(f, 127)
    assert set(cycles) == {f // 128, f // 128 + 1}  # two lengths, one cycle apart
    assert sum(cycles) == starts[-1] == round(127 * f / 128)
    # 16 chips are a whole number of cycles at both carriers
    assert starts[16] * 128 == 16 * f


def test_words():
    bits = [1, 0, 0, 1]
    cycles = [10, 11, 10, 12]
    words = bc.burst_words(bits, cycles, normal=0b10, inverted=0b01)
    assert list(words) == [(8 << 2) | 0b01, (9 << 2) | 0b10, (8 << 2) | 0b10, (10 << 2) | 0b01, 0b10]
    assert words[-1] >> 2 == 0  # the finishing word: normal levels, length field 0
    assert all(w >> 2 for w in words[:-1])
    with pytest.raises(ValueError):
        bc.burst_words([1], [2], 0b10, 0b01)
    with pytest.raises(ValueError):
        bc.burst_words([1, 0], [10], 0b10, 0b01)


def test_burst_words_of_a_beacon():
    bits = bc.mls(bc.TAPS["30m"])
    cycles = bc.chip_cycles(CARRIERS["30m"], 127)
    words = bc.burst_words(bits, cycles, normal=0b10, inverted=0b01)
    assert len(words) == 128 and words.itemsize == 4
    assert sum((w >> 2) + 2 for w in words[:-1]) == sum(cycles)
    assert [w & 3 for w in words[:-1]] == [0b01 if b else 0b10 for b in bits]


def test_rising_edges():
    bits = [1, 0, 0, 1, 1, 0, 1]
    cycles = [10, 11, 10, 12, 10, 11, 10]
    # bit 0 is high while inverted: rises at chips 0, 3, 6
    assert bc.rising_edges(bits, cycles, 0b10, 0b01, 0) == [31, 33]
    # bit 1 is high while normal: rises at chips 1, 5 and when the burst ends
    assert bc.rising_edges(bits, cycles, 0b10, 0b01, 1) == [43, 21]


def _nmea(body: str) -> bytes:
    check = 0
    for c in body.encode():
        check ^= c
    return ("$%s*%02X\r\n" % (body, check)).encode()


def test_rmc_time():
    good = "GNRMC,235958.00,A,0000.00000,N,00000.00000,E,0.016,,010126,,,D"
    assert bc.rmc_time(_nmea(good)) == (23, 59, 58)
    assert bc.rmc_time(_nmea(good.replace("GNRMC", "GPRMC"))) == (23, 59, 58)
    assert bc.rmc_time(_nmea(good.replace(",A,", ",V,"))) is None  # no fix
    assert bc.rmc_time(_nmea(good.replace("58.00", "58.50"))) is None  # not on the second
    assert bc.rmc_time(_nmea(good.replace("GNRMC", "GNGGA"))) is None
    assert bc.rmc_time(_nmea(good)[:-4] + b"00\r\n") is None  # wrong checksum
    assert bc.rmc_time(_nmea(good)[10:]) is None  # the start was lost
    assert bc.rmc_time(b"") is None and bc.rmc_time(b"$GNRMC*") is None


# -- the GPS receiver's UBX messages (firmware/fieldtest/gps.py) -----------

_gps_path = pathlib.Path(__file__).parents[1] / "firmware" / "fieldtest" / "gps.py"
_gps_spec = importlib.util.spec_from_file_location("gps", _gps_path)
gps = importlib.util.module_from_spec(_gps_spec)
_gps_spec.loader.exec_module(gps)


def test_ubx_frame():
    # the version poll, with the checksum from u-blox's own documentation of the algorithm
    assert gps.ubx(0x0A, 0x04) == bytes.fromhex("b5620a0400000e34")
    frame = gps.ubx(0x06, 0x01, bytes([0x0D, 0x01, 1]))
    assert gps.take_frames(frame) == ([(0x06, 0x01, bytes([0x0D, 0x01, 1]))], b"")


def test_take_frames_from_a_mixed_stream():
    import struct

    tp = struct.pack("<IIiHBB", 543892000, 0, -3012, 2447, 0x0B, 0)
    a, b = gps.ubx(0x0D, 0x01, tp), gps.ubx(0x05, 0x01, bytes([6, 1]))
    stream = b"$GNRMC,1*00\r\n" + a + b"$GNGGA,2*00\r\n" + b
    # in pieces of any size, every frame comes out once
    for step in (1, 3, 7, 1000):
        rest, got = b"", []
        for i in range(0, len(stream), step):
            frames, rest = gps.take_frames(rest + stream[i:i + step])
            got += frames
        assert got == [(0x0D, 0x01, tp), (0x05, 0x01, bytes([6, 1]))]
    assert gps.tim_tp(tp) == (543892000, -3012, 0x0B)
    # a damaged frame is dropped, and the one after it still found
    bad = bytearray(a)
    bad[10] ^= 0xFF
    assert gps.take_frames(bytes(bad) + b)[0] == [(0x05, 0x01, bytes([6, 1]))]
    with pytest.raises(ValueError):
        gps.tim_tp(tp[:-1])
