"""Tests for SkipTimes, the stage that marks blocks invalid by hand."""

import numpy as np
import pytest

from wwvdsp.dsp import Phasors, Pipeline, SkipTimes, run
from wwvdsp.dsp.reference import LineReference
from wwvdsp.dsp.skip import SKIPPED

T = 1.0
F = np.array([5e6, 10e6, 10.125e6, 21.125e6])   # two WWV carriers, then the beacons
B = [2, 3]


def phasors(n=20, epoch=0.0, block=T):
    """Blocks covering [0, block), [block, 2 block), ... after ``epoch``."""
    t = (np.arange(n) + 0.5) * block
    phase = np.outer(t, [0.1, 0.2, 0.3, 0.4])
    return Phasors(t, np.exp(1j * phase), np.full((n, 4), 1e-9), 1 / block, np.zeros(4), block,
                   center_hz=F.copy(), epoch_s=epoch)


def test_marks_the_blocks_inside_a_span_and_no_others():
    ph = phasors()
    out = SkipTimes([(5.0, 7.0)]).process(ph)
    marked = np.zeros(20, bool)
    marked[5:7] = True
    assert (out.valid == ~marked[:, None]).all()
    assert np.isnan(out.phasor[marked]).all()
    assert np.array_equal(out.phasor[~marked], ph.phasor[~marked])
    assert (out.info[SKIPPED] == marked[:, None]).all()
    assert np.array_equal(out.noise_density, ph.noise_density)
    assert np.array_equal(out.time_s, ph.time_s)


def test_a_block_partly_inside_is_marked_and_one_touching_the_edge_is_not():
    ph = phasors()
    stage = SkipTimes([(5.9, 6.1)])
    assert np.flatnonzero(stage.hit(ph)).tolist() == [5, 6]
    # Blocks 4 and 6 only touch the edges of [5, 6).
    assert np.flatnonzero(SkipTimes([(5.0, 6.0)]).hit(ph)).tolist() == [5]
    # A span shorter than a block, inside one.
    assert np.flatnonzero(SkipTimes([(8.4, 8.5)]).hit(ph)).tolist() == [8]


def test_spans_are_on_the_shared_timescale():
    utc = 1_796_594_400.0
    ph = phasors(epoch=utc)
    assert not SkipTimes([(5.0, 7.0)]).hit(ph).any()
    assert np.flatnonzero(SkipTimes([(utc + 5.0, utc + 7.0)]).hit(ph)).tolist() == [5, 6]
    # Blocks of 0.1 s: one UTC second is ten of them.
    fine = phasors(n=200, epoch=utc, block=0.1)
    assert np.flatnonzero(SkipTimes.seconds([utc + 3]).hit(fine)).tolist() == list(range(30, 40))


def test_seconds_margin_overlap_and_order():
    ph = phasors()
    assert np.flatnonzero(SkipTimes.seconds([12, 3]).hit(ph)).tolist() == [3, 12]
    assert np.flatnonzero(SkipTimes.seconds([12], margin_s=0.5).hit(ph)).tolist() == [11, 12, 13]
    stage = SkipTimes([(10.0, 11.0), (2.0, 4.0), (3.0, 6.0), (10.5, 12.0)])
    assert stage.spans.tolist() == [[2.0, 6.0], [10.0, 12.0]]
    assert np.flatnonzero(stage.hit(ph)).tolist() == [2, 3, 4, 5, 10, 11]
    assert not SkipTimes([]).hit(ph).any()
    assert run(SkipTimes([]), ph).valid.all()


def test_columns_and_blocks_already_invalid():
    ph = phasors()
    valid = np.ones((20, 4), bool)
    valid[1, 0] = False
    ph = ph.replace(valid=valid)
    out = SkipTimes([(5.0, 6.0)], columns=B).process(ph)
    expect = valid.copy()
    expect[5, B] = False
    assert (out.valid == expect).all()
    assert np.isfinite(out.phasor[5, :2]).all() and np.isnan(out.phasor[5, B]).all()
    # A second stage adds to the first one's record.
    twice = SkipTimes([(8.0, 9.0)], columns=[0]).process(out)
    record = np.zeros((20, 4), bool)
    record[5, B] = True
    record[8, 0] = True
    assert (twice.info[SKIPPED] == record).all()


def test_streaming_equals_one_shot_and_fits_a_pipeline():
    ph = phasors()
    whole = run(Pipeline([SkipTimes.seconds([4, 15])]), ph)
    stage = SkipTimes.seconds([4, 15])
    parts = [stage.process(ph.blocks(slice(a, a + 7))) for a in range(0, 20, 7)] + [stage.flush()]
    joined = Phasors.concatenate(parts)
    assert np.array_equal(joined.valid, whole.valid)
    assert np.array_equal(joined.phasor, whole.phasor, equal_nan=True)
    assert np.array_equal(joined.info[SKIPPED], whole.info[SKIPPED])
    assert joined.n_blocks == 20 and stage.flush().n_blocks == 0


def test_a_skipped_beacon_makes_wwv_invalid_after_the_line():
    ph = phasors()
    out = run(Pipeline([SkipTimes.seconds([9], columns=[3]), LineReference(B)]), ph)
    assert not out.valid[9, [0, 1, 3]].any() and out.valid[9, 2]
    assert out.valid[np.arange(20) != 9].all()


def test_arguments():
    with pytest.raises(ValueError):
        SkipTimes([(3.0, 3.0)])
    with pytest.raises(ValueError):
        SkipTimes([(3.0, np.nan)])
    with pytest.raises(ValueError):
        SkipTimes([(1.0, 2.0)], margin_s=-1.0)
    with pytest.raises(ValueError):
        SkipTimes([(1.0, 2.0)], columns=[4]).process(phasors())
    with pytest.raises(RuntimeError):
        SkipTimes([(1.0, 2.0)]).flush()
